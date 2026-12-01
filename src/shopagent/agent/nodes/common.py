"""Helpers shared by several nodes."""

from __future__ import annotations

from typing import Any, Final

from shopagent.agent.deps import AgentDeps
from shopagent.agent.presentation import evidence_json
from shopagent.agent.state import AgentState, Node
from shopagent.interfaces import LLMGateway
from shopagent.logging_utils import redact
from shopagent.schemas import Evidence, Intent

FOLLOWUP_INTENTS: Final[frozenset[Intent]] = frozenset({"followup_refine", "product_question"})


def active_gateway(state: AgentState, deps: AgentDeps) -> LLMGateway | None:
    """Return the LLM gateway, or ``None`` when this turn runs the degraded path."""
    if state.get("degraded") or deps.settings.degraded_mode:
        return None
    return deps.gateway


def llm_failure(node: Node, error: Exception) -> str:
    """Human-readable error recorded when a node falls back to its deterministic path."""
    return redact(f"{node}: LLM unavailable ({error}); continued with deterministic rules.")


def answer_evidence(state: AgentState, deps: AgentDeps) -> str:
    """The evidence payload given to the answer and critic models."""
    return evidence_json(
        state.get("evidence", Evidence()),
        state.get("offers", []),
        deps.settings.top_k,
        notes=retrieval_notes(state),
    )


def retrieval_notes(state: AgentState) -> dict[str, Any]:
    """Facts about retrieval the answerer should know (relaxed filters, live search)."""
    notes: dict[str, Any] = {}
    if plan := state.get("plan"):
        notes["relaxed_filters"] = plan.relaxed
    if (status := state.get("live_status")) is not None:
        notes["live_web_status"] = status
    return notes
