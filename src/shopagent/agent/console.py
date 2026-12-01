"""Plain-text rendering of a turn for the command-line interface."""

from __future__ import annotations

import textwrap
from collections.abc import Iterable
from typing import Final

from shopagent.agent.trace import describe_constraints
from shopagent.schemas import AgentResult, ComparisonRow

LABEL_WIDTH: Final = 11
PRODUCT_WIDTH: Final = 44
ATTRIBUTES_WIDTH: Final = 26
TEXT_WIDTH: Final = 96
_INDENT: Final = " " * 2
_MISSING: Final = "—"


def format_result(result: AgentResult) -> str:
    """Render a turn as readable text: transcript, intent, answer, table, sources, timings."""
    sections = [
        _transcript(result),
        _field("Intent", _intent(result)),
        _field("Mode", _mode(result)),
        _block("Answer", textwrap.indent(result.answer_text, _INDENT)),
        _table(result.table),
        _citations(result),
        _field("Spoken", f'"{result.spoken_text}"'),
        _field("Audio", _audio(result)),
        _field("Tools", "; ".join(_tool_calls(result)) or "none"),
        _field("Timings", _timings(result)),
        _field("Errors", "\n".join(result.errors)) if result.errors else "",
    ]
    return "\n".join(section for section in sections if section)


def _field(label: str, value: str) -> str:
    lines = value.splitlines() or [""]
    padding = " " * (LABEL_WIDTH + 1)
    return "\n".join(
        [f"{label:<{LABEL_WIDTH}} {lines[0]}", *(padding + line for line in lines[1:])]
    )


def _block(title: str, body: str) -> str:
    return f"\n{title}\n{body}" if body.strip() else ""


def _transcript(result: AgentResult) -> str:
    transcript = result.transcript
    if transcript is None:
        return ""
    segments = [
        f"{segment.start:05.1f}–{segment.end:05.1f}  {segment.text.strip()}"
        for segment in transcript.segments
    ]
    header = f'"{transcript.text}" ({transcript.duration_s:.1f} s)'
    return _field("Transcript", "\n".join([header, *segments]))


def _intent(result: AgentResult) -> str:
    intent = result.intent or "unknown"
    return (
        f"{intent} · {describe_constraints(result.constraints)}" if result.constraints else intent
    )


def _mode(result: AgentResult) -> str:
    parts = ["degraded (rule-based)" if result.degraded else "LLM"]
    if result.fallback_used:
        parts.append("template answer")
    if result.critic is not None:
        parts.append("critic passed" if result.critic.passed else "critic failed")
    return " · ".join(parts)


def _table(rows: list[ComparisonRow]) -> str:
    if not rows:
        return ""
    header = (
        f"{'#':>2}  {'Product':<{PRODUCT_WIDTH}} {'Price':>8} {'Live':>8} {'$/oz':>6} "
        f"{'Rating':<14} {'Ingredients / attributes':<{ATTRIBUTES_WIDTH}} Citations"
    )
    lines = [_INDENT + header] + [_INDENT + _row(row) for row in rows]
    return _block("Comparison", "\n".join(lines))


def _row(row: ComparisonRow) -> str:
    live = f"${row.live_price:.2f}" if row.live_price is not None else _MISSING
    per_oz = f"{row.price_per_oz:.2f}" if row.price_per_oz is not None else _MISSING
    flags = " (over budget)" if row.over_budget else ""
    flags += " (price conflict)" if row.price_conflict else ""
    rating = f"{row.rating:.1f} ({row.rating_count:,})"
    return (
        f"{row.rank:>2}  {_clip(row.product, PRODUCT_WIDTH):<{PRODUCT_WIDTH}} "
        f"{'$' + format(row.price, '.2f'):>8} {live:>8} {per_oz:>6} {rating:<14} "
        f"{_clip(row.ingredients_or_attributes, ATTRIBUTES_WIDTH):<{ATTRIBUTES_WIDTH}} "
        f"{', '.join(row.citations)}{flags}"
    )


def _citations(result: AgentResult) -> str:
    lines = [
        f"{_INDENT}[{citation.id}] {citation.title}" + (f"  {citation.url}" if citation.url else "")
        for citation in result.citations
    ]
    return _block("Citations", "\n".join(lines))


def _audio(result: AgentResult) -> str:
    if result.audio_path is None:
        return "not spoken"
    seconds = f" ({result.audio_seconds:.1f} s)" if result.audio_seconds is not None else ""
    return f"{result.audio_path}{seconds}"


def _tool_calls(result: AgentResult) -> Iterable[str]:
    for call in result.tool_calls:
        cache = " cached" if call.cache_hit else ""
        yield f"{call.tool} {call.latency_ms} ms {call.status}{cache} ({call.result_count} results)"


def _timings(result: AgentResult) -> str:
    steps = [f"{step.node} {step.duration_ms} ms" for step in result.trace]
    return " · ".join([*steps, f"total {result.total_ms} ms"])


def _clip(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"
