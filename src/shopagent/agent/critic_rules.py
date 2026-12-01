"""Deterministic grounding checks run on every draft before the LLM critic (ORCH-12, SAFE-03/04).

Each rule returns :class:`~shopagent.schemas.CriticIssue` objects; any ``error`` fails the
draft. Rules: ``unknown_citation`` (ids not in this turn's citable evidence),
``uncited_recommendation``, ``unsupported_number`` (prices/ratings not in the sources
cited for them), ``over_budget``, ``undisclosed_over_budget`` (alternatives outside the
budget shown without saying so), ``unsupported_claim`` (certifications or health claims
absent from the sources cited for them), ``wrong_reference`` (a follow-up about one
product answered about another), ``spoken_too_long`` and ``missing_follow_up`` (warning).

Grounding is checked **per sentence**: a price, rating or claim must belong to the
sources that sentence cites — catalog facts for an ``[amz23:…]`` id, the price of the
cited result for ``[web:n]``. A sentence without citations (the spoken summary never has
any) is attributed to the products it names, else to the nearest cited sentence of the
same paragraph, else to everything the draft cites or recommends. Ratings come only from
product rating fields, never from review-snippet stars.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Final, Literal, NamedTuple

from shopagent.agent.policy import refers_to
from shopagent.agent.reconcile import CITABLE_WEB_RESULTS, effective_price
from shopagent.agent.rules import normalize_numbers
from shopagent.agent.text import humanize_label, short_title, spoken_word_count
from shopagent.config import Settings
from shopagent.schemas import (
    CATALOG_PREFIX,
    WEB_PREFIX,
    Constraints,
    CriticIssue,
    DraftAnswer,
    Evidence,
    ProductHit,
    ReconciledOffer,
    WebHit,
    citation_id,
)

Severity = Literal["error", "warning"]

PRICE_TOLERANCE: Final = 0.011
RATING_TOLERANCE: Final = 0.051
MIN_BRAND_CHARS: Final = 3
_CITATION_BLOCK: Final = re.compile(r"\[([^\[\]]+)\]")
_CATALOG_ID: Final = re.compile(rf"^{CATALOG_PREFIX}:[A-Za-z0-9]+$")
_WEB_ID: Final = re.compile(rf"^{WEB_PREFIX}:\d+$")
_SENTENCE_BREAK: Final = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])")
_PRICE: Final = re.compile(
    r"\$\s?(\d[\d,]*(?:\.\d{1,2})?)|\b(\d[\d,]*(?:\.\d{1,2})?)\s*(?:dollars?|bucks|usd)\b",
    re.IGNORECASE,
)
# "rated" needs a decimal: number words are digitised first, so "the top-rated one" would
# otherwise read as a 1.0 rating; an integer rating still matches as "4 stars".
_RATING: Final = re.compile(
    r"\b([0-5](?:\.\d)?)(?:\s*-\s*|\s+)stars?\b"
    r"|\brated\s+([0-5]\.\d)\b"
    r"|\b([0-5]\.\d)\s*/\s*5\b"
    r"|\b([0-5](?:\.\d)?)\s+out\s+of\s+5\b",
    re.IGNORECASE,
)


_BUDGET_WORD: Final = re.compile(r"\b(?:budget|minimum)\b", re.IGNORECASE)


class Claim(NamedTuple):
    """A certification, health or ingredient claim that must appear in the evidence."""

    name: str
    pattern: re.Pattern[str]


CLAIMS: Final = tuple(
    Claim(name, re.compile(pattern, re.IGNORECASE))
    for name, pattern in (
        ("non-toxic", r"\bnon[\s-]?toxic\b"),
        ("EPA / Safer Choice", r"\bepa\b|\bsafer choice\b"),
        ("safe for kids or pets", r"\bsafe (?:for|around) (?:kids|children|babies|pets)\b"),
        ("child/pet safe", r"\b(?:kid|child|baby|pet)[\s-]safe\b"),
        ("hypoallergenic", r"\bhypoallergenic\b"),
        ("certified", r"\bcertified\b"),
        ("organic", r"\borganic\b"),
        ("plant-based", r"\bplant[\s-]?based\b"),
        ("biodegradable", r"\bbiodegradable\b"),
        ("chemical-free", r"\bchemical[\s-]free\b"),
        ("food-safe", r"\bfood[\s-]safe\b"),
        ("dermatologist tested", r"\bdermatologist[\s-]tested\b"),
    )
)


def check(
    draft: DraftAnswer,
    evidence: Evidence,
    offers: Sequence[ReconciledOffer],
    constraints: Constraints,
    settings: Settings,
) -> list[CriticIssue]:
    """Run every grounding rule on a draft answer.

    Args:
        draft: The answer to check.
        evidence: Everything retrieved this turn.
        offers: Live offers matched to catalog products.
        constraints: The user's constraints (budget, live intent).
        settings: Provides ``spoken_max_words``.

    Returns:
        All issues found (errors and warnings).
    """
    sources = _Sources.build(evidence, offers, constraints)
    issues = [
        *_unknown_citations(draft, sources),
        *_uncited_recommendations(draft),
        *_ungrounded_facts(draft, sources),
        *_over_budget(draft, evidence, offers, constraints),
        *_undisclosed_over_budget(draft, evidence, constraints),
        *_wrong_reference(draft, evidence, constraints),
        *_spoken_length(draft, settings.spoken_max_words),
        *_follow_up(draft),
    ]
    unique: dict[tuple[str, str], CriticIssue] = {}
    for issue in issues:
        unique.setdefault((issue.rule, issue.message), issue)
    return list(unique.values())


def errors_in(issues: Sequence[CriticIssue]) -> list[CriticIssue]:
    """Return the issues with ``error`` severity."""
    return [issue for issue in issues if issue.severity == "error"]


def cited_ids(text: str) -> list[str]:
    """Return every ``amz23:…`` / ``web:n`` id cited in ``[...]`` markers, in order."""
    ids = (
        token.strip()
        for block in _CITATION_BLOCK.findall(text)
        for token in re.split(r"[,;]", block)
    )
    return [token for token in ids if _CATALOG_ID.match(token) or _WEB_ID.match(token)]


def citable_web(evidence: Evidence) -> list[tuple[str, WebHit]]:
    """The web results the answer may cite, with their ids (``web:1`` …)."""
    hits = evidence.web[:CITABLE_WEB_RESULTS]
    return [(citation_id("web", index), hit) for index, hit in enumerate(hits, start=1)]


def within_budget(price: float, constraints: Constraints) -> bool:
    """Whether ``price`` respects the budget bounds (with a one-cent tolerance)."""
    too_high = (
        constraints.budget_max is not None and price > constraints.budget_max + PRICE_TOLERANCE
    )
    too_low = (
        constraints.budget_min is not None and price < constraints.budget_min - PRICE_TOLERANCE
    )
    return not (too_high or too_low)


# --------------------------------------------------------------------------- sources


@dataclass(frozen=True, slots=True)
class _Facts:
    """Values a sentence may state: prices, ratings and the text that backs claims."""

    prices: tuple[float, ...] = ()
    ratings: tuple[float, ...] = ()
    text: str = ""

    def __or__(self, other: _Facts) -> _Facts:
        return _Facts(
            self.prices + other.prices,
            self.ratings + other.ratings,
            "\n".join(part for part in (self.text, other.text) if part),
        )

    def without_text(self) -> _Facts:
        """The same numbers without claim text (for implied, uncited sources)."""
        return _Facts(self.prices, self.ratings)


@dataclass(frozen=True, slots=True)
class _Sources:
    """Facts of every citable source of the turn, keyed by citation id."""

    facts: dict[str, _Facts]
    linked_web: dict[str, tuple[str, ...]]
    names: dict[str, tuple[str, ...]]
    always: _Facts

    @classmethod
    def build(
        cls, evidence: Evidence, offers: Sequence[ReconciledOffer], constraints: Constraints
    ) -> _Sources:
        """Index the catalog products, the citable web results and the budget."""
        products = [*evidence.products, *evidence.over_budget]
        facts = {p.doc_id: _catalog_facts(p) for p in products}
        facts |= {cid: _web_facts(cid, hit, offers) for cid, hit in citable_web(evidence)}
        linked: dict[str, tuple[str, ...]] = {}
        for offer in offers:
            if offer.web_citation in facts:
                linked[offer.doc_id] = (*linked.get(offer.doc_id, ()), offer.web_citation)
        budget = tuple(b for b in (constraints.budget_max, constraints.budget_min) if b)
        floor = (constraints.rating_min,) if constraints.rating_min is not None else ()
        return cls(
            facts=facts,
            linked_web=linked,
            names={p.doc_id: _names(p) for p in products},
            always=_Facts(prices=budget, ratings=floor),
        )

    @property
    def ids(self) -> set[str]:
        """Every citable id (catalog products and the first web results)."""
        return set(self.facts)

    def cited(self, ids: Iterable[str]) -> _Facts:
        """Facts of explicitly cited sources (claim text included)."""
        return self._union(self.facts.get(cid, _Facts()) for cid in ids)

    def implied(self, ids: Iterable[str]) -> _Facts:
        """Facts of sources a sentence refers to without citing them.

        Catalog products bring their own facts plus the live prices of their matched
        offers; claim text comes only from the catalog, never from an uncited web result.
        """
        parts: list[_Facts] = []
        for cid in ids:
            own = self.facts.get(cid, _Facts())
            parts.append(own if _CATALOG_ID.match(cid) else own.without_text())
            parts += [self.facts[web].without_text() for web in self.linked_web.get(cid, ())]
        return self._union(parts)

    def named_in(self, sentence: str) -> list[str]:
        """Catalog ids of the products a sentence names (brand or short title)."""
        lowered = sentence.lower()
        return [
            doc_id
            for doc_id, names in self.names.items()
            if any(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", lowered) for name in names)
        ]

    def _union(self, parts: Iterable[_Facts]) -> _Facts:
        result = self.always
        for part in parts:
            result |= part
        return result


def _catalog_facts(product: ProductHit) -> _Facts:
    prices = (product.price, product.price_per_oz, product.price_per_count)
    text = [product.title, *product.features, *(product.ingredients or [])]
    text += [humanize_label(label) for label in product.eco_attributes]
    return _Facts(
        prices=tuple(p for p in prices if p is not None),
        ratings=(product.rating,),
        text="\n".join(text),
    )


def _web_facts(cid: str, hit: WebHit, offers: Sequence[ReconciledOffer]) -> _Facts:
    deltas = tuple(
        abs(offer.live_price - offer.catalog_price)
        for offer in offers
        if offer.web_citation == cid and offer.live_price is not None
    )
    price = (hit.price,) if hit.price is not None else ()
    return _Facts(prices=price + deltas, text=f"{hit.title}\n{hit.snippet}")


def _names(product: ProductHit) -> tuple[str, ...]:
    brand = (product.brand or "").lower()
    names = [short_title(product.title).lower()]
    if len(brand) >= MIN_BRAND_CHARS:
        names.append(brand)
    return tuple(names)


# --------------------------------------------------------------------------- sentences


class _Sentence(NamedTuple):
    text: str
    cited: tuple[str, ...]
    paragraph: int


def _sentences(text: str) -> list[_Sentence]:
    sentences: list[_Sentence] = []
    for paragraph, block in enumerate(text.splitlines()):
        for part in _SENTENCE_BREAK.split(block):
            if part.strip():
                sentences.append(_Sentence(part, tuple(cited_ids(part)), paragraph))
    return sentences


def _scoped(text: str, sources: _Sources, draft_ids: Sequence[str]) -> Iterator[tuple[str, _Facts]]:
    """Yield each sentence of ``text`` with the facts it may state."""
    sentences = _sentences(text)
    for index, sentence in enumerate(sentences):
        if sentence.cited:
            yield sentence.text, sources.cited(sentence.cited)
        elif named := sources.named_in(sentence.text):
            yield sentence.text, sources.implied(named)
        elif nearest := _nearest_citations(sentences, index):
            yield sentence.text, sources.cited(nearest)
        else:
            yield sentence.text, sources.implied(draft_ids or sorted(sources.ids))


def _nearest_citations(sentences: Sequence[_Sentence], index: int) -> tuple[str, ...]:
    """Citations of the closest cited sentence in the same paragraph (earlier wins ties)."""
    paragraph = sentences[index].paragraph
    candidates = [
        (abs(other - index), other > index, sentence.cited)
        for other, sentence in enumerate(sentences)
        if sentence.paragraph == paragraph and sentence.cited
    ]
    return min(candidates)[2] if candidates else ()


# --------------------------------------------------------------------------- rules


def _issue(rule: str, message: str, severity: Severity = "error") -> CriticIssue:
    return CriticIssue(rule=rule, severity=severity, message=message)


def _unknown_citations(draft: DraftAnswer, sources: _Sources) -> Iterator[CriticIssue]:
    known = sources.ids
    for cited in dict.fromkeys([*cited_ids(draft.answer_text), *draft.recommended_doc_ids]):
        if cited not in known:
            yield _issue("unknown_citation", f"{cited} is not in this turn's evidence.")


def _uncited_recommendations(draft: DraftAnswer) -> Iterator[CriticIssue]:
    cited = set(cited_ids(draft.answer_text))
    for doc_id in draft.recommended_doc_ids:
        if doc_id not in cited:
            yield _issue("uncited_recommendation", f"Recommended {doc_id} is never cited.")


def _ungrounded_facts(draft: DraftAnswer, sources: _Sources) -> Iterator[CriticIssue]:
    draft_ids = list(dict.fromkeys([*draft.recommended_doc_ids, *cited_ids(draft.answer_text)]))
    for text in (draft.answer_text, draft.spoken_text):
        for sentence, facts in _scoped(text, sources, draft_ids):
            yield from _sentence_issues(sentence, facts)


def _sentence_issues(sentence: str, facts: _Facts) -> Iterator[CriticIssue]:
    where = f'in "{sentence.strip()}"'
    numbers = normalize_numbers(sentence)
    for match in _PRICE.finditer(numbers):
        value = float(next(group for group in match.groups() if group).replace(",", ""))
        if not _close_to_any(value, facts.prices, PRICE_TOLERANCE):
            yield _issue("unsupported_number", f"Price ${value:.2f} {where} is not in its sources.")
    for match in _RATING.finditer(numbers):
        value = float(next(group for group in match.groups() if group))
        if not _close_to_any(value, facts.ratings, RATING_TOLERANCE):
            yield _issue("unsupported_number", f"Rating {value} {where} is not in its sources.")
    for claim in CLAIMS:
        if claim.pattern.search(sentence) and not claim.pattern.search(facts.text):
            yield _issue(
                "unsupported_claim", f"Claim '{claim.name}' {where} is not in its sources."
            )


def _over_budget(
    draft: DraftAnswer,
    evidence: Evidence,
    offers: Sequence[ReconciledOffer],
    constraints: Constraints,
) -> Iterator[CriticIssue]:
    by_id = {p.doc_id: p for p in [*evidence.products, *evidence.over_budget]}
    for doc_id in draft.recommended_doc_ids:
        product = by_id.get(doc_id)
        if product is None:
            continue
        price = effective_price(product, offers, needs_live=constraints.needs_live)
        if not within_budget(price, constraints):
            yield _issue("over_budget", f"Recommended {doc_id} costs ${price:.2f}, outside budget.")


def _undisclosed_over_budget(
    draft: DraftAnswer, evidence: Evidence, constraints: Constraints
) -> Iterator[CriticIssue]:
    """Products above the budget may be shown only when the answer says so."""
    if constraints.budget_max is None and constraints.budget_min is None:
        return
    over = {product.doc_id for product in evidence.over_budget}
    if over & set(cited_ids(draft.answer_text)) and not _BUDGET_WORD.search(draft.answer_text):
        yield _issue(
            "undisclosed_over_budget",
            "The answer cites products outside the budget: say plainly that they are above "
            "(or below) the user's budget.",
        )


def _wrong_reference(
    draft: DraftAnswer, evidence: Evidence, constraints: Constraints
) -> Iterator[CriticIssue]:
    """A question about a product the user referred to is answered about that product first.

    Applies when ``product_refs`` designate a product in the evidence ("the second one",
    resolved by the router to its title): the first catalog citation must be one of them.
    """
    products = [*evidence.products, *evidence.over_budget]
    referenced = [
        product
        for product in products
        if any(refers_to(ref, product) for ref in constraints.product_refs)
    ]
    if not referenced:
        return
    catalog_ids = {product.doc_id for product in products}
    first = next((cited for cited in cited_ids(draft.answer_text) if cited in catalog_ids), None)
    if first not in {product.doc_id for product in referenced}:
        target = referenced[0]
        yield _issue(
            "wrong_reference",
            f"The user asked about {short_title(target.title)} [{target.doc_id}]; "
            "answer about that product first.",
        )


def _spoken_length(draft: DraftAnswer, max_words: int) -> Iterator[CriticIssue]:
    words = spoken_word_count(draft.spoken_text)
    if words > max_words:
        yield _issue(
            "spoken_too_long",
            f"Spoken text has {words} spoken words (max {max_words}); a price such as $7.25 "
            "is read as five words. Drop a detail or say fewer numbers.",
        )


def _follow_up(draft: DraftAnswer) -> Iterator[CriticIssue]:
    if not draft.spoken_text.rstrip().endswith("?"):
        yield _issue("missing_follow_up", "Spoken text should end with a question.", "warning")


def _close_to_any(value: float, known: Sequence[float], tolerance: float) -> bool:
    return any(abs(value - other) <= tolerance for other in known)
