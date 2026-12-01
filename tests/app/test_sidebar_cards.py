"""Sidebar cards: models, tools, live check, conversation and evaluation stats."""

from __future__ import annotations

from pathlib import Path
from typing import get_args

from shopagent.app import eval_reports as reports
from shopagent.app import sidebar_cards as sb
from shopagent.app import styles
from shopagent.app import view_models as vm
from shopagent.config import Settings
from shopagent.schemas import ToolSpec
from tests.app.test_cards import SUMMARY


def test_models_card_lists_the_three_models(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, project_root=tmp_path)
    out = sb.models_card_html(settings)
    for label in ("Language model", "Embeddings", "Speech"):
        assert label in out
    assert settings.llm_model in out


def test_models_card_flags_rule_based_mode_only_when_on(tmp_path: Path) -> None:
    degraded = Settings(_env_file=None, project_root=tmp_path, degraded_mode=True)
    assert "Rule-based mode" in sb.models_card_html(degraded)
    keyed = Settings(_env_file=None, project_root=tmp_path, google_api_key="test-key")
    assert "Rule-based mode" not in sb.models_card_html(keyed)


def test_models_card_ends_with_the_key_source(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, project_root=tmp_path, google_api_key="g-secret-9")
    assert sb.KEY_SOURCES == {
        "env": "Key from .env",
        "saved": "Key saved on this computer",
        "session": "Key for this session",
    }
    assert 'class="sa-sb-cfg"><span>Key from .env</span></div>' in sb.models_card_html(settings)
    for source, text in sb.KEY_SOURCES.items():
        out = sb.models_card_html(settings, source)  # type: ignore[arg-type]
        assert f'<div class="sa-sb-cfg"><span>{text}</span></div></div>' in out  # last in card
        assert "g-secret" not in out  # only where the key comes from, never the key
    assert "Key saved on this computer" in sb.models_card_html(settings, "saved")


def test_dialog_note_follows_the_remember_box() -> None:
    saved = sb.dialog_note_html(remember=True)
    assert (
        "Saved to the .env file on this computer, which is never uploaded to GitHub. "
        "Applying starts a new conversation." in saved
    )
    session = sb.dialog_note_html(remember=False)
    assert (
        "Used for this browser session only and never saved. "
        "Applying starts a new conversation." in session
    )
    assert 'class="sa-dlg-note"' in saved and 'aria-hidden="true"' in saved


def test_tools_card_lists_tools_and_escapes() -> None:
    tool = ToolSpec(
        name="rag.search",
        llm_name="rag_search",
        description="Search <the> catalog",
        input_schema={},
    )
    out = sb.tools_card_html(
        vm.McpStatus(state="connected", url="http://127.0.0.1:8765/mcp", tools=(tool,))
    )
    assert ">rag.search<" in out and "&lt;the&gt;" in out and "Connected" in out


def test_tools_card_when_unreachable() -> None:
    out = sb.tools_card_html(vm.McpStatus(state="unreachable", url="http://x/mcp", error="refused"))
    assert "Unreachable" in out and "make mcp" in out


def test_live_check_names_the_provider() -> None:
    assert "On, Gemini Google Search" in sb.live_check_html("gemini_google_search")
    assert "On, Serper" in sb.live_check_html("serper")
    assert "Off, catalog prices from 2023" in sb.live_check_html(None)


def test_live_check_status_wraps_instead_of_being_cut() -> None:
    # "Off, catalog prices from 2023" is wider than the 300 px sidebar's value column.
    out = sb.live_check_html(None)
    assert "sa-ell" not in out and "sa-sb-wrap" in out


def test_conversation_counts_turns() -> None:
    assert "1 turn<" in sb.conversation_html("abc", 1)
    assert "2 turns<" in sb.conversation_html("abc", 2)


def test_conversation_escapes_the_thread_id() -> None:
    out = sb.conversation_html("<b>x</b>", 0)
    assert "<b>" not in out and "&lt;b&gt;" in out


def test_eval_stats_show_text_voice_and_scenarios() -> None:
    out = sb.eval_stats_html(SUMMARY)
    assert ">9.26<" in out and ">9.39<" in out and ">51/51<" in out
    for label in ("Text", "Voice", "Scenarios"):
        assert f">{label}<" in out


def test_eval_stats_fall_back_to_the_newest_run_and_mark_gaps() -> None:
    run: reports.ProofAgentSummary = {
        **SUMMARY["proofagent_runs"][0],
        "tag": "baseline",
        "final_score_pct": 74.0,
    }
    out = sb.eval_stats_html(
        {"proofagent": run, "proofagent_runs": [run], "scenarios": None, "rag": None}
    )
    assert ">7.40<" in out  # no text-mode run, so Text shows the newest ProofAgent run
    assert out.count(">—<") == 2  # Voice and Scenarios


def test_eval_stats_without_results() -> None:
    assert "No results yet" in sb.eval_stats_html(None)


def test_brand_names_the_app_and_hides_its_icon() -> None:
    out = sb.brand_html()
    assert "Voice Shopping Assistant" in out
    assert 'class="sa-ic sa-i-brand" aria-hidden="true"' in out


def test_every_status_tone_has_a_chip_colour() -> None:
    assert set(styles.CHIP_TONES) == set(get_args(vm.Tone))
