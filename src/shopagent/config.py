"""Application settings, loaded from environment variables and the project `.env` file.

Every tunable value of the system lives here so that no module hard-codes a model name,
threshold or path. Field names map to upper-case environment variables
(``llm_model`` ↔ ``LLM_MODEL``).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Final, Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from shopagent.schemas import RAG_MAX_K, RAG_MIN_K

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"

LLMProvider = Literal["google_genai", "openai", "anthropic", "ollama"]
ModelRole = Literal["router", "planner", "answer", "critic"]
TTSProvider = Literal["gemini", "say"]
WebSearchProvider = Literal["auto", "serper", "gemini"]
GEMINI_API_VERSION: Final = "v1beta"
"""Gemini API version for speech output and Google Search grounding (absent from v1)."""
GEMINI_MIN_TIMEOUT_S: Final = 10.0
"""Shortest request deadline the Gemini API accepts ("Minimum allowed deadline is 10s")."""
WebFixture = Literal["", "conflict", "empty", "wrong", "injection"]
GuardrailMode = Literal["enforce", "monitor", "off"]
NANO_MCP_URL: Final = "https://nano.proofagent.ai/mcp"
"""ProofAgent Nano guardrail, served as a remote MCP server (Streamable HTTP, stateless)."""

DEFAULT_FALLBACK_MODELS: Final[dict[LLMProvider, tuple[str, ...]]] = {
    "google_genai": ("gemma-4-26b-a4b-it",),
}
"""Models tried, in order, when the configured one fails (overloaded, quota, timeout).

A fallback must be a different model, not an alias: ``gemini-flash-lite-latest`` resolves
to ``gemini-3.5-flash-lite`` and shares its per-model rate limit.
"""
DEFAULT_TTS_FALLBACK_MODELS: Final = ("gemini-3.1-flash-tts-preview",)
"""Gemini TTS models tried after ``TTS_MODEL`` (free tier: 10 requests a day per model)."""
NO_FALLBACK: Final = "none"


class Settings(BaseSettings):
    """Typed configuration for every subsystem (LLM, retrieval, MCP, voice, agent policy)."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
        env_ignore_empty=True,  # `KEY=` lines in .env mean "not set"
    )

    # --- LLM ---------------------------------------------------------------------------
    llm_provider: LLMProvider = "google_genai"
    llm_model: str = "gemini-3.5-flash-lite"
    # Comma-separated; unset → DEFAULT_FALLBACK_MODELS for the provider, "none" → no fallback.
    llm_fallback_models: str | None = None
    router_model: str | None = None
    planner_model: str | None = None
    answer_model: str | None = None
    critic_model: str | None = None
    llm_temperature: float = Field(default=0.1, ge=0.0, le=2.0)
    llm_timeout_s: float = Field(default=15.0, gt=0)
    llm_max_retries: int = Field(default=1, ge=0)
    # Client-side cap per model (free tier: 15/min); unset = no limit. Requests are spaced.
    llm_requests_per_minute: float | None = Field(default=None, gt=0)
    google_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("GOOGLE_API_KEY", "GEMINI_API_KEY")
    )
    openai_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    ollama_base_url: str = "http://localhost:11434"

    # --- Retrieval -----------------------------------------------------------------------
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    reranker_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    use_reranker: bool = False

    # --- Paths ---------------------------------------------------------------------------
    project_root: Path = PROJECT_ROOT
    data_dir: Path = DATA_DIR
    external_dir: Path = DATA_DIR / "external"
    interim_dir: Path = DATA_DIR / "interim"
    processed_dir: Path = DATA_DIR / "processed"
    index_dir: Path = DATA_DIR / "index"
    prompts_dir: Path = PROJECT_ROOT / "prompts"
    log_dir: Path = PROJECT_ROOT / "logs"
    audio_dir: Path = PROJECT_ROOT / "audio_out"
    fixtures_dir: Path = PROJECT_ROOT / "eval" / "fixtures"

    # --- MCP server ----------------------------------------------------------------------
    # "http": connect to the standalone server (`make mcp`); "inprocess": run the same MCP
    # server inside this process over the SDK's in-memory transport (CLI/eval convenience).
    mcp_mode: Literal["http", "inprocess"] = "http"
    mcp_url: str = "http://127.0.0.1:8765/mcp"
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8765
    mcp_timeout_s: float = Field(default=35.0, gt=0)  # longer than a web search

    # --- Web search (MCP tool `web.search`) ------------------------------------------------
    serper_api_key: SecretStr | None = None
    # "auto": Serper when SERPER_API_KEY is set, else Gemini Google Search grounding when a
    # Google key is set, else not configured.
    web_search_provider: WebSearchProvider = "auto"
    # Flash-Lite answered from memory without searching; Flash grounds reliably (8-19 s).
    web_search_model: str = "gemini-3.5-flash"
    web_cache_ttl_s: int = Field(default=300, ge=60, le=3600)
    web_cache_size: int = Field(default=512, gt=0)
    web_rate_limit_rps: float = Field(default=1.0, gt=0)
    web_rate_burst: int = Field(default=3, ge=1)
    web_daily_cap: int = Field(default=300, ge=1)
    web_timeout_s: float = Field(default=25.0, gt=0)
    web_search_fixture: WebFixture = ""

    # --- Runtime guardrail: ProofAgent Nano over MCP ---------------------------------------
    # "enforce": a BLOCK / review verdict stops the message, tool call or reply;
    # "monitor": verdicts are recorded and shown but never stop anything; "off": no checks.
    # Without a key the guardrail is not configured and the local rule screen alone applies.
    guardrail_mode: GuardrailMode = "enforce"
    nano_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("NANO_KEY", "PROOFAGENT_NANO_API_KEY")
    )
    nano_url: str = NANO_MCP_URL
    nano_timeout_s: float = Field(default=8.0, gt=0)
    # Also scan web.search results for indirect prompt injection (one extra check per search).
    guard_web_results: bool = True

    # --- Voice ---------------------------------------------------------------------------
    asr_model: str = "small.en"
    asr_device: str = "cpu"
    asr_compute_type: str = "int8"
    tts_provider: TTSProvider = "gemini"
    tts_model: str = "gemini-3.8-flash-lite-tts"
    # Comma-separated; unset → DEFAULT_TTS_FALLBACK_MODELS, "none" → no Gemini fallback.
    tts_fallback_models: str | None = None
    tts_voice: str = "Kore"
    tts_timeout_s: float = Field(default=10.0, gt=0)
    say_voice: str = "Samantha"

    # --- Agent policy --------------------------------------------------------------------
    degraded_mode: bool = False
    max_tool_calls: int = Field(default=6, ge=1)
    max_retrieval_rounds: int = Field(default=2, ge=0)
    max_revisions: int = Field(default=1, ge=0)
    min_candidates: int = Field(default=3, ge=1)
    top_k: int = Field(default=5, ge=RAG_MIN_K, le=RAG_MAX_K)
    # Counted as spoken (`$7.25` = 5 words); 36 is about 13 s with Gemini TTS (limit 15 s).
    spoken_max_words: int = Field(default=36, ge=10)
    conflict_threshold_pct: float = Field(default=0.15, gt=0)
    match_threshold: float = Field(default=85.0, ge=0, le=100)

    @field_validator(
        "google_api_key",
        "openai_api_key",
        "anthropic_api_key",
        "serper_api_key",
        "nano_key",
        mode="after",
    )
    @classmethod
    def _empty_secret_is_unset(cls, value: SecretStr | None) -> SecretStr | None:
        """Treat an empty or blank key as not configured."""
        return value if value is not None and value.get_secret_value().strip() else None

    def model_for(self, role: ModelRole) -> str:
        """Return the model name to use for a graph node role.

        Args:
            role: The node role requesting a model.

        Returns:
            The per-role override if configured, otherwise ``llm_model``.
        """
        overrides: dict[ModelRole, str | None] = {
            "router": self.router_model,
            "planner": self.planner_model,
            "answer": self.answer_model,
            "critic": self.critic_model,
        }
        return overrides[role] or self.llm_model

    def model_chain(self, role: ModelRole) -> tuple[str, ...]:
        """Return the models to try for a role: its own model first, then the fallbacks.

        Args:
            role: The node role requesting a model.

        Returns:
            Unique model names in priority order (always at least one).
        """
        default = DEFAULT_FALLBACK_MODELS.get(self.llm_provider, ())
        return _model_chain(self.model_for(role), self.llm_fallback_models, default)

    def tts_model_chain(self) -> tuple[str, ...]:
        """Return the Gemini TTS models to try: ``TTS_MODEL`` first, then the fallbacks."""
        return _model_chain(self.tts_model, self.tts_fallback_models, DEFAULT_TTS_FALLBACK_MODELS)

    @property
    def guardrail_enabled(self) -> bool:
        """Whether ProofAgent Nano checks run (a key is set and the mode is not ``off``)."""
        return self.guardrail_mode != "off" and self.nano_key is not None

    @property
    def has_llm_credentials(self) -> bool:
        """Whether the configured provider can be called (local Ollama needs no key)."""
        keys: dict[LLMProvider, SecretStr | None] = {
            "google_genai": self.google_api_key,
            "openai": self.openai_api_key,
            "anthropic": self.anthropic_api_key,
        }
        return self.llm_provider == "ollama" or keys.get(self.llm_provider) is not None


def _model_chain(primary: str, fallbacks: str | None, default: tuple[str, ...]) -> tuple[str, ...]:
    """``primary``, then the comma-separated ``fallbacks`` (unset → ``default``, "none" → none).

    Names are stripped, blanks dropped and duplicates removed, keeping the first occurrence.
    """
    if fallbacks is None:
        rest = default
    elif fallbacks.strip().lower() == NO_FALLBACK:
        rest = ()
    else:
        rest = tuple(name.strip() for name in fallbacks.split(","))
    return tuple(dict.fromkeys(name for name in (primary, *rest) if name))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings instance (read once from the environment)."""
    return Settings()
