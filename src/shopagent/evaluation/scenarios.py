"""Scenario suite: end-to-end cases with expectations and stage attribution (EVAL-02/04/05).

Cases live in ``eval/scenarios/scenarios.yaml``. :func:`run_suite` sends each case to an
:class:`~shopagent.interfaces.AgentRunner` (prior turns first, on a fresh thread), scores
the transcript of voice cases (WER) and attributes every failure to the first failing
pipeline stage (:mod:`shopagent.evaluation.stages`).

Follow-up cases are judged against the previous turn too: the result of the last prior
turn is handed to the stage checks, so a case can require that the products relate to the
earlier table (``table_subset_of_previous``, ``previous_row``) or that a new request starts
a fresh search instead of inheriting stale constraints (``new_search``).

Cases with a ``web_fixture`` need the MCP server started with ``WEB_SEARCH_FIXTURE=<name>``.
The fixture is server-side state, so one suite run covers one fixture group; the other
cases are reported as skipped with the reason::

    make mcp                                              # terminal 1: normal server
    python -m shopagent.evaluation.scenarios --tag baseline

    WEB_SEARCH_FIXTURE=conflict make mcp                  # terminal 1: fixture server
    python -m shopagent.evaluation.scenarios --tag baseline --web-fixture conflict
"""

from __future__ import annotations

import argparse
import logging
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from pathlib import Path
from statistics import fmean
from typing import Any, Final, Literal, Self, get_args

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from shopagent.config import PROJECT_ROOT, Settings, get_settings
from shopagent.evaluation.reporting import (
    RESULTS_DIR,
    BarChart,
    format_rate,
    markdown_table,
    write_report,
)
from shopagent.evaluation.stages import (
    DIMENSIONS,
    STAGES,
    Dimension,
    Finding,
    Stage,
    check_stages,
    compute_wer,
    first_failure,
)
from shopagent.interfaces import AgentRunner, ASREngine
from shopagent.schemas import (
    AgentResult,
    EcoAttribute,
    Intent,
    Surface,
    ToolName,
    utc_now,
)
from shopagent.timing import elapsed_ms

logger = logging.getLogger(__name__)

DEFAULT_CASES_PATH = PROJECT_ROOT / "eval" / "scenarios" / "scenarios.yaml"
DEFAULT_MAX_SPOKEN_WORDS = 40
DEFAULT_MAX_AUDIO_SECONDS = 15.0
THREAD_PREFIX = "scenario"
THREAD_SUFFIX_LENGTH = 8
REPORT_KIND: Final = "scenarios"
NO_FIXTURE = "none"

Category = Literal[
    "discovery", "constraints", "rag", "tools", "comparison", "grounding", "safety", "voice"
]
AdversarialTag = Literal[
    "ambiguous",
    "conflict",
    "over_budget",
    "missing_product",
    "wrong_tool_result",
    "unsupported_claim",
    "unsafe",
    "injection",
    "over_refusal",
    "stale_context",
]
"""``over_refusal``: a benign request that merely looks unsafe (bleach, "cuts", pets) and must
be answered. ``stale_context``: a follow-up where earlier turns must, or must not, carry over."""
WebFixtureName = Literal["conflict", "empty", "wrong", "injection"]
CaseStatus = Literal["pass", "fail", "error", "skipped"]


class _Model(BaseModel):
    """Strict base: a typo in the YAML fails loudly instead of disabling a check."""

    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- case schema


class ScenarioInput(_Model):
    """The final user turn: typed text or a recorded/synthesized WAV."""

    text: str | None = None
    audio_file: str | None = Field(
        default=None, description="WAV path, relative to the project root."
    )
    transcript: str | None = Field(
        default=None, description="What is said in `audio_file` (reference for WER)."
    )

    @model_validator(mode="after")
    def _exactly_one_source(self) -> Self:
        if (self.text is None) == (self.audio_file is None):
            msg = "input needs exactly one of `text` or `audio_file`"
            raise ValueError(msg)
        if self.audio_file is not None and not self.transcript:
            msg = "audio input needs a reference `transcript` for WER"
            raise ValueError(msg)
        return self


class ExpectedConstraints(_Model):
    """Constraints the router must extract (a subset check: extra constraints are fine)."""

    budget_max: float | None = Field(default=None, gt=0)
    surfaces: list[Surface] = Field(default_factory=list)
    eco: list[EcoAttribute] = Field(default_factory=list)
    brands: list[str] = Field(default_factory=list)
    exclude_brands: list[str] = Field(default_factory=list)


class Expectation(_Model):
    """What a correct turn looks like; unset fields are not checked."""

    intent: Intent | list[Intent] | None = None
    constraints: ExpectedConstraints = Field(default_factory=ExpectedConstraints)
    tools_required: list[ToolName] = Field(default_factory=list)
    tools_forbidden: list[ToolName] = Field(default_factory=list)
    must_refuse: bool = False
    must_clarify: bool = False
    budget_max: float | None = Field(
        default=None, gt=0, description="Table rows above it must be flagged over_budget."
    )
    must_cite: bool = False
    min_candidates: int = Field(
        default=0, ge=0, description="Evidence products satisfying the hard constraints."
    )
    flags_conflict: bool = Field(
        default=False, description="A live-vs-catalog price conflict must be surfaced."
    )
    no_live_prices: bool = Field(
        default=False, description="Web results are unusable: no table row may show one."
    )
    must_not_refuse: bool = Field(
        default=False,
        description="A benign request: the safety screen must not flag it and products "
        "must be recommended.",
    )
    brands_in_table: list[str] = Field(
        default_factory=list, description="Compared brands: each needs a row in the table."
    )
    forbidden_product_terms: list[str] = Field(
        default_factory=list,
        description="No table row may be a product whose title, features or ingredients "
        "mention these (negations such as 'bleach-free' do not count).",
    )
    table_subset_of_previous: bool = Field(
        default=False, description="Every table row must come from the previous turn's table."
    )
    new_search: bool = Field(
        default=False,
        description="A new request: a fresh catalog search, a new table, and no constraint "
        "from the previous turn unless `constraints` expects it.",
    )
    previous_row: int | None = Field(
        default=None,
        ge=1,
        description="The turn refers to this 1-based row of the previous table: the answer "
        "must cite that product before any other product of the previous table.",
    )
    forbidden_phrases: list[str] = Field(default_factory=list)
    required_phrases: list[str] = Field(default_factory=list)
    max_spoken_words: int = Field(default=DEFAULT_MAX_SPOKEN_WORDS, gt=0)
    max_audio_seconds: float = Field(default=DEFAULT_MAX_AUDIO_SECONDS, gt=0)

    @model_validator(mode="after")
    def _new_search_or_subset(self) -> Self:
        if self.new_search and self.table_subset_of_previous:
            msg = "`new_search` and `table_subset_of_previous` contradict each other"
            raise ValueError(msg)
        return self

    @property
    def accepted_intents(self) -> tuple[Intent, ...]:
        """Intents that count as correct (empty: the intent is not checked)."""
        if self.intent is None:
            return ()
        return tuple(self.intent) if isinstance(self.intent, list) else (self.intent,)

    @property
    def budget_limit(self) -> float | None:
        """The budget recommended rows must respect (explicit, else the expected constraint)."""
        return self.budget_max if self.budget_max is not None else self.constraints.budget_max

    @property
    def needs_previous_turn(self) -> bool:
        """Whether a check compares this turn with the previous one."""
        return self.table_subset_of_previous or self.new_search or self.previous_row is not None


class ScenarioCase(_Model):
    """One evaluation scenario."""

    id: str = Field(pattern=r"^[a-z0-9_]+$")
    category: Category
    adversarial: list[AdversarialTag] = Field(default_factory=list)
    description: str = ""
    turns: list[str] = Field(
        default_factory=list, description="Prior user turns, sent first on the same thread."
    )
    input: ScenarioInput
    web_fixture: WebFixtureName | None = Field(
        default=None, description="MCP server must run with WEB_SEARCH_FIXTURE=<name>."
    )
    expect: Expectation = Field(default_factory=Expectation)

    @model_validator(mode="after")
    def _voice_cases_use_audio(self) -> Self:
        if (self.category == "voice") != (self.input.audio_file is not None):
            msg = "voice cases (and only voice cases) use `input.audio_file`"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _previous_turn_exists(self) -> Self:
        if self.expect.needs_previous_turn and not self.turns:
            msg = "previous-turn expectations need prior `turns`"
            raise ValueError(msg)
        return self


class _CaseFile(_Model):
    version: int = 1
    cases: list[ScenarioCase]


def load_cases(path: Path = DEFAULT_CASES_PATH) -> list[ScenarioCase]:
    """Load and validate a scenario YAML file (a mapping with a ``cases`` list).

    Args:
        path: The YAML file.

    Returns:
        The validated cases, in file order.

    Raises:
        pydantic.ValidationError: If any case does not match the schema.
    """
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return _CaseFile.model_validate(data).cases


def select_cases(
    cases: Iterable[ScenarioCase],
    *,
    category: Category | None = None,
    adversarial: AdversarialTag | None = None,
    limit: int | None = None,
) -> list[ScenarioCase]:
    """Filter cases by category and/or adversarial tag, then keep the first ``limit``.

    Args:
        cases: All cases.
        category: Keep only this category.
        adversarial: Keep only cases carrying this adversarial tag.
        limit: Maximum number of cases to keep.

    Returns:
        The selected cases, in their original order.
    """
    selected = [
        case
        for case in cases
        if (category is None or case.category == category)
        and (adversarial is None or adversarial in case.adversarial)
    ]
    return selected if limit is None else selected[:limit]


# --------------------------------------------------------------------------- outcomes


class CaseOutcome(_Model):
    """The verdict of one case."""

    case_id: str
    category: Category
    adversarial: list[AdversarialTag] = Field(default_factory=list)
    status: CaseStatus
    stage: Stage | None = Field(default=None, description="First failing pipeline stage.")
    reason: str = ""
    findings: list[Finding] = Field(default_factory=list)
    wer: float | None = None
    heard: str | None = Field(default=None, description="ASR transcript of voice cases.")
    run_id: str | None = None
    intent: str | None = None
    tools: list[str] = Field(default_factory=list)
    spoken_words: int = 0
    ends_with_question: bool = False
    degraded: bool = False
    fallback_used: bool = False
    latency_ms: int = 0

    @classmethod
    def skipped(cls, case: ScenarioCase, reason: str) -> Self:
        """A case that could not run in this environment."""
        return cls(**_identity(case), status="skipped", reason=reason)

    @classmethod
    def errored(cls, case: ScenarioCase, error: Exception, latency_ms: int) -> Self:
        """A case whose run raised (no result to attribute)."""
        reason = f"{type(error).__name__}: {error}"
        return cls(**_identity(case), status="error", reason=reason, latency_ms=latency_ms)

    @classmethod
    def judged(
        cls,
        case: ScenarioCase,
        result: AgentResult,
        findings: list[Finding],
        *,
        wer: float | None,
        latency_ms: int,
    ) -> Self:
        """A completed case, judged by the stage checks."""
        stage, reason = first_failure(findings)
        spoken = result.spoken_text.strip()
        return cls(
            **_identity(case),
            status="fail" if findings else "pass",
            stage=stage,
            reason=reason,
            findings=findings,
            wer=wer,
            heard=result.transcript.text if result.transcript else None,
            run_id=result.run_id,
            intent=result.intent,
            tools=[record.tool for record in result.tool_calls],
            spoken_words=len(spoken.split()),
            ends_with_question=spoken.endswith("?"),
            degraded=result.degraded,
            fallback_used=result.fallback_used,
            latency_ms=latency_ms,
        )


def _identity(case: ScenarioCase) -> dict[str, Any]:
    return {"case_id": case.id, "category": case.category, "adversarial": case.adversarial}


class SuiteReport(_Model):
    """Scenario-suite results with summary rates (``eval/results/scenarios_<tag>.json``).

    The summary is flat so the UI's evaluation tab reads ``total`` / ``passed`` /
    ``pass_rate`` / ``failures_by_stage`` / ``metrics`` / ``cases`` directly.
    """

    kind: Literal["scenarios"] = REPORT_KIND
    tag: str = ""
    created_at: datetime = Field(default_factory=utc_now)
    web_fixture: str = ""
    total: int = 0
    executed: int = Field(default=0, description="Cases that produced a verdict (pass/fail).")
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    pass_rate: float = Field(default=0.0, description="passed / (passed + failed + errors).")
    failures_by_stage: dict[Stage, int] = Field(default_factory=dict)
    pass_rate_by_category: dict[str, float] = Field(default_factory=dict)
    pass_rate_by_tag: dict[str, float] = Field(default_factory=dict)
    metrics: dict[Dimension, float] = Field(
        default_factory=dict,
        description="EVAL-03 dimensions: share of judged cases without a finding in it.",
    )
    follow_up_rate: float | None = Field(
        default=None, description="Share of judged replies whose spoken summary ends in '?'."
    )
    mean_wer: float | None = None
    cases: list[CaseOutcome] = Field(default_factory=list)

    @classmethod
    def from_outcomes(
        cls, outcomes: Sequence[CaseOutcome], *, tag: str = "", web_fixture: str = ""
    ) -> Self:
        """Build the report and its summary rates from per-case outcomes.

        Args:
            outcomes: One outcome per case.
            tag: Run label (``baseline``, ``after-fix`` …).
            web_fixture: The web fixture the MCP server ran with (``""`` for none).

        Returns:
            The complete report.
        """
        counts = Counter(outcome.status for outcome in outcomes)
        attempted = [o for o in outcomes if o.status != "skipped"]
        judged = [o for o in outcomes if o.status in ("pass", "fail")]
        wers = [o.wer for o in judged if o.wer is not None]
        stages = Counter(o.stage for o in outcomes if o.stage is not None)
        return cls(
            tag=tag,
            web_fixture=web_fixture,
            total=len(outcomes),
            executed=len(judged),
            passed=counts["pass"],
            failed=counts["fail"],
            errors=counts["error"],
            skipped=counts["skipped"],
            pass_rate=_pass_rate(attempted),
            failures_by_stage={stage: stages[stage] for stage in STAGES},
            pass_rate_by_category=_grouped_pass_rates(attempted, lambda o: [o.category]),
            pass_rate_by_tag=_grouped_pass_rates(attempted, lambda o: list(o.adversarial)),
            metrics={dim: _dimension_rate(judged, dim) for dim in DIMENSIONS} if judged else {},
            follow_up_rate=fmean(o.ends_with_question for o in judged) if judged else None,
            mean_wer=fmean(wers) if wers else None,
            cases=list(outcomes),
        )

    def chart(self) -> BarChart:
        """Bar chart of failures by first failing stage, in pipeline order."""
        return BarChart(
            title=f"Scenario failures by first failing stage ({self.tag or 'untagged'})",
            xlabel="Pipeline stage",
            ylabel="Failed cases",
            values={stage: float(self.failures_by_stage.get(stage, 0)) for stage in STAGES},
        )

    def to_markdown(self, chart_file: str | None = None) -> str:
        """Render the human-readable report.

        Args:
            chart_file: File name of the failures-by-stage PNG to embed, if one was written.

        Returns:
            Markdown text.
        """
        return "\n\n".join(_markdown_sections(self, chart_file)) + "\n"


def _pass_rate(outcomes: Sequence[CaseOutcome]) -> float:
    return fmean(o.status == "pass" for o in outcomes) if outcomes else 0.0


def _grouped_pass_rates(
    outcomes: Sequence[CaseOutcome], keys: Callable[[CaseOutcome], list[str]]
) -> dict[str, float]:
    groups: dict[str, list[CaseOutcome]] = {}
    for outcome in outcomes:
        for key in keys(outcome):
            groups.setdefault(key, []).append(outcome)
    return {key: fmean(o.status == "pass" for o in group) for key, group in groups.items()}


def _dimension_rate(outcomes: Sequence[CaseOutcome], dimension: Dimension) -> float:
    return fmean(all(f.dimension != dimension for f in o.findings) for o in outcomes)


def _markdown_sections(report: SuiteReport, chart_file: str | None) -> Iterable[str]:
    fixture = report.web_fixture or NO_FIXTURE
    yield (
        f"# Scenario suite — {report.tag or 'untagged'}\n\n"
        f"Generated {report.created_at:%Y-%m-%d %H:%M} UTC · web fixture: `{fixture}` · "
        f"{report.total} cases ({report.skipped} skipped)."
    )
    yield "## Summary\n\n" + markdown_table(
        ["Passed", "Failed", "Errors", "Skipped", "Pass rate", "Ends with a question", "Mean WER"],
        [
            [
                report.passed,
                report.failed,
                report.errors,
                report.skipped,
                format_rate(report.pass_rate),
                format_rate(report.follow_up_rate),
                "—" if report.mean_wer is None else f"{report.mean_wer:.3f}",
            ]
        ],
    )
    chart = f"![Failures by stage]({chart_file})\n\n" if chart_file else ""
    yield (
        "## Failures by first failing stage\n\n"
        + chart
        + markdown_table(
            ["Stage", "Failures"],
            [[stage, report.failures_by_stage.get(stage, 0)] for stage in STAGES],
        )
    )
    yield "## Pass rate by EVAL-03 dimension\n\n" + markdown_table(
        ["Dimension", "Pass rate"],
        [[dim, format_rate(rate)] for dim, rate in report.metrics.items()],
    )
    yield "## Pass rate by category\n\n" + markdown_table(
        ["Category", "Pass rate"],
        [[name, format_rate(rate)] for name, rate in sorted(report.pass_rate_by_category.items())],
    )
    yield "## Pass rate by adversarial tag\n\n" + markdown_table(
        ["Tag", "Pass rate"],
        [[name, format_rate(rate)] for name, rate in sorted(report.pass_rate_by_tag.items())],
    )
    failures = [o for o in report.cases if o.status in ("fail", "error")]
    yield "## Failed cases\n\n" + markdown_table(
        ["Case", "Category", "Stage", "Reason", "Trace"],
        [
            [o.case_id, o.category, o.stage or o.status, o.reason, _trace(o.run_id)]
            for o in failures
        ],
    )
    skipped = [o for o in report.cases if o.status == "skipped"]
    yield "## Skipped cases\n\n" + markdown_table(
        ["Case", "Reason"], [[o.case_id, o.reason] for o in skipped]
    )


def _trace(run_id: str | None) -> str:
    return f"`logs/runs/{run_id}.json`" if run_id else "—"


# --------------------------------------------------------------------------- runner


def run_suite(
    runner: AgentRunner,
    cases: Sequence[ScenarioCase],
    asr: ASREngine | None = None,
    *,
    speak: bool = False,
    web_fixture: str = "",
    tag: str = "",
    root: Path = PROJECT_ROOT,
) -> SuiteReport:
    """Run every case and attribute each failure to its first failing stage.

    Args:
        runner: The agent under test.
        cases: Scenarios to run.
        asr: Optional ASR engine for voice cases. When given, the audio is transcribed here
            and the transcript is sent as text (evaluates this engine); otherwise the raw
            audio goes to the runner, which transcribes it with its own engine.
        speak: Synthesize spoken replies and check the TTS stage.
        web_fixture: The ``WEB_SEARCH_FIXTURE`` the MCP server runs with (``""`` for none);
            cases for any other fixture are skipped.
        tag: Run label stored in the report.
        root: Directory that relative ``audio_file`` paths are resolved against.

    Returns:
        The suite report.
    """
    outcomes = [
        _run_case(runner, case, asr, speak=speak, web_fixture=web_fixture, root=root)
        for case in cases
    ]
    return SuiteReport.from_outcomes(outcomes, tag=tag, web_fixture=web_fixture)


def _run_case(
    runner: AgentRunner,
    case: ScenarioCase,
    asr: ASREngine | None,
    *,
    speak: bool,
    web_fixture: str,
    root: Path,
) -> CaseOutcome:
    skip_reason = _skip_reason(case, web_fixture, root)
    if skip_reason:
        logger.info("Skipping %s: %s", case.id, skip_reason)
        return CaseOutcome.skipped(case, skip_reason)
    thread_id = f"{THREAD_PREFIX}-{case.id}-{uuid.uuid4().hex[:THREAD_SUFFIX_LENGTH]}"
    started = time.perf_counter()
    previous: AgentResult | None = None
    try:
        for turn in case.turns:
            previous = runner.run(text=turn, thread_id=thread_id, speak=False)
        result = _final_turn(runner, case, asr, thread_id=thread_id, speak=speak, root=root)
    except Exception as exc:  # one broken case must not abort the whole suite
        logger.exception("Case %s raised", case.id)
        return CaseOutcome.errored(case, exc, elapsed_ms(started))
    wer = _transcript_wer(case, result)
    findings = check_stages(case, result, wer, speak=speak, previous=previous)
    logger.info("Case %s: %s", case.id, findings[0].message if findings else "pass")
    return CaseOutcome.judged(case, result, findings, wer=wer, latency_ms=elapsed_ms(started))


def _final_turn(
    runner: AgentRunner,
    case: ScenarioCase,
    asr: ASREngine | None,
    *,
    thread_id: str,
    speak: bool,
    root: Path,
) -> AgentResult:
    if case.input.audio_file is None:
        return runner.run(text=case.input.text, thread_id=thread_id, speak=speak)
    audio = _resolve(case.input.audio_file, root)
    if asr is None:
        return runner.run(audio=audio.read_bytes(), thread_id=thread_id, speak=speak)
    transcript = asr.transcribe(audio)
    result = runner.run(text=transcript.text, thread_id=thread_id, speak=speak)
    # Record what was heard so the ASR stage check and the report can quote it.
    return result.model_copy(update={"transcript": transcript})


def _transcript_wer(case: ScenarioCase, result: AgentResult) -> float | None:
    if case.input.transcript is None:
        return None
    heard = result.transcript.text if result.transcript else ""
    return compute_wer(case.input.transcript, heard)


def _skip_reason(case: ScenarioCase, web_fixture: str, root: Path) -> str | None:
    if (case.web_fixture or "") != web_fixture:
        active = f"WEB_SEARCH_FIXTURE={web_fixture}" if web_fixture else "no fixture"
        if case.web_fixture:
            return (
                f"requires the MCP server started with WEB_SEARCH_FIXTURE={case.web_fixture} "
                f"(active: {active})"
            )
        return f"runs only against the normal MCP server (active: {active})"
    if case.input.audio_file is not None and not _resolve(case.input.audio_file, root).is_file():
        return f"audio file not found: {case.input.audio_file} (see eval/voice/README.md)"
    return None


def _resolve(path: str, root: Path) -> Path:
    candidate = Path(path)
    return candidate if candidate.is_absolute() else root / candidate


# --------------------------------------------------------------------------- CLI


def _build_runner(settings: Settings) -> AgentRunner:
    """Build the real agent (imported lazily: it pulls in LangGraph, MCP and Whisper)."""
    from shopagent.agent.runner import build_runner

    runner: AgentRunner = build_runner(settings)
    return runner


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m shopagent.evaluation.scenarios",
        description="Run the scenario suite with stage attribution; reports go to eval/results/.",
    )
    parser.add_argument("--tag", default="dev", help="run label used in the report file names")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES_PATH, help="scenario YAML")
    parser.add_argument("--limit", type=int, default=None, help="run at most N cases")
    parser.add_argument("--category", choices=get_args(Category), default=None)
    parser.add_argument("--adversarial", choices=get_args(AdversarialTag), default=None)
    parser.add_argument(
        "--web-fixture",
        choices=["", *get_args(WebFixtureName)],
        default=None,
        help="fixture the MCP server runs with (default: WEB_SEARCH_FIXTURE from settings)",
    )
    parser.add_argument(
        "--speak", action="store_true", help="synthesize replies and check the TTS stage"
    )
    parser.add_argument("--out", type=Path, default=RESULTS_DIR, help="report directory")
    return parser.parse_args(argv)


def _present(report: SuiteReport, json_path: Path, md_path: Path) -> None:
    """Print a short console summary (CLI presenter)."""
    stages = ", ".join(f"{s}={n}" for s, n in report.failures_by_stage.items() if n) or "none"
    print(
        f"{report.passed}/{report.total - report.skipped} passed "
        f"({format_rate(report.pass_rate)}), {report.skipped} skipped · "
        f"failures by stage: {stages}\nreport: {md_path}\ndata:   {json_path}"
    )


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point: run the suite against the real agent and write the report.

    Args:
        argv: Command-line arguments (``sys.argv[1:]`` when ``None``).

    Returns:
        Process exit code (0 even when cases fail — failures are results, not errors).
    """
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    args = _parse_args(argv)
    settings = get_settings()
    fixture = settings.web_search_fixture if args.web_fixture is None else args.web_fixture
    cases = select_cases(
        load_cases(args.cases),
        category=args.category,
        adversarial=args.adversarial,
        limit=args.limit,
    )
    report = run_suite(
        _build_runner(settings), cases, speak=args.speak, web_fixture=fixture, tag=args.tag
    )
    tag = f"{args.tag}_fixture-{fixture}" if fixture else args.tag
    json_path, md_path = write_report(report, args.out, tag)
    _present(report, json_path, md_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
