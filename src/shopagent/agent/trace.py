"""Execution trace: every node appends one :class:`~shopagent.schemas.StepLog` (ORCH-13).

Node bodies return a :class:`Step` (state update + one-line summary + detail); the
:func:`traced` decorator times the body and appends the log entry, so tracing is
uniform and no node can forget it.
"""

from __future__ import annotations

import functools
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from shopagent.agent.deps import AgentDeps
from shopagent.agent.state import AgentState, Node
from shopagent.schemas import Constraints, StepLog, utc_now
from shopagent.timing import elapsed_ms

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Step:
    """Result of a node body.

    Attributes:
        update: Partial state update.
        summary: One-line, human-readable description of what the node did.
        detail: JSON-serialisable detail (decisions, counts, reasons).
    """

    update: AgentState
    summary: str
    detail: dict[str, Any] = field(default_factory=dict)


NodeBody = Callable[[AgentState, AgentDeps], Step]


class NodeFunction(Protocol):
    """A graph node: reads the state, returns a partial update (bound with ``deps``)."""

    def __call__(self, state: AgentState, deps: AgentDeps) -> AgentState:
        """Run the node."""
        ...


def traced(node: Node) -> Callable[[NodeBody], NodeFunction]:
    """Turn a node body into a graph node that appends its timed ``StepLog``.

    Args:
        node: Name recorded in the trace.

    Returns:
        A decorator producing ``(state, deps) -> state update`` functions.
    """

    def decorate(body: NodeBody) -> NodeFunction:
        @functools.wraps(body)
        def run(state: AgentState, deps: AgentDeps) -> AgentState:
            started_at = utc_now()
            start = time.perf_counter()
            step = body(state, deps)
            log = StepLog(
                node=str(node),
                started_at=started_at,
                duration_ms=elapsed_ms(start),
                summary=step.summary,
                detail=step.detail,
            )
            logger.info("%-15s %5d ms  %s", node, log.duration_ms, step.summary)
            update = step.update.copy()
            update["trace"] = [log]
            return update

        return run

    return decorate


def describe_constraints(constraints: Constraints) -> str:
    """Summarise constraints in one line (``budget≤$15 · stainless_steel · eco_friendly``)."""
    parts: list[str] = []
    if constraints.budget_min is not None:
        parts.append(f"budget≥${constraints.budget_min:g}")
    if constraints.budget_max is not None:
        parts.append(f"budget≤${constraints.budget_max:g}")
    parts += [*constraints.surfaces, *constraints.eco]
    parts += [f"brand={brand}" for brand in constraints.brands]
    parts += [f"not {brand}" for brand in constraints.exclude_brands]
    if constraints.rating_min is not None:
        parts.append(f"rating≥{constraints.rating_min:g}")
    if constraints.sort_by != "relevance":
        parts.append(f"sort={constraints.sort_by}")
    if constraints.needs_live:
        parts.append("live")
    return " · ".join(parts) or "no constraints"
