"""``synthesize`` node: assemble the response (notices, warnings, table, citations) and speak it."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Final

from shopagent.agent import guarding
from shopagent.agent.deps import AgentDeps
from shopagent.agent.presentation import build_citations, build_table, compared_brands
from shopagent.agent.safety import product_warnings
from shopagent.agent.state import AgentState, Node
from shopagent.agent.templates import Notice, clarify_answer, finalize_answer, retrieval_notices
from shopagent.agent.trace import Step, traced
from shopagent.schemas import Constraints, Evidence, TTSResult

logger = logging.getLogger(__name__)
EMPTY_ANSWER_QUESTION: Final = "Could you tell me what you are looking for?"


@traced(Node.SYNTHESIZE)
def synthesize_node(state: AgentState, deps: AgentDeps) -> Step:
    """Finalize the answer and synthesize the spoken summary (TTS-01, TTS-02)."""
    draft = state.get("draft") or clarify_answer(EMPTY_ANSWER_QUESTION)
    evidence = state.get("evidence", Evidence())
    offers = state.get("offers", [])
    constraints = state.get("constraints", Constraints())
    compared = compared_brands(constraints, state.get("intent"))
    table = build_table(draft, evidence, offers, constraints, compared=compared)
    shown = {row.doc_id for row in table}
    products = [p for p in [*evidence.products, *evidence.over_budget] if p.doc_id in shown]
    warnings = product_warnings(products, deps.safety_kb)
    notices = [*_declined_notices(state, deps), *_notices(state)]
    final = finalize_answer(draft, notices, warnings, deps.settings.spoken_max_words)
    final, reply_check = guarding.screen_reply(deps, final)  # checkpoint 3, before TTS
    citations = build_citations(table, evidence, final.answer_text)
    speech, errors = _speak(final.spoken_text, state, deps)
    update: AgentState = {
        "final": final,
        "table": table,
        "citations": citations,
        "audio_path": speech.path if speech else None,
        "audio_seconds": speech.seconds if speech else None,
        "errors": errors,
    }
    if reply_check is not None:
        update["guard_checks"] = [reply_check]
    spoken = f"{speech.seconds:.1f} s audio via {speech.provider}" if speech else "not spoken"
    nano = f" · {guarding.verdict_summary([reply_check])}" if reply_check else ""
    return Step(
        update=update,
        summary=f"{len(table)} rows, {len(citations)} citations, {spoken}{nano}",
        detail={"warnings": len(warnings), "spoken_text": final.spoken_text},
    )


def _declined_notices(state: AgentState, deps: AgentDeps) -> list[Notice]:
    """Say which part of the request was declined (a safety category with is_unsafe=False)."""
    safety = state.get("safety")
    if safety is None or safety.is_unsafe or safety.category == "none":
        return []
    refusal = deps.safety_kb.response_for(safety.category).refusal
    return [Notice(answer=refusal, spoken=refusal, leading=True)]


def _notices(state: AgentState) -> list[Notice]:
    plan = state.get("plan")
    if plan is None or state.get("catalog_error"):
        return []
    return retrieval_notices(
        state.get("constraints", Constraints()),
        live_status=state.get("live_status"),
        live_hits=len(state.get("evidence", Evidence()).web),
        relaxed=plan.relaxed,
    )


def _speak(text: str, state: AgentState, deps: AgentDeps) -> tuple[TTSResult | None, list[str]]:
    if not state.get("speak", True) or deps.tts is None or not text:
        return None, []
    out_path = (deps.settings.audio_dir / f"{state.get('run_id', 'turn')}.wav").resolve()
    try:
        speech = deps.tts.synthesize(text, out_path)
    except Exception as exc:  # a speech failure must never lose the written answer
        logger.warning("TTS failed: %s", exc)
        return None, [f"synthesize: speech synthesis failed ({exc}); the answer is text only."]
    return speech.model_copy(update={"path": str(Path(speech.path).resolve())}), []
