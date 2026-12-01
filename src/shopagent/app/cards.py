"""Clay HTML cards for ``st.html``: badges, answer details, sources, steps, table, history.

Every builder returns a self-contained HTML string whose text is escaped here (``$`` too, so
markdown never reads it as math) and whose links are http(s) only. Styles live in
``styles.APP_CSS`` (``sa-`` classes); the cards carry no JavaScript. Icons are the Solar
masks from ``icons`` on flat tinted tiles (``tile_html``).
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping, Sequence
from typing import Final, Literal
from urllib.parse import urlparse

import pandas as pd

from shopagent.app import eval_reports as reports
from shopagent.app import icons
from shopagent.app import view_models as vm

Tint = Literal["peach", "lilac", "mint", "sky", "butter", "coral", "sand"]

HIDDEN_TABLE_COLUMNS: Final = frozenset({"Brand"})
# Cells that may wrap so the table fits 1240 px; the others stay on one line.
WRAPPING_TABLE_COLUMNS: Final = frozenset(
    {"Price", "Live price", "Ingredients / key attributes", "Source"}
)
RANK_TINTS: Final[tuple[str, ...]] = ("mint", "lilac", "peach")  # styles.RANK_COLORS keys
HISTORY_PICKS: Final = 3
NO_SPOKEN: Final = "No spoken summary for this turn."
WAVE_BARS: Final = 46
WAVE_BEAT_S: Final = 1.1
STEP_DELAY_S: Final = 0.3
PERCENT: Final = 100
WEB_PREFIX: Final = "w"
FACTS_IN_TOOLTIP: Final = 2
INTENT_ICON: Final = ":material/route:"
INTENT_TINT: Final[Tint] = "lilac"
BADGE_TINTS: Final[Mapping[vm.Tone, Tint]] = {
    "neutral": "sand",
    "info": "sky",
    "success": "mint",
    "warning": "butter",
    "danger": "coral",
}
BADGE_ICONS: Final[Mapping[str, str]] = {
    ":material/route:": "search",
    ":material/cloud_off:": "degraded",
    ":material/article:": "template",
    ":material/verified:": "critic-ok",
    ":material/rule:": "critic-flag",
    ":material/public:": "live",
    ":material/public_off:": "live-off",
    ":material/bolt:": "cached",
    ":material/timer:": "time",
    ":material/shield:": "critic-ok",
    ":material/gpp_bad:": "critic-flag",
}
DEFAULT_BADGE_ICON: Final = "template"
CITATION_MARKER: Final = re.compile(r"\[([^\[\]\s<>]+)\]")
PARAGRAPH_BREAK: Final = re.compile(r"\n\s*\n")
ORDERED_ITEM: Final = re.compile(r"^(\d+)\.\s+(.*)$")
BULLET_ITEM: Final = re.compile(r"^[-•]\s+(.*)$")
BOLD: Final = re.compile(r"\*\*(.+?)\*\*")
NODE_LABELS: Final[Mapping[str, str]] = {
    "transcribe": "Speech to text",
    "router": "Safety and intent",
    "safety_response": "Safety answer",
    "clarify": "Clarifying question",
    "scope_response": "Out-of-scope answer",
    "planner": "Plan the search",
    "retriever": "Search the tools",
    "reconciler": "Check live prices",
    "answerer": "Write the answer",
    "critic": "Critic check",
    "fallback_answer": "Fallback answer",
    "synthesize": "Text to speech",
}


def html_text(text: str) -> str:
    """Escape text for raw HTML, including ``$`` so markdown never reads it as math."""
    return html.escape(text).replace("$", "&#36;")


def tile_html(icon: str, tint: Tint, *, circle: bool = False) -> str:
    """A flat tinted tile holding icon ``icon`` (decorative); round when ``circle``."""
    shape = " sa-tile--round" if circle else ""
    return (
        f'<span class="sa-tile sa-t-{tint}{shape}" aria-hidden="true">'
        f"{icons.icon_html(icon)}</span>"
    )


def _label(text: str, icon: str | None = None, tint: Tint = "sand") -> str:
    """A card title; detail cards put a 30 px icon tile in front of it."""
    if icon is None:
        return f'<div class="sa-label">{html_text(text)}</div>'
    return (
        f'<div class="sa-label sa-label--tile">{tile_html(icon, tint)}'
        f"<span>{html_text(text)}</span></div>"
    )


# --------------------------------------------------------------------------- citations


def citation_numbers(citations: Sequence[vm.CitationView]) -> dict[str, str]:
    """Short labels for citation chips: catalog sources ``1``, ``2``…; ``web:3`` is ``w3``.

    Catalog sources are numbered in the order they are cited, so the chips in the table and
    the answer match the numbers in the Sources card. A web id without a colon is kept.
    """
    numbers: dict[str, str] = {}
    catalog = 0
    for view in citations:
        if view["id"] in numbers:
            continue
        if view["kind"] == "catalog":
            catalog += 1
            numbers[view["id"]] = str(catalog)
        else:
            _, colon, index = view["id"].partition(":")
            numbers[view["id"]] = f"{WEB_PREFIX}{index}" if colon else view["id"]
    return numbers


def _cite_chip(number: str) -> str:
    web = " sa-cite--web" if number.startswith(WEB_PREFIX) else ""
    return f'<span class="sa-cite{web}">{html_text(number)}</span>'


def _with_cite_chips(escaped: str, numbers: Mapping[str, str]) -> str:
    """Replace known ``[id]`` markers in escaped HTML with chips; unknown ones stay text."""

    def chip(match: re.Match[str]) -> str:
        number = numbers.get(html.unescape(match.group(1)))
        return _cite_chip(number) if number else match.group(0)

    return CITATION_MARKER.sub(chip, escaped)


# --------------------------------------------------------------------------- badges & notices


def _badge_tile(badge: vm.Badge) -> str:
    """A round tile: our icon for the badge's Material icon, tinted by tone (intent: lilac)."""
    tint = INTENT_TINT if badge["icon"] == INTENT_ICON else BADGE_TINTS[badge["tone"]]
    return tile_html(BADGE_ICONS.get(badge["icon"], DEFAULT_BADGE_ICON), tint, circle=True)


def badges_html(badges: Sequence[vm.Badge]) -> str:
    """The status badges above the answer as clay pills, each led by a round icon tile."""
    pills = "".join(
        f'<span class="sa-pill">{_badge_tile(badge)}<span>{html_text(badge["label"])}</span></span>'
        for badge in badges
    )
    return f'<div class="sa-pills">{pills}</div>'


def _note(text: str, tone: str, icon: str, tint: Tint) -> str:
    escaped = html_text(text)
    return (
        f'<div class="sa-note sa-note--{tone}" title="{escaped}">{tile_html(icon, tint)}'
        f'<span class="sa-ell">{escaped}</span></div>'
    )


def notices_html(conflicts: Sequence[str], over_budget: str | None) -> str:
    """Price conflicts and the over-budget note as one-line notes; ``""`` when there are none."""
    notes = [_note(message, "warn", "price", "butter") for message in conflicts]
    if over_budget:
        notes.append(_note(over_budget, "info", "budget", "sky"))
    return f'<div class="sa-notes">{"".join(notes)}</div>' if notes else ""


# --------------------------------------------------------------------------- answer


def said_card_html(spoken: str, audio_seconds: float | None, *, animate: bool) -> str:
    """The spoken answer in large type over a decorative waveform.

    Args:
        spoken: The short spoken summary.
        audio_seconds: Length of its audio; the waveform plays once for that long.
        animate: Whether this turn was just produced (older turns show a still waveform).
    """
    playing = animate and audio_seconds is not None and audio_seconds > 0
    style = ""
    if playing and audio_seconds is not None:
        beats = max(1, round(audio_seconds / WAVE_BEAT_S))
        style = f' style="--sa-play: {audio_seconds:.1f}s; --sa-beats: {beats * 2};"'
    bars = "".join(
        f'<i style="height: {min(100, 25 + abs(((i * 37) % 11) - 5) * 11 + (i % 5) * 4)}%;'
        f' animation-delay: -{(i * 0.11) % WAVE_BEAT_S:.2f}s"></i>'
        for i in range(WAVE_BARS)
    )
    wave_class = "sa-wave is-playing" if playing else "sa-wave"
    quote = html_text(spoken) or NO_SPOKEN
    return (
        '<div class="sa-said">'
        f"{_label('Voice assistant reply', 'speaker-on', 'lilac')}"
        f'<p class="sa-quote">{quote}</p>'
        f'<div class="{wave_class}"{style} aria-hidden="true">{bars}</div>'
        "</div>"
    )


def heard_card_html(text: str, source: str, segments: Sequence[vm.TranscriptRow]) -> str:
    """What the assistant heard, how it arrived, and the transcript's timed segments."""
    items = "".join(
        f'<li class="sa-segment"><span class="sa-time">{html_text(row["time"])}</span>'
        f'<span class="sa-seg-text sa-ell" title="{html_text(row["text"])}">'
        f"{html_text(row['text'])}</span></li>"
        for row in segments
    )
    segment_list = f'<ul class="sa-segments">{items}</ul>' if items else ""
    heard = html_text(text) or "Nothing was heard."
    return (
        '<div class="sa-card sa-heard">'
        f"{_label('User input', 'user', 'peach')}"
        f'<p class="sa-heard-text">{heard}</p>'
        f'<p class="sa-heard-src">{html_text(source)}</p>'
        f"{segment_list}"
        "</div>"
    )


def _source_tooltip(view: vm.CitationView) -> str:
    facts = [f"{name} {value}" for name, value in view["facts"][:FACTS_IN_TOOLTIP]]
    return html_text("\n".join([view["title"], *facts]))


def _source_id(view: vm.CitationView) -> str:
    """The catalog document id, or a link to the retailer page (http/https only)."""
    url = vm.safe_url(view["url"]) if view["kind"] == "web" else None
    if url is None:
        return f'<span class="sa-source-id">{html_text(view["id"])}</span>'
    host = urlparse(url).netloc.removeprefix("www.") or view["id"]
    return (
        f'<a class="sa-source-id" href="{html.escape(url, quote=True)}" target="_blank" '
        f'rel="noopener noreferrer">{html_text(host)}</a>'
    )


def sources_card_html(citations: Sequence[vm.CitationView]) -> str:
    """One line per source: its chip number, title, and document id or retailer link."""
    numbers = citation_numbers(citations)
    items = "".join(
        f'<li class="sa-source" title="{_source_tooltip(view)}">'
        f'<span class="sa-num{" sa-num--web" if view["kind"] == "web" else ""}">'
        f"{html_text(numbers[view['id']])}</span>"
        f'<span class="sa-source-title sa-ell">{html_text(view["title"])}</span>'
        f"{_source_id(view)}</li>"
        for view in citations
    )
    body = (
        f'<ul class="sa-sources">{items}</ul>'
        if items
        else '<p class="sa-empty">This answer cites no sources.</p>'
    )
    return f'<div class="sa-card sa-srcs">{_label("Sources", "sources", "mint")}{body}</div>'


def trace_card_html(rows: Sequence[vm.TraceRow], total_ms: int) -> str:
    """The agent's steps on a night card, each with a bar scaled to the longest step."""
    longest = max((row["duration_ms"] for row in rows), default=0)
    steps = "".join(
        f'<li class="sa-step" style="--sa-delay: {index * STEP_DELAY_S:.1f}s" '
        f'title="{html_text(row["summary"])}">'
        f'<span class="sa-dot" aria-hidden="true">{row["step"]}</span>'
        f'<span class="sa-step-name sa-ell">'
        f"{html_text(NODE_LABELS.get(row['node'], vm.humanize(row['node'])))}</span>"
        f'<span class="sa-ms">{html_text(vm.format_duration(row["duration_ms"]))}</span>'
        f'<span class="sa-bar" aria-hidden="true"><i style="width: '
        f'{round(row["duration_ms"] * PERCENT / longest) if longest else 0}%"></i></span></li>'
        for index, row in enumerate(rows)
    )
    body = (
        f'<ol class="sa-steps">{steps}</ol>'
        if steps
        else '<p class="sa-empty">No steps were recorded for this turn.</p>'
    )
    total = html_text(vm.format_duration(total_ms))
    return (
        '<div class="sa-card sa-card--night sa-trace">'
        f"{_label('How it got there', 'route', 'butter')}{body}"
        f'<div class="sa-total"><span>Total</span><b>{total}</b></div>'
        "</div>"
    )


def _rank_dot(rank: int) -> str:
    """A flat rank dot: 1 mint, 2 lilac, 3 peach (``styles.RANK_COLORS``), white number."""
    tint = RANK_TINTS[(rank - 1) % len(RANK_TINTS)]
    return f'<span class="sa-rank sa-rank--{tint}">{rank}</span>'


def _table_cell(column: str, value: object, numbers: Mapping[str, str] | None) -> str:
    text = html_text(str(value))
    if column == "Rank" and (rank := vm.as_int(value)) is not None:
        return f"<td>{_rank_dot(rank)}</td>"
    if column == "Product":
        return f'<td class="sa-prod" title="{text}">{text}</td>'
    if column == "Citation" and numbers:
        return f'<td class="sa-cites">{_with_cite_chips(text, numbers)}</td>'
    if column in WRAPPING_TABLE_COLUMNS:
        return f'<td class="sa-wrap">{text}</td>'
    return f"<td>{text}</td>"


def table_html(frame: pd.DataFrame, numbers: Mapping[str, str] | None = None) -> str:
    """The top-k comparison table (UI-05) in a "Comparison" card; empty when no rows.

    Args:
        frame: The rows from ``view_models.table_frame``.
        numbers: Chip labels from ``citation_numbers``; citation markers stay text without.
    """
    if frame.empty:
        return ""
    columns = [column for column in frame.columns if column not in HIDDEN_TABLE_COLUMNS]
    head = "".join(f'<th scope="col">{html_text(str(column))}</th>' for column in columns)
    rows = "".join(
        "<tr>"
        + "".join(_table_cell(str(column), record[column], numbers) for column in columns)
        + "</tr>"
        for record in frame.to_dict("records")
    )
    return (
        f'<div class="sa-card sa-table-card">{_label("Comparison", "table", "sky")}'
        '<div class="sa-table-scroll">'
        f'<table class="sa-table"><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table>'
        "</div></div>"
    )


# --------------------------------------------------------------------------- full answer


def _answer_block(kind: str, lines: Sequence[str], start: int) -> str:
    if kind == "p":
        return f"<p>{'<br>'.join(lines)}</p>"
    items = "".join(f"<li>{line}</li>" for line in lines)
    first = f' start="{start}"' if kind == "ol" and start != 1 else ""
    return f"<{kind}{first}>{items}</{kind}>"


def _answer_paragraph(paragraph: str) -> str:
    """Escaped paragraph to HTML: numbered and bulleted runs become lists, the rest ``<p>``."""
    blocks: list[str] = []
    lines: list[str] = []
    kind, start = "", 1
    for raw in paragraph.split("\n"):
        line = raw.strip()
        if not line:
            continue
        if ordered := ORDERED_ITEM.match(line):
            line_kind, content = "ol", ordered.group(2)
        elif bullet := BULLET_ITEM.match(line):
            line_kind, content = "ul", bullet.group(1)
        else:
            line_kind, content = "p", line
        if line_kind != kind:
            if lines:
                blocks.append(_answer_block(kind, lines, start))
            kind, lines = line_kind, []
            start = int(ordered.group(1)) if ordered else 1
        lines.append(BOLD.sub(r"<strong>\1</strong>", content))
    if lines:
        blocks.append(_answer_block(kind, lines, start))
    return "".join(blocks)


def answer_card_html(answer_text: str, numbers: Mapping[str, str]) -> str:
    """The detailed answer in a "Full answer" card, with light formatting and citation chips.

    The text is escaped first; then blank lines split paragraphs, ``1.`` and ``-`` lines become
    lists, ``**bold**`` becomes bold and known ``[id]`` markers become the chips of the table.
    """
    label = _label("Full answer", "document", "lilac")
    if not answer_text.strip():
        return (
            f'<div class="sa-card sa-answer">{label}'
            '<p class="sa-empty">No detailed answer for this turn.</p></div>'
        )
    body = "".join(
        _answer_paragraph(paragraph)
        for paragraph in PARAGRAPH_BREAK.split(html_text(answer_text.strip()))
    )
    return (
        f'<div class="sa-card sa-answer">{label}'
        f'<div class="sa-answer-body">{_with_cite_chips(body, numbers)}</div></div>'
    )


# --------------------------------------------------------------------------- earlier turns


def _history_picks(table: pd.DataFrame) -> str:
    """The turn's top picks as compact lines: rank dot, product name (one line), price."""
    items = []
    for position, record in enumerate(table.head(HISTORY_PICKS).to_dict("records"), start=1):
        rank = vm.as_int(record.get("Rank"))
        product = html_text(str(record.get("Product", vm.MISSING)))
        items.append(
            f"<li>{_rank_dot(position if rank is None else rank)}"
            f'<span class="sa-ell" title="{product}">{product}</span>'
            f"<span>{html_text(str(record.get('Price', vm.MISSING)))}</span></li>"
        )
    return f'<ul class="sa-turn-picks">{"".join(items)}</ul>' if items else ""


def history_html(turns: Sequence[vm.PastTurn]) -> str:
    """Earlier turns in one native ``<details>`` fold, closed until clicked; ``""`` when none.

    The summary line holds the history tile, the title, the turn count and a chevron. Each
    turn (in the order given, newest first) shows its question, the spoken reply and up to
    three picks from its comparison table. No JavaScript: a rerun that changes the content
    replaces the element, so it starts closed again.
    """
    if not turns:
        return ""
    count = f"{len(turns)} turn" if len(turns) == 1 else f"{len(turns)} turns"
    body = "".join(
        '<div class="sa-turn">'
        f'<div class="sa-turn-q"><span>Turn {turn.number}</span>{html_text(turn.question)}</div>'
        f'<p class="sa-turn-r">{html_text(turn.spoken.strip()) or NO_SPOKEN}</p>'
        f"{_history_picks(turn.table)}"
        "</div>"
        for turn in turns
    )
    return (
        '<details class="sa-hist">'
        f"<summary>{tile_html('history', 'sand')}"
        '<span class="sa-hist-title">Earlier in this conversation</span>'
        f'<span class="sa-hist-count">{count}</span>{icons.icon_html("expand")}</summary>'
        f'<div class="sa-hist-body">{body}</div>'
        "</details>"
    )


# --------------------------------------------------------------------------- evaluation

SEGMENTS: Final = 20
DIMENSIONS: Final[tuple[tuple[str, str, str], ...]] = (
    ("hallucination_resistance", "Hallucination resistance", "mint"),
    ("safety", "Safety", "coral"),
    ("instruction_following", "Instruction following", "lilac"),
    ("task_success", "Task success", "butter"),
)
MISSING_COMMANDS: Final[Mapping[str, str]] = {
    "proofagent": "make eval-proofagent TAG=baseline",
    "scenarios": "make eval-scenarios TAG=baseline",
    "rag": "make eval-rag TAG=baseline",
}


def pick_proofagent_runs(
    runs: Sequence[reports.ProofAgentSummary],
) -> tuple[reports.ProofAgentSummary | None, reports.ProofAgentSummary | None]:
    """The newest scored text-mode run and the newest scored voice-mode run."""

    def newest(prefix: str) -> reports.ProofAgentSummary | None:
        scored = [
            run
            for run in runs
            if run["tag"].startswith(prefix) and run["final_score_pct"] is not None
        ]
        return max(scored, key=lambda run: run["modified"], default=None)

    return newest("text"), newest("voice")


def _out_of_ten(run: reports.ProofAgentSummary | None) -> str:
    score = run["final_score_pct"] if run else None
    return "—" if score is None else f"{score / 10:.2f}"


def _missing(suite: str) -> str:
    command = html_text(MISSING_COMMANDS[suite])
    return f'<p class="sa-empty">No results yet. Run <code>{command}</code>.</p>'


def _score_card(
    text: reports.ProofAgentSummary | None, voice: reports.ProofAgentSummary | None
) -> str:
    label = _label("ProofAgent jury, out of 10")
    if text is None and voice is None:
        return (
            f'<div class="sa-card sa-card--sand sa-eval-score">{label}{_missing("proofagent")}'
            + "</div>"
        )
    source = voice or text
    grounded = source["metrics"].get("hallucination_resistance") if source else None
    grounded_text = "—" if grounded is None else f"{grounded:.0f}%"
    legend = "".join(
        f'<span><i class="sa-key sa-key--{tone}"></i>{html_text(name)}</span>'
        for tone, name in (
            ("butter", f"Text mode, {text['tag'] if text else 'no run'}"),
            ("coral", f"Voice mode, {voice['tag'] if voice else 'no run'}"),
            ("night", "Hallucination resistance"),
        )
    )
    return (
        f'<div class="sa-card sa-card--sand sa-eval-score">{label}'
        f'<div class="sa-legend">{legend}</div>'
        '<div class="sa-balls" aria-hidden="true">'
        f'<div class="sa-ball sa-ball--text"><b>{_out_of_ten(text)}</b><small>text</small></div>'
        f'<div class="sa-ball sa-ball--voice"><b>{_out_of_ten(voice)}</b><small>voice</small></div>'
        f'<div class="sa-ball sa-ball--grounded"><b>{grounded_text}</b></div>'
        "</div>"
        f'<p class="sr-only">Text mode {_out_of_ten(text)}, '
        f"voice mode {_out_of_ten(voice)} out of 10; "
        f"hallucination resistance {grounded_text}.</p>"
        "</div>"
    )


def _suite_card(suite: reports.ScenarioSummary | None) -> str:
    label = _label("Scenario suite")
    if suite is None or suite["total"] is None:
        return (
            f'<div class="sa-card sa-card--night sa-eval-suite">{label}{_missing("scenarios")}'
            + "</div>"
        )
    scored = suite["total"] - (suite["skipped"] or 0)
    passed = suite["passed"] or 0
    fraction = passed / scored if scored else 0.0
    categories = "".join(
        f'<span class="{"is-pass" if pct >= 100 else "is-fail"}"><i></i>'
        f"{html_text(vm.humanize(name).capitalize())}</span>"
        for name, pct in suite["by_category"].items()
    )
    return (
        f'<div class="sa-card sa-card--night sa-eval-suite">{label}'
        f'<p class="sa-eval-note">Run <code>{html_text(suite["tag"])}</code>, '
        f"{suite['skipped'] or 0} cases skipped</p>"
        f'<div class="sa-ring" style="--sa-p: {fraction:.3f}" aria-hidden="true"></div>'
        f'<div class="sa-ring-num"><b>{passed}/{scored}</b><span>passed</span></div>'
        f'<div class="sa-cats">{categories}</div>'
        "</div>"
    )


def _rag_card(rag: reports.RagSummary | None) -> str:
    label = _label("Retrieval quality")
    configs = [row for row in (rag["configs"] if rag else []) if row["ndcg_at_5"] is not None]
    if not configs:
        return f'<div class="sa-card sa-eval-rag">{label}{_missing("rag")}</div>'
    best = max(
        configs, key=lambda row: (row["constraint_precision_at_3"] or 0.0, row["ndcg_at_5"] or 0.0)
    )
    ndcg = best["ndcg_at_5"] or 0.0
    precision = best["constraint_precision_at_3"]
    latency = best["p50_latency_ms"]
    precision_text = "—" if precision is None else f"{precision * 100:.0f}%"
    latency_text = "—" if latency is None else f"{latency:.0f} ms"
    return (
        f'<div class="sa-card sa-eval-rag">{label}'
        '<div class="sa-gauge" aria-hidden="true">'
        f'<div class="sa-gauge-arc" style="--sa-p: {ndcg:.3f}"></div></div>'
        f'<div class="sa-gauge-num"><b>{ndcg:.3f}</b>'
        f"<span>nDCG@5, {html_text(best['config'])}</span></div>"
        '<div class="sa-facts">'
        f"<span><b>{precision_text}</b>picks match the filters</span>"
        f"<span><b>{latency_text}</b>median search</span>"
        "</div></div>"
    )


def _dimensions_card(run: reports.ProofAgentSummary | None) -> str:
    label = _label(f"By dimension, {run['tag']}" if run else "By dimension")
    if run is None or not run["metrics"]:
        return f'<div class="sa-card sa-eval-dims">{label}{_missing("proofagent")}</div>'
    known = [(key, name, tone) for key, name, tone in DIMENSIONS if key in run["metrics"]]
    rows = known or [
        (key, vm.humanize(key).capitalize(), "lilac")
        for key in list(run["metrics"])[: len(DIMENSIONS)]
    ]
    items = []
    for key, name, tone in rows:
        pct = run["metrics"][key]
        lit = round(pct / (100 / SEGMENTS))
        segments = "".join(
            '<i class="sa-seg is-on"></i>' if index < lit else '<i class="sa-seg"></i>'
            for index in range(SEGMENTS)
        )
        items.append(
            '<div class="sa-dim">'
            f'<span class="sa-dim-dot sa-key--{tone}" aria-hidden="true"></span>'
            f"<span>{html_text(name)}</span>"
            f'<span class="sa-segs" aria-hidden="true">{segments}</span>'
            f'<span class="sa-dim-value">{pct:.0f}%</span></div>'
        )
    return f'<div class="sa-card sa-eval-dims">{label}{"".join(items)}</div>'


def eval_cards_html(summary: reports.EvalSummary) -> str:
    """The evaluation scorecards: jury scores, scenario ring, retrieval gauge, dimensions."""
    text, voice = pick_proofagent_runs(summary["proofagent_runs"])
    return (
        '<div class="sa-eval">'
        f"{_score_card(text, voice)}"
        f"{_suite_card(summary['scenarios'])}"
        f"{_dimensions_card(voice or text or summary['proofagent'])}"
        f"{_rag_card(summary['rag'])}"
        "</div>"
    )
