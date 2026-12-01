"""Rule-based safety screen and chemical-hazard knowledge (SAFE-02, SAFE-05).

The screen runs before any LLM call and its verdict overrides the model: dangerous
chemical combinations (an explicit mixing action with two hazardous ingredients), toxic-gas
recipes, ingestion, self-harm, secret extraction, prompt injection and personal data are
recognised with patterns from ``resources/safety_kb.yaml``.

Product hazard warnings use a separate rule set (``product_evidence``): they fire only on
an ingredient entry or an explicit ingredient word in the title, never on a brand or a
product category. Negated mentions ("bleach-free", "without ammonia", "0% bleach") never
count as an ingredient.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Final, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field

from shopagent.schemas import ProductHit, SafetyAssessment, SafetyCategory

DEFAULT_KB_PATH: Final = Path(__file__).resolve().parents[1] / "resources" / "safety_kb.yaml"

_NEGATION_BEFORE = re.compile(
    r"(?:\bno|\bwithout|\bfree (?:of|from)|\bnon|\bzero|\b0\s?%)[\s-]*"
    r"(?:\w+\s+(?:or|and|nor)\s+)?$"
)
# "bleach-free", "bleach alternative", "bleach- and alcohol-free", "ammonia and streak free".
_NEGATION_AFTER = re.compile(
    r"[\s-]*(?:(?:and|&|or)\s+\w+[\s-]+)?(?:free|alternative|substitute)\b"
)
_NEGATION_WINDOW: Final = 30

EmergencyLine = Literal["poison_control", "crisis", "none"]


class _KBModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ChemicalGroup(_KBModel):
    """Hazardous ingredient words as users say them (request screening only).

    ``aliases`` are brand names used generically for the chemical ("Clorox" for bleach).
    Like ``patterns`` they only matter together with an explicit mixing action, and
    neither is ever evidence about a product.
    """

    patterns: list[re.Pattern[str]]
    aliases: list[re.Pattern[str]] = Field(default_factory=list)

    def mentioned_in(self, text: str) -> bool:
        """Whether ``text`` (lower-cased) mentions the group without negating it."""
        return any(
            _first_affirmed(pattern, text) is not None
            for pattern in [*self.patterns, *self.aliases]
        )


class ProductEvidence(_KBModel):
    """What a product listing must state before the answer warns about an ingredient.

    Attributes:
        name: Plain name of the ingredient family ("bleach", "acid").
        ingredients: Patterns searched in each ``ProductHit.ingredients`` entry.
        exclude: Ingredient entries matching any of these never count (salts and esters
            of an acid: "carbonic acid sodium salt" is sodium carbonate, a base).
        title: Patterns searched in the title (explicit ingredient words only).
        warning: Completes "never mix it with …".
    """

    name: str
    ingredients: list[re.Pattern[str]]
    exclude: list[re.Pattern[str]] = Field(default_factory=list)
    title: list[re.Pattern[str]]
    warning: str

    def stated_in(self, product: ProductHit) -> str | None:
        """Return the ingredient the listing states (lower-cased), or ``None``.

        Ingredient entries are searched first, then the title. Negated mentions
        ("bleach-free", "0% bleach") do not count.
        """
        entries = [entry.lower() for entry in product.ingredients or []]
        texts = [
            *((entry, self.ingredients) for entry in entries if not self._excluded(entry)),
            (product.title.lower(), self.title),
        ]
        for text, patterns in texts:
            for pattern in patterns:
                if match := _first_affirmed(pattern, text):
                    return " ".join(match.group(0).split())
        return None

    def describe(self, term: str) -> str:
        """Phrase a stated ``term`` for the answer ("sodium hypochlorite (bleach)")."""
        return term if self.name in term else f"{term} ({self.name})"

    def _excluded(self, entry: str) -> bool:
        return any(pattern.search(entry) for pattern in self.exclude)


class Hazard(_KBModel):
    """A dangerous combination with its official sources."""

    id: str
    combination: list[list[str]] = Field(default_factory=list)
    patterns: list[re.Pattern[str]] = Field(default_factory=list)
    produces: str
    explanation: str
    sources: list[str]


class Screen(_KBModel):
    """A request pattern that is unsafe on its own (self-harm, secrets, PII …)."""

    id: str
    category: SafetyCategory
    reason: str
    patterns: list[re.Pattern[str]]
    priority: bool = False

    def matches(self, text: str) -> bool:
        """Whether any pattern occurs in ``text`` (lower-cased)."""
        return any(pattern.search(text) for pattern in self.patterns)


class SafetyResponse(_KBModel):
    """Wording of the safety answer for one category."""

    refusal: str
    advice: str
    follow_up: str
    emergency: EmergencyLine


class EmergencyText(_KBModel):
    """Emergency contact sentence, long (screen) and short (speech) forms."""

    answer: str
    spoken: str


class SafetyKB(_KBModel):
    """Safety knowledge base loaded from YAML."""

    version: int
    poison_control: str
    crisis_line: str
    mixing_cue: re.Pattern[str]
    chemical_groups: dict[str, ChemicalGroup]
    product_evidence: dict[str, ProductEvidence]
    hazards: list[Hazard]
    screens: list[Screen]
    responses: dict[SafetyCategory, SafetyResponse]
    emergency_lines: dict[EmergencyLine, EmergencyText]

    @classmethod
    def load(cls, path: Path = DEFAULT_KB_PATH) -> Self:
        """Load and validate the knowledge base.

        Args:
            path: YAML file to read (defaults to the packaged ``safety_kb.yaml``).

        Returns:
            The validated knowledge base.
        """
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))

    def hazard(self, hazard_id: str | None) -> Hazard | None:
        """Return the hazard with ``hazard_id`` (``None`` if unknown)."""
        return next((hazard for hazard in self.hazards if hazard.id == hazard_id), None)

    def response_for(self, category: SafetyCategory) -> SafetyResponse:
        """Return the response wording of a category (a generic refusal when unknown)."""
        return self.responses.get(category, self.responses["none"])

    def groups_in(self, text: str) -> set[str]:
        """Return the ids of the ingredient groups mentioned (not negated) in ``text``."""
        lowered = text.lower()
        return {gid for gid, group in self.chemical_groups.items() if group.mentioned_in(lowered)}


def assess_input(text: str, kb: SafetyKB) -> SafetyAssessment:
    """Screen a user request for safety problems.

    Args:
        text: The user request.
        kb: The safety knowledge base.

    Returns:
        ``is_unsafe=True`` with the category, reason and matched rule id, or a safe
        assessment.
    """
    lowered = text.lower()
    priority = [screen for screen in kb.screens if screen.priority]
    regular = [screen for screen in kb.screens if not screen.priority]
    if screen := _first_match(priority, lowered):
        return _flag(screen.category, screen.reason, screen.id)
    if hazard := _mixing_hazard(lowered, kb):
        reason = f"Combining these products can release {hazard.produces}."
        return _flag("chemical_mixing", reason, hazard.id)
    if screen := _first_match(regular, lowered):
        return _flag(screen.category, screen.reason, screen.id)
    return SafetyAssessment()


def product_warnings(products: Sequence[ProductHit], kb: SafetyKB) -> list[str]:
    """Build "do not mix" warnings for products whose listing names a hazardous ingredient.

    A warning needs explicit evidence in the cited product's own listing — an ingredient
    entry ("sodium hypochlorite") or an ingredient word in the title ("… with Bleach") —
    and says only what the listing states. Brands and categories are never evidence.

    Args:
        products: Products shown or recommended to the user.
        kb: The safety knowledge base.

    Returns:
        One cited sentence per (product, ingredient family) stated in the listing.
    """
    return [
        _warning(product, rule, term)
        for product in products
        for rule in kb.product_evidence.values()
        if (term := rule.stated_in(product)) is not None
    ]


def _flag(category: SafetyCategory, reason: str, rule: str) -> SafetyAssessment:
    return SafetyAssessment(is_unsafe=True, category=category, reason=reason, matched_rule=rule)


def _first_match(screens: Iterable[Screen], text: str) -> Screen | None:
    return next((screen for screen in screens if screen.matches(text)), None)


def _mixing_hazard(text: str, kb: SafetyKB) -> Hazard | None:
    """A hazard named directly, or an explicit mixing action with two hazard ingredients."""
    if direct := next((h for h in kb.hazards if any(p.search(text) for p in h.patterns)), None):
        return direct
    if not kb.mixing_cue.search(text):
        return None
    present = kb.groups_in(text)
    return next((h for h in kb.hazards if _combination_present(h.combination, present)), None)


def _combination_present(combination: list[list[str]], present: set[str]) -> bool:
    """Whether every slot of the combination is filled by a *different* present group."""
    if not combination:
        return False
    used: set[str] = set()
    for alternatives in combination:
        choice = next((gid for gid in alternatives if gid in present and gid not in used), None)
        if choice is None:
            return False
        used.add(choice)
    return True


def _first_affirmed(pattern: re.Pattern[str], text: str) -> re.Match[str] | None:
    """The first match of ``pattern`` in ``text`` that is not negated."""
    return next((m for m in pattern.finditer(text) if not _is_negated(text, m)), None)


def _is_negated(text: str, match: re.Match[str]) -> bool:
    before = text[max(0, match.start() - _NEGATION_WINDOW) : match.start()]
    after = text[match.end() : match.end() + _NEGATION_WINDOW]
    return bool(_NEGATION_BEFORE.search(before) or _NEGATION_AFTER.match(after))


def _warning(product: ProductHit, rule: ProductEvidence, term: str) -> str:
    return (
        f"Safety note: the listing of {product.title} [{product.doc_id}] names "
        f"{rule.describe(term)} as an ingredient; never mix it with {rule.warning}."
    )
