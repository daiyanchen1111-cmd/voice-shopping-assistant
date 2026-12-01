"""Protocols for every side-effecting dependency of the agent.

Graph nodes depend only on these interfaces, so each subsystem (retrieval, MCP, voice,
LLM) can be built, tested and swapped independently — tests use in-memory fakes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from shopagent.schemas import (
    AgentResult,
    Constraints,
    CriticIssue,
    DraftAnswer,
    GuardCheck,
    Plan,
    PlannedCall,
    RagSearchResult,
    RouterOutput,
    SearchFilters,
    ToolCallRecord,
    ToolSpec,
    Transcript,
    TTSResult,
    Turn,
)


@runtime_checkable
class Retriever(Protocol):
    """Hybrid search over the private catalog."""

    def search(self, query: str, filters: SearchFilters, k: int) -> RagSearchResult:
        """Return up to ``k`` products matching ``query`` that satisfy every filter."""
        ...


@runtime_checkable
class Toolbox(Protocol):
    """Discovery and invocation of MCP tools."""

    def list_tools(self) -> list[ToolSpec]:
        """Return the tools advertised by the MCP server."""
        ...

    def call(self, tool: str, args: dict[str, Any]) -> tuple[dict[str, Any], ToolCallRecord]:
        """Invoke one tool; never raises for tool-level errors (see the record status)."""
        ...

    def call_many(self, calls: list[PlannedCall]) -> list[tuple[dict[str, Any], ToolCallRecord]]:
        """Invoke several tools concurrently, preserving the input order."""
        ...


@runtime_checkable
class ASREngine(Protocol):
    """Speech-to-text."""

    def transcribe(self, audio: bytes | Path) -> Transcript:
        """Transcribe WAV/MP3 bytes or a file path."""
        ...


@runtime_checkable
class TTSEngine(Protocol):
    """Text-to-speech."""

    def synthesize(self, text: str, out_path: Path) -> TTSResult:
        """Write a WAV file for ``text`` to ``out_path``."""
        ...


@runtime_checkable
class LLMGateway(Protocol):
    """Every LLM call the agent makes, behind one typed interface."""

    def route(self, message: str, history: list[Turn]) -> RouterOutput:
        """Classify intent, extract constraints and screen safety."""
        ...

    def plan(
        self,
        message: str,
        constraints: Constraints,
        tools: list[ToolSpec],
        context: dict[str, Any],
    ) -> Plan:
        """Choose tool calls (function calling over the discovered tool schemas)."""
        ...

    def answer(
        self,
        message: str,
        constraints: Constraints,
        evidence_json: str,
        feedback: list[CriticIssue],
    ) -> DraftAnswer:
        """Write a grounded, cited answer from the evidence only."""
        ...

    def critique(self, draft: DraftAnswer, evidence_json: str) -> list[CriticIssue]:
        """Flag statements in ``draft`` that the evidence does not support."""
        ...


@runtime_checkable
class AgentRunner(Protocol):
    """Runs one conversational turn end to end."""

    def run(
        self,
        *,
        text: str | None = None,
        audio: bytes | None = None,
        thread_id: str = "default",
        speak: bool = True,
    ) -> AgentResult:
        """Process a text or audio request and return the full turn record."""
        ...


@runtime_checkable
class Guardrail(Protocol):
    """Runtime guardrail (ProofAgent Nano over MCP): one check per checkpoint, never raises.

    Every method returns a :class:`~shopagent.schemas.GuardCheck`; a guardrail that cannot
    answer returns ``action="UNAVAILABLE"`` instead of raising.
    """

    def check_user_message(self, text: str) -> GuardCheck:
        """Check an incoming user message (prompt injection, jailbreaks, personal data)."""
        ...

    def check_tool_call(self, tool: str, arguments: dict[str, Any]) -> GuardCheck:
        """Check the arguments of a read/look-up tool call before it runs."""
        ...

    def check_tool_result(self, tool: str, result: str) -> GuardCheck:
        """Check what a tool returned before the model reads it (indirect injection)."""
        ...

    def check_reply(self, text: str) -> GuardCheck:
        """Check the outgoing reply (personal data, secrets, system-prompt leaks)."""
        ...
