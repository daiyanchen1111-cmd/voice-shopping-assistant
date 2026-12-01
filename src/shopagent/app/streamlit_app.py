"""Streamlit entry point of the voice shopping assistant.

Run it with ``make app`` (``streamlit run src/shopagent/app/streamlit_app.py``).

Dependency injection: the agent runner is read from ``st.session_state["runner"]`` (tests
put a fake there); otherwise it is built once per server process with
``shopagent.agent.runner.build_runner()``. Settings can be injected the same way through
``st.session_state["settings"]``. If the runner cannot be built (typically because the MCP
server is down) the page explains the fix instead of showing a traceback.

The "Model API" dialog (sidebar, Models, Configure) uses the same two keys: applied for this
session only, the new settings and runner go into them (``model_switch``). Remembered, they
are also saved to ``.env`` and kept in a process-level override (``_process_override``) that
every session uses until the app restarts. Lookup order: session, process override, ``.env``.
A conversation belongs to the runner it started on, so a session whose runner another tab
replaced starts a new one (``_follow_runner_switch``).

Request flow (the hero, ``hero.py``): the hero sends a typed, recorded or uploaded request as
a component trigger. The run that receives it stores it under ``pending_request`` and reruns;
the next run executes the turn *before* mounting the hero, so the hero keeps its "thinking"
animation on screen meanwhile, then mounts again with the answer. ``handled_requests`` counts
finished requests so the hero knows when to stop thinking (also after a failure).

Streamlit re-executes this script on every interaction, so state that must survive reruns
(thread id, turns, the pending request, MCP discovery) lives in ``st.session_state``.
"""

from __future__ import annotations

import functools
import inspect
import logging
import uuid
from collections.abc import Iterable, MutableMapping
from typing import Final, cast

import streamlit as st
from pydantic import SecretStr, ValidationError

from shopagent.app import cards
from shopagent.app import components as ui
from shopagent.app import eval_reports as reports
from shopagent.app import model_switch as ms
from shopagent.app import view_models as vm
from shopagent.app.hero import (
    TURN_FAILED,
    HeroNotice,
    HeroRejected,
    HeroRequest,
    hero_data,
    mount_hero,
    spoken_answers_on,
)
from shopagent.app.model_config import ModelChoice
from shopagent.app.model_switch import RUNNER_KEY, SETTINGS_KEY
from shopagent.app.styles import CARD_GAP_PX, inject_styles
from shopagent.config import PROJECT_ROOT, Settings, get_settings
from shopagent.interfaces import AgentRunner
from shopagent.logging_utils import REDACTED, redact
from shopagent.mcp_server.toollog import TOOL_LOG_NAME
from shopagent.mcp_server.web_tool import live_search_provider
from shopagent.schemas import AgentResult, ToolSpec

logger = logging.getLogger(__name__)

PAGE_TITLE: Final = "Voice Shopping Assistant"
PAGE_ICON: Final = ":material/graphic_eq:"
TAB_LABELS: Final = ("Assistant", "Evaluation", "Tools and logs")
RUNNER_SPINNER_TEXT: Final = "Starting the assistant: loading models and connecting to tools…"
ENV_PATH: Final = PROJECT_ROOT / ".env"
ENV_TEMPLATE: Final = PROJECT_ROOT / ".env.example"
INPROCESS_ADDRESS: Final = "in-process (this app)"
SWITCH_FAILED: Final = "Couldn't start the assistant with this model: {reason}"

# Session-state keys. ``runner`` and ``settings`` (``RUNNER_KEY``, ``SETTINGS_KEY`` from
# ``model_switch``) are the injection points; ``model_switch.SOURCE_KEY`` marks a session
# override made in the "Model API" dialog.
RUNNER_ERROR_KEY: Final = "runner_error"
THREAD_KEY: Final = "thread_id"
TURNS_KEY: Final = "turns"
PENDING_KEY: Final = "pending_request"
HANDLED_KEY: Final = "handled_requests"
NOTICE_KEY: Final = "hero_notice"
MCP_KEY: Final = "mcp_status"
CONVERSATION_RUNNER_KEY: Final = "conversation_runner"  # the override the thread started on
_UNSET: Final = object()

THREAD_PREFIX: Final = "ui-"
THREAD_ID_CHARS: Final = 8
EVAL_RESULTS_PARTS: Final = ("eval", "results")


# --------------------------------------------------------------------------- session state


def _new_thread_id() -> str:
    """A fresh conversation id, short enough to read aloud in a demo."""
    return f"{THREAD_PREFIX}{uuid.uuid4().hex[:THREAD_ID_CHARS]}"


def _init_state() -> None:
    """Create the per-session state on the first run."""
    st.session_state.setdefault(THREAD_KEY, _new_thread_id())
    st.session_state.setdefault(TURNS_KEY, [])
    st.session_state.setdefault(HANDLED_KEY, 0)


def _thread_id() -> str:
    """The id of the current conversation."""
    return str(st.session_state[THREAD_KEY])


def _turns() -> list[AgentResult]:
    """Every turn of the current conversation, oldest first."""
    return cast(list[AgentResult], st.session_state[TURNS_KEY])


def _start_new_conversation() -> None:
    """Callback: switch to a new thread and forget the previous turns."""
    st.session_state[THREAD_KEY] = _new_thread_id()
    st.session_state[TURNS_KEY] = []


def _forget_tools() -> None:
    """Callback: discover the MCP tools again on the next run."""
    st.session_state.pop(MCP_KEY, None)


def _retry_runner() -> None:
    """Callback: forget a failed runner start so the next run tries again."""
    st.session_state.pop(RUNNER_ERROR_KEY, None)
    _forget_tools()


# --------------------------------------------------------------------------- dependencies


@st.cache_resource(show_spinner=False)
def _process_override() -> dict[str, object]:
    """Settings and runner remembered in the "Model API" dialog, shared by every session.

    Empty until a remembered Apply; holds ``settings`` and ``runner`` until the app restarts.
    """
    return {}


def _session_state() -> MutableMapping[str, object]:
    """``st.session_state`` as the plain mapping ``model_switch`` works on."""
    return cast(MutableMapping[str, object], st.session_state)


def _settings() -> Settings:
    """Settings of this session, else those remembered on this computer, else ``.env``."""
    for source in (st.session_state, _process_override()):
        chosen = source.get(SETTINGS_KEY)
        if isinstance(chosen, Settings):
            return chosen
    return get_settings()


@st.cache_resource(show_spinner=RUNNER_SPINNER_TEXT)
def _default_runner() -> AgentRunner:
    """Build the real agent runner once per server process.

    The import is deferred because the agent stack (LangGraph, Whisper, MCP client) is
    heavy and is not needed when a runner is injected.
    """
    from shopagent.agent.runner import build_runner

    runner: AgentRunner = build_runner()
    return runner


def _chosen_runner() -> object | None:
    """The session's runner, else the remembered one; ``None`` means the default runner."""
    for source in (st.session_state, _process_override()):
        chosen = source.get(RUNNER_KEY)
        if chosen is not None:
            return chosen
    return None


def _resolve_runner() -> tuple[AgentRunner | None, vm.StartupProblem | None]:
    """Return the session's, the remembered or the default runner, or why it failed to start.

    A failure is remembered for the session so later reruns do not repeat a slow failing
    start; the Retry button clears it.
    """
    if (chosen := _chosen_runner()) is not None:
        return cast(AgentRunner, chosen), None
    failure = st.session_state.get(RUNNER_ERROR_KEY)
    if isinstance(failure, vm.StartupProblem):
        return None, failure
    try:
        return _default_runner(), None
    except Exception as exc:  # the UI must explain any startup failure, never crash
        logger.exception("Could not build the agent runner")
        problem = vm.startup_problem(exc)
        st.session_state[RUNNER_ERROR_KEY] = problem
        return None, problem


def _start_over_with_chosen_runner() -> None:
    """A new thread and tool discovery, recorded as started on the runner now chosen.

    The conversation memory lives in the runner, so a thread belongs to one runner.
    """
    _start_new_conversation()
    _forget_tools()
    st.session_state[CONVERSATION_RUNNER_KEY] = _chosen_runner()


def _follow_runner_switch() -> None:
    """Start over when the runner changed outside this session since the thread started.

    A remembered Apply in another tab replaces the runner of every session without its own
    choice. The new runner does not know this thread, so the page would list turns its
    answers cannot refer to. This session's own Apply and reset record their runner, so
    they start over only once.
    """
    recorded = st.session_state.get(CONVERSATION_RUNNER_KEY, _UNSET)
    if recorded is _UNSET:
        st.session_state[CONVERSATION_RUNNER_KEY] = _chosen_runner()
    elif recorded is not _chosen_runner():
        _start_over_with_chosen_runner()


# --------------------------------------------------------------------------- model API dialog


def _saved_settings() -> Settings:
    """Settings kept for every session: remembered on this computer, else ``.env``."""
    saved = _process_override().get(SETTINGS_KEY)
    return saved if isinstance(saved, Settings) else get_settings()


def _base_runner() -> AgentRunner | None:
    """The default runner, whose speech recognizer and prompts a new runner reuses.

    ``None`` when it cannot start (a fresh clone without the MCP server or the index): Apply
    then builds a complete runner instead.
    """
    if isinstance(st.session_state.get(RUNNER_ERROR_KEY), vm.StartupProblem):
        return None  # it failed in this session already; do not wait for it again
    try:
        return _default_runner()
    except Exception as exc:  # Apply must still work
        reason = _scrub(f"{type(exc).__name__}: {exc}", _secrets(get_settings()))
        logger.warning("Default runner unavailable: %s", reason)
        return None


def _build_runner(base: object, settings: Settings) -> AgentRunner:
    """A runner for ``settings``, next to ``base`` when it is a real runner."""
    from shopagent.agent.runner import ShopAgentRunner, build_runner, with_settings

    runner: AgentRunner = (
        with_settings(base, settings)
        if isinstance(base, ShopAgentRunner)
        else build_runner(settings)
    )
    return runner


def _secrets(settings: Settings) -> list[str]:
    """Every key ``settings`` holds: the values of all its ``SecretStr`` fields."""
    values = (getattr(settings, name) for name in type(settings).model_fields)
    return [value.get_secret_value() for value in values if isinstance(value, SecretStr)]


def _scrub(text: str, secrets: Iterable[str]) -> str:
    """``text`` without any of ``secrets``, whatever their format, then redacted.

    ``redact`` only recognises keys by their usual shape; a short or unusual key in effect
    must not reach the page or the log either.
    """
    for secret in sorted({secret.strip() for secret in secrets} - {""}, key=len, reverse=True):
        text = text.replace(secret, REDACTED)
    return redact(text)


def _apply_model(choice: ModelChoice) -> str | None:
    """Dialog callback: put ``choice`` in effect, then start a new conversation.

    The conversation memory lives in the runner, so a new runner means a new thread.

    Returns:
        ``None`` on success, else the message the dialog shows.
    """
    base, saved = _settings(), _saved_settings()
    try:
        message = ms.apply_model(
            choice,
            state=_session_state(),
            process=_process_override(),
            base_settings=base,
            saved_settings=saved,
            base_runner=_base_runner(),
            env_path=ENV_PATH,
            env_template=ENV_TEMPLATE,
            build=_build_runner,
        )
    except Exception as exc:  # explained in the dialog; nothing has changed
        secrets = [*_secrets(base), *_secrets(saved), choice.api_key, choice.google_key]
        reason = _scrub(f"{type(exc).__name__}: {exc}", secrets)
        logger.warning("Could not switch the model: %s", reason)
        return SWITCH_FAILED.format(reason=reason)
    if message is None or message == ms.SHADOWED:  # the choice is in effect
        _start_over_with_chosen_runner()
    return message


def _reset_model() -> None:
    """Dialog callback ("Use .env settings"): drop this session's choice, start over."""
    ms.reset_model(_session_state())
    _start_over_with_chosen_runner()


def _tools_address(settings: Settings) -> str:
    """Where the tools run, as the sidebar and the Tools tab name it."""
    return INPROCESS_ADDRESS if settings.mcp_mode == "inprocess" else settings.mcp_url


# --------------------------------------------------------------------------- tools


def _discover_tools(runner: AgentRunner | None, url: str) -> vm.McpStatus:
    """Ask the runner's toolbox which MCP tools the server advertises."""
    if runner is None:
        return vm.McpStatus(state="offline", url=url)
    toolbox = getattr(getattr(runner, "deps", None), "toolbox", None)
    list_tools = getattr(toolbox, "list_tools", None)
    if not callable(list_tools):
        return vm.McpStatus(state="unknown", url=url)
    # Bypass the toolbox's discovery cache so "Check again" detects a server that went down.
    supports_refresh = "refresh" in inspect.signature(list_tools).parameters
    try:
        specs = list_tools(refresh=True) if supports_refresh else list_tools()
        tools = tuple(spec for spec in specs if isinstance(spec, ToolSpec))
    except Exception as exc:  # discovery failure is a status to show, not a crash
        logger.warning("MCP tool discovery failed: %s", exc)
        return vm.McpStatus(state="unreachable", url=url, error=redact(str(exc)))
    return vm.McpStatus(state="connected", url=url, tools=tools)


def _mcp_status(runner: AgentRunner | None, url: str) -> vm.McpStatus:
    """MCP status, discovered once per runner and session (refreshed on request)."""
    cached = st.session_state.get(MCP_KEY)
    if isinstance(cached, tuple) and cached[0] == id(runner):
        return cast(vm.McpStatus, cached[1])
    status = _discover_tools(runner, url)
    st.session_state[MCP_KEY] = (id(runner), status)
    return status


# --------------------------------------------------------------------------- assistant tab


def _run_pending(runner: AgentRunner | None) -> tuple[bool, HeroNotice | None]:
    """Run the request the hero sent in the previous run, if any.

    Returns:
        Whether a new turn was produced in this run, and an error notice for the hero
        when the turn raised (the runner normally degrades instead of raising).
    """
    pending = st.session_state.pop(PENDING_KEY, None)
    if not isinstance(pending, HeroRequest) or runner is None:
        return False, None
    try:
        result = runner.run(
            text=pending.text,
            audio=pending.audio,
            thread_id=_thread_id(),
            speak=spoken_answers_on(),
        )
    except Exception as exc:  # shown on the page; the hero leaves its thinking state
        logger.exception("Agent turn failed")
        ui.render_run_error(redact(f"{type(exc).__name__}: {exc}"))
        return False, TURN_FAILED
    finally:
        st.session_state[HANDLED_KEY] = int(st.session_state.get(HANDLED_KEY, 0)) + 1
    _turns().append(result)
    return True, None


def _render_answer_grid(
    result: AgentResult, citations: list[vm.CitationView], *, fresh: bool
) -> None:
    """The card grid: the spoken reply over user input and sources, the steps beside them.

    The keyed containers are what ``styles`` stretches so the cards of a row share their
    top and bottom edges.
    """
    main, side = st.columns([2, 1], gap=CARD_GAP_PX)
    with main:
        with st.container(key="said_card"):
            st.html(cards.said_card_html(result.spoken_text, result.audio_seconds, animate=fresh))
            ui.render_audio(result.audio_path)
        heard, sources = st.columns(2, gap=CARD_GAP_PX)
        with heard, st.container(key="heard_card"):
            text, source = vm.request_text(result)
            st.html(cards.heard_card_html(text, source, vm.transcript_rows(result)))
        with sources, st.container(key="sources_card"):
            st.html(cards.sources_card_html(citations))
    with side, st.container(key="trace_card"):
        st.html(cards.trace_card_html(vm.trace_rows(result), result.total_ms))


def _render_answer(result: AgentResult, *, fresh: bool) -> None:
    """The latest turn below the hero: badges, the card grid, notes, table, answer, log."""
    citations = vm.citation_rows(result)
    numbers = cards.citation_numbers(citations)
    with st.container(gap=CARD_GAP_PX):
        ui.render_badges(vm.status_badges(result))
        with st.container(key="answer_grid"):
            _render_answer_grid(result, citations, fresh=fresh)
        ui.render_notices(vm.price_conflict_messages(result), vm.over_budget_note(result))
        if table := cards.table_html(vm.table_frame(result), numbers):
            st.html(table)
        ui.render_answer_details(result.answer_text, numbers)
        with st.container(key="execution"):
            ui.render_execution(
                vm.execution_label(result),
                vm.trace_rows(result),
                vm.tool_call_rows(result),
                vm.critic_summary(result),
                vm.critic_issue_rows(result),
                result.errors,
                vm.guard_rows(result),
            )


def _render_assistant(
    runner: AgentRunner | None,
    problem: vm.StartupProblem | None,
    *,
    live_search: bool,
    has_credentials: bool,
) -> None:
    """The Assistant tab: the hero, then the latest turn and the earlier turns."""
    if problem is not None:
        ui.render_runner_error(problem, _retry_runner)
    fresh, error = _run_pending(runner)
    error = error or st.session_state.pop(NOTICE_KEY, None)
    turns = _turns()
    latest = turns[-1] if turns else None
    request = mount_hero(
        hero_data(
            latest,
            handled=int(st.session_state.get(HANDLED_KEY, 0)),
            live_search=live_search,
            runner_ready=runner is not None,
            speak=spoken_answers_on(),
            fresh=fresh,
            error=error,
            has_credentials=has_credentials,
        )
    )
    if isinstance(request, HeroRejected):
        # Count it as handled so the hero leaves "thinking", and show why on the next run.
        st.session_state[HANDLED_KEY] = int(st.session_state.get(HANDLED_KEY, 0)) + 1
        st.session_state[NOTICE_KEY] = request.notice
        st.rerun()
    if request is not None:
        st.session_state[PENDING_KEY] = request
        st.rerun()
    if latest is None:
        return
    _render_answer(latest, fresh=fresh)
    ui.render_past_turns(vm.past_turns(turns))


# --------------------------------------------------------------------------- other tabs


def _render_evaluation(summary: reports.EvalSummary | None) -> None:
    """The Evaluation tab: scorecards, then the full ProofAgent, scenario and RAG reports."""
    if summary is None:
        ui.render_eval_empty()
        return
    st.html(cards.eval_cards_html(summary))
    with st.expander("Full reports", icon=":material/description:"):
        if proofagent := summary["proofagent"]:
            ui.render_proofagent(proofagent, summary["proofagent_runs"])
        else:
            ui.render_suite_missing("ProofAgent", "make eval-proofagent TAG=baseline")
        if scenarios := summary["scenarios"]:
            ui.render_scenarios(scenarios)
        else:
            ui.render_suite_missing("scenario-suite", "make eval-scenarios TAG=baseline")
        if rag := summary["rag"]:
            ui.render_rag(rag)
        else:
            ui.render_suite_missing("retrieval-evaluation", "make eval-rag TAG=baseline")


def _render_tools(status: vm.McpStatus, settings: Settings) -> None:
    """The Tools and logs tab: tool schemas and the tail of the tool-call log."""
    ui.render_tool_schemas(status)
    log_path = settings.log_dir / TOOL_LOG_NAME
    label = (
        log_path.relative_to(settings.project_root)
        if log_path.is_relative_to(settings.project_root)
        else log_path
    )
    ui.render_tool_log(vm.tool_log_rows(vm.read_tool_log(log_path)), str(label))


# --------------------------------------------------------------------------- page


def main() -> None:
    """Render the whole page for one script run."""
    st.set_page_config(
        page_title=PAGE_TITLE,
        page_icon=PAGE_ICON,
        layout="wide",
        initial_sidebar_state="collapsed",
    )
    inject_styles()
    try:
        settings = _settings()
    except ValidationError as exc:
        ui.render_config_error(redact(str(exc)))
        st.stop()
    _init_state()
    _follow_runner_switch()
    runner, problem = _resolve_runner()
    status = _mcp_status(runner, _tools_address(settings))
    summary = reports.latest_eval_summary(settings.project_root.joinpath(*EVAL_RESULTS_PARTS))
    provider = live_search_provider(settings)
    live_search = provider is not None
    configure = functools.partial(ui.render_model_dialog, settings, _apply_model, _reset_model)

    with st.sidebar:
        ui.render_sidebar_brand()
        source = ms.key_source(_session_state(), _process_override())
        ui.render_model_info(settings, source, configure)
        ui.render_mcp_status(status, _forget_tools)
        ui.render_options(provider, vm.guardrail_label(settings))
        conversation = st.container()
        ui.render_eval_stats(summary)

    assistant, evaluation, tools = st.tabs(list(TAB_LABELS))
    with assistant:
        _render_assistant(
            runner,
            problem,
            live_search=live_search,
            has_credentials=settings.has_llm_credentials,
        )
    with conversation:  # filled after the turn so the turn count is current
        ui.render_conversation(_thread_id(), len(_turns()), _start_new_conversation)
    with evaluation:
        _render_evaluation(summary)
    with tools:
        _render_tools(status, settings)


if __name__ == "__main__":
    main()
