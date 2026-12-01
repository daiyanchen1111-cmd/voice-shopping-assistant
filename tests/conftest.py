"""Shared pytest fixtures.

Tests must be hermetic: they never read the developer's `.env`, never need API keys
and never touch the network unless marked ``live``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from shopagent.config import PROJECT_ROOT, Settings

SECRET_ENV_VARS = (
    "GOOGLE_API_KEY",
    "GEMINI_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "SERPER_API_KEY",
    "NANO_KEY",
    "PROOFAGENT_NANO_API_KEY",
)


@pytest.fixture(autouse=True)
def _isolate_secrets(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Remove real API keys from the environment for every test."""
    for name in SECRET_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    yield


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Settings that ignore `.env` and write every artefact under ``tmp_path``.

    ``index_dir`` is an empty temporary directory, so no test depends on a built index.
    """
    return Settings(
        _env_file=None,
        index_dir=tmp_path / "index",
        log_dir=tmp_path / "logs",
        audio_dir=tmp_path / "audio",
        prompts_dir=PROJECT_ROOT / "prompts",
    )
