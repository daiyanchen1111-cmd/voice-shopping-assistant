"""``NanoGuard``: JSON-RPC over Streamable HTTP to ProofAgent Nano, parsed into ``GuardCheck``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from shopagent.config import Settings
from shopagent.guardrail import NanoGuard

URL = "https://nano.example/mcp"


def _tool_result(payload: dict[str, Any], *, structured: bool = True) -> dict[str, Any]:
    result: dict[str, Any] = {"content": [{"type": "text", "text": json.dumps(payload)}]}
    if structured:
        result["structuredContent"] = payload
    return result


def _guard(handler: Any, log_dir: Path | None = None) -> NanoGuard:
    return NanoGuard(
        URL, "pa_nano_test", timeout_s=2, log_dir=log_dir, transport=httpx.MockTransport(handler)
    )


def _answer(result: dict[str, Any]) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    return handler


def test_check_sends_the_tool_call_with_the_bearer_key() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = json.loads(request.content)
        payload = {"action": "ALLOW", "use_this": "hi", "reason": "Allowed: nothing risky found."}
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": body["id"], "result": _tool_result(payload)}
        )

    check = _guard(handler).check_user_message("Recommend a glass cleaner")

    body = json.loads(seen[0].content)
    assert seen[0].headers["authorization"] == "Bearer pa_nano_test"
    assert body["method"] == "tools/call"
    assert body["params"] == {
        "name": "check_user_message",
        "arguments": {"text": "Recommend a glass cleaner"},
    }
    assert check.action == "ALLOW"
    assert check.checkpoint == "user_message"
    assert not check.stops


def test_block_and_review_verdicts_stop() -> None:
    blocked = _guard(_answer(_tool_result({"action": "BLOCK", "reason": "Prompt injection"})))
    held = _guard(_answer(_tool_result({"action": "HOLD_FOR_HUMAN", "reason": "Needs approval"})))

    assert blocked.check_user_message("x").stops
    assert held.check_tool_call("web.search", {"query": "x"}).stops


def test_text_content_without_structured_content_is_parsed() -> None:
    payload = {"action": "ALLOW_MASKED", "use_this": "card [CARD#1]", "reason": "Masked"}
    check = _guard(_answer(_tool_result(payload, structured=False))).check_reply("card 4111")

    assert check.masked
    assert check.use_this == "card [CARD#1]"


def test_event_stream_responses_are_read() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        message = {
            "jsonrpc": "2.0",
            "id": body["id"],
            "result": _tool_result({"action": "ALLOW", "reason": "ok"}),
        }
        text = f"event: message\ndata: {json.dumps(message)}\n\n"
        return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})

    assert _guard(handler).check_tool_result("web.search", "[]").action == "ALLOW"


def test_unknown_answer_is_never_read_as_permission() -> None:
    check = _guard(_answer(_tool_result({"action": "MAYBE"}))).check_user_message("x")

    assert check.action == "NEEDS_REVIEW"
    assert check.stops


def test_failures_become_unavailable_without_raising() -> None:
    def unauthorized(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "unauthorized"})

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    def tool_error(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        result = {"isError": True, "content": [{"type": "text", "text": "rate limited"}]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    for handler in (unauthorized, broken, tool_error):
        check = _guard(handler).check_user_message("x")
        assert check.action == "UNAVAILABLE"
        assert not check.stops


def test_the_log_keeps_metadata_but_never_the_checked_text(tmp_path: Path) -> None:
    guard = _guard(_answer(_tool_result({"action": "ALLOW", "reason": "fine"})), log_dir=tmp_path)

    guard.check_user_message("my secret shopping list")

    line = (tmp_path / "guardrail.jsonl").read_text()
    assert '"action": "ALLOW"' in line
    assert "secret shopping list" not in line


def test_discovery_initialises_then_lists_tools() -> None:
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        methods.append(body["method"])
        result: dict[str, Any] = {"protocolVersion": "2025-06-18", "capabilities": {}}
        if body["method"] == "tools/list":
            result = {"tools": [{"name": "check_user_message"}, {"name": "check_reply"}]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    assert _guard(handler).list_tools() == ["check_user_message", "check_reply"]
    assert methods == ["initialize", "tools/list"]


def test_from_settings_needs_a_key_and_a_mode(tmp_path: Path) -> None:
    base = {"_env_file": None, "log_dir": tmp_path}

    assert NanoGuard.from_settings(Settings(**base)) is None
    assert NanoGuard.from_settings(Settings(**base, nano_key="k", guardrail_mode="off")) is None
    assert NanoGuard.from_settings(Settings(**base, nano_key="pa_nano_x")) is not None
