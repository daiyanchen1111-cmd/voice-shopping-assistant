"""LangGraph state of one conversational turn, and the names of the graph's nodes."""

from __future__ import annotations

import operator
from enum import StrEnum
from typing import Annotated, Literal, TypedDict

from shopagent.schemas import (
    Citation,
    ComparisonRow,
    Constraints,
    CriticIssue,
    CriticReport,
    DraftAnswer,
    Evidence,
    GuardCheck,
    Intent,
    Plan,
    ProductHit,
    ReconciledOffer,
    SafetyAssessment,
    StepLog,
    ToolCallRecord,
    ToolStatus,
    Transcript,
    Turn,
)

FollowupMode = Literal["none", "reference", "refine"]
"""How a turn uses the products shown last (set by the router).

* ``none``: a fresh request; the shown products are ignored.
* ``reference``: the turn asks about the shown products ("the second one", "which one is
  the cheapest?", "does it leave streaks?") and is answered from them alone.
* ``refine``: the turn searches again with new or changed criteria ("something for granite
  instead"); shown products that still match the new filters follow the new hits.
"""


class Node(StrEnum):
    """Node names of the agent graph (also used as ``StepLog.node``)."""

    TRANSCRIBE = "transcribe"
    ROUTER = "router"
    SAFETY_RESPONSE = "safety_response"
    CLARIFY = "clarify"
    SCOPE_RESPONSE = "scope_response"
    PLANNER = "planner"
    RETRIEVER = "retriever"
    RECONCILER = "reconciler"
    ANSWERER = "answerer"
    CRITIC = "critic"
    FALLBACK_ANSWER = "fallback_answer"
    SYNTHESIZE = "synthesize"


class AgentState(TypedDict, total=False):
    """Everything a turn accumulates on its way through the graph.

    Nodes return partial updates. ``tool_calls``, ``trace``, ``errors`` and
    ``guard_checks`` are append-only (``operator.add`` reducers); every other key is
    overwritten.
    """

    # --- turn input (set by the runner)
    run_id: str
    thread_id: str
    speak: bool
    user_text: str
    audio_in: bytes | None
    transcript: Transcript | None
    # --- conversation memory (set by the runner)
    history: list[Turn]
    last_products: list[ProductHit]
    last_constraints: Constraints | None
    # --- routing
    intent: Intent
    constraints: Constraints
    followup: FollowupMode
    safety: SafetyAssessment
    clarifying_question: str | None
    # --- planning and the agentic retrieval loop
    plan: Plan
    retrieval_rounds: int
    evidence: Evidence
    catalog_error: str | None
    live_status: ToolStatus | None
    offers: list[ReconciledOffer]
    # --- answer and critique loop
    draft: DraftAnswer | None
    feedback: list[CriticIssue]
    revisions: int
    critic: CriticReport
    fallback_used: bool
    # --- response
    final: DraftAnswer
    table: list[ComparisonRow]
    citations: list[Citation]
    audio_path: str | None
    audio_seconds: float | None
    # --- audit (append-only) and mode
    tool_calls: Annotated[list[ToolCallRecord], operator.add]
    trace: Annotated[list[StepLog], operator.add]
    errors: Annotated[list[str], operator.add]
    guard_checks: Annotated[list[GuardCheck], operator.add]
    degraded: bool
