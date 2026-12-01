"""View models: turn an ``AgentResult`` and on-disk artefacts into display-ready data.

Everything here is a pure function without a Streamlit import, so every formatting rule is
unit-tested and the render components stay declarative. Readers of on-disk artefacts
(evaluation reports, the tool-call log) are tolerant: a missing or malformed file yields
``None`` or an empty list, never an exception.
"""

from __future__ import annotations

import json
import logging
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final, Literal, TypedDict
from urllib.parse import urlparse

import pandas as pd

from shopagent.config import Settings
from shopagent.logging_utils import redact
from shopagent.schemas import (
    WEB_TOOL,
    AgentResult,
    ComparisonRow,
    Evidence,
    Intent,
    ProductHit,
    ToolCallRecord,
    ToolSpec,
    WebHit,
)
from shopagent.timing import MS_PER_SECOND

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- constants

MISSING: Final = "—"
TABLE_COLUMNS: Final = (
    "Rank",
    "Product",
    "Brand",
    "Price",
    "Live price",
    "$/oz",
    "Rating",
    "Ingredients / key attributes",
    "Source",
    "Citation",
)
CATALOG_YEAR: Final = 2023
SOURCE_LABELS: Final[Mapping[str, str]] = {"catalog": "Catalog", "catalog+live": "Catalog + live"}
INGREDIENT_SOURCES: Final[Mapping[str, str]] = {
    "amazon_text": "Amazon listing",
    "epa_cpdat": "EPA CPDat",
}
AVAILABILITY_LABELS: Final[Mapping[str, str]] = {
    "in_stock": "In stock",
    "out_of_stock": "Out of stock",
    "unknown": "Unknown",
}
TRUST_LABELS: Final[Mapping[str, str]] = {
    "trusted": "Known retailer",
    "unverified": "Unverified source",
}
INTENT_LABELS: Final[Mapping[Intent, str]] = {
    "product_search": "Product search",
    "compare": "Comparison",
    "product_question": "Product question",
    "followup_refine": "Follow-up",
    "ambiguous": "Needs clarification",
    "out_of_scope": "Out of scope",
    "unsafe": "Safety refusal",
}

SAFE_URL_SCHEMES: Final = frozenset({"http", "https"})
STAR: Final = "★"
ACRONYMS: Final[Mapping[str, str]] = {
    word: word.upper() for word in ("asr", "tts", "wer", "rag", "mcp", "llm", "ndcg")
}

SECONDS_PER_MINUTE: Final = 60
TENTHS_PER_SECOND: Final = 10
PERCENT: Final = 100.0

DEFAULT_LOG_LIMIT: Final = 50

LOG_TIME_FORMAT: Final = "%Y-%m-%d %H:%M:%S"
RETRIEVED_TIME_FORMAT: Final = "%Y-%m-%d %H:%M UTC"


# --------------------------------------------------------------------------- row types

Tone = Literal["neutral", "info", "success", "warning", "danger"]
McpState = Literal["connected", "unreachable", "unknown", "offline"]


class Badge(TypedDict):
    """A short status label shown above an answer."""

    label: str
    tone: Tone
    icon: str


class TraceRow(TypedDict):
    """One step of the agent execution timeline."""

    step: int
    node: str
    duration_ms: int
    summary: str


class ToolCallRow(TypedDict):
    """One tool invocation of the current turn."""

    tool: str
    status: str
    latency_ms: int
    cache: str
    results: int
    sources: str
    query: str
    error: str


class GuardRow(TypedDict):
    """One ProofAgent Nano guardrail check of the current turn."""

    checkpoint: str
    check: str
    target: str
    verdict: str
    latency_ms: int
    reason: str


class CriticIssueRow(TypedDict):
    """One problem the critic found in a draft answer."""

    rule: str
    severity: str
    message: str


class CitationView(TypedDict):
    """A citation together with the evidence it points at."""

    id: str
    kind: Literal["catalog", "web"]
    title: str
    url: str | None
    facts: list[tuple[str, str]]
    quote: str | None


class TranscriptRow(TypedDict):
    """One timestamped transcript segment."""

    time: str
    text: str


class ToolLogRow(TypedDict):
    """One entry of ``logs/tool_calls.jsonl``, formatted for display."""

    time: str
    tool: str
    status: str
    latency_ms: int | None
    cache: str
    results: int | None
    sources: str
    error: str


@dataclass(frozen=True)
class McpStatus:
    """What the UI knows about the MCP server and the tools it advertises.

    Attributes:
        state: ``connected`` (tools listed), ``unreachable`` (discovery failed),
            ``unknown`` (the runner exposes no toolbox) or ``offline`` (no runner).
        url: The configured MCP endpoint.
        tools: Tools discovered with ``list_tools()``.
        error: Why discovery failed, if it did.
    """

    state: McpState
    url: str
    tools: tuple[ToolSpec, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class PastTurn:
    """A compact record of an earlier turn of the conversation.

    Attributes:
        number: 1-based position of the turn in the thread.
        question: What the user asked (transcript or typed text).
        spoken: The spoken summary.
        answer: The detailed, cited answer.
        table: The comparison table of that turn (see ``table_frame``).
    """

    number: int
    question: str
    spoken: str
    answer: str
    table: pd.DataFrame


@dataclass(frozen=True)
class StartupProblem:
    """Why the agent runner could not be built, and the command that usually fixes it.

    Attributes:
        message: The redacted error (``ExceptionType: detail``).
        explanation: One sentence on the likely cause.
        command: The ``make`` target to run before retrying.
    """

    message: str
    explanation: str
    command: str


_MCP_BADGES: Final[Mapping[McpState, Badge]] = {
    "connected": Badge(label="Connected", tone="success", icon=":material/link:"),
    "unreachable": Badge(label="Unreachable", tone="danger", icon=":material/link_off:"),
    "unknown": Badge(label="Not reported", tone="neutral", icon=":material/help:"),
    "offline": Badge(label="Not started", tone="danger", icon=":material/power_off:"),
}


# --------------------------------------------------------------------------- formatting


def format_price(value: float | None) -> str:
    """Format a USD amount (``$9.99``), or the missing marker when unknown."""
    return MISSING if value is None else f"${value:,.2f}"


def format_rating(rating: float, count: int) -> str:
    """Format a star rating with its review count (``4.4 ★ (4,517)``)."""
    return f"{rating:.1f} {STAR} ({count:,})"


def format_timestamp(seconds: float) -> str:
    """Format a media position as ``mm:ss.s``, rounding to the nearest tenth of a second."""
    tenths = round(max(seconds, 0.0) * TENTHS_PER_SECOND)
    minutes, rest = divmod(tenths, SECONDS_PER_MINUTE * TENTHS_PER_SECOND)
    return f"{minutes:02d}:{rest / TENTHS_PER_SECOND:04.1f}"


def format_duration(milliseconds: int) -> str:
    """Format a duration as ``230 ms`` below one second, otherwise as ``8.4 s``."""
    if milliseconds < MS_PER_SECOND:
        return f"{milliseconds} ms"
    return f"{milliseconds / MS_PER_SECOND:.1f} s"


def format_citations(ids: Iterable[str]) -> str:
    """Render citation ids as bracketed markers (``[amz23:…] [web:1]``)."""
    return " ".join(f"[{citation}]" for citation in ids)


def md_escape(text: str) -> str:
    """Escape characters Streamlit markdown would misread in prices and approximations.

    ``$`` starts LaTeX math and ``~`` strikes text through, so ``$9.99 or $12.49`` would
    otherwise render as a formula. Other markdown (bold, lists) is preserved.

    Args:
        text: Plain or markdown text produced by the agent or the user.

    Returns:
        The text with backslashes, dollar signs and tildes escaped.
    """
    return text.replace("\\", "\\\\").replace("$", "\\$").replace("~", "\\~")


def safe_url(url: str | None) -> str | None:
    """Return ``url`` only when it is an absolute http(s) link (blocks ``javascript:`` etc.)."""
    if not url:
        return None
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() in SAFE_URL_SCHEMES and parsed.netloc:
        return url.strip()
    return None


def humanize(value: str) -> str:
    """Turn a vocabulary token such as ``stainless_steel`` into ``stainless steel``."""
    return value.replace("_", " ")


def _delta_pct(base: float, value: float) -> float:
    """Return how much ``value`` differs from ``base``, in percent of ``base``."""
    return (value - base) / base * PERCENT if base > 0 else 0.0


def _total_ms(result: AgentResult) -> int:
    """Return the turn duration, falling back to the sum of the step durations."""
    return result.total_ms or sum(step.duration_ms for step in result.trace)


def _cache_label(value: object) -> str:
    """Label a cache flag as ``hit`` / ``miss`` (the missing marker when not applicable)."""
    if value is True:
        return "hit"
    if value is False:
        return "miss"
    return MISSING


def as_float(value: object) -> float | None:
    """Return ``value`` as a float when it is a real number (booleans excluded)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def as_int(value: object) -> int | None:
    """Return ``value`` as an int when it is a whole number (booleans excluded)."""
    number = as_float(value)
    return int(number) if number is not None and number.is_integer() else None


# --------------------------------------------------------------------------- comparison table


def _live_price_cell(row: ComparisonRow) -> str:
    """Format the live price, flagging a conflict with the catalog price."""
    if row.live_price is None:
        return MISSING
    text = format_price(row.live_price)
    if row.price_conflict:
        delta = _delta_pct(row.price, row.live_price)
        return f"{text} ({delta:+.0f}%, price conflict)"
    return text


def _table_record(row: ComparisonRow) -> dict[str, object]:
    """Build one comparison-table record keyed by the display column names."""
    price = format_price(row.price)
    return {
        "Rank": row.rank,
        "Product": row.product,
        "Brand": row.brand or MISSING,
        "Price": f"{price} (over budget)" if row.over_budget else price,
        "Live price": _live_price_cell(row),
        "$/oz": format_price(row.price_per_oz),
        "Rating": format_rating(row.rating, row.rating_count),
        "Ingredients / key attributes": row.ingredients_or_attributes.strip() or MISSING,
        "Source": SOURCE_LABELS.get(row.source, row.source),
        "Citation": format_citations(row.citations or [row.doc_id]),
    }


def table_frame(result: AgentResult) -> pd.DataFrame:
    """Build the top-k comparison table shown under the answer.

    Args:
        result: The turn record.

    Returns:
        A frame with exactly the columns in ``TABLE_COLUMNS`` (empty when the turn has no
        recommendations). Over-budget prices and conflicting live prices are marked inline.
    """
    records = [_table_record(row) for row in result.table]
    return pd.DataFrame.from_records(records, columns=list(TABLE_COLUMNS))


# --------------------------------------------------------------------------- execution log


def trace_rows(result: AgentResult) -> list[TraceRow]:
    """List the executed graph nodes in order with their durations and summaries."""
    return [
        TraceRow(
            step=index,
            node=step.node,
            duration_ms=step.duration_ms,
            summary=step.summary.strip() or MISSING,
        )
        for index, step in enumerate(result.trace, start=1)
    ]


def execution_label(result: AgentResult) -> str:
    """Title of the execution panel, e.g. ``Agent execution: 9 steps in 8.4 s``."""
    steps = len(result.trace)
    noun = "step" if steps == 1 else "steps"
    return f"Agent execution: {steps} {noun} in {format_duration(_total_ms(result))}"


def _tool_call_row(record: ToolCallRecord) -> ToolCallRow:
    """Format one tool-call audit record."""
    query = record.args.get("query")
    return ToolCallRow(
        tool=record.tool,
        status=record.status,
        latency_ms=record.latency_ms,
        cache=_cache_label(record.cache_hit),
        results=record.result_count,
        sources=", ".join(record.sources) or MISSING,
        query=str(query) if query else MISSING,
        error=record.error or "",
    )


def tool_call_rows(result: AgentResult) -> list[ToolCallRow]:
    """List the tool calls of the turn (status, latency, cache hit, result count, sources)."""
    return [_tool_call_row(record) for record in result.tool_calls]


def critic_issue_rows(result: AgentResult) -> list[CriticIssueRow]:
    """List the issues the critic raised on the final draft."""
    if result.critic is None:
        return []
    return [
        CriticIssueRow(rule=issue.rule, severity=issue.severity, message=issue.message)
        for issue in result.critic.issues
    ]


def critic_summary(result: AgentResult) -> str:
    """One sentence describing the critic outcome."""
    report = result.critic
    if report is None:
        return "Critic did not run."
    errors = sum(issue.severity == "error" for issue in report.issues)
    warnings = len(report.issues) - errors
    if report.passed and not report.issues:
        return "Critic passed every check."
    if report.passed:
        return f"Critic passed with {warnings} warning(s)."
    return f"Critic flagged {errors} error(s) and {warnings} warning(s)."


# --------------------------------------------------------------------------- citations


def _product_facts(hit: ProductHit) -> list[tuple[str, str]]:
    """Key facts of a catalog product, as (label, value) pairs."""
    facts = [
        ("Price", f"{format_price(hit.price)} ({CATALOG_YEAR} catalog)"),
        ("Rating", format_rating(hit.rating, hit.rating_count)),
        ("Category", hit.subcategory),
    ]
    optional = [
        ("Brand", hit.brand),
        ("Size", hit.size_text),
        ("Unit price", f"{format_price(hit.price_per_oz)} per oz" if hit.price_per_oz else None),
        ("Form", hit.item_form),
        ("Scent", hit.scent),
        ("Surfaces", ", ".join(humanize(surface) for surface in hit.surfaces)),
        ("Eco attributes", ", ".join(humanize(attribute) for attribute in hit.eco_attributes)),
        ("Ingredients", _ingredients_text(hit)),
        ("Key feature", hit.features[0] if hit.features else None),
    ]
    return facts + [(label, value) for label, value in optional if value]


def _ingredients_text(hit: ProductHit) -> str | None:
    """Ingredients with their provenance, or ``None`` when the catalog has none."""
    if not hit.ingredients:
        return None
    source = INGREDIENT_SOURCES.get(hit.ingredients_source or "", "catalog")
    return f"{', '.join(hit.ingredients)} (source: {source})"


def _review_quote(hit: ProductHit) -> str | None:
    """The most prominent review snippet, prefixed with its star rating."""
    if not hit.review_snippets:
        return None
    snippet = hit.review_snippets[0]
    return f"{STAR * snippet.stars} {snippet.text}"


def _web_facts(hit: WebHit) -> list[tuple[str, str]]:
    """Key facts of a live web result, as (label, value) pairs."""
    return [
        ("Source", hit.source or urlparse(hit.url).netloc or MISSING),
        ("Live price", format_price(hit.price)),
        ("Availability", AVAILABILITY_LABELS.get(hit.availability, hit.availability)),
        ("Trust", TRUST_LABELS.get(hit.trust, hit.trust)),
        ("Retrieved", hit.retrieved_at.strftime(RETRIEVED_TIME_FORMAT)),
    ]


def _web_hit(evidence: Evidence, citation: str) -> WebHit | None:
    """Resolve a ``web:<n>`` citation (1-based) to its web result."""
    _, _, number = citation.partition(":")
    if not number.isdigit():
        return None
    index = int(number) - 1
    return evidence.web[index] if 0 <= index < len(evidence.web) else None


def citation_rows(result: AgentResult) -> list[CitationView]:
    """Pair every citation with the evidence behind it.

    Catalog citations carry the product facts and a review quote; web citations carry the
    retailer, live price, availability and a checked (http/https only) link.

    Args:
        result: The turn record.

    Returns:
        One view per citation, in the order the agent cited them.
    """
    evidence = result.evidence
    products = {hit.doc_id: hit for hit in [*evidence.products, *evidence.over_budget]}
    views: list[CitationView] = []
    for citation in result.citations:
        facts: list[tuple[str, str]] = []
        quote: str | None = None
        url = citation.url
        if citation.kind == "catalog" and (product := products.get(citation.id)):
            facts, quote = _product_facts(product), _review_quote(product)
        elif citation.kind == "web" and (web := _web_hit(evidence, citation.id)):
            facts, quote, url = _web_facts(web), web.snippet or None, url or web.url
        views.append(
            CitationView(
                id=citation.id,
                kind=citation.kind,
                title=citation.title,
                url=safe_url(url),
                facts=facts,
                quote=quote,
            )
        )
    return views


# --------------------------------------------------------------------------- transcript


def request_text(result: AgentResult) -> tuple[str, str]:
    """What the assistant heard, and how it arrived (transcribed audio or typed text).

    Every audio turn carries a transcript, empty on silence or an ASR failure.
    """
    if result.transcript is not None:
        return result.transcript.text.strip(), "Transcribed from your recording"
    return result.user_text, "Typed request"


def transcript_rows(result: AgentResult) -> list[TranscriptRow]:
    """List the transcript segments with ``mm:ss.s – mm:ss.s`` time ranges."""
    if result.transcript is None:
        return []
    return [
        TranscriptRow(
            time=f"{format_timestamp(segment.start)} – {format_timestamp(segment.end)}",
            text=segment.text.strip(),
        )
        for segment in result.transcript.segments
        if segment.text.strip()
    ]


def past_turns(results: Sequence[AgentResult]) -> list[PastTurn]:
    """Every turn except the latest one, newest first (the latest is rendered in full)."""
    return [
        PastTurn(
            number=number,
            question=request_text(result)[0],
            spoken=result.spoken_text,
            answer=result.answer_text,
            table=table_frame(result),
        )
        for number, result in reversed(list(enumerate(results[:-1], start=1)))
    ]


# --------------------------------------------------------------------------- notices


def _intent_badge(intent: Intent) -> Badge:
    """Badge naming the routed intent."""
    tones: dict[Intent, Tone] = {"unsafe": "danger", "ambiguous": "warning"}
    return Badge(
        label=INTENT_LABELS.get(intent, humanize(intent)),
        tone=tones.get(intent, "info"),
        icon=":material/route:",
    )


def _critic_badge(result: AgentResult) -> Badge | None:
    """Badge summarizing the critic verdict, if the critic ran."""
    if result.critic is None:
        return None
    if result.critic.passed:
        return Badge(label="Critic passed", tone="success", icon=":material/verified:")
    return Badge(label="Critic flagged the draft", tone="warning", icon=":material/rule:")


def _live_badges(tool_calls: Sequence[ToolCallRecord]) -> list[Badge]:
    """Badges describing the live web check of the turn (if any)."""
    web_calls = [record for record in tool_calls if record.tool == WEB_TOOL]
    if not web_calls:
        return []
    badges: list[Badge] = []
    if any(record.status == "ok" for record in web_calls):
        badges.append(Badge(label="Live prices checked", tone="info", icon=":material/public:"))
    else:
        badges.append(
            Badge(label="Live check unavailable", tone="warning", icon=":material/public_off:")
        )
    if any(record.cache_hit for record in web_calls):
        badges.append(Badge(label="Cached web result", tone="neutral", icon=":material/bolt:"))
    return badges


GUARD_CHECKPOINT_LABELS: Final[dict[str, str]] = {
    "user_message": "1 · user message",
    "tool_call": "2a · tool call",
    "tool_result": "2b · tool result",
    "reply": "3 · reply",
}


def guard_rows(result: AgentResult) -> list[GuardRow]:
    """The turn's ProofAgent Nano checks, in the order they ran."""
    return [
        GuardRow(
            checkpoint=GUARD_CHECKPOINT_LABELS.get(check.checkpoint, check.checkpoint),
            check=check.tool,
            target=check.target,
            verdict=check.action,
            latency_ms=check.latency_ms,
            reason=redact(check.reason),
        )
        for check in result.guard_checks
    ]


def guard_badge(result: AgentResult) -> Badge | None:
    """Badge summarizing the ProofAgent Nano checks of the turn (``None`` when none ran)."""
    checks = result.guard_checks
    if not checks:
        return None
    if any(check.stops for check in checks):
        return Badge(label="ProofAgent guardrail blocked", tone="danger", icon=":material/gpp_bad:")
    if any(check.masked for check in checks):
        return Badge(label="ProofAgent guardrail masked", tone="warning", icon=":material/shield:")
    if all(check.action == "UNAVAILABLE" for check in checks):
        return Badge(label="Guardrail unreachable", tone="warning", icon=":material/gpp_bad:")
    passed = sum(check.action == "ALLOW" for check in checks)
    return Badge(
        label=f"ProofAgent guardrail: {passed}/{len(checks)} checks passed",
        tone="success",
        icon=":material/shield:",
    )


def guardrail_label(settings: Settings) -> str:
    """Sidebar text: whether ProofAgent Nano guards the turns, and in which mode."""
    if settings.guardrail_mode == "off":
        return "Off (GUARDRAIL_MODE=off)"
    if settings.nano_key is None:
        return "Off, set NANO_KEY to enable ProofAgent Nano"
    return f"On, ProofAgent Nano over MCP ({settings.guardrail_mode})"


def status_badges(result: AgentResult) -> list[Badge]:
    """Badges shown above the answer: intent, degraded/fallback mode, critic, live check, time.

    Args:
        result: The turn record.

    Returns:
        Badges in display order.
    """
    badges: list[Badge] = []
    if result.intent is not None:
        badges.append(_intent_badge(result.intent))
    if result.degraded:
        badges.append(Badge(label="Degraded mode", tone="warning", icon=":material/cloud_off:"))
    if result.fallback_used:
        badges.append(Badge(label="Template answer", tone="warning", icon=":material/article:"))
    if critic := _critic_badge(result):
        badges.append(critic)
    badges.extend(_live_badges(result.tool_calls))
    if guard := guard_badge(result):
        badges.append(guard)
    badges.append(
        Badge(label=format_duration(_total_ms(result)), tone="neutral", icon=":material/timer:")
    )
    return badges


def price_conflict_messages(result: AgentResult) -> list[str]:
    """Explain every live price that differs from the catalog price beyond the threshold."""
    titles = {hit.doc_id: hit.title for hit in result.evidence.products}
    titles.update({row.doc_id: row.product for row in result.table})
    messages: list[str] = []
    for offer in result.offers:
        if not offer.conflict or offer.live_price is None:
            continue
        delta = _delta_pct(offer.catalog_price, offer.live_price)
        direction = "higher" if delta >= 0 else "lower"
        where = f" at {offer.source}" if offer.source else ""
        messages.append(
            f"Price conflict for {titles.get(offer.doc_id, offer.web_title)}: "
            f"catalog {format_price(offer.catalog_price)} ({CATALOG_YEAR}) vs live "
            f"{format_price(offer.live_price)}{where} [{offer.web_citation}], "
            f"{abs(delta):.0f}% {direction}."
        )
    return messages


def over_budget_note(result: AgentResult) -> str | None:
    """Explain over-budget rows (shown only when too few products fit the budget)."""
    count = sum(row.over_budget for row in result.table)
    if not count:
        return None
    budget = result.constraints.budget_max if result.constraints else None
    limit = f"over your {format_price(budget)} budget" if budget else "over budget"
    if count == 1:
        return f"1 option is {limit} and is shown for comparison only."
    return f"{count} options are {limit} and are shown for comparison only."


# --------------------------------------------------------------------------- start-up & tools


def mcp_badge(status: McpStatus) -> Badge:
    """Badge describing the MCP connection state."""
    return _MCP_BADGES[status.state].copy()


def startup_problem(error: BaseException) -> StartupProblem:
    """Map a runner start-up failure to a likely cause and fix.

    Args:
        error: The exception raised by ``build_runner()``.

    Returns:
        The redacted message with an explanation and a ``make`` command.
    """
    message = redact(f"{type(error).__name__}: {error}")
    if isinstance(error, ImportError):
        return StartupProblem(
            message=message,
            explanation="Part of the assistant is not installed. Reinstall the package:",
            command="make setup",
        )
    if isinstance(error, FileNotFoundError):
        return StartupProblem(
            message=message,
            explanation="The processed catalog or its search index is missing. Build them:",
            command="make data preprocess index",
        )
    return StartupProblem(
        message=message,
        explanation="Most often the MCP server is not running. Start it in a second terminal:",
        command="make mcp",
    )


# --------------------------------------------------------------------------- tool-call log


def _parse_log_line(line: str) -> dict[str, Any] | None:
    """Parse one JSONL line; ``None`` for blank, truncated or non-object lines."""
    if not line.strip():
        return None
    try:
        entry = json.loads(line)
    except ValueError:
        return None
    return entry if isinstance(entry, dict) else None


def read_tool_log(path: Path, limit: int = DEFAULT_LOG_LIMIT) -> list[dict[str, Any]]:
    """Return the last ``limit`` valid entries of the tool-call log, oldest first.

    Args:
        path: Usually ``logs/tool_calls.jsonl``.
        limit: Maximum number of entries to return.

    Returns:
        Parsed entries; malformed lines are skipped and a missing file yields ``[]``.
    """
    entries: deque[dict[str, Any]] = deque(maxlen=max(limit, 0))
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if (entry := _parse_log_line(line)) is not None:
                    entries.append(entry)
    except OSError:
        return []
    return list(entries)


def _log_time(value: object) -> str:
    """Format an ISO timestamp from the log (unparseable values are shown verbatim)."""
    if not value:
        return MISSING
    try:
        return datetime.fromisoformat(str(value)).strftime(LOG_TIME_FORMAT)
    except ValueError:
        return str(value)


def _tool_log_row(entry: Mapping[str, Any]) -> ToolLogRow:
    """Format one raw tool-log entry."""
    sources = entry.get("sources")
    return ToolLogRow(
        time=_log_time(entry.get("ts_start") or entry.get("started_at")),
        tool=str(entry.get("tool") or MISSING),
        status=str(entry.get("status") or MISSING),
        latency_ms=as_int(entry.get("latency_ms")),
        cache=_cache_label(entry.get("cache_hit")),
        results=as_int(entry.get("result_count")),
        sources=", ".join(map(str, sources)) if isinstance(sources, list) and sources else MISSING,
        error=str(entry.get("error") or ""),
    )


def tool_log_rows(entries: Sequence[Mapping[str, Any]]) -> list[ToolLogRow]:
    """Format tool-log entries for display, newest first."""
    return [_tool_log_row(entry) for entry in reversed(entries)]
