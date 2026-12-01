"""The agent as an explicit LangGraph ``StateGraph`` (ORCH-01).

::

    START ─┬─ audio ─▶ transcribe ─┬─ low confidence ─▶ clarify ─────────────┐
           └─ text ──▶ router ◀────┘                                          │
    router ─┬─ unsafe ─────────────▶ safety_response ─────────────────────────┤
            ├─ ambiguous / follow-up without history ─▶ clarify ──────────────┤
            ├─ out_of_scope ───────▶ scope_response ──────────────────────────┤
            └─ product intent ─────▶ planner ⇄ retriever (relax while < 3)    │
                                     retriever ─▶ reconciler ─▶ answerer      │
    answerer ─┬─ draft ─▶ critic ─┬─ pass ──────────────────▶ synthesize ◀────┤
              │                   ├─ fail, may revise ─▶ answerer             │
              │                   └─ fail again ──▶ fallback_answer ──────────┘
              └─ no LLM / no evidence ─▶ fallback_answer
    synthesize ─▶ END

Routing functions are pure functions of the state (and settings), so every branch is
unit-testable and the Mermaid export (:func:`render_mermaid`) always matches the code.
"""

from __future__ import annotations

from functools import partial
from typing import Any, Final, Literal

from langchain_core.runnables.graph import Graph as DrawableGraph
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from shopagent.agent import policy
from shopagent.agent.deps import AgentDeps
from shopagent.agent.nodes import (
    answerer_node,
    clarify_node,
    critic_node,
    fallback_answer_node,
    planner_node,
    reconciler_node,
    retriever_node,
    router_node,
    safety_response_node,
    scope_response_node,
    synthesize_node,
    transcribe_node,
)
from shopagent.agent.state import AgentState, Node
from shopagent.agent.trace import NodeFunction
from shopagent.config import Settings, get_settings
from shopagent.prompts import PromptLibrary
from shopagent.schemas import PlannedCall, ToolCallRecord, ToolSpec, Transcript
from shopagent.voice.confidence import is_low_confidence

AgentGraph = CompiledStateGraph[AgentState, None, AgentState, AgentState]

NODES: Final[dict[Node, NodeFunction]] = {
    Node.TRANSCRIBE: transcribe_node,
    Node.ROUTER: router_node,
    Node.SAFETY_RESPONSE: safety_response_node,
    Node.CLARIFY: clarify_node,
    Node.SCOPE_RESPONSE: scope_response_node,
    Node.PLANNER: planner_node,
    Node.RETRIEVER: retriever_node,
    Node.RECONCILER: reconciler_node,
    Node.ANSWERER: answerer_node,
    Node.CRITIC: critic_node,
    Node.FALLBACK_ANSWER: fallback_answer_node,
    Node.SYNTHESIZE: synthesize_node,
}
NODE_NAMES: Final = tuple(str(node) for node in NODES)
TERMINAL_BRANCHES: Final = (
    Node.SAFETY_RESPONSE,
    Node.CLARIFY,
    Node.SCOPE_RESPONSE,
    Node.FALLBACK_ANSWER,
)


# --------------------------------------------------------------------------- routing
# Routing functions return edge labels; the path maps below turn them into nodes, so the
# Mermaid export shows every branch condition.

EntryRoute = Literal["audio", "text"]
TranscriptRoute = Literal["low_confidence", "transcribed"]
IntentRoute = Literal["unsafe", "needs_clarification", "out_of_scope", "product_intent"]
RetrievalRoute = Literal["too_few_candidates", "enough_candidates"]
AnswerRoute = Literal["draft", "no_draft"]
CriticRoute = Literal["pass", "revise", "fallback"]


def route_entry(state: AgentState) -> EntryRoute:
    """Audio turns start with speech recognition, text turns with the router.

    Empty audio (``b""``) is still an audio turn: it transcribes to nothing and the user
    is asked to repeat, instead of being routed as an empty text request.
    """
    return "audio" if state.get("audio_in") is not None else "text"


def route_after_transcribe(state: AgentState) -> TranscriptRoute:
    """Ask the user to repeat when the transcript is empty or unreliable."""
    transcript = state.get("transcript") or Transcript(text="")
    return "low_confidence" if is_low_confidence(transcript) else "transcribed"


def route_after_router(state: AgentState) -> IntentRoute:
    """Branch on the intent; a follow-up with no earlier products must clarify."""
    intent = state.get("intent")
    if intent == "unsafe":
        return "unsafe"
    if intent == "ambiguous" or (intent == "followup_refine" and not state.get("last_products")):
        return "needs_clarification"
    if intent == "out_of_scope":
        return "out_of_scope"
    return "product_intent"


def route_after_retriever(state: AgentState, settings: Settings) -> RetrievalRoute:
    """Loop back to the planner (relaxation) while too few candidates were found.

    Never for a back-reference: it is answered from the products already shown.
    """
    if state.get("catalog_error"):
        return "enough_candidates"  # nothing to relax: the catalog itself is unavailable
    if state.get("followup") == "reference":
        return "enough_candidates"
    replan = policy.should_replan(
        state["plan"],
        found=len(state["evidence"].products),
        rounds=state.get("retrieval_rounds", 0),
        used_calls=len(state.get("tool_calls", [])),
        settings=settings,
    )
    return "too_few_candidates" if replan else "enough_candidates"


def route_after_answerer(state: AgentState) -> AnswerRoute:
    """Without a draft (LLM unavailable or nothing to ground) use the template answer."""
    return "draft" if state.get("draft") is not None else "no_draft"


def route_after_critic(state: AgentState, settings: Settings) -> CriticRoute:
    """Accept a passing draft, revise once with feedback, then fall back to the template."""
    report = state.get("critic")
    if report is not None and report.passed:
        return "pass"
    if state.get("revisions", 0) < settings.max_revisions:
        return "revise"
    return "fallback"


# --------------------------------------------------------------------------- graph


def build_graph(deps: AgentDeps) -> AgentGraph:
    """Wire the twelve nodes and their routing into a compiled graph.

    Args:
        deps: Dependencies bound into every node.

    Returns:
        The compiled LangGraph graph; invoke it with an initial :class:`AgentState`.
    """
    settings = deps.settings
    graph = StateGraph(AgentState)
    for node, function in NODES.items():
        graph.add_node(str(node), partial(function, deps=deps))

    graph.add_conditional_edges(START, route_entry, {"audio": Node.TRANSCRIBE, "text": Node.ROUTER})
    graph.add_conditional_edges(
        Node.TRANSCRIBE,
        route_after_transcribe,
        {"low_confidence": Node.CLARIFY, "transcribed": Node.ROUTER},
    )
    graph.add_conditional_edges(
        Node.ROUTER,
        route_after_router,
        {
            "unsafe": Node.SAFETY_RESPONSE,
            "needs_clarification": Node.CLARIFY,
            "out_of_scope": Node.SCOPE_RESPONSE,
            "product_intent": Node.PLANNER,
        },
    )
    graph.add_edge(Node.PLANNER, Node.RETRIEVER)
    graph.add_conditional_edges(
        Node.RETRIEVER,
        partial(route_after_retriever, settings=settings),
        {"too_few_candidates": Node.PLANNER, "enough_candidates": Node.RECONCILER},
    )
    graph.add_edge(Node.RECONCILER, Node.ANSWERER)
    graph.add_conditional_edges(
        Node.ANSWERER,
        route_after_answerer,
        {"draft": Node.CRITIC, "no_draft": Node.FALLBACK_ANSWER},
    )
    graph.add_conditional_edges(
        Node.CRITIC,
        partial(route_after_critic, settings=settings),
        {"pass": Node.SYNTHESIZE, "revise": Node.ANSWERER, "fallback": Node.FALLBACK_ANSWER},
    )
    for branch in TERMINAL_BRANCHES:
        graph.add_edge(branch, Node.SYNTHESIZE)
    graph.add_edge(Node.SYNTHESIZE, END)
    return graph.compile(name="shopagent")


def render_mermaid(settings: Settings | None = None) -> str:
    """Render the graph as Mermaid without any running service (for docs and the CLI)."""
    return _offline_graph(settings).draw_mermaid()


def render_edges(settings: Settings | None = None) -> str:
    """List the graph's edges as plain text, one per line (``router --unsafe--> clarify``).

    Conditional edges carry the label returned by their routing function.
    """
    lines = [
        f"{edge.source} --{edge.data}--> {edge.target}"
        if edge.conditional and edge.data
        else f"{edge.source} --> {edge.target}"
        for edge in _offline_graph(settings).edges
    ]
    return "\n".join(sorted(lines))


def _offline_graph(settings: Settings | None) -> DrawableGraph:
    """The compiled graph's drawable view, built with placeholder dependencies."""
    settings = settings or get_settings()
    deps = AgentDeps(
        settings=settings,
        gateway=None,
        toolbox=_OfflineToolbox(),
        asr=None,
        tts=None,
        prompts=PromptLibrary(settings.prompts_dir),
    )
    return build_graph(deps).get_graph()


class _OfflineToolbox:
    """Placeholder toolbox used only to draw the graph."""

    def list_tools(self) -> list[ToolSpec]:
        return []

    def call(self, tool: str, args: dict[str, Any]) -> tuple[dict[str, Any], ToolCallRecord]:
        return {}, ToolCallRecord(tool=tool, args=args, status="error", error="offline")

    def call_many(self, calls: list[PlannedCall]) -> list[tuple[dict[str, Any], ToolCallRecord]]:
        return [self.call(call.tool, call.args) for call in calls]
