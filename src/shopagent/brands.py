"""Brand names: normalisation, the brand vocabulary and brand matching in requests.

The index build (:mod:`shopagent.data.index`) derives the vocabulary from the catalog and
writes it next to the search index (``brands.json``); the rule router
(:mod:`shopagent.agent.rules`) finds brands in requests with a :class:`BrandVocabulary`:
the catalog brands merged with the built-in :data:`FALLBACK_BRANDS`, which are used alone
when the file is absent.

Kept free of the index stack (pandas, chromadb) so the agent can import it.
"""

from __future__ import annotations

import functools
import logging
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict, Field, ValidationError

logger = logging.getLogger(__name__)

BRANDS_FILENAME: Final = "brands.json"
"""File name of the catalog brand vocabulary inside ``settings.index_dir``."""
MIN_BRAND_PRODUCTS: Final = 3
"""Catalog brands with fewer products are not in the vocabulary."""

GENERIC_BRAND_KEYS: Final = frozenset(
    {
        "30 seconds", "act", "active", "artist unknown", "behold", "best", "brilliant",
        "capture", "carpet fresh", "clean", "core", "discovery", "favor", "five star",
        "generic", "good green cleaner", "home", "home care", "host", "imperial",
        "lifestyle basics", "misty", "natural", "natural elements", "out", "pure", "rainbow",
        "royal", "scrub free", "sunshine", "the works", "top performance", "unique",
        "unknown", "us", "well done",
    }
)  # fmt: skip
"""Brand keys that are placeholders or everyday words in requests; never matched as brands."""

BRAND_ALIASES: Final[Mapping[str, tuple[str, ...]]] = {
    "arm hammer": ("Arm and Hammer",),
    "bar keepers friend": ("Bar Keeper's Friend", "Bar Keeper Friend"),
    "mr clean": ("Mister Clean",),
    "sc johnson": ("S. C. Johnson",),
    "seventh generation": ("7th Generation",),
    "spic and span": ("Spic & Span", "Spic n Span"),
}
"""Other spellings of a brand (keyed by :func:`brand_key`), as users and speech recognition
write them; spacing, hyphen, dot and apostrophe variants need no alias."""

NON_BRAND_PHRASES: Final = ("Magic Eraser",)
"""Product names that contain a brand word but do not name that brand."""

_FALLBACK_NAMES: Final = (
    "All-Clad", "Arm & Hammer", "Attitude", "Bar Keepers Friend", "Better Life", "Biokleen",
    "Bissell", "Blueland", "Bona", "Bon Ami", "Brasso", "Cerama Bryte", "Clorox", "CLR",
    "Comet", "Dawn", "Earth Friendly Products", "Easy-Off", "ECOS", "Ecover", "Flitz",
    "Folex", "Goo Gone", "Granite Gold", "Grove", "Hope's", "Howard", "Invisible Glass",
    "Lysol", "Magic", "Method", "Mr. Clean", "Mrs. Meyer's", "Murphy", "OxiClean",
    "Pine-Sol", "Pledge", "Puracy", "Rejuvenate", "Scrubbing Bubbles", "Seventh Generation",
    "Simple Green", "Soft Scrub", "Sprayway", "Therapy", "Weiman", "Windex", "Wright's",
    "Zep",
)  # fmt: skip
_FALLBACK_CAPITALIZED: Final = frozenset(
    {"Attitude", "Comet", "Dawn", "Grove", "Magic", "Method", "Pledge", "Rejuvenate", "Therapy"}
)
"""Built-in brands that are also everyday words ("a good method"): matched only when
capitalised."""

_DROPPED: Final = re.compile(r"['’.]")
_SEPARATORS: Final = re.compile(r"[^A-Za-z0-9]+")


def brand_words(text: str) -> str:
    """Split ``text`` into brand words, keeping case (``"Mrs. Meyer's"`` → ``"Mrs Meyers"``).

    Apostrophes and dots are dropped; any other run of non-alphanumerics separates words.
    """
    return " ".join(_SEPARATORS.sub(" ", _DROPPED.sub("", text)).split())


def brand_key(brand: str | None) -> str:
    """Normalise a brand for comparison and filtering (``"Mrs. Meyer's"`` → ``"mrs meyers"``).

    This is the catalog's ``brand_lc`` value.

    Args:
        brand: Brand name as shown in the catalog or given by the user.

    Returns:
        Lower-case :func:`brand_words`; ``""`` for a missing brand.
    """
    return brand_words(brand.casefold()) if brand else ""


class BrandEntry(BaseModel):
    """One brand of the vocabulary (a record of ``brands.json``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, description="Canonical spelling, reported by the router.")
    aliases: tuple[str, ...] = Field(default=(), description="Other spellings of the brand.")
    capitalized_only: bool = Field(
        default=False, description="An everyday word too: matched only when capitalised."
    )
    products: int = Field(default=0, ge=0, description="Catalog products (0: built-in only).")

    @property
    def key(self) -> str:
        """The :func:`brand_key` of the canonical name."""
        return brand_key(self.name)


class BrandFile(BaseModel):
    """Contents of ``brands.json``: catalog brands, longest name first."""

    model_config = ConfigDict(extra="forbid")

    min_products: int = Field(ge=1)
    brands: list[BrandEntry]


@dataclass(frozen=True, slots=True)
class BrandMention:
    """A brand found in a text: its canonical name and the matched span."""

    brand: str
    start: int
    end: int


class BrandVocabulary:
    """Finds the brands of a vocabulary in free text.

    Matching is loose about case, spacing, hyphens, dots, apostrophes and a possessive
    ``'s``; capitalised-only brands need a capital first letter. Longer names win
    (``"Blue Magic"`` over ``"Magic"``), and :data:`NON_BRAND_PHRASES` are skipped.

    Args:
        entries: Brands in priority order: for brands with the same key, the first entry
            sets the canonical name and case rule; aliases are merged. Brands whose key is
            in :data:`GENERIC_BRAND_KEYS` are dropped.
    """

    def __init__(self, entries: Iterable[BrandEntry]) -> None:
        merged: dict[str, BrandEntry] = {}
        for entry in entries:
            key = entry.key
            if key and key not in GENERIC_BRAND_KEYS:
                merged[key] = _with_spellings_of(merged[key], entry) if key in merged else entry
        self._entries = tuple(merged.values())
        # (spelling, canonical name or None for a non-brand phrase, capitalised only)
        forms: list[tuple[str, str | None, bool]] = [
            (form, entry.name, entry.capitalized_only)
            for entry in self._entries
            for form in (entry.name, *entry.aliases)
        ]
        forms += [(phrase, None, False) for phrase in NON_BRAND_PHRASES]
        forms.sort(key=lambda form: len(form[0]), reverse=True)  # longest spelling wins
        self._brands: tuple[str | None, ...] = tuple(brand for _, brand, _ in forms)
        alternatives = "|".join(
            f"({_form_pattern(form, capitalized_only=capitalized)})"
            for form, _, capitalized in forms
        )
        self._pattern = re.compile(rf"(?<![\w-])(?:{alternatives})(?:['’]?s)?(?![\w-])")

    @property
    def names(self) -> tuple[str, ...]:
        """Canonical brand names, in entry order."""
        return tuple(entry.name for entry in self._entries)

    def mentions(self, text: str) -> list[BrandMention]:
        """Return the brands mentioned in ``text``, in text order (repeats included)."""
        return list(self._find(text))

    def mentioned_in(self, text: str) -> bool:
        """Whether ``text`` mentions any brand."""
        return next(self._find(text), None) is not None

    def _find(self, text: str) -> Iterator[BrandMention]:
        for match in self._pattern.finditer(text):
            # Exactly one alternative group matched: its index identifies the spelling.
            brand = self._brands[match.lastindex - 1] if match.lastindex else None
            if brand is not None:
                yield BrandMention(brand, match.start(), match.end())


def _with_spellings_of(entry: BrandEntry, other: BrandEntry) -> BrandEntry:
    """``entry`` with the spellings of ``other`` added as aliases (case variants dropped)."""
    seen = {entry.name.casefold()}
    aliases: list[str] = []
    for alias in (*entry.aliases, other.name, *other.aliases):
        if alias.casefold() not in seen:
            seen.add(alias.casefold())
            aliases.append(alias)
    return entry.model_copy(update={"aliases": tuple(aliases)})


def _form_pattern(form: str, *, capitalized_only: bool) -> str:
    """Regex for one spelling: case-insensitive except, if required, its first letter."""
    parts = (re.escape(part).replace(r"\.", r"\.?").replace("'", "['’]?") for part in form.split())
    body = r"[\s-]*".join(parts).replace(r"\-", r"[\s-]*")
    if capitalized_only and form[0].isalpha():
        return f"{form[0].upper()}(?i:{body[1:]})"
    return f"(?i:{body})"


FALLBACK_BRANDS: Final = tuple(
    BrandEntry(
        name=name,
        aliases=BRAND_ALIASES.get(brand_key(name), ()),
        capitalized_only=name in _FALLBACK_CAPITALIZED,
    )
    for name in _FALLBACK_NAMES
)
"""Built-in brands, used with the catalog vocabulary or alone when it is absent."""
FALLBACK_VOCABULARY: Final = BrandVocabulary(FALLBACK_BRANDS)


@functools.cache
def load_vocabulary(index_dir: Path) -> BrandVocabulary:
    """Load the catalog brand vocabulary of an index, merged with :data:`FALLBACK_BRANDS`.

    The file is read once per directory (cached). Built-in entries take precedence over
    catalog entries for the same brand.

    Args:
        index_dir: Directory holding ``brands.json`` (``settings.index_dir``).

    Returns:
        The merged vocabulary, or :data:`FALLBACK_VOCABULARY` when the file is absent or
        unreadable.
    """
    path = index_dir / BRANDS_FILENAME
    if not path.is_file():
        return FALLBACK_VOCABULARY
    try:
        catalog = BrandFile.model_validate_json(path.read_text())
    except (OSError, ValidationError) as exc:
        logger.warning("Ignoring the brand vocabulary %s: %s", path, exc)
        return FALLBACK_VOCABULARY
    return BrandVocabulary([*FALLBACK_BRANDS, *catalog.brands])
