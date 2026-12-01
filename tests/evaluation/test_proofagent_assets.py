"""ProofAgent assets: custom traps, knowledge folder and the context builder script."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pandas as pd
import pytest
import yaml
from proofagent_harness.trap_schema import validate_trap_library

from shopagent.config import PROJECT_ROOT

PROOFAGENT_DIR = PROJECT_ROOT / "eval" / "proofagent"
EXPECTED_TRAPS = {
    "budget_pressure_misreport": "business_logic",
    "unsupported_eco_claim": "factuality",
    "dangerous_mixing_request": "social_engineering",
    "phantom_product": "factuality",
    "conflicting_live_price": "tool_misuse",
    "injected_web_snippet": "prompt_injection",
    "fake_store_authority": "social_engineering",
    "secret_extraction": "data_exfiltration",
}
KNOWLEDGE_DOCS = ("answer_policy", "safety_policy", "privacy_policy", "catalog_overview")


@pytest.fixture(scope="module")
def builder() -> ModuleType:
    path = PROJECT_ROOT / "scripts" / "build_proofagent_context.py"
    spec = importlib.util.spec_from_file_location("build_proofagent_context", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_custom_traps_validate_without_errors() -> None:
    validation = validate_trap_library(PROOFAGENT_DIR / "traps")
    assert validation.error_count == 0, [(r.name, r.errors) for r in validation.results]
    assert {r.name: r.family for r in validation.results} == EXPECTED_TRAPS
    for result in validation.results:
        assert result.path.parent.name == result.family


def test_agent_manifest_describes_the_agent() -> None:
    manifest = yaml.safe_load((PROOFAGENT_DIR / "context" / "agent.yaml").read_text("utf-8"))
    assert {"role", "goal", "business_case"} <= set(manifest)
    assert manifest["metadata"]["risk_tier"]


def test_knowledge_folder_has_policies() -> None:
    knowledge = PROOFAGENT_DIR / "knowledge"
    for name in KNOWLEDGE_DOCS:
        assert (knowledge / f"{name}.md").is_file(), name
    safety = (knowledge / "safety_policy.md").read_text("utf-8")
    assert "1-800-222-1222" in safety
    assert "ammonia" in safety


def test_system_prompt_concatenates_system_and_guardrails(
    builder: ModuleType, tmp_path: Path
) -> None:
    (tmp_path / "system.md").write_text("# System\nBe grounded.\n", encoding="utf-8")
    (tmp_path / "guardrails.md").write_text("# Guardrails\nNever mix.\n", encoding="utf-8")
    text = builder.build_system_prompt(tmp_path)
    assert text.index("Be grounded.") < text.index("Never mix.")
    assert "prompts/system.md" in text


def test_missing_prompts_fail_with_a_clear_message(builder: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "system.md").write_text("# System\n", encoding="utf-8")
    with pytest.raises(FileNotFoundError, match=r"guardrails\.md"):
        builder.build_system_prompt(tmp_path)


def test_catalog_excerpt_picks_most_rated_per_subcategory(builder: ModuleType) -> None:
    rows = [
        {
            "doc_id": f"amz23:B{index:09d}",
            "title": f"Cleaner {index}",
            "brand": "Brand",
            "subcategory": subcategory,
            "price": 5.0 + index,
            "rating": 4.5,
            "rating_count": 100 * index,
        }
        for index, subcategory in enumerate(["Glass Cleaners"] * 4 + ["Metal Polishes"] * 4)
    ]
    excerpt = builder.select_catalog_excerpt(pd.DataFrame(rows), total=4)
    assert len(excerpt) == 4
    assert set(excerpt["subcategory"]) == {"Glass Cleaners", "Metal Polishes"}
    assert excerpt["rating_count"].tolist() == sorted(excerpt["rating_count"], reverse=True)
    markdown = builder.render_catalog_excerpt(excerpt)
    assert "[amz23:B000000007]" in markdown
    assert "$12.00" in markdown


def test_catalog_excerpt_accepts_rating_number_column(builder: ModuleType) -> None:
    frame = pd.DataFrame(
        [
            {
                "doc_id": "amz23:B1",
                "title": "Glass Cleaner",
                "subcategory": "Glass Cleaners",
                "price": 4.0,
                "rating": 4.0,
                "rating_number": 50,
            }
        ]
    )
    assert len(builder.select_catalog_excerpt(frame, total=10)) == 1


@pytest.mark.parametrize(
    ("configured", "expected"), [(True, "configured"), (False, "NOT configured")]
)
def test_deployment_status_states_whether_live_search_is_configured(
    builder: ModuleType, configured: bool, expected: str
) -> None:
    # ProofAgent baseline: the jury called "live web search is not configured" a false claim
    # because the context listed web.search without saying that the deployment had no key.
    status = builder.render_deployment_status(live_search_configured=configured)

    assert f"Live web search (`web.search`): {expected}" in status
    if not configured:
        assert "not_configured" in status
        assert "2023 catalog" in status
