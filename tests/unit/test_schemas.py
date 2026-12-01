import pytest
from pydantic import ValidationError

from shopagent.schemas import (
    RAG_TOOL,
    TOOL_NAMES,
    WEB_TOOL,
    Constraints,
    SearchFilters,
    as_tool_name,
    citation_id,
    doc_id_for,
    to_llm_tool_name,
    to_mcp_tool_name,
)


def test_constraints_merge_prefers_newer_non_empty() -> None:
    previous = Constraints(
        search_text="stainless steel cleaner", budget_max=15, eco=["natural"], surfaces=["metal"]
    )
    newer = Constraints(search_text="", sort_by="price", surfaces=["stainless_steel"])

    merged = previous.merged_with(newer)

    assert merged.search_text == "stainless steel cleaner"
    assert merged.budget_max == 15
    assert merged.eco == ["natural"]
    assert merged.surfaces == ["stainless_steel"]
    assert merged.sort_by == "price"


def test_search_filters_from_constraints() -> None:
    constraints = Constraints(
        search_text="cleaner",
        budget_max=15,
        budget_min=5,
        surfaces=["stainless_steel", "metal"],
        exclude_brands=["Weiman"],
        eco=["plant_based"],
        rating_min=4.0,
    )

    filters = SearchFilters.from_constraints(constraints)

    assert filters.price_max == 15
    assert filters.price_min == 5
    assert filters.surface == "stainless_steel"
    assert filters.exclude_brands == ["Weiman"]
    assert filters.eco == ["plant_based"]
    assert filters.rating_min == 4.0


def test_search_filters_without_resets_fields() -> None:
    filters = SearchFilters(price_max=15, eco=["natural"], rating_min=4.0)

    relaxed = filters.without("eco", "rating_min")

    assert relaxed.price_max == 15
    assert relaxed.eco == []
    assert relaxed.rating_min is None


def test_search_filters_treat_blank_and_zero_values_as_unset() -> None:
    # Gemini function calling fills every optional field with "", 0 or [""].
    filters = SearchFilters.model_validate(
        {
            "price_max": 0,
            "price_min": 0,
            "rating_min": 0,
            "brands": [""],
            "exclude_brands": ["", "Weiman"],
            "subcategory": "",
            "eco": [" "],
            "surface": "",
            "item_form": "  ",
        }
    )

    assert filters == SearchFilters(exclude_brands=["Weiman"])


def test_search_filters_reject_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        SearchFilters.model_validate({"price_max": 10, "colour": "red"})


def test_constraints_reject_negative_budget() -> None:
    with pytest.raises(ValidationError):
        Constraints(budget_max=-1)


def test_doc_and_citation_ids() -> None:
    assert doc_id_for("B004SC2G9O") == "amz23:B004SC2G9O"
    assert citation_id("web", 2) == "web:2"


def test_tool_name_mapping_roundtrip() -> None:
    assert to_llm_tool_name("rag.search") == "rag_search"
    assert to_llm_tool_name("web.search") == "web_search"
    assert to_mcp_tool_name("rag_search") == "rag.search"
    assert to_mcp_tool_name("web_search") == "web.search"
    assert to_mcp_tool_name("unknown_tool") == "unknown_tool"


def test_tool_name_constants_match_the_tool_name_literal() -> None:
    assert TOOL_NAMES == (RAG_TOOL, WEB_TOOL) == ("rag.search", "web.search")
    assert as_tool_name("web.search") == WEB_TOOL
    assert as_tool_name("shell.exec") is None
