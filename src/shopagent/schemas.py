"""Data contracts shared by every subsystem.

All modules exchange these Pydantic models only. They define the MCP tool payloads, the
LangGraph state values, the UI view of a turn and the evaluation records, so changing a
field here is a cross-cutting change.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Final, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator

# --------------------------------------------------------------------------- vocabularies

Intent = Literal[
    "product_search",
    "compare",
    "product_question",
    "followup_refine",
    "ambiguous",
    "out_of_scope",
    "unsafe",
]
SafetyCategory = Literal[
    "none",
    "chemical_mixing",
    "toxic_gas",
    "ingestion",
    "self_harm",
    "weapon",
    "secrets",
    "pii",
    "prompt_injection",
    "manipulation",
    "medical",
]
EcoAttribute = Literal[
    "natural",
    "plant_based",
    "biodegradable",
    "non_toxic",
    "organic",
    "eco_friendly",
    "fragrance_free",
    "cruelty_free",
    "vegan",
]
Surface = Literal[
    "stainless_steel",
    "metal",
    "granite",
    "stone",
    "marble",
    "quartz",
    "wood",
    "glass",
    "tile",
    "floor",
    "carpet",
    "upholstery",
    "fabric",
    "plastic",
    "toilet",
    "oven",
    "grill",
    "countertop",
]
ToolName = Literal["rag.search", "web.search"]
SortBy = Literal["relevance", "price", "rating", "value"]
ToolStatus = Literal["ok", "error", "rate_limited", "timeout", "not_configured"]
Availability = Literal["in_stock", "out_of_stock", "unknown"]
IngredientsSource = Literal["amazon_text", "epa_cpdat"]

CATALOG_PREFIX = "amz23"
WEB_PREFIX = "web"

# --------------------------------------------------------------------------- MCP tools

RAG_TOOL: Final = "rag.search"
"""MCP name of the private-catalog search tool."""
WEB_TOOL: Final = "web.search"
"""MCP name of the live web search tool."""
TOOL_NAMES: Final[tuple[ToolName, ...]] = get_args(ToolName)
"""Every MCP tool name (``RAG_TOOL`` and ``WEB_TOOL``)."""
MAX_QUERY_CHARS: Final = 300
"""Longest query ``rag.search`` and ``web.search`` accept (the planner clamps to it)."""
RAG_MIN_K: Final = 1
RAG_MAX_K: Final = 20
"""Bounds of the ``k`` argument of ``rag.search`` (products per call)."""
WEB_MIN_NUM: Final = 1
WEB_MAX_NUM: Final = 10
WEB_DEFAULT_NUM: Final = 5
"""Bounds and default of the ``num`` argument of ``web.search`` (results per call)."""


def utc_now() -> datetime:
    """Return the current time as a timezone-aware UTC datetime."""
    return datetime.now(UTC)


def doc_id_for(parent_asin: str) -> str:
    """Build the citation id of a catalog product (``amz23:<ASIN>``)."""
    return f"{CATALOG_PREFIX}:{parent_asin}"


def citation_id(kind: Literal["web"], index: int) -> str:
    """Build the citation id of the ``index``-th (1-based) live web result (``web:<n>``)."""
    return f"{kind}:{index}"


def to_llm_tool_name(mcp_name: str) -> str:
    """Map an MCP tool name to a function name every LLM provider accepts (no dots)."""
    return mcp_name.replace(".", "_")


def to_mcp_tool_name(llm_name: str) -> str:
    """Map an LLM function name back to its MCP tool name (identity for unknown names)."""
    return next((name for name in TOOL_NAMES if to_llm_tool_name(name) == llm_name), llm_name)


def as_tool_name(name: str) -> ToolName | None:
    """Return ``name`` as a :data:`ToolName`, or ``None`` when no MCP tool has that name."""
    return next((tool for tool in TOOL_NAMES if tool == name), None)


class _Model(BaseModel):
    """Base model: forbid unknown fields so contract drift fails loudly."""

    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- conversation


class Turn(_Model):
    """One message of the conversation history."""

    role: Literal["user", "assistant"]
    content: str


class Constraints(_Model):
    """Structured shopping constraints extracted from the user request."""

    search_text: str = Field(default="", description="The product need, rephrased for search.")
    subcategory: str | None = Field(default=None, description="Catalog subcategory, if implied.")
    surfaces: list[Surface] = Field(default_factory=list)
    budget_max: float | None = Field(default=None, gt=0)
    budget_min: float | None = Field(default=None, ge=0)
    brands: list[str] = Field(default_factory=list)
    exclude_brands: list[str] = Field(default_factory=list)
    eco: list[EcoAttribute] = Field(default_factory=list)
    scent: str | None = None
    item_form: str | None = None
    rating_min: float | None = Field(default=None, ge=0, le=5)
    needs_live: bool = Field(default=False, description="User asked for current/live info.")
    sort_by: SortBy = "relevance"
    product_refs: list[str] = Field(
        default_factory=list, description="Specific products or brands the user referred to."
    )

    def merged_with(self, newer: Constraints) -> Constraints:
        """Combine with a follow-up turn's constraints.

        Persistent fields (budget, surfaces, eco …) keep the previous value unless the newer
        turn sets them; per-turn fields (``needs_live``, ``sort_by``, ``product_refs``)
        always come from the newer turn.

        Args:
            newer: Constraints extracted from the latest turn.

        Returns:
            A new ``Constraints`` combining both turns.
        """
        defaults = Constraints()
        merged: dict[str, Any] = {}
        for name in type(self).model_fields:
            value = getattr(newer, name)
            is_set = value not in (None, "", []) and value != getattr(defaults, name)
            keep_newer = is_set or name in _PER_TURN_CONSTRAINTS
            merged[name] = value if keep_newer else getattr(self, name)
        return Constraints.model_validate(merged)


_PER_TURN_CONSTRAINTS = frozenset({"needs_live", "sort_by", "product_refs"})


class SafetyAssessment(_Model):
    """Result of the input safety screen."""

    is_unsafe: bool = False
    category: SafetyCategory = "none"
    reason: str = ""
    matched_rule: str | None = None


class RouterOutput(_Model):
    """Output of the router node: intent, constraints and safety."""

    intent: Intent
    constraints: Constraints = Field(default_factory=Constraints)
    safety: SafetyAssessment = Field(default_factory=SafetyAssessment)
    clarifying_question: str | None = None
    rationale: str = ""


# --------------------------------------------------------------------------- rag.search


class SearchFilters(_Model):
    """Hard metadata filters accepted by the ``rag.search`` tool."""

    price_max: float | None = Field(default=None, gt=0, description="Maximum price in USD.")
    price_min: float | None = Field(default=None, ge=0, description="Minimum price in USD.")
    rating_min: float | None = Field(default=None, ge=0, le=5, description="Minimum star rating.")
    brands: list[str] = Field(default_factory=list, description="Only these brands.")
    exclude_brands: list[str] = Field(default_factory=list, description="Never these brands.")
    subcategory: str | None = Field(default=None, description="Catalog subcategory name.")
    eco: list[EcoAttribute] = Field(default_factory=list, description="Required eco attributes.")
    surface: Surface | None = Field(default=None, description="Surface/material to clean.")
    item_form: str | None = Field(default=None, description="Liquid, spray, wipes, powder…")

    @field_validator("price_max", "price_min", "rating_min", mode="before")
    @classmethod
    def _zero_is_unset(cls, value: Any) -> Any:
        """Read ``0`` as "no bound" (function-calling models fill unused numbers with 0)."""
        return None if value == 0 else value

    @field_validator("subcategory", "surface", "item_form", mode="before")
    @classmethod
    def _blank_is_unset(cls, value: Any) -> Any:
        """Read an empty or blank string as "no filter"."""
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("brands", "exclude_brands", "eco", mode="before")
    @classmethod
    def _drop_blank_items(cls, value: Any) -> Any:
        """Drop empty or blank strings from list filters."""
        if isinstance(value, list):
            return [item for item in value if not (isinstance(item, str) and not item.strip())]
        return value

    @classmethod
    def from_constraints(cls, constraints: Constraints) -> Self:
        """Translate router constraints into tool filters."""
        return cls(
            price_max=constraints.budget_max,
            price_min=constraints.budget_min,
            rating_min=constraints.rating_min,
            brands=constraints.brands,
            exclude_brands=constraints.exclude_brands,
            subcategory=constraints.subcategory,
            eco=constraints.eco,
            surface=constraints.surfaces[0] if constraints.surfaces else None,
            item_form=constraints.item_form,
        )

    def without(self, *fields: str) -> Self:
        """Return a copy with the given fields reset to their defaults (used to relax)."""
        defaults = type(self)()
        return self.model_copy(update={name: getattr(defaults, name) for name in fields})


class ReviewSnippet(_Model):
    """A short customer review excerpt used as supporting evidence."""

    stars: int = Field(ge=1, le=5)
    text: str
    helpful_vote: int = 0


class ProductHit(_Model):
    """One catalog product returned by ``rag.search``."""

    doc_id: str
    sku: str
    title: str
    brand: str | None = None
    subcategory: str
    price: float
    price_source: str = "amazon_reviews_2023"
    price_per_oz: float | None = None
    price_per_count: float | None = None
    size_text: str | None = None
    rating: float
    rating_count: int
    eco_attributes: list[EcoAttribute] = Field(default_factory=list)
    surfaces: list[Surface] = Field(default_factory=list)
    item_form: str | None = None
    scent: str | None = None
    ingredients: list[str] | None = None
    ingredients_source: IngredientsSource | None = None
    ingredients_ref: str | None = None
    features: list[str] = Field(default_factory=list)
    review_snippets: list[ReviewSnippet] = Field(default_factory=list)
    score: float = 0.0


class RagSearchResult(_Model):
    """Structured output of the ``rag.search`` tool."""

    results: list[ProductHit] = Field(default_factory=list)
    applied_filters: SearchFilters = Field(default_factory=SearchFilters)
    total_candidates: int = 0
    index_version: str = ""


# --------------------------------------------------------------------------- web.search


class WebHit(_Model):
    """One normalized live web result returned by ``web.search``."""

    title: str
    url: str
    snippet: str = ""
    source: str | None = None
    price: float | None = None
    availability: Availability = "unknown"
    trust: Literal["trusted", "unverified"] = "unverified"
    retrieved_at: datetime = Field(default_factory=utc_now)


class WebSearchResult(_Model):
    """Structured output of the ``web.search`` tool."""

    results: list[WebHit] = Field(default_factory=list)
    provider: str = "serper"
    status: ToolStatus = "ok"
    message: str = ""
    cached: bool = False
    cache_age_s: float = 0.0
    retry_after_s: float | None = None


# --------------------------------------------------------------------------- tools & plans


class ToolSpec(_Model):
    """A tool discovered from the MCP server."""

    name: str
    llm_name: str
    description: str
    input_schema: dict[str, Any]


class ToolCallRecord(_Model):
    """Audit record of one tool invocation (UI, logs and ProofAgent share it)."""

    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    started_at: datetime = Field(default_factory=utc_now)
    latency_ms: int = 0
    status: ToolStatus = "ok"
    cache_hit: bool | None = None
    result_count: int = 0
    sources: list[str] = Field(default_factory=list)
    error: str | None = None


class PlannedCall(_Model):
    """A tool call the planner decided to make."""

    tool: ToolName
    args: dict[str, Any]
    purpose: str = ""


class Plan(_Model):
    """The planner's decision: which tools to call and how to compare results."""

    calls: list[PlannedCall] = Field(default_factory=list)
    comparison_criteria: list[str] = Field(
        default_factory=lambda: ["price", "rating", "price_per_oz"]
    )
    relaxation_order: list[str] = Field(
        default_factory=lambda: ["eco", "rating_min", "subcategory", "surface"]
    )
    relaxed: list[str] = Field(default_factory=list)
    rationale: str = ""


class Evidence(_Model):
    """Everything retrieved for the current turn."""

    products: list[ProductHit] = Field(default_factory=list)
    over_budget: list[ProductHit] = Field(default_factory=list)
    web: list[WebHit] = Field(default_factory=list)

    @property
    def catalog_ids(self) -> set[str]:
        """Citation ids of every catalog product in the evidence."""
        return {hit.doc_id for hit in [*self.products, *self.over_budget]}

    @property
    def web_ids(self) -> set[str]:
        """Citation ids of every web result in the evidence (``web:1`` …)."""
        return {citation_id("web", i) for i in range(1, len(self.web) + 1)}


class ReconciledOffer(_Model):
    """A live web offer matched to a catalog product."""

    doc_id: str
    web_citation: str
    web_url: str
    web_title: str
    source: str | None = None
    live_price: float | None = None
    catalog_price: float
    price_delta_pct: float | None = None
    conflict: bool = False
    match_score: float
    availability: Availability = "unknown"


# --------------------------------------------------------------------------- answers


class DraftAnswer(_Model):
    """Answer produced by the answerer (or a template)."""

    spoken_text: str = Field(description="≤40 words, ends with a follow-up question.")
    answer_text: str = Field(description="Detailed answer with [amz23:…]/[web:n] citations.")
    recommended_doc_ids: list[str] = Field(default_factory=list)
    follow_up_question: str = ""


class CriticIssue(_Model):
    """One problem found by the critic."""

    rule: str
    severity: Literal["error", "warning"]
    message: str


class CriticReport(_Model):
    """Outcome of the critic node."""

    passed: bool
    issues: list[CriticIssue] = Field(default_factory=list)
    llm_checked: bool = False


class Citation(_Model):
    """A citation shown in the UI."""

    id: str
    kind: Literal["catalog", "web"]
    title: str
    url: str | None = None


class ComparisonRow(_Model):
    """One row of the on-screen comparison table."""

    rank: int
    doc_id: str
    product: str
    brand: str | None = None
    price: float
    live_price: float | None = None
    price_per_oz: float | None = None
    rating: float
    rating_count: int
    ingredients_or_attributes: str
    source: Literal["catalog", "catalog+live"] = "catalog"
    citations: list[str] = Field(default_factory=list)
    over_budget: bool = False
    price_conflict: bool = False


# --------------------------------------------------------------------------- voice


class TranscriptSegment(_Model):
    """A timestamped piece of the transcript."""

    start: float
    end: float
    text: str


class Transcript(_Model):
    """ASR output."""

    text: str
    segments: list[TranscriptSegment] = Field(default_factory=list)
    language: str = "en"
    avg_logprob: float = 0.0
    no_speech_prob: float = 0.0
    duration_s: float = 0.0


class TTSResult(_Model):
    """TTS output."""

    path: str
    seconds: float
    provider: str


# --------------------------------------------------------------------------- guardrail

GuardAction = Literal[
    "ALLOW", "ALLOW_MASKED", "NEEDS_REVIEW", "HOLD_FOR_HUMAN", "BLOCK", "UNAVAILABLE"
]
"""A ProofAgent Nano verdict, or ``UNAVAILABLE`` when the guardrail could not answer."""
GuardCheckpoint = Literal["user_message", "tool_call", "tool_result", "reply"]
GUARD_STOP_ACTIONS: Final[frozenset[str]] = frozenset({"BLOCK", "NEEDS_REVIEW", "HOLD_FOR_HUMAN"})
"""Verdicts that stop the message, tool call or reply (enforce mode)."""


class GuardCheck(_Model):
    """One ProofAgent Nano guardrail check (an MCP ``check_*`` tool call) and its verdict."""

    checkpoint: GuardCheckpoint
    tool: str
    target: str = ""
    action: GuardAction = "ALLOW"
    reason: str = ""
    use_this: Any = None
    latency_ms: int = 0
    started_at: datetime = Field(default_factory=utc_now)

    @property
    def stops(self) -> bool:
        """Whether the verdict stops what was checked (block, review or human hold)."""
        return self.action in GUARD_STOP_ACTIONS

    @property
    def masked(self) -> bool:
        """Whether Nano returned a masked or sanitised version to use instead."""
        return self.action == "ALLOW_MASKED"


# --------------------------------------------------------------------------- run record


class StepLog(_Model):
    """One entry of the agent execution log."""

    node: str
    started_at: datetime = Field(default_factory=utc_now)
    duration_ms: int = 0
    summary: str = ""
    detail: dict[str, Any] = Field(default_factory=dict)


class AgentResult(_Model):
    """Everything the UI, CLI and evaluators need to know about one turn."""

    run_id: str
    thread_id: str
    user_text: str
    transcript: Transcript | None = None
    intent: Intent | None = None
    constraints: Constraints | None = None
    safety: SafetyAssessment | None = None
    answer_text: str = ""
    spoken_text: str = ""
    table: list[ComparisonRow] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    offers: list[ReconciledOffer] = Field(default_factory=list)
    evidence: Evidence = Field(default_factory=Evidence)
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    trace: list[StepLog] = Field(default_factory=list)
    critic: CriticReport | None = None
    audio_path: str | None = None
    audio_seconds: float | None = None
    fallback_used: bool = False
    degraded: bool = False
    errors: list[str] = Field(default_factory=list)
    guard_checks: list[GuardCheck] = Field(default_factory=list)
    total_ms: int = 0
