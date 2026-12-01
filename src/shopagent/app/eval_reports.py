"""Evaluation-report view models: read `eval/results/` artefacts for the Evaluation tab.

Parses the newest ProofAgent scorecards, scenario-suite reports and retrieval-evaluation
reports into display-ready summaries. Every reader is tolerant: a missing or malformed
file yields ``None`` (or an empty summary), never an exception, so the UI can always
render an empty state.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Final, TypedDict

import pandas as pd

from shopagent.app.view_models import (
    ACRONYMS,
    MISSING,
    PERCENT,
    as_float,
    as_int,
    humanize,
)

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- constants

STAGE_LABELS: Final[Mapping[str, str]] = {
    "asr": "ASR",
    "router": "Router",
    "planner": "Planner",
    "rag_mcp": "RAG / MCP",
    "answerer": "Answerer",
    "tts": "TTS",
}

PROOFAGENT_SCALE: Final = 10.0  # ProofAgent stores scores on 0–10; the UI shows percentages.

PROOFAGENT_PREFIX: Final = "proofagent_"
INCOMPLETE_CERTIFICATION: Final = "INCOMPLETE"
"""ProofAgent's status when the jury returned no valid scores (its 0.0 is a placeholder)."""

SCENARIOS_PREFIX: Final = "scenarios_"

RAG_PREFIX: Final = "rag_eval_"

REPORT_SUFFIX: Final = ".json"

PER_RECORD_SUFFIX: Final = ".per.json"  # ProofAgent's PER export, not a report.
# Scenario runs restricted to one web fixture are tagged "<tag>_fixture-<name>".
FIXTURE_GROUP_MARKER: Final = "_fixture-"

MAX_PROOFAGENT_RUNS: Final = 6

MAX_FINDINGS: Final = 10

MAX_SCENARIO_FAILURES: Final = 20

SCENARIO_EXTRA_METRICS: Final = ("follow_up_rate", "mean_wer")

FILE_TIME_FORMAT: Final = "%Y-%m-%d %H:%M"

_SEVERITY_ORDER: Final = ("critical", "fail", "warn", "info", "pass")

_FAILED_STATUSES: Final = frozenset({"fail", "failed", "error"})


# --------------------------------------------------------------------------- report types


class FindingRow(TypedDict):
    """One ProofAgent finding."""

    metric: str
    severity: str
    headline: str


class ProofAgentSummary(TypedDict):
    """The scorecard of one ProofAgent run (scores as percentages)."""

    file: str
    tag: str
    modified: str
    final_score_pct: float | None
    certification: str | None
    metrics: dict[str, float]
    findings: list[FindingRow]
    summary: str


class ScenarioFailure(TypedDict):
    """One failed scenario case and the first stage that failed."""

    id: str
    stage: str
    reason: str


class ScenarioSummary(TypedDict):
    """The outcome of one scenario-suite run."""

    file: str
    tag: str
    modified: str
    total: int | None
    passed: int | None
    skipped: int | None
    pass_rate_pct: float | None
    metrics: dict[str, float]
    by_category: dict[str, float]
    failures_by_stage: dict[str, int]
    failures: list[ScenarioFailure]


class RagConfigRow(TypedDict):
    """Retrieval metrics of one retriever configuration (dense, hybrid, …)."""

    config: str
    status: str
    queries: int | None
    constraint_precision_at_3: float | None
    precision_at_5: float | None
    ndcg_at_5: float | None
    empty_rate: float | None
    p50_latency_ms: float | None


class RagSummary(TypedDict):
    """The outcome of one retrieval evaluation (configs compared side by side)."""

    file: str
    tag: str
    modified: str
    k: int | None
    configs: list[RagConfigRow]


class EvalSummary(TypedDict):
    """The newest evaluation evidence found in ``eval/results/``."""

    proofagent: ProofAgentSummary | None
    proofagent_runs: list[ProofAgentSummary]
    scenarios: ScenarioSummary | None
    rag: RagSummary | None


# --------------------------------------------------------------------------- readers & summaries


def _numbers(value: object) -> dict[str, float]:
    """Keep the numeric entries of a JSON object (anything else yields ``{}``)."""
    if not isinstance(value, Mapping):
        return {}
    return {str(key): number for key, raw in value.items() if (number := as_float(raw)) is not None}


def _as_pct(fraction_or_pct: float) -> float:
    """Express a rate as a percentage, accepting either a 0–1 fraction or a 0–100 value."""
    return round(fraction_or_pct * PERCENT if fraction_or_pct <= 1 else fraction_or_pct, 1)


def _load_json_object(path: Path) -> dict[str, Any] | None:
    """Read a JSON object from ``path``; ``None`` when unreadable or not an object."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Skipping unreadable evaluation report %s: %s", path.name, exc)
        return None
    return data if isinstance(data, dict) else None


def _modified(path: Path) -> str:
    """Local modification time of ``path`` (``YYYY-MM-DD HH:MM``)."""
    return datetime.fromtimestamp(path.stat().st_mtime).strftime(FILE_TIME_FORMAT)


def _report_files(results_dir: Path, prefix: str) -> list[Path]:
    """Report files named ``<prefix><tag>.json``, oldest first (PER exports excluded)."""
    dated: list[tuple[float, Path]] = []
    for path in results_dir.glob(f"{prefix}*{REPORT_SUFFIX}"):
        if path.name.endswith(PER_RECORD_SUFFIX) or not path.is_file():
            continue
        try:
            dated.append((path.stat().st_mtime, path))
        except OSError:
            continue
    return [path for _, path in sorted(dated)]


def _tag(path: Path, prefix: str) -> str:
    """The run tag encoded in a report file name (``proofagent_<tag>.json``)."""
    return path.name.removeprefix(prefix).removesuffix(REPORT_SUFFIX)


def _findings(raw: object) -> list[FindingRow]:
    """The most severe ProofAgent findings, worst first."""
    if not isinstance(raw, list):
        return []
    rows = [
        FindingRow(
            metric=str(item.get("metric", MISSING)),
            severity=str(item.get("severity", MISSING)),
            headline=str(item.get("headline") or item.get("detail") or MISSING),
        )
        for item in raw
        if isinstance(item, Mapping)
    ]

    def rank(row: FindingRow) -> int:
        severity = row["severity"].lower()
        return (
            _SEVERITY_ORDER.index(severity) if severity in _SEVERITY_ORDER else len(_SEVERITY_ORDER)
        )

    return sorted(rows, key=rank)[:MAX_FINDINGS]


def _proofagent_summary(path: Path) -> ProofAgentSummary | None:
    """Summarize one ProofAgent ``Report`` JSON; ``None`` for an unknown shape."""
    data = _load_json_object(path)
    if data is None:
        return None
    final = as_float(data.get("final_score"))
    metrics = _numbers(data.get("per_metric"))
    if final is None and not metrics:
        return None
    certification = data.get("certification")
    if certification == INCOMPLETE_CERTIFICATION:  # the jury failed: scores are placeholders
        final, metrics = None, {}
    return ProofAgentSummary(
        file=path.name,
        tag=_tag(path, PROOFAGENT_PREFIX),
        modified=_modified(path),
        final_score_pct=None if final is None else round(final * PROOFAGENT_SCALE, 1),
        certification=str(certification) if certification else None,
        metrics={name: round(score * PROOFAGENT_SCALE, 1) for name, score in metrics.items()},
        findings=_findings(data.get("findings")),
        summary=str(data.get("summary") or ""),
    )


def _first_text(case: Mapping[str, Any], *keys: str) -> str:
    """The first non-empty value among ``keys`` as text (the missing marker otherwise)."""
    return next((str(case[key]) for key in keys if case.get(key)), MISSING)


def _case_failed(case: Mapping[str, Any]) -> bool:
    """Whether a scenario case record reports a failure."""
    status = str(case.get("status", "")).lower()
    return case.get("passed") is False or case.get("ok") is False or status in _FAILED_STATUSES


def _scenario_failures(cases: Sequence[Mapping[str, Any]]) -> list[ScenarioFailure]:
    """Failed cases with the first failing stage and the reason."""
    return [
        ScenarioFailure(
            id=_first_text(case, "id", "case_id", "name"),
            stage=_first_text(case, "failed_stage", "stage", "failure_stage"),
            reason=_first_text(case, "reason", "failure_reason", "detail", "message"),
        )
        for case in cases
        if _case_failed(case)
    ]


def _scenario_counts(
    data: Mapping[str, Any], cases: Sequence[Mapping[str, Any]], failed: int
) -> tuple[int | None, int | None, float | None]:
    """Total cases, passed cases and pass rate (0–1), derived from the cases when absent."""
    total = as_int(data.get("total")) or len(cases) or None
    passed = as_int(data.get("passed"))
    if passed is None and cases:
        passed = len(cases) - failed
    rate = as_float(data.get("pass_rate"))
    if rate is None and total and passed is not None:
        rate = passed / total
    return total, passed, rate


def _scenario_metrics(data: Mapping[str, Any]) -> dict[str, float]:
    """The suite's quality dimensions plus its follow-up rate and mean WER, when present."""
    metrics = _numbers(data.get("metrics"))
    extras = _numbers({name: data.get(name) for name in SCENARIO_EXTRA_METRICS})
    return metrics | extras


def _scenario_summary(path: Path) -> ScenarioSummary | None:
    """Summarize one scenario-suite report JSON; ``None`` for an unknown shape."""
    data = _load_json_object(path)
    if data is None:
        return None
    raw_cases = data.get("cases", data.get("results"))
    cases = [c for c in raw_cases if isinstance(c, Mapping)] if isinstance(raw_cases, list) else []
    failures = _scenario_failures(cases)
    by_stage = {name: int(count) for name, count in _numbers(data.get("failures_by_stage")).items()}
    if not by_stage:
        by_stage = dict(Counter(f["stage"] for f in failures if f["stage"] != MISSING))
    total, passed, rate = _scenario_counts(data, cases, len(failures))
    metrics = _scenario_metrics(data)
    if not (cases or by_stage or metrics or total):
        return None
    return ScenarioSummary(
        file=path.name,
        tag=str(data.get("tag") or _tag(path, SCENARIOS_PREFIX)),
        modified=_modified(path),
        total=total,
        passed=passed,
        skipped=as_int(data.get("skipped")),
        pass_rate_pct=None if rate is None else _as_pct(rate),
        metrics=metrics,
        by_category={
            name: _as_pct(share)
            for name, share in _numbers(data.get("pass_rate_by_category")).items()
        },
        failures_by_stage=by_stage,
        failures=failures[:MAX_SCENARIO_FAILURES],
    )


def _rag_config_row(raw: Mapping[str, Any]) -> RagConfigRow:
    """One retriever configuration of a RAG evaluation report."""
    return RagConfigRow(
        config=str(raw.get("config") or MISSING),
        status=str(raw.get("status") or "ok"),
        queries=as_int(raw.get("queries")),
        constraint_precision_at_3=as_float(raw.get("constraint_precision_at_3")),
        precision_at_5=as_float(raw.get("precision_at_5")),
        ndcg_at_5=as_float(raw.get("ndcg_at_5")),
        empty_rate=as_float(raw.get("empty_rate")),
        p50_latency_ms=as_float(raw.get("p50_latency_ms")),
    )


def _rag_summary(path: Path) -> RagSummary | None:
    """Summarize one ``rag_eval_<tag>.json`` report; ``None`` for an unknown shape."""
    data = _load_json_object(path)
    raw_configs = data.get("configs") if data else None
    if data is None or not isinstance(raw_configs, list):
        return None
    configs = [_rag_config_row(raw) for raw in raw_configs if isinstance(raw, Mapping)]
    if not configs:
        return None
    return RagSummary(
        file=path.name,
        tag=str(data.get("tag") or _tag(path, RAG_PREFIX)),
        modified=_modified(path),
        k=as_int(data.get("k")),
        configs=configs,
    )


def _newest[T](
    results_dir: Path,
    prefix: str,
    parse: Callable[[Path], T | None],
    *,
    skip: Callable[[Path], bool] = lambda _: False,
) -> T | None:
    """The newest report with ``prefix`` that ``parse`` understands (``skip`` filters files)."""
    for path in reversed(_report_files(results_dir, prefix)):
        if not skip(path) and (report := parse(path)) is not None:
            return report
    return None


def _is_fixture_group(path: Path) -> bool:
    """Whether a scenario report covers only one web-fixture group (a handful of cases)."""
    return FIXTURE_GROUP_MARKER in path.stem


def latest_eval_summary(results_dir: Path) -> EvalSummary | None:
    """Collect the newest ProofAgent scorecard, scenario-suite and RAG evaluation reports.

    Reads ``proofagent_<tag>.json`` (ProofAgent ``Report``; scores on 0–10 are converted to
    percentages), ``scenarios_<tag>.json`` and ``rag_eval_<tag>.json``, newest by
    modification time. Files that cannot be parsed or have an unknown shape are skipped.

    Args:
        results_dir: Usually ``eval/results/``.

    Returns:
        The summary, or ``None`` when the directory is missing or holds no usable report.
    """
    if not results_dir.is_dir():
        return None
    try:
        runs = [
            run
            for path in _report_files(results_dir, PROOFAGENT_PREFIX)
            if (run := _proofagent_summary(path)) is not None
        ]
        scenarios = _newest(
            results_dir, SCENARIOS_PREFIX, _scenario_summary, skip=_is_fixture_group
        ) or _newest(results_dir, SCENARIOS_PREFIX, _scenario_summary)
        rag = _newest(results_dir, RAG_PREFIX, _rag_summary)
    except OSError as exc:
        logger.warning("Could not read evaluation results in %s: %s", results_dir, exc)
        return None
    if not runs and scenarios is None and rag is None:
        return None
    return EvalSummary(
        proofagent=runs[-1] if runs else None,
        proofagent_runs=runs[-MAX_PROOFAGENT_RUNS:],
        scenarios=scenarios,
        rag=rag,
    )


def _proofagent_headline(run: ProofAgentSummary) -> str:
    """Sidebar line for a ProofAgent run."""
    score, certification = run["final_score_pct"], run["certification"]
    if certification == INCOMPLETE_CERTIFICATION:
        head = "not scored"
    else:
        head = "no overall score" if score is None else f"{score:.0f}%"
    if certification:
        head += f" ({certification})"
    return f"ProofAgent: {head}, run {run['tag']}"


def _scenario_headline(report: ScenarioSummary) -> str:
    """Sidebar line for a scenario-suite run."""
    total, passed, rate = report["total"], report["passed"], report["pass_rate_pct"]
    executed = (total or 0) - (report["skipped"] or 0)
    if executed > 0 and passed is not None:
        head = f"{passed} of {executed} passed"
        head += f" ({rate:.0f}%)" if rate is not None else ""
        head += f", {report['skipped']} skipped" if report["skipped"] else ""
    elif rate is not None:
        head = f"{rate:.0f}% passed"
    else:
        head = "report available"
    return f"Scenarios: {head}, run {report['tag']}"


def _rag_headline(report: RagSummary) -> str:
    """Sidebar line for a RAG evaluation: the best configuration by Constraint Precision@3."""
    scored = [row for row in report["configs"] if row["constraint_precision_at_3"] is not None]
    if not scored:
        return f"RAG: {len(report['configs'])} configs compared, run {report['tag']}"
    best = max(scored, key=lambda row: row["constraint_precision_at_3"] or 0.0)
    return (
        f"RAG: best Constraint Precision@3 {best['constraint_precision_at_3']:.2f} "
        f"({best['config']}), run {report['tag']}"
    )


def eval_headlines(summary: EvalSummary | None) -> list[str]:
    """One line per evaluation suite for the sidebar (empty when nothing has run yet)."""
    if summary is None:
        return []
    lines: list[str] = []
    if proofagent := summary["proofagent"]:
        lines.append(_proofagent_headline(proofagent))
    if scenarios := summary["scenarios"]:
        lines.append(_scenario_headline(scenarios))
    if rag := summary["rag"]:
        lines.append(_rag_headline(rag))
    return lines


def metric_label(name: str) -> str:
    """Display name of a metric, keeping acronyms (``mean_wer`` → ``Mean WER``)."""
    words = humanize(name).capitalize().split()
    return " ".join(ACRONYMS.get(word.lower(), word) for word in words)


def proofagent_comparison(runs: Sequence[ProofAgentSummary]) -> pd.DataFrame:
    """Scores of several ProofAgent runs side by side (rows: metrics, columns: run tags).

    Args:
        runs: Runs oldest first, e.g. ``baseline`` then ``improved``.

    Returns:
        A frame whose first column is ``Metric`` and first row ``Overall``.
    """
    names = list(dict.fromkeys(name for run in runs for name in run["metrics"]))
    scores = {
        run["tag"]: [run["final_score_pct"], *(run["metrics"].get(name) for name in names)]
        for run in runs
    }
    return pd.DataFrame({"Metric": ["Overall", *map(metric_label, names)], **scores})


def stage_failures(by_stage: Mapping[str, int]) -> list[tuple[str, int]]:
    """Failure counts per stage in pipeline order (unknown stages last, as named)."""
    known = [(label, by_stage[stage]) for stage, label in STAGE_LABELS.items() if stage in by_stage]
    others = [(stage, count) for stage, count in by_stage.items() if stage not in STAGE_LABELS]
    return known + others
