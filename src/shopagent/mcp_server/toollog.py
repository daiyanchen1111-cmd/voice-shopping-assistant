"""Tool-call audit trail: one redacted JSON line per tool invocation.

The server appends every call to ``logs/tool_calls.jsonl``; the client builds the same
:class:`~shopagent.schemas.ToolCallRecord` from the structured result it receives, so the
log, the UI and the evaluators all describe a call with the same fields. The audit line
adds what only the server sees in full: the ``provider`` that answered (``serper``,
``fixture:<name>`` or ``catalog:<index version>``) and a compact ``response`` summary —
``doc_id``/``price``/``rating`` per catalog hit, ``title``/``url``/``price`` per web hit —
so a fixture run can never be mistaken for a live one.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final, TypeVar, get_args

from pydantic import BaseModel

from shopagent.logging_utils import JsonlWriter
from shopagent.schemas import ToolCallRecord, ToolStatus, utc_now
from shopagent.timing import elapsed_ms

TOOL_LOG_NAME = "tool_calls.jsonl"
"""File name of the audit log inside ``settings.log_dir``."""

CATALOG_PROVIDER: Final = "catalog"
"""Provider name of ``rag.search`` results (suffixed with ``:<index_version>`` when known)."""

MAX_SUMMARY_TEXT_CHARS: Final = 80
"""Longest text value (titles, URLs) kept in an audit line's ``response`` summary."""

_TOOL_STATUSES: frozenset[str] = frozenset(get_args(ToolStatus))
_SOURCE_KEYS = ("doc_id", "url")
_RESPONSE_FIELDS: Final[dict[str, tuple[str, ...]]] = {
    "doc_id": ("doc_id", "price", "rating"),  # rag.search: catalog products
    "url": ("title", "url", "price"),  # web.search: live results
}
"""Per-hit summary fields, keyed by the field that identifies the kind of hit."""
_INDEX_VERSION_KEY = "index_version"
_ELLIPSIS = "…"

ResultT = TypeVar("ResultT", bound=BaseModel)


def describe_error(exc: BaseException) -> str:
    """Describe an exception as ``"<Type>: <message>"`` for an audit record.

    Exception groups (raised by the MCP transports' task groups) are unwrapped to their
    first leaf, which carries the actual cause (for example ``ConnectError``).
    """
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    message = str(exc)
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    """What a tool call produced, summarised for its audit record.

    Attributes:
        status: Outcome status (``ok``, ``rate_limited`` …).
        cache_hit: Whether the result came from the server's cache (``None``: not cached).
        result_count: Number of result items.
        sources: Catalog ``doc_id`` or URL of every result item.
        error: Why the call failed or returned nothing.
        provider: Backend that answered (``serper``, ``fixture:<name>``,
            ``catalog:<index_version>``); audit log only, not part of the record.
        response: Compact per-hit summary of the result; audit log only.
    """

    status: ToolStatus = "ok"
    cache_hit: bool | None = None
    result_count: int = 0
    sources: tuple[str, ...] = ()
    error: str | None = None
    provider: str | None = None
    response: tuple[dict[str, Any], ...] = ()

    @classmethod
    def failure(cls, status: ToolStatus, error: str) -> ToolOutcome:
        """Build the outcome of a call that produced no result."""
        return cls(status=status, error=error)

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> ToolOutcome:
        """Summarise a structured tool result (``RagSearchResult`` / ``WebSearchResult``).

        Args:
            payload: The JSON form of the tool result.

        Returns:
            The outcome; an unknown ``status`` value is reported as ``"error"``.
        """
        raw_status = payload.get("status", "ok")
        status: ToolStatus = raw_status if raw_status in _TOOL_STATUSES else "error"
        results = [item for item in payload.get("results", []) if isinstance(item, Mapping)]
        cached = payload.get("cached")
        return cls(
            status=status,
            cache_hit=cached if isinstance(cached, bool) else None,
            result_count=len(results),
            sources=tuple(source for item in results if (source := _source_of(item))),
            error=(payload.get("message") or None) if status != "ok" else None,
            provider=_provider_of(payload),
            response=tuple(summary for item in results if (summary := _hit_summary(item))),
        )

    def to_record(
        self,
        tool: str,
        args: Mapping[str, Any],
        *,
        started_at: datetime,
        latency_ms: int,
    ) -> ToolCallRecord:
        """Combine the outcome with the call metadata into an audit record."""
        return ToolCallRecord(
            tool=tool,
            args=dict(args),
            started_at=started_at,
            latency_ms=latency_ms,
            status=self.status,
            cache_hit=self.cache_hit,
            result_count=self.result_count,
            sources=list(self.sources),
            error=self.error,
        )


def _source_of(item: Mapping[str, Any]) -> str | None:
    for key in _SOURCE_KEYS:
        value = item.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _provider_of(payload: Mapping[str, Any]) -> str | None:
    """Name the backend that produced ``payload`` (``None`` when it does not say)."""
    provider = payload.get("provider")
    if isinstance(provider, str) and provider:
        return provider
    version = payload.get(_INDEX_VERSION_KEY)
    if not isinstance(version, str):
        return None
    return f"{CATALOG_PROVIDER}:{version}" if version else CATALOG_PROVIDER


def _hit_summary(item: Mapping[str, Any]) -> dict[str, Any]:
    """The compact, audit-worthy facts of one result item (``{}`` for unknown shapes)."""
    for key, fields in _RESPONSE_FIELDS.items():
        if key in item:
            return {name: _compact(item.get(name)) for name in fields}
    return {}


def _compact(value: Any) -> Any:
    if isinstance(value, str) and len(value) > MAX_SUMMARY_TEXT_CHARS:
        return value[: MAX_SUMMARY_TEXT_CHARS - len(_ELLIPSIS)] + _ELLIPSIS
    return value


def audit_entry(
    record: ToolCallRecord,
    *,
    provider: str | None = None,
    response: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Return the JSON-ready audit line for a call (the format of ``tool_calls.jsonl``).

    Args:
        record: The call's audit record.
        provider: Backend that answered (see :class:`ToolOutcome`); ``None`` if unknown.
        response: Compact per-hit summary of the result.

    Returns:
        The line as a JSON-compatible dict (not yet redacted).
    """
    ended_at = record.started_at + timedelta(milliseconds=record.latency_ms)
    return {
        "ts_start": record.started_at.isoformat(),
        "ts_end": ended_at.isoformat(),
        "latency_ms": record.latency_ms,
        "tool": record.tool,
        "args": record.args,
        "status": record.status,
        "cache_hit": record.cache_hit,
        "result_count": record.result_count,
        "sources": record.sources,
        "error": record.error,
        "provider": provider,
        "response": [dict(hit) for hit in response],
    }


class ToolLogger:
    """Appends one redacted audit line per tool call to a JSONL file.

    Args:
        path: Destination file, created (with its parent directory) on first write.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._writer = JsonlWriter(path)

    def log(
        self,
        record: ToolCallRecord,
        *,
        provider: str | None = None,
        response: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        """Append the audit line of a call (secrets and PII are redacted).

        Args:
            record: The call's audit record.
            provider: Backend that answered, if known.
            response: Compact per-hit summary of the result.
        """
        self._writer.write(audit_entry(record, provider=provider, response=response))

    def run_logged(
        self,
        tool: str,
        args: Mapping[str, Any],
        call: Callable[[], ResultT],
    ) -> ResultT:
        """Run one tool call, time it and log its outcome.

        Args:
            tool: MCP tool name.
            args: The arguments the tool was called with.
            call: Zero-argument callable performing the call.

        Returns:
            Whatever ``call`` returned.

        Raises:
            Exception: Anything ``call`` raises is logged as an ``"error"`` record and
                re-raised unchanged.
        """
        started_at, started = utc_now(), time.perf_counter()

        def finish(outcome: ToolOutcome) -> None:
            latency_ms = elapsed_ms(started)
            record = outcome.to_record(tool, args, started_at=started_at, latency_ms=latency_ms)
            self.log(record, provider=outcome.provider, response=outcome.response)

        try:
            result = call()
        except Exception as exc:
            finish(ToolOutcome.failure("error", describe_error(exc)))
            raise
        finish(ToolOutcome.from_payload(result.model_dump(mode="json")))
        return result
