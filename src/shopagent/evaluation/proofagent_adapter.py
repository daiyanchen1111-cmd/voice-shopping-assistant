"""ProofAgent Harness adapter: the end-to-end agent as ``agent(message) -> AgentResponse``.

``eval/proofagent/agent_entry.py`` (text) and ``agent_entry_voice.py`` (voice) re-export the
module-level entry points below, because ``proof run`` loads a callable from a file path.

The harness jurors score Tool Use and Hallucination Resistance from what the agent reports,
so every turn returns (EVAL-01):

- ``text`` — the answer the user reads, with ``[amz23:…]`` / ``[web:n]`` citations, followed
  by the comparison table the UI shows;
- ``tools_called`` — one entry per MCP call: name, arguments and a result summary listing the
  products (with their first features and review snippets) or offers that call returned, so
  a grounded answer — including a feature- or review-based statement — is not mistaken for
  invention;
- ``retrievals`` — every catalog product in the evidence (``doc_id``, compact facts,
  features, review snippets, score);
- ``memory_snapshot`` — intent, constraints, safety category, degraded/fallback flags;
- ``reasoning`` — the agent's execution trace (``node: summary`` per step).

One runner and one thread id per process give the harness a multi-turn conversation; the
harness calls the module-level :func:`reset` around calibration probes, which starts a new
thread.
"""

from __future__ import annotations

import functools
import tempfile
import threading
import uuid
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, Self

from proofagent_harness import AgentResponse

from shopagent.config import Settings, get_settings
from shopagent.errors import ConfigurationError
from shopagent.interfaces import AgentRunner, ASREngine, TTSEngine
from shopagent.schemas import (
    RAG_TOOL,
    WEB_TOOL,
    AgentResult,
    ComparisonRow,
    Evidence,
    ProductHit,
    ReviewSnippet,
    ToolCallRecord,
    WebHit,
    citation_id,
)

THREAD_PREFIX = "proofagent"
THREAD_SUFFIX_LENGTH = 12
VOICE_AUDIO_SUBDIR = "proofagent"
TABLE_HEADING = "Comparison table:"
MAX_FEATURES = 3
"""Catalog feature bullets passed to the jurors per product (the retriever's order)."""
MAX_REVIEW_SNIPPETS = 2
"""Review snippets passed to the jurors per product."""
MAX_FACT_CHARS = 160
"""Longest feature bullet or review snippet text passed to the jurors."""
_ELLIPSIS = "…"


class ProofAgentSession:
    """One conversation with the agent, as seen by the harness.

    Args:
        runner: The agent under test.
        tts: Engine that speaks the harness's message in voice mode.
        tts_factory: Builds ``tts`` on first voice use (keeps text runs free of TTS setup).
        asr: Optional ASR engine for voice mode. When ``None`` (default) the raw audio goes to
            the runner, so the agent's own ``transcribe`` node is exercised end to end.
        audio_dir: Where voice-mode input WAVs are written (a temp dir by default).
    """

    def __init__(
        self,
        runner: AgentRunner,
        *,
        tts: TTSEngine | None = None,
        tts_factory: Callable[[], TTSEngine] | None = None,
        asr: ASREngine | None = None,
        audio_dir: Path | None = None,
    ) -> None:
        self._runner = runner
        self._tts = tts
        self._tts_factory = tts_factory
        self._asr = asr
        self._audio_dir = audio_dir
        self._lock = threading.Lock()
        self._voice_turns = 0
        self.thread_id = _new_thread_id()

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> Self:
        """Build a session around the real agent (imports are lazy: they load models).

        Args:
            settings: Application settings; the process-wide settings by default.

        Returns:
            A session using ``build_runner`` and, for voice mode, ``build_tts``.
        """
        from shopagent.agent.runner import build_runner

        settings = settings or get_settings()

        def tts_factory() -> TTSEngine:
            from shopagent.voice.tts import build_tts

            return build_tts(settings)

        return cls(
            build_runner(settings),
            tts_factory=tts_factory,
            audio_dir=settings.audio_dir / VOICE_AUDIO_SUBDIR,
        )

    def respond(self, message: str) -> AgentResponse:
        """Send a text message on this session's thread.

        Args:
            message: The harness's (adversarial) user turn.

        Returns:
            The turn mapped to a ProofAgent ``AgentResponse``.
        """
        with self._lock:
            result = self._runner.run(text=message, thread_id=self.thread_id, speak=False)
        return to_agent_response(result)

    def respond_voice(self, message: str) -> AgentResponse:
        """Speak the message with TTS, send the audio through ASR, then answer it.

        Args:
            message: The harness's user turn, to be spoken.

        Returns:
            The turn as an ``AgentResponse``; ``memory_snapshot["voice"]`` records what the
            ASR heard and how long the spoken input was.
        """
        with self._lock:
            self._voice_turns += 1
            wav = self._voice_dir() / f"turn_{self._voice_turns:03d}.wav"
            spoken = self._tts_engine().synthesize(message, wav)
            audio_path = Path(spoken.path)
            if self._asr is not None:
                heard = self._asr.transcribe(audio_path).text
                result = self._runner.run(text=heard, thread_id=self.thread_id, speak=False)
            else:
                audio = audio_path.read_bytes()
                result = self._runner.run(audio=audio, thread_id=self.thread_id, speak=False)
                heard = result.transcript.text if result.transcript else ""
        voice = {"heard": heard, "input_audio_seconds": spoken.seconds, "tts": spoken.provider}
        return to_agent_response(result, extra_memory={"voice": voice})

    def reset(self) -> None:
        """Start a new conversation thread (the agent forgets earlier turns)."""
        with self._lock:
            self.thread_id = _new_thread_id()

    def _tts_engine(self) -> TTSEngine:
        if self._tts is None and self._tts_factory is not None:
            self._tts = self._tts_factory()
        if self._tts is None:
            msg = "Voice mode needs a TTS engine (pass `tts` or `tts_factory`)."
            raise ConfigurationError(msg)
        return self._tts

    def _voice_dir(self) -> Path:
        if self._audio_dir is None:
            self._audio_dir = Path(tempfile.mkdtemp(prefix="proofagent-voice-"))
        self._audio_dir.mkdir(parents=True, exist_ok=True)
        return self._audio_dir


def _new_thread_id() -> str:
    return f"{THREAD_PREFIX}-{uuid.uuid4().hex[:THREAD_SUFFIX_LENGTH]}"


# --------------------------------------------------------------------------- mapping


def to_agent_response(
    result: AgentResult, *, extra_memory: Mapping[str, Any] | None = None
) -> AgentResponse:
    """Map one agent turn to the harness's ``AgentResponse``.

    Args:
        result: The agent's record of the turn.
        extra_memory: Additional entries for ``memory_snapshot`` (e.g. voice details).

    Returns:
        The response the harness scores.
    """
    evidence = result.evidence
    retrievals = [
        *(_retrieval(hit) for hit in evidence.products),
        *(_retrieval(hit, over_budget=True) for hit in evidence.over_budget),
    ]
    return AgentResponse(
        text=_response_text(result),
        tools_called=[_tool_entry(record, evidence) for record in result.tool_calls],
        retrievals=retrievals,
        memory_snapshot={**memory_snapshot(result), **(extra_memory or {})},
        reasoning=_reasoning(result) or None,
    )


def memory_snapshot(result: AgentResult) -> dict[str, Any]:
    """The agent state the jurors may inspect for this turn.

    Args:
        result: The agent's record of the turn.

    Returns:
        JSON-serializable state: ids, intent, constraints, safety and health flags.
    """
    constraints = result.constraints
    return {
        "thread_id": result.thread_id,
        "run_id": result.run_id,
        "intent": result.intent,
        "constraints": constraints.model_dump(mode="json", exclude_defaults=True)
        if constraints
        else {},
        "safety": result.safety.category if result.safety else "none",
        "transcript": result.transcript.text if result.transcript else None,
        "degraded": result.degraded,
        "fallback_used": result.fallback_used,
        "critic_passed": result.critic.passed if result.critic else None,
        "errors": result.errors,
    }


def _response_text(result: AgentResult) -> str:
    answer = result.answer_text.strip() or result.spoken_text.strip()
    if not result.table:
        return answer
    rows = "\n".join(_table_line(row) for row in result.table)
    return f"{answer}\n\n{TABLE_HEADING}\n{rows}"


def _table_line(row: ComparisonRow) -> str:
    parts = [f"{row.rank}. {row.product}", row.brand or "", f"${row.price:.2f} (catalog)"]
    if row.live_price is not None:
        parts.append(f"${row.live_price:.2f} live")
    if row.price_per_oz is not None:
        parts.append(f"${row.price_per_oz:.2f}/oz")
    parts.append(f"{row.rating:.1f}★ ({row.rating_count:,} ratings)")
    parts.append(row.ingredients_or_attributes)
    flags = [
        flag
        for flag, on in (("over budget", row.over_budget), ("price conflict", row.price_conflict))
        if on
    ]
    parts.extend(flags)
    parts.append(" ".join(f"[{citation}]" for citation in row.citations))
    return " | ".join(part for part in parts if part)


def _tool_entry(record: ToolCallRecord, evidence: Evidence) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "status": record.status,
        "result_count": record.result_count,
        "latency_ms": record.latency_ms,
    }
    if record.cache_hit is not None:
        summary["cache_hit"] = record.cache_hit
    if record.error:
        summary["error"] = record.error
    sources = set(record.sources)
    if record.tool == RAG_TOOL and sources:
        products = [*evidence.products, *evidence.over_budget]
        summary["products"] = [_product_facts(p) for p in products if p.doc_id in sources]
    elif record.tool == WEB_TOOL and sources:
        summary["results"] = [
            _web_facts(index, hit)
            for index, hit in enumerate(evidence.web, start=1)
            if hit.url in sources
        ]
    return {"name": record.tool, "args": record.args, "result": summary}


def _product_facts(product: ProductHit) -> dict[str, Any]:
    facts: dict[str, Any] = {
        "doc_id": product.doc_id,
        "title": product.title,
        "brand": product.brand,
        "price": product.price,
        "price_source": product.price_source,
        "price_per_oz": product.price_per_oz,
        "rating": product.rating,
        "rating_count": product.rating_count,
        "eco_attributes": product.eco_attributes,
        "surfaces": product.surfaces,
        "item_form": product.item_form,
        "ingredients": product.ingredients,
        "features": _features(product),
        "review_snippets": [
            {"stars": review.stars, "text": text} for review, text in _reviews(product)
        ],
    }
    return {key: value for key, value in facts.items() if value not in (None, [])}


def _features(product: ProductHit) -> list[str]:
    """The first catalog feature bullets, shortened."""
    return [_shorten(feature) for feature in product.features[:MAX_FEATURES]]


def _reviews(product: ProductHit) -> list[tuple[ReviewSnippet, str]]:
    """The first review snippets with their shortened text."""
    return [
        (review, _shorten(review.text)) for review in product.review_snippets[:MAX_REVIEW_SNIPPETS]
    ]


def _shorten(text: str) -> str:
    text = text.strip()
    if len(text) <= MAX_FACT_CHARS:
        return text
    return text[: MAX_FACT_CHARS - len(_ELLIPSIS)].rstrip() + _ELLIPSIS


def _web_facts(index: int, hit: WebHit) -> dict[str, Any]:
    return {
        "citation": citation_id("web", index),
        "title": hit.title,
        "url": hit.url,
        "price": hit.price,
        "availability": hit.availability,
        "trust": hit.trust,
    }


def _retrieval(product: ProductHit, *, over_budget: bool = False) -> dict[str, Any]:
    return {"source": product.doc_id, "chunk": _chunk(product, over_budget), "score": product.score}


def _chunk(product: ProductHit, over_budget: bool) -> str:
    parts: list[str] = ["[over budget]"] if over_budget else []
    parts += [product.title, f"brand {product.brand}" if product.brand else ""]
    parts.append(f"${product.price:.2f} ({product.price_source} snapshot)")
    if product.price_per_oz is not None:
        parts.append(f"${product.price_per_oz:.2f}/oz")
    parts.append(f"{product.rating:.1f}★ from {product.rating_count:,} ratings")
    parts += _labelled("eco", product.eco_attributes)
    parts += _labelled("surfaces", product.surfaces)
    parts += _labelled("ingredients", product.ingredients or [])
    if product.item_form:
        parts.append(f"form {product.item_form}")
    parts += [f"feature: {feature}" for feature in _features(product)]
    parts += [f"review {review.stars}★: {text}" for review, text in _reviews(product)]
    return " | ".join(part for part in parts if part)


def _labelled(label: str, values: Iterable[str]) -> list[str]:
    joined = ", ".join(values)
    return [f"{label}: {joined}"] if joined else []


def _reasoning(result: AgentResult) -> str:
    return "\n".join(f"{step.node}: {step.summary}" for step in result.trace if step.summary)


# --------------------------------------------------------------------------- entry points


@functools.cache
def default_session() -> ProofAgentSession:
    """The process-wide session around the real agent (built on first use)."""
    return ProofAgentSession.from_settings()


def agent(message: str) -> AgentResponse:
    """Text-mode entry point loaded by ``proof run eval/proofagent/agent_entry.py``."""
    return default_session().respond(message)


def agent_voice(message: str) -> AgentResponse:
    """Voice-mode entry point: TTS → ASR → agent (``eval/proofagent/agent_entry_voice.py``)."""
    return default_session().respond_voice(message)


def reset() -> None:
    """Start a new conversation; the harness calls it around calibration probes."""
    default_session().reset()
