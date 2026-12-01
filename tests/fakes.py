"""Shared, deterministic test doubles and sample data for every test package."""

from __future__ import annotations

from typing import Any

from shopagent.schemas import (
    AgentResult,
    Citation,
    ComparisonRow,
    Constraints,
    CriticReport,
    Evidence,
    PlannedCall,
    ProductHit,
    RagSearchResult,
    ReviewSnippet,
    SearchFilters,
    StepLog,
    ToolCallRecord,
    ToolSpec,
    Transcript,
    TranscriptSegment,
    doc_id_for,
)

RAG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string"},
        "filters": {"type": "object"},
        "k": {"type": "integer", "minimum": 1, "maximum": 20},
    },
    "required": ["query"],
}
WEB_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string"},
        "mode": {"type": "string", "enum": ["shopping", "web"]},
        "num": {"type": "integer"},
    },
    "required": ["query"],
}
TOOL_SPECS = [
    ToolSpec(
        name="rag.search",
        llm_name="rag_search",
        description="Catalog search.",
        input_schema=RAG_SCHEMA,
    ),
    ToolSpec(
        name="web.search",
        llm_name="web_search",
        description="Live web search.",
        input_schema=WEB_SCHEMA,
    ),
]


def make_product(asin: str = "B004SC2G9O", **overrides: Any) -> ProductHit:
    """Return a realistic catalog product; any field can be overridden."""
    base: dict[str, Any] = {
        "doc_id": doc_id_for(asin),
        "sku": asin,
        "title": "All-Clad Specialty Stainless Steel Cleaner and Polish, 12 Ounce",
        "brand": "All-Clad",
        "subcategory": "Metal Polishes",
        "price": 9.99,
        "price_per_oz": 0.83,
        "size_text": "12 oz",
        "rating": 4.4,
        "rating_count": 4517,
        "eco_attributes": ["non_toxic"],
        "surfaces": ["stainless_steel", "metal"],
        "item_form": "Powder",
        "features": ["Removes stains and discoloration from stainless steel cookware."],
        "review_snippets": [
            ReviewSnippet(stars=5, text="Made my pans look new again.", helpful_vote=12)
        ],
        "score": 0.91,
    }
    base.update(overrides)
    return ProductHit.model_validate(base)


SAMPLE_PRODUCTS = [
    make_product(),
    make_product(
        "B079PPQD9L",
        title="Flitz Multi-Purpose Polish and Cleaner Paste for Metal, 1.76 oz",
        brand="Flitz",
        price=9.50,
        price_per_oz=5.40,
        rating=4.6,
        rating_count=13000,
        eco_attributes=["non_toxic", "biodegradable"],
        score=0.88,
    ),
    make_product(
        "B09CL8T92X",
        title="Flitz Multi-Purpose Polish and Cleaner Liquid, 3.4 oz",
        brand="Flitz",
        price=7.64,
        price_per_oz=2.25,
        rating=4.3,
        rating_count=5117,
        eco_attributes=["non_toxic"],
        item_form="Liquid",
        score=0.86,
    ),
]


class FakeRetriever:
    """Returns ``SAMPLE_PRODUCTS`` filtered by price; records every query."""

    def __init__(self, products: list[ProductHit] | None = None) -> None:
        self.products = products if products is not None else SAMPLE_PRODUCTS
        self.queries: list[tuple[str, SearchFilters, int]] = []

    def search(self, query: str, filters: SearchFilters, k: int) -> RagSearchResult:
        self.queries.append((query, filters, k))
        hits = [
            p for p in self.products if filters.price_max is None or p.price <= filters.price_max
        ]
        return RagSearchResult(
            results=hits[:k],
            applied_filters=filters,
            total_candidates=len(hits),
            index_version="test",
        )


class FakeToolbox:
    """In-memory ``Toolbox``: responses keyed by tool name, every call recorded."""

    def __init__(
        self,
        responses: dict[str, dict[str, Any]] | None = None,
        *,
        fail: bool = False,
    ) -> None:
        self.responses = responses or {}
        self.fail = fail
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def list_tools(self) -> list[ToolSpec]:
        return TOOL_SPECS

    def call(self, tool: str, args: dict[str, Any]) -> tuple[dict[str, Any], ToolCallRecord]:
        self.calls.append((tool, args))
        if self.fail:
            return {}, ToolCallRecord(tool=tool, args=args, status="error", error="server down")
        payload = self.responses.get(tool, {"results": []})
        return payload, ToolCallRecord(
            tool=tool, args=args, result_count=len(payload.get("results", []))
        )

    def call_many(self, calls: list[PlannedCall]) -> list[tuple[dict[str, Any], ToolCallRecord]]:
        return [self.call(call.tool, call.args) for call in calls]


def make_agent_result(**overrides: Any) -> AgentResult:
    """Return a fully populated turn record (what the UI and evaluators consume)."""
    products = SAMPLE_PRODUCTS
    base: dict[str, Any] = {
        "run_id": "run-test",
        "thread_id": "thread-test",
        "user_text": "Recommend an eco-friendly stainless-steel cleaner under fifteen dollars.",
        "transcript": Transcript(
            text="Recommend an eco-friendly stainless-steel cleaner under fifteen dollars.",
            segments=[TranscriptSegment(start=0.0, end=3.4, text="Recommend an eco-friendly …")],
            duration_s=3.4,
        ),
        "intent": "product_search",
        "constraints": Constraints(
            search_text="eco-friendly stainless steel cleaner",
            budget_max=15,
            surfaces=["stainless_steel"],
            eco=["eco_friendly"],
        ),
        "answer_text": (
            "My top pick is All-Clad Stainless Steel Cleaner at $9.99 [amz23:B004SC2G9O]."
        ),
        "spoken_text": (
            "Here are three options under fifteen dollars. Want the cheapest or the best rated?"
        ),
        "table": [
            ComparisonRow(
                rank=index + 1,
                doc_id=p.doc_id,
                product=p.title,
                brand=p.brand,
                price=p.price,
                price_per_oz=p.price_per_oz,
                rating=p.rating,
                rating_count=p.rating_count,
                ingredients_or_attributes="non-toxic",
                citations=[p.doc_id],
            )
            for index, p in enumerate(products)
        ],
        "citations": [Citation(id=p.doc_id, kind="catalog", title=p.title) for p in products],
        "evidence": Evidence(products=products),
        "tool_calls": [
            ToolCallRecord(
                tool="rag.search",
                args={"query": "stainless steel cleaner"},
                latency_ms=210,
                result_count=3,
            )
        ],
        "trace": [
            StepLog(node="router", duration_ms=800, summary="intent=product_search"),
            StepLog(node="planner", duration_ms=1100, summary="tools=[rag.search]"),
            StepLog(node="retriever", duration_ms=230, summary="3 products"),
        ],
        "critic": CriticReport(passed=True),
        "total_ms": 8400,
    }
    base.update(overrides)
    return AgentResult.model_validate(base)


class FakeRunner:
    """``AgentRunner`` returning ``make_agent_result()``; records every call."""

    def __init__(self, result: AgentResult | None = None) -> None:
        self.result = result or make_agent_result()
        self.calls: list[dict[str, Any]] = []

    def run(
        self,
        *,
        text: str | None = None,
        audio: bytes | None = None,
        thread_id: str = "default",
        speak: bool = True,
    ) -> AgentResult:
        self.calls.append({"text": text, "audio": audio, "thread_id": thread_id, "speak": speak})
        return self.result.model_copy(update={"user_text": text or self.result.user_text})
