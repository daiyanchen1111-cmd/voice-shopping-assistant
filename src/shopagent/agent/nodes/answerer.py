"""``answerer`` node: a grounded, cited answer from the evidence only (ORCH-11, LLM-03/04)."""

from __future__ import annotations

from shopagent.agent.deps import AgentDeps
from shopagent.agent.nodes.common import active_gateway, answer_evidence, llm_failure
from shopagent.agent.state import AgentState, Node
from shopagent.agent.text import spoken_word_count
from shopagent.agent.trace import Step, traced
from shopagent.errors import LLMUnavailableError
from shopagent.schemas import Evidence


@traced(Node.ANSWERER)
def answerer_node(state: AgentState, deps: AgentDeps) -> Step:
    """Draft (or revise, with critic feedback) the answer; skip when it cannot be grounded."""
    feedback = state.get("feedback", [])
    revisions = state.get("revisions", 0) + (1 if feedback else 0)
    gateway = active_gateway(state, deps)
    reason = "LLM unavailable (degraded mode)" if gateway is None else _ungroundable(state)
    if gateway is None or reason:
        return Step(update={"draft": None, "revisions": revisions}, summary=f"skipped: {reason}")
    try:
        draft = gateway.answer(
            state.get("user_text", ""),
            state["constraints"],
            answer_evidence(state, deps),
            feedback,
        )
    except LLMUnavailableError as exc:
        return Step(
            update={"draft": None, "degraded": True, "errors": [llm_failure(Node.ANSWERER, exc)]},
            summary="LLM unavailable: switching to the template answer",
        )
    kind = "revision" if feedback else "draft"
    return Step(
        update={"draft": draft, "revisions": revisions},
        summary=(
            f"{kind}: {len(draft.recommended_doc_ids)} recommended, "
            f"{spoken_word_count(draft.spoken_text)} spoken words"
        ),
        detail={"draft": draft.model_dump(mode="json"), "feedback": len(feedback)},
    )


def _ungroundable(state: AgentState) -> str | None:
    """Why no grounded answer can be written from this turn's evidence, if so."""
    evidence = state.get("evidence", Evidence())
    if state.get("catalog_error"):
        return "catalog unavailable"
    if not (evidence.products or evidence.over_budget or evidence.web):
        return "no evidence to ground an answer"
    return None
