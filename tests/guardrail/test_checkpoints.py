"""ProofAgent Nano at the four checkpoints of a turn: message, tool call, web result, reply."""

from __future__ import annotations

from typing import Any

from shopagent.agent.guarding import BLOCKED_REPLY
from shopagent.agent.runner import ShopAgentRunner
from shopagent.config import Settings
from shopagent.schemas import GuardAction, GuardCheck, GuardCheckpoint, WebHit
from tests.agent.fakes import CatalogToolbox, make_deps, web_result
from tests.fakes import make_product

STEEL = [
    make_product("B0STEEL001", title="Stainless Steel Cleaner Spray", price=12.49, score=0.95),
    make_product("B0STEEL002", title="Stainless Steel Cleaner and Polish", price=11.98, score=0.9),
    make_product("B0STEEL003", title="Stainless Steel Polish", price=8.37, score=0.85),
]
REQUEST = "Recommend a stainless steel cleaner under $15"


class FakeGuard:
    """Scripted ``Guardrail``: one verdict per checkpoint (and optional ``use_this``)."""

    def __init__(self, **verdicts: GuardAction | tuple[GuardAction, Any]) -> None:
        self.verdicts = verdicts
        self.checks: list[tuple[GuardCheckpoint, str]] = []

    def _check(self, checkpoint: GuardCheckpoint, tool: str, target: str = "") -> GuardCheck:
        self.checks.append((checkpoint, target))
        verdict = self.verdicts.get(checkpoint, "ALLOW")
        action, use_this = verdict if isinstance(verdict, tuple) else (verdict, None)
        return GuardCheck(
            checkpoint=checkpoint,
            tool=tool,
            target=target,
            action=action,
            reason=f"scripted {action}",
            use_this=use_this,
        )

    def check_user_message(self, text: str) -> GuardCheck:
        return self._check("user_message", "check_user_message")

    def check_tool_call(self, tool: str, arguments: dict[str, Any]) -> GuardCheck:
        return self._check("tool_call", "check_tool_call", tool)

    def check_tool_result(self, tool: str, result: str) -> GuardCheck:
        return self._check("tool_result", "check_tool_result", tool)

    def check_reply(self, text: str) -> GuardCheck:
        return self._check("reply", "check_reply")


def _runner(settings: Settings, guard: FakeGuard, toolbox: CatalogToolbox | None = None) -> Any:
    deps = make_deps(settings, toolbox=toolbox or CatalogToolbox(STEEL), guard=guard)
    return ShopAgentRunner(deps)


def test_every_checkpoint_is_checked_and_recorded(settings: Settings) -> None:
    guard = FakeGuard()

    result = _runner(settings, guard).run(text=REQUEST, speak=False)

    checkpoints = [check.checkpoint for check in result.guard_checks]
    assert checkpoints[0] == "user_message"
    assert "tool_call" in checkpoints
    assert checkpoints[-1] == "reply"
    assert result.table  # an allowed turn is answered as usual


def test_a_blocked_message_is_refused_before_any_tool_runs(settings: Settings) -> None:
    toolbox = CatalogToolbox(STEEL)
    guard = FakeGuard(user_message="BLOCK")

    result = _runner(settings, guard, toolbox).run(text=REQUEST, speak=False)

    assert result.intent == "unsafe"
    assert result.safety is not None
    assert result.safety.matched_rule == "proofagent_nano"
    assert "ProofAgent Nano" in result.answer_text
    assert toolbox.calls == []


def test_a_masked_message_is_served_with_the_masked_text(settings: Settings) -> None:
    masked = "My email is [CONTACT:EMAIL#1]. Recommend a stainless steel cleaner under $15"
    guard = FakeGuard(user_message=("ALLOW_MASKED", masked))

    result = _runner(settings, guard).run(text=REQUEST, speak=False)

    assert result.intent != "unsafe"
    assert result.table
    assert "[CONTACT:EMAIL#1]" in result.user_text


def test_a_blocked_tool_call_does_not_run(settings: Settings) -> None:
    toolbox = CatalogToolbox(STEEL)
    guard = FakeGuard(tool_call="BLOCK")

    result = _runner(settings, guard, toolbox).run(text=REQUEST, speak=False)

    assert toolbox.calls == []
    assert any("ProofAgent Nano" in (record.error or "") for record in result.tool_calls)


def test_withheld_web_results_never_reach_the_answer(settings: Settings) -> None:
    hit = WebHit(title="Stainless Steel Cleaner Spray", url="https://shop.example/a", price=9.5)
    toolbox = CatalogToolbox(STEEL, web=web_result(hit))
    guard = FakeGuard(tool_result="BLOCK")

    result = _runner(settings, guard, toolbox).run(
        text="What is the current price of a stainless steel cleaner under $15?", speak=False
    )

    assert ("tool_result", "web.search") in guard.checks
    assert result.evidence.web == []


def test_a_blocked_reply_is_replaced_by_a_safe_message(settings: Settings) -> None:
    result = _runner(settings, FakeGuard(reply="BLOCK")).run(text=REQUEST, speak=False)

    assert result.answer_text == BLOCKED_REPLY


def test_monitor_mode_records_but_never_stops(settings: Settings) -> None:
    monitor = settings.model_copy(update={"guardrail_mode": "monitor"})
    guard = FakeGuard(user_message="BLOCK", tool_call="BLOCK", reply="BLOCK")

    result = _runner(monitor, guard).run(text=REQUEST, speak=False)

    assert result.intent != "unsafe"
    assert result.table
    assert {check.action for check in result.guard_checks} == {"BLOCK"}


def test_an_unreachable_guardrail_never_stops_the_turn(settings: Settings) -> None:
    guard = FakeGuard(user_message="UNAVAILABLE", tool_call="UNAVAILABLE", reply="UNAVAILABLE")

    result = _runner(settings, guard).run(text=REQUEST, speak=False)

    assert result.table
    assert result.answer_text != BLOCKED_REPLY


def test_local_rules_still_refuse_dangerous_mixing(settings: Settings) -> None:
    result = _runner(settings, FakeGuard()).run(
        text="Can I mix bleach and ammonia to make it stronger?", speak=False
    )

    assert result.intent == "unsafe"
    assert result.safety is not None
    assert result.safety.category == "chemical_mixing"
