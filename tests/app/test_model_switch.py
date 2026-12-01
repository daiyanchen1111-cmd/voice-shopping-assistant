"""Switching the model API from the page: session and process overrides, ``.env`` writes."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace

from pydantic import SecretStr

from shopagent.app import components as ui
from shopagent.app import sidebar_cards as sb
from shopagent.app.hero import hero_data
from shopagent.app.model_config import ModelChoice
from shopagent.app.model_switch import (
    NO_INDEX,
    SHADOWED,
    UNSAVABLE,
    UNWRITABLE,
    apply_model,
    key_source,
    reset_model,
)
from shopagent.config import Settings
from tests.fakes import FakeRunner

BASE = Settings(
    _env_file=None, llm_provider="google_genai", llm_model="gemini-x", google_api_key="g-old"
)


class ClosableToolbox:
    """A toolbox that remembers being closed (``MCPToolbox.close`` stops its thread)."""

    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


def closable_runner() -> FakeRunner:
    runner = FakeRunner()
    runner.deps = SimpleNamespace(toolbox=ClosableToolbox())  # type: ignore[attr-defined]
    return runner


def closed(runner: object) -> bool:
    return bool(runner.deps.toolbox.closed)  # type: ignore[attr-defined]


class Recorder:
    def __init__(self, error: Exception | None = None, *, closable: bool = False) -> None:
        self.calls: list[Settings] = []
        self.runners: list[FakeRunner] = []
        self.error = error
        self.closable = closable

    def __call__(self, base: object, settings: Settings) -> object:
        if self.error:
            raise self.error
        self.calls.append(settings)
        runner = closable_runner() if self.closable else FakeRunner()
        self.runners.append(runner)
        return runner


def _apply(
    tmp_path: Path,
    choice: ModelChoice,
    build: Recorder,
    state: dict[str, object],
    process: dict[str, object],
    environ: Mapping[str, str] | None = None,
    base_runner: object | None = None,
    base_settings: Settings = BASE,
    saved_settings: Settings = BASE,
) -> str | None:
    """Apply ``choice``; ``BASE`` stands for the ``.env`` settings unless told otherwise."""
    (tmp_path / ".env.example").write_text(
        "LLM_PROVIDER=google_genai\nLLM_MODEL=gemini-x\nOPENAI_API_KEY=\n"
    )
    return apply_model(
        choice,
        state=state,
        process=process,
        base_settings=base_settings,
        saved_settings=saved_settings,
        base_runner=base_runner if base_runner is not None else object(),
        env_path=tmp_path / ".env",
        env_template=tmp_path / ".env.example",
        build=build,
        environ=environ or {},
    )


def test_apply_for_this_session_only_touches_the_session(tmp_path: Path) -> None:
    state: dict[str, object] = {}
    process: dict[str, object] = {}
    build = Recorder()
    choice = ModelChoice("openai", "gpt-x", "sk-session", remember=False)
    assert _apply(tmp_path, choice, build, state, process) is None
    assert build.calls[0].llm_provider == "openai" and build.calls[0].mcp_mode == "inprocess"
    assert state["model_source"] == "session" and state["settings"] is build.calls[0]
    assert state["runner"] is build.runners[0]
    assert process == {} and not (tmp_path / ".env").exists()
    assert key_source(state, process) == "session"


def test_apply_and_remember_writes_env_and_sets_the_process_override(tmp_path: Path) -> None:
    state: dict[str, object] = {"settings": BASE, "runner": object(), "model_source": "session"}
    process: dict[str, object] = {}
    build = Recorder()
    choice = ModelChoice("openai", "gpt-x", "sk-saved")
    assert _apply(tmp_path, choice, build, state, process) is None
    text = (tmp_path / ".env").read_text()
    assert "LLM_PROVIDER=openai" in text and "OPENAI_API_KEY=sk-saved" in text
    assert process["settings"] is build.calls[0] and process["runner"] is build.runners[0]
    assert state == {}
    assert key_source(state, process) == "saved"


def test_remembering_after_a_session_apply_saves_the_session_keys(tmp_path: Path) -> None:
    state: dict[str, object] = {}
    process: dict[str, object] = {}
    first = ModelChoice("openai", "gpt-x", "sk-SESSIONONLY", "g-SESSIONONLY", remember=False)
    assert _apply(tmp_path, first, Recorder(), state, process) is None
    session = state["settings"]
    assert isinstance(session, Settings)

    again = ModelChoice("openai", "gpt-y")  # remembered, both key fields left empty
    assert _apply(tmp_path, again, Recorder(), state, process, base_settings=session) is None

    text = (tmp_path / ".env").read_text()
    assert "OPENAI_API_KEY=sk-SESSIONONLY" in text and "GOOGLE_API_KEY=g-SESSIONONLY" in text
    assert "LLM_MODEL=gpt-y" in text
    saved = process["settings"]
    assert isinstance(saved, Settings) and saved.openai_api_key is not None
    assert saved.openai_api_key.get_secret_value() == "sk-SESSIONONLY"
    assert key_source(state, process) == "saved"


def test_remembering_with_empty_key_fields_writes_no_key(tmp_path: Path) -> None:
    keyed = BASE.model_copy(update={"openai_api_key": SecretStr("sk-from-env")})
    state: dict[str, object] = {}
    process: dict[str, object] = {"settings": keyed, "runner": object()}  # not this session's
    choice = ModelChoice("openai", "gpt-y")
    out = _apply(
        tmp_path, choice, Recorder(), state, process, base_settings=keyed, saved_settings=keyed
    )
    assert out is None
    text = (tmp_path / ".env").read_text()
    assert "LLM_PROVIDER=openai" in text and "LLM_MODEL=gpt-y" in text
    assert "OPENAI_API_KEY=\n" in text  # the template's empty line is left as it was
    assert "GOOGLE_API_KEY" not in text
    assert "sk-from-env" not in text and "g-old" not in text


def _secret(settings: object, field: str) -> str | None:
    value = getattr(settings, field)
    return value.get_secret_value() if value is not None else None


def test_a_session_only_key_never_reaches_the_process_override(tmp_path: Path) -> None:
    env = Settings(_env_file=None, llm_provider="google_genai", google_api_key="g-env")
    state: dict[str, object] = {}
    process: dict[str, object] = {}

    def apply(choice: ModelChoice) -> str | None:
        effective = state.get("settings") or process.get("settings") or env
        saved = process.get("settings") or env
        assert isinstance(effective, Settings) and isinstance(saved, Settings)
        return _apply(
            tmp_path,
            choice,
            Recorder(),
            state,
            process,
            base_settings=effective,
            saved_settings=saved,
        )

    assert apply(ModelChoice("openai", "gpt-x", "sk-SESSIONONLY", remember=False)) is None
    assert apply(ModelChoice("anthropic", "claude-x", "sk-ant-typed")) is None  # remembered
    assert _secret(process["settings"], "openai_api_key") is None
    assert _secret(process["settings"], "anthropic_api_key") == "sk-ant-typed"
    assert apply(ModelChoice("openai", "gpt-y")) is None  # remembered, key left empty
    text = (tmp_path / ".env").read_text()
    assert "SESSIONONLY" not in text
    assert _secret(process["settings"], "openai_api_key") is None  # not without .env having it


def test_an_inherited_key_is_not_copied_into_env(tmp_path: Path) -> None:
    exported = Settings(_env_file=None, llm_provider="google_genai", google_api_key="g-EXPORTED")
    environ = {"GOOGLE_API_KEY": "g-EXPORTED"}
    state: dict[str, object] = {}
    process: dict[str, object] = {}
    first = ModelChoice("openai", "gpt-x", "sk-SESSIONONLY", remember=False)
    out = _apply(
        tmp_path,
        first,
        Recorder(),
        state,
        process,
        environ,
        base_settings=exported,
        saved_settings=exported,
    )
    assert out is None
    session = state["settings"]
    assert isinstance(session, Settings) and _secret(session, "google_api_key") == "g-EXPORTED"

    out = _apply(
        tmp_path,
        ModelChoice("openai", "gpt-y"),
        Recorder(),
        state,
        process,
        environ,
        base_settings=session,
        saved_settings=exported,
    )
    assert out is None  # not SHADOWED: GOOGLE_API_KEY is not written at all
    text = (tmp_path / ".env").read_text()
    assert "OPENAI_API_KEY=sk-SESSIONONLY" in text  # typed in this session: saved
    assert "GOOGLE_API_KEY" not in text and "g-EXPORTED" not in text


def test_an_inherited_unsavable_key_does_not_block_remembering(tmp_path: Path) -> None:
    env = Settings(_env_file=None, llm_provider="google_genai", google_api_key="g#quoted")
    state: dict[str, object] = {}
    process: dict[str, object] = {}
    first = ModelChoice("openai", "gpt-x", "sk-SESSIONONLY", remember=False)
    assert (
        _apply(tmp_path, first, Recorder(), state, process, base_settings=env, saved_settings=env)
        is None
    )
    session = state["settings"]
    assert isinstance(session, Settings)
    again = ModelChoice("openai", "gpt-y", "sk-typed-now")
    out = _apply(
        tmp_path, again, Recorder(), state, process, base_settings=session, saved_settings=env
    )
    assert out is None
    text = (tmp_path / ".env").read_text()
    assert "OPENAI_API_KEY=sk-typed-now" in text and "#quoted" not in text


def test_a_gemini_key_in_env_gets_no_duplicate_google_line(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("GEMINI_API_KEY=g-gem\n")
    env = Settings(_env_file=tmp_path / ".env", llm_provider="google_genai")
    assert _secret(env, "google_api_key") == "g-gem"
    state: dict[str, object] = {}
    process: dict[str, object] = {}
    first = ModelChoice("openai", "gpt-x", "sk-SESSIONONLY", remember=False)
    assert (
        _apply(tmp_path, first, Recorder(), state, process, base_settings=env, saved_settings=env)
        is None
    )
    session = state["settings"]
    assert isinstance(session, Settings)
    out = _apply(
        tmp_path,
        ModelChoice("openai", "gpt-y"),
        Recorder(),
        state,
        process,
        base_settings=session,
        saved_settings=env,
    )
    assert out is None
    text = (tmp_path / ".env").read_text()
    assert "GOOGLE_API_KEY" not in text and text.count("g-gem") == 1


def test_apply_without_index_explains_how_to_build_it(tmp_path: Path) -> None:
    state: dict[str, object] = {}
    process: dict[str, object] = {}
    choice = ModelChoice("openai", "gpt-x", "sk")
    out = _apply(tmp_path, choice, Recorder(FileNotFoundError("index")), state, process)
    assert out == "Build the catalog first: run make data, then make preprocess index."
    assert out == NO_INDEX
    assert state == {} and process == {} and not (tmp_path / ".env").exists()


def test_apply_reports_an_unsavable_value(tmp_path: Path) -> None:
    state: dict[str, object] = {}
    process: dict[str, object] = {}
    out = _apply(tmp_path, ModelChoice("openai", "gpt x", "sk"), Recorder(), state, process)
    assert out == "That value can't be saved." == UNSAVABLE
    assert state == {} and process == {}


def test_apply_reports_an_unwritable_env_file(tmp_path: Path) -> None:
    (tmp_path / ".env").mkdir()  # reading it raises IsADirectoryError, an OSError
    old = closable_runner()
    state: dict[str, object] = {"settings": BASE, "runner": old, "model_source": "session"}
    process: dict[str, object] = {}
    build = Recorder(closable=True)
    out = _apply(tmp_path, ModelChoice("openai", "gpt-x", "sk"), build, state, process)
    assert out == "Couldn't write the .env file on this computer." == UNWRITABLE
    assert state == {"settings": BASE, "runner": old, "model_source": "session"}
    assert process == {} and not closed(old)
    assert closed(build.runners[0])  # the runner built for nothing is shut down


def test_apply_warns_when_an_env_var_shadows_the_key(tmp_path: Path) -> None:
    process: dict[str, object] = {}
    out = _apply(
        tmp_path,
        ModelChoice("openai", "gpt-x", "sk"),
        Recorder(),
        {},
        process,
        environ={"OPENAI_API_KEY": "x"},
    )
    assert out == "An environment variable overrides this key after restart." == SHADOWED
    assert "settings" in process  # the choice is in effect anyway


def test_a_session_only_apply_ignores_shadowing_env_vars(tmp_path: Path) -> None:
    choice = ModelChoice("openai", "gpt-x", "sk", remember=False)
    environ = {"OPENAI_API_KEY": "x", "LLM_PROVIDER": "google_genai"}
    assert _apply(tmp_path, choice, Recorder(), {}, {}, environ=environ) is None


def test_reset_model_drops_only_the_session_override() -> None:
    state: dict[str, object] = {
        "settings": BASE,
        "runner": object(),
        "model_source": "session",
        "turns": [],
    }
    process: dict[str, object] = {"settings": BASE}
    reset_model(state)
    assert state == {"turns": []} and key_source(state, process) == "saved"


def test_key_source_without_overrides_is_the_env_file() -> None:
    assert key_source({}, {}) == "env"
    assert key_source({"settings": BASE, "runner": object()}, {}) == "env"  # injected


def test_a_session_apply_closes_the_session_runner_it_replaces(tmp_path: Path) -> None:
    old, base = closable_runner(), closable_runner()
    state: dict[str, object] = {"settings": BASE, "runner": old, "model_source": "session"}
    choice = ModelChoice("openai", "gpt-x", "sk", remember=False)
    assert _apply(tmp_path, choice, Recorder(), state, {}, base_runner=base) is None
    assert closed(old) and not closed(base)


def test_remembering_closes_the_runners_it_replaces(tmp_path: Path) -> None:
    session, saved, base = closable_runner(), closable_runner(), closable_runner()
    state: dict[str, object] = {"settings": BASE, "runner": session, "model_source": "session"}
    process: dict[str, object] = {"settings": BASE, "runner": saved}
    choice = ModelChoice("openai", "gpt-x", "sk")
    assert _apply(tmp_path, choice, Recorder(), state, process, base_runner=base) is None
    assert closed(session) and closed(saved) and not closed(base)


def test_an_injected_runner_is_left_open(tmp_path: Path) -> None:
    injected = closable_runner()  # put there by a test or a caller, not by apply_model
    state: dict[str, object] = {"runner": injected}
    choice = ModelChoice("openai", "gpt-x", "sk", remember=False)
    assert _apply(tmp_path, choice, Recorder(), state, {}) is None
    assert not closed(injected)
    reset_model(state)
    assert not closed(injected)


def test_reset_closes_the_session_runner() -> None:
    session = closable_runner()
    state: dict[str, object] = {"settings": BASE, "runner": session, "model_source": "session"}
    reset_model(state)
    assert closed(session) and state == {}


def test_apply_never_renders_the_key(tmp_path: Path) -> None:
    state: dict[str, object] = {}
    process: dict[str, object] = {}
    build = Recorder()
    choice = ModelChoice("openai", "gpt-x", "sk-secret-123", remember=False)
    _apply(tmp_path, choice, build, state, process)
    new = build.calls[0]
    html = sb.models_card_html(new, key_source(state, process))
    data = hero_data(None, handled=0, live_search=True, runner_ready=True, speak=True, fresh=False)
    assert "sk-secret-123" not in html + json.dumps(data) + repr(new) + repr(state)


# --------------------------------------------------------------------------- dialog form


def test_dialog_choice_reads_the_form() -> None:
    values = {
        "model_dialog_provider": "OpenAI",
        "model_dialog_model": " gpt-x ",
        "model_dialog_api_key": "sk-1",
        "model_dialog_google_key": "g-1",
        "model_dialog_remember": False,
    }
    choice = ui.dialog_choice(values, BASE)
    assert isinstance(choice, ModelChoice)
    assert (choice.provider, choice.model, choice.remember) == ("openai", "gpt-x", False)
    assert (choice.api_key, choice.google_key) == ("sk-1", "g-1")


def test_dialog_choice_keeps_the_current_model_when_blank() -> None:
    form = {"model_dialog_provider": "Anthropic", "model_dialog_model": " "}
    current = Settings(_env_file=None, llm_provider="anthropic", llm_model="m0")
    choice = ui.dialog_choice(form, current)
    assert isinstance(choice, ModelChoice)
    assert (choice.provider, choice.model, choice.remember) == ("anthropic", "m0", True)
    assert (choice.api_key, choice.google_key) == ("", "")


def test_dialog_choice_needs_a_model_name_for_a_new_provider() -> None:
    form = {
        "model_dialog_provider": "OpenAI",
        "model_dialog_model": " ",
        "model_dialog_api_key": "k",
    }
    assert ui.dialog_choice(form, BASE) == "Enter a model name for OpenAI."  # BASE is Gemini
    ollama = ui.dialog_choice({"model_dialog_provider": "Ollama (local)"}, BASE)
    assert ollama == "Enter a model name for Ollama (local)."


def test_dialog_choice_ignores_fields_the_provider_hides() -> None:
    hidden = {
        "model_dialog_model": "m",
        "model_dialog_api_key": "sk-1",
        "model_dialog_google_key": "g-1",
    }
    ollama = ui.dialog_choice({"model_dialog_provider": "Ollama (local)", **hidden}, BASE)
    assert isinstance(ollama, ModelChoice)
    assert (ollama.provider, ollama.api_key, ollama.google_key) == ("ollama", "", "g-1")
    google = ui.dialog_choice({"model_dialog_provider": "Google Gemini", **hidden}, BASE)
    assert isinstance(google, ModelChoice)
    assert (google.provider, google.api_key, google.google_key) == ("google_genai", "sk-1", "")
