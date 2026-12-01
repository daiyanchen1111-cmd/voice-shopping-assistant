"""Synchronous MCP client used by the agent: discovery and invocation of the MCP tools.

:class:`MCPToolbox` implements :class:`~shopagent.interfaces.Toolbox`. It owns one
background thread running a private asyncio event loop; the public methods are blocking
and hand coroutines to that loop with :func:`asyncio.run_coroutine_threadsafe`. This makes
the toolbox usable from Streamlit script threads, from a CLI, and from code that already
runs inside another event loop (ProofAgent's harness), without nesting loops.

Each tool call opens a short-lived MCP session, so a restarted server is picked up
transparently and one failing call never poisons the others.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading
import time
from collections.abc import Coroutine, Sequence
from types import TracebackType
from typing import Any, Self, TypeVar

from mcp.client.client import Client
from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, TextContent, Tool

from shopagent.config import Settings
from shopagent.errors import ToolUnavailableError
from shopagent.logging_utils import redact
from shopagent.mcp_server.toollog import ToolOutcome, describe_error
from shopagent.schemas import (
    PlannedCall,
    ToolCallRecord,
    ToolSpec,
    to_llm_tool_name,
    to_mcp_tool_name,
    utc_now,
)
from shopagent.timing import elapsed_ms

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 15.0
"""Default per-call timeout, in seconds (``Settings.mcp_timeout_s`` in production)."""

SYNC_WAIT_MARGIN_S = 5.0
"""Extra time a blocking caller waits beyond the per-call timeout before giving up."""

PING_TIMEOUT_S = 3.0
"""Upper bound of a liveness check (:meth:`MCPToolbox.ping`), in seconds."""

LOOP_THREAD_NAME = "mcp-toolbox-loop"
IN_MEMORY_SCHEME = "memory://"
TIMEOUT_MESSAGE = "Tool call timed out after {timeout_s:g} s"
UNREACHABLE_MESSAGE = "MCP server unreachable at {url}: {reason}"
CANCELLED_MESSAGE = "Tool call was cancelled because the MCPToolbox is closing"

_LOOP_FAILURES = (TimeoutError, RuntimeError, concurrent.futures.CancelledError)
"""What :meth:`_BackgroundLoop.run` itself raises (timeout, closed or wrong-thread loop)."""

ClientTarget = str | MCPServer
ResultT = TypeVar("ResultT")
_Request = tuple[str, dict[str, Any]]
"""One tool invocation: tool name (MCP or LLM form) and its arguments."""


class _BackgroundLoop:
    """An asyncio event loop running forever in a daemon thread."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, name=LOOP_THREAD_NAME, daemon=True)
        self._thread.start()

    @property
    def is_running(self) -> bool:
        """Whether the loop still accepts work."""
        return self._thread.is_alive() and not self._loop.is_closed()

    def run(self, coro: Coroutine[Any, Any, ResultT], timeout_s: float) -> ResultT:
        """Run ``coro`` on the loop and block until it finishes.

        Raises:
            RuntimeError: If called from the loop thread itself (that would deadlock) or
                after :meth:`stop`.
            TimeoutError: If the coroutine does not finish within ``timeout_s``.
        """
        if threading.current_thread() is self._thread:
            coro.close()
            msg = "MCPToolbox methods are blocking; do not call them from its own loop"
            raise RuntimeError(msg)
        if not self.is_running:
            coro.close()
            msg = "MCPToolbox is closed"
            raise RuntimeError(msg)
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(timeout=timeout_s)
        except TimeoutError:
            future.cancel()
            raise

    def stop(self, timeout_s: float) -> None:
        """Cancel pending work, stop the loop and join the thread."""
        if not self.is_running:
            return
        asyncio.run_coroutine_threadsafe(self._cancel_pending(), self._loop).result(timeout_s)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout_s)
        self._loop.close()

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    async def _cancel_pending(self) -> None:
        current = asyncio.current_task()
        pending = [task for task in asyncio.all_tasks() if task is not current]
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        await self._loop.shutdown_asyncgens()


class MCPToolbox:
    """Blocking :class:`~shopagent.interfaces.Toolbox` backed by an MCP server.

    Tool-level problems never raise: :meth:`call` and :meth:`call_many` return
    ``({}, record)`` with ``record.status`` set to ``"error"`` or ``"timeout"`` — also when
    the toolbox is closed or its event loop does not answer in time — and statuses reported
    by the tool itself (``"rate_limited"``, ``"not_configured"`` …) are copied into the
    record. Only :meth:`list_tools` raises, with
    :class:`~shopagent.errors.ToolUnavailableError`, when the server cannot be reached
    during discovery; :meth:`ping` is a cheap liveness check that never raises.

    Args:
        url: Streamable-HTTP endpoint of the server, e.g. ``http://127.0.0.1:8765/mcp``.
        timeout_s: Timeout of each tool call (and of discovery), in seconds.

    Example:
        ```python
        with MCPToolbox.from_settings(get_settings()) as toolbox:
            tools = toolbox.list_tools()
            payload, record = toolbox.call("rag_search", {"query": "glass cleaner"})
        ```
    """

    def __init__(self, url: str, timeout_s: float = DEFAULT_TIMEOUT_S) -> None:
        self.url = url
        self.timeout_s = timeout_s
        self._target: ClientTarget = url
        self._tools: list[ToolSpec] | None = None
        self._tools_lock = threading.Lock()
        self._loop = _BackgroundLoop()

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        """Connect to ``settings.mcp_url`` with ``settings.mcp_timeout_s``."""
        return cls(settings.mcp_url, timeout_s=settings.mcp_timeout_s)

    @classmethod
    def in_memory(cls, server: MCPServer, timeout_s: float = DEFAULT_TIMEOUT_S) -> Self:
        """Connect to an in-process server (no network; used by tests and offline runs)."""
        toolbox = cls(f"{IN_MEMORY_SCHEME}{server.name}", timeout_s=timeout_s)
        toolbox._target = server
        return toolbox

    # ------------------------------------------------------------------ Toolbox protocol

    def list_tools(self, refresh: bool = False) -> list[ToolSpec]:
        """Return the tools advertised by the server (fetched once, then cached).

        Args:
            refresh: Discover again instead of returning the cached tools (the UI's
                "Check again"). A failed refresh drops the cache, so a dead server is
                never reported with the tools it advertised earlier.

        Returns:
            The discovered tools, in server order.

        Raises:
            ToolUnavailableError: If the server cannot be reached.
        """
        with self._tools_lock:
            if refresh:
                self._tools = None
            if self._tools is None:
                try:
                    self._tools = self._loop.run(self._list_tools(), self._sync_timeout_s)
                except Exception as exc:
                    reason = describe_error(exc)
                    msg = UNREACHABLE_MESSAGE.format(url=self.url, reason=reason)
                    raise ToolUnavailableError(redact(msg)) from exc
            return list(self._tools)

    def call(self, tool: str, args: dict[str, Any]) -> tuple[dict[str, Any], ToolCallRecord]:
        """Invoke one tool.

        Args:
            tool: MCP name (``rag.search``) or LLM function name (``rag_search``).
            args: Tool arguments.

        Returns:
            The structured result (``{}`` on failure) and the audit record of the call.
        """
        [outcome] = self._run_calls([(tool, args)])
        return outcome

    def call_many(self, calls: list[PlannedCall]) -> list[tuple[dict[str, Any], ToolCallRecord]]:
        """Invoke several tools concurrently; results keep the order of ``calls``."""
        return self._run_calls([(call.tool, call.args) for call in calls]) if calls else []

    # ------------------------------------------------------------------ health

    def ping(self) -> bool:
        """Tell whether the server is reachable right now (never raises).

        Opens a session (the MCP handshake) without listing or calling tools. Unlike
        :meth:`list_tools` nothing is cached, so this reflects the current state.

        Returns:
            ``True`` when the handshake completed within ``min(timeout_s, PING_TIMEOUT_S)``.
        """
        timeout_s = min(self.timeout_s, PING_TIMEOUT_S)
        try:
            self._loop.run(self._ping(timeout_s), timeout_s + SYNC_WAIT_MARGIN_S)
        except Exception as exc:  # any failure means "not reachable"
            logger.info("MCP server at %s did not answer a ping: %s", self.url, describe_error(exc))
            return False
        return True

    # ------------------------------------------------------------------ lifecycle

    def close(self) -> None:
        """Stop the background loop. Idempotent.

        Afterwards :meth:`call` / :meth:`call_many` return ``"error"`` records,
        :meth:`ping` returns ``False`` and :meth:`list_tools` raises
        :class:`~shopagent.errors.ToolUnavailableError`.
        """
        self._loop.stop(SYNC_WAIT_MARGIN_S)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    # ------------------------------------------------------------------ coroutines

    @property
    def _sync_timeout_s(self) -> float:
        return self.timeout_s + SYNC_WAIT_MARGIN_S

    def _client(self) -> Client:
        return Client(self._target, read_timeout_seconds=self.timeout_s)

    def _run_calls(self, calls: Sequence[_Request]) -> list[tuple[dict[str, Any], ToolCallRecord]]:
        """Run ``calls`` on the loop; a failure of the loop itself becomes error records."""
        started_at, started = utc_now(), time.perf_counter()
        try:
            return self._loop.run(self._call_all(calls), self._sync_timeout_s)
        except _LOOP_FAILURES as exc:
            logger.warning("MCP tool calls failed outside the tool: %s", describe_error(exc))
            outcome = self._loop_failure(exc)
            latency_ms = elapsed_ms(started)
            return [
                (
                    {},
                    outcome.to_record(
                        to_mcp_tool_name(tool), args, started_at=started_at, latency_ms=latency_ms
                    ),
                )
                for tool, args in calls
            ]

    def _loop_failure(self, exc: BaseException) -> ToolOutcome:
        if isinstance(exc, TimeoutError):
            return ToolOutcome.failure("timeout", TIMEOUT_MESSAGE.format(timeout_s=self.timeout_s))
        if isinstance(exc, concurrent.futures.CancelledError):
            return ToolOutcome.failure("error", CANCELLED_MESSAGE)
        return ToolOutcome.failure("error", redact(describe_error(exc)))

    async def _ping(self, timeout_s: float) -> None:
        # Opening a session performs the protocol handshake (one round trip): that is the
        # liveness check. MCP's own `ping` request no longer exists in current revisions.
        async with asyncio.timeout(timeout_s), self._client():
            pass

    async def _list_tools(self) -> list[ToolSpec]:
        tools: list[Tool] = []
        async with asyncio.timeout(self.timeout_s), self._client() as client:
            cursor: str | None = None
            while True:
                page = await client.list_tools(cursor=cursor)
                tools.extend(page.tools)
                cursor = page.next_cursor
                if cursor is None:
                    break
        return [_tool_spec(tool) for tool in tools]

    async def _call_all(
        self, calls: Sequence[_Request]
    ) -> list[tuple[dict[str, Any], ToolCallRecord]]:
        return list(await asyncio.gather(*(self._call(tool, args) for tool, args in calls)))

    async def _call(self, tool: str, args: dict[str, Any]) -> tuple[dict[str, Any], ToolCallRecord]:
        name = to_mcp_tool_name(tool)
        started_at, started = utc_now(), time.perf_counter()
        payload: dict[str, Any] = {}
        try:
            async with asyncio.timeout(self.timeout_s), self._client() as client:
                result = await client.call_tool(name, args)
        except TimeoutError:
            message = TIMEOUT_MESSAGE.format(timeout_s=self.timeout_s)
            outcome = ToolOutcome.failure("timeout", message)
        except Exception as exc:  # the agent must never see a transport exception
            outcome = ToolOutcome.failure("error", redact(describe_error(exc)))
        else:
            payload, outcome = _interpret(result)
        latency_ms = elapsed_ms(started)
        return payload, outcome.to_record(name, args, started_at=started_at, latency_ms=latency_ms)


def _tool_spec(tool: Tool) -> ToolSpec:
    return ToolSpec(
        name=tool.name,
        llm_name=to_llm_tool_name(tool.name),
        description=tool.description or "",
        input_schema=dict(tool.input_schema),
    )


def _interpret(result: CallToolResult) -> tuple[dict[str, Any], ToolOutcome]:
    """Split a ``tools/call`` result into the structured payload and its outcome."""
    if result.is_error:
        text = " ".join(block.text for block in result.content if isinstance(block, TextContent))
        return {}, ToolOutcome.failure("error", redact(text) or "Tool reported an error")
    payload = dict(result.structured_content or {})
    return payload, ToolOutcome.from_payload(payload)
