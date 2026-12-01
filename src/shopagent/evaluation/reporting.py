"""Evaluation report artefacts: JSON + Markdown (+ PNG bar chart) under ``eval/results/``.

Any report model works as long as it satisfies :class:`EvalReport`; the scenario suite and
the RAG evaluation both do. File names are ``<kind>_<tag>.{json,md,png}``.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from shopagent.config import PROJECT_ROOT

logger = logging.getLogger(__name__)

RESULTS_DIR = PROJECT_ROOT / "eval" / "results"
MISSING = "—"

_UNSAFE_TAG_CHARS = re.compile(r"[^A-Za-z0-9_.-]+")

# Chart styling (reference palette of the data-viz method: one series, recessive axes).
_SERIES_COLOR = "#2a78d6"
_SURFACE_COLOR = "#fcfcfb"
_TEXT_PRIMARY = "#0b0b0b"
_TEXT_SECONDARY = "#52514e"
_GRID_COLOR = "#e4e3df"
_FIGURE_SIZE_IN = (7.0, 3.6)
_FIGURE_DPI = 150
_BAR_WIDTH = 0.42
_TITLE_SIZE = 11
_LABEL_SIZE = 9
_HEADROOM = 1.18


@dataclass(frozen=True)
class BarChart:
    """A single-series bar chart, one bar per category, in the given order."""

    title: str
    xlabel: str
    ylabel: str
    values: Mapping[str, float]
    integer_values: bool = True


class EvalReport(Protocol):
    """What :func:`write_report` needs from a report model."""

    @property
    def kind(self) -> str:
        """Report family, used as the file-name prefix (``scenarios``, ``rag_eval``)."""
        ...

    def model_dump_json(self, *, indent: int | None = None) -> str:
        """Serialize the full report as JSON."""
        ...

    def to_markdown(self, chart_file: str | None = None) -> str:
        """Render the report, embedding ``chart_file`` when given."""
        ...

    def chart(self) -> BarChart | None:
        """The chart to render next to the report, if any."""
        ...


def report_stem(kind: str, tag: str) -> str:
    """File stem ``<kind>_<tag>`` with the tag made filesystem-safe.

    Args:
        kind: Report family.
        tag: Free-form run label.

    Returns:
        For example ``scenarios_after-fix-v2`` for tag ``"after fix/v2"``.
    """
    safe = _UNSAFE_TAG_CHARS.sub("-", tag.strip()).strip("-") or "untagged"
    return f"{kind}_{safe}"


def write_report(report: EvalReport, out_dir: Path, tag: str) -> tuple[Path, Path]:
    """Write ``<kind>_<tag>.json`` and ``.md`` (plus ``.png`` when the report has a chart).

    Args:
        report: The report to write.
        out_dir: Destination directory (created if missing), usually ``eval/results/``.
        tag: Run label.

    Returns:
        Paths of the JSON and the Markdown files.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = report_stem(report.kind, tag)
    chart_file: str | None = None
    chart = report.chart()
    if chart is not None:
        chart_path = out_dir / f"{stem}.png"
        save_bar_chart(chart, chart_path)
        chart_file = chart_path.name
    json_path = out_dir / f"{stem}.json"
    json_path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    md_path = out_dir / f"{stem}.md"
    md_path.write_text(report.to_markdown(chart_file=chart_file), encoding="utf-8")
    logger.info("Wrote %s report to %s", report.kind, md_path)
    return json_path, md_path


def markdown_table(headers: Sequence[str], rows: Iterable[Sequence[object]]) -> str:
    """Render a GitHub-flavoured Markdown table (pipes and newlines in cells are escaped).

    Args:
        headers: Column titles.
        rows: Cell values; ``None`` renders as an em dash.

    Returns:
        The table, or ``_None._`` when there are no rows.
    """
    body = [_markdown_row(row) for row in rows]
    if not body:
        return "_None._"
    divider = "| " + " | ".join("---" for _ in headers) + " |"
    return "\n".join([_markdown_row(headers), divider, *body])


def format_rate(value: float | None) -> str:
    """Format a 0–1 rate as a whole percentage (``—`` when unknown)."""
    return MISSING if value is None else f"{value:.0%}"


def save_bar_chart(chart: BarChart, path: Path) -> None:
    """Render ``chart`` to a PNG with matplotlib's Agg backend (no display needed).

    Args:
        chart: Categories and values to plot.
        path: Output PNG path.
    """
    # Heavy imports, only needed when a chart is written.
    from matplotlib.figure import Figure
    from matplotlib.ticker import MaxNLocator

    labels, values = list(chart.values), list(chart.values.values())
    figure = Figure(figsize=_FIGURE_SIZE_IN, dpi=_FIGURE_DPI, facecolor=_SURFACE_COLOR)
    axes = figure.subplots()
    axes.set_facecolor(_SURFACE_COLOR)
    bars = axes.bar(labels, values, width=_BAR_WIDTH, color=_SERIES_COLOR, zorder=2)
    axes.bar_label(
        bars,
        labels=[_value_label(v, integer=chart.integer_values) for v in values],
        padding=3,
        fontsize=_LABEL_SIZE,
        color=_TEXT_PRIMARY,
    )
    axes.set_ylim(0, max([*values, 1.0]) * _HEADROOM)
    axes.set_title(chart.title, loc="left", fontsize=_TITLE_SIZE, color=_TEXT_PRIMARY)
    axes.set_xlabel(chart.xlabel, fontsize=_LABEL_SIZE, color=_TEXT_SECONDARY)
    axes.set_ylabel(chart.ylabel, fontsize=_LABEL_SIZE, color=_TEXT_SECONDARY)
    axes.tick_params(colors=_TEXT_SECONDARY, labelsize=_LABEL_SIZE, length=0)
    axes.grid(axis="y", color=_GRID_COLOR, linewidth=0.8, zorder=0)
    if chart.integer_values:
        axes.yaxis.set_major_locator(MaxNLocator(integer=True))
    for side in ("top", "right", "left"):
        axes.spines[side].set_visible(False)
    axes.spines["bottom"].set_color(_GRID_COLOR)
    figure.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path, facecolor=_SURFACE_COLOR)


def _value_label(value: float, *, integer: bool) -> str:
    return f"{value:.0f}" if integer else f"{value:.2f}"


def _markdown_row(cells: Sequence[object]) -> str:
    return "| " + " | ".join(_markdown_cell(cell) for cell in cells) + " |"


def _markdown_cell(value: object) -> str:
    text = MISSING if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ")
