"""Sidebar cards rendered with ``st.html``: brand, models, tools, live check, thread, scores.

Below the brand line, each builder returns one sidebar section: a small grey heading (with a
status chip where the section has one) over a white card. Text is escaped with
``cards.html_text``; icons are the Solar masks on flat tiles from ``cards.tile_html``. Styles
live in ``styles.APP_CSS`` (``sa-sb-`` and ``sa-chip`` classes). The sidebar's two buttons
stay ``st.button`` widgets: ``components`` puts each one in a keyed container after the
matching card, and the stylesheet places it inside the card (the models card's source row,
the tools card's last row, the conversation card's foot), so the cards leave room for them.
The note of the "Model API" dialog is built here too.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from shopagent.app import eval_reports as reports
from shopagent.app import icons
from shopagent.app import view_models as vm
from shopagent.app.cards import Tint, html_text, pick_proofagent_runs, tile_html
from shopagent.app.model_switch import KeySource
from shopagent.config import Settings
from shopagent.mcp_server.web_tool import GEMINI_SEARCH_PROVIDER, SERPER_PROVIDER
from shopagent.schemas import ToolSpec

BRAND_NAME: Final = "Voice Shopping Assistant"
PROVIDER_LABELS: Final[Mapping[str, str]] = {
    SERPER_PROVIDER: "Serper",
    GEMINI_SEARCH_PROVIDER: "Gemini Google Search",
}
RULE_BASED_HELP: Final = (
    "No LLM key is configured or DEGRADED_MODE=1: routing, planning and answers use "
    "deterministic rules and grounded templates."
)
KEY_SOURCES: Final[Mapping[KeySource, str]] = {
    "env": "Key from .env",
    "saved": "Key saved on this computer",
    "session": "Key for this session",
}
"""Where the key in use comes from (``model_switch.key_source``); never any part of the key."""
REMEMBER_NOTE: Final = (
    "Saved to the .env file on this computer, which is never uploaded to GitHub. "
    "Applying starts a new conversation."
)
SESSION_NOTE: Final = (
    "Used for this browser session only and never saved. Applying starts a new conversation."
)
MCP_HINT_STATES: Final = frozenset({"unreachable", "offline"})
NO_RESULTS: Final = "No results yet. The Evaluation tab shows how to run the suites."
MAX_LABEL_CHARS: Final = 90  # a tool description as shown (CSS ellipsises it further)
MAX_DESCRIPTION_CHARS: Final = 280  # the same description on hover


def _one_line(text: str, limit: int) -> str:
    """Collapse whitespace and cut ``text`` to ``limit`` characters (ellipsis when cut)."""
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _chip(label: str, tone: vm.Tone, hint: str | None = None) -> str:
    """A small status pill for a section heading (``sa-chip--<tone>`` colours it)."""
    title = f' title="{html_text(hint)}"' if hint else ""
    return (
        f'<span class="sa-chip sa-chip--{tone}"{title}><i aria-hidden="true"></i>'
        f"{html_text(label)}</span>"
    )


def _section(title: str, body: str, chip: str = "") -> str:
    """A sidebar section: the heading (and its chip) over ``body``."""
    return (
        f'<section class="sa-sb-sec"><h2 class="sa-sb-head"><span>{html_text(title)}</span>'
        f"{chip}</h2>{body}</section>"
    )


def _row(
    icon: str, tint: Tint, label: str, value: str, hover: str | None = None, *, wrap: bool = False
) -> str:
    """A card row: an icon tile, a small label and the value.

    The value stays on one line and is ellipsised (full text on hover); with ``wrap`` it
    wraps instead, for a status sentence that must be read whole.
    """
    shown = (
        f'<b class="sa-sb-wrap">{html_text(value)}</b>'
        if wrap
        else f'<b class="sa-ell" title="{html_text(hover or value)}">{html_text(value)}</b>'
    )
    return (
        f'<div class="sa-sb-row">{tile_html(icon, tint)}'
        f'<div class="sa-sb-text"><small>{html_text(label)}</small>{shown}</div></div>'
    )


# --------------------------------------------------------------------------- sections


def brand_html() -> str:
    """The brand line at the top of the sidebar: a dark tile with the logo, then the name."""
    return (
        f'<div class="sa-sb-brand"><span class="sa-sb-mark">{icons.icon_html("brand")}</span>'
        f"<span>{html_text(BRAND_NAME)}</span></div>"
    )


def _speech_summary(settings: Settings) -> str:
    """Which ASR and TTS models are configured."""
    voice = (
        f"{settings.tts_model} ({settings.tts_voice})"
        if settings.tts_provider == "gemini"
        else f"macOS say ({settings.say_voice})"
    )
    return f"Whisper {settings.asr_model} in, {voice} out"


def models_card_html(settings: Settings, source: KeySource = "env") -> str:
    """The configured language, embedding and speech models; flags rule-based mode.

    The last row names where the key comes from and leaves its right end for "Configure".
    """
    rows = (
        _row(
            "llm",
            "lilac",
            "Language model",
            settings.llm_model,
            f"{settings.llm_model} ({settings.llm_provider})",
        ),
        _row("embeddings", "mint", "Embeddings", settings.embedding_model),
        _row("speech", "peach", "Speech", _speech_summary(settings)),
        f'<div class="sa-sb-cfg"><span>{html_text(KEY_SOURCES[source])}</span></div>',
    )
    rule_based = settings.degraded_mode or not settings.has_llm_credentials
    chip = _chip("Rule-based mode", "warning", RULE_BASED_HELP) if rule_based else ""
    return _section("Models", f'<div class="sa-sb-card">{"".join(rows)}</div>', chip)


def dialog_note_html(*, remember: bool) -> str:
    """The green note of the "Model API" dialog: where the choice is kept."""
    text = REMEMBER_NOTE if remember else SESSION_NOTE
    tile = tile_html("critic-ok", "mint")
    return f'<div class="sa-dlg-note">{tile}<span>{html_text(text)}</span></div>'


def _tool_row(tool: ToolSpec) -> str:
    """A tool's name in a lilac tag, then the start of its description (more on hover)."""
    shown = _one_line(tool.description, MAX_LABEL_CHARS)
    hover = _one_line(tool.description, MAX_DESCRIPTION_CHARS)
    return (
        f'<div class="sa-sb-tool"><code class="sa-tool">{html_text(tool.name)}</code>'
        f'<span class="sa-ell" title="{html_text(hover)}">{html_text(shown)}</span></div>'
    )


def tools_card_html(status: vm.McpStatus) -> str:
    """MCP connection state, one row per discovered tool, then the endpoint.

    The endpoint row is always last and leaves room on the right for "Check again".
    """
    badge = vm.mcp_badge(status)
    tools = "".join(_tool_row(tool) for tool in status.tools)
    hint = (
        '<p class="sa-sb-hint">Start the server with <code>make mcp</code>, then check again.</p>'
        if status.state in MCP_HINT_STATES
        else ""
    )
    _, _, address = status.url.rpartition("://")
    endpoint = (
        f'<div class="sa-sb-ep"><span class="sa-ell" title="{html_text(status.url)}">'
        f"{html_text(address)}</span></div>"
    )
    return _section(
        "Tools (MCP)",
        f'<div class="sa-sb-card">{tools}{hint}{endpoint}</div>',
        _chip(badge["label"], badge["tone"]),
    )


def live_check_html(provider: str | None, guardrail: str | None = None) -> str:
    """Whether answers check live prices (and with which service), and the guardrail."""
    value = (
        f"On, {PROVIDER_LABELS.get(provider, provider)}"
        if provider
        else f"Off, catalog prices from {vm.CATALOG_YEAR}"
    )
    rows = _row("live", "sky", "Live web check", value, wrap=True)
    if guardrail is not None:
        rows += _row("critic-ok", "mint", "Runtime guardrail", guardrail, wrap=True)
    return _section("Answer options", f'<div class="sa-sb-card">{rows}</div>')


def conversation_html(thread_id: str, turn_count: int) -> str:
    """The current thread and its length; the card's foot is left for "New conversation"."""
    noun = "turn" if turn_count == 1 else "turns"
    return _section(
        "Conversation",
        '<div class="sa-sb-card sa-sb-card--button"><div class="sa-sb-conv">'
        f'<b class="sa-ell" title="{html_text(thread_id)}">Thread {html_text(thread_id)}</b>'
        f"<small>{turn_count} {noun}</small></div></div>",
    )


def _out_of_ten(run: reports.ProofAgentSummary | None) -> str:
    score = run["final_score_pct"] if run else None
    return vm.MISSING if score is None else f"{score / 10:.2f}"


def _scenarios(suite: reports.ScenarioSummary | None) -> str:
    """Passed over executed (total minus skipped) scenario cases."""
    if suite is None or suite["total"] is None:
        return vm.MISSING
    return f"{suite['passed'] or 0}/{suite['total'] - (suite['skipped'] or 0)}"


def eval_stats_html(summary: reports.EvalSummary | None) -> str:
    """Three numbers from the newest reports: text and voice jury scores, scenarios passed.

    Text is the newest text-mode ProofAgent run, or the newest run of any kind when no
    text-mode run exists. Missing values show as a dash; with none at all the section
    points to the Evaluation tab instead.
    """
    stats = (vm.MISSING, vm.MISSING, vm.MISSING)
    if summary is not None:
        text, voice = pick_proofagent_runs(summary["proofagent_runs"])
        stats = (
            _out_of_ten(text or summary["proofagent"]),
            _out_of_ten(voice),
            _scenarios(summary["scenarios"]),
        )
    if all(value == vm.MISSING for value in stats):
        body = f'<div class="sa-sb-card"><p class="sa-sb-empty">{html_text(NO_RESULTS)}</p></div>'
    else:
        body = (
            '<div class="sa-sb-stats">'
            + "".join(
                f"<div><b>{html_text(value)}</b><small>{label}</small></div>"
                for value, label in zip(stats, ("Text", "Voice", "Scenarios"), strict=True)
            )
            + "</div>"
        )
    return _section("Latest evaluation", body)
