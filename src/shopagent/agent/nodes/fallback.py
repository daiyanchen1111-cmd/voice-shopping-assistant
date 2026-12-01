"""``fallback_answer`` node: deterministic, always-grounded answer from the evidence."""

from __future__ import annotations

from shopagent.agent.critic_rules import check, errors_in
from shopagent.agent.deps import AgentDeps
from shopagent.agent.policy import resolve_references
from shopagent.agent.presentation import compared_brands
from shopagent.agent.state import AgentState, Node
from shopagent.agent.templates import fallback_answer, reference_answer, unavailable_answer
from shopagent.agent.trace import Step, traced
from shopagent.schemas import Constraints, CriticReport, Evidence, ProductHit


@traced(Node.FALLBACK_ANSWER)
def fallback_answer_node(state: AgentState, deps: AgentDeps) -> Step:
    """Answer from a template: catalog unavailable, or the top evidence with citations."""
    evidence = state.get("evidence", Evidence())
    offers = state.get("offers", [])
    constraints = state.get("constraints", Constraints())
    if catalog_error := state.get("catalog_error"):
        draft, kind = unavailable_answer(catalog_error), "catalog unavailable"
    elif target := _single_reference(state, evidence):
        draft = reference_answer(
            target, offers, constraints, spoken_max_words=deps.settings.spoken_max_words
        )
        kind = "about the referenced product"
    else:
        plan = state.get("plan")
        draft = fallback_answer(
            evidence,
            offers,
            constraints,
            spoken_max_words=deps.settings.spoken_max_words,
            relaxed=plan.relaxed if plan else (),
            compared=compared_brands(constraints, state.get("intent")),
        )
        kind = f"{len(draft.recommended_doc_ids)} recommended"
    issues = check(draft, evidence, offers, constraints, deps.settings)
    report = CriticReport(passed=not errors_in(issues), issues=issues)
    return Step(
        update={"draft": draft, "critic": report, "fallback_used": True},
        summary=f"template answer: {kind}",
        detail={"critic": report.model_dump(mode="json")},
    )


def _single_reference(state: AgentState, evidence: Evidence) -> ProductHit | None:
    """The one shown product a reference turn points at ("the top one"), if exactly one."""
    if state.get("followup") != "reference":
        return None
    referenced = resolve_references(state.get("user_text", ""), state.get("last_products", []))
    if len(referenced) != 1:
        return None
    by_id = {product.doc_id: product for product in evidence.products}
    return by_id.get(referenced[0].doc_id, referenced[0])
