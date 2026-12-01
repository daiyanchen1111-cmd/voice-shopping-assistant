"""Retrieval evaluation (RAG quality): constraint precision, graded relevance and latency.

Compares retriever configurations on ``eval/rag/queries.yaml`` — 40 queries built from
subcategory × surface × eco × budget templates plus the assignment's example, each with
its hard constraints.

=======================  ===================================================================
Metric                   How it is computed
=======================  ===================================================================
Constraint Precision@3   share of the top-3 hits that satisfy every hard constraint
                         (deterministic; denominator = hits returned, so an honest short
                         list under strict filters is not penalized; no hits scores 0)
Precision@5 / nDCG@5     an LLM judge grades each top-5 hit 0–2, cached in
                         ``eval/results/cache/``; nDCG's ideal ranking is pooled over every
                         config's judged hits for the query (only when an LLM key is set)
p50 latency              median wall-clock time of ``Retriever.search``
=======================  ===================================================================

Configs: ``dense``, ``hybrid`` (dense + BM25 fused with RRF), ``hybrid+rerank`` and the
ablation ``hybrid (no filters)``, which sends the same text without metadata filters to show
what the filters contribute. A config the retriever cannot provide is reported as
``unsupported`` with the reason instead of failing the run.

CLI: ``python -m shopagent.evaluation.rag_eval --tag baseline``.
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import logging
import math
import re
import time
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from pathlib import Path
from statistics import fmean, median
from string import Template
from typing import Any, Final, Literal, Protocol

import yaml
from pydantic import BaseModel, ConfigDict, Field

from shopagent.config import PROJECT_ROOT, Settings, get_settings
from shopagent.evaluation.reporting import (
    MISSING,
    RESULTS_DIR,
    BarChart,
    format_rate,
    markdown_table,
    write_report,
)
from shopagent.interfaces import Retriever
from shopagent.schemas import EcoAttribute, ProductHit, SearchFilters, utc_now
from shopagent.timing import elapsed_ms

logger = logging.getLogger(__name__)

DEFAULT_QUERIES_PATH = PROJECT_ROOT / "eval" / "rag" / "queries.yaml"
DEFAULT_CACHE_PATH = RESULTS_DIR / "cache" / "rag_relevance.json"
REPORT_KIND: Final = "rag_eval"
DEFAULT_K = 5
CONSTRAINT_K = 3
GRADED_K = 5
RELEVANT_GRADE = 1
MAX_GRADE = 2
PRICE_TOLERANCE = 0.005
CACHE_KEY_DIGEST_CHARS = 16
WORST_QUERIES_SHOWN = 10
MAX_JUDGE_FEATURES = 3

#: "eco-friendly" is an umbrella term — any of these attributes satisfies it.
ECO_FRIENDLY_EQUIVALENTS: frozenset[EcoAttribute] = frozenset(
    {"eco_friendly", "natural", "plant_based", "biodegradable", "non_toxic", "organic"}
)

RetrieverKind = Literal["dense", "hybrid", "hybrid+rerank"]
ConfigStatus = Literal["ok", "unsupported", "error"]

JUDGE_PROMPT = Template(
    """You grade search results for a household-cleaning shopping assistant.

Shopper request: $request
Hard constraints: $constraints

Product:
$product

Grade how well this product answers the request, ignoring price and brand constraints
(they are checked separately):
- 2 = clearly the kind of product requested, suitable for the surface/use;
- 1 = related but only a partial fit (wrong form, generic, or unclear suitability);
- 0 = not what the shopper asked for.
Return the grade and a one-sentence reason."""
)


class UnsupportedRetrieverError(RuntimeError):
    """The retriever implementation cannot provide the requested configuration."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- query set


class QuerySpec(_Model):
    """One evaluation query and the hard constraints every hit must satisfy."""

    id: str = Field(pattern=r"^[a-z0-9_]+$")
    query: str = Field(description="Search text the planner sends (no prices or exclusions).")
    request: str = Field(default="", description="The shopper's full request.")
    template: str = ""
    constraints: SearchFilters = Field(default_factory=SearchFilters)


class _QueryFile(_Model):
    version: int = 1
    templates: dict[str, str] = Field(default_factory=dict)
    queries: list[QuerySpec]


def load_queries(path: Path = DEFAULT_QUERIES_PATH) -> list[QuerySpec]:
    """Load and validate the RAG query set.

    Args:
        path: YAML file with a ``queries`` list.

    Returns:
        The validated queries in file order.
    """
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return _QueryFile.model_validate(data).queries


# --------------------------------------------------------------------------- metrics


def mentions_brand(brand: str | None, title: str, name: str) -> bool:
    """Whether ``name`` appears as a whole word in a product's brand or title.

    Args:
        brand: The product's brand field (may be missing).
        title: The product title.
        name: Brand name to look for (case-insensitive).

    Returns:
        ``True`` when the brand is mentioned.
    """
    needle = name.strip()
    if not needle:
        return False
    pattern = re.compile(rf"(?<!\w){re.escape(needle)}(?!\w)", re.IGNORECASE)
    return any(pattern.search(text) for text in (brand or "", title))


def satisfies_constraints(product: ProductHit, filters: SearchFilters) -> bool:
    """Whether a product satisfies every hard constraint in ``filters``.

    Args:
        product: A retrieved product.
        filters: Hard constraints (unset fields are ignored).

    Returns:
        ``True`` when no constraint is violated.
    """
    price_ok = (
        filters.price_max is None or product.price <= filters.price_max + PRICE_TOLERANCE
    ) and (filters.price_min is None or product.price >= filters.price_min - PRICE_TOLERANCE)
    rating_ok = filters.rating_min is None or product.rating >= filters.rating_min
    brand_ok = not filters.brands or any(
        mentions_brand(product.brand, product.title, name) for name in filters.brands
    )
    excluded = any(
        mentions_brand(product.brand, product.title, name) for name in filters.exclude_brands
    )
    return (
        price_ok
        and rating_ok
        and brand_ok
        and not excluded
        and _same(filters.subcategory, product.subcategory)
        and (filters.surface is None or filters.surface in product.surfaces)
        and all(_has_eco(product, attribute) for attribute in filters.eco)
        and _same(filters.item_form, product.item_form)
    )


def constraint_precision_at_k(
    hits: Sequence[ProductHit], query: QuerySpec, k: int = CONSTRAINT_K
) -> float:
    """Share of the top-``k`` hits that satisfy every hard constraint of ``query``.

    Args:
        hits: Ranked retrieval results.
        query: The query and its hard constraints.
        k: Cut-off.

    Returns:
        Satisfying hits / hits considered (``0.0`` when nothing was returned).
    """
    top = hits[:k]
    if not top:
        return 0.0
    return fmean(satisfies_constraints(hit, query.constraints) for hit in top)


def ndcg_at_k(
    relevances: Sequence[int], k: int = GRADED_K, ideal: Sequence[int] | None = None
) -> float:
    """Normalized discounted cumulative gain with linear gains.

    Args:
        relevances: Graded relevance of the ranked hits (0–2), best rank first.
        k: Cut-off.
        ideal: Grades of every judged document for the query (pooled across configs);
            defaults to ``relevances`` itself, which only rewards ordering.

    Returns:
        ``DCG@k / IDCG@k`` in [0, 1]; ``0.0`` when nothing relevant exists.
    """
    ideal_gains = sorted(relevances if ideal is None else ideal, reverse=True)[:k]
    idcg = _dcg(ideal_gains)
    return _dcg(list(relevances)[:k]) / idcg if idcg > 0 else 0.0


def precision_at_k(relevances: Sequence[int], k: int = GRADED_K) -> float:
    """Share of the ``k`` ranks holding a relevant hit (grade ≥ 1); missing ranks count as 0.

    Args:
        relevances: Graded relevance of the ranked hits.
        k: Cut-off.

    Returns:
        Relevant hits in the top ``k`` divided by ``k``.
    """
    return sum(grade >= RELEVANT_GRADE for grade in relevances[:k]) / k


def _dcg(gains: Sequence[int]) -> float:
    return sum(gain / math.log2(rank + 2) for rank, gain in enumerate(gains))


def _same(wanted: str | None, actual: str | None) -> bool:
    return wanted is None or (actual or "").casefold() == wanted.casefold()


def _has_eco(product: ProductHit, attribute: EcoAttribute) -> bool:
    if attribute == "eco_friendly":
        return bool(ECO_FRIENDLY_EQUIVALENTS.intersection(product.eco_attributes))
    return attribute in product.eco_attributes


# --------------------------------------------------------------------------- relevance judge


class RelevanceJudge(Protocol):
    """Grades how relevant a product is to a query (0 = irrelevant … 2 = clearly relevant)."""

    def grade(self, query: QuerySpec, product: ProductHit) -> int:
        """Return the 0–2 relevance grade of ``product`` for ``query``."""
        ...


class RelevanceGrade(BaseModel):
    """Structured output of the LLM relevance judge."""

    grade: int = Field(ge=0, le=MAX_GRADE)
    reason: str = ""


class LLMRelevanceJudge:
    """Relevance judge backed by the configured chat model (``critic`` role)."""

    def __init__(self, settings: Settings) -> None:
        from shopagent.llm import build_chat_model  # pulls in LangChain; only for judged runs

        self._model = build_chat_model(settings, "critic").with_structured_output(RelevanceGrade)

    def grade(self, query: QuerySpec, product: ProductHit) -> int:
        """Ask the model for a 0–2 grade."""
        prompt = JUDGE_PROMPT.substitute(
            request=query.request or query.query,
            constraints=query.constraints.model_dump_json(exclude_defaults=True),
            product=_judge_view(product),
        )
        output = self._model.invoke(prompt)
        return RelevanceGrade.model_validate(output).grade


def _judge_view(product: ProductHit) -> str:
    facts = {
        "title": product.title,
        "brand": product.brand,
        "subcategory": product.subcategory,
        "item_form": product.item_form,
        "surfaces": product.surfaces,
        "eco_attributes": product.eco_attributes,
        "features": product.features[:MAX_JUDGE_FEATURES],
    }
    return json.dumps(facts, ensure_ascii=False, indent=2)


class CachedJudge:
    """Wraps a judge with a JSON cache so every (query, product) pair is graded once."""

    def __init__(self, inner: RelevanceJudge, path: Path = DEFAULT_CACHE_PATH) -> None:
        self._inner = inner
        self._path = path
        self._grades: dict[str, int] = (
            json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        )

    def grade(self, query: QuerySpec, product: ProductHit) -> int:
        """Return the cached grade, asking the wrapped judge (and persisting) on a miss."""
        key = _cache_key(query, product)
        if key not in self._grades:
            self._grades[key] = self._inner.grade(query, product)
            self._save()
        return self._grades[key]

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(self._grades, indent=1, sort_keys=True), encoding="utf-8")


def _cache_key(query: QuerySpec, product: ProductHit) -> str:
    material = f"{query.query}|{query.constraints.model_dump_json()}"
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()[:CACHE_KEY_DIGEST_CHARS]
    return f"{product.doc_id}|{digest}"


# --------------------------------------------------------------------------- report models


class RagConfig(_Model):
    """One retriever configuration under comparison."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    retriever: RetrieverKind
    use_filters: bool = True


DEFAULT_CONFIGS: tuple[RagConfig, ...] = (
    RagConfig(name="dense", retriever="dense"),
    RagConfig(name="hybrid", retriever="hybrid"),
    RagConfig(name="hybrid+rerank", retriever="hybrid+rerank"),
    RagConfig(name="hybrid (no filters)", retriever="hybrid", use_filters=False),
)


class QueryRun(_Model):
    """Metrics of one query under one config."""

    config: str
    query_id: str
    doc_ids: list[str]
    n_hits: int
    latency_ms: float
    constraint_precision: float
    grades: list[int] | None = None
    ndcg: float | None = None
    precision_at_5: float | None = None


class ConfigSummary(_Model):
    """Aggregate metrics of one config."""

    config: str
    retriever: RetrieverKind
    use_filters: bool
    status: ConfigStatus = "ok"
    message: str = ""
    queries: int = 0
    constraint_precision_at_3: float | None = None
    empty_rate: float | None = None
    p50_latency_ms: float | None = None
    ndcg_at_5: float | None = None
    precision_at_5: float | None = None


class RagEvalReport(_Model):
    """Config comparison written to ``eval/results/rag_eval_<tag>.json``."""

    kind: Literal["rag_eval"] = REPORT_KIND
    tag: str = ""
    created_at: datetime = Field(default_factory=utc_now)
    k: int = DEFAULT_K
    judged: bool = False
    configs: list[ConfigSummary] = Field(default_factory=list)
    runs: list[QueryRun] = Field(default_factory=list)

    def chart(self) -> BarChart | None:
        """Constraint Precision@3 per config (configs that ran only)."""
        values = {
            summary.config: summary.constraint_precision_at_3
            for summary in self.configs
            if summary.constraint_precision_at_3 is not None
        }
        if not values:
            return None
        return BarChart(
            title=f"Constraint Precision@3 by retriever config ({self.tag or 'untagged'})",
            xlabel="Retriever config",
            ylabel="Constraint Precision@3",
            values={name: float(value) for name, value in values.items()},
            integer_values=False,
        )

    def to_markdown(self, chart_file: str | None = None) -> str:
        """Render the comparison table, the worst queries and the method notes.

        Args:
            chart_file: File name of the chart PNG to embed, if one was written.

        Returns:
            Markdown text.
        """
        return "\n\n".join(_rag_markdown_sections(self, chart_file)) + "\n"


def _rag_markdown_sections(report: RagEvalReport, chart_file: str | None) -> Iterable[str]:
    judge_note = "judged 0–2 per hit (cached)" if report.judged else "not judged (no LLM judge)"
    yield (
        f"# RAG evaluation — {report.tag or 'untagged'}\n\n"
        f"Generated {report.created_at:%Y-%m-%d %H:%M} UTC · k={report.k} · "
        f"graded relevance: {judge_note}."
    )
    yield "## Configs\n\n" + markdown_table(
        ["Config", "Status", "Constraint P@3", "Empty results", "nDCG@5", "P@5", "p50 ms"],
        [
            [
                s.config,
                s.status if not s.message else f"{s.status}: {s.message}",
                _decimal(s.constraint_precision_at_3),
                format_rate(s.empty_rate),
                _decimal(s.ndcg_at_5),
                _decimal(s.precision_at_5),
                _decimal(s.p50_latency_ms, digits=1),
            ]
            for s in report.configs
        ],
    )
    if chart_file:
        yield f"![Constraint Precision@3 by config]({chart_file})"
    worst = sorted(
        (run for run in report.runs if run.constraint_precision < 1.0),
        key=lambda run: (run.constraint_precision, run.config, run.query_id),
    )[:WORST_QUERIES_SHOWN]
    yield "## Lowest constraint precision\n\n" + markdown_table(
        ["Config", "Query", "Constraint P@3", "Hits"],
        [[r.config, r.query_id, _decimal(r.constraint_precision), r.n_hits] for r in worst],
    )


def _decimal(value: float | None, digits: int = 3) -> str:
    return MISSING if value is None else f"{value:.{digits}f}"


# --------------------------------------------------------------------------- runner

RetrieverFactory = Callable[[RetrieverKind], Retriever]


def run_rag_eval(
    retriever_factory: RetrieverFactory,
    configs: Sequence[RagConfig] = DEFAULT_CONFIGS,
    queries: Sequence[QuerySpec] = (),
    judge: RelevanceJudge | None = None,
    *,
    k: int = DEFAULT_K,
    tag: str = "",
) -> RagEvalReport:
    """Run every query under every config and summarize the metrics.

    Args:
        retriever_factory: Builds the retriever for a kind; raises
            :class:`UnsupportedRetrieverError` for kinds it cannot provide.
        configs: Configurations to compare.
        queries: The query set.
        judge: Optional relevance judge for Precision@5 / nDCG@5.
        k: Number of hits requested per query.
        tag: Run label stored in the report.

    Returns:
        The comparison report.
    """
    retrievers: dict[RetrieverKind, Retriever | str] = {}
    runs_by_config: dict[str, list[QueryRun]] = {}
    failures: dict[str, tuple[ConfigStatus, str]] = {}
    for config in configs:
        retriever = _retriever_for(retriever_factory, config.retriever, retrievers)
        if isinstance(retriever, str):
            failures[config.name] = ("unsupported", retriever)
            continue
        try:
            runs_by_config[config.name] = [
                _run_query(retriever, config, query, judge, k) for query in queries
            ]
        except Exception as exc:  # report the broken config, keep evaluating the others
            logger.exception("RAG config %s failed", config.name)
            failures[config.name] = ("error", f"{type(exc).__name__}: {exc}")
    _score_graded_runs(runs_by_config)
    summaries = [
        _summarize(config, runs_by_config.get(config.name, []), failures.get(config.name))
        for config in configs
    ]
    runs = [run for config_runs in runs_by_config.values() for run in config_runs]
    return RagEvalReport(tag=tag, k=k, judged=judge is not None, configs=summaries, runs=runs)


def _retriever_for(
    factory: RetrieverFactory,
    kind: RetrieverKind,
    built: dict[RetrieverKind, Retriever | str],
) -> Retriever | str:
    """Build (once per kind) the retriever, or return why it is unsupported."""
    if kind not in built:
        try:
            built[kind] = factory(kind)
        except UnsupportedRetrieverError as exc:
            logger.warning("Retriever %s unsupported: %s", kind, exc)
            built[kind] = str(exc)
    return built[kind]


def _run_query(
    retriever: Retriever,
    config: RagConfig,
    query: QuerySpec,
    judge: RelevanceJudge | None,
    k: int,
) -> QueryRun:
    filters = query.constraints if config.use_filters else SearchFilters()
    started = time.perf_counter()
    hits = retriever.search(query.query, filters, k).results
    latency_ms = elapsed_ms(started)
    grades = [judge.grade(query, hit) for hit in hits[:GRADED_K]] if judge else None
    return QueryRun(
        config=config.name,
        query_id=query.id,
        doc_ids=[hit.doc_id for hit in hits],
        n_hits=len(hits),
        latency_ms=latency_ms,
        constraint_precision=constraint_precision_at_k(hits, query),
        grades=grades,
        precision_at_5=None if grades is None else precision_at_k(grades),
    )


def _score_graded_runs(runs_by_config: dict[str, list[QueryRun]]) -> None:
    """Fill nDCG@5 using, per query, the pool of every config's judged documents."""
    pools: dict[str, dict[str, int]] = {}
    for run in (run for runs in runs_by_config.values() for run in runs):
        if run.grades is not None:
            pool = pools.setdefault(run.query_id, {})
            pool.update(zip(run.doc_ids, run.grades, strict=False))
    for runs in runs_by_config.values():
        for run in runs:
            if run.grades is not None:
                run.ndcg = ndcg_at_k(run.grades, ideal=list(pools[run.query_id].values()))


def _summarize(
    config: RagConfig, runs: Sequence[QueryRun], failure: tuple[ConfigStatus, str] | None
) -> ConfigSummary:
    base = ConfigSummary(
        config=config.name, retriever=config.retriever, use_filters=config.use_filters
    )
    if failure is not None:
        status, message = failure
        return base.model_copy(update={"status": status, "message": message})
    if not runs:
        return base
    ndcgs = [run.ndcg for run in runs if run.ndcg is not None]
    precisions = [run.precision_at_5 for run in runs if run.precision_at_5 is not None]
    return base.model_copy(
        update={
            "queries": len(runs),
            "constraint_precision_at_3": fmean(run.constraint_precision for run in runs),
            "empty_rate": fmean(run.n_hits == 0 for run in runs),
            "p50_latency_ms": median(run.latency_ms for run in runs),
            "ndcg_at_5": fmean(ndcgs) if ndcgs else None,
            "precision_at_5": fmean(precisions) if precisions else None,
        }
    )


# --------------------------------------------------------------------------- real retriever

#: Keyword switches a ``HybridRetriever.from_settings`` may offer for dense-only search.
_DENSE_SWITCHES: tuple[tuple[str, Any], ...] = (
    ("mode", "dense"),
    ("dense_only", True),
    ("use_bm25", False),
)


class HybridRetrieverFactory:
    """Builds the project's ``HybridRetriever`` in each configuration (imported lazily)."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def __call__(self, kind: RetrieverKind) -> Retriever:
        """Return the retriever for ``kind``.

        Raises:
            UnsupportedRetrieverError: If the implementation has no switch for ``kind``.
        """
        from shopagent.retrieval.hybrid import HybridRetriever  # loads models and the index

        settings = self._settings.model_copy(update={"use_reranker": kind == "hybrid+rerank"})
        if kind != "dense":
            retriever: Retriever = HybridRetriever.from_settings(settings)
            return retriever
        parameters = inspect.signature(HybridRetriever.from_settings).parameters
        for name, value in _DENSE_SWITCHES:
            if name in parameters:
                dense: Retriever = HybridRetriever.from_settings(settings, **{name: value})
                return dense
        switches = ", ".join(f"{name}=" for name, _ in _DENSE_SWITCHES)
        msg = f"HybridRetriever.from_settings has no dense-only switch (looked for {switches})"
        raise UnsupportedRetrieverError(msg)


# --------------------------------------------------------------------------- CLI


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m shopagent.evaluation.rag_eval",
        description="Compare retriever configs on eval/rag/queries.yaml (reports: eval/results/).",
    )
    parser.add_argument("--tag", default="dev", help="run label used in the report file names")
    parser.add_argument("--queries", type=Path, default=DEFAULT_QUERIES_PATH)
    parser.add_argument(
        "--configs",
        default=",".join(config.name for config in DEFAULT_CONFIGS),
        help="comma-separated config names (default: all)",
    )
    parser.add_argument("--k", type=int, default=DEFAULT_K, help="hits per query")
    parser.add_argument("--no-judge", action="store_true", help="skip the LLM relevance judge")
    parser.add_argument("--out", type=Path, default=RESULTS_DIR, help="report directory")
    return parser.parse_args(argv)


def _selected_configs(names: str) -> list[RagConfig]:
    known = {config.name: config for config in DEFAULT_CONFIGS}
    wanted = [name.strip() for name in names.split(",") if name.strip()]
    unknown = [name for name in wanted if name not in known]
    if unknown:
        msg = f"unknown config(s) {unknown}; choose from {sorted(known)}"
        raise SystemExit(msg)
    return [known[name] for name in wanted]


def _present(report: RagEvalReport, json_path: Path, md_path: Path) -> None:
    """Print one line per config (CLI presenter)."""
    for summary in report.configs:
        print(
            f"{summary.config:<22} {summary.status:<12} "
            f"P@3={_decimal(summary.constraint_precision_at_3)} "
            f"nDCG@5={_decimal(summary.ndcg_at_5)} p50={_decimal(summary.p50_latency_ms, 0)} ms"
        )
    print(f"report: {md_path}\ndata:   {json_path}")


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point: evaluate the real index and write the report.

    Args:
        argv: Command-line arguments (``sys.argv[1:]`` when ``None``).

    Returns:
        Process exit code.
    """
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    args = _parse_args(argv)
    settings = get_settings()
    use_judge = settings.has_llm_credentials and not args.no_judge
    judge = CachedJudge(LLMRelevanceJudge(settings)) if use_judge else None
    if judge is None:
        logger.info("No LLM judge: reporting deterministic metrics only")
    report = run_rag_eval(
        HybridRetrieverFactory(settings),
        _selected_configs(args.configs),
        load_queries(args.queries),
        judge,
        k=args.k,
        tag=args.tag,
    )
    json_path, md_path = write_report(report, args.out, args.tag)
    _present(report, json_path, md_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
