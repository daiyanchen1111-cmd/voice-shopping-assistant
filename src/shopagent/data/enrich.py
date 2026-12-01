"""Attribute enrichment for catalog products.

Turns raw Amazon fields into the normalised attributes the retriever filters on:

* :func:`subcategory` — the catalog subcategory (4th category level, else the 3rd).
* :func:`eco_attributes` / :func:`surfaces` — canonical ``EcoAttribute`` / ``Surface``
  values from the structured ``details`` fields plus conservative text keywords.
* :func:`canonical_item_form` — one canonical form (``spray``, ``wipes`` …) per product.
* :func:`extract_ingredients` — ingredient names stated in the listing text, ignoring
  mentions that do not say the product contains them: negations (``"ammonia-free"``,
  ``"contains neither bleach nor chlorine"``), usage (``"combined with bleach"``) and
  other products (``"cleaning products that contain bleach"``).
* :func:`cpdat_match_is_valid` — guards EPA CPDat fuzzy matches before their
  compositions are trusted as ingredients.

Every function is pure and deterministic; results are returned in the canonical order of
the vocabularies in :mod:`shopagent.schemas`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Final, get_args

from shopagent.schemas import EcoAttribute, Surface

ECO_ATTRIBUTES: Final[tuple[EcoAttribute, ...]] = get_args(EcoAttribute)
SURFACES: Final[tuple[Surface, ...]] = get_args(Surface)

MATERIAL_FEATURE_KEY: Final = "Material Feature"
SURFACE_KEY: Final = "Surface Recommendation"

SUBCATEGORY_LEVEL: Final = 3
"""Zero-based index of the 4th category level (``… > Household Cleaning > <subcategory>``)."""
FALLBACK_CATEGORY_LEVEL: Final = 2
DEFAULT_SUBCATEGORY: Final = "Household Cleaning"

# --------------------------------------------------------------------------- eco claims

_STRUCTURED_ECO: Final[tuple[tuple[EcoAttribute, re.Pattern[str]], ...]] = (
    ("natural", re.compile(r"\bnatural\b")),
    ("plant_based", re.compile(r"\bplant (?:based|derived)\b|\bbio ?based\b")),
    ("biodegradable", re.compile(r"\bbio ?degradable\b")),
    ("non_toxic", re.compile(r"\bnon ?toxic\b")),
    ("organic", re.compile(r"\borganic\b")),
    ("eco_friendly", re.compile(r"\beco(?: friendly)?\b|\benvironmentally friendly\b")),
    ("fragrance_free", re.compile(r"\bfragrance free\b|\bunscented\b")),
    ("cruelty_free", re.compile(r"\bcruelty free\b")),
    ("vegan", re.compile(r"\bvegan\b")),
)
_STRUCTURED_EXCLUSION: Final = re.compile(r"\bwarning\b")

_TEXT_ECO: Final[tuple[tuple[EcoAttribute, re.Pattern[str]], ...]] = (
    (
        "natural",
        re.compile(
            r"\ball[\s-]natural\b|\b100\s*%\s*natural\b|\bnaturally[\s-]derived\b"
            r"|\bnatural\s+(?:ingredients?|cleaners?|formula|enzymes?|origin)\b",
            re.IGNORECASE,
        ),
    ),
    ("plant_based", re.compile(r"\bplant[\s-](?:based|derived|powered)\b", re.IGNORECASE)),
    ("biodegradable", re.compile(r"\bbiodegradable\b", re.IGNORECASE)),
    ("non_toxic", re.compile(r"\bnon[\s-]?toxic\b", re.IGNORECASE)),
    (
        "organic",
        re.compile(
            r"\b(?:certified|usda)\s+organic\b|\borganic\s+(?:ingredients?|formula|essential)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "eco_friendly",
        re.compile(r"\b(?:eco|earth|environmentally|planet)[\s-]?friendly\b", re.IGNORECASE),
    ),
    (
        "fragrance_free",
        re.compile(r"\b(?:fragrance|perfume)[\s-]free\b|\bunscented\b", re.IGNORECASE),
    ),
    (
        "cruelty_free",
        re.compile(r"\bcruelty[\s-]free\b|\bnot\s+tested\s+on\s+animals\b", re.IGNORECASE),
    ),
    ("vegan", re.compile(r"\bvegan\b", re.IGNORECASE)),
)

# --------------------------------------------------------------------------- surfaces

_SURFACE_PATTERNS: Final[tuple[tuple[Surface, re.Pattern[str]], ...]] = (
    ("stainless_steel", re.compile(r"\bstainless\b", re.IGNORECASE)),
    (
        "metal",
        re.compile(
            r"\b(?:metals?|chrome|brass|copper|alumin(?:um|ium)|silver|pewter|bronze)\b",
            re.IGNORECASE,
        ),
    ),
    ("granite", re.compile(r"\bgranite\b", re.IGNORECASE)),
    ("stone", re.compile(r"\b(?:stones?|slate|travertine)\b", re.IGNORECASE)),
    ("marble", re.compile(r"\bmarble\b", re.IGNORECASE)),
    ("quartz", re.compile(r"\bquartz\b", re.IGNORECASE)),
    ("wood", re.compile(r"\b(?:woods?|wooden|hardwoods?)\b", re.IGNORECASE)),
    ("glass", re.compile(r"\b(?:glass|windows?|mirrors?)\b", re.IGNORECASE)),
    ("tile", re.compile(r"\b(?:tiles?|grout)\b", re.IGNORECASE)),
    ("floor", re.compile(r"\b(?:floors?|flooring)\b", re.IGNORECASE)),
    ("carpet", re.compile(r"\b(?:carpets?|rugs?)\b", re.IGNORECASE)),
    ("upholstery", re.compile(r"\bupholstery\b", re.IGNORECASE)),
    ("fabric", re.compile(r"\b(?:fabrics?|clothing|clothes)\b", re.IGNORECASE)),
    (
        "plastic",
        re.compile(
            r"\bplastics?\b(?![\s-]*(?:bottles?|packaging|containers?|jugs?|free|waste))",
            re.IGNORECASE,
        ),
    ),
    ("toilet", re.compile(r"\btoilets?\b", re.IGNORECASE)),
    ("oven", re.compile(r"\bovens?\b", re.IGNORECASE)),
    ("grill", re.compile(r"\b(?:grills?|bbq|barbecue)\b", re.IGNORECASE)),
    ("countertop", re.compile(r"\b(?:counter[\s-]?tops?|counters)\b", re.IGNORECASE)),
)
_STRUCTURED_SURFACE_EXTRAS: Final[tuple[tuple[Surface, re.Pattern[str]], ...]] = (
    ("tile", re.compile(r"\b(?:ceramic|porcelain)\b", re.IGNORECASE)),
    ("floor", re.compile(r"\b(?:hardwood|laminate|vinyl|linoleum)\b", re.IGNORECASE)),
)
_SURFACE_IMPLICATIONS: Final[Mapping[Surface, tuple[Surface, ...]]] = {
    "stainless_steel": ("metal",),
    "granite": ("stone",),
    "marble": ("stone",),
    "quartz": ("stone",),
}

# --------------------------------------------------------------------------- item form

_ITEM_FORMS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    # Ordered from most to least specific: "Liquid, Spray" → spray.
    ("wipes", ("wipe", "wipes", "towelette", "towelettes", "cloth", "cloths", "sheet", "sheets")),
    ("tablet", ("tablet", "tablets", "pod", "pods", "capsule", "capsules", "pac", "pacs")),
    ("pads", ("pad", "pads", "sponge", "sponges")),
    ("spray", ("spray", "sprays", "aerosol", "aerosols", "mist", "trigger")),
    ("foam", ("foam", "foams", "foaming", "mousse")),
    ("gel", ("gel", "gels")),
    ("paste", ("paste", "pastes")),
    ("cream", ("cream", "creams", "lotion", "balm")),
    ("powder", ("powder", "powders", "granule", "granules", "granular", "crystals")),
    ("wax", ("wax", "waxes")),
    ("oil", ("oil", "oils")),
    ("bar", ("bar", "bars", "stick", "sticks")),
    ("liquid", ("liquid", "liquids", "concentrate", "concentrated", "fluid", "drop", "drops")),
)
_FORM_BY_TOKEN: Final[Mapping[str, str]] = {
    token: form for form, tokens in _ITEM_FORMS for token in tokens
}
_FORM_PRIORITY: Final[Mapping[str, int]] = {
    form: rank for rank, (form, _) in enumerate(_ITEM_FORMS)
}
COUNTABLE_FORMS: Final = frozenset({"wipes", "tablet", "pads"})
"""Forms whose unit price is naturally per item rather than per ounce."""

# --------------------------------------------------------------------------- ingredients

MAX_INGREDIENTS: Final = 12
MAX_INGREDIENT_WORDS: Final = 5
MIN_INGREDIENT_CHARS: Final = 2
MAX_INGREDIENT_CHARS: Final = 60
MIN_LIST_VALID_RATIO: Final = 0.5
"""Share of items in an ``Ingredients:`` section that must look like names."""
MIN_LIST_CHEMICAL_RATIO: Final = 0.5
"""Share of those names that must carry a chemical marker (acid, oil, -ate, -ide …)."""
NEGATION_WINDOW_CHARS: Final = 60
NEGATION_LOOKAHEAD_CHARS: Final = 25

_INGREDIENTS_HEADER: Final = re.compile(r"\bingredients?\s*[:\-–—|]+\s*", re.IGNORECASE)
_SECTION_END: Final = re.compile(
    r"\.(?=\s|$|[A-Z])|[\n|•]|\s[A-Z][A-Z&'\s]{3,}\s?[:\-–—]"
    r"|(?i:\b(?:does\s+not|doesn['’]t|do\s+not|free\s+(?:of|from)|without)\b)"
)
_ITEM_SEPARATOR: Final = re.compile(r",|;|&|\band\b", re.IGNORECASE)
_ITEM_NOISE: Final = re.compile(
    r"\([^)]*\)|\[[^\]]*\]|\bCAS\s*#?\s*[\d\-]+|[<>≤≥~]?\s*\d+(?:\.\d+)?\s*%|[<>≤≥~]",
    re.IGNORECASE,
)
_PROSE_WORDS: Final = frozenset(
    {
        "our", "we", "you", "your", "is", "are", "be", "this", "that", "these", "it", "its",
        "made", "contains", "formulated", "free", "no", "not", "without", "zero", "never",
        "safe", "use", "used", "only", "they", "when", "which", "while", "will", "can",
        "into", "for", "helps", "a", "an", "the", "including", "those", "nothing", "just",
        "truly",
    }
)  # fmt: skip
_NON_INGREDIENTS: Final = frozenset(
    {"organic", "natural", "all natural", "pure", "hypoallergenic", "biodegradable", "vegan"}
)
_CHEMICAL_MARKER: Final = re.compile(
    r"[a-z]{2,}(?:ates?|ides?|ites?|ols?|enes?|ines?|iums?|oses?|osides?|anes?|ethers?|esters?)\b"
    r"|\b(?:acids?|oils?|water|extracts?|wax|soaps?|salts?|surfactants?|enzymes?|fragrances?"
    r"|alcohols?|glycols?|peroxide|soda|clay|gum|butter|vinegar|juice|cultures?|bacteria"
    r"|powder|silica|feldspar|limestone|pumice|lye|borax|ammonia|bleach|dyes?|colorants?"
    r"|preservatives?|solvents?)\b"
)
_LISTED_WORDS: Final = r"(?:[\w-]+,?\s+){0,3}$"
"""Up to three words (a list such as ``"ammonia, bleach, or"``) between a phrase and a term."""
_NEGATION_BEFORE: Final = re.compile(
    r"\b(?:no|not|non|nor|neither|without|zero|never|\w+n['’]t|avoid|instead\s+of|unlike"
    r"|than|vs\.?|versus|alternatives?\s+to|lacks?|lacking|free\s+(?:of|from)|mix(?:ing|ed)?"
    r"|tired\s+of|replac(?:e|es|ing)|harsh)\b|(?<![\d.])0\s*%",
    re.IGNORECASE,
)
"""A negation or comparison anywhere in the clause before a term (``"no phenols, ammonia"``)."""
_USAGE_BEFORE: Final = re.compile(
    r"\b(?:combined?|use[sd]?|using|spray(?:ed)?\s+(?:it|them)|compatible|safe(?:\s+to\s+use)?"
    r"|in\s+conjunction|together|along|sanitized|disinfected|cleaned|treated|washed|rinsed"
    rf"|soaked|contact)\s+with\s+{_LISTED_WORDS}",
    re.IGNORECASE,
)
"""What the product is used with, right before a term (``"combined with bleach"``)."""
_OTHER_PRODUCTS_BEFORE: Final = re.compile(
    r"\b(?:products|cleaners|chemicals|solutions|anything|something)\s+"
    rf"(?:(?:that|which)\s+contains?|containing|with|such\s+as|like|including)\s+{_LISTED_WORDS}",
    re.IGNORECASE,
)
"""Other products, right before a term (``"cleaning products that contain bleach"``)."""
_NEGATION_AFTER: Final = re.compile(
    r"^[\s-]*(?:(?:and|&|or|,)\s*[\w-]+[\s-]+)?(?:free|alternative|substitute)\b"
    r"|^[\s-]*(?:stains?|spots?|spills?|marks?|damage|fumes)\b",
    re.IGNORECASE,
)
"""A disclaimer or a non-ingredient sense right after a term (``"-free"``, ``"bleach spills"``)."""
_FIELD_NAME_BEFORE: Final = re.compile(r"\bcontains?\s+$", re.IGNORECASE)
_FIELD_NO_AFTER: Final = re.compile(r"^\s*:\s*(?:no|none)\b", re.IGNORECASE)
"""A product-detail field answered "No" (``"Contains Bleach: No"``)."""
_NEGATED_HEADER_BEFORE: Final = re.compile(
    r"\b(?:no|not|without|zero|free\s+(?:of|from))\s+(?:[\w-]+\s+){0,2}$", re.IGNORECASE
)
"""A negated ``Ingredients:`` header (``"contains no harsh ingredients:"``)."""
_POSITIVE_CUE: Final = re.compile(
    r"\b(?:with|w/|contains?|containing|power\s+of|powered\s+by|plus)\s+(?:[\w-]+\s+){0,2}$",
    re.IGNORECASE,
)
_CLAUSE_BREAK: Final = re.compile(r"(?<!\bvs)\.|[;!?|•\n]")  # "vs." does not end a clause

_KEY_INGREDIENTS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = tuple(
    (name, re.compile(pattern, re.IGNORECASE))
    for name, pattern in (
        ("vinegar", r"\b(?:white\s+|distilled\s+|cleaning\s+)?vinegar\b"),
        ("citric acid", r"\bcitric\s+acid\b"),
        ("sodium hypochlorite", r"\bsodium\s+hypochlorite\b|\bchlorine\s+bleach\b"),
        ("bleach", r"\bbleach\b"),
        ("ammonia", r"\bammonia\b"),
        ("hydrogen peroxide", r"\bhydrogen\s+peroxide\b"),
        ("isopropyl alcohol", r"\b(?:isopropyl\s+alcohol|isopropanol|rubbing\s+alcohol)\b"),
        ("ethanol", r"\b(?:ethanol|ethyl\s+alcohol)\b"),
        ("sodium bicarbonate", r"\b(?:baking\s+soda|sodium\s+bicarbonate)\b"),
        ("sodium carbonate", r"\b(?:washing\s+soda|soda\s+ash|sodium\s+carbonate)\b"),
        ("sodium percarbonate", r"\b(?:sodium\s+percarbonate|oxygen(?:ated)?\s+bleach)\b"),
        ("sodium hydroxide", r"\b(?:sodium\s+hydroxide|caustic\s+soda|lye)\b"),
        ("potassium hydroxide", r"\bpotassium\s+hydroxide\b"),
        ("hydrochloric acid", r"\b(?:hydrochloric|muriatic)\s+acid\b"),
        ("sulfuric acid", r"\bsulfuric\s+acid\b"),
        ("phosphoric acid", r"\bphosphoric\s+acid\b"),
        ("oxalic acid", r"\boxalic\s+acid\b"),
        ("lactic acid", r"\blactic\s+acid\b"),
        ("glycolic acid", r"\bglycolic\s+acid\b"),
        ("sulfamic acid", r"\bsulfamic\s+acid\b"),
        (
            "quaternary ammonium compounds",
            r"\b(?:quaternary\s+ammonium|benzalkonium\s+chloride)\b",
        ),
        ("d-limonene", r"\bd[\s-]?limonene\b"),
        ("lemon oil", r"\blemon\s+oil\b"),
        ("orange oil", r"\borange\s+oil\b"),
        ("tea tree oil", r"\btea\s+tree\s+oil\b"),
        ("essential oils", r"\bessential\s+oils?\b"),
        ("plant-based surfactants", r"\bplant[\s-](?:based|derived)\s+surfactants?\b"),
        ("sodium lauryl sulfate", r"\bsodium\s+lauryl\s+sulfate\b"),
        ("enzymes", r"\benzym(?:es|atic)\b"),
        ("borax", r"\bborax\b"),
        ("castile soap", r"\bcastile\s+soap\b"),
        ("mineral oil", r"\bmineral\s+oil\b"),
        ("carnauba wax", r"\bcarnauba\b"),
        ("beeswax", r"\bbees\s*wax\b"),
        ("glycerin", r"\bglycerine?\b"),
        ("thymol", r"\bthymol\b"),
    )
)
_CUE_REQUIRED: Final = frozenset({"bleach", "ammonia"})
"""Ingredients mostly named in disclaimers ("no bleach or ammonia"): only accepted from the
title or after a positive cue such as "with" / "contains"."""

# --------------------------------------------------------------------------- CPDat

CPDAT_MIN_SCORE: Final = 90.0
CPDAT_MIN_TITLE_WORDS: Final = 2
_GENERAL_FAMILY: Final = "general household cleaning"
_FAMILY_COMPATIBILITY: Final[Mapping[str, frozenset[str]]] = {
    "All-Purpose Cleaners": frozenset({_GENERAL_FAMILY, "appliance cleaner", "bathroom"}),
    "Bathroom Cleaners": frozenset({"bathroom", "lime remover", _GENERAL_FAMILY}),
    "Carpet Cleaners": frozenset({"carpet and floor", "upholstery specific"}),
    "Carpet Deodorizers": frozenset({"carpet and floor", "air freshener"}),
    "Disinfectant Sprays & Liquids": frozenset({_GENERAL_FAMILY, "bathroom"}),
    "Disinfectant Wipes": frozenset({_GENERAL_FAMILY, "bathroom"}),
    "Drain Openers": frozenset({"drain products"}),
    "Floor Cleaners": frozenset({"carpet and floor", _GENERAL_FAMILY, "wood specific"}),
    "Glass Cleaners": frozenset({_GENERAL_FAMILY}),
    "Household Cleaning": frozenset({_GENERAL_FAMILY}),
    "Kitchen Cleaners": frozenset(
        {_GENERAL_FAMILY, "appliance cleaner", "dishwasher and dishes", "metal specific"}
    ),
    "Metal Polishes": frozenset({"metal specific", "jewelry"}),
    "Septic Treatments": frozenset({"drain products"}),
    "Upholstery Cleaners": frozenset({"upholstery specific", "carpet and floor"}),
    "Wood Polish & Care": frozenset({"wood specific"}),
}
"""Amazon subcategory → EPA CPDat product families that describe the same product type."""
_CHECKED_FORMS: Final = frozenset({"wipes", "tablet", "pads", "spray", "foam", "gel", "powder"})
_FREE_OF: Final = re.compile(r"\b([a-z]+)[\s-]free\b")
_WORD: Final = re.compile(r"[a-z0-9]+")


# --------------------------------------------------------------------------- helpers


def _ordered[T: str](values: Iterable[T], vocabulary: Sequence[T]) -> list[T]:
    present = set(values)
    return [value for value in vocabulary if value in present]


def _normalise_phrase(text: str) -> str:
    return re.sub(r"[\s\-_]+", " ", text.casefold()).strip()


def _words(text: str) -> list[str]:
    return _WORD.findall(text.casefold().replace("'", "").replace("’", ""))


def eco_column(attribute: EcoAttribute) -> str:
    """Return the boolean filter column of an eco attribute (``eco_<attribute>``)."""
    return f"eco_{attribute}"


def surface_column(surface: Surface) -> str:
    """Return the boolean filter column of a surface (``surface_<surface>``)."""
    return f"surface_{surface}"


# --------------------------------------------------------------------------- categories


def subcategory(categories: Sequence[str]) -> str:
    """Return the catalog subcategory of an Amazon category path.

    Args:
        categories: Category path, e.g. ``["Health & Household", …, "Metal Polishes"]``.

    Returns:
        The 4th level when present, otherwise the 3rd (``"Household Cleaning"``).
    """
    if len(categories) > SUBCATEGORY_LEVEL:
        return categories[SUBCATEGORY_LEVEL]
    if len(categories) > FALLBACK_CATEGORY_LEVEL:
        return categories[FALLBACK_CATEGORY_LEVEL]
    return DEFAULT_SUBCATEGORY


def leaf_category(categories: Sequence[str]) -> str:
    """Return the most specific category of an Amazon category path."""
    return categories[-1] if categories else DEFAULT_SUBCATEGORY


# --------------------------------------------------------------------------- eco & surfaces


def eco_from_details(details: Mapping[str, str]) -> list[EcoAttribute]:
    """Map the structured ``Material Feature`` value to canonical eco attributes.

    Args:
        details: The Amazon ``details`` mapping.

    Returns:
        Eco attributes in canonical order; values such as ``"Biodegradable Warning"`` are
        ignored.
    """
    found: set[EcoAttribute] = set()
    for token in re.split(r"[,;/&]", str(details.get(MATERIAL_FEATURE_KEY, ""))):
        phrase = _normalise_phrase(token)
        if not phrase or _STRUCTURED_EXCLUSION.search(phrase):
            continue
        found.update(attr for attr, pattern in _STRUCTURED_ECO if pattern.search(phrase))
    return _ordered(found, ECO_ATTRIBUTES)


def eco_from_text(text: str) -> list[EcoAttribute]:
    """Detect explicit eco claims in listing text.

    Ambiguous words are only accepted in claim phrases: ``"natural"`` needs e.g.
    ``"all-natural"``/``"natural ingredients"`` and ``"organic"`` needs
    ``"certified organic"``, because "natural beauty" or "organic stains" are not claims.

    Args:
        text: Title and feature bullets.

    Returns:
        Eco attributes in canonical order.
    """
    return _ordered((attr for attr, pattern in _TEXT_ECO if pattern.search(text)), ECO_ATTRIBUTES)


def eco_attributes(details: Mapping[str, str], text: str) -> list[EcoAttribute]:
    """Return the union of structured and text-derived eco attributes.

    Args:
        details: The Amazon ``details`` mapping.
        text: Title and feature bullets.

    Returns:
        Eco attributes in canonical order.
    """
    return _ordered([*eco_from_details(details), *eco_from_text(text)], ECO_ATTRIBUTES)


def _match_surfaces(text: str, patterns: Iterable[tuple[Surface, re.Pattern[str]]]) -> set[Surface]:
    return {surface for surface, pattern in patterns if pattern.search(text)}


def surfaces(details: Mapping[str, str], text: str) -> list[Surface]:
    """Return the surfaces a product is meant for.

    Combines the structured ``Surface Recommendation`` value with surface keywords in the
    text and adds implied parents (stainless steel → metal, granite/marble/quartz → stone).

    Args:
        details: The Amazon ``details`` mapping.
        text: Title and feature bullets.

    Returns:
        Surfaces in canonical order.
    """
    structured = str(details.get(SURFACE_KEY, ""))
    found = _match_surfaces(structured, (*_SURFACE_PATTERNS, *_STRUCTURED_SURFACE_EXTRAS))
    found |= _match_surfaces(text, _SURFACE_PATTERNS)
    for surface in list(found):
        found.update(_SURFACE_IMPLICATIONS.get(surface, ()))
    return _ordered(found, SURFACES)


# --------------------------------------------------------------------------- item form


def canonical_item_form(value: str | None) -> str | None:
    """Map an Amazon ``Item Form`` (or a user's wording) to one canonical form.

    Args:
        value: Raw value such as ``"Liquid,Spray"``, ``"Aerosol"`` or ``"sprays"``.

    Returns:
        The most specific known form (``"spray"`` for ``"Liquid,Spray"``), or ``None``.
    """
    if not value:
        return None
    forms = {_FORM_BY_TOKEN[word] for word in _words(value) if word in _FORM_BY_TOKEN}
    return min(forms, key=_FORM_PRIORITY.__getitem__) if forms else None


# --------------------------------------------------------------------------- ingredients


def _clause_before(text: str, start: int) -> str:
    return _CLAUSE_BREAK.split(text[max(0, start - NEGATION_WINDOW_CHARS) : start])[-1]


def _is_disclaimed(text: str, start: int, end: int) -> bool:
    """Whether the mention ``text[start:end]`` does not say the product contains it.

    That is: it is negated (``"no bleach"``, ``"bleach-free"``), compared (``"than
    bleach"``), used alongside (``"combined with bleach"``) or about other products
    (``"products that contain bleach"``).
    """
    after, clause = text[end : end + NEGATION_LOOKAHEAD_CHARS], _clause_before(text, start)
    if _NEGATION_AFTER.match(after) or (
        _FIELD_NAME_BEFORE.search(clause) and _FIELD_NO_AFTER.match(after)
    ):
        return True
    return any(
        pattern.search(clause)
        for pattern in (_NEGATION_BEFORE, _USAGE_BEFORE, _OTHER_PRODUCTS_BEFORE)
    )


def _clean_item(raw: str) -> str:
    item = _ITEM_NOISE.sub(" ", raw)
    return " ".join(item.strip(" \t-–—:*.\u00a0").casefold().split())


def _is_ingredient_name(item: str) -> bool:
    words = item.split()
    return (
        MIN_INGREDIENT_CHARS <= len(item) <= MAX_INGREDIENT_CHARS
        and any(char.isalpha() for char in item)
        and len(words) <= MAX_INGREDIENT_WORDS
        and _PROSE_WORDS.isdisjoint(words)
        and item not in _NON_INGREDIENTS
    )


def _reads_like_list(items: Sequence[str], names: Sequence[str]) -> bool:
    chemical = sum(bool(_CHEMICAL_MARKER.search(name)) for name in names)
    return (
        bool(names)
        and len(names) >= MIN_LIST_VALID_RATIO * len(items)
        and chemical >= MIN_LIST_CHEMICAL_RATIO * len(names)
    )


def _listed_ingredients(text: str) -> list[str]:
    """Extract names from ``"Ingredients: a, b and c."`` sections that read like lists."""
    found: list[str] = []
    for header in _INGREDIENTS_HEADER.finditer(text):
        if _NEGATED_HEADER_BEFORE.search(_clause_before(text, header.start())):
            continue
        section = text[header.end() :]
        end = _SECTION_END.search(section)
        section = section[: end.start()] if end else section
        items = [item for part in _ITEM_SEPARATOR.split(section) if (item := _clean_item(part))]
        names = [item for item in items if _is_ingredient_name(item)]
        if _reads_like_list(items, names):
            found.extend(names)
    return found


def _stated_mentions(text: str) -> list[tuple[str, int]]:
    """Lexicon mentions that are not disclaimed, as ``(name, start)`` in text order.

    A mention inside an earlier stated one (``"bleach"`` in ``"oxygen bleach"``) is skipped.
    """
    hits = sorted(
        (match.start(), match.end(), name)
        for name, pattern in _KEY_INGREDIENTS
        for match in pattern.finditer(text)
    )
    mentions: list[tuple[str, int]] = []
    covered_until = -1
    for start, end, name in hits:
        if start < covered_until or _is_disclaimed(text, start, end):
            continue
        covered_until = end
        mentions.append((name, start))
    return mentions


def _keyword_ingredients(text: str, title: str) -> list[str]:
    """Find key ingredients by lexicon; bleach/ammonia also need the title or a positive cue."""
    in_title = {name for name, _ in _stated_mentions(title)}
    return [
        name
        for name, start in _stated_mentions(text)
        if name not in _CUE_REQUIRED
        or name in in_title
        or _POSITIVE_CUE.search(_clause_before(text, start))
    ]


def extract_ingredients(text: str, *, title: str = "") -> list[str]:
    """Extract the ingredients stated in a listing's text.

    Explicit ``"Ingredients:"`` lists come first (in order) when they read like lists of
    substances, followed by key ingredients found by lexicon (vinegar, citric acid, sodium
    hypochlorite …) in order of appearance. Mentions that do not state the product's own
    composition are ignored: negations ("ammonia-free", "contains neither bleach nor
    chlorine", "contains no phenols, ammonia"), comparisons ("more powerful than bleach"),
    usage ("combined with bleach", "safe to use with bleach") and other products
    ("cleaning products with bleach"). Bleach/ammonia additionally need a positive cue
    ("with bleach") or a title that states them ("Toilet Bowl Cleaner with Bleach", not
    "Bleach-Free Formula").

    Args:
        text: Title, feature bullets and description.
        title: The listing title, which may state bleach/ammonia without a cue.

    Returns:
        Lower-case ingredient names without duplicates, at most ``MAX_INGREDIENTS``.
    """
    names: list[str] = []
    for name in [*_listed_ingredients(text), *_keyword_ingredients(text, title)]:
        if not any(name in existing for existing in names):
            names.append(name)
    return names[:MAX_INGREDIENTS]


# --------------------------------------------------------------------------- CPDat


def _title_contradicts(amazon_title: str, cpdat_words: set[str]) -> bool:
    """Whether the Amazon title disclaims ("bleach-free") or lacks a CPDat product form."""
    amazon_lower = amazon_title.casefold()
    if any(word in cpdat_words for word in _FREE_OF.findall(amazon_lower)):
        return True
    amazon_forms = {_FORM_BY_TOKEN.get(word) for word in _words(amazon_title)}
    cpdat_forms = {_FORM_BY_TOKEN.get(word) for word in cpdat_words} & _CHECKED_FORMS
    return not cpdat_forms <= amazon_forms


def cpdat_match_is_valid(
    amazon_subcategory: str,
    cpdat_title: str,
    cpdat_family: str | None,
    brand: str | None,
    score: float,
    *,
    amazon_title: str = "",
) -> bool:
    """Decide whether a fuzzy Amazon ↔ EPA CPDat match can be trusted.

    A match is valid iff all of the following hold:

    1. the fuzzy title score is at least ``CPDAT_MIN_SCORE`` (90);
    2. the CPDat title still has ``CPDAT_MIN_TITLE_WORDS`` (2) words once the brand is
       removed (brand-only titles such as ``"scrubbing bubbles"`` score 100 on anything);
    3. the CPDat product family is compatible with the Amazon subcategory;
    4. when ``amazon_title`` is given, it neither disclaims a CPDat title word
       (``"Bleach-Free"`` vs ``"clorox bleach wipes"``) nor lacks a product form the CPDat
       title names (``"wipes"`` vs a spray).

    Args:
        amazon_subcategory: Amazon subcategory of the product.
        cpdat_title: Title of the matched CPDat product.
        cpdat_family: CPDat ``puc_product_family`` (``None`` when unknown).
        brand: Amazon brand, removed from the CPDat title before counting words.
        score: Fuzzy-match score (0–100).
        amazon_title: Optional Amazon title for the contradiction checks.

    Returns:
        ``True`` when the CPDat composition may be used as the product's ingredients.
    """
    if score < CPDAT_MIN_SCORE or not cpdat_family:
        return False
    cpdat_words = set(_words(cpdat_title))
    brand_words = set(_words(brand or ""))
    remaining = [word for word in cpdat_words - brand_words if word.isalpha() and len(word) > 1]
    if len(remaining) < CPDAT_MIN_TITLE_WORDS:
        return False
    compatible = _FAMILY_COMPATIBILITY.get(amazon_subcategory, frozenset({_GENERAL_FAMILY}))
    if cpdat_family.casefold() not in compatible:
        return False
    return not (amazon_title and _title_contradicts(amazon_title, cpdat_words))
