"""Regressions found in review: unit-price follow-ups and spoken product names."""

from __future__ import annotations

from shopagent.agent import policy, rules
from shopagent.agent.runner import ShopAgentRunner
from shopagent.agent.text import short_title
from shopagent.config import Settings
from tests.agent.fakes import CatalogToolbox, make_deps
from tests.fakes import make_product

SHOWN = [
    make_product("B0VALUE001", title="Stainless Steel Cleaner Spray", price=7.25, price_per_oz=1.2),
    make_product("B0VALUE002", title="Stainless Steel Polish Gel", price=9.99, price_per_oz=0.33),
    make_product("B0VALUE003", title="Stainless Steel Wipes", price=5.49, price_per_oz=None),
]


def test_cheapest_per_ounce_selects_by_unit_price() -> None:
    assert rules.superlative("Which one is cheapest per ounce?") == "best_value"
    assert rules.superlative("Which is the best value?") == "best_value"
    assert rules.superlative("Which one is the cheapest?") == "cheapest"
    [picked] = policy.resolve_references("Which one is cheapest per ounce?", SHOWN)
    assert picked.sku == "B0VALUE002"


def test_unit_price_follow_up_is_not_a_new_search() -> None:
    assert not rules.has_search_need("Which one is cheapest per ounce?")
    assert rules.classify_intent("Which is the best value per ounce?", True) == "followup_refine"
    assert rules.has_search_need("best value glass cleaner under $10")


def test_follow_up_answers_from_the_shown_products(settings: Settings) -> None:
    hidden = make_product("B0HIDDEN01", title="Stainless Steel Mist", price=3.0, price_per_oz=0.1)
    runner = ShopAgentRunner(make_deps(settings, toolbox=CatalogToolbox(SHOWN)))
    first = runner.run(
        text="Recommend a stainless steel cleaner under $15", thread_id="t", speak=False
    )
    runner.deps.toolbox.products.append(hidden)  # a new search would now find this one

    answer = runner.run(text="Which one is cheapest per ounce?", thread_id="t", speak=False)

    shown_ids = {row.doc_id for row in first.table}
    assert {row.doc_id for row in answer.table} <= shown_ids
    assert answer.table[0].doc_id == SHOWN[1].doc_id  # $0.33/oz, not the $5.49 sticker price


def test_spoken_names_stop_at_a_sentence_break() -> None:
    title = "JAWS Kitchen Cleaner Refill Pack. Includes 2 Refill Pods. Refillable Supplies."
    assert short_title(title) == "JAWS Kitchen Cleaner Refill Pack"
    name = "Dr. Bronner Pure-Castile Liquid Soap"
    assert short_title(name) == name
