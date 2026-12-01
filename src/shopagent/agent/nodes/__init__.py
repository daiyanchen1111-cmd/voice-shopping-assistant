"""Graph nodes: each is a ``(state, deps) -> partial state`` function with one job."""

from shopagent.agent.nodes.answerer import answerer_node
from shopagent.agent.nodes.branches import clarify_node, safety_response_node, scope_response_node
from shopagent.agent.nodes.critic import critic_node
from shopagent.agent.nodes.fallback import fallback_answer_node
from shopagent.agent.nodes.planner import planner_node
from shopagent.agent.nodes.reconciler import reconciler_node
from shopagent.agent.nodes.retriever import retriever_node
from shopagent.agent.nodes.router import router_node
from shopagent.agent.nodes.synthesize import synthesize_node
from shopagent.agent.nodes.transcribe import transcribe_node

__all__ = [
    "answerer_node",
    "clarify_node",
    "critic_node",
    "fallback_answer_node",
    "planner_node",
    "reconciler_node",
    "retriever_node",
    "router_node",
    "safety_response_node",
    "scope_response_node",
    "synthesize_node",
    "transcribe_node",
]
