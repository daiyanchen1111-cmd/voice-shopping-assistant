import json
from pathlib import Path
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from langchain_core.rate_limiters import InMemoryRateLimiter

from shopagent.config import Settings
from shopagent.llm import PromptLogCallback, build_chat_model
from shopagent.logging_utils import JsonlWriter

TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "rag_search",
        "description": "Search the private catalog.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
}


@pytest.mark.parametrize(
    ("provider", "extra"),
    [
        ("google_genai", {"google_api_key": "AIza-dummy"}),
        ("openai", {"openai_api_key": "sk-dummy", "llm_model": "gpt-4.1-mini"}),
        ("anthropic", {"anthropic_api_key": "sk-ant-dummy", "llm_model": "claude-haiku-4-5"}),
        ("ollama", {"llm_model": "qwen2.5:7b"}),
    ],
)
def test_build_chat_model_each_provider(provider: str, extra: dict[str, str]) -> None:
    settings = Settings(_env_file=None, llm_provider=provider, **extra)

    model = build_chat_model(settings, "planner")

    assert model.bind_tools([TOOL_SCHEMA]) is not None


def test_build_chat_model_accepts_an_explicit_model_name() -> None:
    settings = Settings(_env_file=None, google_api_key="AIza-dummy")

    model = build_chat_model(settings, "router", "gemini-flash-lite-latest")

    assert getattr(model, "model", "").removeprefix("models/") == "gemini-flash-lite-latest"


def test_gemini_max_retries_is_passed_as_attempts() -> None:
    # langchain-google-genai treats `max_retries` as total attempts: 1 means no retry.
    settings = Settings(_env_file=None, google_api_key="AIza-dummy", llm_max_retries=1)

    model = build_chat_model(settings, "router")

    assert getattr(model, "max_retries", None) == 2


def test_openai_max_retries_is_passed_as_retries() -> None:
    settings = Settings(
        _env_file=None,
        llm_provider="openai",
        openai_api_key="sk-dummy",
        llm_model="gpt-4.1-mini",
        llm_max_retries=1,
    )

    model = build_chat_model(settings, "router")

    assert getattr(model, "max_retries", None) == 1


def test_requests_per_minute_shares_one_limiter_per_model() -> None:
    settings = Settings(_env_file=None, google_api_key="AIza-dummy", llm_requests_per_minute=12)

    router = build_chat_model(settings, "router")
    critic = build_chat_model(settings, "critic")
    other = build_chat_model(settings, "router", "gemma-4-26b-a4b-it")

    assert isinstance(router.rate_limiter, InMemoryRateLimiter)
    assert router.rate_limiter is critic.rate_limiter  # the quota is per model, not per role
    assert other.rate_limiter is not router.rate_limiter
    assert router.rate_limiter.requests_per_second == pytest.approx(12 / 60)


def test_no_rate_limit_by_default() -> None:
    model = build_chat_model(Settings(_env_file=None, google_api_key="AIza-dummy"), "router")

    assert model.rate_limiter is None


def test_prompt_log_callback_writes_record(tmp_path: Path) -> None:
    path = tmp_path / "prompts.jsonl"
    callback = PromptLogCallback(JsonlWriter(path))
    run_id = uuid4()

    callback.on_chat_model_start(
        {"kwargs": {"model": "gemini-3.5-flash-lite"}},
        [[SystemMessage("You are a router."), HumanMessage("find a cleaner")]],
        run_id=run_id,
        metadata={"node": "router"},
    )
    callback.on_llm_end(
        LLMResult(generations=[[ChatGeneration(message=AIMessage("{}"))]]), run_id=run_id
    )

    record = json.loads(path.read_text())
    assert record["node"] == "router"
    assert record["messages"][0] == {"role": "system", "content": "You are a router."}
    assert record["output"] == "{}"
    assert record["latency_ms"] >= 0
