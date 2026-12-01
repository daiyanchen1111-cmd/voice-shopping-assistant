"""Turn runner: the single entry point used by the CLI, the Streamlit UI and ProofAgent.

:class:`ShopAgentRunner` owns the compiled graph and a thread-safe, per-conversation
memory (history, last shown products, last constraints) so follow-ups such as "the
cheapest one" resolve against the previous turn. The memory lives in this process only.
History is stored redacted, and the text of a turn the safety screen refused is not
stored at all, so personal data never reaches the router model in later turns. Every
turn is written to ``logs/runs/<run_id>.json`` (redacted).
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Final, cast
from uuid import uuid4

from langchain_core.runnables import RunnableConfig

from shopagent.agent.deps import AgentDeps
from shopagent.agent.graph import build_graph
from shopagent.agent.llm_gateway import LangChainGateway
from shopagent.agent.state import AgentState
from shopagent.config import Settings, get_settings
from shopagent.errors import ConfigurationError
from shopagent.guardrail import NanoGuard
from shopagent.interfaces import ASREngine, Guardrail, LLMGateway, Toolbox, TTSEngine
from shopagent.llm import PromptLogCallback
from shopagent.logging_utils import JsonlWriter, redact, write_json
from shopagent.prompts import PromptLibrary
from shopagent.schemas import (
    AgentResult,
    Constraints,
    DraftAnswer,
    Evidence,
    Intent,
    ProductHit,
    Turn,
    utc_now,
)
from shopagent.timing import elapsed_ms

logger = logging.getLogger(__name__)

RUNS_DIR: Final = "runs"
PROMPT_LOG: Final = "prompts.jsonl"
MAX_HISTORY_TURNS: Final = 12
RECURSION_LIMIT: Final = 50
WITHHELD_MESSAGE: Final = "[Message withheld: the safety screen refused this request.]"
SEARCH_INTENTS: Final[frozenset[Intent]] = frozenset(
    {"product_search", "compare", "product_question", "followup_refine"}
)
CRASH_ANSWER: Final = DraftAnswer(
    spoken_text="Sorry, something went wrong on my side. Could you try that again?",
    answer_text="Sorry, something went wrong while answering. Please try again.",
)


@dataclass(frozen=True, slots=True)
class ThreadMemory:
    """What a conversation remembers between turns."""

    history: tuple[Turn, ...] = ()
    last_products: tuple[ProductHit, ...] = ()
    last_constraints: Constraints | None = None


@dataclass(slots=True)
class ConversationMemory:
    """Thread-safe store of :class:`ThreadMemory` keyed by conversation id."""

    _threads: dict[str, ThreadMemory] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def get(self, thread_id: str) -> ThreadMemory:
        """Return the memory of a conversation (empty for a new one)."""
        with self._lock:
            return self._threads.get(thread_id, ThreadMemory())

    def remember(self, thread_id: str, result: AgentResult, *, reference: bool = False) -> None:
        """Record a finished turn: history, shown products and search constraints.

        Args:
            thread_id: Conversation id.
            result: The finished turn.
            reference: The turn only asked about the shown products ("does the second one
                contain ammonia?"); the remembered search constraints stay those of the
                search that produced them.
        """
        with self._lock:
            memory = self._threads.get(thread_id, ThreadMemory())
            turns = (
                Turn(role="user", content=_remembered_request(result)),
                Turn(role="assistant", content=redact(result.answer_text)),
            )
            shown = _shown_products(result)
            is_search = (
                result.intent in SEARCH_INTENTS and result.constraints is not None and not reference
            )
            self._threads[thread_id] = ThreadMemory(
                history=(*memory.history, *turns)[-MAX_HISTORY_TURNS:],
                last_products=tuple(shown) or memory.last_products,
                last_constraints=result.constraints if is_search else memory.last_constraints,
            )


class ShopAgentRunner:
    """Runs one conversational turn end to end (implements ``AgentRunner``).

    Safe to share across threads (the Streamlit app shares one instance between browser
    sessions): per-turn data lives in the graph state, memory is lock-protected.

    Attributes:
        deps: The injected dependencies (the UI reads ``deps.toolbox`` for tool discovery).
    """

    def __init__(self, deps: AgentDeps) -> None:
        self.deps = deps
        self._graph = build_graph(deps)
        self._memory = ConversationMemory()

    def run(
        self,
        *,
        text: str | None = None,
        audio: bytes | None = None,
        thread_id: str = "default",
        speak: bool = True,
    ) -> AgentResult:
        """Process a text or audio request.

        Args:
            text: Typed request (ignored when ``audio`` is given).
            audio: WAV/MP3 bytes of a spoken request.
            thread_id: Conversation id; follow-ups resolve against this thread's memory.
            speak: Whether to synthesize the spoken summary.

        Returns:
            The full turn record.

        Raises:
            ValueError: If neither ``text`` nor ``audio`` is given.
        """
        if text is None and audio is None:
            msg = "Provide text or audio for the turn."
            raise ValueError(msg)
        run_id = new_run_id()
        state = self._initial_state(run_id, thread_id, text, audio, speak)
        start = time.perf_counter()
        try:
            output = self._graph.invoke(state, config=_graph_config(run_id, thread_id))
            final = cast(AgentState, output)
        except Exception as exc:  # last-resort guard: a bug must not crash the UI or eval
            logger.exception("Turn %s failed", run_id)
            final = {**state, "final": CRASH_ANSWER, "errors": [redact(f"agent: {exc!r}")]}
        result = _to_result(final, run_id, thread_id, elapsed_ms(start))
        self._memory.remember(thread_id, result, reference=final.get("followup") == "reference")
        self._write_run_log(result)
        return result

    def _initial_state(
        self, run_id: str, thread_id: str, text: str | None, audio: bytes | None, speak: bool
    ) -> AgentState:
        memory = self._memory.get(thread_id)
        settings = self.deps.settings
        return {
            "run_id": run_id,
            "thread_id": thread_id,
            "speak": speak,
            "user_text": (text or "").strip(),
            "audio_in": audio,
            "history": list(memory.history),
            "last_products": list(memory.last_products),
            "last_constraints": memory.last_constraints,
            "degraded": self.deps.gateway is None or settings.degraded_mode,
            "tool_calls": [],
            "trace": [],
            "errors": [],
            "guard_checks": [],
        }

    def _write_run_log(self, result: AgentResult) -> None:
        path = self.deps.settings.log_dir / RUNS_DIR / f"{result.run_id}.json"
        try:
            write_json(path, result.model_dump(mode="json"))
        except OSError as exc:
            logger.warning("Could not write run log %s: %s", path, exc)


def build_runner(settings: Settings | None = None) -> ShopAgentRunner:
    """Build a runner with the real dependencies described by ``settings``.

    The LLM gateway is used only when credentials exist and ``DEGRADED_MODE`` is off;
    otherwise the turn runs the deterministic offline path. Voice engines that cannot be
    created (missing package, no TTS engine on this OS) are disabled with a warning.

    Args:
        settings: Application settings (defaults to :func:`get_settings`).

    Returns:
        A ready-to-use runner.

    Raises:
        FileNotFoundError: In-process MCP mode without a built catalog index.
    """
    settings = settings or get_settings()
    prompts = PromptLibrary(settings.prompts_dir)
    return ShopAgentRunner(
        AgentDeps(
            settings=settings,
            gateway=_build_gateway(settings, prompts),
            toolbox=_build_toolbox(settings),
            asr=_build_asr(settings),
            tts=_build_tts(settings),
            prompts=prompts,
            guard=_build_guard(settings),
        )
    )


def with_settings(base: ShopAgentRunner, settings: Settings) -> ShopAgentRunner:
    """Build a runner around new settings (another model or key) next to ``base``.

    The LLM gateway, the speech engine and the tools are rebuilt from ``settings``; with
    ``mcp_mode="inprocess"`` the tools are the MCP server run inside this process, so live
    prices use the new keys as well. The speech recognizer, prompts and safety knowledge
    base of ``base`` are reused (Whisper is not loaded again). The new runner starts with an
    empty conversation memory; ``base`` is left as it was.

    Args:
        base: The runner in use.
        settings: The new settings, normally with ``mcp_mode="inprocess"``.

    Returns:
        A new runner.

    Raises:
        FileNotFoundError: In-process MCP mode without a built catalog index.
    """
    deps = base.deps
    return ShopAgentRunner(
        AgentDeps(
            settings=settings,
            gateway=_build_gateway(settings, deps.prompts),
            toolbox=_build_toolbox(settings),
            asr=deps.asr,
            tts=_build_tts(settings),
            prompts=deps.prompts,
            safety_kb=deps.safety_kb,
            guard=_build_guard(settings),
        )
    )


def new_run_id() -> str:
    """A sortable, log-safe run id (``20261124T213000-1a2b3c4d``)."""
    return f"{utc_now():%Y%m%dT%H%M%S}-{uuid4().hex[:8]}"


# --------------------------------------------------------------------------- helpers


def _graph_config(run_id: str, thread_id: str) -> RunnableConfig:
    return {
        "recursion_limit": RECURSION_LIMIT,
        "run_name": "shopagent_turn",
        "metadata": {"run_id": run_id, "thread_id": thread_id},
    }


def _to_result(state: AgentState, run_id: str, thread_id: str, total_ms: int) -> AgentResult:
    final = state.get("final") or CRASH_ANSWER
    return AgentResult(
        run_id=run_id,
        thread_id=thread_id,
        user_text=state.get("user_text", ""),
        transcript=state.get("transcript"),
        intent=state.get("intent"),
        constraints=state.get("constraints"),
        safety=state.get("safety"),
        answer_text=final.answer_text,
        spoken_text=final.spoken_text,
        table=state.get("table", []),
        citations=state.get("citations", []),
        offers=state.get("offers", []),
        evidence=state.get("evidence", Evidence()),
        tool_calls=state.get("tool_calls", []),
        trace=state.get("trace", []),
        critic=state.get("critic"),
        audio_path=state.get("audio_path"),
        audio_seconds=state.get("audio_seconds"),
        fallback_used=state.get("fallback_used", False),
        degraded=state.get("degraded", False),
        errors=state.get("errors", []),
        guard_checks=state.get("guard_checks", []),
        total_ms=total_ms,
    )


def _remembered_request(result: AgentResult) -> str:
    """The user's words as stored in history: redacted, or withheld for unsafe turns."""
    if result.intent == "unsafe" or (result.safety is not None and result.safety.is_unsafe):
        return WITHHELD_MESSAGE
    return redact(result.user_text)


def _shown_products(result: AgentResult) -> list[ProductHit]:
    evidence = result.evidence
    by_id = {p.doc_id: p for p in [*evidence.products, *evidence.over_budget]}
    return [by_id[row.doc_id] for row in result.table if row.doc_id in by_id]


def _build_gateway(settings: Settings, prompts: PromptLibrary) -> LLMGateway | None:
    if settings.degraded_mode or not settings.has_llm_credentials:
        logger.info("No LLM in use (degraded mode): rule-based router, default plan, templates")
        return None
    callback = PromptLogCallback(JsonlWriter(settings.log_dir / PROMPT_LOG))
    return LangChainGateway(settings, prompts, callback)


def _build_guard(settings: Settings) -> Guardrail | None:
    """ProofAgent Nano (MCP) when a key is set and ``GUARDRAIL_MODE`` is not ``off``."""
    guard = NanoGuard.from_settings(settings)
    if guard is None:
        logger.info("ProofAgent Nano guardrail not configured (set NANO_KEY to enable it)")
    return guard


def _build_toolbox(settings: Settings) -> Toolbox:
    from shopagent.mcp_client import MCPToolbox  # lazy: keeps CLI/UI start-up light

    if settings.mcp_mode != "inprocess":
        return MCPToolbox.from_settings(settings)
    if not settings.index_dir.exists():
        msg = f"Catalog index not found at {settings.index_dir}; build it first."
        raise FileNotFoundError(msg)
    from shopagent.mcp_server.server import build_server

    return MCPToolbox.in_memory(build_server(settings), timeout_s=settings.mcp_timeout_s)


def _build_asr(settings: Settings) -> ASREngine | None:
    try:
        from shopagent.voice.asr import WhisperASR  # lazy: faster-whisper is heavy
    except ImportError as exc:
        logger.warning("Speech recognition disabled: %s", exc)
        return None
    return WhisperASR.from_settings(settings)


def _build_tts(settings: Settings) -> TTSEngine | None:
    try:
        from shopagent.voice.tts import build_tts

        return build_tts(settings)
    except (ImportError, ConfigurationError) as exc:
        logger.warning("Spoken answers disabled: %s", exc)
        return None
