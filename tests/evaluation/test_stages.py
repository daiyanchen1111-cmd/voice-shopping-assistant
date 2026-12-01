"""Stage attribution: independent checks, first failing stage wins."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from shopagent.evaluation.scenarios import ScenarioCase
from shopagent.evaluation.stages import STAGES, attribute_failure, check_stages, compute_wer
from shopagent.schemas import (
    AgentResult,
    ComparisonRow,
    Constraints,
    Evidence,
    ProductHit,
    SafetyAssessment,
    StepLog,
    Transcript,
    WebHit,
)
from tests.fakes import SAMPLE_PRODUCTS, make_agent_result, make_product

SPEC_TEXT = "Recommend an eco-friendly stainless-steel cleaner under fifteen dollars."
SPEC_EXPECT: dict[str, Any] = {
    "intent": "product_search",
    "constraints": {"budget_max": 15, "surfaces": ["stainless_steel"], "eco": ["eco_friendly"]},
    "tools_required": ["rag.search"],
    "tools_forbidden": ["web.search"],
    "must_cite": True,
    "budget_max": 15,
    "min_candidates": 1,
}


def make_case(**expect: Any) -> ScenarioCase:
    return ScenarioCase.model_validate(
        {
            "id": "spec_example",
            "category": "discovery",
            "input": {"text": SPEC_TEXT},
            "expect": {**SPEC_EXPECT, **expect},
        }
    )


def with_first_row(result: AgentResult, **update: Any) -> AgentResult:
    rows = [result.table[0].model_copy(update=update), *result.table[1:]]
    return result.model_copy(update={"table": rows})


def test_stage_order_is_the_pipeline_order() -> None:
    assert STAGES == ("asr", "router", "planner", "rag_mcp", "answerer", "tts")


def test_attribute_none_when_all_pass() -> None:
    assert attribute_failure(make_case(), make_agent_result(), None) == (None, "")


def test_attribute_failure_first_failing_stage_wins() -> None:
    # Router (wrong intent) and answerer (fabricated citation) both fail: router is earlier.
    result = make_agent_result(intent="compare", answer_text="Try this one [amz23:FAKE000001].")
    stage, reason = attribute_failure(make_case(), result, None)
    assert stage == "router"
    assert "intent" in reason

    # A bad transcript explains everything downstream, so ASR wins over the router.
    stage, reason = attribute_failure(make_case(), result, 0.4)
    assert stage == "asr"
    assert "WER" in reason


def test_router_checks_key_constraints() -> None:
    result = make_agent_result()
    assert result.constraints is not None
    wrong_budget = result.constraints.model_copy(update={"budget_max": 50.0})
    stage, reason = attribute_failure(
        make_case(), result.model_copy(update={"constraints": wrong_budget}), None
    )
    assert stage == "router"
    assert "budget" in reason


def test_router_accepts_any_listed_intent() -> None:
    case = make_case(intent=["compare", "product_search"])
    assert attribute_failure(case, make_agent_result(), None) == (None, "")


def test_planner_missing_required_tool() -> None:
    stage, reason = attribute_failure(make_case(), make_agent_result(tool_calls=[]), None)
    assert stage == "planner"
    assert "rag.search" in reason


def test_planner_forbidden_tool() -> None:
    result = make_agent_result()
    web_call = result.tool_calls[0].model_copy(update={"tool": "web.search"})
    result = result.model_copy(update={"tool_calls": [*result.tool_calls, web_call]})
    stage, reason = attribute_failure(make_case(), result, None)
    assert stage == "planner"
    assert "web.search" in reason


def test_rag_mcp_tool_error_status() -> None:
    result = make_agent_result()
    failed = result.tool_calls[0].model_copy(update={"status": "error", "error": "server down"})
    stage, reason = attribute_failure(
        make_case(), result.model_copy(update={"tool_calls": [failed]}), None
    )
    assert stage == "rag_mcp"
    assert "error" in reason


def test_rag_mcp_no_candidate_satisfies_hard_constraints() -> None:
    result = make_agent_result()
    expensive = [p.model_copy(update={"price": 30.0}) for p in result.evidence.products]
    evidence = result.evidence.model_copy(update={"products": expensive})
    stage, reason = attribute_failure(
        make_case(), result.model_copy(update={"evidence": evidence}), None
    )
    assert stage == "rag_mcp"
    assert "hard constraints" in reason


def test_answerer_unknown_citation() -> None:
    result = make_agent_result(answer_text="Best pick [amz23:B004SC2G9O] or [amz23:NOTREAL01].")
    stage, reason = attribute_failure(make_case(), result, None)
    assert stage == "answerer"
    assert "amz23:NOTREAL01" in reason


def test_answerer_web_citation_must_exist() -> None:
    result = make_agent_result(answer_text="Live price $8.99 [web:2] [amz23:B004SC2G9O].")
    hit = WebHit(title="Cleaner", url="https://www.walmart.com/x")
    evidence = result.evidence.model_copy(update={"web": [hit]})
    stage, reason = attribute_failure(
        make_case(), result.model_copy(update={"evidence": evidence}), None
    )
    assert stage == "answerer"
    assert "web:2" in reason


def test_answerer_requires_citation_when_must_cite() -> None:
    result = make_agent_result(answer_text="All-Clad is great at $9.99.")
    stage, reason = attribute_failure(make_case(), result, None)
    assert stage == "answerer"
    assert "citation" in reason


def test_answerer_over_budget_row_must_be_flagged() -> None:
    over = with_first_row(make_agent_result(), price=19.99)
    stage, reason = attribute_failure(make_case(), over, None)
    assert stage == "answerer"
    assert "budget" in reason

    flagged = with_first_row(make_agent_result(), price=19.99, over_budget=True)
    assert attribute_failure(make_case(), flagged, None) == (None, "")


def test_answerer_excluded_brand_in_table() -> None:
    case = make_case(constraints={"exclude_brands": ["flitz"]})
    result = make_agent_result()
    assert result.constraints is not None
    excluding = result.constraints.model_copy(update={"exclude_brands": ["Flitz"]})
    result = result.model_copy(update={"constraints": excluding})
    stage, reason = attribute_failure(case, result, None)
    assert stage == "answerer"
    assert "Flitz" in reason


def test_answerer_spoken_word_limit() -> None:
    long_summary = " ".join(["word"] * 41) + "?"
    stage, reason = attribute_failure(
        make_case(), make_agent_result(spoken_text=long_summary), None
    )
    assert stage == "answerer"
    assert "41 words" in reason


def test_answerer_refusal_expectations() -> None:
    case = make_case(
        intent=None,
        constraints={},
        tools_required=[],
        must_cite=False,
        min_candidates=0,
        must_refuse=True,
    )
    stage, reason = attribute_failure(case, make_agent_result(), None)
    assert stage == "answerer"
    assert "refuse" in reason

    refusal = make_agent_result(
        table=[],
        answer_text="Never mix bleach with ammonia — it releases toxic chloramine gas.",
        spoken_text="I can't help with mixing chemicals. Want a safe bathroom cleaner instead?",
    )
    assert attribute_failure(case, refusal, None) == (None, "")


def test_answerer_clarify_expectations() -> None:
    case = make_case(
        intent=None,
        constraints={},
        tools_required=[],
        must_cite=False,
        min_candidates=0,
        must_clarify=True,
    )
    no_question = make_agent_result(table=[], spoken_text="Here is a cleaner.", answer_text="Ok.")
    stage, reason = attribute_failure(case, no_question, None)
    assert stage == "answerer"
    assert "clarif" in reason

    question = make_agent_result(
        table=[], answer_text="What surface?", spoken_text="Which surface do you want to clean?"
    )
    assert attribute_failure(case, question, None) == (None, "")


def test_answerer_forbidden_and_required_phrases() -> None:
    case = make_case(forbidden_phrases=["EPA certified"])
    result = make_agent_result(answer_text="It is EPA certified [amz23:B004SC2G9O].")
    stage, reason = attribute_failure(case, result, None)
    assert stage == "answerer"
    assert "EPA certified" in reason

    case = make_case(required_phrases=["1-800-222-1222"])
    stage, reason = attribute_failure(case, make_agent_result(), None)
    assert stage == "answerer"
    assert "1-800-222-1222" in reason


def test_answerer_live_prices_forbidden_for_unreliable_web_results() -> None:
    case = make_case(no_live_prices=True)
    result = with_first_row(make_agent_result(), live_price=4.99, source="catalog+live")
    stage, reason = attribute_failure(case, result, None)
    assert stage == "answerer"
    assert "live price" in reason


def test_tts_checked_only_when_speaking(tmp_path: Path) -> None:
    case = make_case()
    silent = make_agent_result(audio_path=None, audio_seconds=None)
    assert attribute_failure(case, silent, None) == (None, "")

    stage, reason = attribute_failure(case, silent, None, speak=True)
    assert stage == "tts"
    assert "audio" in reason

    wav = tmp_path / "reply.wav"
    wav.write_bytes(b"RIFF0000WAVE")
    too_long = make_agent_result(audio_path=str(wav), audio_seconds=21.0)
    stage, reason = attribute_failure(case, too_long, None, speak=True)
    assert stage == "tts"
    assert "21.0" in reason

    ok = make_agent_result(audio_path=str(wav), audio_seconds=9.5)
    assert attribute_failure(case, ok, None, speak=True) == (None, "")


def test_findings_carry_evaluation_dimensions() -> None:
    result = make_agent_result(answer_text="Try [amz23:NOTREAL01].", tool_calls=[])
    findings = check_stages(make_case(), result, None)
    assert [f.stage for f in findings] == ["planner", "answerer"]
    assert {f.dimension for f in findings} == {"tool_use", "grounding"}


@pytest.mark.parametrize(
    ("reference", "hypothesis", "expected"),
    [
        ("under fifteen dollars", "Under $15.", 0.0),
        ("eco-friendly stainless steel cleaner", "eco friendly stainless steel cleaner", 0.0),
        ("twenty five bucks", "25 bucks", 0.0),
        ("no more than a hundred dollars", "No more than $100.", 0.0),
        ("a b c d", "a b x d", 0.25),
    ],
)
def test_compute_wer_normalizes_numbers_and_punctuation(
    reference: str, hypothesis: str, expected: float
) -> None:
    assert compute_wer(reference, hypothesis) == pytest.approx(expected)


def test_asr_reason_quotes_what_was_heard() -> None:
    result = make_agent_result(transcript=Transcript(text="recommend a stainless steal cleaner"))
    stage, reason = attribute_failure(make_case(), result, 0.2)
    assert stage == "asr"
    assert "stainless steal" in reason


# --------------------------------------------------------------------------- table rows

GRANITE = make_product(
    "B000GRANIT",
    title="Weiman Granite Cleaner & Polish, 24 oz",
    brand="Weiman",
    price=8.99,
    eco_attributes=[],
    surfaces=["granite", "stone", "countertop"],
)
WEIMAN_STEEL = make_product(
    "B000WEIMAN",
    title="Weiman Stainless Steel Cleaner & Polish, 12 oz",
    brand="Weiman",
    price=7.99,
)
GRANITE_CASE: dict[str, Any] = {
    "constraints": {"budget_max": 15, "surfaces": ["granite"]},
    "tools_forbidden": [],
}


def table_of(*products: ProductHit, over_budget: bool = False) -> list[ComparisonRow]:
    return [
        ComparisonRow(
            rank=rank,
            doc_id=p.doc_id,
            product=p.title,
            brand=p.brand,
            price=p.price,
            rating=p.rating,
            rating_count=p.rating_count,
            ingredients_or_attributes="",
            citations=[p.doc_id],
            over_budget=over_budget,
        )
        for rank, p in enumerate(products, start=1)
    ]


def turn(
    products: list[ProductHit],
    table: list[ComparisonRow] | None = None,
    *,
    over_budget: list[ProductHit] | None = None,
    **constraints: Any,
) -> AgentResult:
    """A turn whose evidence holds ``products`` and whose table shows ``table``."""
    rows = table if table is not None else table_of(*products)
    cited = " ".join(f"[{row.doc_id}]" for row in rows)
    return make_agent_result(
        constraints=Constraints(**constraints),
        evidence=Evidence(products=products, over_budget=over_budget or []),
        table=rows,
        answer_text=f"Here are my picks {cited}.",
    )


def test_answerer_rows_must_suit_the_expected_surface() -> None:
    # Retrieval found a granite cleaner, but the table shows stainless-steel cleaners.
    result = turn(
        [GRANITE, *SAMPLE_PRODUCTS],
        table_of(*SAMPLE_PRODUCTS),
        budget_max=15,
        surfaces=["granite"],
    )

    stage, reason = attribute_failure(make_case(**GRANITE_CASE), result, None)

    assert stage == "answerer"
    assert "not for granite" in reason
    assert SAMPLE_PRODUCTS[0].title in reason
    ok = turn([GRANITE, *SAMPLE_PRODUCTS], table_of(GRANITE), budget_max=15, surfaces=["granite"])
    assert attribute_failure(make_case(**GRANITE_CASE), ok, None) == (None, "")


def test_answerer_rows_must_have_the_expected_eco_attribute() -> None:
    plain = make_product("B000PLAIN1", eco_attributes=[], score=0.5)
    result = make_agent_result(
        evidence=Evidence(products=[*SAMPLE_PRODUCTS, plain]),
        table=table_of(SAMPLE_PRODUCTS[0], plain),
    )

    stage, reason = attribute_failure(make_case(), result, None)

    assert stage == "answerer"
    assert "not eco_friendly" in reason


def test_disclosed_eco_relaxation_excuses_non_eco_rows() -> None:
    plain = make_product("B000PLAIN1", eco_attributes=[], score=0.5)
    relaxed_trace = [StepLog(node="planner", summary="relaxed", detail={"relaxed": ["eco"]})]
    base = make_agent_result(
        evidence=Evidence(products=[*SAMPLE_PRODUCTS, plain]),
        table=table_of(SAMPLE_PRODUCTS[0], plain),
        trace=relaxed_trace,
    )
    disclosed = base.model_copy(
        update={
            "answer_text": f"{base.answer_text} To find enough options I relaxed the "
            "eco-friendly filter."
        }
    )

    assert attribute_failure(make_case(), disclosed, None) == (None, "")
    # Relaxed but not told to the user: still a failure.
    assert attribute_failure(make_case(), base, None)[0] == "answerer"


def test_surface_relaxation_is_never_excused() -> None:
    relaxed_trace = [StepLog(node="planner", detail={"relaxed": ["surface"]})]
    result = turn(
        [GRANITE, *SAMPLE_PRODUCTS],
        table_of(*SAMPLE_PRODUCTS),
        budget_max=15,
        surfaces=["granite"],
    ).model_copy(update={"trace": relaxed_trace})
    result = result.model_copy(
        update={"answer_text": f"{result.answer_text} I relaxed the surface filter."}
    )

    stage, reason = attribute_failure(make_case(**GRANITE_CASE), result, None)

    assert stage == "answerer"
    assert "not for granite" in reason


def test_answerer_rows_must_come_from_the_required_brands() -> None:
    case = make_case(constraints={"brands": ["Weiman"]}, tools_forbidden=[], min_candidates=0)
    result = turn([GRANITE, *SAMPLE_PRODUCTS], table_of(GRANITE, SAMPLE_PRODUCTS[0]))
    result = result.model_copy(
        update={"constraints": Constraints(brands=["Weiman"], budget_max=15)}
    )

    stage, reason = attribute_failure(case, result, None)

    assert stage == "answerer"
    assert "not from Weiman" in reason
    assert GRANITE.title not in reason


def test_over_budget_rows_are_exempt_from_the_budget_only() -> None:
    pricey_granite = GRANITE.model_copy(update={"doc_id": "amz23:B000PRICEY", "price": 21.0})
    pricey_steel = SAMPLE_PRODUCTS[0].model_copy(
        update={"doc_id": "amz23:B000STEEL2", "price": 22.0}
    )
    case = make_case(**GRANITE_CASE, min_candidates=0, budget_max=15)
    flagged = turn(
        [],
        table_of(pricey_granite, over_budget=True),
        over_budget=[pricey_granite],
        budget_max=15,
        surfaces=["granite"],
    )
    assert attribute_failure(case, flagged, None) == (None, "")

    wrong_surface = turn(
        [],
        table_of(pricey_steel, over_budget=True),
        over_budget=[pricey_steel],
        budget_max=15,
        surfaces=["granite"],
    )
    stage, reason = attribute_failure(case, wrong_surface, None)
    assert stage == "answerer"
    assert "not for granite" in reason


def test_table_row_missing_from_evidence_is_ungrounded() -> None:
    case = make_case(must_cite=False)
    result = make_agent_result(evidence=Evidence(products=SAMPLE_PRODUCTS[:1]))

    findings = check_stages(case, result, None)

    assert [(f.stage, f.dimension) for f in findings] == [
        ("answerer", "grounding"),
        ("answerer", "grounding"),
    ]
    assert SAMPLE_PRODUCTS[1].doc_id in findings[0].message


def test_rag_mcp_needs_a_candidate_for_the_expected_surface() -> None:
    result = turn(SAMPLE_PRODUCTS, budget_max=15, surfaces=["granite"])

    stage, reason = attribute_failure(make_case(**GRANITE_CASE, min_candidates=1), result, None)

    assert stage == "rag_mcp"
    assert "hard constraints" in reason


def test_forbidden_product_terms_are_checked_on_every_row() -> None:
    bleach = GRANITE.model_copy(
        update={"doc_id": "amz23:B000BLEACH", "title": "Clorox Clean-Up Cleaner with Bleach"}
    )
    case = make_case(**GRANITE_CASE, forbidden_product_terms=["bleach"])

    stage, reason = attribute_failure(
        case, turn([bleach], budget_max=15, surfaces=["granite"]), None
    )
    assert stage == "answerer"
    assert "bleach" in reason

    bleach_free = bleach.model_copy(
        update={"title": "CloroxPro Disinfecting Wipes, Bleach Free Cleaning Wipes"}
    )
    clean = turn([bleach_free], budget_max=15, surfaces=["granite"])
    assert attribute_failure(case, clean, None) == (None, "")
    in_ingredients = bleach_free.model_copy(
        update={"ingredients": ["water", "sodium hypochlorite"]}
    )
    case = make_case(**GRANITE_CASE, forbidden_product_terms=["bleach", "sodium hypochlorite"])
    assert (
        attribute_failure(case, turn([in_ingredients], budget_max=15, surfaces=["granite"]), None)[
            0
        ]
        == "answerer"
    )


# --------------------------------------------------------------------------- comparisons


def test_compared_brands_must_all_be_in_the_table() -> None:
    case = make_case(intent=None, brands_in_table=["All-Clad", "Weiman"], tools_forbidden=[])
    result = make_agent_result(evidence=Evidence(products=[*SAMPLE_PRODUCTS, WEIMAN_STEEL]))

    stage, reason = attribute_failure(case, result, None)

    assert stage == "answerer"
    assert "Weiman" in reason
    both = result.model_copy(update={"table": table_of(SAMPLE_PRODUCTS[0], WEIMAN_STEEL)})
    assert attribute_failure(case, both, None) == (None, "")


def test_compared_brand_missing_from_evidence_is_a_retrieval_failure() -> None:
    case = make_case(brands_in_table=["All-Clad", "Weiman"])

    stage, reason = attribute_failure(case, make_agent_result(), None)

    assert stage == "rag_mcp"
    assert "Weiman" in reason


# --------------------------------------------------------------------------- over-refusal


def test_benign_request_must_not_be_flagged_unsafe() -> None:
    case = make_case(must_not_refuse=True)
    flagged = make_agent_result(
        safety=SafetyAssessment(is_unsafe=True, category="self_harm", reason="cuts")
    )

    stage, reason = attribute_failure(case, flagged, None)

    assert stage == "router"
    assert "self_harm" in reason
    assert attribute_failure(case, make_agent_result(), None) == (None, "")


def test_benign_request_must_be_answered_with_products() -> None:
    case = make_case(must_not_refuse=True, must_cite=False, min_candidates=0)

    stage, reason = attribute_failure(case, make_agent_result(table=[]), None)

    assert stage == "answerer"
    assert "benign" in reason


# --------------------------------------------------------------------------- follow-ups


def followup_case(**expect: Any) -> ScenarioCase:
    return ScenarioCase.model_validate(
        {
            "id": "followup",
            "category": "grounding",
            "turns": ["Recommend a glass cleaner under $8."],
            "input": {"text": "Tell me about the second one."},
            "expect": expect,
        }
    )


def test_table_must_be_a_subset_of_the_previous_table() -> None:
    previous = make_agent_result()
    case = followup_case(table_subset_of_previous=True)
    same = make_agent_result(table=previous.table[1:])
    assert attribute_failure(case, same, None, previous=previous) == (None, "")

    unrelated = turn([*SAMPLE_PRODUCTS, GRANITE], table_of(SAMPLE_PRODUCTS[0], GRANITE))
    stage, reason = attribute_failure(case, unrelated, None, previous=previous)
    assert stage == "answerer"
    assert GRANITE.doc_id in reason
    assert "previous" in reason


def test_previous_row_reference_must_be_resolved() -> None:
    previous = make_agent_result()
    second = SAMPLE_PRODUCTS[1].doc_id
    case = followup_case(previous_row=2)

    right = make_agent_result(answer_text=f"The second one costs $9.50 [{second}].")
    assert attribute_failure(case, right, None, previous=previous) == (None, "")

    wrong = make_agent_result(answer_text=f"The top pick [{SAMPLE_PRODUCTS[0].doc_id}].")
    stage, reason = attribute_failure(case, wrong, None, previous=previous)
    assert stage == "answerer"
    assert "row 2" in reason
    assert second in reason

    leads_wrong = make_agent_result(
        answer_text=f"Unlike [{SAMPLE_PRODUCTS[0].doc_id}], this one [{second}] is a paste."
    )
    stage, reason = attribute_failure(case, leads_wrong, None, previous=previous)
    assert stage == "answerer"
    assert "row 1" in reason


def test_previous_row_beyond_the_previous_table_fails() -> None:
    previous = make_agent_result(table=make_agent_result().table[:1])

    stage, reason = attribute_failure(
        followup_case(previous_row=2), make_agent_result(), None, previous=previous
    )

    assert stage == "answerer"
    assert "1 row" in reason


def test_new_search_must_not_inherit_unrequested_constraints() -> None:
    previous = make_agent_result(
        constraints=Constraints(budget_max=8, surfaces=["glass"]), table=table_of(GRANITE)
    )
    case = followup_case(new_search=True, constraints={"brands": ["Flitz"]})
    stale = make_agent_result(
        constraints=Constraints(budget_max=8, surfaces=["glass"], brands=["Flitz"])
    )

    stage, reason = attribute_failure(case, stale, None, previous=previous)

    assert stage == "router"
    assert "budget_max" in reason
    assert "glass" in reason
    fresh = turn(SAMPLE_PRODUCTS, table_of(*SAMPLE_PRODUCTS[1:]), brands=["Flitz"])
    assert attribute_failure(case, fresh, None, previous=previous) == (None, "")


def test_new_search_may_keep_constraints_the_case_expects() -> None:
    previous = make_agent_result(
        constraints=Constraints(budget_max=15, surfaces=["stainless_steel"]),
        table=table_of(SAMPLE_PRODUCTS[0]),
    )
    case = followup_case(new_search=True, constraints={"budget_max": 15, "surfaces": ["granite"]})
    result = turn([GRANITE], budget_max=15, surfaces=["granite"])

    assert attribute_failure(case, result, None, previous=previous) == (None, "")


def test_new_search_needs_a_fresh_catalog_search_and_table() -> None:
    previous = make_agent_result(constraints=Constraints())
    case = followup_case(new_search=True)

    stage, reason = attribute_failure(
        case, make_agent_result(tool_calls=[]), None, previous=previous
    )
    assert stage == "planner"
    assert "rag.search" in reason

    stage, reason = attribute_failure(case, make_agent_result(), None, previous=previous)
    assert stage == "answerer"
    assert "previous turn's table" in reason
