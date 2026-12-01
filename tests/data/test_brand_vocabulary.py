"""The catalog brand vocabulary written next to the search index (``brands.json``)."""

from pathlib import Path

import pandas as pd

from shopagent.brands import load_vocabulary
from shopagent.data.index import brand_vocabulary, write_brand_vocabulary


def _catalog(*rows: tuple[str | None, str]) -> pd.DataFrame:
    return pd.DataFrame([{"brand": brand, "title": title, "features": []} for brand, title in rows])


def test_keeps_brands_with_enough_products_and_skips_generic_names() -> None:
    products = _catalog(
        *[("Weiman", "Weiman Stainless Steel Cleaner")] * 3,
        *[("Zep", "Zep Degreaser")] * 2,
        *[("Generic", "Glass Cleaner")] * 5,
        *[("Home", "Home Floor Cleaner")] * 4,
        *[(None, "Unbranded Wipes")] * 3,
    )

    entries = brand_vocabulary(products)

    assert [(entry.name, entry.products) for entry in entries] == [("Weiman", 3)]


def test_brands_used_as_everyday_words_are_capitalized_only() -> None:
    products = _catalog(
        *[("MAGIC", "MAGIC Stainless Steel Wipes")] * 3,
        *[("Weiman", "Weiman Granite Cleaner")] * 3,
        *[("Acme", f"Polish {n} that works like magic") for n in range(3)],
    )

    flags = {entry.name: entry.capitalized_only for entry in brand_vocabulary(products)}

    assert flags == {"MAGIC": True, "Weiman": False, "Acme": False}


def test_spellings_are_merged_and_entries_sorted_longest_first() -> None:
    products = _catalog(
        ("MOLD ARMOR", "Mold Armor Mildew Remover"),
        *[("Mold Armor", "Mold Armor Spray")] * 2,
        *[("Arm & Hammer", "Arm & Hammer Carpet Odor Eliminator")] * 2,
        ("Arm Hammer", "Arm Hammer Baking Soda Cleaner"),
        *[("Zep", "Zep Degreaser")] * 3,
    )

    entries = brand_vocabulary(products)

    assert [entry.name for entry in entries] == ["Arm & Hammer", "Mold Armor", "Zep"]
    assert set(entries[0].aliases) == {"Arm Hammer", "Arm and Hammer"}
    assert entries[1].aliases == ()


def test_written_vocabulary_is_loaded_by_the_router(tmp_path: Path) -> None:
    products = _catalog(*[("Zogics", "Zogics Gym Wipes")] * 3)

    written = write_brand_vocabulary(products, tmp_path)
    vocabulary = load_vocabulary(tmp_path)

    assert [entry.name for entry in written] == ["Zogics"]
    assert [mention.brand for mention in vocabulary.mentions("zogics or Weiman")] == [
        "Zogics",
        "Weiman",
    ]
