"""Side-effecting dependencies of the graph, injected into every node."""

from __future__ import annotations

from dataclasses import dataclass, field

from shopagent.agent.safety import SafetyKB
from shopagent.config import Settings
from shopagent.interfaces import ASREngine, Guardrail, LLMGateway, Toolbox, TTSEngine
from shopagent.prompts import PromptLibrary


@dataclass(frozen=True, slots=True)
class AgentDeps:
    """Everything a node may call, behind the protocols of :mod:`shopagent.interfaces`.

    Attributes:
        settings: Application settings (policy thresholds, paths).
        gateway: LLM gateway, or ``None`` to run the deterministic degraded path.
        toolbox: MCP tool discovery and invocation.
        asr: Speech-to-text engine (``None`` when voice input is unavailable).
        tts: Text-to-speech engine (``None`` disables spoken answers).
        prompts: Prompt library (``prompts/`` folder).
        safety_kb: Safety knowledge base (defaults to the packaged YAML).
        guard: ProofAgent Nano runtime guardrail (``None``: not configured or off).
    """

    settings: Settings
    gateway: LLMGateway | None
    toolbox: Toolbox
    asr: ASREngine | None
    tts: TTSEngine | None
    prompts: PromptLibrary
    safety_kb: SafetyKB = field(default_factory=SafetyKB.load)
    guard: Guardrail | None = None
