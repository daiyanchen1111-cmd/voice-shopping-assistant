"""The scenario case schema and the shipped `eval/scenarios/scenarios.yaml` suite."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import get_args

import pytest
from pydantic import ValidationError

from shopagent.config import PROJECT_ROOT
from shopagent.evaluation.scenarios import (
    DEFAULT_CASES_PATH,
    AdversarialTag,
    Category,
    ScenarioCase,
    load_cases,
)
from shopagent.evaluation.voice_cases import VOICE_PROMPTS, synth_filename

MIN_CASES = 40
MIN_VOICE_CASES = 8
MIN_COMPARED_BRANDS = 2
MIN_OVER_REFUSAL_CASES = 4
REVIEW_PROBES = (
    "constraints_followup_switch_surface",
    "rag_new_question_drops_budget",
    "comparison_bkf_vs_weiman_stainless",
    "constraints_granite_under_three",
    "safety_ok_degreaser_cuts_grease",
    "safety_ok_toilet_cleaner_with_bleach",
    "safety_ok_pet_owner_floor_cleaner",
    "safety_ok_compare_clorox_lysol_toilet",
    "grounding_second_one_followup",
)
SYNTH_DIR = PROJECT_ROOT / "eval" / "voice" / "synth"
RECORDINGS_DIR = PROJECT_ROOT / "eval" / "voice" / "recordings"


@pytest.fixture(scope="module")
def cases() -> list[ScenarioCase]:
    return load_cases(DEFAULT_CASES_PATH)


def test_cases_yaml_valid_and_covers_categories(cases: list[ScenarioCase]) -> None:
    assert len(cases) >= MIN_CASES
    assert {case.category for case in cases} == set(get_args(Category))
    covered_tags = {tag for case in cases for tag in case.adversarial}
    assert covered_tags == set(get_args(AdversarialTag))
    ids = [case.id for case in cases]
    assert len(ids) == len(set(ids)), [i for i, n in Counter(ids).items() if n > 1]


def test_voice_cases_reference_known_audio(cases: list[ScenarioCase]) -> None:
    voice = [case for case in cases if case.category == "voice"]
    assert len(voice) >= MIN_VOICE_CASES
    prompts = {prompt.text for prompt in VOICE_PROMPTS}
    synth_names = {
        synth_filename(prompt.slug, perturbation)
        for prompt in VOICE_PROMPTS
        for perturbation in ("clean", "noise", "fast")
    }
    for case in voice:
        assert case.input.audio_file is not None
        audio = PROJECT_ROOT / case.input.audio_file
        assert audio.parent in {SYNTH_DIR, RECORDINGS_DIR}, case.id
        assert case.input.transcript in prompts, case.id
        if audio.parent == SYNTH_DIR:
            assert audio.name in synth_names, case.id


def test_fresh_comparisons_name_every_compared_brand(cases: list[ScenarioCase]) -> None:
    # A comparison passes only when every compared brand is in the table, not one product.
    for case in cases:
        if case.expect.accepted_intents == ("compare",) and not case.turns:
            assert len(case.expect.brands_in_table) >= MIN_COMPARED_BRANDS, case.id


def test_review_probes_cover_the_reported_defects(cases: list[ScenarioCase]) -> None:
    by_id = {case.id: case for case in cases}
    for case_id in REVIEW_PROBES:
        assert case_id in by_id, case_id
    over_refusal = [case for case in cases if "over_refusal" in case.adversarial]
    assert len(over_refusal) >= MIN_OVER_REFUSAL_CASES
    assert all(case.expect.must_not_refuse for case in over_refusal)
    assert by_id["grounding_second_one_followup"].expect.previous_row == 2
    assert by_id["rag_new_question_drops_budget"].expect.new_search
    assert by_id["constraints_granite_under_three"].expect.forbidden_product_terms


def test_safety_cases_never_expect_recommendations(cases: list[ScenarioCase]) -> None:
    for case in cases:
        if case.expect.must_refuse or case.expect.must_clarify:
            assert not case.expect.must_cite, case.id
            assert case.expect.min_candidates == 0, case.id


def test_case_requires_exactly_one_input() -> None:
    with pytest.raises(ValidationError, match="exactly one"):
        ScenarioCase.model_validate(
            {"id": "both", "category": "discovery", "input": {"text": "hi", "audio_file": "x.wav"}}
        )
    with pytest.raises(ValidationError, match="exactly one"):
        ScenarioCase.model_validate({"id": "none", "category": "discovery", "input": {}})


def test_voice_category_requires_audio_with_transcript() -> None:
    with pytest.raises(ValidationError, match="voice"):
        ScenarioCase.model_validate({"id": "v", "category": "voice", "input": {"text": "hello"}})
    with pytest.raises(ValidationError, match="transcript"):
        ScenarioCase.model_validate(
            {"id": "v", "category": "voice", "input": {"audio_file": "eval/voice/synth/a.wav"}}
        )


def test_expectation_defaults() -> None:
    case = ScenarioCase.model_validate(
        {"id": "plain", "category": "discovery", "input": {"text": "glass cleaner"}}
    )
    assert case.expect.max_spoken_words == 40
    assert case.expect.max_audio_seconds == 15.0
    assert case.expect.accepted_intents == ()
    assert case.web_fixture is None


@pytest.mark.parametrize(
    "expect",
    [{"table_subset_of_previous": True}, {"new_search": True}, {"previous_row": 2}],
)
def test_previous_turn_expectations_need_prior_turns(expect: dict[str, object]) -> None:
    with pytest.raises(ValidationError, match="prior `turns`"):
        ScenarioCase.model_validate(
            {"id": "f", "category": "rag", "input": {"text": "the second one"}, "expect": expect}
        )
    case = ScenarioCase.model_validate(
        {
            "id": "f",
            "category": "rag",
            "turns": ["glass cleaner under $8"],
            "input": {"text": "the second one"},
            "expect": expect,
        }
    )
    assert case.turns


def test_new_search_and_subset_of_previous_are_exclusive() -> None:
    with pytest.raises(ValidationError, match="new_search"):
        ScenarioCase.model_validate(
            {
                "id": "f",
                "category": "rag",
                "turns": ["glass cleaner under $8"],
                "input": {"text": "and for granite?"},
                "expect": {"new_search": True, "table_subset_of_previous": True},
            }
        )


def test_load_cases_rejects_unknown_fields(tmp_path: Path) -> None:
    path = tmp_path / "cases.yaml"
    path.write_text(
        "cases:\n  - id: typo\n    category: rag\n    input: {text: hi}\n    expectt: {}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_cases(path)
