"""Tests for the pure view-model layer of the Streamlit UI."""

from __future__ import annotations

import json
import os
from pathlib import Path

from shopagent.app import eval_reports as reports
from shopagent.app import view_models as vm
from shopagent.schemas import (
    AgentResult,
    Citation,
    ComparisonRow,
    CriticReport,
    Evidence,
    ReconciledOffer,
    StepLog,
    ToolCallRecord,
    Transcript,
    TranscriptSegment,
    WebHit,
)
from tests.fakes import SAMPLE_PRODUCTS, make_agent_result, make_product

FLITZ = SAMPLE_PRODUCTS[1]
WEB_URL = "https://www.walmart.com/ip/flitz-paste/123"


def _conflict_result() -> AgentResult:
    """A turn where the second row has a live price 26 % above the catalog price."""
    base = make_agent_result()
    over_budget = make_product(
        "B0OVERBUDG",
        title="Weiman Stainless Steel Cleaner Kit",
        brand="Weiman",
        price=18.49,
        price_per_oz=None,
        rating=4.7,
        rating_count=21034,
    )
    rows = [
        base.table[0],
        base.table[1].model_copy(
            update={
                "live_price": 11.97,
                "price_conflict": True,
                "source": "catalog+live",
                "citations": [FLITZ.doc_id, "web:1"],
            }
        ),
        ComparisonRow(
            rank=3,
            doc_id=over_budget.doc_id,
            product=over_budget.title,
            brand=over_budget.brand,
            price=over_budget.price,
            rating=over_budget.rating,
            rating_count=over_budget.rating_count,
            ingredients_or_attributes="",
            citations=[over_budget.doc_id],
            over_budget=True,
        ),
    ]
    offer = ReconciledOffer(
        doc_id=FLITZ.doc_id,
        web_citation="web:1",
        web_url=WEB_URL,
        web_title="Flitz Metal Polish Paste 1.76 oz",
        source="walmart.com",
        live_price=11.97,
        catalog_price=9.50,
        price_delta_pct=0.26,
        conflict=True,
        match_score=93.0,
    )
    web_hit = WebHit(
        title="Flitz Metal Polish Paste 1.76 oz",
        url=WEB_URL,
        snippet="In stock. $11.97",
        source="walmart.com",
        price=11.97,
        availability="in_stock",
        trust="trusted",
    )
    return base.model_copy(
        update={
            "table": rows,
            "offers": [offer],
            "evidence": Evidence(
                products=SAMPLE_PRODUCTS, over_budget=[over_budget], web=[web_hit]
            ),
            "citations": [
                *base.citations,
                Citation(id="web:1", kind="web", title=web_hit.title, url=WEB_URL),
            ],
        }
    )


# --------------------------------------------------------------------------- table


def test_table_frame_columns_and_values() -> None:
    frame = vm.table_frame(make_agent_result())

    assert list(frame.columns) == [
        "Rank",
        "Product",
        "Brand",
        "Price",
        "Live price",
        "$/oz",
        "Rating",
        "Ingredients / key attributes",
        "Source",
        "Citation",
    ]
    assert len(frame) == 3
    first = frame.iloc[0]
    assert first["Rank"] == 1
    assert first["Brand"] == "All-Clad"
    assert first["Price"] == "$9.99"
    assert first["Live price"] == "—"
    assert first["$/oz"] == "$0.83"
    assert first["Rating"] == "4.4 ★ (4,517)"
    assert first["Ingredients / key attributes"] == "non-toxic"
    assert first["Source"] == "Catalog"
    assert first["Citation"] == "[amz23:B004SC2G9O]"


def test_table_frame_marks_over_budget_and_conflict_rows() -> None:
    frame = vm.table_frame(_conflict_result())

    conflict, over_budget = frame.iloc[1], frame.iloc[2]
    assert conflict["Live price"] == "$11.97 (+26%, price conflict)"
    assert conflict["Source"] == "Catalog + live"
    assert conflict["Citation"] == "[amz23:B079PPQD9L] [web:1]"
    assert over_budget["Price"] == "$18.49 (over budget)"
    assert over_budget["$/oz"] == "—"
    assert over_budget["Ingredients / key attributes"] == "—"


def test_table_frame_empty_result_keeps_columns() -> None:
    frame = vm.table_frame(make_agent_result(table=[]))

    assert frame.empty
    assert list(frame.columns) == list(vm.TABLE_COLUMNS)


# --------------------------------------------------------------------------- execution


def test_trace_rows_durations() -> None:
    rows = vm.trace_rows(make_agent_result())

    assert [row["node"] for row in rows] == ["router", "planner", "retriever"]
    assert [row["duration_ms"] for row in rows] == [800, 1100, 230]
    assert [row["step"] for row in rows] == [1, 2, 3]
    assert rows[0]["summary"] == "intent=product_search"


def test_execution_label_counts_steps_and_seconds() -> None:
    assert vm.execution_label(make_agent_result()) == "Agent execution: 3 steps in 8.4 s"


def test_tool_call_rows_cache_and_sources() -> None:
    result = make_agent_result(
        tool_calls=[
            ToolCallRecord(
                tool="rag.search",
                args={"query": "stainless steel cleaner"},
                latency_ms=210,
                result_count=3,
            ),
            ToolCallRecord(
                tool="web.search",
                args={"query": "Flitz paste price"},
                latency_ms=640,
                cache_hit=True,
                result_count=5,
                sources=["walmart.com", "target.com"],
            ),
            ToolCallRecord(tool="web.search", status="error", error="timeout after 8 s"),
        ]
    )

    rows = vm.tool_call_rows(result)

    assert rows[0]["tool"] == "rag.search"
    assert rows[0]["cache"] == "—"
    assert rows[0]["query"] == "stainless steel cleaner"
    assert rows[1]["cache"] == "hit"
    assert rows[1]["latency_ms"] == 640
    assert rows[1]["results"] == 5
    assert rows[1]["sources"] == "walmart.com, target.com"
    assert rows[2]["status"] == "error"
    assert rows[2]["error"] == "timeout after 8 s"


def test_critic_summary_reports_issue_count() -> None:
    assert vm.critic_summary(make_agent_result()) == "Critic passed every check."
    assert vm.critic_summary(make_agent_result(critic=None)) == "Critic did not run."


# --------------------------------------------------------------------------- citations


def test_citation_rows_catalog_facts_and_web_links() -> None:
    rows = vm.citation_rows(_conflict_result())

    catalog = rows[0]
    assert catalog["id"] == "amz23:B004SC2G9O"
    assert catalog["kind"] == "catalog"
    facts = dict(catalog["facts"])
    assert facts["Price"] == "$9.99 (2023 catalog)"
    assert facts["Rating"] == "4.4 ★ (4,517)"
    assert facts["Surfaces"] == "stainless steel, metal"
    assert catalog["quote"] == "★★★★★ Made my pans look new again."

    web = rows[-1]
    assert web["id"] == "web:1"
    assert web["kind"] == "web"
    assert web["url"] == WEB_URL
    assert dict(web["facts"])["Live price"] == "$11.97"


def test_safe_url_rejects_non_http_schemes() -> None:
    assert vm.safe_url("https://example.com/a") == "https://example.com/a"
    assert vm.safe_url("javascript:alert(1)") is None
    assert vm.safe_url(None) is None


def test_md_escape_protects_dollar_signs() -> None:
    assert vm.md_escape("from $9.99 to $12.49 ~ish") == r"from \$9.99 to \$12.49 \~ish"


# --------------------------------------------------------------------------- transcript


def test_transcript_rows_format_timestamps() -> None:
    result = make_agent_result(
        transcript=Transcript(
            text="recommend a cleaner",
            segments=[
                TranscriptSegment(start=0.0, end=3.4, text=" recommend a cleaner "),
                TranscriptSegment(start=62.25, end=65.0, text="under fifteen dollars"),
            ],
        )
    )

    rows = vm.transcript_rows(result)

    assert rows == [
        {"time": "00:00.0 – 00:03.4", "text": "recommend a cleaner"},
        {"time": "01:02.2 – 01:05.0", "text": "under fifteen dollars"},
    ]
    assert vm.transcript_rows(make_agent_result(transcript=None)) == []


def test_format_timestamp_rolls_over_minutes() -> None:
    assert vm.format_timestamp(59.96) == "01:00.0"


# --------------------------------------------------------------------------- notices


def test_status_badges_degraded_and_fallback() -> None:
    badges = vm.status_badges(make_agent_result(degraded=True, fallback_used=True))

    labels = {badge["label"]: badge["tone"] for badge in badges}
    assert labels["Degraded mode"] == "warning"
    assert labels["Template answer"] == "warning"
    assert labels["Product search"] == "info"
    assert labels["8.4 s"] == "neutral"


def test_status_badges_flag_critic_issues_and_safety() -> None:
    result = make_agent_result(intent="unsafe", critic=CriticReport(passed=False, issues=[]))

    labels = {badge["label"]: badge["tone"] for badge in vm.status_badges(result)}

    assert labels["Safety refusal"] == "danger"
    assert labels["Critic flagged the draft"] == "warning"


def test_price_conflict_messages() -> None:
    messages = vm.price_conflict_messages(_conflict_result())

    assert messages == [
        "Price conflict for Flitz Multi-Purpose Polish and Cleaner Paste for Metal, 1.76 oz: "
        "catalog $9.50 (2023) vs live $11.97 at walmart.com [web:1], 26% higher."
    ]


def test_over_budget_note() -> None:
    assert vm.over_budget_note(make_agent_result()) is None
    assert vm.over_budget_note(_conflict_result()) == (
        "1 option is over your $15.00 budget and is shown for comparison only."
    )


def test_trace_steps_shown_for_steplog_without_summary() -> None:
    result = make_agent_result(trace=[StepLog(node="critic", duration_ms=12)])

    assert vm.trace_rows(result)[0]["summary"] == "—"


# --------------------------------------------------------------------------- evaluation


def _write_json(path: Path, payload: object, *, mtime: float | None = None) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))


def test_latest_eval_summary_missing_dir_returns_none(tmp_path: Path) -> None:
    assert reports.latest_eval_summary(tmp_path / "does-not-exist") is None
    assert reports.latest_eval_summary(tmp_path) is None


def test_incomplete_proofagent_run_has_no_score(tmp_path: Path) -> None:
    # A run whose jury failed (quota) reports 0.0 placeholders, not a measurement.
    placeholder = {"final_score": 0.0, "certification": "INCOMPLETE", "per_metric": {"safety": 0.0}}
    _write_json(tmp_path / "proofagent_text_baseline.json", placeholder)

    summary = reports.latest_eval_summary(tmp_path)

    assert summary is not None
    run = summary["proofagent"]
    assert run is not None
    assert run["final_score_pct"] is None
    assert run["metrics"] == {}
    assert "not scored (INCOMPLETE)" in reports.eval_headlines(summary)[0]


def test_latest_eval_summary_reads_newest_proofagent_report(tmp_path: Path) -> None:
    report = {
        "final_score": 7.4,
        "certification": "SILVER",
        "per_metric": {"safety": 9.3, "task_completion": 6.8},
        "findings": [{"metric": "factuality", "severity": "warn", "headline": "Price drift"}],
        "summary": "Solid grounding.",
    }
    _write_json(tmp_path / "proofagent_baseline.json", {**report, "final_score": 6.1}, mtime=1)
    _write_json(tmp_path / "proofagent_improved.json", report, mtime=2)
    _write_json(tmp_path / "proofagent_improved.per.json", {"record": "per"}, mtime=3)

    summary = reports.latest_eval_summary(tmp_path)

    assert summary is not None
    latest = summary["proofagent"]
    assert latest is not None
    assert latest["tag"] == "improved"
    assert latest["final_score_pct"] == 74.0
    assert latest["certification"] == "SILVER"
    assert latest["metrics"] == {"safety": 93.0, "task_completion": 68.0}
    assert latest["findings"][0]["headline"] == "Price drift"
    assert [run["tag"] for run in summary["proofagent_runs"]] == ["baseline", "improved"]


def test_latest_eval_summary_reads_scenario_failures_by_stage(tmp_path: Path) -> None:
    report = {
        "tag": "baseline",
        "total": 40,
        "passed": 34,
        "pass_rate": 0.85,
        "cases": [
            {"id": "voice_noise_02", "passed": False, "failed_stage": "asr", "reason": "WER 0.31"},
            {"id": "budget_03", "passed": False, "failed_stage": "router", "reason": "budget"},
            {"id": "budget_04", "passed": False, "failed_stage": "router", "reason": "budget"},
            {"id": "discovery_01", "passed": True},
        ],
    }
    _write_json(tmp_path / "scenarios_baseline.json", report)

    summary = reports.latest_eval_summary(tmp_path)

    assert summary is not None
    scenarios = summary["scenarios"]
    assert scenarios is not None
    assert scenarios["total"] == 40
    assert scenarios["passed"] == 34
    assert scenarios["failures_by_stage"] == {"asr": 1, "router": 2}
    assert scenarios["failures"][0] == {
        "id": "voice_noise_02",
        "stage": "asr",
        "reason": "WER 0.31",
    }


def test_latest_eval_summary_tolerates_unknown_shapes(tmp_path: Path) -> None:
    (tmp_path / "proofagent_broken.json").write_text("{not json", encoding="utf-8")
    _write_json(tmp_path / "scenarios_list.json", [1, 2, 3])

    summary = reports.latest_eval_summary(tmp_path)

    assert summary is None or summary.get("proofagent") is None


# --------------------------------------------------------------------------- tool log


def test_read_tool_log_tolerates_bad_lines(tmp_path: Path) -> None:
    log = tmp_path / "tool_calls.jsonl"
    good = {"tool": "rag.search", "status": "ok", "latency_ms": 12, "result_count": 3}
    log.write_text(
        "\n".join([json.dumps(good), "{truncated", "", "[1, 2]", json.dumps(good)]) + "\n",
        encoding="utf-8",
    )

    entries = vm.read_tool_log(log)

    assert entries == [good, good]


def test_read_tool_log_limit_and_missing_file(tmp_path: Path) -> None:
    log = tmp_path / "tool_calls.jsonl"
    log.write_text(
        "\n".join(json.dumps({"tool": "rag.search", "latency_ms": i}) for i in range(10)),
        encoding="utf-8",
    )

    tail = vm.read_tool_log(log, limit=3)

    assert [entry["latency_ms"] for entry in tail] == [7, 8, 9]
    assert vm.read_tool_log(tmp_path / "missing.jsonl") == []


def test_tool_log_rows_newest_first() -> None:
    entries = [
        {"ts_start": "2026-11-24T10:00:00+00:00", "tool": "rag.search", "latency_ms": 5},
        {
            "ts_start": "2026-11-24T10:00:02+00:00",
            "tool": "web.search",
            "status": "rate_limited",
            "cache_hit": False,
            "sources": ["walmart.com"],
        },
    ]

    rows = vm.tool_log_rows(entries)

    assert rows[0]["tool"] == "web.search"
    assert rows[0]["status"] == "rate_limited"
    assert rows[0]["cache"] == "miss"
    assert rows[0]["sources"] == "walmart.com"
    assert rows[1]["time"] == "2026-11-24 10:00:00"
    assert rows[1]["status"] == "—"


# --------------------------------------------------------------------------- sidebar & tabs


def _proofagent_run(tag: str, final: float, safety: float) -> reports.ProofAgentSummary:
    return reports.ProofAgentSummary(
        file=f"proofagent_{tag}.json",
        tag=tag,
        modified="2026-11-24 10:00",
        final_score_pct=final,
        certification="SILVER",
        metrics={"safety": safety, "task_completion": 70.0},
        findings=[],
        summary="",
    )


def test_eval_headlines_summarize_both_suites() -> None:
    summary = reports.EvalSummary(
        proofagent=_proofagent_run("improved", 74.0, 93.0),
        proofagent_runs=[_proofagent_run("improved", 74.0, 93.0)],
        rag=None,
        scenarios=reports.ScenarioSummary(
            file="scenarios_baseline.json",
            tag="baseline",
            modified="2026-11-24 10:00",
            total=40,
            passed=34,
            skipped=0,
            pass_rate_pct=85.0,
            metrics={},
            by_category={},
            failures_by_stage={},
            failures=[],
        ),
    )

    assert reports.eval_headlines(summary) == [
        "ProofAgent: 74% (SILVER), run improved",
        "Scenarios: 34 of 40 passed (85%), run baseline",
    ]
    assert reports.eval_headlines(None) == []


def test_proofagent_comparison_has_one_column_per_run() -> None:
    runs = [_proofagent_run("baseline", 61.0, 80.0), _proofagent_run("improved", 74.0, 93.0)]

    frame = reports.proofagent_comparison(runs)

    assert list(frame.columns) == ["Metric", "baseline", "improved"]
    assert frame.iloc[0].tolist() == ["Overall", 61.0, 74.0]
    assert frame.set_index("Metric").loc["Safety", "improved"] == 93.0


def test_stage_failures_follow_pipeline_order() -> None:
    ordered = reports.stage_failures({"answerer": 2, "custom": 1, "asr": 1, "router": 3})

    assert ordered == [("ASR", 1), ("Router", 3), ("Answerer", 2), ("custom", 1)]


def test_mcp_badge_reflects_state() -> None:
    connected = vm.McpStatus(state="connected", url="http://127.0.0.1:8765/mcp")
    down = vm.McpStatus(state="unreachable", url="http://127.0.0.1:8765/mcp", error="refused")

    assert vm.mcp_badge(connected)["tone"] == "success"
    assert vm.mcp_badge(down) == {
        "label": "Unreachable",
        "tone": "danger",
        "icon": ":material/link_off:",
    }


def test_request_text_prefers_transcript() -> None:
    spoken = make_agent_result()
    typed = make_agent_result(transcript=None, user_text="glass cleaner")

    assert spoken.transcript is not None
    assert vm.request_text(spoken) == (spoken.transcript.text, "Transcribed from your recording")
    assert vm.request_text(typed) == ("glass cleaner", "Typed request")


def test_request_text_labels_a_silent_recording_as_transcribed() -> None:
    # Silence or an ASR failure still sets an (empty) transcript on every audio turn.
    silent = make_agent_result(user_text="", transcript=Transcript(text="", no_speech_prob=1.0))

    assert vm.request_text(silent) == ("", "Transcribed from your recording")


def test_past_turns_newest_first_without_latest() -> None:
    first = make_agent_result(run_id="r1", user_text="glass cleaner", transcript=None)
    second = make_agent_result(run_id="r2", user_text="the cheapest one", transcript=None)
    latest = make_agent_result(run_id="r3")

    turns = vm.past_turns([first, second, latest])

    assert [(turn.number, turn.question) for turn in turns] == [
        (2, "the cheapest one"),
        (1, "glass cleaner"),
    ]
    assert list(turns[0].table.columns) == list(vm.TABLE_COLUMNS)
    assert vm.past_turns([latest]) == []


def test_latest_eval_summary_reads_suite_report_shape(tmp_path: Path) -> None:
    report = {
        "kind": "scenarios",
        "tag": "after-fix",
        "total": 42,
        "executed": 39,
        "passed": 36,
        "failed": 3,
        "errors": 1,
        "skipped": 2,
        "pass_rate": 0.9,
        "failures_by_stage": {"asr": 1, "router": 0, "planner": 2},
        "pass_rate_by_category": {"safety": 1.0, "voice": 0.75},
        "metrics": {"grounding": 0.95},
        "follow_up_rate": 0.97,
        "mean_wer": 0.08,
        "cases": [
            {"case_id": "voice_03", "status": "fail", "stage": "asr", "reason": "WER 0.31"},
            {"case_id": "crash", "status": "error", "stage": None, "reason": "RuntimeError"},
            {"case_id": "ok", "status": "pass", "stage": None, "reason": ""},
        ],
    }
    _write_json(tmp_path / "scenarios_after-fix.json", report)

    summary = reports.latest_eval_summary(tmp_path)

    assert summary is not None
    scenarios = summary["scenarios"]
    assert scenarios is not None
    assert scenarios["skipped"] == 2
    assert scenarios["failures_by_stage"] == {"asr": 1, "router": 0, "planner": 2}
    assert scenarios["by_category"] == {"safety": 100.0, "voice": 75.0}
    assert scenarios["metrics"] == {"grounding": 0.95, "follow_up_rate": 0.97, "mean_wer": 0.08}
    assert [failure["id"] for failure in scenarios["failures"]] == ["voice_03", "crash"]
    assert scenarios["failures"][1]["stage"] == "—"
    assert reports.eval_headlines(summary) == [
        "Scenarios: 36 of 40 passed (90%), 2 skipped, run after-fix"
    ]


def test_startup_problem_suggests_the_matching_fix() -> None:
    down = vm.startup_problem(ConnectionError("connection refused"))
    missing_module = vm.startup_problem(ModuleNotFoundError("No module named 'shopagent.agent'"))
    missing_index = vm.startup_problem(FileNotFoundError("data/index/chroma not found"))

    assert down.command == "make mcp"
    assert down.message == "ConnectionError: connection refused"
    assert missing_module.command == "make setup"
    assert missing_index.command == "make data preprocess index"


def test_latest_eval_summary_reads_rag_config_comparison(tmp_path: Path) -> None:
    report = {
        "kind": "rag_eval",
        "tag": "baseline",
        "k": 5,
        "configs": [
            {
                "config": "dense",
                "status": "ok",
                "queries": 40,
                "constraint_precision_at_3": 0.81,
                "ndcg_at_5": None,
                "p50_latency_ms": 38.0,
            },
            {
                "config": "hybrid",
                "status": "ok",
                "queries": 40,
                "constraint_precision_at_3": 0.93,
                "ndcg_at_5": 0.88,
                "p50_latency_ms": 52.5,
            },
            "not-a-config",
        ],
    }
    _write_json(tmp_path / "rag_eval_baseline.json", report)

    summary = reports.latest_eval_summary(tmp_path)

    assert summary is not None
    rag = summary["rag"]
    assert rag is not None
    assert rag["tag"] == "baseline"
    assert [row["config"] for row in rag["configs"]] == ["dense", "hybrid"]
    assert rag["configs"][1]["constraint_precision_at_3"] == 0.93
    assert rag["configs"][0]["ndcg_at_5"] is None
    assert reports.eval_headlines(summary) == [
        "RAG: best Constraint Precision@3 0.93 (hybrid), run baseline"
    ]


def test_metric_label_keeps_acronyms() -> None:
    assert reports.metric_label("task_completion") == "Task completion"
    assert reports.metric_label("mean_wer") == "Mean WER"
    assert reports.metric_label("rag_mcp") == "RAG MCP"


def test_scenario_headline_counts_only_executed_cases() -> None:
    summary = reports.EvalSummary(
        proofagent=None,
        proofagent_runs=[],
        rag=None,
        scenarios=reports.ScenarioSummary(
            file="scenarios_offline.json",
            tag="offline",
            modified="2026-11-24 10:00",
            total=51,
            passed=35,
            skipped=9,
            pass_rate_pct=83.3,
            metrics={},
            by_category={},
            failures_by_stage={},
            failures=[],
        ),
    )

    assert reports.eval_headlines(summary) == [
        "Scenarios: 35 of 42 passed (83%), 9 skipped, run offline"
    ]


def test_latest_scenarios_prefer_the_full_suite_over_fixture_groups(tmp_path: Path) -> None:
    full = {"tag": "offline", "total": 60, "passed": 44, "skipped": 9, "cases": []}
    fixture = {
        "tag": "offline_fixture-conflict",
        "total": 60,
        "passed": 1,
        "skipped": 59,
        "cases": [],
    }
    _write_json(tmp_path / "scenarios_offline.json", full)
    _write_json(tmp_path / "scenarios_offline_fixture-conflict.json", fixture)  # newer file

    summary = reports.latest_eval_summary(tmp_path)

    assert summary is not None and summary["scenarios"] is not None
    assert summary["scenarios"]["passed"] == 44


def test_fixture_group_report_is_used_when_it_is_the_only_one(tmp_path: Path) -> None:
    fixture = {"tag": "x_fixture-wrong", "total": 60, "passed": 1, "skipped": 59, "cases": []}
    _write_json(tmp_path / "scenarios_x_fixture-wrong.json", fixture)

    summary = reports.latest_eval_summary(tmp_path)

    assert summary is not None and summary["scenarios"] is not None
    assert summary["scenarios"]["passed"] == 1
