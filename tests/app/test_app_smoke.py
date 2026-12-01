"""Smoke tests: the Streamlit app renders end to end against a fake runner."""

from __future__ import annotations

import json
import logging
import stat
import sys
import types
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from shopagent import config
from shopagent.app import hero, model_switch
from shopagent.app.hero import HeroRequest
from shopagent.config import PROJECT_ROOT, Settings
from tests.fakes import FakeRunner, FakeToolbox

APP_PATH = PROJECT_ROOT / "src" / "shopagent" / "app" / "streamlit_app.py"
QUESTION = "Recommend an eco-friendly stainless-steel cleaner under fifteen dollars."
TIMEOUT_S = 30


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    return Settings(
        _env_file=None,
        project_root=tmp_path,
        log_dir=tmp_path / "logs",
        audio_dir=tmp_path / "audio",
        **overrides,
    )


def _app(tmp_path: Path, runner: object | None, **overrides: Any) -> AppTest:
    at = AppTest.from_file(str(APP_PATH), default_timeout=TIMEOUT_S)
    at.session_state["settings"] = _settings(tmp_path, **overrides)
    if runner is not None:
        at.session_state["runner"] = runner
    return at


def _all_text(at: AppTest) -> str:
    parts = [element.value for element in [*at.markdown, *at.caption, *at.info, *at.warning]]
    return "\n".join(str(part) for part in parts)


def _html(at: AppTest) -> str:
    return "\n".join(str(element.proto.body) for element in at.get("html"))


def _sidebar_html(at: AppTest) -> str:
    return "\n".join(str(element.proto.body) for element in at.sidebar.get("html"))


def test_app_smoke_renders_with_fake_runner(tmp_path: Path) -> None:
    runner = FakeRunner()
    at = _app(tmp_path, runner)

    at.run()
    assert not at.exception
    assert [tab.label for tab in at.tabs] == ["Assistant", "Evaluation", "Tools and logs"]
    assert at.get("bidi_component")  # the hero (AppTest shows custom components as unknown)

    at.session_state["pending_request"] = HeroRequest(text=QUESTION)
    at.run()

    assert not at.exception
    assert runner.calls[0]["text"] == QUESTION
    assert runner.calls[0]["speak"] is True
    page = _html(at)
    assert "Here are three options under fifteen dollars" in page
    assert 'class="sa-table"' in page
    assert 'class="sa-step"' in page
    assert at.session_state["handled_requests"] == 1
    assert "pending_request" not in at.session_state
    for text in (
        "Voice assistant reply",
        "User input",
        'class="sa-pill"',
        "sa-answer",
        ">Comparison<",
    ):
        assert text in page
    assert "You said" not in page and "The assistant said" not in page


def test_app_folds_earlier_turns(tmp_path: Path) -> None:
    at = _app(tmp_path, FakeRunner())
    at.run()
    for _ in range(2):
        at.session_state["pending_request"] = HeroRequest(text=QUESTION)
        at.run()

    assert not at.exception
    page = _html(at)
    assert page.count('class="sa-hist"') == 1
    assert ">1 turn<" in page
    assert all("Earlier in this conversation" not in str(h.value) for h in at.subheader)
    for expander in at.expander:  # neither the old heading nor one expander per turn
        assert "Earlier in this conversation" not in str(expander.label)
        assert not str(expander.label).startswith("Turn ")


def test_app_runs_recorded_audio_from_the_hero(tmp_path: Path) -> None:
    runner = FakeRunner()
    at = _app(tmp_path, runner)
    at.run()

    at.session_state["pending_request"] = HeroRequest(audio=b"RIFF0000WAVE", source="mic")
    at.run()

    assert not at.exception
    assert runner.calls[0]["audio"] == b"RIFF0000WAVE"
    assert runner.calls[0]["text"] is None


def test_app_lists_discovered_tools(tmp_path: Path) -> None:
    runner = FakeRunner()
    runner.deps = SimpleNamespace(toolbox=FakeToolbox())  # type: ignore[attr-defined]
    at = _app(tmp_path, runner)

    at.run()

    assert not at.exception
    sidebar_html = _sidebar_html(at)
    assert ">rag.search<" in sidebar_html
    assert ">web.search<" in sidebar_html
    assert len(at.json) == 2


def test_app_check_again_rediscovers_the_tools(tmp_path: Path) -> None:
    toolbox = FakeToolbox()
    runner = FakeRunner()
    runner.deps = SimpleNamespace(toolbox=toolbox)  # type: ignore[attr-defined]
    at = _app(tmp_path, runner)
    at.run()
    assert "Connected" in _sidebar_html(at)

    def server_down() -> list[object]:
        raise ConnectionError("connection refused")

    toolbox.list_tools = server_down  # type: ignore[method-assign]
    at.button(key="refresh_tools").click()
    at.run()

    assert not at.exception
    assert "Unreachable" in _sidebar_html(at)
    assert "make mcp" in _sidebar_html(at)


def test_app_new_conversation_clears_history(tmp_path: Path) -> None:
    at = _app(tmp_path, FakeRunner())
    at.run()
    at.session_state["pending_request"] = HeroRequest(text=QUESTION)
    at.run()
    thread_before = at.session_state["thread_id"]

    at.button(key="new_conversation").click()
    at.run()

    assert not at.exception
    assert at.session_state["thread_id"] != thread_before
    assert at.session_state["turns"] == []


def test_app_shows_fix_when_runner_cannot_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = types.ModuleType("shopagent.agent.runner")

    def build_runner(settings: Settings | None = None) -> object:
        raise ConnectionError("MCP server unreachable at http://127.0.0.1:8765/mcp")

    broken.build_runner = build_runner  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "shopagent.agent.runner", broken)
    at = _app(tmp_path, runner=None)

    at.run()

    assert not at.exception
    assert any("could not start" in str(error.value) for error in at.error)
    assert any("make mcp" in str(block.value) for block in at.code)


def test_app_renders_evaluation_results(tmp_path: Path) -> None:
    results = tmp_path / "eval" / "results"
    results.mkdir(parents=True)
    (results / "proofagent_baseline.json").write_text(
        json.dumps({"final_score": 7.4, "certification": "SILVER", "per_metric": {"safety": 9.3}})
    )
    (results / "scenarios_baseline.json").write_text(
        json.dumps({"tag": "baseline", "total": 40, "passed": 34, "failures_by_stage": {"asr": 2}})
    )
    (results / "rag_eval_baseline.json").write_text(
        json.dumps({"tag": "baseline", "configs": [{"config": "hybrid", "queries": 40}]})
    )
    at = _app(tmp_path, FakeRunner())

    at.run()

    assert not at.exception
    assert [metric.value for metric in at.metric][:2] == ["74%", "SILVER"]
    sidebar_html = _sidebar_html(at)
    assert ">7.40<" in sidebar_html  # the sidebar's Text score, out of 10


def test_app_hands_a_rejected_request_back_to_the_hero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from shopagent.app import hero

    seen: list[dict[str, object]] = []
    outcomes = iter(
        [
            hero.HeroRejected({"title": "Empty file", "body": "Pick a file that has audio in it."}),
            None,
        ]
    )

    def mount(data: dict[str, object]) -> object:
        seen.append(data)
        return next(outcomes, None)

    monkeypatch.setattr(hero, "mount_hero", mount)
    runner = FakeRunner()
    at = _app(tmp_path, runner)

    at.run()

    assert not at.exception
    assert runner.calls == []
    assert at.session_state["handled_requests"] == 1
    assert seen[-1]["handled"] == 1
    assert seen[-1]["error"] == {"title": "Empty file", "body": "Pick a file that has audio in it."}


# --------------------------------------------------------------------------- model API dialog


@pytest.fixture
def agent_stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """A fake agent stack and a project in ``tmp_path`` for driving the "Model API" dialog.

    ``shopagent.agent.runner`` is replaced: ``build_runner()`` returns the default runner and
    ``build_runner(settings)`` a new fake (its settings go to ``built``, the fake to
    ``runners``). ``get_settings()`` returns key-less settings, the
    script's ``ENV_PATH`` points into ``tmp_path`` (``PROJECT_ROOT`` is read when the script
    runs) and every ``.env`` write is checked to stay there. Streamlit's resource caches
    (the default runner, the process-level override) are process-wide, so they are emptied
    before and after.
    """
    st.cache_resource.clear()
    stack = SimpleNamespace(
        default=FakeRunner(),
        default_error=None,
        built=[],
        runners=[],
        fail=None,
        env=_settings(tmp_path),
    )
    fake = types.ModuleType("shopagent.agent.runner")

    class ShopAgentRunner:  # nothing is one: Apply falls back to build_runner(settings)
        pass

    def build_runner(settings: Settings | None = None) -> object:
        if settings is None:
            if stack.default_error is not None:
                raise stack.default_error
            return stack.default
        if stack.fail is not None:
            raise stack.fail
        stack.built.append(settings)
        stack.runners.append(FakeRunner())
        return stack.runners[-1]

    def with_settings(base: object, settings: Settings) -> object:
        raise AssertionError("the default runner is not a ShopAgentRunner")

    fake.ShopAgentRunner = ShopAgentRunner  # type: ignore[attr-defined]
    fake.build_runner = build_runner  # type: ignore[attr-defined]
    fake.with_settings = with_settings  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "shopagent.agent.runner", fake)
    monkeypatch.setattr(config, "get_settings", lambda: stack.env)
    monkeypatch.setattr(config, "PROJECT_ROOT", tmp_path)
    real_update = model_switch.update_env_file

    def update_env_file(path: Path, updates: dict[str, str], *, template: Path | None) -> None:
        assert path.is_relative_to(tmp_path), "a test must never write the project's .env"
        real_update(path, updates, template=template)

    monkeypatch.setattr(model_switch, "update_env_file", update_env_file)
    yield stack
    st.cache_resource.clear()


def _hero_data(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Record what the hero is mounted with (the component itself does not run in AppTest)."""
    seen: list[dict[str, Any]] = []

    def mount(data: dict[str, Any]) -> None:
        seen.append(data)

    monkeypatch.setattr(hero, "mount_hero", mount)
    return seen


def _ask(at: AppTest) -> None:
    at.session_state["pending_request"] = HeroRequest(text=QUESTION)
    at.run()


def _configure(at: AppTest) -> None:
    at.button(key="configure_model").click()
    at.run()
    assert not at.exception


def _select_provider(at: AppTest, provider: str) -> None:
    """Pick a provider in the open dialog and keep the dialog open.

    In the browser a new provider reruns the dialog straight away (its callback empties the
    Model field); AppTest reruns the whole script, so "Configure" is clicked again to draw
    the dialog in that run too.
    """
    at.selectbox(key="model_dialog_provider").select(provider)
    _configure(at)


def _apply(at: AppTest, provider: str, model: str, api_key: str = "", *, remember: bool) -> None:
    """Fill in the open dialog and press Apply.

    AppTest reruns the whole script instead of the dialog alone, so the dialog is gone in
    the next run; its Apply callback still runs first, as it does in the browser.
    """
    _select_provider(at, provider)
    at.text_input(key="model_dialog_model").input(model)
    if api_key:
        at.text_input(key="model_dialog_api_key").input(api_key)
    box = at.checkbox(key="model_dialog_remember")
    if remember:
        box.check()
    else:
        box.uncheck()
    at.button(key="model_dialog_apply").click()
    at.run()
    assert not at.exception


def test_sidebar_has_a_configure_entry(tmp_path: Path) -> None:
    at = _app(tmp_path, FakeRunner())
    at.run()
    assert not at.exception
    assert at.button(key="configure_model").label == "Configure"
    assert "Key from .env" in _sidebar_html(at)


def test_configure_opens_the_model_dialog(tmp_path: Path) -> None:
    at = _app(tmp_path, FakeRunner(), google_api_key="g-secret-77")
    at.run()
    _configure(at)

    provider = at.selectbox(key="model_dialog_provider")
    assert provider.label == "Provider"
    assert provider.options == ["Google Gemini", "OpenAI", "Anthropic", "Ollama (local)"]
    assert provider.value == "Google Gemini"
    model = at.text_input(key="model_dialog_model")
    assert (model.label, model.value) == ("Model", Settings(_env_file=None).llm_model)
    key = at.text_input(key="model_dialog_api_key")
    assert (key.label, key.placeholder) == ("API key", "Leave empty to keep the current key")
    assert key.value == ""  # the current key is never shown
    remember = at.checkbox(key="model_dialog_remember")
    assert (remember.label, remember.value) == ("Remember on this computer", True)
    assert [b.label for b in at.button if str(b.key).startswith("model_dialog_")] == [
        "Use .env settings",
        "Apply",
    ]
    assert any(c.value == "Choose the model the assistant answers with." for c in at.caption)
    assert "Saved to the .env file on this computer" in _html(at)
    assert "g-secret-77" not in _html(at)


@pytest.mark.parametrize(
    ("provider", "has_key_field", "has_google_field"),
    [("google_genai", True, False), ("openai", True, True), ("ollama", False, True)],
)
def test_dialog_fields_follow_the_provider(
    tmp_path: Path, provider: str, has_key_field: bool, has_google_field: bool
) -> None:
    at = _app(tmp_path, FakeRunner(), llm_provider=provider)
    at.run()
    _configure(at)
    keys = {field.key for field in at.text_input}
    assert ("model_dialog_api_key" in keys) is has_key_field
    assert ("model_dialog_google_key" in keys) is has_google_field
    if has_google_field:
        field = at.text_input(key="model_dialog_google_key")
        assert field.label == "Google API key (voice and live prices)"


def test_a_new_provider_empties_the_model_field(tmp_path: Path) -> None:
    at = _app(tmp_path, FakeRunner())  # Google Gemini with its default model
    at.run()
    _configure(at)
    model = at.text_input(key="model_dialog_model")
    assert model.value == Settings(_env_file=None).llm_model
    assert model.placeholder == "Model name for this provider"

    _select_provider(at, "OpenAI")
    assert at.text_input(key="model_dialog_model").value == ""

    at.text_input(key="model_dialog_model").input("gpt-x")
    _select_provider(at, "Google Gemini")  # back to the provider in effect: its model again
    assert at.text_input(key="model_dialog_model").value == Settings(_env_file=None).llm_model


def test_apply_without_a_model_for_a_new_provider_changes_nothing(
    agent_stack: SimpleNamespace, tmp_path: Path
) -> None:
    at = AppTest.from_file(str(APP_PATH), default_timeout=TIMEOUT_S)
    at.run()
    thread = at.session_state["thread_id"]
    _configure(at)
    _apply(at, "OpenAI", "", "sk-fake-123", remember=True)  # the emptied Model field

    assert at.session_state["thread_id"] == thread
    for key in ("settings", "runner", "model_source"):
        assert key not in at.session_state
    assert agent_stack.built == []
    assert not (tmp_path / ".env").exists()
    assert "Key from .env" in _sidebar_html(at)
    _configure(at)  # AppTest draws the dialog again only on "Configure"
    [error] = at.error
    assert str(error.value) == "Enter a model name for OpenAI."


def test_apply_for_this_session_starts_a_new_conversation_and_reset_restores_env(
    agent_stack: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen = _hero_data(monkeypatch)
    at = AppTest.from_file(str(APP_PATH), default_timeout=TIMEOUT_S)  # nothing injected
    at.run()
    assert not at.exception
    assert "Key from .env" in _sidebar_html(at)
    assert seen[-1]["hint"] == hero.KEY_HINT  # no key yet
    _ask(at)
    assert len(agent_stack.default.calls) == 1 and len(at.session_state["turns"]) == 1
    thread = at.session_state["thread_id"]

    _configure(at)
    _apply(at, "OpenAI", "gpt-x", "sk-fake-123", remember=False)

    [built] = agent_stack.built
    assert (built.llm_provider, built.llm_model, built.mcp_mode) == ("openai", "gpt-x", "inprocess")
    assert built.openai_api_key is not None
    assert built.openai_api_key.get_secret_value() == "sk-fake-123"
    assert at.session_state["model_source"] == "session"
    assert at.session_state["turns"] == [] and at.session_state["thread_id"] != thread
    sidebar = _sidebar_html(at)
    assert "Key for this session" in sidebar
    assert "in-process (this app)" in sidebar
    assert seen[-1]["hint"] is None
    assert at.session_state["model_dialog_api_key"] == ""  # the typed key is cleared
    assert "sk-fake-123" not in sidebar + _html(at) + json.dumps(seen[-1])
    assert not (tmp_path / ".env").exists()
    _ask(at)
    assert len(at.session_state["runner"].calls) == 1
    assert len(agent_stack.default.calls) == 1

    thread = at.session_state["thread_id"]
    _configure(at)
    at.button(key="model_dialog_reset").click()
    at.run()

    assert not at.exception
    for key in ("settings", "runner", "model_source"):
        assert key not in at.session_state
    assert at.session_state["thread_id"] != thread
    assert "Key from .env" in _sidebar_html(at)
    _ask(at)
    assert len(agent_stack.default.calls) == 2  # the global runner answers again


def test_apply_and_remember_saves_for_every_new_session(
    agent_stack: SimpleNamespace, tmp_path: Path
) -> None:
    at = AppTest.from_file(str(APP_PATH), default_timeout=TIMEOUT_S)
    at.run()
    _configure(at)
    _apply(at, "Anthropic", "claude-x", "sk-ant-fake-123", remember=True)

    env = tmp_path / ".env"
    text = env.read_text(encoding="utf-8")
    assert "LLM_PROVIDER=anthropic" in text and "ANTHROPIC_API_KEY=sk-ant-fake-123" in text
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    assert "model_source" not in at.session_state
    assert "Key saved on this computer" in _sidebar_html(at)

    fresh = AppTest.from_file(str(APP_PATH), default_timeout=TIMEOUT_S)  # another browser tab
    fresh.run()
    assert not fresh.exception
    assert "Key saved on this computer" in _sidebar_html(fresh)
    assert "claude-x" in _sidebar_html(fresh)
    assert "sk-ant-fake-123" not in _sidebar_html(fresh) + _html(fresh)
    _ask(fresh)
    assert agent_stack.default.calls == []  # the saved runner answers, not the default one


def _new_tab() -> AppTest:
    """Another browser session of the same server process (nothing injected)."""
    at = AppTest.from_file(str(APP_PATH), default_timeout=TIMEOUT_S)
    at.run()
    assert not at.exception
    return at


def test_another_tab_remembering_a_model_starts_a_new_conversation_here(
    agent_stack: SimpleNamespace, tmp_path: Path
) -> None:
    here = _new_tab()
    _ask(here)  # answered by the default runner, which remembers this thread
    thread = here.session_state["thread_id"]
    assert len(here.session_state["turns"]) == 1

    other = _new_tab()
    _configure(other)
    _apply(other, "Anthropic", "claude-x", "sk-ant-fake-123", remember=True)

    here.run()  # the saved runner knows nothing of this thread: start a new one
    assert not here.exception
    assert here.session_state["thread_id"] != thread
    assert here.session_state["turns"] == []
    _ask(here)
    [saved] = agent_stack.runners
    assert [call["thread_id"] for call in saved.calls] == [here.session_state["thread_id"]]
    assert len(here.session_state["turns"]) == 1


def test_a_tab_with_its_own_model_keeps_its_conversation(
    agent_stack: SimpleNamespace, tmp_path: Path
) -> None:
    here = _new_tab()
    _configure(here)
    _apply(here, "OpenAI", "gpt-x", "sk-fake-123", remember=False)
    _ask(here)
    thread = here.session_state["thread_id"]

    other = _new_tab()
    _configure(other)
    _apply(other, "Anthropic", "claude-x", "sk-ant-fake-123", remember=True)

    here.run()  # this session's own runner still answers it
    assert here.session_state["thread_id"] == thread
    assert len(here.session_state["turns"]) == 1


def test_own_apply_and_reset_keep_the_turns_asked_after_them(
    agent_stack: SimpleNamespace, tmp_path: Path
) -> None:
    at = _new_tab()

    def ask_and_rerun() -> None:
        _ask(at)
        thread = at.session_state["thread_id"]
        at.run()
        assert at.session_state["thread_id"] == thread
        assert len(at.session_state["turns"]) == 1

    _configure(at)
    _apply(at, "OpenAI", "gpt-x", "sk-fake-123", remember=False)
    ask_and_rerun()
    _configure(at)
    at.button(key="model_dialog_reset").click()
    at.run()
    ask_and_rerun()
    _configure(at)
    _apply(at, "Anthropic", "claude-x", "sk-ant-fake-123", remember=True)
    ask_and_rerun()


def test_remembering_saves_a_key_typed_for_this_session_only(
    agent_stack: SimpleNamespace, tmp_path: Path
) -> None:
    agent_stack.env = _settings(tmp_path, google_api_key="g-env-key")  # what .env holds
    at = AppTest.from_file(str(APP_PATH), default_timeout=TIMEOUT_S)
    at.run()
    _configure(at)
    _apply(at, "OpenAI", "gpt-x", "sk-session-typed", remember=False)
    _configure(at)
    _apply(at, "Anthropic", "claude-x", "sk-ant-typed", remember=True)

    text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "ANTHROPIC_API_KEY=sk-ant-typed" in text
    assert "sk-session-typed" not in text and "g-env-key" not in text  # neither typed nor new
    saved = agent_stack.built[-1]
    assert saved.openai_api_key is None  # the session-only OpenAI key stays out
    assert saved.google_api_key is not None
    assert saved.google_api_key.get_secret_value() == "g-env-key"
    assert "Key saved on this computer" in _sidebar_html(at)


def test_apply_that_cannot_start_the_assistant_changes_nothing(
    agent_stack: SimpleNamespace, tmp_path: Path
) -> None:
    agent_stack.fail = RuntimeError("model sk-fake-123 rejected")
    at = AppTest.from_file(str(APP_PATH), default_timeout=TIMEOUT_S)
    at.run()
    thread = at.session_state["thread_id"]
    _configure(at)
    _apply(at, "OpenAI", "gpt-x", "sk-fake-123", remember=True)

    assert "model_source" not in at.session_state and "runner" not in at.session_state
    assert at.session_state["thread_id"] == thread
    assert not (tmp_path / ".env").exists()
    _configure(at)  # the dialog shows why, with the key masked
    [error] = at.error
    assert str(error.value).startswith("Couldn't start the assistant with this model:")
    assert "sk-fake-123" not in str(error.value)
    assert "Key from .env" in _sidebar_html(at)


def test_failed_apply_never_shows_or_logs_a_key_in_effect(
    agent_stack: SimpleNamespace, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    # Short, non-standard keys that redact()'s patterns do not recognise.
    agent_stack.env = _settings(tmp_path, openai_api_key="k1x", serper_api_key="s2y")
    agent_stack.fail = RuntimeError("provider rejected k1x; search said s2y")
    caplog.set_level(logging.WARNING)
    at = AppTest.from_file(str(APP_PATH), default_timeout=TIMEOUT_S)
    at.run()
    _configure(at)
    _apply(at, "OpenAI", "gpt-x", remember=False)  # the key field left empty: k1x is inherited

    _configure(at)
    [error] = at.error
    assert "provider rejected" in str(error.value)
    assert "k1x" not in str(error.value) and "s2y" not in str(error.value)
    assert "Could not switch the model" in caplog.text
    assert "k1x" not in caplog.text and "s2y" not in caplog.text


def test_failed_remembered_apply_hides_the_saved_keys_too(
    agent_stack: SimpleNamespace, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    agent_stack.env = _settings(tmp_path, openai_api_key="k9z")  # saved in .env
    caplog.set_level(logging.WARNING)
    at = AppTest.from_file(str(APP_PATH), default_timeout=TIMEOUT_S)
    at.run()
    _configure(at)
    _apply(at, "OpenAI", "gpt-x", "sk-fake-123", remember=False)  # the session replaces k9z
    agent_stack.fail = RuntimeError("the saved key k9z was rejected")
    _configure(at)
    _apply(at, "OpenAI", "gpt-y", remember=True)  # merged into the saved settings

    _configure(at)
    [error] = at.error
    assert "was rejected" in str(error.value) and "k9z" not in str(error.value)
    assert "Could not switch the model" in caplog.text and "k9z" not in caplog.text


def test_a_default_runner_failing_on_apply_is_logged_without_keys(
    agent_stack: SimpleNamespace, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    agent_stack.env = _settings(tmp_path, openai_api_key="k1x")  # what the default runner uses
    agent_stack.default_error = ConnectionError("default start refused k1x")
    caplog.set_level(logging.WARNING)
    at = _app(tmp_path, FakeRunner())  # injected, so the default runner is first needed on Apply
    at.run()
    _configure(at)
    _apply(at, "OpenAI", "gpt-x", "sk-fake-123", remember=False)

    assert at.session_state["model_source"] == "session"  # Apply works without it
    assert "Default runner unavailable" in caplog.text
    assert "k1x" not in caplog.text


def test_tools_address_names_the_in_process_server(tmp_path: Path) -> None:
    runner = FakeRunner()
    runner.deps = SimpleNamespace(toolbox=FakeToolbox())  # type: ignore[attr-defined]
    at = _app(tmp_path, runner, mcp_mode="inprocess")
    at.run()
    assert not at.exception
    assert "in-process (this app)" in _sidebar_html(at)
    assert any("in-process (this app)" in str(c.value) for c in at.caption)
    assert "127.0.0.1:8765" not in _sidebar_html(at)
