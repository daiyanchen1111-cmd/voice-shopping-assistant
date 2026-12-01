"""Live web search through Gemini's Google Search grounding (``web.search`` without Serper)."""

from __future__ import annotations

from typing import Any

import pytest
from google import genai
from google.genai import errors, types
from pydantic import SecretStr

from shopagent.config import Settings
from shopagent.mcp_server import web_tool
from shopagent.mcp_server.web_tool import (
    GEMINI_SEARCH_PROVIDER,
    SERPER_PROVIDER,
    GeminiSearchClient,
    WebSearchService,
    live_search_provider,
    normalize_grounding,
)

REDIRECT = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AbC123"
WALMART_LINE = "Walmart | ECOS Stainless Steel Cleaner & Polish, 22 oz | $9.01 | Out of stock"
TARGET_LINE = "Target | ECOS Stainless Steel Cleaner 22 fl oz | $8.49 | In stock"
INVENTED_LINE = "Costco | ECOS Cleaner 3-pack | $4.00 | In stock"


def _grounded_response(
    lines: list[str], supported: dict[str, list[int]], sites: list[str]
) -> types.GenerateContentResponse:
    chunks = [
        types.GroundingChunk(web=types.GroundingChunkWeb(uri=f"{REDIRECT}{i}", title=site))
        for i, site in enumerate(sites)
    ]
    supports = [
        types.GroundingSupport(segment=types.Segment(text=line), grounding_chunk_indices=indices)
        for line, indices in supported.items()
    ]
    content = types.Content(role="model", parts=[types.Part(text="\n".join(lines))])
    metadata = types.GroundingMetadata(grounding_chunks=chunks, grounding_supports=supports)
    candidate = types.Candidate(content=content, grounding_metadata=metadata)
    return types.GenerateContentResponse(candidates=[candidate])


SHOPPING = _grounded_response(
    [WALMART_LINE, TARGET_LINE, INVENTED_LINE],
    {WALMART_LINE: [0], TARGET_LINE: [1]},  # the Costco line cites no source
    ["walmart.com", "target.com"],
)


def test_normalize_grounding_keeps_only_lines_backed_by_a_source() -> None:
    hits = normalize_grounding(SHOPPING, num=5)

    assert [hit.source for hit in hits] == ["walmart.com", "target.com"]
    walmart = hits[0]
    assert walmart.title == "ECOS Stainless Steel Cleaner & Polish, 22 oz"
    assert walmart.price == pytest.approx(9.01)
    assert walmart.availability == "out_of_stock"
    assert walmart.url == f"{REDIRECT}0"
    assert walmart.trust == "trusted"  # judged by the cited site, not the redirect host
    assert hits[1].availability == "in_stock"


def test_normalize_grounding_drops_lines_without_a_product_title() -> None:
    # Live: "kitchenandcompany.com | $10.99 | In stock" became a hit titled "$10.99".
    line = "Kitchen & Company | $10.99 | In stock"
    response = _grounded_response([line], {line: [0]}, ["kitchenandcompany.com"])

    assert normalize_grounding(response, num=5) == []


def test_normalize_grounding_respects_num_and_empty_metadata() -> None:
    assert len(normalize_grounding(SHOPPING, num=1)) == 1
    assert normalize_grounding(types.GenerateContentResponse(candidates=[]), num=5) == []


def _fake_client(
    monkeypatch: pytest.MonkeyPatch, outcome: types.GenerateContentResponse | Exception
) -> tuple[genai.Client, list[dict[str, Any]]]:
    client = genai.Client(api_key="test-key")
    requests: list[dict[str, Any]] = []

    def generate_content(**request: Any) -> types.GenerateContentResponse:
        requests.append(request)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(client.models, "generate_content", generate_content)
    return client, requests


def test_gemini_search_asks_for_grounded_store_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    client, requests = _fake_client(monkeypatch, SHOPPING)
    backend = GeminiSearchClient("key", "gemini-3.5-flash-lite", timeout_s=8.0, client=client)

    hits = backend.search("ECOS stainless steel cleaner 22 oz price", "shopping", 3)

    assert len(hits) == 2
    [request] = requests
    assert request["model"] == "gemini-3.5-flash-lite"
    assert "ECOS stainless steel cleaner 22 oz price" in request["contents"]
    config: types.GenerateContentConfig = request["config"]
    assert config.tools is not None
    assert config.tools[0].google_search is not None


def test_gemini_search_raises_short_timeouts_to_the_api_minimum(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Live: the default WEB_TIMEOUT_S of 8 s was rejected ("Minimum allowed deadline is 10s").
    built: list[dict[str, Any]] = []

    def recording_client(**options: Any) -> object:
        built.append(options)
        return object()

    monkeypatch.setattr(web_tool.genai, "Client", recording_client)

    GeminiSearchClient("key", "gemini-3.5-flash-lite", timeout_s=8.0)

    [options] = built
    assert options["http_options"].timeout == 10_000
    assert options["http_options"].api_version == "v1beta"


def test_service_reports_provider_errors_as_status(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    failure = errors.ServerError(503, {"error": {"message": "overloaded", "status": "UNAVAILABLE"}})
    client, _ = _fake_client(monkeypatch, failure)
    service = WebSearchService(GeminiSearchClient("key", "m", timeout_s=8.0, client=client))

    result = service.search("ecos cleaner price")

    assert result.status == "error"
    assert result.provider == GEMINI_SEARCH_PROVIDER


@pytest.mark.parametrize(
    ("provider", "google", "serper", "expected"),
    [
        ("auto", True, False, GEMINI_SEARCH_PROVIDER),
        ("auto", True, True, SERPER_PROVIDER),
        ("auto", False, False, None),
        ("serper", True, False, None),
        ("gemini", True, True, GEMINI_SEARCH_PROVIDER),
        ("gemini", False, True, None),
    ],
)
def test_live_search_provider_selection(
    settings: Settings, provider: str, google: bool, serper: bool, expected: str | None
) -> None:
    configured = settings.model_copy(
        update={
            "web_search_provider": provider,
            "google_api_key": SecretStr("AIza-test") if google else None,
            "serper_api_key": SecretStr("serper-test") if serper else None,
        }
    )

    assert live_search_provider(configured) == expected
    service = WebSearchService.from_settings(configured)
    status = service.search("q").status if expected is None else None
    assert status in (None, "not_configured")


@pytest.mark.live
def test_gemini_google_search_live() -> None:
    configured = Settings()  # live tests use the developer's real configuration
    if configured.google_api_key is None:
        pytest.skip("GOOGLE_API_KEY is not configured")
    backend = GeminiSearchClient(
        configured.google_api_key.get_secret_value(),
        configured.web_search_model,
        timeout_s=30.0,
    )

    hits = backend.search("Bar Keepers Friend Cleanser 21 oz price", "shopping", 3)

    assert hits, "Google Search grounding returned no grounded offer"
    assert all(hit.url.startswith("https://") for hit in hits)
