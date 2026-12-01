import pytest

from shopagent.agent.text import fit_spoken, spoken_word_count


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Here are three cleaners.", 4),
        ("It costs $7.25.", 2 + 5),  # seven dollars and twenty-five cents
        ("Under $15 with 4.8 stars?", 1 + 2 + 1 + 3 + 1),  # fifteen dollars; four point eight
        ("Only $7.00 today", 1 + 2 + 1),  # no cents spoken
        ("A $1,299.99 vacuum", 1 + 9 + 1),  # one thousand two hundred ninety-nine dollars …
        ("12 wipes or 100 wipes", 1 + 1 + 1 + 2 + 1),
        ("eco-friendly stainless-steel", 2),
        ("Call 1-800-222-1222 now.", 1 + 11 + 1),  # phone numbers are read digit by digit
        ("a 4.6-star rating", 1 + 3 + 1 + 1),  # four point six star
        ("a 16-ounce bottle", 1 + 2 + 1),
        ("", 0),
    ],
)
def test_spoken_word_count_reads_numbers_the_way_tts_says_them(text: str, expected: int) -> None:
    assert spoken_word_count(text) == expected


def test_fit_spoken_budgets_spoken_words() -> None:
    sentences = ["Here are three cleaners.", "The top one is $12.49 with 4.6 stars."]

    spoken = fit_spoken(sentences, "Want details?", max_words=12)

    assert spoken == "Here are three cleaners. Want details?"


def test_fit_spoken_drops_listed_sentences_first_and_keeps_reading_order() -> None:
    summary = "I found three options under $15."
    top_pick = "My top pick is Zep at $11.97."

    spoken = fit_spoken([summary, top_pick], "More?", max_words=12, drop_first=[summary])

    assert spoken == "My top pick is Zep at $11.97. More?"


def test_fit_spoken_keeps_everything_that_fits() -> None:
    summary = "I found three options."

    spoken = fit_spoken([summary, "Zep is best."], "More?", max_words=20, drop_first=[summary])

    assert spoken == "I found three options. Zep is best. More?"
