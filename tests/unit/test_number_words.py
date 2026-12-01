import pytest

from shopagent.number_words import NUMBER_PHRASE, digitize, phrase_value


@pytest.mark.parametrize(
    ("phrase", "value"),
    [
        ("zero", 0),
        ("fifteen", 15),
        ("twenty-five", 25),
        ("Forty two", 42),
        ("a hundred", 100),
        ("one hundred and five", 105),
        ("two hundred fifty", 250),
    ],
)
def test_phrase_value(phrase: str, value: int) -> None:
    match = NUMBER_PHRASE.fullmatch(phrase)

    assert match is not None
    assert phrase_value(match.group(0)) == value


def test_digitize_rewrites_every_number_phrase() -> None:
    assert digitize("under twenty five bucks, the second one") == "under 25 bucks, the second 1"
    assert digitize("someone loves a hundred percent") == "someone loves 100 percent"
