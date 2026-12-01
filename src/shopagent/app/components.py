"""Render components: one function per UI block, fed with view-model data only.

Components never call the agent or read files; ``streamlit_app`` wires them to the runner
and the view models. Text that comes from the agent, the user or the web is escaped before
it reaches markdown or HTML: ``$`` would otherwise start LaTeX math, and web snippets are
untrusted input.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final, cast

import pandas as pd
import streamlit as st

from shopagent.app import cards
from shopagent.app import eval_reports as reports
from shopagent.app import sidebar_cards as sb
from shopagent.app import view_models as vm
from shopagent.app.hero import AUDIO_MIME_TYPES, DEFAULT_AUDIO_MIME
from shopagent.app.model_config import PROVIDERS, ModelChoice
from shopagent.app.model_switch import SHADOWED, KeySource
from shopagent.config import Settings

# Streamlit exports ``ColumnConfig`` only from an internal module, so configs are typed loosely.
ColumnConfigs = dict[str, Any]
EVAL_COMMANDS: Final = (
    "make eval-scenarios TAG=baseline",
    "make eval-rag TAG=baseline",
    "make eval-proofagent TAG=baseline",
    "make eval-proofagent-voice TAG=voice",
)
TRACE_STEP_WIDTH_PX: Final = 56
TRACE_NODE_WIDTH_PX: Final = 150
TRACE_DURATION_WIDTH_PX: Final = 260
SCHEMA_EXPAND_DEPTH: Final = 2  # show the top-level properties of each input schema
CHART_COLOR: Final = "#2A2E33"
CHART_HEIGHT_PX: Final = 260
MAX_LABEL_CHARS: Final = 90
MAX_DESCRIPTION_CHARS: Final = 280
FULL_SCORE_PCT: Final = 100

# The "Model API" dialog: widget keys (prefix model_dialog_) and copy.
DIALOG_TITLE: Final = "Model API"
DIALOG_LEDE: Final = "Choose the model the assistant answers with."
KEEP_KEY_PLACEHOLDER: Final = "Leave empty to keep the current key"
MODEL_PLACEHOLDER: Final = "Model name for this provider"
MODEL_REQUIRED: Final = "Enter a model name for {name}."
PROVIDER_FIELD: Final = "model_dialog_provider"
MODEL_FIELD: Final = "model_dialog_model"
API_KEY_FIELD: Final = "model_dialog_api_key"
GOOGLE_KEY_FIELD: Final = "model_dialog_google_key"
REMEMBER_FIELD: Final = "model_dialog_remember"
KEY_FIELDS: Final = (API_KEY_FIELD, GOOGLE_KEY_FIELD)
DIALOG_MESSAGE: Final = "model_dialog_message"  # what the last Apply returned


# --------------------------------------------------------------------------- text helpers


def _truncate(text: str, limit: int) -> str:
    """Shorten ``text`` to ``limit`` characters, ending with an ellipsis when cut."""
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _label(text: str) -> str:
    """A safe one-line widget label (expanders, buttons)."""
    escaped = vm.md_escape(_truncate(text, MAX_LABEL_CHARS))
    return escaped.replace("[", "\\[").replace("]", "\\]")


# --------------------------------------------------------------------------- page chrome


def render_runner_error(problem: vm.StartupProblem, on_retry: Callable[[], None]) -> None:
    """Explain why the assistant could not start and how to fix it.

    Args:
        problem: The failure with its likely cause and fix command.
        on_retry: Callback that forgets the failure so the next run tries again.
    """
    st.error(
        f"The assistant could not start: {vm.md_escape(problem.message)}",
        icon=":material/error:",
    )
    st.markdown(problem.explanation)
    st.code(problem.command, language="bash")
    st.button("Retry", key="retry_runner", icon=":material/refresh:", on_click=on_retry)


def render_config_error(message: str) -> None:
    """Explain that the settings could not be loaded (the page stops after this)."""
    st.error(
        f"The configuration could not be loaded: {vm.md_escape(message)}",
        icon=":material/settings_alert:",
    )
    st.caption("Compare your .env with .env.example, fix the listed fields and reload.")


def render_run_error(message: str) -> None:
    """Show that a turn failed unexpectedly (the runner normally degrades instead)."""
    st.error(
        f"The assistant could not answer this request: {vm.md_escape(message)}",
        icon=":material/error:",
    )


# --------------------------------------------------------------------------- one turn


def render_badges(badges: Sequence[vm.Badge]) -> None:
    """A row of clay status pills (intent, degraded/fallback mode, critic, live check, time)."""
    st.html(cards.badges_html(badges))


def render_audio(audio_path: str | None) -> None:
    """Audio player for the spoken answer, or a note explaining why there is none.

    The hero plays a fresh answer automatically; this player is for replaying it.
    """
    if not audio_path:
        st.caption("No audio for this answer: speech is off or could not be synthesized.")
        return
    path = Path(audio_path)
    if not path.is_file():
        st.caption("The audio file for this answer is no longer on disk.")
        return
    mime = AUDIO_MIME_TYPES.get(path.suffix.lower(), DEFAULT_AUDIO_MIME)
    st.audio(str(path), format=mime)


def render_notices(conflicts: Sequence[str], over_budget: str | None) -> None:
    """Price-conflict notes and the over-budget note (nothing when there are none)."""
    if notices := cards.notices_html(conflicts, over_budget):
        st.html(notices)


def render_answer_details(answer_text: str, numbers: Mapping[str, str]) -> None:
    """The detailed answer in a card, its citation markers shown as numbered chips.

    Args:
        answer_text: The cited answer.
        numbers: Chip labels from ``cards.citation_numbers``.
    """
    st.html(cards.answer_card_html(answer_text, numbers))


def _trace_columns(max_ms: int) -> ColumnConfigs:
    """Column configuration of the execution timeline."""
    return {
        "step": st.column_config.NumberColumn("Step", width=TRACE_STEP_WIDTH_PX, format="%d"),
        "node": st.column_config.TextColumn("Node", width=TRACE_NODE_WIDTH_PX),
        "duration_ms": st.column_config.ProgressColumn(
            "Duration",
            width=TRACE_DURATION_WIDTH_PX,
            format="%d ms",
            min_value=0,
            max_value=max(max_ms, 1),
        ),
        "summary": st.column_config.TextColumn("Summary", width="large"),
    }


def _tool_call_columns() -> ColumnConfigs:
    """Column configuration of the tool-call table."""
    return {
        "tool": st.column_config.TextColumn("Tool"),
        "status": st.column_config.TextColumn("Status"),
        "latency_ms": st.column_config.NumberColumn("Latency", format="%d ms"),
        "cache": st.column_config.TextColumn("Cache"),
        "results": st.column_config.NumberColumn("Results", format="%d"),
        "sources": st.column_config.TextColumn("Sources"),
        "query": st.column_config.TextColumn("Query", width="large"),
        "error": st.column_config.TextColumn("Error"),
    }


def render_execution(
    label: str,
    steps: Sequence[vm.TraceRow],
    calls: Sequence[vm.ToolCallRow],
    critic: str,
    issues: Sequence[vm.CriticIssueRow],
    errors: Sequence[str],
    guard: Sequence[vm.GuardRow] = (),
) -> None:
    """The collapsible agent-execution log: node timeline, tool calls, guardrail, critic.

    Args:
        label: Expander title, e.g. ``Agent execution: 9 steps in 8.4 s``.
        steps: Timeline rows from ``view_models.trace_rows``.
        calls: Tool-call rows from ``view_models.tool_call_rows``.
        critic: One-sentence critic verdict.
        issues: Critic issues, if any.
        errors: Errors the runner recovered from during the turn.
        guard: ProofAgent Nano checks from ``view_models.guard_rows``.
    """
    with st.expander(_label(label), icon=":material/account_tree:"):
        if steps:
            longest = max(row["duration_ms"] for row in steps)
            st.dataframe(
                pd.DataFrame(list(steps)),
                hide_index=True,
                placeholder=vm.MISSING,
                width="stretch",
                column_config=_trace_columns(longest),
            )
        else:
            st.caption("No steps were recorded for this turn.")
        st.markdown("**Tool calls**")
        if calls:
            st.dataframe(
                pd.DataFrame(list(calls)),
                hide_index=True,
                placeholder=vm.MISSING,
                width="stretch",
                column_config=_tool_call_columns(),
            )
        else:
            st.caption("No tools were called in this turn.")
        st.markdown("**Guardrail checks** (ProofAgent Nano over MCP)")
        if guard:
            st.dataframe(
                pd.DataFrame(list(guard)), hide_index=True, placeholder=vm.MISSING, width="stretch"
            )
        else:
            st.caption("The guardrail is off for this turn (set NANO_KEY to enable it).")
        st.markdown(f"**Critic.** {vm.md_escape(critic)}")
        if issues:
            st.dataframe(
                pd.DataFrame(list(issues)), hide_index=True, placeholder=vm.MISSING, width="stretch"
            )
        if errors:
            st.markdown("**Recovered errors**")
            st.markdown("\n".join(f"- {vm.md_escape(error)}" for error in errors))


def render_past_turns(turns: Sequence[vm.PastTurn]) -> None:
    """Earlier turns of the thread, newest first, in one fold that starts closed."""
    if history := cards.history_html(turns):
        st.html(history)


# --------------------------------------------------------------------------- sidebar


def render_sidebar_brand() -> None:
    """The brand line at the top of the sidebar."""
    st.html(sb.brand_html())


def render_model_info(
    settings: Settings, source: KeySource, on_configure: Callable[[], None]
) -> None:
    """Configured models, the rule-based-mode chip, where the key comes from and "Configure".

    The button sits in the card's source row (``styles`` positions it there); a click calls
    ``on_configure``, which opens the "Model API" dialog.
    """
    with st.container(key="sb_models"):
        st.html(sb.models_card_html(settings, source))
        if st.button("Configure", key="configure_model", type="tertiary"):
            on_configure()


def dialog_choice(values: Mapping[str, object], current: Settings) -> ModelChoice | str:
    """Read the dialog's fields into a ``ModelChoice``.

    A blank model keeps the current model when the provider stays the same; for another
    provider the old model name would not exist, so a blank model is refused. A field the
    chosen provider hides is ignored (the key for Ollama, the extra Google key for Google
    Gemini).

    Args:
        values: Session state, or any mapping of the dialog's widget keys.
        current: The settings in effect (provider and model).

    Returns:
        The choice to apply, or ``MODEL_REQUIRED`` filled in when a new provider has no model.
    """
    name = str(values[PROVIDER_FIELD])
    provider = PROVIDERS[name]

    def text(key: str) -> str:
        return str(values.get(key) or "").strip()

    model = text(MODEL_FIELD)
    if not model and provider != current.llm_provider:
        return MODEL_REQUIRED.format(name=name)
    return ModelChoice(
        provider=provider,
        model=model or current.llm_model,
        api_key=text(API_KEY_FIELD) if provider != "ollama" else "",
        google_key=text(GOOGLE_KEY_FIELD) if provider != "google_genai" else "",
        remember=bool(values.get(REMEMBER_FIELD, True)),
    )


def _forget_typed_keys() -> None:
    """Empty both key fields (allowed in a callback, before the fields are drawn again)."""
    for key in KEY_FIELDS:
        st.session_state[key] = ""


def _provider_changed(current: Settings) -> None:
    """Provider callback: the current model for the provider in effect, else an empty field.

    A model name belongs to one provider, so it is never carried over to another.
    """
    chosen = PROVIDERS[str(st.session_state[PROVIDER_FIELD])]
    st.session_state[MODEL_FIELD] = current.llm_model if chosen == current.llm_provider else ""


def _apply_clicked(current: Settings, on_apply: Callable[[ModelChoice], str | None]) -> None:
    """Apply callback: hand the choice over, keep its outcome for the dialog to show.

    A choice the form refuses (no model for a new provider) changes nothing, and the typed
    keys stay in their fields so the user only adds the model name.
    """
    choice = dialog_choice(cast(Mapping[str, object], st.session_state), current)
    if isinstance(choice, str):
        st.session_state[DIALOG_MESSAGE] = choice
        return
    _forget_typed_keys()
    st.session_state[DIALOG_MESSAGE] = on_apply(choice)


def _reset_clicked(on_reset: Callable[[], None]) -> None:
    """Callback of "Use .env settings"."""
    _forget_typed_keys()
    on_reset()


@st.dialog(DIALOG_TITLE, on_dismiss="rerun")
def render_model_dialog(
    settings: Settings,
    on_apply: Callable[[ModelChoice], str | None],
    on_reset: Callable[[], None],
) -> None:
    """The "Model API" dialog: provider, model, keys and whether to remember them.

    The buttons and the provider work through callbacks, which run before the dialog is
    drawn again, so the key fields can be emptied after Apply and never show a key, and a
    new provider empties the Model field. A successful Apply or
    "Use .env settings" reruns the whole page, which closes the dialog; otherwise the
    message ``on_apply`` returned is shown. Closing the dialog also reruns the page, so the
    sidebar shows the choice in effect.

    Args:
        settings: The settings in effect (current provider and model).
        on_apply: Puts a choice in effect; returns ``None`` or a message to show.
        on_reset: Drops this session's choice and goes back to the ``.env`` settings.
    """
    message = st.session_state.pop(DIALOG_MESSAGE, None)
    names = list(PROVIDERS)
    current = next(
        (name for name, value in PROVIDERS.items() if value == settings.llm_provider), names[0]
    )
    with st.container(key="model_dialog"):
        st.caption(DIALOG_LEDE)
        name = st.selectbox(
            "Provider",
            names,
            index=names.index(current),
            key=PROVIDER_FIELD,
            on_change=_provider_changed,
            args=(settings,),
        )
        provider = PROVIDERS[name]
        # Seeded instead of value=: the provider callback also sets this field, and Streamlit
        # warns about a widget given a default and a Session State value.
        if MODEL_FIELD not in st.session_state:
            st.session_state[MODEL_FIELD] = settings.llm_model
        st.text_input("Model", placeholder=MODEL_PLACEHOLDER, key=MODEL_FIELD)
        if provider != "ollama":
            st.text_input(
                "API key", type="password", placeholder=KEEP_KEY_PLACEHOLDER, key=API_KEY_FIELD
            )
        if provider != "google_genai":
            st.text_input(
                "Google API key (voice and live prices)", type="password", key=GOOGLE_KEY_FIELD
            )
        remember = st.checkbox("Remember on this computer", value=True, key=REMEMBER_FIELD)
        st.html(sb.dialog_note_html(remember=remember))
        if message == SHADOWED:
            st.warning(message, icon=":material/warning:")
        elif message:
            st.error(vm.md_escape(message), icon=":material/error:")
        with st.container(horizontal=True, horizontal_alignment="right"):
            reset = st.button(
                "Use .env settings",
                key="model_dialog_reset",
                on_click=_reset_clicked,
                args=(on_reset,),
            )
            applied = st.button(
                "Apply",
                key="model_dialog_apply",
                type="primary",
                on_click=_apply_clicked,
                args=(settings, on_apply),
            )
    if reset or (applied and message is None):
        st.rerun()


def render_mcp_status(status: vm.McpStatus, on_refresh: Callable[[], None]) -> None:
    """MCP connection state, the tools discovered with ``list_tools()`` and "Check again".

    The button sits in the card's endpoint row (``styles`` positions it there).
    """
    with st.container(key="sb_tools"):
        st.html(sb.tools_card_html(status))
        st.button("Check again", key="refresh_tools", type="tertiary", on_click=on_refresh)


def render_options(provider: str | None, guardrail: str | None = None) -> None:
    """Live price checks and the runtime guardrail (spoken answers are toggled in the hero)."""
    st.html(sb.live_check_html(provider, guardrail))


def render_conversation(
    thread_id: str, turn_count: int, on_new_conversation: Callable[[], None]
) -> None:
    """Current thread id, its length and the New conversation button at the card's foot."""
    with st.container(key="sb_conversation"):
        st.html(sb.conversation_html(thread_id, turn_count))
        st.button(
            "New conversation",
            key="new_conversation",
            on_click=on_new_conversation,
            width="stretch",
        )


def render_eval_stats(summary: reports.EvalSummary | None) -> None:
    """Text and voice jury scores and scenarios passed, linking to the Evaluation tab."""
    st.html(sb.eval_stats_html(summary))


# --------------------------------------------------------------------------- evaluation tab


def render_eval_empty() -> None:
    """Empty state of the Evaluation tab, with the commands that produce results."""
    st.info(
        "No evaluation results in eval/results/ yet. Run a suite from the project root, "
        "then reload this page.",
        icon=":material/science:",
    )
    st.code("\n".join(EVAL_COMMANDS), language="bash")


def render_suite_missing(suite: str, command: str) -> None:
    """Note that one evaluation suite has no report yet, with the command that makes one."""
    st.caption(f"No {suite} report yet. Run `{command}` to create one.")


def _score(value: float | None) -> str:
    """A percentage score for metric tiles."""
    return vm.MISSING if value is None else f"{value:.0f}%"


def render_proofagent(
    latest: reports.ProofAgentSummary, runs: Sequence[reports.ProofAgentSummary]
) -> None:
    """The newest ProofAgent scorecard and, when several runs exist, a side-by-side view."""
    st.subheader("ProofAgent scorecard")
    st.caption(f"Run {latest['tag']}, {latest['modified']}, eval/results/{latest['file']}")
    previous = runs[-2]["final_score_pct"] if len(runs) > 1 else None
    current = latest["final_score_pct"]
    delta = (
        f"{current - previous:+.0f} pts vs {runs[-2]['tag']}"
        if current is not None and previous is not None
        else None
    )
    overall, certification, findings = st.columns(3)
    overall.metric("Overall score", _score(current), delta=delta, border=True)
    certification.metric("Certification", latest["certification"] or vm.MISSING, border=True)
    findings.metric("Findings", len(latest["findings"]), border=True)
    if latest["metrics"]:
        _percent_table(latest["metrics"], "Metric")
    if len(runs) > 1:
        st.markdown("**Runs compared**")
        comparison = reports.proofagent_comparison(runs)
        st.dataframe(
            comparison,
            hide_index=True,
            placeholder=vm.MISSING,
            width="stretch",
            column_config={
                tag: st.column_config.NumberColumn(tag, format="%.0f%%")
                for tag in comparison.columns[1:]
            },
        )
    if latest["findings"]:
        st.markdown("**Top findings**")
        st.dataframe(
            pd.DataFrame(latest["findings"]),
            hide_index=True,
            placeholder=vm.MISSING,
            width="stretch",
            column_config={
                "metric": st.column_config.TextColumn("Metric"),
                "severity": st.column_config.TextColumn("Severity"),
                "headline": st.column_config.TextColumn("Finding", width="large"),
            },
        )
    if latest["summary"]:
        st.markdown(vm.md_escape(latest["summary"]))


def _count(value: int | None) -> str:
    """A case count for metric tiles."""
    return vm.MISSING if value is None else str(value)


def _percent_table(values: Mapping[str, float], label: str) -> None:
    """A two-column table of percentages rendered as progress bars."""
    st.dataframe(
        pd.DataFrame(
            {label: [reports.metric_label(name) for name in values], "Score": list(values.values())}
        ),
        hide_index=True,
        placeholder=vm.MISSING,
        width="stretch",
        column_config={
            "Score": st.column_config.ProgressColumn(
                "Score", format="%.0f%%", min_value=0, max_value=FULL_SCORE_PCT
            )
        },
    )


def render_scenarios(summary: reports.ScenarioSummary) -> None:
    """The scenario-suite outcome: pass rate, failures by pipeline stage, failed cases."""
    st.subheader("Scenario suite")
    st.caption(f"Run {summary['tag']}, {summary['modified']}, eval/results/{summary['file']}")
    cases, passed, skipped, rate = st.columns(4)
    cases.metric("Cases", _count(summary["total"]), border=True)
    passed.metric("Passed", _count(summary["passed"]), border=True)
    skipped.metric("Skipped", _count(summary["skipped"]), border=True)
    rate.metric("Pass rate", _score(summary["pass_rate_pct"]), border=True)
    by_stage = reports.stage_failures(summary["failures_by_stage"])
    if by_stage:
        st.markdown("**Failures by stage** (first failing stage of each case)")
        st.bar_chart(
            pd.DataFrame(by_stage, columns=["Stage", "Failed cases"]),
            x="Stage",
            y="Failed cases",
            x_label="",
            y_label="Failed cases",
            horizontal=True,
            sort=False,
            color=CHART_COLOR,
            height=CHART_HEIGHT_PX,
        )
    if summary["failures"]:
        st.markdown("**Failed cases**")
        st.dataframe(
            pd.DataFrame(summary["failures"]),
            hide_index=True,
            placeholder=vm.MISSING,
            width="stretch",
            column_config={
                "id": st.column_config.TextColumn("Case"),
                "stage": st.column_config.TextColumn("First failing stage"),
                "reason": st.column_config.TextColumn("Reason", width="large"),
            },
        )
    if summary["by_category"]:
        st.markdown("**Pass rate by category**")
        _percent_table(summary["by_category"], "Category")
    if summary["metrics"]:
        st.markdown("**Metrics**")
        st.dataframe(
            pd.DataFrame(
                {
                    "Metric": [reports.metric_label(name) for name in summary["metrics"]],
                    "Value": list(summary["metrics"].values()),
                }
            ),
            hide_index=True,
            placeholder=vm.MISSING,
            width="stretch",
            column_config={"Value": st.column_config.NumberColumn("Value", format="%.3f")},
        )


def _rag_columns() -> ColumnConfigs:
    """Column configuration of the retrieval-evaluation table."""
    number = st.column_config.NumberColumn
    return {
        "config": st.column_config.TextColumn("Retriever"),
        "status": st.column_config.TextColumn("Status"),
        "queries": number("Queries", format="%d"),
        "constraint_precision_at_3": number(
            "Constraint P@3", format="%.2f", help="Share of the top 3 meeting every hard filter."
        ),
        "precision_at_5": number("P@5", format="%.2f", help="LLM-judged relevance of the top 5."),
        "ndcg_at_5": number("nDCG@5", format="%.2f"),
        "empty_rate": number("Empty rate", format="%.2f", help="Queries with no results."),
        "p50_latency_ms": number("p50 latency", format="%.0f ms"),
    }


def render_rag(summary: reports.RagSummary) -> None:
    """Retriever configurations compared on the RAG query set."""
    st.subheader("Retrieval quality")
    k = f", k={summary['k']}" if summary["k"] else ""
    st.caption(f"Run {summary['tag']}{k}, {summary['modified']}, eval/results/{summary['file']}")
    st.dataframe(
        pd.DataFrame(summary["configs"]),
        hide_index=True,
        placeholder=vm.MISSING,
        width="stretch",
        column_config=_rag_columns(),
    )


# --------------------------------------------------------------------------- tools & logs tab


def render_tool_schemas(status: vm.McpStatus) -> None:
    """Every tool discovered on the MCP server with its JSON input schema."""
    st.subheader("Discovered tools")
    st.caption(f"Listed with `list_tools()` from `{status.url}`")
    if not status.tools:
        message = {
            "unreachable": "The MCP server did not answer. Start it with `make mcp`.",
            "offline": "The assistant is not running, so no tools were discovered.",
            "unknown": "This runner does not expose its toolbox, so tools cannot be listed.",
            "connected": "The MCP server advertises no tools.",
        }[status.state]
        st.info(message, icon=":material/build:")
        if status.error:
            st.caption(vm.md_escape(status.error))
        return
    for tool in status.tools:
        with st.container(border=True):
            st.markdown(f"**`{tool.name}`** exposed to the LLM as `{tool.llm_name}`")
            st.caption(vm.md_escape(_truncate(tool.description, MAX_DESCRIPTION_CHARS)))
            st.json(tool.input_schema, expanded=SCHEMA_EXPAND_DEPTH)


def _tool_log_columns() -> ColumnConfigs:
    """Column configuration of the tool-call log table."""
    return {
        "time": st.column_config.TextColumn("Started"),
        "tool": st.column_config.TextColumn("Tool"),
        "status": st.column_config.TextColumn("Status"),
        "latency_ms": st.column_config.NumberColumn("Latency", format="%d ms"),
        "cache": st.column_config.TextColumn("Cache"),
        "results": st.column_config.NumberColumn("Results", format="%d"),
        "sources": st.column_config.TextColumn("Sources"),
        "error": st.column_config.TextColumn("Error"),
    }


def render_tool_log(rows: Sequence[vm.ToolLogRow], log_label: str) -> None:
    """The most recent entries of the MCP tool-call log, newest first.

    Args:
        rows: Formatted log entries, newest first.
        log_label: Where the log lives, as shown to the user (project-relative if possible).
    """
    st.subheader("Recent tool calls")
    st.caption(f"Newest first, from `{log_label}`")
    if not rows:
        st.caption("No tool calls have been logged yet.")
        return
    st.dataframe(
        pd.DataFrame(list(rows)),
        hide_index=True,
        placeholder=vm.MISSING,
        width="stretch",
        column_config=_tool_log_columns(),
    )
