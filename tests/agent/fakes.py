"""Test doubles for the agent package (gateway, toolbox, voice engines, fake chat model)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.runnables import Runnable
from pydantic import Field

from shopagent.agent.deps import AgentDeps
from shopagent.config import Settings
from shopagent.errors import LLMUnavailableError, ToolUnavailableError
from shopagent.prompts import PromptLibrary
from shopagent.schemas import (
    Constraints,
    CriticIssue,
    DraftAnswer,
    Plan,
    PlannedCall,
    ProductHit,
    RagSearchResult,
    RouterOutput,
    SearchFilters,
    ToolCallRecord,
    ToolSpec,
    Transcript,
    TTSResult,
    Turn,
    WebHit,
    WebSearchResult,
)
from tests.fakes import SAMPLE_PRODUCTS, TOOL_SPECS

TOP_PICK = SAMPLE_PRODUCTS[0]

GROUNDED_DRAFT = DraftAnswer(
    spoken_text=(
        "I found three options under $15. My top pick is the All-Clad cleaner at $9.99 "
        "with 4.4 stars. Would you like the most affordable or the highest-rated option?"
    ),
    answer_text=(
        "My top pick is All-Clad Specialty Stainless Steel Cleaner and Polish at $9.99, "
        f"rated 4.4 stars by 4,517 shoppers [{TOP_PICK.doc_id}]."
    ),
    recommended_doc_ids=[TOP_PICK.doc_id],
    follow_up_question="Would you like the most affordable or the highest-rated option?",
)
UNGROUNDED_DRAFT = DraftAnswer(
    spoken_text="My top pick is the Miracle Shine at $3.00. Want more options?",
    answer_text="Miracle Shine costs $3.00 [amz23:FAKE000001].",
    recommended_doc_ids=["amz23:FAKE000001"],
)


def _matches(product: ProductHit, filters: SearchFilters) -> bool:
    checks = (
        filters.price_max is None or product.price <= filters.price_max,
        filters.price_min is None or product.price >= filters.price_min,
        filters.rating_min is None or product.rating >= filters.rating_min,
        not filters.brands or product.brand in filters.brands,
        product.brand not in filters.exclude_brands,
        set(filters.eco) <= set(product.eco_attributes),
        filters.surface is None or filters.surface in product.surfaces,
        filters.item_form is None or product.item_form == filters.item_form,
    )
    return all(checks)


class CatalogToolbox:
    """``Toolbox`` whose ``rag.search`` really applies the filters to a product list."""

    def __init__(
        self,
        products: Sequence[ProductHit] = SAMPLE_PRODUCTS,
        *,
        web: WebSearchResult | None = None,
        tools: Sequence[ToolSpec] = TOOL_SPECS,
    ) -> None:
        self.products = list(products)
        self.web = web or WebSearchResult()
        self.tools = list(tools)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def list_tools(self) -> list[ToolSpec]:
        return self.tools

    def call(self, tool: str, args: dict[str, Any]) -> tuple[dict[str, Any], ToolCallRecord]:
        self.calls.append((tool, args))
        if tool == "web.search":
            payload = self.web.model_dump(mode="json")
            record = ToolCallRecord(
                tool=tool,
                args=args,
                status=self.web.status,
                result_count=len(self.web.results),
                sources=[hit.url for hit in self.web.results],
            )
            return payload, record
        filters = SearchFilters.model_validate(args.get("filters") or {})
        hits = [p for p in self.products if _matches(p, filters)][: int(args.get("k", 5))]
        result = RagSearchResult(results=hits, applied_filters=filters, total_candidates=len(hits))
        record = ToolCallRecord(
            tool=tool, args=args, result_count=len(hits), sources=[p.doc_id for p in hits]
        )
        return result.model_dump(mode="json"), record

    def call_many(self, calls: list[PlannedCall]) -> list[tuple[dict[str, Any], ToolCallRecord]]:
        return [self.call(call.tool, call.args) for call in calls]

    def tools_called(self) -> list[str]:
        return [tool for tool, _ in self.calls]


class UnreachableToolbox:
    """``Toolbox`` of a stopped MCP server: discovery raises, calls return error records."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def list_tools(self) -> list[ToolSpec]:
        raise ToolUnavailableError("MCP server unreachable at http://127.0.0.1:8765/mcp")

    def call(self, tool: str, args: dict[str, Any]) -> tuple[dict[str, Any], ToolCallRecord]:
        self.calls.append((tool, args))
        return {}, ToolCallRecord(tool=tool, args=args, status="error", error="connection refused")

    def call_many(self, calls: list[PlannedCall]) -> list[tuple[dict[str, Any], ToolCallRecord]]:
        return [self.call(call.tool, call.args) for call in calls]


def web_result(*hits: WebHit, status: str = "ok", message: str = "") -> WebSearchResult:
    """Build a ``web.search`` payload."""
    return WebSearchResult.model_validate(
        {"results": list(hits), "status": status, "message": message}
    )


class FakeGateway:
    """Scripted ``LLMGateway``; ``fail`` names the methods that raise ``LLMUnavailableError``."""

    def __init__(
        self,
        *,
        route: RouterOutput | Callable[[str], RouterOutput] | None = None,
        plan: Plan | None = None,
        answers: Iterable[DraftAnswer] = (GROUNDED_DRAFT,),
        critique: Sequence[CriticIssue] = (),
        fail: Iterable[str] = (),
    ) -> None:
        self._route = route
        self._plan = plan
        self._answers = list(answers)
        self._critique = list(critique)
        self.fail = set(fail)
        self.calls: list[str] = []
        self.feedback: list[list[CriticIssue]] = []
        self.evidence: list[str] = []

    def _enter(self, method: str) -> None:
        self.calls.append(method)
        if method in self.fail:
            raise LLMUnavailableError(f"{method}: provider unavailable")

    def route(self, message: str, history: list[Turn]) -> RouterOutput:
        self._enter("route")
        if callable(self._route):
            return self._route(message)
        if self._route is not None:
            return self._route
        return RouterOutput(
            intent="product_search",
            constraints=Constraints(search_text=message, budget_max=15),
        )

    def plan(
        self,
        message: str,
        constraints: Constraints,
        tools: list[ToolSpec],
        context: dict[str, Any],
    ) -> Plan:
        self._enter("plan")
        return self._plan or Plan(
            calls=[PlannedCall(tool="rag.search", args={"query": constraints.search_text})]
        )

    def answer(
        self,
        message: str,
        constraints: Constraints,
        evidence_json: str,
        feedback: list[CriticIssue],
    ) -> DraftAnswer:
        self._enter("answer")
        self.feedback.append(list(feedback))
        self.evidence.append(evidence_json)
        index = min(len(self.feedback) - 1, len(self._answers) - 1)
        return self._answers[index]

    def critique(self, draft: DraftAnswer, evidence_json: str) -> list[CriticIssue]:
        self._enter("critique")
        return list(self._critique)


class FakeASR:
    """``ASREngine`` returning a fixed transcript."""

    def __init__(self, transcript: Transcript) -> None:
        self.transcript = transcript
        self.inputs: list[bytes | Path] = []

    def transcribe(self, audio: bytes | Path) -> Transcript:
        self.inputs.append(audio)
        return self.transcript


class FakeTTS:
    """``TTSEngine`` writing a placeholder file; ``fail=True`` raises like a broken engine."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.texts: list[str] = []

    def synthesize(self, text: str, out_path: Path) -> TTSResult:
        self.texts.append(text)
        if self.fail:
            raise RuntimeError("speech engine crashed")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"RIFF")
        return TTSResult(path=str(out_path), seconds=4.2, provider="fake")


class ToolCallingFakeChatModel(GenericFakeChatModel):
    """``GenericFakeChatModel`` that accepts ``bind_tools`` (records the bound tools)."""

    bound_tools: list[Any] = Field(default_factory=list)

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Runnable[Any, Any]:
        self.bound_tools = list(tools)
        return self


def make_deps(settings: Settings, **overrides: Any) -> AgentDeps:
    """Build ``AgentDeps`` with offline fakes; any field can be overridden."""
    values: dict[str, Any] = {
        "settings": settings,
        "gateway": None,
        "toolbox": CatalogToolbox(),
        "asr": None,
        "tts": FakeTTS(),
        "prompts": PromptLibrary(settings.prompts_dir),
    }
    values.update(overrides)
    return AgentDeps(**values)
