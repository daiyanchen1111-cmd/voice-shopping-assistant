"""The model API chosen on the page: merged into ``Settings`` and turned into ``.env`` lines.

Pure functions without a Streamlit import. A key the user typed lives only in the returned
settings (as ``SecretStr``) and in the ``env_updates`` mapping handed to
:func:`shopagent.app.env_file.update_env_file`; it never appears in a ``repr``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from pydantic import SecretStr

from shopagent.config import LLMProvider, Settings

PROVIDERS: Final[Mapping[str, LLMProvider]] = {
    "Google Gemini": "google_genai",
    "OpenAI": "openai",
    "Anthropic": "anthropic",
    "Ollama (local)": "ollama",
}
"""Provider names shown in the dialog → ``LLM_PROVIDER`` values."""
KEY_FIELDS: Final[Mapping[LLMProvider, str]] = {
    "google_genai": "google_api_key",
    "openai": "openai_api_key",
    "anthropic": "anthropic_api_key",
}
"""The ``Settings`` key field of each provider (local Ollama needs none)."""
ENV_NAMES: Final[Mapping[str, str]] = {
    "google_api_key": "GOOGLE_API_KEY",
    "openai_api_key": "OPENAI_API_KEY",
    "anthropic_api_key": "ANTHROPIC_API_KEY",
}
"""The ``.env`` name written for each key field (``GEMINI_API_KEY`` is never written)."""
_GOOGLE_KEY_FIELD: Final = KEY_FIELDS["google_genai"]
_ENV_ALIASES: Final[Mapping[str, tuple[str, ...]]] = {"GOOGLE_API_KEY": ("GEMINI_API_KEY",)}
"""Other environment names that fill the same setting (``Settings.google_api_key``)."""
_PROVIDER_MODEL_FIELDS: Final = (
    "router_model",
    "planner_model",
    "answer_model",
    "critic_model",
    "llm_fallback_models",
)
"""Settings naming models of one provider, cleared when the provider changes."""


@dataclass(frozen=True)
class ModelChoice:
    """What the user picked in the "Model API" dialog.

    Attributes:
        provider: ``LLM_PROVIDER`` value.
        model: Model name; blank keeps the current one.
        api_key: Key of ``provider``; blank keeps the current one, ignored for Ollama.
        google_key: Extra Google key (speech output and live prices) when ``provider`` is
            not Google; blank keeps the current one.
        remember: Also save the choice to the local ``.env`` file.
    """

    provider: LLMProvider
    model: str
    api_key: str = field(default="", repr=False)
    google_key: str = field(default="", repr=False)
    remember: bool = True


def merged_settings(base: Settings, choice: ModelChoice) -> Settings:
    """Return ``base`` with the chosen provider, model and keys, ready for an LLM.

    ``DEGRADED_MODE`` is switched off and the tools run in-process (``MCP_MODE=inprocess``)
    so the MCP server reads the new keys too. When the provider changes, the per-role and
    fallback model overrides are cleared: they name models of the old provider (the new
    provider's default fallbacks apply).

    Args:
        base: Current settings (left unchanged).
        choice: The dialog's choice.

    Returns:
        A new settings object.
    """
    update: dict[str, Any] = {
        "llm_provider": choice.provider,
        "llm_model": choice.model.strip() or base.llm_model,
        "degraded_mode": False,
        "mcp_mode": "inprocess",
    }
    if choice.provider != base.llm_provider:
        update.update(dict.fromkeys(_PROVIDER_MODEL_FIELDS))
    # model_copy does not validate, so build the SecretStr values here.
    update.update({name: SecretStr(key) for name, key in _filled_keys(choice).items()})
    return base.model_copy(update=update)


def env_updates(choice: ModelChoice) -> dict[str, str]:
    """Return the ``.env`` lines to write for ``choice``.

    Only ``LLM_PROVIDER``, ``LLM_MODEL`` and the keys that were filled in; never
    ``MCP_MODE`` or ``DEGRADED_MODE``, so a restart goes back to the standalone MCP server.

    Args:
        choice: The dialog's choice.

    Returns:
        Environment variable name → value.
    """
    updates = {"LLM_PROVIDER": choice.provider, "LLM_MODEL": choice.model.strip()}
    updates.update({ENV_NAMES[name]: key for name, key in _filled_keys(choice).items()})
    return updates


def shadowing_env_vars(
    updates: Mapping[str, str], environ: Mapping[str, str] = os.environ
) -> list[str]:
    """Return the names in ``updates`` that an exported environment variable overrides.

    Environment variables take priority over ``.env``. Matching follows ``Settings``:
    names are case-insensitive and ``GEMINI_API_KEY`` also sets the Google key.

    Args:
        updates: The ``.env`` lines about to be written.
        environ: The process environment.

    Returns:
        The overridden names from ``updates``, sorted.
    """
    exported = {name.upper() for name in environ}
    return sorted(
        name
        for name in updates
        if exported.intersection((name.upper(), *_ENV_ALIASES.get(name.upper(), ())))
    )


def _filled_keys(choice: ModelChoice) -> dict[str, str]:
    """``Settings`` key field → key for every key the choice fills in."""
    keys: dict[str, str] = {}
    field_name = KEY_FIELDS.get(choice.provider)
    if field_name is not None and choice.api_key.strip():
        keys[field_name] = choice.api_key.strip()
    if field_name != _GOOGLE_KEY_FIELD and choice.google_key.strip():
        keys[_GOOGLE_KEY_FIELD] = choice.google_key.strip()
    return keys
