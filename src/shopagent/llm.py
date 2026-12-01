"""Model-agnostic chat-model factory and prompt logging.

The provider and model come from :class:`~shopagent.config.Settings`
(``LLM_PROVIDER`` / ``LLM_MODEL`` and per-role overrides), so swapping Gemini for
OpenAI, Anthropic or a local Ollama model is a configuration change only.
"""

from __future__ import annotations

import threading
import time
import warnings
from typing import Any, Final
from uuid import UUID

from langchain.chat_models import init_chat_model
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import LLMResult
from langchain_core.rate_limiters import InMemoryRateLimiter

from shopagent.config import ModelRole, Settings
from shopagent.logging_utils import JsonlWriter
from shopagent.timing import elapsed_ms

_ROLE_NAMES = {"human": "user", "ai": "assistant", "system": "system", "tool": "tool"}
_LIMITER_POLL_S: Final = 0.1
_rate_limiters: dict[tuple[str, str, float], InMemoryRateLimiter] = {}
_rate_limiters_lock = threading.Lock()

# Newer Gemini models ignore `temperature`; langchain-google-genai warns on every call.
warnings.filterwarnings("ignore", message=r"Model '.*' uses fixed sampling defaults")


def build_chat_model(
    settings: Settings, role: ModelRole, model: str | None = None
) -> BaseChatModel:
    """Create a chat model for a graph node role.

    Args:
        settings: Application settings (provider, model, keys, timeouts).
        role: Node role; selects a per-role model override when configured.
        model: Explicit model name (e.g. a fallback from ``Settings.model_chain``);
            defaults to ``settings.model_for(role)``.

    Returns:
        A LangChain chat model supporting tool calling and structured output. With
        ``LLM_REQUESTS_PER_MINUTE`` set, every model instance of the same name shares one
        client-side rate limiter (provider quotas are per model, not per graph role).
    """
    kwargs: dict[str, Any] = {"temperature": settings.llm_temperature}
    provider = settings.llm_provider
    name = model or settings.model_for(role)
    if settings.llm_requests_per_minute is not None:
        kwargs["rate_limiter"] = _rate_limiter(provider, name, settings.llm_requests_per_minute)
    if provider == "ollama":
        kwargs["base_url"] = settings.ollama_base_url
    else:
        kwargs["timeout"] = settings.llm_timeout_s
        # langchain-google-genai passes `max_retries` to the Google SDK as total attempts
        # (1 = no retry); the SDK then backs off on 408/429/5xx. Other providers count retries.
        attempts_offset = 1 if provider == "google_genai" else 0
        kwargs["max_retries"] = settings.llm_max_retries + attempts_offset
        key = {
            "google_genai": settings.google_api_key,
            "openai": settings.openai_api_key,
            "anthropic": settings.anthropic_api_key,
        }[provider]
        if key is not None:
            kwargs["api_key"] = key.get_secret_value()
    chat_model: BaseChatModel = init_chat_model(name, model_provider=provider, **kwargs)
    return chat_model


def _rate_limiter(provider: str, model: str, requests_per_minute: float) -> InMemoryRateLimiter:
    """Return the process-wide limiter of one model: requests evenly spaced, no bursts."""
    key = (provider, model, requests_per_minute)
    with _rate_limiters_lock:
        if key not in _rate_limiters:
            _rate_limiters[key] = InMemoryRateLimiter(
                requests_per_second=requests_per_minute / 60,
                check_every_n_seconds=_LIMITER_POLL_S,
                max_bucket_size=1,
            )
        return _rate_limiters[key]


class PromptLogCallback(BaseCallbackHandler):
    """Writes every chat-model call (node, model, messages, output, latency) to JSONL.

    Satisfies the prompt-logging requirement (LLM-05): ``logs/prompts.jsonl`` shows the
    exact system and user messages each LangGraph node sent.
    """

    def __init__(self, writer: JsonlWriter) -> None:
        self._writer = writer
        self._pending: dict[UUID, dict[str, Any]] = {}

    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        *,
        run_id: UUID,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """Remember the request until the matching ``on_llm_end``."""
        model = (serialized or {}).get("kwargs", {}).get("model") or (metadata or {}).get(
            "ls_model_name"
        )
        self._pending[run_id] = {
            "node": (metadata or {}).get("node", "unknown"),
            "model": model,
            "messages": [
                {"role": _ROLE_NAMES.get(message.type, message.type), "content": message.text}
                for message in (messages[0] if messages else [])
            ],
            "started": time.perf_counter(),
        }

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        """Write the completed call to the log."""
        pending = self._pending.pop(run_id, None)
        if pending is None:
            return
        generation = response.generations[0][0] if response.generations else None
        message = getattr(generation, "message", None)
        output = message.text if message is not None else getattr(generation, "text", "")
        started = pending.pop("started")
        self._writer.write(
            {
                **pending,
                "output": output,
                "tool_calls": getattr(message, "tool_calls", None) or [],
                "usage": getattr(message, "usage_metadata", None),
                "latency_ms": elapsed_ms(started),
            }
        )

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        """Log failed calls too, so degraded turns are explainable."""
        pending = self._pending.pop(run_id, None)
        if pending is None:
            return
        started = pending.pop("started")
        self._writer.write(
            {
                **pending,
                "error": f"{type(error).__name__}: {error}",
                "latency_ms": elapsed_ms(started),
            }
        )
