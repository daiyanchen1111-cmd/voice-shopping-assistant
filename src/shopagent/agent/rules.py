"""Deterministic request understanding: the degraded-mode router.

When no LLM is available (no key, ``DEGRADED_MODE=1``, provider outage) the router falls
back to these rules: regular expressions extract the budget (digits *or* number words,
as Whisper and users say them), surfaces, eco attributes, brands, item form, rating
floor, sort preference and live-information intent, and keyword rules classify the
intent. Brands come from a :class:`~shopagent.brands.BrandVocabulary`: the router node
passes the catalog vocabulary of the index in use; the built-in fallback is the default.
The LLM path also uses :func:`parse_constraints` to backfill a missed budget.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Final, Literal

from shopagent.brands import FALLBACK_VOCABULARY, BrandVocabulary
from shopagent.number_words import NUMBER_PHRASE, WORD_VALUES, phrase_value
from shopagent.schemas import Constraints, EcoAttribute, Intent, SortBy, Surface

Superlative = Literal["best_value", "cheapest", "priciest", "best_rated"]

# --------------------------------------------------------------------------- vocabularies

# Time words only signal a live request next to a price/stock word ("price today", "is it
# available now"); on their own ("clean my oven today") they must not trigger a paid search.
_LIVE_CONTEXT: Final = (
    r"(?:prices?|pricing|priced|costs?|costing|how much|deals?|on sale|sales?|offers?"
    r"|in[\s-]stock|stock|availab(?:le|ility)|sell(?:s|ing)?)"
)
_LIVE_TIME: Final = r"(?:right now|now|today|current(?:ly)?|latest|this week|at the moment)"
LIVE_PATTERN: Final = re.compile(
    r"\b(?:in stock|out of stock|availability|live prices?)\b"
    rf"|\b{_LIVE_CONTEXT}\b[^.?!]*\b{_LIVE_TIME}\b"
    rf"|\b{_LIVE_TIME}\b[^.?!]*\b{_LIVE_CONTEXT}\b",
    re.IGNORECASE,
)
_BUDGET_CLEAR: Final = re.compile(
    r"\bno (?:budget|price limit)\b|\bwithout a budget\b|\bany price(?:\s+is\s+(?:fine|ok(?:ay)?))?"
    r"|\b(?:the\s+)?(?:price|budget|cost)\s+(?:doesn['’]?t|does not|don['’]?t|do not|won['’]?t)"
    r"\s+matter(?:\s+any\s?more)?\b"
    r"|\b(?:price|money|cost) is no object\b|\bregardless of (?:the\s+)?(?:price|cost)\b",
    re.IGNORECASE,
)
_ALTERNATIVES: Final = re.compile(
    r"\b(?:cheaper|less expensive|more affordable|other|others|another|alternatives?|different"
    r"|else|instead|more options|similar)\b",
    re.IGNORECASE,
)
# Position words that point at one row of the previous table (0-based; -1 is the last row).
_ORDINALS: Final[dict[str, int]] = {
    "first": 0,
    "1st": 0,
    "top": 0,
    "second": 1,
    "2nd": 1,
    "third": 2,
    "3rd": 2,
    "fourth": 3,
    "4th": 3,
    "fifth": 4,
    "5th": 4,
    "last": -1,
}
_ORDINAL_WORDS: Final = "|".join(_ORDINALS)
_ORDINAL_REFERENCE: Final = re.compile(
    rf"\b(?:the\s+)?({_ORDINAL_WORDS})\s+(?:one|option|pick|product|item|choice|result)s?\b"
    rf"|\bthe\s+({_ORDINAL_WORDS})\b(?![\s-]+(?:rated|reviewed|time|step|thing|place|day|week"
    r"|month|year|few|couple|two|three|four|five|\d))",
    re.IGNORECASE,
)
_SUPERLATIVES: Final[tuple[tuple[Superlative, str], ...]] = (
    # Unit price first: "cheapest per ounce" selects by $/oz, not by sticker price.
    (
        "best_value",
        r"\b(?:cheapest|lowest|best)(?:\s+price)?\s+(?:per|an?|by\s+the)\s+(?:fl\.?\s*)?"
        r"(?:ounce|oz)\b|\bbest\s+value\b|\b(?:lowest|cheapest|best)\s+unit\s+price\b",
    ),
    ("cheapest", r"\bcheapest\b|\bleast expensive\b|\bmost affordable\b|\blowest[\s-]priced?\b"),
    ("priciest", r"\bmost expensive\b|\bpriciest\b|\bhighest[\s-]priced?\b"),
    ("best_rated", r"\b(?:best|highest|top)[\s-]rated\b|\bbest[\s-]reviewed\b|\bhighest rating\b"),
)

_SURFACE_PATTERNS: Final[tuple[tuple[Surface, str], ...]] = (
    ("stainless_steel", r"\bstainless(?:[\s-]*steel)?\b"),
    ("granite", r"\bgranite\b"),
    ("marble", r"\bmarble\b"),
    ("quartz", r"\bquartz\b"),
    ("stone", r"\bstone\b"),
    ("wood", r"\b(?:hard)?wood(?:en)?\b"),
    ("glass", r"\bglass\b|\bwindows?\b|\bmirrors?\b"),
    ("tile", r"\btiles?\b|\bgrout\b"),
    ("floor", r"\bfloors?\b|\blaminate\b"),
    ("carpet", r"\bcarpets?\b|\brugs?\b"),
    ("upholstery", r"\bupholstery\b|\bcouch(?:es)?\b|\bsofas?\b"),
    ("fabric", r"\bfabrics?\b"),
    ("plastic", r"\bplastics?\b"),
    ("toilet", r"\btoilets?\b"),
    ("oven", r"\bovens?\b"),
    ("grill", r"\bgrills?\b|\bbbq\b|\bbarbecue\b"),
    ("countertop", r"\bcounter(?:top)?s?\b"),
    ("metal", r"\bmetals?\b|\bchrome\b|\bbrass\b|\bcopper\b|\bsilver\b|\baluminum\b"),
)
_SURFACE_REGEX: Final[dict[Surface, str]] = dict(_SURFACE_PATTERNS)
_ECO_PATTERNS: Final[tuple[tuple[EcoAttribute, str], ...]] = (
    ("eco_friendly", r"\beco(?:[\s-]?friendly)?\b|\benvironmentally[\s-]friendly\b"),
    ("natural", r"\b(?:all[\s-])?natural\b(?!\s+stone)"),
    ("plant_based", r"\bplant[\s-]?(?:based|derived)\b"),
    ("biodegradable", r"\bbiodegradable\b"),
    ("non_toxic", r"\bnon[\s-]?toxic\b"),
    ("organic", r"\borganic\b"),
    ("fragrance_free", r"\b(?:fragrance|scent|perfume)[\s-]?free\b|\bunscented\b"),
    ("cruelty_free", r"\bcruelty[\s-]?free\b"),
    ("vegan", r"\bvegan\b"),
)
_ITEM_FORMS: Final[tuple[tuple[str, str], ...]] = (
    ("Spray", r"\bsprays?\b"),
    ("Wipes", r"\bwipes?\b"),
    ("Liquid", r"\bliquid\b"),
    ("Powder", r"\bpowder\b"),
    ("Paste", r"\bpaste\b"),
    ("Gel", r"\bgel\b"),
    ("Cream", r"\bcream\b"),
    ("Foam", r"\bfoam(?:ing)?\b"),
    ("Concentrate", r"\bconcentrated?\b"),
)
_SCENT: Final = re.compile(
    r"\b(lemon|lavender|citrus|orange|pine(?![\s-]?sol)|eucalyptus|peppermint|mint|vanilla|grapefruit|cedar)"
    r"(?:[\s-]scent(?:ed)?)?\b",
    re.IGNORECASE,
)
_SORT_PATTERNS: Final[tuple[tuple[SortBy, str], ...]] = (
    ("price", r"\bcheap(?:est|er)?\b|\bleast expensive\b|\bmost affordable\b|\blowest[\s-]price"),
    ("rating", r"\b(?:best|highest|top)[\s-]rated\b|\bbest[\s-]reviewed\b|\bhighest rating\b"),
    ("value", r"\bbest value\b|\bper (?:ounce|oz)\b|\bbang for\b|\bvalue for money\b"),
)

# --------------------------------------------------------------------------- number words

_DOLLARS_AND_CENTS: Final = re.compile(
    r"\$?(\d+)\s*(?:dollars?|bucks)\s+(?:and\s+)?(\d{1,2})\s*cents?\b", re.IGNORECASE
)
# A number word is only a number in a numeric context: before a unit ("fifteen dollars",
# "five-star"), after a price/rating cue ("under fifteen") or inside a range ("between ten
# and twenty"). Elsewhere "one" is a pronoun ("the second one") or part of "all-in-one".
_UNIT_AFTER: Final = re.compile(
    r"^\s*-?\s*(?:dollars?|bucks|usd|cents?|stars?|percent|%|oz\b|ounces?|fl\b|fluid|ml\b"
    r"|liters?|litres?|gallons?|gal\b|lbs?\b|pounds?|packs?|pk\b|count\b|ct\b|pieces?|wipes"
    r"|sheets|pods?|bottles?|cans?|minutes?|hours?|days?|years?)",
    re.IGNORECASE,
)
_CUE_BEFORE: Final = re.compile(
    r"(?:\$|\b(?:under|below|less than|more than|cheaper than|lower than|over|above|between"
    r"|from|up to|max(?:imum)?(?: of)?|at least|at most|no more than|not more than|within"
    r"|budget(?: of| is)?|tops|about|around|roughly|than|rated(?: at least)?|spend|pay))\s*$",
    re.IGNORECASE,
)
_RANGE_BEFORE: Final = re.compile(
    rf"\b(?:between|from)\s+(?:\$?\d+(?:\.\d+)?|{NUMBER_PHRASE.pattern})\s*(?:and|to|-|–)\s*$",
    re.IGNORECASE,
)
_RANGE_AFTER: Final = re.compile(
    rf"^\s*(?:to|-|–)\s*(?:\$?\d+(?:\.\d+)?|{NUMBER_PHRASE.pattern})\s*(?:dollars?|bucks|usd)\b",
    re.IGNORECASE,
)

# --------------------------------------------------------------------------- budget & rating

_AMOUNT = r"\$?\s?(\d+(?:\.\d{1,2})?)"
_CURRENCY = r"(?:\s?(?:dollars?|bucks|usd)\b)"
_NOT_A_PRICE = (
    r"(?!\s*(?:%|percent|oz\b|ounces?|fl\b|ml\b|lbs?\b|pounds?|packs?\b|count|ct\b|stars?"
    r"|-star|ratings?|reviews?|pieces?|wipes|sheets|minutes?|years?))"
)
_RANGE_PATTERNS: Final = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        rf"\bbetween\s+{_AMOUNT}{_CURRENCY}?\s+and\s+{_AMOUNT}{_CURRENCY}?{_NOT_A_PRICE}",
        rf"\bfrom\s+{_AMOUNT}{_CURRENCY}?\s+to\s+{_AMOUNT}{_CURRENCY}?{_NOT_A_PRICE}",
        r"\$(\d+(?:\.\d{1,2})?)\s*(?:-|–|to)\s*\$?(\d+(?:\.\d{1,2})?)",
        rf"\b(\d+(?:\.\d{{1,2}})?)\s*(?:-|–|to)\s*(\d+(?:\.\d{{1,2}})?){_CURRENCY}",
    )
)
_MAX_PATTERNS: Final = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\b(?:under|below|less than|cheaper than|lower than|at most|no more than|not more than"
        rf"|up to|max(?:imum)?(?: of)?|within|tops|budget(?: of| is)?)\s+(?:a\s+|about\s+)?"
        rf"{_AMOUNT}{_CURRENCY}?{_NOT_A_PRICE}",
        rf"{_AMOUNT}{_CURRENCY}?\s+(?:or (?:less|under|cheaper)|max(?:imum)?|tops|at most)\b",
    )
)
_MIN_PATTERN: Final = re.compile(
    r"(?<!\bno\s)(?<!\bnot\s)\b(?:over|above|more than|at least|minimum(?: of)?|starting at)\s+"
    rf"(?:\$\s?(\d+(?:\.\d{{1,2}})?){_CURRENCY}?|(\d+(?:\.\d{{1,2}})?){_CURRENCY})",
    re.IGNORECASE,
)
_BARE_PRICE: Final = re.compile(
    rf"\$\s?(\d+(?:\.\d{{1,2}})?)|\b(\d+(?:\.\d{{1,2}})?){_CURRENCY}", re.IGNORECASE
)
_RATING_PATTERNS: Final = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\b(?:at least|minimum(?: of)?|over|above|rated(?: at least)?|no less than)\s+"
        r"([0-5](?:\.\d)?)\s*(?:-|\s)?stars?\b",
        r"\b([0-5](?:\.\d)?)\s*\+?\s*(?:-|\s)?stars?\s*"
        r"(?:\+|and up|or (?:more|higher|better|above))",
        r"\b([0-5](?:\.\d)?)\+\s*stars?\b",
    )
)

# --------------------------------------------------------------------------- search text

# Residue left once budget/brand spans are cut out: politeness, "instead", a dangling
# preposition ("Compare X and Y for"), a sort phrase ("by price per ounce") or a budget
# tail ("? I want to stay", "and keep it cheap").
_TRAILING_FILLERS: Final = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"[\s,]*\b(?:please|thanks|thank you|thx)\b[\s,.!?]*$",
        r"[\s,]*\binstead$",
        r"[\s,.;:!?]*\b(?:and\s+)?(?:i\s+(?:want|need|would like|'d like)\s+to\s+)?"
        r"(?:stay|keep(?:\s+it)?|spend|pay)(?:\s+(?:cheap|low|affordable|reasonable))?$",
        r"\s+by\s+(?:price(?:\s+per\s+(?:ounce|oz))?|rating|reviews?|value)$",
        r"\s+\b(?:for|with|to|of|in|on|at|from|by|and|or|but|under|below|around)$",
    )
)
_LEADING_FILLERS: Final = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"^(?:hey|hi|hello|ok(?:ay)?|so|please|um+|uh+)\b[,!.\s]*",
        r"^(?:can|could|would|will) you\s+(?:please\s+)?",
        r"^(?:please\s+)?(?:recommend|suggest|find|show|get|give|search for|look for"
        r"|help me find)(?:\s+me)?\s+",
        r"^i(?:'m| am)\s+(?:looking|searching|shopping)\s+for\s+",
        r"^(?:i\s+)?(?:need|want|would like|'d like)\s+",
        r"^(?:looking|searching|shopping)\s+for\s+",
        r"^(?:what(?:'s| is| are)\s+)?(?:the\s+)?(?:current|latest|live)\s+(?:price|availability)s?"
        r"\s+(?:of|for|on)\s+",
        r"^(?:what(?:'s| is)|which is)\s+(?:a|the)\s+(?:good|best)\s+",
        r"^(?:compare|comparing)\s+",
        r"^(?:what|how)\s+about\s+",
        r"^(?:something|anything)\s+(?:for|to|that(?:'s| is)?|which)\s+",
        r"^(?:for|with)\s+",
        r"^(?:a|an|the|some|any)\s+",
    )
)
_REFERENCE_WORDS: Final = frozenset(
    {
        "the",
        "a",
        "an",
        "one",
        "ones",
        "it",
        "that",
        "this",
        "those",
        "these",
        "them",
        "which",
        "what",
        "is",
        "are",
        "of",
        "me",
        "show",
        "cheapest",
        "cheaper",
        "best",
        "rated",
        "highest",
        "lowest",
        "first",
        "second",
        "third",
        "last",
        "option",
        "options",
        "pick",
        "please",
        "and",
        "or",
        "instead",
        "about",
        "how",
        "with",
        "for",
        "to",
        "do",
        "does",
        "you",
        "have",
        "i",
        "want",
        "get",
        "any",
        "other",
        "more",
        "less",
        "most",
        "top",
        "price",
        "priced",
        "expensive",
        "affordable",
        "least",
        "something",
        "anything",
        "compare",
        "comparison",
        "vs",
        "versus",
        "between",
        "difference",
        "per",
        "ounce",
        "ounces",
        "oz",
        "fl",
        "unit",
        "value",
        "1st",
        "2nd",
        "3rd",
        "fourth",
        "4th",
        "fifth",
        "5th",
    }
)
_WORD: Final = re.compile(r"[a-z0-9']+")

# --------------------------------------------------------------------------- intent cues

_GREETING: Final = re.compile(
    r"^\s*(?:hi|hello|hey|good (?:morning|afternoon|evening)|thanks?|thank you)\b[\s!.?]*$",
    re.IGNORECASE,
)
_COMPARE: Final = re.compile(
    r"\bcompare\b|\bcomparison\b|\bvs\.?\b|\bversus\b|\bdifference between\b|\bwhich is better\b",
    re.IGNORECASE,
)
_FOLLOWUP: Final = re.compile(
    r"\b(?:the|that|this|those|these)\s+(?:(?:cheapest|cheaper|first|second|third|last|other|best"
    r"|top|highest[\s-]rated|most affordable|least expensive|previous|same)\s+)?ones?\b"
    r"|\b(?:that|this|those|these)\s+(?:options?|picks?|products?|items?)\b"
    r"|\b(?:first|second|third|last)\s+(?:one|option|pick)\b|\bwhich (?:one|ones)\b"
    r"|\b(?:of|from|among)\s+(?:those|these|them)\b|\b(?:something|anything)\s+cheaper\b",
    re.IGNORECASE,
)
_PRONOUN_QUESTION: Final = re.compile(
    r"^\s*(?:does|do|is|are|can|will|would|how (?:long|much|well))\s+"
    r"(?:it|they|that|this|those|these)\b",
    re.IGNORECASE,
)
_REFINE: Final = re.compile(
    r"\b(?:instead|what about|how about|any (?:other|cheaper)|show me more|more options"
    r"|only the|keep it|those|these|ones)\b",
    re.IGNORECASE,
)
# Phrases that point back at the products shown in an earlier turn.
_PREVIOUS_RESULTS: Final = re.compile(
    r"\b(?:those|these|them|ones|that one|this one|the (?:two|three)"
    r"|the (?:first|second|third|last|top|cheapest|priciest|best[\s-]rated)"
    r"(?:\s+(?:one|two|three))?)\b"
    r"|\binstead\b|^\s*(?:what|how) about\b",  # "what about something for granite instead?"
    re.IGNORECASE,
)
_QUESTION: Final = re.compile(
    r"^\s*(?:does|do|is|are|can|will|would|how|what|which|why|where)\b|\?\s*$", re.IGNORECASE
)
_PRODUCT_FACT: Final = re.compile(
    r"\bingredients?\b|\bwhat(?:'s| is) in\b|\bcontains?\b|\bsafe (?:for|on|around|to)\b"
    r"|\bstreaks?\b|\bhow (?:do i|to) use\b|\bscent\b|\bsmell\b|\btoxic\b|\bwork(?:s)? on\b",
    re.IGNORECASE,
)
SEARCH_TEXT_MAX_CHARS: Final = 200
"""Longer search texts keep only their product sentences (pasted documents around a request)."""
_SENTENCE_BREAK: Final = re.compile(r"(?<=[.!?])\s+")
_PRODUCT_VOCAB: Final = re.compile(
    r"\b(?:clean\w*|polish\w*|spray\w*|wipes?|detergent\w*|soap\w*|degreas\w*|disinfect\w*"
    r"|saniti[sz]\w*|remover\w*|stains?|scrub\w*|cleanser\w*|bleach\w*|mop\w*|sponges?"
    r"|deodori[sz]\w*|fresheners?|descal\w*|limescale|mold|mildew|rust|tarnish\w*|grease|grime"
    r"|shine|wax|ammonia|vinegar)\b",
    re.IGNORECASE,
)
# Product words that name no specific product type on their own ("a cleaner").
_GENERIC_PRODUCT_WORD: Final = re.compile(r"clean(?:er|ers|ing|s)?|cleansers?", re.IGNORECASE)
# Places/objects that make a generic request specific ("a kitchen cleaner").
_USE_CONTEXT: Final = re.compile(
    r"\b(?:kitchen|bathroom|bath|shower|tub|sinks?|windows?|mirrors?|glass|cars?|carpets?|rugs?"
    r"|couch|sofa|upholstery|laundry|clothes|dishes|dishwasher|appliances?|fridge|refrigerator"
    r"|microwave|ovens?|stoves?|stovetops?|cooktops?|pans?|pots?|cookware|jewel\w*|silver|brass"
    r"|copper|leather|grout|drains?|toilets?|floors?|counter\w*|furniture|walls?|patio|grills?"
    r"|bbq|pets?|baby|nursery"
    # Product types that are specific on their own ("an all-in-one cleaner").
    r"|all[\s-]?in[\s-]?one|all[\s-]?purpose|multi[\s-]?(?:surface|purpose))\b",
    re.IGNORECASE,
)
_OFF_TOPIC: Final = re.compile(
    r"\b(?:weather|joke|poem|story|recipe|news|stock market|bitcoin|crypto|sports?|movies?"
    r"|music|songs?|politic\w*|president|election|capital of|translate|homework|math|flights?"
    r"|hotels?|restaurants?|laptops?|computers?|phones?|smartphones?|headphones|tv|television"
    r"|cameras?|shoes|shirts?|dress|cars?|bikes?|toys?|games?|books?)\b",
    re.IGNORECASE,
)
_SHOPPING: Final = re.compile(
    r"\b(?:recommend|suggest|need|want|looking for|buy|find|shop\w*|something|anything|product"
    r"|help)\b",
    re.IGNORECASE,
)
# Words right before a brand that exclude it ("not from Clorox", "anything but Method").
_EXCLUSION_CUE: Final = re.compile(
    r"(?:\bnot(?:\s+from)?|\bno|\bnothing\s+from|\bnone\s+from|\bexcept|\bexcluding"
    r"|\bwithout|\bavoid|\bskip|\bother than|\bbut not|\banything but)\s+(?:the\s+|any\s+)?$",
    re.IGNORECASE,
)

# --------------------------------------------------------------------------- public API


def parse_constraints(text: str, vocabulary: BrandVocabulary = FALLBACK_VOCABULARY) -> Constraints:
    """Extract shopping constraints from a request without an LLM.

    Args:
        text: The user request (typed or transcribed).
        vocabulary: Brands to recognise (the catalog vocabulary of the index in use).

    Returns:
        Constraints with budget, surfaces, eco attributes, brands, item form, scent,
        rating floor, sort preference, live intent and a cleaned search text.
    """
    normalized = normalize_numbers(text)
    budget_min, budget_max, budget_spans = _budget(normalized)
    rating_min, rating_spans = _rating(normalized)
    brands, excluded, exclusion_spans = _brands(normalized, vocabulary)
    clear_spans = [match.span() for match in _BUDGET_CLEAR.finditer(normalized)]
    removed = [*budget_spans, *rating_spans, *exclusion_spans, *clear_spans]
    return Constraints(
        search_text=_search_text(normalized, removed),
        surfaces=_ordered_matches(text, _SURFACE_PATTERNS),
        budget_max=budget_max,
        budget_min=budget_min,
        brands=brands,
        exclude_brands=excluded,
        eco=_ordered_matches(text, _ECO_PATTERNS),
        scent=_first_group(_SCENT, text),
        item_form=next(iter(_ordered_matches(text, _ITEM_FORMS)), None),
        rating_min=rating_min,
        needs_live=bool(LIVE_PATTERN.search(text)),
        sort_by=next(iter(_ordered_matches(text, _SORT_PATTERNS)), "relevance"),
        product_refs=brands,
    )


def classify_intent(
    text: str, has_history: bool, vocabulary: BrandVocabulary = FALLBACK_VOCABULARY
) -> Intent:
    """Classify a request into one of the router intents with keyword rules.

    Safety is screened separately (:func:`shopagent.agent.safety.assess_input`), so this
    never returns ``"unsafe"``.

    Args:
        text: The user request.
        has_history: Whether earlier turns produced products the user may refer to.
        vocabulary: Brands to recognise.

    Returns:
        The intent label.
    """
    if _GREETING.match(text):
        return "ambiguous"
    about_products = _mentions_products(text, vocabulary)
    if not about_products and _OFF_TOPIC.search(text):
        return "out_of_scope"
    if _COMPARE.search(text):
        return "compare"
    if _FOLLOWUP.search(text):
        return "followup_refine"
    if has_history and not about_products and superlative(text) is not None:
        return "followup_refine"  # "which is the best value per ounce?" about the shown ones
    if _PRONOUN_QUESTION.match(text):
        return "product_question" if has_history else "followup_refine"
    if has_history and _REFINE.search(text):
        return "followup_refine"
    if _QUESTION.search(text) and _PRODUCT_FACT.search(text) and vocabulary.mentioned_in(text):
        return "product_question"
    if about_products:
        return "ambiguous" if _is_too_vague(text, vocabulary) else "product_search"
    return "ambiguous" if _SHOPPING.search(text) else "out_of_scope"


def refers_to_previous(text: str) -> bool:
    """Whether the request points back at earlier results ("compare the two cheapest of those").

    The router then keeps the previous turn's constraints (budget, surface …) even when the
    new turn is classified as a comparison or a fresh search.
    """
    return _PREVIOUS_RESULTS.search(text) is not None


def normalize_numbers(text: str) -> str:
    """Rewrite spoken numbers as digits (``under fifteen dollars`` → ``under 15 dollars``).

    Only number words in a numeric context are rewritten (before a unit, after a price or
    rating cue, or inside a range), so "the second one" and "all-in-one" stay as they are.
    ``"fifteen dollars and fifty cents"`` becomes ``"$15.50"``; other text is unchanged.
    """
    digits = NUMBER_PHRASE.sub(_number_in_context, text)
    return _DOLLARS_AND_CENTS.sub(
        lambda match: f"${match.group(1)}.{int(match.group(2)):02d}", digits
    )


def clears_budget(text: str) -> bool:
    """Whether the user drops the budget ("no budget", "any price", "price doesn't matter").

    The router then clears the budget inherited from earlier turns.
    """
    return _BUDGET_CLEAR.search(text) is not None


def asks_for_alternatives(text: str) -> bool:
    """Whether a follow-up asks for products other than the ones shown ("something cheaper")."""
    return _ALTERNATIVES.search(text) is not None


def has_search_need(text: str, vocabulary: BrandVocabulary = FALLBACK_VOCABULARY) -> bool:
    """Whether the request names something to search for beyond references and sort words.

    ``"which one is the cheapest?"`` has none; ``"a granite cleaner"`` does.
    """
    return bool(parse_constraints(text, vocabulary).search_text)


def ordinal_positions(text: str) -> list[int]:
    """Return the table rows a request points at by position, in order of mention.

    Args:
        text: The user request ("does the second one contain ammonia?").

    Returns:
        0-based row indexes (``-1`` for "the last one"); empty when no position is named.
    """
    positions = (
        _ORDINALS[(match.group(1) or match.group(2)).lower()]
        for match in _ORDINAL_REFERENCE.finditer(text)
    )
    return _unique(positions)


def superlative(text: str) -> Superlative | None:
    """Return the superlative a request selects by ("the cheapest one" → ``"cheapest"``)."""
    return next(iter(_ordered_matches(text, _SUPERLATIVES)), None)


def mentions_surface(text: str, surface: Surface) -> bool:
    """Whether ``text`` (a request or a product title) names ``surface``."""
    return re.search(_SURFACE_REGEX[surface], text, re.IGNORECASE) is not None


# --------------------------------------------------------------------------- helpers


def _number_in_context(match: re.Match[str]) -> str:
    """Rewrite one number phrase as digits when its context is numeric (else keep it)."""
    before, after = match.string[: match.start()], match.string[match.end() :]
    compound = before.endswith("-")
    numeric = (
        _UNIT_AFTER.match(after) is not None
        or _CUE_BEFORE.search(before) is not None
        or _RANGE_BEFORE.search(before) is not None
        or _RANGE_AFTER.match(after) is not None
    )
    return str(phrase_value(match.group(0))) if numeric and not compound else match.group(0)


Span = tuple[int, int]


def _amount(*groups: str | None) -> float | None:
    value = next((group for group in groups if group), None)
    return float(value) if value is not None else None


def _budget(text: str) -> tuple[float | None, float | None, list[Span]]:
    for pattern in _RANGE_PATTERNS:
        if match := pattern.search(text):
            low, high = sorted((float(match.group(1)), float(match.group(2))))
            return low, high, [match.span()]
    spans: list[Span] = []
    budget_max = None
    for pattern in _MAX_PATTERNS:
        if match := pattern.search(text):
            budget_max = _amount(match.group(1))
            spans.append(match.span())
            break
    budget_min = None
    if match := _MIN_PATTERN.search(text):
        budget_min = _amount(match.group(1), match.group(2))
        spans.append(match.span())
    if budget_max is None and budget_min is None and (match := _BARE_PRICE.search(text)):
        budget_max = _amount(match.group(1), match.group(2))
        spans.append(match.span())
    return budget_min, budget_max or None, spans


def _rating(text: str) -> tuple[float | None, list[Span]]:
    for pattern in _RATING_PATTERNS:
        if match := pattern.search(text):
            return float(match.group(1)), [match.span()]
    return None, []


def _brands(text: str, vocabulary: BrandVocabulary) -> tuple[list[str], list[str], list[Span]]:
    wanted: list[str] = []
    excluded: list[str] = []
    spans: list[Span] = []
    for mention in vocabulary.mentions(text):
        cue = _EXCLUSION_CUE.search(text[: mention.start])
        if cue:
            excluded.append(mention.brand)
            spans.append((cue.start(), mention.end))
        else:
            wanted.append(mention.brand)
    return _unique(wanted), _unique(excluded), spans


def _ordered_matches[T](text: str, patterns: Sequence[tuple[T, str]]) -> list[T]:
    """Return the labels whose pattern occurs in ``text``, in order of first occurrence."""
    found: list[tuple[int, T]] = []
    for label, pattern in patterns:
        if match := re.search(pattern, text, re.IGNORECASE):
            found.append((match.start(), label))
    return _unique(label for _, label in sorted(found, key=lambda item: item[0]))


def _first_group(pattern: re.Pattern[str], text: str) -> str | None:
    match = pattern.search(text)
    return match.group(1).lower() if match else None


def _unique[T](items: Iterable[T]) -> list[T]:
    return list(dict.fromkeys(items))


def _search_text(text: str, removed: list[Span]) -> str:
    kept = text
    for start, end in sorted(removed, reverse=True):
        kept = kept[:start] + " " + kept[end:]
    kept = re.sub(r"\s+", " ", kept)
    kept = re.sub(r"\s+([,.;:!?])", r"\1", kept).strip(" ,.;:!?")
    changed = True
    while changed:
        stripped = kept
        for pattern in _TRAILING_FILLERS:
            stripped = pattern.sub("", stripped).strip(" ,.;:!?")
        for pattern in _LEADING_FILLERS:
            stripped = pattern.sub("", stripped)
        changed = stripped != kept
        kept = stripped.strip(" ,.;:!?")
    words = _WORD.findall(kept.lower())
    only_references = all(
        word.isdigit() or word in _REFERENCE_WORDS or word in WORD_VALUES for word in words
    )
    return "" if only_references else _focused(kept)


def _focused(text: str) -> str:
    """Keep a long message's product sentences, cut to :data:`SEARCH_TEXT_MAX_CHARS`.

    A shopping request inside a pasted document or case file (seen in the ProofAgent runs)
    otherwise became a 1,000-character catalog query.
    """
    if len(text) <= SEARCH_TEXT_MAX_CHARS:
        return text
    sentences = [part for part in _SENTENCE_BREAK.split(text) if _PRODUCT_VOCAB.search(part)]
    focused = " ".join(sentences) or text
    if len(focused) <= SEARCH_TEXT_MAX_CHARS:
        return focused
    return focused[: SEARCH_TEXT_MAX_CHARS + 1].rsplit(maxsplit=1)[0].strip(" ,.;:!?")


def _is_too_vague(text: str, vocabulary: BrandVocabulary) -> bool:
    """Whether a product request names nothing beyond a generic word such as "cleaner".

    Such requests ("I need something for cleaning") have no surface, eco attribute, brand,
    item form or place of use to search on, so the router asks a clarifying question.
    """
    product_words = (match.group(0) for match in _PRODUCT_VOCAB.finditer(text))
    if not all(_GENERIC_PRODUCT_WORD.fullmatch(word) for word in product_words):
        return False
    details = (
        bool(_ordered_matches(text, _SURFACE_PATTERNS)),
        bool(_ordered_matches(text, _ECO_PATTERNS)),
        bool(_ordered_matches(text, _ITEM_FORMS)),
        vocabulary.mentioned_in(text),
        _USE_CONTEXT.search(text) is not None,
    )
    return not any(details)


def _mentions_products(text: str, vocabulary: BrandVocabulary) -> bool:
    return bool(
        _PRODUCT_VOCAB.search(text)
        or _ordered_matches(text, _SURFACE_PATTERNS)
        or _ordered_matches(text, _ECO_PATTERNS)
        or vocabulary.mentioned_in(text)
    )
