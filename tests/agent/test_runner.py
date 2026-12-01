import json
import re
import sys
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from shopagent.agent import runner as runner_module
from shopagent.agent.llm_gateway import LangChainGateway
from shopagent.agent.runner import (
    ConversationMemory,
    ShopAgentRunner,
    build_runner,
    with_settings,
)
from shopagent.config import Settings
from shopagent.errors import ConfigurationError
from shopagent.interfaces import AgentRunner
from shopagent.logging_utils import REDACTED
from shopagent.schemas import AgentResult, RouterOutput, Turn
from tests.agent.fakes import CatalogToolbox, FakeGateway, FakeTTS, make_deps
from tests.fakes import TOOL_SPECS, make_agent_result

EXAMPLE = "Recommend an eco-friendly stainless-steel cleaner under fifteen dollars."


def test_runner_records_tool_calls_and_trace(settings: Settings) -> None:
    runner = ShopAgentRunner(make_deps(settings, gateway=FakeGateway()))

    result = runner.run(text=EXAMPLE, thread_id="t1", speak=False)

    assert isinstance(runner, AgentRunner)
    assert re.fullmatch(r"\d{8}T\d{6}-[0-9a-f]{8}", result.run_id)
    assert result.thread_id == "t1"
    assert result.user_text == EXAMPLE
    assert [call.tool for call in result.tool_calls] == ["rag.search"]
    assert result.trace[0].node == "router"
    assert all(step.summary for step in result.trace)
    assert result.total_ms >= sum(step.duration_ms for step in result.trace) - len(result.trace)
    log = settings.log_dir / "runs" / f"{result.run_id}.json"
    assert AgentResult.model_validate_json(log.read_text()) == result


def test_runner_exposes_deps(settings: Settings) -> None:
    deps = make_deps(settings)

    assert ShopAgentRunner(deps).deps is deps


def test_run_log_is_redacted(settings: Settings) -> None:
    runner = ShopAgentRunner(make_deps(settings))

    result = runner.run(text="email me at jane.doe@example.com about glass cleaner", speak=False)

    log = (settings.log_dir / "runs" / f"{result.run_id}.json").read_text()
    assert "jane.doe@example.com" not in log


def test_runner_speaks_answer(settings: Settings) -> None:
    tts = FakeTTS()
    runner = ShopAgentRunner(make_deps(settings, tts=tts))

    result = runner.run(text=EXAMPLE)

    assert tts.texts == [result.spoken_text]
    assert result.audio_path is not None
    assert Path(result.audio_path).is_absolute()
    assert Path(result.audio_path).exists()
    assert result.audio_seconds == 4.2


def test_runner_without_speech(settings: Settings) -> None:
    tts = FakeTTS()

    result = ShopAgentRunner(make_deps(settings, tts=tts)).run(text=EXAMPLE, speak=False)

    assert tts.texts == []
    assert result.audio_path is None


def test_tts_failure_is_reported_not_raised(settings: Settings) -> None:
    result = ShopAgentRunner(make_deps(settings, tts=FakeTTS(fail=True))).run(text=EXAMPLE)

    assert result.audio_path is None
    assert any("speech" in error.lower() for error in result.errors)
    assert result.answer_text


def test_runner_requires_text_or_audio(settings: Settings) -> None:
    with pytest.raises(ValueError, match="text or audio"):
        ShopAgentRunner(make_deps(settings)).run()


def test_followup_uses_previous_products_and_constraints(settings: Settings) -> None:
    runner = ShopAgentRunner(make_deps(settings))
    runner.run(text=EXAMPLE, thread_id="shopper", speak=False)

    result = runner.run(text="which one is the cheapest?", thread_id="shopper", speak=False)

    assert result.intent == "followup_refine"
    assert result.constraints is not None
    assert result.constraints.budget_max == 15
    assert result.constraints.sort_by == "price"
    assert result.table[0].price == min(row.price for row in result.table)


def test_threads_do_not_share_memory(settings: Settings) -> None:
    runner = ShopAgentRunner(make_deps(settings))
    runner.run(text=EXAMPLE, thread_id="a", speak=False)

    result = runner.run(text="the cheapest one", thread_id="b", speak=False)

    assert [step.node for step in result.trace] == ["router", "clarify", "synthesize"]


def test_runner_is_thread_safe(settings: Settings) -> None:
    runner = ShopAgentRunner(make_deps(settings))

    def turn(index: int) -> AgentResult:
        return runner.run(text=EXAMPLE, thread_id=f"ui-{index}", speak=False)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(turn, range(8)))

    assert len({result.run_id for result in results}) == 8
    assert all(len(result.table) == 3 for result in results)


def _install_fake_modules(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    created: dict[str, Any] = {}

    class FakeMCPToolbox(CatalogToolbox):
        @classmethod
        def from_settings(cls, settings: Settings) -> "FakeMCPToolbox":
            created["toolbox"] = cls()
            return created["toolbox"]

        @classmethod
        def in_memory(cls, server: object, timeout_s: float = 15.0) -> "FakeMCPToolbox":
            created["server"] = server
            created["toolbox"] = cls()
            return created["toolbox"]

    class FakeWhisper:
        @classmethod
        def from_settings(cls, settings: Settings) -> "FakeWhisper":
            created["asr"] = cls()
            return created["asr"]

    def build_tts(settings: Settings) -> FakeTTS:
        created["tts"] = FakeTTS()
        return created["tts"]

    modules = {
        "shopagent.mcp_client": {"MCPToolbox": FakeMCPToolbox},
        "shopagent.voice.asr": {"WhisperASR": FakeWhisper},
        "shopagent.voice.tts": {"build_tts": build_tts},
        "shopagent.mcp_server.server": {"build_server": lambda settings: "in-process-server"},
    }
    for name, attributes in modules.items():
        module = types.ModuleType(name)
        for attribute, value in attributes.items():
            setattr(module, attribute, value)
        monkeypatch.setitem(sys.modules, name, module)
    return created


def test_build_runner_is_degraded_without_key(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = _install_fake_modules(monkeypatch)

    runner = build_runner(settings)

    assert runner.deps.gateway is None
    assert runner.deps.toolbox is created["toolbox"]
    assert runner.deps.asr is created["asr"]
    assert runner.deps.tts is created["tts"]
    assert runner.deps.toolbox.list_tools() == TOOL_SPECS


def test_build_runner_uses_llm_gateway_with_key(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_modules(monkeypatch)
    keyed = settings.model_copy(update={"google_api_key": SecretStr("AIza-test-dummy")})

    assert isinstance(build_runner(keyed).deps.gateway, LangChainGateway)
    forced = keyed.model_copy(update={"degraded_mode": True})
    assert build_runner(forced).deps.gateway is None


def test_build_runner_without_speech_engine(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_modules(monkeypatch)

    def no_tts(settings: Settings) -> FakeTTS:
        raise ConfigurationError("no TTS engine")

    sys.modules["shopagent.voice.tts"].build_tts = no_tts  # type: ignore[attr-defined]

    assert build_runner(settings).deps.tts is None


def test_run_log_is_valid_json(settings: Settings) -> None:
    result = ShopAgentRunner(make_deps(settings)).run(text=EXAMPLE, speak=False)

    payload = json.loads((settings.log_dir / "runs" / f"{result.run_id}.json").read_text())
    assert payload["run_id"] == result.run_id


def test_build_runner_inprocess_mcp(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    created = _install_fake_modules(monkeypatch)
    (tmp_path / "index").mkdir()
    inprocess = settings.model_copy(
        update={"mcp_mode": "inprocess", "index_dir": tmp_path / "index"}
    )

    runner = build_runner(inprocess)

    assert created["server"] == "in-process-server"
    assert runner.deps.toolbox is created["toolbox"]


def test_build_runner_inprocess_requires_index(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_fake_modules(monkeypatch)
    missing = settings.model_copy(update={"mcp_mode": "inprocess", "index_dir": tmp_path / "none"})

    with pytest.raises(FileNotFoundError, match="index"):
        build_runner(missing)


def _record_builders(monkeypatch: pytest.MonkeyPatch) -> dict[str, Settings]:
    """Wrap the runner's gateway/toolbox/TTS builders to record the settings they receive."""
    seen: dict[str, Settings] = {}
    for name in ("_build_gateway", "_build_toolbox", "_build_tts"):
        original = getattr(runner_module, name)

        def record(settings: Settings, *args: Any, _name: str = name, _orig: Any = original) -> Any:
            seen[_name] = settings
            return _orig(settings, *args)

        monkeypatch.setattr(runner_module, name, record)
    return seen


def test_with_settings_rebuilds_runner_around_new_settings(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    created = _install_fake_modules(monkeypatch)
    base = build_runner(settings)
    assert base.deps.gateway is None and "server" not in created
    seen = _record_builders(monkeypatch)
    (tmp_path / "index").mkdir()
    new = settings.model_copy(
        update={
            "mcp_mode": "inprocess",
            "index_dir": tmp_path / "index",
            "google_api_key": SecretStr("AIza-test-dummy"),
        }
    )

    runner = with_settings(base, new)

    assert runner is not base
    assert runner.deps.settings is new
    assert all(received is new for received in seen.values()) and len(seen) == 3
    assert seen["_build_toolbox"].mcp_mode == "inprocess"
    assert created["server"] == "in-process-server"
    assert runner.deps.toolbox is created["toolbox"]
    assert runner.deps.toolbox is not base.deps.toolbox
    assert isinstance(runner.deps.gateway, LangChainGateway)
    assert runner.deps.tts is created["tts"] and runner.deps.tts is not base.deps.tts
    assert runner.deps.asr is base.deps.asr
    assert runner.deps.prompts is base.deps.prompts
    assert runner.deps.safety_kb is base.deps.safety_kb


def test_with_settings_requires_index(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_fake_modules(monkeypatch)
    base = build_runner(settings)
    missing = settings.model_copy(update={"mcp_mode": "inprocess", "index_dir": tmp_path / "none"})

    with pytest.raises(FileNotFoundError, match="index"):
        with_settings(base, missing)


# --------------------------------------------------------------------------- review regressions


class _HistoryRecordingGateway(FakeGateway):
    """``FakeGateway`` that records the history each ``route`` call receives."""

    def __init__(self) -> None:
        super().__init__()
        self.histories: list[list[Turn]] = []

    def route(self, message: str, history: list[Turn]) -> RouterOutput:
        self.histories.append(list(history))
        return super().route(message, history)


def test_memory_stores_redacted_user_text() -> None:
    memory = ConversationMemory()

    memory.remember("t", make_agent_result(user_text="email jane.doe@example.com a glass cleaner"))

    [user, _] = memory.get("t").history
    assert "jane.doe@example.com" not in user.content
    assert REDACTED in user.content


def test_memory_withholds_unsafe_turn_text() -> None:
    memory = ConversationMemory()
    unsafe = make_agent_result(
        intent="unsafe", user_text="my card is 4111 1111 1111 1111, order windex", table=[]
    )

    memory.remember("t", unsafe)

    [user, _] = memory.get("t").history
    assert "4111" not in user.content
    assert "windex" not in user.content


def test_router_never_sees_pii_from_earlier_turns(settings: Settings) -> None:
    gateway = _HistoryRecordingGateway()
    runner = ShopAgentRunner(make_deps(settings, gateway=gateway))
    runner.run(text="my email is jane.doe@example.com, find me a glass cleaner", speak=False)
    runner.run(text="call me at 415-555-0134 about a granite cleaner", speak=False)

    runner.run(text=EXAMPLE, speak=False)

    seen = " ".join(turn.content for history in gateway.histories for turn in history)
    assert "jane.doe@example.com" not in seen
    assert "555-0134" not in seen
