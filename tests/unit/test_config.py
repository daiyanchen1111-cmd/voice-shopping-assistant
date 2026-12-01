import pytest

from shopagent.config import Settings


def test_settings_defaults() -> None:
    settings = Settings(_env_file=None)

    assert settings.llm_provider == "google_genai"
    assert settings.llm_model == "gemini-3.5-flash-lite"
    assert settings.tts_model == "gemini-3.8-flash-lite-tts"
    assert settings.web_cache_ttl_s == 300
    assert settings.web_rate_limit_rps == 1.0
    assert settings.web_rate_burst == 3
    assert settings.max_tool_calls == 6
    assert settings.spoken_max_words == 36
    assert settings.mcp_url == "http://127.0.0.1:8765/mcp"
    assert settings.google_api_key is None


def test_gemini_key_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-test-key")

    settings = Settings(_env_file=None)

    assert settings.google_api_key is not None
    assert settings.google_api_key.get_secret_value() == "AIza-test-key"


def test_model_for_role_uses_override() -> None:
    settings = Settings(_env_file=None, router_model="gemini-flash-lite-latest")

    assert settings.model_for("router") == "gemini-flash-lite-latest"
    assert settings.model_for("answer") == "gemini-3.5-flash-lite"


def test_has_llm_credentials_depends_on_provider() -> None:
    assert not Settings(_env_file=None).has_llm_credentials
    assert Settings(_env_file=None, google_api_key="k").has_llm_credentials
    assert Settings(_env_file=None, llm_provider="ollama").has_llm_credentials


def test_empty_google_key_falls_back_to_gemini_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "")
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-real-key")

    settings = Settings(_env_file=None)

    assert settings.google_api_key is not None
    assert settings.google_api_key.get_secret_value() == "AIza-real-key"


def test_empty_keys_count_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SERPER_API_KEY", "")

    settings = Settings(_env_file=None, google_api_key="")

    assert settings.serper_api_key is None
    assert settings.google_api_key is None
    assert not settings.has_llm_credentials


def test_model_chain_defaults_to_the_provider_fallback() -> None:
    settings = Settings(_env_file=None)

    # A different model, not the `gemini-flash-lite-latest` alias: that alias resolves to
    # gemini-3.5-flash-lite and shares its per-model rate limit.
    assert settings.model_chain("router") == ("gemini-3.5-flash-lite", "gemma-4-26b-a4b-it")
    assert settings.llm_requests_per_minute is None


def test_model_chain_puts_the_role_model_first_without_duplicates() -> None:
    settings = Settings(
        _env_file=None, planner_model="gemini-x", llm_fallback_models=" gemini-y, gemini-x ,"
    )

    assert settings.model_chain("planner") == ("gemini-x", "gemini-y")
    assert settings.model_chain("router") == ("gemini-3.5-flash-lite", "gemini-y", "gemini-x")


def test_fallback_models_can_be_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_FALLBACK_MODELS", "none")

    assert Settings(_env_file=None).model_chain("answer") == ("gemini-3.5-flash-lite",)


def test_other_providers_have_no_default_fallback() -> None:
    settings = Settings(_env_file=None, llm_provider="openai", llm_model="gpt-4.1-mini")

    assert settings.model_chain("critic") == ("gpt-4.1-mini",)


def test_tts_model_chain_adds_a_second_gemini_tts_model() -> None:
    assert Settings(_env_file=None).tts_model_chain() == (
        "gemini-3.8-flash-lite-tts",
        "gemini-3.1-flash-tts-preview",
    )


def test_tts_fallback_models_can_be_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TTS_FALLBACK_MODELS", "none")

    assert Settings(_env_file=None).tts_model_chain() == ("gemini-3.8-flash-lite-tts",)


def test_live_search_defaults_fit_gemini_google_search() -> None:
    settings = Settings(_env_file=None)

    # Flash-Lite answered price questions from memory without searching (no grounding);
    # Flash searched every time but took 8-19 s, so the web and MCP timeouts cover that.
    assert settings.web_search_model == "gemini-3.5-flash"
    assert settings.web_timeout_s >= 25
    assert settings.mcp_timeout_s > settings.web_timeout_s
