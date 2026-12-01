"""Runtime guardrail: ProofAgent Nano, called over MCP at every checkpoint of a turn.

ProofAgent Nano is served as a remote MCP server (``https://nano.proofagent.ai/mcp``,
Streamable HTTP, stateless, JSON responses). :class:`NanoGuard` implements
:class:`~shopagent.interfaces.Guardrail` by calling its ``check_*`` tools with JSON-RPC
``tools/call`` requests:

=====================  ==========================================  ===================
Checkpoint             When the agent calls it                     Graph node
=====================  ==========================================  ===================
``check_user_message``  the transcript or typed message arrives     ``router``
``check_tool_call``     before ``rag.search`` / ``web.search`` run   ``retriever``
``check_tool_result``   ``web.search`` returned (untrusted pages)    ``retriever``
``check_reply``         the answer is about to be shown and spoken  ``synthesize``
=====================  ==========================================  ===================

The checks are called from code, not offered to the model as tools: a model that is only
told to call a guardrail can be talked out of it. Each check answers ``ALLOW``,
``ALLOW_MASKED`` (continue with ``use_this``: personal data masked, injected instructions
removed), ``NEEDS_REVIEW`` / ``HOLD_FOR_HUMAN`` or ``BLOCK``. A check that cannot be made
(network, timeout, invalid key) answers ``UNAVAILABLE`` and never raises; the local rule
screen of :mod:`shopagent.agent.safety` still applies to every turn.

Only metadata is logged (time, checkpoint, verdict, latency, reason) to
``logs/guardrail.jsonl``; the checked text itself is never written.
"""

from __future__ import annotations

import itertools
import json
import logging
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final, Self

import httpx

from shopagent.config import Settings
from shopagent.logging_utils import redact
from shopagent.schemas import GuardAction, GuardCheck, GuardCheckpoint, utc_now
from shopagent.timing import elapsed_ms

logger = logging.getLogger(__name__)

PROTOCOL_VERSION: Final = "2025-06-18"
CHECK_TOOLS: Final[dict[GuardCheckpoint, str]] = {
    "user_message": "check_user_message",
    "tool_call": "check_tool_call",
    "tool_result": "check_tool_result",
    "reply": "check_reply",
}
VERDICTS: Final[frozenset[str]] = frozenset(
    {"ALLOW", "ALLOW_MASKED", "NEEDS_REVIEW", "HOLD_FOR_HUMAN", "BLOCK"}
)
MAX_TEXT_CHARS: Final = 7_500
"""Nano checks up to 2,000 tokens per text (about 8,000 English characters)."""
LOG_FILE: Final = "guardrail.jsonl"


class NanoError(RuntimeError):
    """A request to the guardrail failed (transport, HTTP status or JSON-RPC error)."""


class NanoGuard:
    """Blocking ProofAgent Nano client over MCP (JSON-RPC on Streamable HTTP).

    Args:
        url: The MCP endpoint (``https://nano.proofagent.ai/mcp``).
        key: The guardrail key (``pa_nano_…``), sent as a bearer token.
        timeout_s: Per-request timeout, in seconds.
        log_dir: Where ``guardrail.jsonl`` is appended (``None``: no file log).
        transport: Optional httpx transport (tests inject a mock).

    Example:
        ```python
        guard = NanoGuard.from_settings(get_settings())
        if guard is not None:
            check = guard.check_user_message("Recommend a glass cleaner under $10")
            print(check.action, check.reason)
        ```
    """

    def __init__(
        self,
        url: str,
        key: str,
        *,
        timeout_s: float = 8.0,
        log_dir: Path | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.url = url
        self.timeout_s = timeout_s
        self._log_path = log_dir / LOG_FILE if log_dir is not None else None
        self._log_lock = threading.Lock()
        self._ids = itertools.count(1)
        self._tools: list[str] | None = None
        self._client = httpx.Client(
            timeout=timeout_s,
            transport=transport,
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": PROTOCOL_VERSION,
            },
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> Self | None:
        """Build the guardrail from settings, or ``None`` when it is off or has no key."""
        if not settings.guardrail_enabled or settings.nano_key is None:
            return None
        return cls(
            settings.nano_url,
            settings.nano_key.get_secret_value(),
            timeout_s=settings.nano_timeout_s,
            log_dir=settings.log_dir,
        )

    # ------------------------------------------------------------------ checks

    def check_user_message(self, text: str) -> GuardCheck:
        """Check an incoming user message before the agent acts on it."""
        return self._check("user_message", {"text": _clip(text)})

    def check_tool_call(self, tool: str, arguments: dict[str, Any]) -> GuardCheck:
        """Check a read/look-up tool call's arguments before it runs."""
        return self._check("tool_call", {"tool": tool, "arguments": arguments}, target=tool)

    def check_tool_result(self, tool: str, result: str) -> GuardCheck:
        """Check a tool's result before the model reads it."""
        return self._check("tool_result", {"tool": tool, "result": _clip(result)}, target=tool)

    def check_reply(self, text: str) -> GuardCheck:
        """Check the reply before it is shown and spoken."""
        return self._check("reply", {"text": _clip(text)})

    # ------------------------------------------------------------------ discovery

    def list_tools(self, refresh: bool = False) -> list[str]:
        """Discover the guardrail's MCP tools (``tools/list``); cached after the first call.

        Raises:
            NanoError: If the server cannot be reached or rejects the key.
        """
        if self._tools is None or refresh:
            self._rpc("initialize", _initialize_params())
            result = self._rpc("tools/list", {})
            self._tools = [str(tool.get("name", "")) for tool in result.get("tools", [])]
        return list(self._tools)

    def usage(self) -> dict[str, Any] | None:
        """This month's calls and credits left (the free ``get_usage`` tool), or ``None``."""
        try:
            return _payload(self._rpc("tools/call", {"name": "get_usage", "arguments": {}}))
        except NanoError as exc:
            logger.info("ProofAgent Nano usage unavailable: %s", exc)
            return None

    def close(self) -> None:
        """Close the HTTP connection pool."""
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ------------------------------------------------------------------ internals

    def _check(
        self, checkpoint: GuardCheckpoint, arguments: dict[str, Any], target: str = ""
    ) -> GuardCheck:
        tool = CHECK_TOOLS[checkpoint]
        started_at, started = utc_now(), time.perf_counter()
        try:
            payload = _payload(self._rpc("tools/call", {"name": tool, "arguments": arguments}))
            action, reason = _verdict(payload)
            use_this = payload.get("use_this")
        except NanoError as exc:
            action, reason, use_this = "UNAVAILABLE", redact(str(exc)), None
        check = GuardCheck(
            checkpoint=checkpoint,
            tool=tool,
            target=target,
            action=action,
            reason=reason,
            use_this=use_this,
            latency_ms=elapsed_ms(started),
            started_at=started_at,
        )
        self._log(check)
        return check

    def _rpc(self, method: str, params: Mapping[str, Any]) -> dict[str, Any]:
        request_id = next(self._ids)
        body = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": dict(params)}
        try:
            response = self._client.post(self.url, json=body)
        except httpx.TimeoutException as exc:
            msg = f"ProofAgent Nano timed out after {self.timeout_s:g} s"
            raise NanoError(msg) from exc
        except httpx.HTTPError as exc:
            msg = f"ProofAgent Nano unreachable: {type(exc).__name__}"
            raise NanoError(msg) from exc
        if response.status_code == httpx.codes.UNAUTHORIZED:
            msg = "ProofAgent Nano rejected the key (401): check NANO_KEY"
            raise NanoError(msg)
        if response.status_code >= httpx.codes.BAD_REQUEST:
            msg = f"ProofAgent Nano answered HTTP {response.status_code}"
            raise NanoError(msg)
        message = _response_message(response, request_id)
        if "error" in message:
            error = message["error"] or {}
            msg = f"ProofAgent Nano error {error.get('code')}: {error.get('message', '')}"
            raise NanoError(msg)
        result = message.get("result")
        if not isinstance(result, dict):
            msg = "ProofAgent Nano returned no result"
            raise NanoError(msg)
        return result

    def _log(self, check: GuardCheck) -> None:
        if self._log_path is None:
            return
        entry = {
            "ts": check.started_at.isoformat(),
            "checkpoint": check.checkpoint,
            "tool": check.tool,
            "target": check.target,
            "action": check.action,
            "latency_ms": check.latency_ms,
            "reason": redact(check.reason)[:300],
        }
        try:
            with self._log_lock:
                self._log_path.parent.mkdir(parents=True, exist_ok=True)
                with self._log_path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(entry) + "\n")
        except OSError as exc:  # a full disk must not break a turn
            logger.warning("Could not write the guardrail log: %s", exc)


# --------------------------------------------------------------------------- helpers


def _initialize_params() -> dict[str, Any]:
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "shopagent-voice-shopping", "version": "1.0"},
    }


def _clip(text: str) -> str:
    return text if len(text) <= MAX_TEXT_CHARS else text[:MAX_TEXT_CHARS]


def _response_message(response: httpx.Response, request_id: int) -> dict[str, Any]:
    """The JSON-RPC message of a plain JSON or a server-sent-events response."""
    content_type = response.headers.get("content-type", "")
    if "text/event-stream" in content_type:
        messages = []
        for line in response.text.splitlines():
            if line.startswith("data:"):
                try:
                    messages.append(json.loads(line[5:].strip()))
                except json.JSONDecodeError:
                    continue
        matching = [m for m in messages if isinstance(m, dict) and m.get("id") == request_id]
        if matching:
            return matching[-1]
        msg = "ProofAgent Nano sent an event stream without a response"
        raise NanoError(msg)
    try:
        message = response.json()
    except ValueError as exc:
        msg = "ProofAgent Nano sent a response that is not JSON"
        raise NanoError(msg) from exc
    if not isinstance(message, dict):
        msg = "ProofAgent Nano sent an unexpected response"
        raise NanoError(msg)
    return message


def _payload(result: dict[str, Any]) -> dict[str, Any]:
    """The tool's answer: ``structuredContent``, else the JSON in its first text content."""
    if result.get("isError"):
        msg = f"ProofAgent Nano tool error: {_first_text(result)[:200]}"
        raise NanoError(msg)
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    text = _first_text(result)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        msg = "ProofAgent Nano returned a non-JSON tool result"
        raise NanoError(msg) from exc
    if not isinstance(parsed, dict):
        msg = "ProofAgent Nano returned an unexpected tool result"
        raise NanoError(msg)
    return parsed


def _first_text(result: dict[str, Any]) -> str:
    for block in result.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "text":
            return str(block.get("text", ""))
    return ""


def _verdict(payload: dict[str, Any]) -> tuple[GuardAction, str]:
    action = str(payload.get("action", "")).upper()
    reason = str(payload.get("reason") or payload.get("next_step") or "")
    if action not in VERDICTS:
        # Never read an unknown answer as permission.
        return "NEEDS_REVIEW", reason or f"Unknown guardrail answer {action or 'none'!r}"
    return action, reason  # type: ignore[return-value]
