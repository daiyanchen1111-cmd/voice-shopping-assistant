"""Small text helpers shared by templates, presentation, safety and critic rules."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

from shopagent.number_words import UNIT_WORDS

SHORT_TITLE_WORDS: Final = 6
# A sentence break ("… Refill Pack. Includes 2 Pods") also ends the name; "Dr. Bronner"
# and "22 oz. (a)" do not (an abbreviation, or no capital letter after the period).
_TITLE_BREAK = re.compile(r"\s*(?:,|\(|\||\s-\s|\s–\s|(?<=[a-z]{3})\.\s+(?=[A-Z]))")
_TRAILING_CONNECTORS = frozenset({"and", "&", "with", "for", "of", "the", "in", "to", "-"})
_MAX_SPELLED_COUNT = 9
_COMPOUND_LABELS = frozenset(
    {"non_toxic", "plant_based", "eco_friendly", "fragrance_free", "cruelty_free"}
)
_PRICE_TOKEN = re.compile(r"^\$(\d[\d,]*)(?:\.(\d{1,2}))?$")
_DECIMAL_TOKEN = re.compile(r"^(\d+)\.(\d+)$")
_INTEGER_TOKEN = re.compile(r"^\d[\d,]*$")
_DIGIT_GROUPS_TOKEN = re.compile(r"^\d+(?:-\d+)+$")  # phone numbers: 1-800-222-1222
_TOKEN_PUNCTUATION = ",.;:!?()\"'"
_HUNDRED = 100
_THOUSAND = 1_000


def word_count(text: str) -> int:
    """Count whitespace-separated words."""
    return len(text.split())


def spoken_word_count(text: str) -> int:
    """Count the words a TTS engine says for ``text``.

    Numbers are read in full, so they cost more than one word: ``$7.25`` is "seven dollars
    and twenty-five cents" (5), ``4.8`` is "four point eight" (3), ``$15`` is "fifteen
    dollars" (2), and a phone number such as ``1-800-222-1222`` one word per digit (11).
    A number joined to a word (``4.6-star``) counts both parts; hyphenated words and tens
    such as "twenty-five" count once.
    """
    return sum(_spoken_words(token.strip(_TOKEN_PUNCTUATION)) for token in text.split())


def format_price(value: float) -> str:
    """Format a USD amount the way answers and critic rules expect (``$9.99``)."""
    return f"${value:,.2f}"


def format_budget(value: float) -> str:
    """Format a budget without needless cents (``$15``, ``$15.50``)."""
    return f"${value:,.0f}" if float(value).is_integer() else format_price(value)


def count_word(count: int) -> str:
    """Spell small counts for speech (``3`` → ``three``)."""
    return UNIT_WORDS[count] if 0 <= count <= _MAX_SPELLED_COUNT else str(count)


def humanize_label(label: str) -> str:
    """Turn a vocabulary label into display text (``non_toxic`` → ``non-toxic``)."""
    return label.replace("_", "-" if label in _COMPOUND_LABELS else " ")


def short_title(title: str, max_words: int = SHORT_TITLE_WORDS) -> str:
    """Shorten a catalog title for speech: cut at the first separator, then cap words."""
    head = _TITLE_BREAK.split(title, maxsplit=1)[0].strip() or title
    words = head.split()[:max_words]
    while len(words) > 1 and words[-1].lower() in _TRAILING_CONNECTORS:
        words.pop()
    return " ".join(words)


def fit_spoken(
    sentences: Sequence[str],
    question: str,
    max_words: int,
    *,
    drop_first: Sequence[str] = (),
) -> str:
    """Join sentences and a closing question, dropping sentences until it fits.

    Args:
        sentences: Sentences in reading order.
        question: The follow-up question that always ends the spoken text.
        max_words: Maximum number of spoken words of the result (:func:`spoken_word_count`).
        drop_first: Sentences (of ``sentences``) to drop before any other, in this order;
            after them, sentences are dropped from the end.

    Returns:
        The spoken text, ending with ``question``; kept sentences stay in reading order.
    """
    kept = [sentence for sentence in sentences if sentence]
    expendable = [sentence for sentence in drop_first if sentence]

    def too_long() -> bool:
        return spoken_word_count(" ".join([*kept, question])) > max_words

    while kept and too_long():
        victim = next((sentence for sentence in expendable if sentence in kept), kept[-1])
        kept.remove(victim)
    return " ".join([*kept, question])


def _spoken_words(token: str) -> int:
    if not token:
        return 0
    if price := _PRICE_TOKEN.match(token):
        dollars, cents = price.groups()
        words = _number_words(int(dollars.replace(",", ""))) + 1  # "… dollars"
        if cents and int(cents):
            words += 2 + _number_words(int(cents))  # "and … cents"
        return words
    if decimal := _DECIMAL_TOKEN.match(token):
        return _number_words(int(decimal[1])) + 1 + len(decimal[2])  # "four point eight"
    if _INTEGER_TOKEN.match(token):
        return _number_words(int(token.replace(",", "")))
    if _DIGIT_GROUPS_TOKEN.match(token):
        return sum(char.isdigit() for char in token)
    if "-" in token and any(char.isdigit() for char in token):  # "4.6-star", "16-ounce"
        return sum(_spoken_words(part) for part in token.split("-"))
    return 1


def _number_words(value: int) -> int:
    """Words in the spoken form of a whole number ("two hundred ninety-nine" is 3)."""
    if value < _HUNDRED:
        return 1
    if value < _THOUSAND:
        rest = value % _HUNDRED
        return 2 + (_number_words(rest) if rest else 0)
    thousands, rest = divmod(value, _THOUSAND)
    return _number_words(thousands) + 1 + (_number_words(rest) if rest else 0)
