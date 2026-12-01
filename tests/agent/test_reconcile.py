import pytest

from shopagent.agent.reconcile import CITABLE_WEB_RESULTS, effective_price, offer_for, reconcile
from shopagent.schemas import WebHit
from tests.fakes import SAMPLE_PRODUCTS

ALL_CLAD = SAMPLE_PRODUCTS[0]  # $9.99, 12 oz


def _hit(title: str, price: float | None, source: str = "walmart.com") -> WebHit:
    return WebHit(title=title, url=f"https://www.{source}/item", source=source, price=price)


def test_reconcile_conflict_flag() -> None:
    hits = [_hit("All-Clad Stainless Steel Cleaner and Polish, 12 oz", 11.97)]

    offers = reconcile([ALL_CLAD], hits, match_threshold=85, conflict_pct=0.15)

    assert len(offers) == 1
    offer = offers[0]
    assert offer.doc_id == ALL_CLAD.doc_id
    assert offer.web_citation == "web:1"
    assert offer.live_price == 11.97
    assert offer.price_delta_pct == pytest.approx(0.198, abs=1e-3)
    assert offer.conflict


def test_reconcile_small_delta_is_not_conflict() -> None:
    hits = [_hit("All-Clad Specialty Stainless Steel Cleaner and Polish 12 Ounce", 10.49)]

    offers = reconcile([ALL_CLAD], hits, match_threshold=85, conflict_pct=0.15)

    assert len(offers) == 1
    assert not offers[0].conflict


def test_reconcile_unmatched_gets_no_doc_id() -> None:
    hits = [
        _hit("Bar Keepers Friend Cleanser and Polish Powder 21 oz", 4.98),
        _hit("Weiman Stainless Steel Cleaner and Polish, 12 oz", 8.99),
    ]

    assert reconcile([ALL_CLAD], hits, match_threshold=85, conflict_pct=0.15) == []


def test_reconcile_rejects_incompatible_size() -> None:
    hits = [_hit("All-Clad Stainless Steel Cleaner and Polish, 32 oz", 19.99)]

    assert reconcile([ALL_CLAD], hits, match_threshold=85, conflict_pct=0.15) == []


@pytest.mark.parametrize(
    "title",
    [
        "All-Clad Stainless Steel Cleaner and Polish, 355 ml",
        "All-Clad Stainless Steel Cleaner and Polish, 12 fl oz (Pack of 2)",
    ],
)
def test_reconcile_compares_sizes_across_units(title: str) -> None:
    offers = reconcile([ALL_CLAD], [_hit(title, 9.99)], match_threshold=85, conflict_pct=0.15)

    assert [offer.doc_id for offer in offers] == [ALL_CLAD.doc_id]


def test_reconcile_uses_position_of_hit_for_citation() -> None:
    hits = [
        _hit("Bar Keepers Friend Cleanser 21 oz", 4.98),
        _hit("All-Clad Stainless Steel Cleaner and Polish 12 oz", 9.99, source="target.com"),
    ]

    offers = reconcile([ALL_CLAD], hits, match_threshold=85, conflict_pct=0.15)

    assert [offer.web_citation for offer in offers] == ["web:2"]
    assert offers[0].source == "target.com"


def test_effective_price_uses_live_price_only_when_asked() -> None:
    hits = [_hit("All-Clad Stainless Steel Cleaner and Polish, 12 oz", 16.49)]
    offers = reconcile([ALL_CLAD], hits, match_threshold=85, conflict_pct=0.15)

    assert offer_for(ALL_CLAD.doc_id, offers) is offers[0]
    assert effective_price(ALL_CLAD, offers, needs_live=False) == 9.99
    assert effective_price(ALL_CLAD, offers, needs_live=True) == 16.49


def test_reconcile_ignores_web_results_the_answer_cannot_cite() -> None:
    unrelated = [_hit(f"Bar Keepers Friend Cleanser {n} oz", 4.98) for n in range(1, 4)]
    hits = [*unrelated, _hit("All-Clad Stainless Steel Cleaner and Polish, 12 oz", 11.97)]

    assert len(hits) > CITABLE_WEB_RESULTS
    assert reconcile([ALL_CLAD], hits, match_threshold=85, conflict_pct=0.15) == []
