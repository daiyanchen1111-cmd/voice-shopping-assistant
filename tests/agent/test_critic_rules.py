import pytest

from shopagent.agent.critic_rules import check, errors_in
from shopagent.config import Settings
from shopagent.schemas import (
    Constraints,
    CriticIssue,
    DraftAnswer,
    Evidence,
    ReconciledOffer,
    WebHit,
)
from tests.agent.fakes import GROUNDED_DRAFT
from tests.fakes import SAMPLE_PRODUCTS, make_product

EVIDENCE = Evidence(products=SAMPLE_PRODUCTS)
BUDGET = Constraints(search_text="stainless steel cleaner", budget_max=15)
TOP = SAMPLE_PRODUCTS[0]


def _rules(issues: list[CriticIssue]) -> set[str]:
    return {issue.rule for issue in issues}


def _draft(
    answer: str, *, spoken: str | None = None, recommended: list[str] | None = None
) -> DraftAnswer:
    return GROUNDED_DRAFT.model_copy(
        update={
            "answer_text": answer,
            "spoken_text": spoken or GROUNDED_DRAFT.spoken_text,
            "recommended_doc_ids": [TOP.doc_id] if recommended is None else recommended,
        }
    )


def test_grounded_draft_passes(settings: Settings) -> None:
    assert check(GROUNDED_DRAFT, EVIDENCE, [], BUDGET, settings) == []


def test_critic_catches_fake_doc_id(settings: Settings) -> None:
    draft = _draft(f"Try the All-Clad cleaner [{TOP.doc_id}] or Miracle Shine [amz23:FAKE000001].")

    issues = check(draft, EVIDENCE, [], BUDGET, settings)

    assert "unknown_citation" in _rules(errors_in(issues))


def test_critic_catches_unknown_web_citation(settings: Settings) -> None:
    draft = _draft(f"All-Clad costs $9.99 [{TOP.doc_id}] and is in stock [web:4].")

    assert "unknown_citation" in _rules(check(draft, EVIDENCE, [], BUDGET, settings))


def test_critic_catches_uncited_recommendation(settings: Settings) -> None:
    draft = _draft("My top pick is the All-Clad cleaner at $9.99.")

    assert "uncited_recommendation" in _rules(check(draft, EVIDENCE, [], BUDGET, settings))


def test_critic_catches_wrong_price(settings: Settings) -> None:
    draft = _draft(f"All-Clad costs $7.99 [{TOP.doc_id}].")

    issues = check(draft, EVIDENCE, [], BUDGET, settings)

    assert "unsupported_number" in _rules(errors_in(issues))


def test_critic_catches_wrong_rating(settings: Settings) -> None:
    draft = _draft(f"All-Clad has 4.9 stars [{TOP.doc_id}].")

    assert "unsupported_number" in _rules(check(draft, EVIDENCE, [], BUDGET, settings))


def test_critic_accepts_budget_and_live_prices(settings: Settings) -> None:
    offer = ReconciledOffer(
        doc_id=TOP.doc_id,
        web_citation="web:1",
        web_url="https://www.walmart.com/item",
        web_title="All-Clad Stainless Steel Cleaner",
        live_price=11.97,
        catalog_price=TOP.price,
        price_delta_pct=0.198,
        conflict=True,
        match_score=92,
    )
    draft = _draft(
        f"Under your $15 budget, All-Clad is $9.99 in the catalog [{TOP.doc_id}] but $11.97 "
        "live, $1.98 more [web:1]."
    )
    hit = WebHit(title="All-Clad Cleaner", url="https://www.walmart.com/item", price=11.97)
    evidence = Evidence(products=SAMPLE_PRODUCTS, web=[hit])

    issues = check(draft, evidence, [offer], BUDGET, settings)

    assert "unsupported_number" not in _rules(issues)


def test_critic_catches_over_budget(settings: Settings) -> None:
    pricey = make_product("B0PRICEY01", price=19.99, title="Weiman Stainless Steel Cleaner Kit")
    evidence = Evidence(products=SAMPLE_PRODUCTS, over_budget=[pricey])
    draft = _draft(f"Get the Weiman kit for $19.99 [{pricey.doc_id}].", recommended=[pricey.doc_id])

    issues = check(draft, evidence, [], BUDGET, settings)

    assert "over_budget" in _rules(errors_in(issues))


def test_critic_catches_unsupported_claim(settings: Settings) -> None:
    draft = _draft(f"All-Clad is EPA Safer Choice certified and safe for kids [{TOP.doc_id}].")

    issues = check(draft, EVIDENCE, [], BUDGET, settings)

    assert "unsupported_claim" in _rules(errors_in(issues))


def test_critic_accepts_claim_backed_by_attributes(settings: Settings) -> None:
    draft = _draft(f"All-Clad is non-toxic [{TOP.doc_id}].")

    assert "unsupported_claim" not in _rules(check(draft, EVIDENCE, [], BUDGET, settings))


def test_critic_spoken_too_long(settings: Settings) -> None:
    long_spoken = " ".join(["word"] * (settings.spoken_max_words + 5)) + "?"

    issues = check(
        _draft(GROUNDED_DRAFT.answer_text, spoken=long_spoken), EVIDENCE, [], BUDGET, settings
    )

    assert "spoken_too_long" in _rules(errors_in(issues))


def test_critic_counts_prices_as_spoken_words(settings: Settings) -> None:
    budget = settings.model_copy(update={"spoken_max_words": 20})
    # 14 written words, but 26 spoken ones: every price is read as five words.
    spoken = "Options are $7.25, $8.25 and $9.25. The best is $7.25 with 4.8 stars. More?"

    issues = check(_draft(GROUNDED_DRAFT.answer_text, spoken=spoken), EVIDENCE, [], BUDGET, budget)

    assert "spoken_too_long" in _rules(errors_in(issues))


def test_missing_follow_up_is_only_a_warning(settings: Settings) -> None:
    draft = _draft(GROUNDED_DRAFT.answer_text, spoken="My top pick is the All-Clad cleaner.")

    issues = check(draft, EVIDENCE, [], BUDGET, settings)

    assert _rules(issues) == {"missing_follow_up"}
    assert errors_in(issues) == []


SECOND = SAMPLE_PRODUCTS[1]
ABOUT_SECOND = BUDGET.model_copy(update={"product_refs": [SECOND.title]})


@pytest.mark.parametrize(
    "question", ["Want the cheapest or the top-rated one?", "Is the best rated one for you?"]
)
def test_critic_does_not_read_the_pronoun_one_as_a_rating(
    settings: Settings, question: str
) -> None:
    # Live run: "the top-rated one" was normalised to "rated 1" and failed as a 1.0 rating.
    draft = _draft(GROUNDED_DRAFT.answer_text, spoken=f"My top pick is All-Clad. {question}")

    assert "unsupported_number" not in _rules(check(draft, EVIDENCE, [], BUDGET, settings))


def test_critic_still_checks_a_decimal_after_rated(settings: Settings) -> None:
    draft = _draft(f"All-Clad is rated 4.9 by shoppers [{TOP.doc_id}].")

    assert "unsupported_number" in _rules(check(draft, EVIDENCE, [], BUDGET, settings))


def test_critic_flags_an_answer_about_the_wrong_product(settings: Settings) -> None:
    # Live Gemini run: "Tell me about the second one" was answered about the first product.
    draft = _draft(f"All-Clad costs $9.99 [{TOP.doc_id}].", recommended=[TOP.doc_id])

    issues = check(draft, EVIDENCE, [], ABOUT_SECOND, settings)

    assert "wrong_reference" in _rules(errors_in(issues))
    assert SECOND.doc_id in next(i.message for i in issues if i.rule == "wrong_reference")


def test_critic_accepts_an_answer_about_the_referenced_product(settings: Settings) -> None:
    draft = _draft(
        f"The Flitz paste costs $9.50 [{SECOND.doc_id}]. All-Clad costs $9.99 [{TOP.doc_id}].",
        recommended=[SECOND.doc_id],
    )

    assert "wrong_reference" not in _rules(check(draft, EVIDENCE, [], ABOUT_SECOND, settings))


def test_critic_reference_rule_skips_web_citations(settings: Settings) -> None:
    web = [WebHit(title="Flitz paste", url="https://www.walmart.com/ip/2", price=10.49)]
    evidence = Evidence(products=SAMPLE_PRODUCTS, web=web)
    draft = _draft(
        f"Walmart lists it at $10.49 today [web:1]; the catalog price is $9.50 [{SECOND.doc_id}].",
        recommended=[SECOND.doc_id],
    )

    issues = check(draft, evidence, [], ABOUT_SECOND, settings)

    assert "wrong_reference" not in _rules(issues)


def test_critic_reference_rule_needs_a_referenced_product_in_evidence(settings: Settings) -> None:
    phantom = BUDGET.model_copy(update={"product_refs": ["Miracle Shine 3000"]})

    issues = check(_draft(f"All-Clad costs $9.99 [{TOP.doc_id}]."), EVIDENCE, [], phantom, settings)

    assert "wrong_reference" not in _rules(issues)


PRICEY = make_product(
    "B003USK2KC", title="Method Daily Granite Cleaner", brand="Method", price=8.49
)
NOTHING_UNDER_3 = Evidence(products=[], over_budget=[PRICEY])
UNDER_3 = Constraints(search_text="granite cleaner", budget_max=3, surfaces=["granite"])


def test_critic_requires_saying_that_alternatives_are_over_budget(settings: Settings) -> None:
    # Live run: "granite cleaner under 3 dollars" listed an $8.49 product without saying it
    # is above the budget.
    draft = _draft(
        f"I do not have any granite cleaners under three dollars. "
        f"Method Daily Granite Cleaner costs $8.49 [{PRICEY.doc_id}].",
        recommended=[],
    )

    issues = check(draft, NOTHING_UNDER_3, [], UNDER_3, settings)

    assert "undisclosed_over_budget" in _rules(errors_in(issues))


def test_critic_accepts_disclosed_over_budget_alternatives(settings: Settings) -> None:
    draft = _draft(
        f"Nothing fits your $3 budget. The closest is Method Daily Granite Cleaner at $8.49, "
        f"above your budget [{PRICEY.doc_id}].",
        recommended=[],
    )

    issues = check(draft, NOTHING_UNDER_3, [], UNDER_3, settings)

    assert "undisclosed_over_budget" not in _rules(issues)
