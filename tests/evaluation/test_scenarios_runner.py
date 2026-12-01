"""`run_suite`: executes cases against an `AgentRunner` and attributes failures."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from shopagent.evaluation.scenarios import ScenarioCase, SuiteReport, run_suite, select_cases
from shopagent.schemas import AgentResult, Transcript
from tests.fakes import FakeRunner, make_agent_result

SPEC_TEXT = "Recommend an eco-friendly stainless-steel cleaner under fifteen dollars."


def make_case(case_id: str = "spec", **fields: Any) -> ScenarioCase:
    data: dict[str, Any] = {
        "id": case_id,
        "category": "discovery",
        "input": {"text": SPEC_TEXT},
        "expect": {"intent": "product_search", "tools_required": ["rag.search"]},
    }
    data.update(fields)
    return ScenarioCase.model_validate(data)


def voice_case(audio: Path) -> ScenarioCase:
    return make_case(
        "voice_spec",
        category="voice",
        input={"audio_file": str(audio), "transcript": SPEC_TEXT},
    )


class FakeASR:
    def __init__(self, text: str) -> None:
        self.text = text
        self.inputs: list[bytes | Path] = []

    def transcribe(self, audio: bytes | Path) -> Transcript:
        self.inputs.append(audio)
        return Transcript(text=self.text)


class ExplodingRunner:
    def run(
        self,
        *,
        text: str | None = None,
        audio: bytes | None = None,
        thread_id: str = "default",
        speak: bool = True,
    ) -> AgentResult:
        raise RuntimeError("graph crashed")


def test_run_suite_passes_with_fake_runner() -> None:
    runner = FakeRunner()
    report = run_suite(runner, [make_case()], tag="unit")
    assert isinstance(report, SuiteReport)
    assert report.passed == 1
    outcome = report.cases[0]
    assert outcome.status == "pass"
    assert outcome.stage is None
    assert outcome.run_id == "run-test"
    assert runner.calls == [
        {
            "text": SPEC_TEXT,
            "audio": None,
            "thread_id": runner.calls[0]["thread_id"],
            "speak": False,
        }
    ]


def test_each_case_gets_its_own_thread_and_prior_turns_share_it() -> None:
    runner = FakeRunner()
    followup = make_case("followup", turns=["Show me glass cleaners."])
    run_suite(runner, [make_case(), followup])
    threads = [call["thread_id"] for call in runner.calls]
    assert len(threads) == 3
    assert threads[0] != threads[1]
    assert threads[1] == threads[2]
    assert runner.calls[1]["text"] == "Show me glass cleaners."


def test_failure_is_attributed_to_a_stage() -> None:
    runner = FakeRunner(make_agent_result(tool_calls=[]))
    report = run_suite(runner, [make_case()])
    outcome = report.cases[0]
    assert outcome.status == "fail"
    assert outcome.stage == "planner"
    assert report.failures_by_stage["planner"] == 1
    assert set(report.failures_by_stage) == {
        "asr",
        "router",
        "planner",
        "rag_mcp",
        "answerer",
        "tts",
    }


def test_missing_audio_is_skipped(tmp_path: Path) -> None:
    runner = FakeRunner()
    report = run_suite(runner, [voice_case(tmp_path / "missing.wav")])
    assert report.cases[0].status == "skipped"
    assert "not found" in report.cases[0].reason
    assert runner.calls == []


def test_fixture_cases_only_run_when_that_fixture_is_active() -> None:
    runner = FakeRunner()
    conflict = make_case("conflict", web_fixture="conflict")
    report = run_suite(runner, [make_case(), conflict])
    assert [o.status for o in report.cases] == ["pass", "skipped"]
    assert "WEB_SEARCH_FIXTURE=conflict" in report.cases[1].reason

    report = run_suite(FakeRunner(), [make_case(), conflict], web_fixture="conflict")
    assert [o.status for o in report.cases] == ["skipped", "pass"]


def test_voice_case_with_external_asr_sends_transcript_and_scores_wer(tmp_path: Path) -> None:
    audio = tmp_path / "spec.wav"
    audio.write_bytes(b"RIFF....WAVE")
    asr = FakeASR("recommend an eco friendly stainless steel cleaner under $15")
    runner = FakeRunner()
    report = run_suite(runner, [voice_case(audio)], asr=asr)
    assert asr.inputs == [audio]
    assert runner.calls[0]["text"] == asr.text
    assert runner.calls[0]["audio"] is None
    assert report.cases[0].wer == 0.0
    assert report.cases[0].status == "pass"


def test_voice_case_without_asr_sends_audio_bytes(tmp_path: Path) -> None:
    audio = tmp_path / "spec.wav"
    audio.write_bytes(b"RIFF....WAVE")
    heard = Transcript(text="recommend a cheap toaster")
    runner = FakeRunner(make_agent_result(transcript=heard))
    report = run_suite(runner, [voice_case(audio)])
    assert runner.calls[0]["audio"] == b"RIFF....WAVE"
    outcome = report.cases[0]
    assert outcome.wer is not None
    assert outcome.wer > 0.15
    assert outcome.stage == "asr"


def test_runner_exception_is_recorded_as_error() -> None:
    report = run_suite(ExplodingRunner(), [make_case()])
    assert report.cases[0].status == "error"
    assert "graph crashed" in report.cases[0].reason
    assert report.errors == 1


def test_summary_rates_by_category_and_dimension() -> None:
    failing = FakeRunner(make_agent_result(tool_calls=[]))
    report = run_suite(failing, [make_case(), make_case("rag_q", category="rag")])
    assert report.pass_rate == 0.0
    assert report.pass_rate_by_category == {"discovery": 0.0, "rag": 0.0}
    assert report.metrics["tool_use"] == 0.0
    assert report.metrics["grounding"] == 1.0


def test_select_cases_by_category_and_limit() -> None:
    cases = [make_case("a"), make_case("b", category="rag"), make_case("c", category="rag")]
    assert [c.id for c in select_cases(cases, category="rag")] == ["b", "c"]
    assert [c.id for c in select_cases(cases, limit=2)] == ["a", "b"]
    assert [c.id for c in select_cases(cases, adversarial="injection")] == []


class ScriptedRunner:
    """Returns one scripted result per call, in order."""

    def __init__(self, *results: AgentResult) -> None:
        self.results = list(results)

    def run(
        self,
        *,
        text: str | None = None,
        audio: bytes | None = None,
        thread_id: str = "default",
        speak: bool = True,
    ) -> AgentResult:
        return self.results.pop(0)


def test_follow_up_checks_see_the_previous_turn() -> None:
    first = make_agent_result()
    second_id = first.table[1].doc_id
    case = make_case(
        "second_one",
        turns=["Recommend an eco-friendly stainless-steel cleaner under $15."],
        input={"text": "Tell me about the second one."},
        expect={"previous_row": 2, "table_subset_of_previous": True},
    )
    resolved = make_agent_result(answer_text=f"The second one [{second_id}].")
    report = run_suite(ScriptedRunner(first, resolved), [case])
    assert report.cases[0].status == "pass"

    report = run_suite(ScriptedRunner(first, make_agent_result()), [case])
    outcome = report.cases[0]
    assert outcome.status == "fail"
    assert outcome.stage == "answerer"
    assert "row 2" in outcome.reason
