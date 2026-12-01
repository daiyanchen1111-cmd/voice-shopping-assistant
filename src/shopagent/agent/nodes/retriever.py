"""``retriever`` node: execute the plan over MCP — the agentic RAG loop (ORCH-08, ORCH-09).

Catalog and web calls run concurrently through the toolbox. The hits of several catalog
calls (one per compared brand) are merged round-robin, so every compared brand reaches
the evidence. A relaxation round adds its hits after the stricter round's. When too few
in-budget candidates are found and the loop cannot relax any further, one extra catalog
search without price filters collects clearly-labelled over-budget alternatives: the
budget is never relaxed silently.

Follow-ups use the products shown last according to the router's ``followup`` mode: a
back-reference is answered from them alone (the referenced ones first); a refinement
keeps those that still match the new filters, after the new hits. Tool failures never
raise; they are recorded and the answer degrades to "catalog unavailable" or "live
prices could not be checked".
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Final

from pydantic import ValidationError

from shopagent.agent import guarding, policy
from shopagent.agent.critic_rules import within_budget
from shopagent.agent.deps import AgentDeps
from shopagent.agent.state import AgentState, Node
from shopagent.agent.trace import Step, traced
from shopagent.errors import ToolUnavailableError
from shopagent.interfaces import Toolbox
from shopagent.schemas import (
    RAG_TOOL,
    Constraints,
    Evidence,
    GuardCheck,
    PlannedCall,
    ProductHit,
    RagSearchResult,
    SortBy,
    Surface,
    ToolCallRecord,
    ToolStatus,
    WebHit,
    WebSearchResult,
)

logger = logging.getLogger(__name__)
FAILED_STATUSES: frozenset[ToolStatus] = frozenset({"error", "timeout"})
# What a toolbox may raise instead of returning error records (a stopped server, a closed
# event loop, a timeout outside the tool): each becomes a failed record, never a crash.
TOOLBOX_FAILURES: Final = (ToolUnavailableError, RuntimeError, OSError)


@dataclass(slots=True)
class _Batch:
    """Parsed outcome of one batch of tool calls."""

    catalog_results: list[list[ProductHit]] = field(default_factory=list)
    web: list[WebHit] = field(default_factory=list)
    records: list[ToolCallRecord] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    catalog_failures: list[str] = field(default_factory=list)
    catalog_calls: int = 0
    live_status: ToolStatus | None = None
    guard_checks: list[GuardCheck] = field(default_factory=list)

    @property
    def catalog_error(self) -> str | None:
        """Why the catalog is unavailable (every catalog call failed), else ``None``."""
        failed = self.catalog_calls > 0 and len(self.catalog_failures) == self.catalog_calls
        return "; ".join(self.catalog_failures) if failed else None

    @property
    def compares(self) -> bool:
        """Whether several catalog calls answered (one per compared brand or product)."""
        return len(self.catalog_results) > 1

    def ranked_products(self, surfaces: Sequence[Surface], sort_by: SortBy) -> list[ProductHit]:
        """Every catalog call's hits, each ranked by preference, merged round-robin.

        Ranking each call before interleaving keeps every compared brand near the top even
        when the user sorts ("which one is cheaper?").
        """
        return policy.interleave(
            policy.rank_products(policy.prefer_title_matches(hits, surfaces), sort_by)
            for hits in self.catalog_results
        )


@traced(Node.RETRIEVER)
def retriever_node(state: AgentState, deps: AgentDeps) -> Step:
    """Run the planned tool calls and assemble this round's evidence."""
    settings = deps.settings
    plan, constraints = state["plan"], state["constraints"]
    used = len(state.get("tool_calls", []))
    batch = _execute(deps, plan.calls[: max(settings.max_tool_calls - used, 0)])
    rounds = state.get("retrieval_rounds", 0) + 1
    if state.get("followup") == "reference":
        products, over_budget = _from_shown_products(state)
    else:
        products = _candidates(batch, state)
        if not batch.compares:
            products = policy.rank_products(products, constraints.sort_by)
        over_budget = _alternatives_when_exhausted(deps, state, batch, products, rounds)
    web = batch.web if batch.live_status is not None else state.get("evidence", Evidence()).web
    update: AgentState = {
        "evidence": Evidence(products=products, over_budget=over_budget, web=web),
        "retrieval_rounds": rounds,
        "tool_calls": batch.records,
        "catalog_error": batch.catalog_error,
        "errors": batch.errors,
        "guard_checks": batch.guard_checks,
    }
    if batch.live_status is not None:
        update["live_status"] = batch.live_status
    return Step(
        update=update,
        summary=(
            f"round {rounds}: {len(products)} products, {len(over_budget)} over budget, "
            f"{len(web)} web results"
            + (f" (web: {batch.live_status})" if batch.live_status else "")
            + (f" · {guarding.verdict_summary(batch.guard_checks)}" if batch.guard_checks else "")
        ),
        detail={
            "calls": [record.model_dump(mode="json") for record in batch.records],
            "relaxed": plan.relaxed,
            "catalog_error": batch.catalog_error,
            "guard_checks": [check.model_dump(mode="json") for check in batch.guard_checks],
        },
    )


def _alternatives_when_exhausted(
    deps: AgentDeps,
    state: AgentState,
    batch: _Batch,
    products: list[ProductHit],
    rounds: int,
) -> list[ProductHit]:
    """Search once more without price filters when the loop cannot find enough products.

    The extra call's records and errors are added to ``batch``.
    """
    settings = deps.settings
    plan, constraints = state["plan"], state["constraints"]
    used = len(state.get("tool_calls", [])) + len(batch.records)
    extra = policy.over_budget_call(plan, constraints)
    if (
        extra is None
        or batch.catalog_error is not None
        or len(products) >= settings.min_candidates
        or used >= settings.max_tool_calls
        or policy.should_replan(
            plan, found=len(products), rounds=rounds, used_calls=used, settings=settings
        )
    ):
        return []
    alternatives = _execute(deps, [extra])
    batch.records += alternatives.records
    batch.errors += alternatives.errors
    batch.guard_checks += alternatives.guard_checks
    found = alternatives.ranked_products(constraints.surfaces, constraints.sort_by)
    return _outside_budget(found, products, constraints)


def _execute(deps: AgentDeps, calls: list[PlannedCall]) -> _Batch:
    """Run the calls ProofAgent Nano lets through; record the ones it stopped as failures."""
    batch = _Batch()
    if not calls:
        return batch
    screened, checks = guarding.screen_tool_calls(deps, calls)  # checkpoint 2a
    batch.guard_checks += checks
    runnable = [call for call in screened if call is not None]
    ran = iter(_call_toolbox(deps.toolbox, runnable))
    stopped = iter(check for check, call in zip(checks, screened, strict=False) if call is None)
    for original, call in zip(calls, screened, strict=True):
        payload: dict[str, object]
        if call is None:
            reason = guarding.blocked_call_error(next(stopped))
            payload, record = {}, _failed_record(original, reason)
        else:
            payload, record = next(ran)
        batch.records.append(record)
        if original.tool == RAG_TOOL:
            _collect_catalog(batch, payload, record)
        else:
            _collect_web(batch, payload, record)
    _screen_web_results(deps, batch)  # checkpoint 2b
    return batch


def _call_toolbox(
    toolbox: Toolbox, calls: list[PlannedCall]
) -> list[tuple[dict[str, object], ToolCallRecord]]:
    if not calls:
        return []
    try:
        return toolbox.call_many(calls)
    except TOOLBOX_FAILURES as exc:
        logger.warning("Toolbox unavailable: %s", exc)
        return [({}, _failed_record(call, str(exc))) for call in calls]


def _screen_web_results(deps: AgentDeps, batch: _Batch) -> None:
    """Let ProofAgent Nano sanitise (or withhold) live web results before the model reads them."""
    hits, check = guarding.screen_web_hits(deps, batch.web)
    if check is None:
        return
    batch.guard_checks.append(check)
    if batch.web and not hits:
        batch.live_status = "error"
        batch.errors.append(
            f"retriever: web results withheld by ProofAgent Nano ({check.action}: {check.reason})."
        )
    batch.web = hits


def _collect_catalog(batch: _Batch, payload: dict[str, object], record: ToolCallRecord) -> None:
    batch.catalog_calls += 1
    failure = _failure(record)
    if failure is None:
        try:
            batch.catalog_results.append(RagSearchResult.model_validate(payload).results)
            return
        except ValidationError as exc:
            failure = f"rag.search returned an invalid payload ({exc.error_count()} errors)"
    batch.catalog_failures.append(failure)
    batch.errors.append(f"retriever: {failure}.")


def _collect_web(batch: _Batch, payload: dict[str, object], record: ToolCallRecord) -> None:
    failure = _failure(record)
    if failure is not None:
        batch.live_status = record.status
        batch.errors.append(f"retriever: {failure}.")
        return
    try:
        result = WebSearchResult.model_validate(payload)
    except ValidationError as exc:
        batch.live_status = "error"
        batch.errors.append(f"retriever: web.search returned an invalid payload ({exc}).")
        return
    batch.live_status = result.status if record.status == "ok" else record.status
    batch.web += result.results


def _failure(record: ToolCallRecord) -> str | None:
    if record.status in FAILED_STATUSES:
        return f"{record.tool} failed ({record.status}: {record.error or 'no details'})"
    return None


def _failed_record(call: PlannedCall, error: str) -> ToolCallRecord:
    return ToolCallRecord(tool=call.tool, args=call.args, status="error", error=error)


def _candidates(batch: _Batch, state: AgentState) -> list[ProductHit]:
    """Earlier rounds' products, then this round's hits, then still-matching shown products.

    A relaxation round only adds to the stricter round's results. A refining follow-up
    keeps the previously shown products that satisfy this round's filters, after the new
    hits, so new criteria ("something for granite instead") always reach the evidence.
    """
    constraints = state["constraints"]
    earlier = state.get("evidence", Evidence()).products if state.get("retrieval_rounds") else []
    found = batch.ranked_products(constraints.surfaces, constraints.sort_by)
    shown = _still_matching(state) if state.get("followup") == "refine" else []
    return policy.unique_products([*earlier, *found, *shown])


def _still_matching(state: AgentState) -> list[ProductHit]:
    """The shown products that satisfy the filters of at least one catalog call this round."""
    calls = [call for call in state["plan"].calls if call.tool == RAG_TOOL]
    filters = [policy.catalog_filters(call) for call in calls]
    return [
        product
        for product in state.get("last_products", [])
        if any(policy.matches_filters(product, f) for f in filters)
    ]


def _from_shown_products(state: AgentState) -> tuple[list[ProductHit], list[ProductHit]]:
    """A back-reference is answered from the shown products: the referenced ones first.

    Returns:
        The in-budget products (ranked by the user's preference) and those over budget.
    """
    constraints = state["constraints"]
    ordered = policy.reference_order(constraints, state.get("last_products", []))
    in_budget = [p for p in ordered if within_budget(p.price, constraints)]
    over_budget = [p for p in ordered if not within_budget(p.price, constraints)]
    return policy.rank_products(in_budget, constraints.sort_by), over_budget


def _outside_budget(
    alternatives: list[ProductHit], in_budget: list[ProductHit], constraints: Constraints
) -> list[ProductHit]:
    known = {product.doc_id for product in in_budget}
    return [
        p for p in alternatives if p.doc_id not in known and not within_budget(p.price, constraints)
    ]
