"""``reconciler`` node: align live web offers with catalog products (ORCH-10)."""

from __future__ import annotations

from shopagent.agent.deps import AgentDeps
from shopagent.agent.reconcile import reconcile
from shopagent.agent.state import AgentState, Node
from shopagent.agent.trace import Step, traced
from shopagent.schemas import Evidence


@traced(Node.RECONCILER)
def reconciler_node(state: AgentState, deps: AgentDeps) -> Step:
    """Match web results to catalog products and flag price conflicts."""
    evidence = state.get("evidence", Evidence())
    settings = deps.settings
    offers = reconcile(
        [*evidence.products, *evidence.over_budget],
        evidence.web,
        settings.match_threshold,
        settings.conflict_threshold_pct,
    )
    conflicts = sum(offer.conflict for offer in offers)
    return Step(
        update={"offers": offers},
        summary=(
            f"{len(offers)} of {len(evidence.web)} web results matched to the catalog, "
            f"{conflicts} price conflicts"
        ),
        detail={"offers": [offer.model_dump(mode="json") for offer in offers]},
    )
