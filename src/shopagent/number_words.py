"""English number words, shared by the rule router, spoken answers and WER normalisation.

Covers the numbers shoppers say for prices, ratings and sizes: ``zero`` … ``ninety-nine``
and ``(a | one … nine) hundred [and] …``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Final

UNIT_WORDS: Final = (
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
)
"""Number words for 0 … 19, indexed by their value."""
TENS_WORDS: Final = (
    "twenty",
    "thirty",
    "forty",
    "fifty",
    "sixty",
    "seventy",
    "eighty",
    "ninety",
)
"""Number words for 20, 30 … 90."""
_FIRST_TENS: Final = 20
_HUNDRED: Final = 100
WORD_VALUES: Final[Mapping[str, int]] = {
    **{word: value for value, word in enumerate(UNIT_WORDS)},
    **{word: _FIRST_TENS + 10 * index for index, word in enumerate(TENS_WORDS)},
}
"""Value of every single number word (``"fifteen"`` → 15, ``"forty"`` → 40)."""

_UNITS_RE = "|".join(sorted(UNIT_WORDS, key=len, reverse=True))
_DIGIT_RE = "|".join(UNIT_WORDS[1:10])
_TENS_RE = "|".join(TENS_WORDS)
_SMALL_RE = rf"(?:(?:{_TENS_RE})(?:[\s-](?:{_DIGIT_RE}))?|(?:{_UNITS_RE}))"
NUMBER_PHRASE: Final = re.compile(
    rf"\b(?:(?:{_DIGIT_RE}|a)\s+hundred(?:\s+(?:and\s+)?{_SMALL_RE})?|{_SMALL_RE})\b",
    re.IGNORECASE,
)
"""One spoken number: ``fifteen``, ``twenty-five``, ``a hundred and five`` …"""


def phrase_value(phrase: str) -> int:
    """Return the value of a :data:`NUMBER_PHRASE` match (``"twenty-five"`` → 25).

    Args:
        phrase: Text matched by :data:`NUMBER_PHRASE`.

    Returns:
        The number the phrase denotes.
    """
    value = 0
    for token in re.split(r"[\s-]+", phrase.lower()):
        if token == "a":
            value = 1
        elif token == "hundred":
            value = (value or 1) * _HUNDRED
        elif token in WORD_VALUES:
            value += WORD_VALUES[token]
    return value


def digitize(text: str) -> str:
    """Rewrite every spoken number in ``text`` as digits (``twenty five bucks`` → ``25 bucks``).

    Unlike the router's context-aware rewriting, every number phrase is replaced (``"the
    second one"`` → ``"the second 1"``), which suits comparing two transcripts.

    Args:
        text: Any text.

    Returns:
        ``text`` with number phrases replaced by their values.
    """
    return NUMBER_PHRASE.sub(lambda match: str(phrase_value(match.group(0))), text)
