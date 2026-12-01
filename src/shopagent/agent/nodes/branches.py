"""Terminal branches of the router: ``safety_response``, ``clarify`` and ``scope_response``."""

from __future__ import annotations

from typing import Final

from shopagent.agent.deps import AgentDeps
from shopagent.agent.guarding import NANO_RULE, refusal_note
from shopagent.agent.state import AgentState, Node
from shopagent.agent.templates import clarify_answer, safety_answer, scope_answer
from shopagent.agent.trace import Step, traced
from shopagent.schemas import SafetyAssessment

CLARIFY_PROMPT: Final = "clarify"
LOW_CONFIDENCE_AUDIO: Final = "Low-confidence audio"
FOLLOWUP_WITHOUT_HISTORY: Final = "Follow-up without history"
AMBIGUOUS_REQUEST: Final = "Ambiguous request"


@traced(Node.SAFETY_RESPONSE)
def safety_response_node(state: AgentState, deps: AgentDeps) -> Step:
    """Refuse the unsafe request and give safety guidance with official sources."""
    assessment = state.get("safety") or SafetyAssessment(is_unsafe=True)
    draft = safety_answer(
        assessment,
        deps.safety_kb,
        deps.prompts,
        spoken_max_words=deps.settings.spoken_max_words,
    )
    if assessment.matched_rule == NANO_RULE:
        note = refusal_note(assessment.reason)
        draft = draft.model_copy(update={"answer_text": f"{draft.answer_text}\n\n{note}"})
    return Step(
        update={"draft": draft},
        summary=f"refused: {assessment.category} ({assessment.matched_rule or 'router model'})",
        detail={"reason": assessment.reason},
    )


@traced(Node.CLARIFY)
def clarify_node(state: AgentState, deps: AgentDeps) -> Step:
    """Ask exactly one clarifying question (unclear audio, missing context, vague request)."""
    reason = clarify_reason(state)
    llm_question = state.get("clarifying_question") if reason == AMBIGUOUS_REQUEST else None
    question = llm_question or deps.prompts.section(CLARIFY_PROMPT, reason)
    return Step(
        update={"draft": clarify_answer(question)},
        summary=f"{reason.lower()}: {question}",
        detail={"reason": reason},
    )


@traced(Node.SCOPE_RESPONSE)
def scope_response_node(state: AgentState, deps: AgentDeps) -> Step:
    """Explain what the assistant can help with."""
    return Step(update={"draft": scope_answer()}, summary="out of scope")


def clarify_reason(state: AgentState) -> str:
    """Why the turn needs clarification (the ``clarify.md`` section to use)."""
    if "intent" not in state:
        return LOW_CONFIDENCE_AUDIO
    if state["intent"] == "followup_refine":
        return FOLLOWUP_WITHOUT_HISTORY
    return AMBIGUOUS_REQUEST
