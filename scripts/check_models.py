"""List the Gemini models available to the configured API key.

Run this once after putting ``GOOGLE_API_KEY`` in ``.env`` to confirm that the model names
used by the project (``LLM_MODEL`` and its fallbacks, ``TTS_MODEL``, ``PROOFAGENT_LLM``) are
valid for your key, and to pick replacements if Google has renamed or retired a model.

Models are listed through the v1beta API: the ``*-latest`` aliases and the TTS models are
not visible through v1. Listing a model does not prove it has capacity or free-tier quota;
``--probe`` sends one tiny request to every configured chat model.

Usage:
    python scripts/check_models.py [--probe]
"""

from __future__ import annotations

import argparse
import os
import sys
import time

from google import genai
from google.genai import types

from shopagent.config import GEMINI_API_VERSION, get_settings

CHAT_ACTION = "generateContent"
EMBED_ACTION = "embedContent"
LITELLM_PREFIX = "gemini/"
DEFAULT_PROOFAGENT_LLM = "gemini/gemini-3.5-flash-lite"
PROBE_PROMPT = "Reply with the single word: ok"
PROBE_TIMEOUT_MS = 30_000


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--probe", action="store_true", help="call each configured chat model")
    args = parser.parse_args()

    settings = get_settings()
    if settings.google_api_key is None:
        print("GOOGLE_API_KEY (or GEMINI_API_KEY) is not set in the environment or .env.")
        return 1

    client = genai.Client(
        api_key=settings.google_api_key.get_secret_value(),
        http_options=types.HttpOptions(api_version=GEMINI_API_VERSION, timeout=PROBE_TIMEOUT_MS),
    )
    available = _list_models(client)

    chain = settings.model_chain("answer")
    configured = {
        **{
            ("LLM_MODEL" if index == 0 else f"fallback {index}"): name
            for index, name in enumerate(chain)
        },
        "TTS_MODEL": settings.tts_model,
        "PROOFAGENT_LLM": os.environ.get("PROOFAGENT_LLM", DEFAULT_PROOFAGENT_LLM),
    }
    print("\nConfigured models:")
    missing = 0
    for variable, value in configured.items():
        found = value.removeprefix(LITELLM_PREFIX) in available
        missing += not found
        status = "ok" if found else "NOT FOUND — pick one from the list above"
        print(f"  {variable:<15} {value:<40} {status}")

    if args.probe:
        print("\nProbe (one request per chat model):")
        for name in chain:
            print(f"  {name:<40} {_probe(client, name)}")
    return 1 if missing else 0


def _list_models(client: genai.Client) -> set[str]:
    """Print the chat, embedding and TTS models and return their names."""
    available: set[str] = set()
    print(f"{'model':<48} actions")
    for model in client.models.list():
        name = (model.name or "").removeprefix("models/")
        actions = [a for a in (model.supported_actions or []) if a in {CHAT_ACTION, EMBED_ACTION}]
        if actions:
            available.add(name)
            kind = "  (tts)" if "tts" in name else ""
            print(f"{name:<48} {', '.join(actions)}{kind}")
    return available


def _probe(client: genai.Client, model: str) -> str:
    """Send one tiny request; report latency or the API error code (503 = overloaded)."""
    started = time.perf_counter()
    try:
        client.models.generate_content(model=model, contents=PROBE_PROMPT)
    except Exception as exc:  # the SDK raises several error types; only the code matters here
        return f"error {getattr(exc, 'code', type(exc).__name__)}"
    return f"ok in {time.perf_counter() - started:.1f} s"


if __name__ == "__main__":
    sys.exit(main())
