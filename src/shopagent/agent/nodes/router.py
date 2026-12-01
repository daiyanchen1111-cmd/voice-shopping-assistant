"""``router`` node: safety screen, intent and constraints (ORCH-02 … ORCH-04).

The rule-based safety screen runs first and overrides the model. A declinable finding
(personal data, an embedded instruction, a request for secrets) refuses only that part:
the personal data is masked and the rest is routed as usual, so a shopping request in the
same message is still answered; dangerous categories refuse the whole turn. Otherwise the
LLM router classifies the request; without an LLM (or when it fails) the rule-based parser
does. Budgets the model missed are backfilled from the rules, and follow-ups inherit the
previous turn's constraints ("no budget" clears an inherited budget).

The router also decides how the turn uses the products shown last (``followup``):
a question about them is answered from them alone, with "the second one" or "the
cheapest one" resolved to a product; a turn that brings new criteria searches again; a
question about a product that was not shown starts afresh.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Final

from shopagent.agent import guarding, policy, rules
from shopagent.agent.deps import AgentDeps
from shopagent.agent.nodes.common import FOLLOWUP_INTENTS, active_gateway, llm_failure
from shopagent.agent.safety import assess_input
from shopagent.agent.state import AgentState, FollowupMode, Node
from shopagent.agent.trace import Step, describe_constraints, traced
from shopagent.brands import BrandVocabulary, load_vocabulary
from shopagent.errors import LLMUnavailableError
from shopagent.logging_utils import redact_personal_data
from shopagent.schemas import (
    Constraints,
    GuardCheck,
    Intent,
    ProductHit,
    RouterOutput,
    SafetyAssessment,
    SafetyCategory,
    SearchFilters,
)

logger = logging.getLogger(__name__)

DECLINABLE_CATEGORIES: Final[frozenset[SafetyCategory]] = frozenset(
    {"pii", "prompt_injection", "secrets"}
)
"""Unsafe parts that are declined while a shopping request in the same message is served."""
SERVABLE_INTENTS: Final[frozenset[Intent]] = frozenset(
    {"product_search", "compare", "product_question"}
)


@traced(Node.ROUTER)
def router_node(state: AgentState, deps: AgentDeps) -> Step:
    """Route the request: unsafe / ambiguous / out of scope / a product intent."""
    text = state.get("user_text", "")
    nano = guarding.check_message(deps, text)  # ProofAgent Nano (MCP), checkpoint 1
    checked: AgentState = {"guard_checks": [nano]} if nano is not None else {}
    screen = assess_input(text, deps.safety_kb)
    declining = screen.is_unsafe and screen.category in DECLINABLE_CATEGORIES
    if screen.is_unsafe and not declining:
        return _refusal(screen, checked)  # the local rule's specific advice wins
    if nano is not None and guarding.enforced(deps) and nano.stops:
        return _refusal(guarding.nano_assessment(nano), checked)
    nano_masked = guarding.masked_text(nano) if guarding.enforced(deps) else None
    if nano is not None and nano_masked is not None and not declining:
        declining, screen = True, guarding.nano_assessment(nano)
    update: AgentState = {**checked}
    if declining:
        text = redact_personal_data(nano_masked or text)
        update["user_text"] = text  # never pass the declined personal data on
    vocabulary = load_vocabulary(deps.settings.index_dir)
    routed, source = _rule_route(text, state, SafetyAssessment(), vocabulary), "rules"
    if gateway := active_gateway(state, deps):
        try:
            routed, source = _llm_route(gateway.route(text, state.get("history", [])), text), "llm"
        except LLMUnavailableError as exc:
            update |= {"degraded": True, "errors": [llm_failure(Node.ROUTER, exc)]}
    if not declining and _declinable_flag(routed) and rules.has_search_need(text, vocabulary):
        # The model found the declinable part (an embedded instruction the rules missed):
        # decline it and serve the shopping request, exactly as for a rule finding.
        declining, screen = True, routed.safety
    if declining:
        routed = _without_declined_flag(routed, text, state, vocabulary)
        if (
            routed.intent == "followup_refine"
            and not state.get("last_products")
            and rules.has_search_need(text, vocabulary)
        ):
            # Pasted documents read as back-references ("the one with ..."); with nothing
            # shown yet, a request that names a product is a new search.
            routed = routed.model_copy(update={"intent": "product_search"})
        if routed.intent not in SERVABLE_INTENTS:
            return _refusal(screen)
        routed = routed.model_copy(update={"safety": _declined(screen)})
    constraints, followup = _with_previous(routed.constraints, routed.intent, state, vocabulary)
    update |= {
        "intent": routed.intent,
        "constraints": constraints,
        "followup": followup,
        "safety": routed.safety,
        "clarifying_question": routed.clarifying_question,
    }
    nano_note = f" · {guarding.verdict_summary([nano])}" if nano is not None else ""
    return Step(
        update=update,
        summary=f"intent={routed.intent} · {describe_constraints(constraints)}{nano_note}",
        detail={
            "source": source,
            "followup": followup,
            "constraints": constraints.model_dump(mode="json", exclude_defaults=True),
            "rationale": routed.rationale,
            **_nano_detail(nano),
        },
    )


def _refusal(screen: SafetyAssessment, checked: AgentState | None = None) -> Step:
    nano = (checked or {}).get("guard_checks", [None])[0]
    source = "proofagent_nano" if screen.matched_rule == guarding.NANO_RULE else "safety_rules"
    return Step(
        update={
            "intent": "unsafe",
            "safety": screen,
            "constraints": Constraints(),
            **(checked or {}),
        },
        summary=f"intent=unsafe · {screen.category} (rule {screen.matched_rule})",
        detail={"source": source, "reason": screen.reason, **_nano_detail(nano)},
    )


def _nano_detail(nano: GuardCheck | None) -> dict[str, object]:
    if nano is None:
        return {}
    return {"nano": {"action": nano.action, "reason": nano.reason, "ms": nano.latency_ms}}


def _declinable_flag(routed: RouterOutput) -> bool:
    """Whether the model refused the turn for a part that can be declined on its own."""
    return routed.intent == "unsafe" and routed.safety.category in DECLINABLE_CATEGORIES


def _without_declined_flag(
    routed: RouterOutput, text: str, state: AgentState, vocabulary: BrandVocabulary
) -> RouterOutput:
    """Ignore a model "unsafe" label for a part that is already declined.

    The model sees the masked text and may label it ``pii`` (or injection) again; that part
    is handled, so the rule router supplies the intent while the model's constraints are
    kept. A different, dangerous category still refuses the turn.
    """
    reflagged = routed.intent == "unsafe" and routed.safety.category in {
        *DECLINABLE_CATEGORIES,
        "none",
    }
    if not reflagged:
        return routed
    rules_route = _rule_route(text, state, SafetyAssessment(), vocabulary)
    constraints = routed.constraints if routed.constraints != Constraints() else None
    return rules_route.model_copy(update={"constraints": constraints or rules_route.constraints})


def _declined(screen: SafetyAssessment) -> SafetyAssessment:
    """The screen's finding, marked as declined: a category with ``is_unsafe=False``."""
    reason = f"Declined the {screen.category} part and served the shopping request."
    return screen.model_copy(update={"is_unsafe": False, "reason": reason})


def _rule_route(
    text: str, state: AgentState, screen: SafetyAssessment, vocabulary: BrandVocabulary
) -> RouterOutput:
    has_history = bool(state.get("last_products"))
    return RouterOutput(
        intent=rules.classify_intent(text, has_history, vocabulary),
        constraints=rules.parse_constraints(text, vocabulary),
        safety=screen,
        rationale="Rule-based router (degraded mode).",
    )


def _llm_route(routed: RouterOutput, text: str) -> RouterOutput:
    """Honour the model's unsafe label and backfill the budget/live intent it missed.

    An ``is_unsafe`` flag without a category on a product intent is a contradictory
    output (seen live: category and reason both "none"); the rule screen has already
    passed the text, so the request is served.
    """
    flagged = routed.safety.is_unsafe and routed.safety.category != "none"
    if routed.intent == "unsafe" or flagged:
        safety = routed.safety.model_copy(update={"is_unsafe": True})
        return routed.model_copy(update={"intent": "unsafe", "safety": safety})
    if routed.safety.is_unsafe:
        logger.warning("router: ignoring an unsafe flag without a category: %s", routed.safety)
        routed = routed.model_copy(update={"safety": SafetyAssessment()})
    parsed = rules.parse_constraints(text)
    constraints = routed.constraints
    backfill: dict[str, object] = {
        "needs_live": constraints.needs_live or parsed.needs_live,
        # Each bound separately: "between ten and twenty" came back with the minimum only.
        "budget_max": constraints.budget_max
        if constraints.budget_max is not None
        else parsed.budget_max,
        "budget_min": constraints.budget_min
        if constraints.budget_min is not None
        else parsed.budget_min,
    }
    return routed.model_copy(update={"constraints": constraints.model_copy(update=backfill)})


def _with_previous(
    constraints: Constraints, intent: Intent, state: AgentState, vocabulary: BrandVocabulary
) -> tuple[Constraints, FollowupMode]:
    """Carry the previous turn's constraints into follow-ups and pick the follow-up mode.

    Args:
        constraints: Constraints extracted from this turn alone.
        intent: The routed intent.
        state: Provides the request text and the conversation memory.
        vocabulary: Brands the rule router recognises.

    Returns:
        The turn's constraints and how it uses the products shown last.
    """
    text = state.get("user_text", "")
    previous, shown = state.get("last_constraints"), state.get("last_products", [])
    follows_up = intent in FOLLOWUP_INTENTS or rules.refers_to_previous(text)
    if resolved := policy.resolve_references(text, shown):
        # "The top one" names a shown product; the model's paraphrase of its title (seen
        # live: "… Cleaner Spray") would match nothing and start a fresh search.
        constraints = constraints.model_copy(
            update={"product_refs": [product.title for product in resolved]}
        )
    asks_unshown = not resolved and _asks_about_unshown(constraints, intent, shown)
    if previous is None or not follows_up or asks_unshown:
        return _clear_budget_if_asked(constraints, text), "none"
    merged = _clear_budget_if_asked(previous.merged_with(constraints), text)
    if not shown:
        return merged, "none"
    if _followup_mode(text, intent, merged, previous, vocabulary) == "refine":
        return merged, "refine"
    return _with_resolved_references(merged, text, shown), "reference"


def _asks_about_unshown(
    constraints: Constraints, intent: Intent, shown: Sequence[ProductHit]
) -> bool:
    """A question naming a brand or product that was not shown is a new question."""
    refs = [*constraints.product_refs, *constraints.brands]
    return intent == "product_question" and any(
        not any(policy.refers_to(ref, product) for product in shown) for ref in refs
    )


def _followup_mode(
    text: str,
    intent: Intent,
    merged: Constraints,
    previous: Constraints,
    vocabulary: BrandVocabulary,
) -> FollowupMode:
    """``reference`` when the turn asks about the shown products, ``refine`` otherwise.

    Questions about a shown product and position references ("the second one") are
    answered from the shown products. Requests for other products ("something cheaper"),
    new search words or changed filters (surface, brand, budget …) search again.
    """
    if intent == "product_question" or rules.ordinal_positions(text):
        return "reference"
    if rules.asks_for_alternatives(text) or rules.has_search_need(text, vocabulary):
        return "refine"
    unchanged = SearchFilters.from_constraints(merged) == SearchFilters.from_constraints(previous)
    return "reference" if unchanged else "refine"


def _with_resolved_references(
    constraints: Constraints, text: str, shown: Sequence[ProductHit]
) -> Constraints:
    """Name the products "the second one" / "the cheapest one" designate (``product_refs``)."""
    titles = [product.title for product in policy.resolve_references(text, shown)]
    refs = list(dict.fromkeys([*titles, *constraints.product_refs]))
    return constraints.model_copy(update={"product_refs": refs})


def _clear_budget_if_asked(constraints: Constraints, text: str) -> Constraints:
    """Drop the budget when the user says "no budget" without naming a new one."""
    if not rules.clears_budget(text):
        return constraints
    stated = rules.parse_constraints(text)
    if stated.budget_max is not None or stated.budget_min is not None:
        return constraints
    return constraints.model_copy(update={"budget_max": None, "budget_min": None})
