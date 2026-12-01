from shopagent.app.model_config import (
    ENV_NAMES,
    KEY_FIELDS,
    PROVIDERS,
    ModelChoice,
    env_updates,
    merged_settings,
    shadowing_env_vars,
)
from shopagent.config import Settings

BASE = Settings(
    _env_file=None,
    llm_provider="google_genai",
    llm_model="gemini-x",
    google_api_key="g-old",
    degraded_mode=True,
)


def test_provider_names_and_values() -> None:
    assert list(PROVIDERS.items()) == [
        ("Google Gemini", "google_genai"),
        ("OpenAI", "openai"),
        ("Anthropic", "anthropic"),
        ("Ollama (local)", "ollama"),
    ]
    assert KEY_FIELDS == {
        "google_genai": "google_api_key",
        "openai": "openai_api_key",
        "anthropic": "anthropic_api_key",
    }
    assert ENV_NAMES == {
        "google_api_key": "GOOGLE_API_KEY",
        "openai_api_key": "OPENAI_API_KEY",
        "anthropic_api_key": "ANTHROPIC_API_KEY",
    }


def test_merged_settings_switches_provider_model_and_key() -> None:
    s = merged_settings(BASE, ModelChoice(provider="openai", model=" gpt-x ", api_key="sk-new"))
    assert (s.llm_provider, s.llm_model, s.degraded_mode, s.mcp_mode) == (
        "openai",
        "gpt-x",
        False,
        "inprocess",
    )
    assert s.openai_api_key is not None and s.openai_api_key.get_secret_value() == "sk-new"
    assert s.google_api_key is not None and s.google_api_key.get_secret_value() == "g-old"


def test_merged_settings_keeps_the_key_when_left_empty() -> None:
    s = merged_settings(BASE, ModelChoice(provider="google_genai", model="", api_key=""))
    assert s.llm_model == "gemini-x" and s.google_api_key.get_secret_value() == "g-old"  # type: ignore[union-attr]


def test_merged_settings_uses_the_extra_google_key_for_other_providers() -> None:
    s = merged_settings(
        BASE, ModelChoice(provider="anthropic", model="c", api_key="a-k", google_key="g-new")
    )
    assert s.google_api_key.get_secret_value() == "g-new"  # type: ignore[union-attr]
    assert s.anthropic_api_key.get_secret_value() == "a-k"  # type: ignore[union-attr]


def test_merged_settings_ignores_the_extra_google_key_for_google() -> None:
    choice = ModelChoice(provider="google_genai", model="g", api_key="g-main", google_key="g-x")

    assert merged_settings(BASE, choice).google_api_key.get_secret_value() == "g-main"  # type: ignore[union-attr]
    assert env_updates(choice) == {
        "LLM_PROVIDER": "google_genai",
        "LLM_MODEL": "g",
        "GOOGLE_API_KEY": "g-main",
    }


def test_merged_settings_for_ollama_needs_no_key() -> None:
    s = merged_settings(BASE, ModelChoice(provider="ollama", model="llama3", api_key="ignored"))
    assert s.llm_provider == "ollama" and s.has_llm_credentials
    assert env_updates(ModelChoice(provider="ollama", model="llama3", api_key="ignored")) == {
        "LLM_PROVIDER": "ollama",
        "LLM_MODEL": "llama3",
    }


def test_merged_settings_leaves_the_base_untouched() -> None:
    merged_settings(BASE, ModelChoice(provider="openai", model="gpt-x", api_key="sk-new"))

    assert (BASE.llm_provider, BASE.degraded_mode, BASE.openai_api_key) == (
        "google_genai",
        True,
        None,
    )


TUNED = BASE.model_copy(
    update={
        "router_model": "gemini-r",
        "planner_model": "gemini-p",
        "answer_model": "gemini-a",
        "critic_model": "gemini-c",
        "llm_fallback_models": "gemini-f",
    }
)
ROLE_FIELDS = ("router_model", "planner_model", "answer_model", "critic_model")


def test_switching_provider_drops_the_old_role_and_fallback_models() -> None:
    s = merged_settings(TUNED, ModelChoice(provider="openai", model="gpt-x", api_key="sk"))

    assert [getattr(s, name) for name in (*ROLE_FIELDS, "llm_fallback_models")] == [None] * 5
    assert s.model_chain("router") == ("gpt-x",)


def test_same_provider_keeps_the_role_and_fallback_models() -> None:
    s = merged_settings(TUNED, ModelChoice(provider="google_genai", model="gemini-y"))

    assert [getattr(s, name) for name in ROLE_FIELDS] == [
        "gemini-r",
        "gemini-p",
        "gemini-a",
        "gemini-c",
    ]
    assert s.llm_fallback_models == "gemini-f"
    assert s.model_chain("answer") == ("gemini-a", "gemini-f")


def test_env_updates_lists_only_filled_keys() -> None:
    assert env_updates(
        ModelChoice(provider="openai", model="gpt-x", api_key="sk", google_key="g")
    ) == {
        "LLM_PROVIDER": "openai",
        "LLM_MODEL": "gpt-x",
        "OPENAI_API_KEY": "sk",
        "GOOGLE_API_KEY": "g",
    }
    assert env_updates(ModelChoice(provider="anthropic", model=" c ")) == {
        "LLM_PROVIDER": "anthropic",
        "LLM_MODEL": "c",
    }


def test_shadowing_env_vars_lists_exported_names() -> None:
    assert shadowing_env_vars(
        {"OPENAI_API_KEY": "x", "LLM_MODEL": "y"}, {"OPENAI_API_KEY": "z"}
    ) == ["OPENAI_API_KEY"]


def test_shadowing_env_vars_matches_how_settings_reads_the_environment() -> None:
    updates = {"LLM_PROVIDER": "openai", "LLM_MODEL": "m", "GOOGLE_API_KEY": "g"}

    # GEMINI_API_KEY fills the same setting; environment names are case-insensitive.
    assert shadowing_env_vars(updates, {"GEMINI_API_KEY": "e", "llm_model": "n"}) == [
        "GOOGLE_API_KEY",
        "LLM_MODEL",
    ]
    assert shadowing_env_vars(updates, {"HOME": "/x"}) == []


def test_model_choice_repr_hides_keys() -> None:
    assert "sk-secret" not in repr(ModelChoice(provider="openai", model="m", api_key="sk-secret"))
    assert "g-secret" not in repr(ModelChoice(provider="openai", model="m", google_key="g-secret"))
