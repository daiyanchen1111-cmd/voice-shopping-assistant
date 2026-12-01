"""`write_report`: JSON + Markdown (+ PNG chart) artefacts under `eval/results/`."""

from __future__ import annotations

import json
from pathlib import Path

from shopagent.evaluation.rag_eval import QuerySpec, RagConfig, run_rag_eval
from shopagent.evaluation.reporting import markdown_table, report_stem, write_report
from shopagent.evaluation.scenarios import ScenarioCase, SuiteReport, run_suite
from tests.fakes import FakeRetriever, FakeRunner, make_agent_result

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def test_report_writes_json_md_png(tmp_path: Path) -> None:
    passing = run_suite(
        FakeRunner(),
        [
            ScenarioCase.model_validate(
                {"id": "ok_case", "category": "discovery", "input": {"text": "glass cleaner"}}
            )
        ],
    )
    failing = run_suite(
        FakeRunner(make_agent_result(tool_calls=[])),
        [
            ScenarioCase.model_validate(
                {
                    "id": "bad_case",
                    "category": "rag",
                    "input": {"text": "does it streak?"},
                    "expect": {"tools_required": ["rag.search"]},
                }
            )
        ],
    )
    report = SuiteReport.from_outcomes(
        [*passing.cases, *failing.cases], tag="unit test", web_fixture=""
    )

    json_path, md_path = write_report(report, tmp_path, "unit test")

    assert json_path == tmp_path / "scenarios_unit-test.json"
    assert md_path == tmp_path / "scenarios_unit-test.md"
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["kind"] == "scenarios"
    assert data["failures_by_stage"]["planner"] == 1
    assert len(data["cases"]) == 2

    markdown = md_path.read_text(encoding="utf-8")
    assert "bad_case" in markdown
    assert "planner" in markdown
    assert "![Failures by stage](scenarios_unit-test.png)" in markdown

    png = tmp_path / "scenarios_unit-test.png"
    assert png.read_bytes().startswith(PNG_MAGIC)


def test_rag_report_writes_table_and_chart(tmp_path: Path) -> None:
    report = run_rag_eval(
        lambda _kind: FakeRetriever(),
        [RagConfig(name="hybrid", retriever="hybrid")],
        [QuerySpec(id="glass", query="glass cleaner", constraints={"price_max": 10})],
        tag="unit",
    )
    json_path, md_path = write_report(report, tmp_path, "unit")
    assert json_path.name == "rag_eval_unit.json"
    assert json.loads(json_path.read_text(encoding="utf-8"))["kind"] == "rag_eval"
    assert "Constraint P@3" in md_path.read_text(encoding="utf-8")
    assert (tmp_path / "rag_eval_unit.png").read_bytes().startswith(PNG_MAGIC)


def test_report_stem_is_filesystem_safe() -> None:
    assert report_stem("scenarios", "after fix/v2") == "scenarios_after-fix-v2"


def test_markdown_table_escapes_pipes() -> None:
    table = markdown_table(["A", "B"], [["x|y", 1]])
    assert table.splitlines() == ["| A | B |", "| --- | --- |", "| x\\|y | 1 |"]
