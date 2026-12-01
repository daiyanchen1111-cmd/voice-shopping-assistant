"""Size parsing and unit-price normalisation for cleaning-product listings.

Amazon listings describe quantity in free text (``"28 Fl Oz (Pack of 2)"``, ``"500 ml"``,
``"75 Count"``). This module turns such strings into a :class:`Size` and computes comparable
unit prices.

Normalisation rules:

* Volumes become US fluid ounces (``fl_oz``): ml ÷ 29.5735, 1 L = 33.814, 1 gal = 128,
  1 qt = 32, 1 pt = 16.
* Weights become avoirdupois ounces (``oz``): 1 lb = 16, 1 kg = 35.274, 1 g = 1/28.3495.
  Fluid and weight ounces are kept distinct (``Size.unit``) even though both feed
  ``price_per_oz``.
* Discrete items (wipes, pads, tablets …) become a ``count``.
* ``"Pack of N"`` style multipliers are parsed separately by :func:`pack_count` and multiply
  the per-unit size in :func:`unit_prices`.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Final, Literal

SizeUnit = Literal["fl_oz", "oz", "count"]

ML_PER_FL_OZ: Final = 29.5735
FL_OZ_PER_LITER: Final = 1000.0 / ML_PER_FL_OZ
FL_OZ_PER_GALLON: Final = 128.0
FL_OZ_PER_QUART: Final = 32.0
FL_OZ_PER_PINT: Final = 16.0
OZ_PER_POUND: Final = 16.0
GRAMS_PER_OZ: Final = 28.3495
OZ_PER_KILOGRAM: Final = 1000.0 / GRAMS_PER_OZ

MIN_PLAUSIBLE_OZ: Final = 0.2
"""Smaller measures are Amazon placeholders (e.g. ``"0.01 ounces"``) and are ignored."""
MAX_PLAUSIBLE_OZ: Final = 10 * FL_OZ_PER_GALLON
"""Larger measures are dilution claims ("treats 20,500 gallons"), not package sizes."""
MIN_MEANINGFUL_COUNT: Final = 2
"""A count of one carries no unit-price information beyond the price itself."""
MAX_PACK_COUNT: Final = 500
SIZE_DECIMALS: Final = 3

TOTAL_SIZE_KEY: Final = "Unit Count"
"""Amazon's total quantity of the listing (used for its own ``$/unit`` display)."""
PER_UNIT_SIZE_KEYS: Final = ("Item Volume", "Volume", "Size")
WEIGHT_SIZE_KEY: Final = "Item Weight"
"""Often the shipping weight, so it is only a last resort."""
PACK_SIZE_KEY: Final = "Size"

_NUMBER = r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)"
_MEASURE_UNITS: Final[tuple[tuple[str, SizeUnit, float], ...]] = (
    (r"fl\.?\s*oz\.?|fl\.?\s*ounces?|fluid\s*ounces?", "fl_oz", 1.0),
    (r"milliliters?|millilitres?|ml", "fl_oz", 1.0 / ML_PER_FL_OZ),
    (r"liters?|litres?|ltrs?|l", "fl_oz", FL_OZ_PER_LITER),
    (r"gallons?|gal", "fl_oz", FL_OZ_PER_GALLON),
    (r"quarts?|qt", "fl_oz", FL_OZ_PER_QUART),
    (r"pints?", "fl_oz", FL_OZ_PER_PINT),
    (r"ounces?|oz", "oz", 1.0),
    (r"pounds?|lbs?", "oz", OZ_PER_POUND),
    (r"kilograms?|kg", "oz", OZ_PER_KILOGRAM),
    (r"grams?|g", "oz", 1.0 / GRAMS_PER_OZ),
)
_MEASURE_UNIT_GROUPS = "|".join(
    f"(?P<u{index}>{pattern})" for index, (pattern, _, _) in enumerate(_MEASURE_UNITS)
)
_MEASURE_BODY = rf"{_NUMBER}\s*-?\s*(?:{_MEASURE_UNIT_GROUPS})(?![a-z])"
_MEASURE = re.compile(_MEASURE_BODY, re.IGNORECASE)
_COUNT = re.compile(
    r"(?P<num>\d+(?:\.\d+)?)\s*-?\s*(?:count|ct|wipes|towelettes|sheets|pads|tablets|pods"
    r"|capsules|packets|strips|pieces|pcs)\b",
    re.IGNORECASE,
)
_PACK_CONTAINERS = r"(?:cans?|bottles?|jugs?|packs?|pk|refills?|tubs?|jars?|canisters?|count|ct)"
_MULTIPACK = re.compile(
    rf"(?P<packs>\d+)\s*{_PACK_CONTAINERS}?\s*[x×*]\s*(?P<measure>{_MEASURE_BODY})",
    re.IGNORECASE,
)
_PACK_PATTERNS: Final = (
    re.compile(r"\b(?:pack|case|set|box|carton)\s+of\s+(?P<packs>\d+)", re.IGNORECASE),
    re.compile(r"(?P<packs>\d+)\s*-?\s*(?:packs?|pks?)\b", re.IGNORECASE),
    re.compile(r"(?P<packs>\d+)\s*/\s*(?:case|carton|box|pack|cs)\b", re.IGNORECASE),
)


@dataclass(frozen=True, slots=True)
class Size:
    """A normalised product quantity.

    Attributes:
        value: Amount expressed in ``unit``.
        unit: ``"fl_oz"`` (volume), ``"oz"`` (weight) or ``"count"`` (discrete items).
        oz: The amount in (fluid or weight) ounces, ``None`` for counts.
        count: The number of items, ``None`` for measures.
        text: The source substring the size was parsed from.
    """

    value: float
    unit: SizeUnit
    oz: float | None
    count: int | None
    text: str = ""


type SizeParser = Callable[[str], Size | None]


def _to_number(raw: str) -> float:
    return float(raw.replace(",", ""))


def _measure_from_match(match: re.Match[str]) -> Size | None:
    for index, (_, unit, factor) in enumerate(_MEASURE_UNITS):
        if match.group(f"u{index}"):
            amount = round(_to_number(match.group("num")) * factor, SIZE_DECIMALS)
            if not MIN_PLAUSIBLE_OZ <= amount <= MAX_PLAUSIBLE_OZ:
                return None
            return Size(value=amount, unit=unit, oz=amount, count=None, text=match.group(0))
    return None


def parse_measure(text: str) -> Size | None:
    """Parse the first plausible volume or weight in ``text``.

    A multipack expression such as ``"12 Cans x 12.5 oz"`` yields the per-unit measure
    (``12.5 oz``); its multiplier is reported by :func:`pack_count`.

    Args:
        text: Free text such as a title or an Amazon ``details`` value.

    Returns:
        The measure, or ``None`` when no plausible volume or weight is found.
    """
    multipack = _MULTIPACK.search(text)
    if multipack:
        per_unit = _MEASURE.search(multipack.group("measure"))
        size = _measure_from_match(per_unit) if per_unit else None
        if size:
            return size
    for match in _MEASURE.finditer(text):
        size = _measure_from_match(match)
        if size:
            return size
    return None


def parse_count(text: str) -> Size | None:
    """Parse the first meaningful item count (``"75 Count"``, ``"30 Wipes"``) in ``text``.

    Args:
        text: Free text such as a title or an Amazon ``details`` value.

    Returns:
        A ``count`` size, or ``None`` when no count of at least two items is found.
    """
    for match in _COUNT.finditer(text):
        count = int(_to_number(match.group("num")))
        if count >= MIN_MEANINGFUL_COUNT:
            return Size(value=float(count), unit="count", oz=None, count=count, text=match.group(0))
    return None


def parse_size(text: str) -> Size | None:
    """Parse a size from free text; a volume/weight beats an item count.

    Args:
        text: Free text such as ``"12 Fl Oz"``, ``"500 ml"`` or ``"75 Count"``.

    Returns:
        The parsed size, or ``None`` when ``text`` carries no quantity.
    """
    return parse_measure(text) or parse_count(text)


def pack_count(text: str) -> int:
    """Return the multipack multiplier stated in ``text`` (1 when absent).

    Recognises ``"Pack of 6"``, ``"Case of 12"``, ``"2-Pack"``, ``"2 Packs"``,
    ``"12/Carton"`` and multipack expressions such as ``"4X19oz"``.

    Args:
        text: Free text such as a title or the Amazon ``Size`` value.

    Returns:
        The number of packaged units, between 1 and ``MAX_PACK_COUNT``.
    """
    for pattern in (_MULTIPACK, *_PACK_PATTERNS):
        match = pattern.search(text)
        if match:
            packs = int(match.group("packs"))
            if 1 <= packs <= MAX_PACK_COUNT:
                return packs
    return 1


def unit_prices(
    price: float | None, size: Size | None, packs: int
) -> tuple[float | None, float | None]:
    """Compute the price per ounce and the price per item.

    Args:
        price: Listing price in USD.
        size: Per-unit size of the listing.
        packs: Number of units in the listing (values below 1 count as 1).

    Returns:
        ``(price_per_oz, price_per_count)``; the element that does not apply is ``None``.
    """
    if price is None or price <= 0 or size is None:
        return None, None
    units = max(packs, 1)
    per_oz = price / (size.oz * units) if size.oz else None
    per_count = price / (size.count * units) if size.count else None
    return per_oz, per_count


def _first_parsed(texts: Iterable[str | None], parse: SizeParser) -> Size | None:
    for text in texts:
        size = parse(text) if text else None
        if size:
            return size
    return None


def listing_size(
    details: Mapping[str, str], title: str, *, prefer_count: bool = False
) -> tuple[Size | None, int]:
    """Resolve the size and pack multiplier of an Amazon listing.

    Resolution order:

    1. ``Unit Count`` given as a measure is the listing total → ``(total, 1)``.
    2. For countable forms (``prefer_count``) an item count from the title or ``Size``.
    3. The first per-unit measure in ``Item Volume``, ``Volume``, ``Size``, the title and
       finally ``Item Weight``, multiplied by the pack count.
    4. An item count from the title or ``Size``.

    Args:
        details: The Amazon ``details`` mapping.
        title: The listing title.
        prefer_count: Prefer item counts (wipes, pads, tablets) over measures.

    Returns:
        ``(size, packs)``; ``size`` is ``None`` when nothing could be parsed.
    """
    total = parse_measure(details.get(TOTAL_SIZE_KEY, ""))
    if total and not prefer_count:
        return total, 1
    packs = pack_count(title)
    if packs == 1:
        packs = pack_count(details.get(PACK_SIZE_KEY, ""))
    count_sources = (title, details.get(PACK_SIZE_KEY))
    if prefer_count:
        counted = _first_parsed(count_sources, parse_count)
        if counted:
            return counted, packs
    measure_sources = (
        *(details.get(key) for key in PER_UNIT_SIZE_KEYS),
        title,
        details.get(WEIGHT_SIZE_KEY),
    )
    measure = _first_parsed(measure_sources, parse_measure)
    if measure:
        return measure, packs
    return _first_parsed(count_sources, parse_count), packs
