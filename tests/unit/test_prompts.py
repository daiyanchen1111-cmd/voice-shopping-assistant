from pathlib import Path

import pytest

from shopagent.prompts import PromptLibrary


@pytest.fixture
def library(tmp_path: Path) -> PromptLibrary:
    (tmp_path / "greeting.md").write_text('Hello $name, budget is {"max": $budget}.\n')
    (tmp_path / "tools.md").write_text(
        "# Tools\n\nIntro.\n\n## rag.search\n\nSearch the catalog.\nUse filters.\n\n"
        "## web.search\n\nSearch the web.\n"
    )
    return PromptLibrary(tmp_path)


def test_render_substitutes_dollar_variables_and_keeps_json(library: PromptLibrary) -> None:
    assert library.render("greeting", name="Ana", budget=15) == 'Hello Ana, budget is {"max": 15}.'


def test_render_leaves_unknown_variables(library: PromptLibrary) -> None:
    assert "$budget" in library.render("greeting", name="Ana")


def test_section_returns_text_under_heading(library: PromptLibrary) -> None:
    assert library.section("tools", "rag.search") == "Search the catalog.\nUse filters."
    assert library.section("tools", "web.search") == "Search the web."


def test_missing_prompt_raises(library: PromptLibrary) -> None:
    with pytest.raises(FileNotFoundError):
        library.get("does_not_exist")


def test_missing_section_raises(library: PromptLibrary) -> None:
    with pytest.raises(KeyError):
        library.section("tools", "nope")
