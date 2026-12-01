"""``planner`` node: choose tool calls over the discovered MCP tools (ORCH-05 … ORCH-07).

First round: the planner model proposes function calls over the tools returned by
``list_tools()`` (or the deterministic default plan without an LLM); the policy layer then
enforces rag-first, budget filters, live-search rules and the call cap. Later rounds of
the retrieval loop are a deterministic relaxation — no model call.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from shopagent.agent import policy
from shopagent.agent.deps import AgentDeps
from shopagent.agent.nodes.common import active_gateway, llm_failure
from shopagent.agent.state import AgentState, Node
from shopagent.agent.trace import Step, traced
from shopagent.errors import LLMUnavailableError, ToolUnavailableError
from shopagent.schemas import ProductHit, ToolSpec

logger = logging.getLogger(__name__)
CONTEXT_PRODUCTS: Final = 3


@traced(Node.PLANNER)
def planner_node(state: AgentState, deps: AgentDeps) -> Step:
    """Plan the first retrieval round, or relax the plan for the next one."""
    if state.get("retrieval_rounds", 0) > 0:
        return _replan(state)
    constraints, intent = state["constraints"], state.get("intent")
    last_products = state.get("last_products", [])
    update: AgentState = {}
    errors: list[str] = []
    tools = _discover_tools(deps, errors)
    proposal = policy.default_plan(constraints, last_products, k=deps.settings.top_k, intent=intent)
    source = "default"
    gateway = active_gateway(state, deps)
    if gateway is not None and tools:
        try:
            context = _planning_context(state, last_products, deps)
            proposal = gateway.plan(state.get("user_text", ""), constraints, tools, context)
            source = "llm"
        except LLMUnavailableError as exc:
            update["degraded"] = True
            errors.append(llm_failure(Node.PLANNER, exc))
    plan = policy.enforce_plan(proposal, constraints, deps.settings, last_products, intent=intent)
    update |= {"plan": plan, "errors": errors}
    return Step(
        update=update,
        summary=f"tools=[{', '.join(call.tool for call in plan.calls)}] ({source} plan)",
        detail={
            "source": source,
            "discovered_tools": [tool.name for tool in tools],
            "proposed": [call.model_dump(mode="json") for call in proposal.calls],
            "plan": plan.model_dump(mode="json"),
        },
    )


def _replan(state: AgentState) -> Step:
    rounds = state["retrieval_rounds"]
    plan = policy.relax(state["plan"], rounds)
    return Step(
        update={"plan": plan},
        summary=f"replan (round {rounds + 1}): {plan.rationale}",
        detail={"relaxed": plan.relaxed, "plan": plan.model_dump(mode="json")},
    )


def _discover_tools(deps: AgentDeps, errors: list[str]) -> list[ToolSpec]:
    try:
        return deps.toolbox.list_tools()
    except ToolUnavailableError as exc:
        logger.warning("Tool discovery failed: %s", exc)
        errors.append(f"planner: MCP tool discovery failed ({exc}).")
        return []


def _planning_context(
    state: AgentState, last_products: list[ProductHit], deps: AgentDeps
) -> dict[str, Any]:
    settings = deps.settings
    return {
        "intent": state.get("intent"),
        "max_tool_calls": settings.max_tool_calls,
        "previous_products": [
            {"doc_id": p.doc_id, "title": p.title, "brand": p.brand, "price": p.price}
            for p in last_products[:CONTEXT_PRODUCTS]
        ],
    }
