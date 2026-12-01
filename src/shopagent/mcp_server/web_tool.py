"""Backend of the ``web.search`` tool: live prices and availability.

Live results come from Serper (``SERPER_API_KEY``) or, without it, from Gemini's Google
Search grounding with the Google key (``WEB_SEARCH_PROVIDER``). Pipeline of one request:
fixture mode short-circuits to a local JSON file; otherwise a missing provider yields
``status="not_configured"``, a fresh cache entry is returned as is, the token bucket may
refuse the call (``status="rate_limited"``), and only then is the provider queried.
Every result is normalised into :class:`~shopagent.schemas.WebHit` objects:
HTML and scripts are stripped, snippets are truncated, unsafe links are dropped and
results from allow-listed retailers or brand sites are tagged ``trusted`` and sorted first.
Web content stays untrusted *data*: nothing in a snippet is ever interpreted.
"""

from __future__ import annotations

import html
import json
import logging
import re
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

import httpx
from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from pydantic import SecretStr

from shopagent.config import GEMINI_API_VERSION, GEMINI_MIN_TIMEOUT_S, Settings
from shopagent.mcp_server.cache import ResponseCache
from shopagent.mcp_server.ratelimit import TokenBucket
from shopagent.schemas import WEB_DEFAULT_NUM, Availability, WebHit, WebSearchResult

WebMode = Literal["shopping", "web"]
Trust = Literal["trusted", "unverified"]

MAX_SNIPPET_CHARS = 300

SERPER_PROVIDER = "serper"
SERPER_BASE_URL = "https://google.serper.dev"
SERPER_PATHS: dict[WebMode, str] = {"shopping": "/shopping", "web": "/search"}
SERPER_RESULT_KEYS: dict[WebMode, str] = {"shopping": "shopping", "web": "organic"}
FIXTURE_PROVIDER_PREFIX = "fixture:"
GEMINI_SEARCH_PROVIDER = "gemini_google_search"
_MS_PER_SECOND = 1000
_FIELD_SEPARATOR = "|"
_LETTER = re.compile(r"[A-Za-z]")
_GROUNDED_PROMPTS: dict[WebMode, str] = {
    "shopping": (
        "Search Google for current offers for: {query}\n"
        "List up to {num} offers, one per line, in exactly this form and nothing else:\n"
        "Store | Product title as listed | Price in USD | In stock or Out of stock\n"
        "List only offers that the search results show."
    ),
    "web": (
        "Search Google for: {query}\n"
        "List up to {num} facts from the results, one per line, in exactly this form and "
        "nothing else:\nSite | Page title | Fact"
    ),
}

NOT_CONFIGURED_MESSAGE = (
    "Live web search is not configured (no SERPER_API_KEY or Google key); only catalog data "
    "is available."
)
RATE_LIMITED_MESSAGE = "Web search rate limit reached; retry in {retry_after_s:.1f} s."
TIMEOUT_MESSAGE = "The web search provider did not respond in time."
ERROR_MESSAGE = "Web search failed ({reason})."

RETAILER_DOMAINS = frozenset(
    {
        "amazon.com",
        "walmart.com",
        "target.com",
        "homedepot.com",
        "lowes.com",
        "costco.com",
        "bestbuy.com",
        "kroger.com",
        "cvs.com",
        "walgreens.com",
        "samsclub.com",
        "wayfair.com",
        "acehardware.com",
        "staples.com",
        "webstaurantstore.com",
    }
)
BRAND_DOMAINS = frozenset(
    {
        "all-clad.com",
        "barkeepersfriend.com",
        "bonami.com",
        "weiman.com",
        "flitz.com",
        "clorox.com",
        "lysol.com",
        "scjohnson.com",
        "mrclean.com",
        "seventhgeneration.com",
        "mrsmeyers.com",
        "methodhome.com",
        "ecover.com",
        "simplegreen.com",
        "blueland.com",
        "branchbasics.com",
        "puracy.com",
        "zep.com",
    }
)
TRUSTED_DOMAINS = RETAILER_DOMAINS | BRAND_DOMAINS
"""Registrable domains whose results are tagged ``trusted`` (subdomains included)."""

_DECIMALS = 2  # rounding of cache ages and retry delays, in seconds
_SAFE_URL_SCHEMES = frozenset({"http", "https"})
_WWW_PREFIX = "www."
_ELLIPSIS = "…"
_SCRIPT_OR_STYLE = re.compile(r"<(script|style)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_TAG = re.compile(r"<[^>]+>")
_WHITESPACE = re.compile(r"\s+")
_PRICE = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d{1,2})?")
_OUT_OF_STOCK = re.compile(r"\b(?:out of stock|sold out|not in stock|unavailable)\b", re.I)
_IN_STOCK = re.compile(r"\bin stock\b", re.IGNORECASE)

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- normalisation


def clean_text(raw: object, max_chars: int | None = None) -> str:
    """Turn untrusted HTML-ish text into plain, single-line text.

    Args:
        raw: Text from a third-party page (non-strings yield ``""``).
        max_chars: Truncate to at most this many characters (ending with ``…``).

    Returns:
        The text without scripts, styles, tags, HTML entities or repeated whitespace.
    """
    if not isinstance(raw, str):
        return ""
    text = _SCRIPT_OR_STYLE.sub(" ", raw)
    text = html.unescape(_TAG.sub(" ", text))
    text = _WHITESPACE.sub(" ", text).strip()
    if max_chars is not None and len(text) > max_chars:
        text = text[: max_chars - len(_ELLIPSIS)].rstrip() + _ELLIPSIS
    return text


def parse_price(value: object) -> float | None:
    """Extract a USD price from a number or from text such as ``"$1,299.00"``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if not isinstance(value, str) or not (match := _PRICE.search(value)):
        return None
    whole, cents = match.groups()
    return float(whole.replace(",", "") + (cents or ""))


def availability_of(text: str) -> Availability:
    """Read stock information (``"in stock"`` / ``"out of stock"``) from free text."""
    if _OUT_OF_STOCK.search(text):
        return "out_of_stock"
    if _IN_STOCK.search(text):
        return "in_stock"
    return "unknown"


def _host(url: str) -> str | None:
    host = urlsplit(url).hostname
    return host.removeprefix(_WWW_PREFIX) if host else None


def trust_of(url: str) -> Trust:
    """Classify a result URL: ``trusted`` for allow-listed retailers and brand sites."""
    host = _host(url)
    if host is None:
        return "unverified"
    trusted = any(host == domain or host.endswith(f".{domain}") for domain in TRUSTED_DOMAINS)
    return "trusted" if trusted else "unverified"


def _is_safe_link(url: object) -> bool:
    return isinstance(url, str) and urlsplit(url).scheme in _SAFE_URL_SCHEMES


def rank_by_trust(hits: Iterable[WebHit]) -> list[WebHit]:
    """Order hits trusted-first, keeping the provider's ranking within each group."""
    return sorted(hits, key=lambda hit: hit.trust != "trusted")


def _items(payload: Mapping[str, Any], key: str) -> list[Mapping[str, Any]]:
    items = payload.get(key)
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, Mapping)]


def _shopping_hit(item: Mapping[str, Any]) -> WebHit | None:
    link, title = item.get("link"), clean_text(item.get("title"))
    if not _is_safe_link(link) or not title:
        return None
    url = str(link)
    snippet = clean_text(item.get("snippet") or item.get("delivery"), MAX_SNIPPET_CHARS)
    source = clean_text(item.get("source")) or _host(url)
    return WebHit(
        title=title,
        url=url,
        snippet=snippet,
        source=source,
        price=parse_price(item.get("price")),
        availability=availability_of(snippet),
        trust=trust_of(url),
    )


def _organic_hit(item: Mapping[str, Any]) -> WebHit | None:
    link, title = item.get("link"), clean_text(item.get("title"))
    if not _is_safe_link(link) or not title:
        return None
    url = str(link)
    snippet = clean_text(item.get("snippet"), MAX_SNIPPET_CHARS)
    return WebHit(
        title=title,
        url=url,
        snippet=snippet,
        source=_host(url),
        price=parse_price(snippet),
        availability=availability_of(snippet),
        trust=trust_of(url),
    )


def normalize_shopping(payload: Mapping[str, Any]) -> list[WebHit]:
    """Normalise a Serper ``/shopping`` response (``title, link, price, source``).

    Args:
        payload: The decoded JSON response.

    Returns:
        Cleaned hits, trusted sources first; items without a safe http(s) link are dropped.
    """
    hits = (_shopping_hit(item) for item in _items(payload, SERPER_RESULT_KEYS["shopping"]))
    return rank_by_trust(hit for hit in hits if hit is not None)


def normalize_web(payload: Mapping[str, Any]) -> list[WebHit]:
    """Normalise a Serper ``/search`` response (organic results).

    Price (``$xx.xx``) and availability (``in stock`` / ``out of stock``) are read from the
    snippet text.

    Args:
        payload: The decoded JSON response.

    Returns:
        Cleaned hits, trusted sources first; items without a safe http(s) link are dropped.
    """
    hits = (_organic_hit(item) for item in _items(payload, SERPER_RESULT_KEYS["web"]))
    return rank_by_trust(hit for hit in hits if hit is not None)


_NORMALIZERS: dict[WebMode, Callable[[Mapping[str, Any]], list[WebHit]]] = {
    "shopping": normalize_shopping,
    "web": normalize_web,
}


def normalize(payload: object, mode: WebMode) -> list[WebHit]:
    """Normalise a Serper-shaped payload for ``mode``.

    Raises:
        ValueError: If the payload is not a JSON object.
    """
    if not isinstance(payload, Mapping):
        msg = f"Expected a JSON object, got {type(payload).__name__}"
        raise ValueError(msg)
    return _NORMALIZERS[mode](payload)


def normalize_grounding(response: genai_types.GenerateContentResponse, num: int) -> list[WebHit]:
    """Turn a Google-Search-grounded Gemini answer into web hits.

    Only text the grounding metadata attributes to a source becomes a hit: each supported
    segment (one ``Store | Title | Price | Stock`` line) yields one hit whose site, link
    and trust come from the first source it cites. Ungrounded lines are dropped, so the
    model cannot add an offer of its own.

    Args:
        response: The ``generate_content`` response of a ``google_search`` request.
        num: Maximum number of hits.

    Returns:
        Trusted sites first, at most ``num`` hits.
    """
    candidate = response.candidates[0] if response.candidates else None
    metadata = candidate.grounding_metadata if candidate is not None else None
    if metadata is None:
        return []
    chunks = metadata.grounding_chunks or []
    hits: dict[tuple[str, str], WebHit] = {}
    for support in metadata.grounding_supports or []:
        text = support.segment.text if support.segment is not None else None
        sources = [
            web
            for index in support.grounding_chunk_indices or []
            if 0 <= index < len(chunks) and (web := chunks[index].web) is not None
        ]
        if text and sources and (hit := _grounded_hit(text, sources[0])) is not None:
            hits.setdefault((hit.url, hit.title), hit)
    return rank_by_trust(hits.values())[:num]


def _grounded_hit(line: str, web: genai_types.GroundingChunkWeb) -> WebHit | None:
    if not _is_safe_link(web.uri):
        return None
    fields = [clean_text(field) for field in line.split(_FIELD_SEPARATOR)]
    site = clean_text(web.title) or None
    title = fields[1] if len(fields) > 1 and fields[1] else clean_text(line, MAX_SNIPPET_CHARS)
    if not _LETTER.search(title):  # "Store | $10.99 | In stock": no product to match or show
        return None
    price_text = fields[2] if len(fields) > 2 else line
    return WebHit(
        title=title,
        url=str(web.uri),
        snippet=clean_text(line, MAX_SNIPPET_CHARS),
        source=site,
        price=parse_price(price_text),
        availability=availability_of(line),
        trust=trust_of(f"https://{site}") if site else "unverified",
    )


def cache_key(query: str, mode: WebMode, num: int) -> tuple[str, WebMode, int]:
    """Build the cache key of a request (case- and whitespace-insensitive query)."""
    return _WHITESPACE.sub(" ", query).strip().casefold(), mode, num


# --------------------------------------------------------------------------- backends


class WebBackend(Protocol):
    """A source of normalised web results (Serper, or a local fixture)."""

    provider: str

    def search(self, query: str, mode: WebMode, num: int) -> list[WebHit]:
        """Return at most ``num`` normalised hits for ``query``."""
        ...


class SerperClient:
    """Minimal client of the Serper Google Search API (``google.serper.dev``).

    Args:
        api_key: The Serper API key (kept secret until the request header is built).
        timeout_s: Per-request timeout, in seconds.
        http: Optional pre-configured ``httpx.Client`` (tests pass a mock transport).
    """

    provider = SERPER_PROVIDER

    def __init__(
        self, api_key: SecretStr, timeout_s: float, http: httpx.Client | None = None
    ) -> None:
        self._api_key = api_key
        self._timeout_s = timeout_s
        self._http = http or httpx.Client()

    def search(self, query: str, mode: WebMode, num: int) -> list[WebHit]:
        """Query Serper and normalise the response.

        Raises:
            httpx.HTTPError: On transport errors, timeouts and non-2xx responses.
            ValueError: If the response is not a JSON object.
        """
        response = self._http.post(
            f"{SERPER_BASE_URL}{SERPER_PATHS[mode]}",
            headers={"X-API-KEY": self._api_key.get_secret_value()},
            json={"q": query, "num": num},
            timeout=self._timeout_s,
        )
        response.raise_for_status()
        return normalize(response.json(), mode)[:num]


class GeminiSearchClient:
    """Live results through Gemini's Google Search grounding (no separate search API key).

    Args:
        api_key: Google AI Studio API key; unused when ``client`` is given.
        model: Gemini model that runs the search (``WEB_SEARCH_MODEL``).
        timeout_s: Per-request timeout, in seconds (raised to the API's 10 s minimum).
        client: Preconfigured google-genai client (tests).
    """

    provider = GEMINI_SEARCH_PROVIDER

    def __init__(
        self, api_key: str, model: str, *, timeout_s: float, client: genai.Client | None = None
    ) -> None:
        self.model = model
        self._client = client or genai.Client(
            api_key=api_key,
            http_options=genai_types.HttpOptions(
                api_version=GEMINI_API_VERSION,
                timeout=round(max(timeout_s, GEMINI_MIN_TIMEOUT_S) * _MS_PER_SECOND),
            ),
        )
        self._config = genai_types.GenerateContentConfig(
            tools=[genai_types.Tool(google_search=genai_types.GoogleSearch())], temperature=0
        )

    def search(self, query: str, mode: WebMode, num: int) -> list[WebHit]:
        """Ask Gemini to search Google and keep the grounded result lines.

        Raises:
            google.genai.errors.APIError: If the API call fails.
        """
        response = self._client.models.generate_content(
            model=self.model,
            contents=_GROUNDED_PROMPTS[mode].format(query=query, num=num),
            config=self._config,
        )
        return normalize_grounding(response, num)


class FixtureBackend:
    """Replays a recorded Serper-shaped payload for every query (no network).

    Fixture files hold a ``shopping`` and an ``organic`` result list, so one file serves
    both modes. They make adversarial evaluation scenarios (price conflict, empty or wrong
    results, prompt injection) deterministic.

    Args:
        path: The fixture JSON file.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.provider = f"{FIXTURE_PROVIDER_PREFIX}{path.stem}"

    def search(self, query: str, mode: WebMode, num: int) -> list[WebHit]:
        """Return the fixture's hits for ``mode`` (``query`` is ignored).

        Raises:
            OSError: If the fixture file cannot be read.
            ValueError: If it is not a JSON object.
        """
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        return normalize(payload, mode)[:num]


# --------------------------------------------------------------------------- service


class WebSearchService:
    """Runs ``web.search`` requests with caching and rate limiting.

    Expected failures never raise: they come back as a :class:`WebSearchResult` whose
    ``status`` says what happened, so the agent can degrade to catalog-only answers.

    Args:
        backend: Where results come from; ``None`` means web search is not configured.
        cache: Response cache for successful results (``None`` disables caching).
        limiter: Rate limiter guarding the backend (``None`` disables limiting).
    """

    def __init__(
        self,
        backend: WebBackend | None,
        *,
        cache: ResponseCache[WebSearchResult] | None = None,
        limiter: TokenBucket | None = None,
    ) -> None:
        self._backend = backend
        self._cache = cache
        self._limiter = limiter

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        http: httpx.Client | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> WebSearchService:
        """Build the service described by ``settings``.

        Fixture mode (``WEB_SEARCH_FIXTURE``) reads ``<fixtures_dir>/web/<name>.json`` and
        bypasses the cache and the rate limiter; live mode uses the provider chosen by
        :func:`live_search_provider`.

        Args:
            settings: Application settings.
            http: Optional ``httpx.Client`` for Serper (tests).
            clock: Monotonic time source for the cache and the limiter (tests).
        """
        if settings.web_search_fixture:
            path = settings.fixtures_dir / "web" / f"{settings.web_search_fixture}.json"
            return cls(FixtureBackend(path))
        provider = live_search_provider(settings)
        backend: WebBackend | None = None
        if provider == SERPER_PROVIDER and settings.serper_api_key is not None:
            backend = SerperClient(settings.serper_api_key, settings.web_timeout_s, http)
        elif provider == GEMINI_SEARCH_PROVIDER and settings.google_api_key is not None:
            backend = GeminiSearchClient(
                settings.google_api_key.get_secret_value(),
                settings.web_search_model,
                timeout_s=settings.web_timeout_s,
            )
        return cls(
            backend,
            cache=ResponseCache(settings.web_cache_ttl_s, settings.web_cache_size, clock),
            limiter=TokenBucket(
                settings.web_rate_limit_rps,
                settings.web_rate_burst,
                settings.web_daily_cap,
                clock,
            ),
        )

    def search(
        self, query: str, mode: WebMode = "shopping", num: int = WEB_DEFAULT_NUM
    ) -> WebSearchResult:
        """Search the live web.

        Args:
            query: Brand + product + what is needed, e.g. ``"All-Clad cleaner 12 oz price"``.
            mode: ``"shopping"`` for prices and stores, ``"web"`` for information pages.
            num: Maximum number of results.

        Returns:
            The results, or an empty result whose ``status`` explains why there are none.
        """
        if self._backend is None:
            return WebSearchResult(status="not_configured", message=NOT_CONFIGURED_MESSAGE)
        key = cache_key(query, mode, num)
        if (cached := self._from_cache(key)) is not None:
            return cached
        if (refusal := self._check_rate_limit(self._backend.provider)) is not None:
            return refusal
        result = _query_backend(self._backend, query, mode, num)
        if self._cache is not None and result.status == "ok":
            self._cache.set(key, result)
        return result

    def _from_cache(self, key: tuple[str, WebMode, int]) -> WebSearchResult | None:
        entry = self._cache.get(key) if self._cache is not None else None
        if entry is None:
            return None
        result, age_s = entry
        return result.model_copy(update={"cached": True, "cache_age_s": round(age_s, _DECIMALS)})

    def _check_rate_limit(self, provider: str) -> WebSearchResult | None:
        if self._limiter is None:
            return None
        allowed, retry_after_s = self._limiter.acquire()
        if allowed:
            return None
        return WebSearchResult(
            provider=provider,
            status="rate_limited",
            message=RATE_LIMITED_MESSAGE.format(retry_after_s=retry_after_s),
            retry_after_s=round(retry_after_s, _DECIMALS),
        )


def _query_backend(backend: WebBackend, query: str, mode: WebMode, num: int) -> WebSearchResult:
    provider = backend.provider
    try:
        hits = backend.search(query, mode, num)
    except httpx.TimeoutException:
        logger.warning("web.search timed out (%s)", provider)
        return WebSearchResult(provider=provider, status="timeout", message=TIMEOUT_MESSAGE)
    except httpx.HTTPStatusError as exc:
        return _failed(provider, f"HTTP {exc.response.status_code}")
    except genai_errors.APIError as exc:
        return _failed(provider, f"HTTP {exc.code}")
    except (httpx.HTTPError, OSError, ValueError) as exc:
        return _failed(provider, type(exc).__name__)
    return WebSearchResult(results=hits, provider=provider)


def live_search_provider(settings: Settings) -> str | None:
    """Name the live web-search provider ``settings`` enable, or ``None``.

    ``WEB_SEARCH_PROVIDER=auto`` prefers Serper (``SERPER_API_KEY``) and otherwise uses
    Gemini Google Search grounding with the Google key; ``serper`` / ``gemini`` force one.
    """
    choice = settings.web_search_provider
    if choice in ("auto", "serper") and settings.serper_api_key is not None:
        return SERPER_PROVIDER
    if choice in ("auto", "gemini") and settings.google_api_key is not None:
        return GEMINI_SEARCH_PROVIDER
    return None


def _failed(provider: str, reason: str) -> WebSearchResult:
    logger.warning("web.search failed (%s): %s", provider, reason)
    return WebSearchResult(
        provider=provider, status="error", message=ERROR_MESSAGE.format(reason=reason)
    )
