"""``critic`` node: rule-based grounding checks, then the LLM critic (ORCH-12)."""

from __future__ import annotations

from shopagent.agent.critic_rules import check, errors_in
from shopagent.agent.deps import AgentDeps
from shopagent.agent.nodes.common import active_gateway, answer_evidence, llm_failure
from shopagent.agent.state import AgentState, Node
from shopagent.agent.trace import Step, traced
from shopagent.errors import LLMUnavailableError
from shopagent.schemas import CriticReport, DraftAnswer, Evidence


@traced(Node.CRITIC)
def critic_node(state: AgentState, deps: AgentDeps) -> Step:
    """Check the draft; the LLM critic only runs when every deterministic rule passes."""
    draft = state.get("draft") or DraftAnswer(spoken_text="", answer_text="")
    issues = check(
        draft,
        state.get("evidence", Evidence()),
        state.get("offers", []),
        state["constraints"],
        deps.settings,
    )
    update: AgentState = {}
    llm_checked = False
    gateway = active_gateway(state, deps)
    if gateway is not None and not errors_in(issues):
        try:
            issues += gateway.critique(draft, answer_evidence(state, deps))
            llm_checked = True
        except LLMUnavailableError as exc:
            update |= {"degraded": True, "errors": [llm_failure(Node.CRITIC, exc)]}
    report = CriticReport(passed=not errors_in(issues), issues=issues, llm_checked=llm_checked)
    update |= {"critic": report, "feedback": issues}
    rules = sorted({issue.rule for issue in issues})
    return Step(
        update=update,
        summary=f"{'pass' if report.passed else 'fail'}"
        + (f": {', '.join(rules)}" if rules else ""),
        detail={"report": report.model_dump(mode="json")},
    )
