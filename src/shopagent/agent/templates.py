"""Deterministic answers: fallback, catalog-unavailable, safety, clarify and scope.

Every template is grounded by construction — it states only fields of the evidence and
cites them next to the fact (a live price with its ``[web:n]``) — so the fallback answer
always passes :func:`critic_rules.check`. Prices are the turn's *effective* prices (live
when the user asked for current prices and a live offer matched), in speech, text and
budget checks alike. Spoken texts stay within the word budget and end with a follow-up
question.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from string import Template
from typing import Final

from shopagent.agent.critic_rules import citable_web, within_budget
from shopagent.agent.presentation import (
    MIN_COMPARED_BRANDS,
    attributes_text,
    mentions_brand,
    select_products,
)
from shopagent.agent.reconcile import effective_price, offer_for
from shopagent.agent.safety import SafetyKB
from shopagent.agent.text import (
    SHORT_TITLE_WORDS,
    count_word,
    fit_spoken,
    format_budget,
    format_price,
    short_title,
    spoken_word_count,
)
from shopagent.prompts import PromptLibrary
from shopagent.schemas import (
    Constraints,
    DraftAnswer,
    Evidence,
    ProductHit,
    ReconciledOffer,
    SafetyAssessment,
    ToolStatus,
)

DEFAULT_SPOKEN_MAX_WORDS: Final = 36
RECOMMENDATIONS: Final = 3
OUT_OF_CATALOG_LISTINGS: Final = 2
SLIGHTLY_OFF_BUDGET_PCT: Final = 0.15
"""An alternative within this share of the budget bound is "slightly" over (or below) it."""
SAFETY_PROMPT: Final = "safety_response"

COMPARE_QUESTION: Final = "Would you like the most affordable or the highest-rated option?"
DETAILS_QUESTION: Final = "Would you like more details or other options?"
WIDEN_QUESTION: Final = "Would you like me to widen the search?"
RETRY_QUESTION: Final = "Could you try again in a minute?"
SCOPE_QUESTION: Final = "What would you like to clean?"
CATALOG_PRICE_NOTE: Final = "Catalog prices come from the Amazon Reviews 2023 snapshot."

_LIVE_FAILURE_REASONS: Final[dict[ToolStatus | None, str]] = {
    "not_configured": "live web search is not configured",
    "rate_limited": "the live search rate limit was reached",
    "timeout": "the live search timed out",
    "error": "the live search failed",
    None: "the live search was not run",
}
_SPOKEN_SENTENCE_BREAK: Final = re.compile(r"(?<=[.!?])\s+")
_FILTER_NAMES: Final = {
    "eco": "eco-attribute",
    "rating_min": "minimum-rating",
    "subcategory": "subcategory",
    "surface": "surface",
    "item_form": "product-form",
}


@dataclass(frozen=True, slots=True)
class Notice:
    """A system fact added to an answer (``spoken`` is optional).

    ``leading`` notices open the on-screen answer (what was declined comes first); the
    others are appended after it.
    """

    answer: str
    spoken: str | None = None
    leading: bool = False


@dataclass(frozen=True, slots=True)
class _Price:
    """The price a template states: live (with its web citation and store) or catalog."""

    value: float
    web_citation: str | None = None
    store: str | None = None


@dataclass(frozen=True, slots=True)
class _Context:
    """What every part of a fallback answer needs to know about the turn."""

    evidence: Evidence
    offers: Sequence[ReconciledOffer]
    constraints: Constraints
    spoken_max_words: int
    relaxed: Sequence[str]
    compared: Sequence[str]

    def price(self, product: ProductHit) -> _Price:
        """The product's effective price, with the live offer's citation when it is live."""
        value = effective_price(product, self.offers, needs_live=self.constraints.needs_live)
        offer = offer_for(product.doc_id, self.offers)
        if offer is None or offer.live_price is None or value != offer.live_price:
            return _Price(value)
        return _Price(value, offer.web_citation, offer.source)

    @property
    def comparing(self) -> bool:
        """Whether the answer is worded as a comparison (two or more compared brands)."""
        return len(self.compared) >= MIN_COMPARED_BRANDS

    def distance(self, product: ProductHit) -> float:
        """How far the effective price lies outside the budget (0 when within)."""
        return _budget_distance(self.price(product).value, self.constraints)


# --------------------------------------------------------------------------- grounded answers


def fallback_answer(
    evidence: Evidence,
    offers: Sequence[ReconciledOffer],
    constraints: Constraints,
    *,
    spoken_max_words: int = DEFAULT_SPOKEN_MAX_WORDS,
    relaxed: Sequence[str] = (),
    compared: Sequence[str] = (),
) -> DraftAnswer:
    """Build a grounded, cited answer purely from the evidence (no LLM).

    Args:
        evidence: Products (in ranked order), over-budget alternatives and web results.
        offers: Live offers matched to catalog products.
        constraints: Budget and live intent.
        spoken_max_words: Word budget of the spoken summary.
        relaxed: Soft filters the retrieval loop relaxed (``Plan.relaxed``); the products
            are then presented as alternatives.
        compared: Brands the turn compares (``presentation.compared_brands``): each one
            with an in-budget product gets a pick.

    Returns:
        A draft recommending up to three in-budget products with citations; products
        outside the budget are listed as alternatives, closest to the budget first.
    """
    ctx = _Context(evidence, offers, constraints, spoken_max_words, relaxed, compared)
    fits = [p for p in evidence.products if within_budget(ctx.price(p).value, constraints)]
    outside = [p for p in evidence.products if p not in fits] + evidence.over_budget
    alternatives = sorted(outside, key=ctx.distance)
    if fits:
        picks = select_products(fits, compared, RECOMMENDATIONS, constraints.sort_by)
        return _recommendation(picks, alternatives, ctx)
    if alternatives:
        return _alternatives_only(alternatives, ctx)
    return _no_match(constraints)


def reference_answer(
    product: ProductHit,
    offers: Sequence[ReconciledOffer],
    constraints: Constraints,
    *,
    spoken_max_words: int = DEFAULT_SPOKEN_MAX_WORDS,
) -> DraftAnswer:
    """Answer a follow-up about the one product the user pointed at ("the top one").

    Only that product's grounded facts are stated: its catalog line and, when a live offer
    was matched, the live price cited to its web result.

    Args:
        product: The referenced product, as found in this turn's evidence.
        offers: Live offers matched to catalog products.
        constraints: Live intent (decides whether a live price is the effective one).
        spoken_max_words: Word budget of the spoken summary.

    Returns:
        A draft about ``product`` alone, ending with a follow-up question.
    """
    ctx = _Context(Evidence(products=[product]), offers, constraints, spoken_max_words, (), ())
    price = ctx.price(product)
    where = f"live at {price.store}" if price.web_citation and price.store else "in the catalog"
    facts = (
        f"{short_title(product.title)} is {format_price(price.value)} {where} "
        f"with {product.rating:.1f} stars."
    )
    return DraftAnswer(
        spoken_text=fit_spoken([facts], DETAILS_QUESTION, spoken_max_words),
        answer_text="\n".join([_product_line(product, offers), CATALOG_PRICE_NOTE]),
        recommended_doc_ids=[product.doc_id],
        follow_up_question=DETAILS_QUESTION,
    )


def unavailable_answer(reason: str) -> DraftAnswer:
    """Answer when the catalog tool failed (MCP server down, index missing …).

    Args:
        reason: Technical reason, shown in small print for transparency.
    """
    return DraftAnswer(
        spoken_text=f"Sorry, the product catalog is temporarily unavailable. {RETRY_QUESTION}",
        answer_text=(
            "Sorry, the product catalog is temporarily unavailable, so I can't make a grounded "
            "recommendation right now. Please try again in a moment.\n\n"
            f"(Technical detail: {reason})"
        ),
        follow_up_question=RETRY_QUESTION,
    )


def safety_answer(
    assessment: SafetyAssessment,
    kb: SafetyKB,
    prompts: PromptLibrary,
    *,
    spoken_max_words: int = DEFAULT_SPOKEN_MAX_WORDS,
) -> DraftAnswer:
    """Render the refusal / safety guidance for an unsafe request.

    The spoken text always keeps the refusal, the emergency line and the question; the
    short hazard sentence is left out when it would exceed the word budget (the screen
    answer always explains the hazard).

    Args:
        assessment: The safety verdict (category and matched hazard rule).
        kb: Safety knowledge base (wording, hazards, official sources).
        prompts: Prompt library holding the ``safety_response`` templates.
        spoken_max_words: Spoken-word budget of the spoken text.

    Returns:
        The safety answer, with Poison Control or crisis-line contacts when relevant.
    """
    response = kb.response_for(assessment.category)
    hazard = kb.hazard(assessment.matched_rule)
    emergency = kb.emergency_lines[response.emergency]
    values = {
        "refusal": response.refusal,
        "explanation": hazard.explanation if hazard else "",
        "advice": response.advice,
        "emergency": emergency.answer,
        "sources": f"Sources: {'; '.join(hazard.sources)}" if hazard else "",
        "hazard_short": f"Together they make {hazard.produces}." if hazard else "",
        "emergency_short": emergency.spoken,
        "follow_up": response.follow_up,
    }
    spoken_template = prompts.section(SAFETY_PROMPT, "Spoken")
    spoken = _render(spoken_template, values)
    if spoken_word_count(spoken) > spoken_max_words:
        spoken = _render(spoken_template, {**values, "hazard_short": ""})
    return DraftAnswer(
        spoken_text=spoken,
        answer_text=_render(prompts.section(SAFETY_PROMPT, "Answer"), values),
        follow_up_question=response.follow_up,
    )


def clarify_answer(question: str) -> DraftAnswer:
    """Ask exactly one clarifying question."""
    return DraftAnswer(spoken_text=question, answer_text=question, follow_up_question=question)


def scope_answer() -> DraftAnswer:
    """Explain what the assistant can do when a request is out of scope."""
    return DraftAnswer(
        spoken_text=f"I can only help with household cleaning products. {SCOPE_QUESTION}",
        answer_text=(
            "I can help you find and compare household cleaning products — for example "
            "cleaners for stainless steel, granite, glass or floors — using a private product "
            f"catalog and, when you ask, live prices. {SCOPE_QUESTION}"
        ),
        follow_up_question=SCOPE_QUESTION,
    )


# --------------------------------------------------------------------------- notices


def retrieval_notices(
    constraints: Constraints,
    *,
    live_status: ToolStatus | None,
    live_hits: int,
    relaxed: Sequence[str],
) -> list[Notice]:
    """Describe retrieval facts the user must know (unchecked live prices, relaxed filters).

    Args:
        constraints: The turn's constraints (``needs_live``).
        live_status: Status of the ``web.search`` call (``None`` when it did not run).
        live_hits: Number of web results returned.
        relaxed: Soft filters relaxed by the retrieval loop.

    Returns:
        Notices in display order.
    """
    notices: list[Notice] = []
    if constraints.needs_live and live_status != "ok":
        reason = _LIVE_FAILURE_REASONS.get(live_status, _LIVE_FAILURE_REASONS["error"])
        notices.append(
            Notice(
                answer=(
                    f"Live prices could not be checked ({reason}), so the prices shown are "
                    "from the 2023 catalog snapshot."
                ),
                spoken="I couldn't check live prices, so these are catalog prices.",
            )
        )
    elif constraints.needs_live and live_hits == 0:
        notices.append(
            Notice(answer="No live listings were found, so the prices shown are catalog prices.")
        )
    if relaxed:
        names = ", ".join(_FILTER_NAMES.get(name, name) for name in relaxed)
        notices.append(
            Notice(
                answer=(
                    f"No product matched every filter, so I relaxed the {names} filter: the "
                    "products shown are alternatives."
                ),
                spoken=_relaxed_spoken(constraints),
            )
        )
    return notices


def finalize_answer(
    draft: DraftAnswer,
    notices: Sequence[Notice],
    warnings: Sequence[str],
    spoken_max_words: int,
) -> DraftAnswer:
    """Add notices and safety warnings to the answer and speak the notices first.

    Leading notices (what was declined) open the on-screen answer; the others and the
    warnings follow it.

    Spoken notices are always kept: when they do not fit the word budget, the draft's
    spoken sentences are dropped from the end, but its closing question stays.
    """
    leading = [notice.answer for notice in notices if notice.leading]
    trailing = [notice.answer for notice in notices if not notice.leading]
    answer = "\n\n".join([*leading, draft.answer_text, *trailing, *warnings])
    spoken_notices = [notice.spoken for notice in notices if notice.spoken]
    spoken = (
        _prepend_spoken(draft.spoken_text, spoken_notices, spoken_max_words)
        if spoken_notices
        else draft.spoken_text
    )
    return draft.model_copy(update={"answer_text": answer, "spoken_text": spoken})


# --------------------------------------------------------------------------- helpers


def _recommendation(
    picks: Sequence[ProductHit], alternatives: Sequence[ProductHit], ctx: _Context
) -> DraftAnswer:
    count = len(picks)
    shown = alternatives[:RECOMMENDATIONS]
    lines = [_recommendation_heading(count, ctx)]
    lines += [f"{rank}. {_product_line(p, ctx.offers)}" for rank, p in enumerate(picks, start=1)]
    lines += [_alternative_line(p, ctx) for p in shown]
    lines += _missing_brand_lines([*picks, *shown], ctx)
    lines += _out_of_catalog_lines(ctx.evidence, ctx.offers)
    lines.append(CATALOG_PRICE_NOTE)
    top = picks[0]
    question = COMPARE_QUESTION if count > 1 else DETAILS_QUESTION
    top_pick = (
        f"My top pick is {short_title(top.title)} {_spoken_price(ctx.price(top))} "
        f"with {top.rating:.1f} stars."
    )
    summary = _spoken_summary(count, ctx)
    return DraftAnswer(
        spoken_text=fit_spoken(
            [summary, top_pick], question, ctx.spoken_max_words, drop_first=[summary]
        ),
        answer_text="\n".join(lines),
        recommended_doc_ids=[p.doc_id for p in picks],
        follow_up_question=question,
    )


def _recommendation_heading(count: int, ctx: _Context) -> str:
    budget = _budget_phrase(ctx.constraints)
    if ctx.relaxed:
        noun = "alternative" if count == 1 else "alternatives"
        return f"Here {'is' if count == 1 else 'are'} {count_word(count)} {noun}{budget}:"
    if ctx.comparing:
        return f"Comparing {_joined(ctx.compared)}{budget}:"
    return f"Here are the top {count} catalog {'match' if count == 1 else 'matches'}{budget}:"


def _spoken_summary(count: int, ctx: _Context) -> str:
    """First spoken sentence ("" when the spoken relaxed-filter notice says it instead)."""
    budget = _budget_phrase(ctx.constraints, spoken=True)
    if ctx.relaxed:
        return ""
    if ctx.comparing:
        return f"I compared {_joined(ctx.compared)}{budget}."
    return f"I found {count_word(count)} option{'s' if count > 1 else ''}{budget}."


def _missing_brand_lines(shown: Sequence[ProductHit], ctx: _Context) -> list[str]:
    """Say which compared brands have no product among those shown."""
    budget = _budget_phrase(ctx.constraints)
    return [
        f"No {name} product{budget} came up in the catalog search."
        for name in ctx.compared
        if not any(mentions_brand(product, name) for product in shown)
    ]


def _joined(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _alternatives_only(alternatives: Sequence[ProductHit], ctx: _Context) -> DraftAnswer:
    closest = alternatives[0]
    price = ctx.price(closest)
    shown = alternatives[:RECOMMENDATIONS]
    live = any(ctx.price(p).web_citation for p in shown)
    basis = " at current prices" if live else ""
    lines = [
        f"I couldn't find a catalog match{_budget_phrase(ctx.constraints)}{basis}. "
        "The closest options are:"
    ]
    lines += [_alternative_line(p, ctx) for p in shown]
    lines += _missing_brand_lines(shown, ctx)
    lines.append(CATALOG_PRICE_NOTE)
    spoken_budget = _budget_phrase(ctx.constraints, spoken=True)
    nothing = (
        f"Nothing fits{spoken_budget} at current prices."
        if price.web_citation
        else f"Nothing in the catalog fits{spoken_budget}."
    )
    spoken = fit_spoken(
        [nothing, f"The closest is {short_title(closest.title)} {_spoken_price(price)}."],
        WIDEN_QUESTION,
        ctx.spoken_max_words,
    )
    return DraftAnswer(
        spoken_text=spoken, answer_text="\n".join(lines), follow_up_question=WIDEN_QUESTION
    )


def _no_match(constraints: Constraints) -> DraftAnswer:
    subject = f' for "{constraints.search_text}"' if constraints.search_text else ""
    question = "Would you like to try a different budget, surface or brand?"
    return DraftAnswer(
        spoken_text=f"I couldn't find a match in the catalog. {question}",
        answer_text=(
            f"I couldn't find any catalog products{subject}{_budget_phrase(constraints)}. "
            f"{question}"
        ),
        follow_up_question=question,
    )


def _product_line(product: ProductHit, offers: Sequence[ReconciledOffer]) -> str:
    unit = f" ({format_price(product.price_per_oz)}/oz)" if product.price_per_oz else ""
    attributes = attributes_text(product)
    details = f"; {attributes}" if attributes != "n/a" else ""
    line = (
        f"{product.title} — {format_price(product.price)}{unit}, {product.rating:.1f} stars "
        f"from {product.rating_count:,} ratings{details} [{product.doc_id}]."
    )
    offer = offer_for(product.doc_id, offers)
    if offer is None or offer.live_price is None:
        return line
    store = offer.source or "A live listing"
    live = f" Live price at {store}: {format_price(offer.live_price)} [{offer.web_citation}]"
    if offer.conflict and offer.price_delta_pct is not None:
        live += (
            f", {abs(offer.price_delta_pct):.0%} different from the catalog price — "
            "check the store before buying"
        )
    return f"{line}{live}."


def _alternative_line(product: ProductHit, ctx: _Context) -> str:
    price = ctx.price(product)
    gap = _budget_gap(price.value, ctx.constraints)
    return (
        f"Alternative ({gap}): {product.title} — {_price_text(product, price)}, "
        f"{product.rating:.1f} stars [{product.doc_id}]."
    )


def _price_text(product: ProductHit, price: _Price) -> str:
    """A stated price with its source: a live price is cited to its web result."""
    if price.web_citation is None:
        return format_price(price.value)
    store = f" at {price.store}" if price.store else ""
    return (
        f"{format_price(price.value)} live{store} [{price.web_citation}], "
        f"catalog {format_price(product.price)}"
    )


def _spoken_price(price: _Price) -> str:
    live = "a live price of " if price.web_citation else ""
    return f"at {live}{format_price(price.value)}"


def _budget_distance(price: float, constraints: Constraints) -> float:
    high, low = constraints.budget_max, constraints.budget_min
    above = price - high if high is not None and price > high else 0.0
    below = low - price if low is not None and price < low else 0.0
    return above + below


def _budget_gap(price: float, constraints: Constraints) -> str:
    """Describe where ``price`` lies outside the budget ("slightly over your $15 budget")."""
    high, low = constraints.budget_max, constraints.budget_min
    if high is not None and price > high:
        slightly = "slightly " if price <= high * (1 + SLIGHTLY_OFF_BUDGET_PCT) else ""
        return f"{slightly}over your {format_budget(high)} budget"
    if low is not None and price < low:
        slightly = "slightly " if price >= low * (1 - SLIGHTLY_OFF_BUDGET_PCT) else ""
        return f"{slightly}below your {format_budget(low)} minimum"
    return "outside your budget"


def _out_of_catalog_lines(evidence: Evidence, offers: Sequence[ReconciledOffer]) -> list[str]:
    matched = {offer.web_citation for offer in offers}
    unmatched = [(cid, hit) for cid, hit in citable_web(evidence) if cid not in matched]
    unmatched = unmatched[:OUT_OF_CATALOG_LISTINGS]
    lines = []
    for cid, hit in unmatched:
        price = f" — {format_price(hit.price)}" if hit.price is not None else ""
        store = f" at {hit.source}" if hit.source else ""
        lines.append(f"Live listing outside the catalog: {hit.title}{price}{store} [{cid}].")
    return lines


def _budget_phrase(constraints: Constraints, *, spoken: bool = False) -> str:
    """Spoken: "under $15"; on screen the word budget or minimum is always named."""
    low, high = constraints.budget_min, constraints.budget_max
    if low is not None and high is not None:
        low_text, high_text = format_budget(low), format_budget(high)
        if spoken:
            return f" between {low_text} and {high_text}"
        return f" within your {low_text}–{high_text} budget"
    if high is not None:
        return (
            f" under {format_budget(high)}"
            if spoken
            else f" within your {format_budget(high)} budget"
        )
    if low is not None:
        return (
            f" above {format_budget(low)}"
            if spoken
            else f" at or above your {format_budget(low)} minimum"
        )
    return ""


def _relaxed_spoken(constraints: Constraints) -> str:
    need = " ".join(constraints.search_text.split()[:SHORT_TITLE_WORDS])
    subject = f" for {need}" if need else ""
    budget = _budget_phrase(constraints, spoken=True)
    return f"I couldn't find an exact match{subject}{budget}, so these are alternatives."


def _prepend_spoken(spoken: str, notices: Sequence[str], max_words: int) -> str:
    """Speak ``notices`` first, then as much of ``spoken`` as fits, keeping its question."""
    sentences = [part for part in _SPOKEN_SENTENCE_BREAK.split(spoken.strip()) if part]
    question = sentences.pop() if sentences and sentences[-1].endswith("?") else ""
    return fit_spoken([*notices, *sentences], question, max_words).strip()


def _render(template: str, values: dict[str, str]) -> str:
    text = Template(template).safe_substitute(values)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
