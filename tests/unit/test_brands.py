import json
from pathlib import Path

from shopagent.brands import (
    BRANDS_FILENAME,
    FALLBACK_VOCABULARY,
    BrandEntry,
    BrandVocabulary,
    brand_key,
    brand_words,
    load_vocabulary,
)


def _brands(vocabulary: BrandVocabulary, text: str) -> list[str]:
    return [mention.brand for mention in vocabulary.mentions(text)]


def test_brand_key_and_brand_words() -> None:
    assert brand_key("Mrs. Meyer's Clean-Day") == "mrs meyers clean day"
    assert brand_key("Arm & Hammer") == "arm hammer"
    assert brand_key(None) == ""
    assert brand_words("Mrs. Meyer’s Clean-Day") == "Mrs Meyers Clean Day"


def test_mentions_are_in_text_order_and_prefer_the_longest_brand() -> None:
    vocabulary = BrandVocabulary(
        [BrandEntry(name="Magic"), BrandEntry(name="Blue Magic"), BrandEntry(name="Weiman")]
    )

    assert _brands(vocabulary, "Weiman or Blue Magic metal polish?") == ["Weiman", "Blue Magic"]


def test_capitalized_only_brand_needs_a_capital() -> None:
    vocabulary = BrandVocabulary([BrandEntry(name="Magic", capitalized_only=True)])

    assert _brands(vocabulary, "a cleaner that works like magic") == []
    assert _brands(vocabulary, "MAGIC stainless steel wipes") == ["Magic"]


def test_aliases_map_to_the_canonical_brand() -> None:
    vocabulary = BrandVocabulary([BrandEntry(name="Arm & Hammer", aliases=("Arm and Hammer",))])

    assert _brands(vocabulary, "arm and hammer baking soda") == ["Arm & Hammer"]
    assert _brands(vocabulary, "Arm-&-Hammer’s") == ["Arm & Hammer"]


def test_generic_words_are_never_brands() -> None:
    vocabulary = BrandVocabulary(
        BrandEntry(name=name) for name in ("Home", "Natural", "Pure", "Best", "Clean", "Generic")
    )

    assert vocabulary.names == ()
    assert _brands(vocabulary, "Best natural home cleaner, pure and clean") == []


def test_product_names_containing_a_brand_word_are_not_brands() -> None:
    assert _brands(FALLBACK_VOCABULARY, "Mr. Clean Magic Eraser or Magic spray") == [
        "Mr. Clean",
        "Magic",
    ]


def test_first_entry_of_a_brand_wins_and_aliases_are_merged() -> None:
    vocabulary = BrandVocabulary(
        [
            BrandEntry(name="Magic", capitalized_only=True),
            BrandEntry(name="MAGIC", aliases=("Magik",), products=9),
        ]
    )

    assert vocabulary.names == ("Magic",)
    assert _brands(vocabulary, "Magik wipes or MAGIC spray") == ["Magic", "Magic"]
    assert _brands(vocabulary, "works like magic") == []


def test_load_vocabulary_without_a_file_is_the_fallback(tmp_path: Path) -> None:
    assert load_vocabulary(tmp_path).names == FALLBACK_VOCABULARY.names


def test_load_vocabulary_merges_catalog_brands_into_the_fallback(tmp_path: Path) -> None:
    catalog = {
        "min_products": 3,
        "brands": [
            {"name": "Zogics", "aliases": [], "capitalized_only": False, "products": 4},
            {"name": "MAGIC", "aliases": [], "capitalized_only": True, "products": 9},
        ],
    }
    (tmp_path / BRANDS_FILENAME).write_text(json.dumps(catalog))

    vocabulary = load_vocabulary(tmp_path)

    assert _brands(vocabulary, "Compare zogics wipes with MAGIC and Weiman") == [
        "Zogics",
        "Magic",
        "Weiman",
    ]


def test_load_vocabulary_ignores_an_invalid_file(tmp_path: Path) -> None:
    (tmp_path / BRANDS_FILENAME).write_text("{not json")

    assert load_vocabulary(tmp_path).names == FALLBACK_VOCABULARY.names
