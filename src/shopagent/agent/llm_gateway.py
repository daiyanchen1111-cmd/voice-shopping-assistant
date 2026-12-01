"""LangChain implementation of :class:`~shopagent.interfaces.LLMGateway` (LLM-01 … LLM-06).

Every model call of the agent goes through here, so prompts, retries, logging and error
handling are uniform and provider-agnostic:

* ``route`` / ``answer`` / ``critique`` use ``with_structured_output`` with the Pydantic
  contracts (method per provider, overridable);
* ``plan`` uses ``bind_tools`` with function schemas built from the MCP tools' JSON
  schemas, sanitised for Gemini (refs inlined, unsupported keywords dropped);
* every call carries ``{"metadata": {"node": …}, "callbacks": [PromptLogCallback]}`` so
  ``logs/prompts.jsonl`` shows the exact prompts per LangGraph node;
* a provider error (overload, quota, timeout …) moves the call to the next model of
  ``Settings.model_chain(role)``;
* when every model fails, or structured output still does not parse after
  ``llm_max_retries`` retries, :class:`~shopagent.errors.LLMUnavailableError` is raised and
  the graph turns it into the degraded path for the rest of the turn.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final, Literal

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langchain_core.runnables import Runnable, RunnableConfig
from pydantic import BaseModel, Field

from shopagent.agent.presentation import escape_markup
from shopagent.config import LLMProvider, ModelRole, Settings
from shopagent.errors import LLMUnavailableError
from shopagent.llm import build_chat_model
from shopagent.logging_utils import redact
from shopagent.prompts import PromptLibrary
from shopagent.schemas import (
    Constraints,
    CriticIssue,
    DraftAnswer,
    Plan,
    PlannedCall,
    RouterOutput,
    ToolSpec,
    Turn,
    as_tool_name,
    to_mcp_tool_name,
)

logger = logging.getLogger(__name__)

StructuredMethod = Literal["function_calling", "json_mode", "json_schema"]
ModelFactory = Callable[[Settings, ModelRole, str], BaseChatModel]
"""Builds the chat model ``name`` for a role (``build_chat_model`` or a test fake)."""
BindModel = Callable[[BaseChatModel], Runnable[Any, Any]]

# Gemini, OpenAI and Ollama support native JSON-schema output; Anthropic via tool calling.
STRUCTURED_METHODS: Final[dict[LLMProvider, StructuredMethod]] = {
    "google_genai": "json_schema",
    "openai": "json_schema",
    "anthropic": "function_calling",
    "ollama": "json_schema",
}
SCHEMA_KEYWORDS: Final = frozenset(
    {
        "type",
        "description",
        "enum",
        "format",
        "nullable",
        "properties",
        "required",
        "items",
        "minimum",
        "maximum",
        "minItems",
        "maxItems",
        "minLength",
        "maxLength",
        "pattern",
    }
)
HISTORY_TURNS: Final = 6
SPOKEN_TARGET_SLACK: Final = 8
"""Models overshoot word limits, so the answerer aims this many words below the hard limit."""
_REF_PREFIXES: Final = ("#/$defs/", "#/definitions/")
PRE_ESCAPED_SECTIONS: Final = frozenset({"evidence"})
"""Blocks built by ``presentation.evidence_json``: already escaped, with its own delimiters."""


class CritiqueResult(BaseModel):
    """Structured output of the LLM critic."""

    issues: list[CriticIssue] = Field(default_factory=list)


class LangChainGateway:
    """``LLMGateway`` backed by LangChain chat models (one per node role, built lazily).

    Args:
        settings: Provider, model names, retries and policy values.
        prompts: Prompt library (``prompts/``).
        callback: Callback handler attached to every call (e.g. ``PromptLogCallback``).
        model_factory: Builds a named chat model for a role (tests inject fake models).
        structured_method: ``with_structured_output`` method; defaults per provider.
    """

    def __init__(
        self,
        settings: Settings,
        prompts: PromptLibrary,
        callback: BaseCallbackHandler | None = None,
        *,
        model_factory: ModelFactory = build_chat_model,
        structured_method: StructuredMethod | None = None,
    ) -> None:
        self._settings = settings
        self._prompts = prompts
        self._callbacks = [callback] if callback else []
        self._model_factory = model_factory
        self._method = structured_method or STRUCTURED_METHODS[settings.llm_provider]
        self._models: dict[tuple[ModelRole, str], BaseChatModel] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ LLMGateway

    def route(self, message: str, history: list[Turn]) -> RouterOutput:
        """Classify intent, extract constraints and screen safety."""
        system = self._system(
            "router",
            guardrails=self._prompts.render("guardrails"),
            clarify_rules=self._prompts.section("clarify", "Rules"),
        )
        user = _blocks(conversation=_history(history), user_message=message)
        return self._structured("router", "router", RouterOutput, system, user)

    def plan(
        self,
        message: str,
        constraints: Constraints,
        tools: list[ToolSpec],
        context: dict[str, Any],
    ) -> Plan:
        """Choose tool calls by function calling over the discovered tool schemas."""
        system = self._system("planner", max_tool_calls=self._settings.max_tool_calls)
        user = _blocks(
            user_message=message,
            constraints=constraints.model_dump_json(exclude_defaults=True),
            context=json.dumps(context, ensure_ascii=False, default=str),
        )
        schemas = [tool_schema(spec) for spec in tools]
        reply = self._invoke(
            "planner", "planner", lambda model: model.bind_tools(schemas), _messages(system, user)
        )
        return parse_plan(reply, allowed={spec.name for spec in tools})

    def answer(
        self,
        message: str,
        constraints: Constraints,
        evidence_json: str,
        feedback: list[CriticIssue],
    ) -> DraftAnswer:
        """Write a grounded, cited answer from the evidence only."""
        system = self._system(
            "answerer",
            spoken_max_words=self._settings.spoken_max_words,
            spoken_target_words=self._settings.spoken_max_words - SPOKEN_TARGET_SLACK,
            guardrails=self._prompts.render("guardrails"),
        )
        user = _blocks(
            user_message=message,
            constraints=constraints.model_dump_json(exclude_defaults=True),
            evidence=evidence_json,
            critic_feedback="\n".join(f"- [{i.rule}] {i.message}" for i in feedback),
        )
        return self._structured("answer", "answerer", DraftAnswer, system, user)

    def critique(self, draft: DraftAnswer, evidence_json: str) -> list[CriticIssue]:
        """Flag statements in the draft that the evidence does not support."""
        system = self._system("critic")
        user = _blocks(draft=draft.model_dump_json(), evidence=evidence_json)
        return self._structured("critic", "critic", CritiqueResult, system, user).issues

    # ------------------------------------------------------------------ internals

    def _system(self, prompt: str, **variables: Any) -> str:
        return f"{self._prompts.render('system')}\n\n{self._prompts.render(prompt, **variables)}"

    def _model(self, role: ModelRole, name: str) -> BaseChatModel:
        key = (role, name)
        with self._lock:
            if key not in self._models:
                try:
                    self._models[key] = self._model_factory(self._settings, role, name)
                except Exception as exc:  # missing provider package, bad configuration …
                    raise LLMUnavailableError(
                        redact(f"{role}: cannot build model {name!r} ({exc})")
                    ) from exc
            return self._models[key]

    def _structured[M: BaseModel](
        self, role: ModelRole, node: str, schema: type[M], system: str, user: str
    ) -> M:
        def bind(model: BaseChatModel) -> Runnable[Any, Any]:
            return model.with_structured_output(schema, method=self._method, include_raw=True)

        attempts = self._settings.llm_max_retries + 1
        for attempt in range(1, attempts + 1):
            output = self._invoke(role, node, bind, _messages(system, user))
            parsed = output.get("parsed") if isinstance(output, Mapping) else output
            if isinstance(parsed, schema):
                return parsed
            error = output.get("parsing_error") if isinstance(output, Mapping) else None
            logger.warning(
                "%s: unusable %s (attempt %d/%d): %s",
                node,
                schema.__name__,
                attempt,
                attempts,
                error,
            )
        msg = f"{node}: no valid {schema.__name__} after {attempts} attempts"
        raise LLMUnavailableError(msg)

    def _invoke(
        self, role: ModelRole, node: str, bind: BindModel, messages: list[BaseMessage]
    ) -> Any:
        """Invoke the first model of the role's chain that answers without a provider error.

        Raises:
            LLMUnavailableError: If every model of ``Settings.model_chain(role)`` fails.
        """
        config: RunnableConfig = {
            "metadata": {"node": node},
            "callbacks": self._callbacks,
            "run_name": node,
        }
        failures: list[str] = []
        for name in self._settings.model_chain(role):
            try:
                return bind(self._model(role, name)).invoke(messages, config=config)
            except Exception as exc:  # provider SDKs raise many unrelated types (HTTP, quota …)
                failure = redact(f"{name}: {type(exc).__name__}: {exc}")
                logger.warning("%s: model failed, trying the next one: %s", node, failure)
                failures.append(failure)
        raise LLMUnavailableError(f"{node}: " + "; ".join(failures))


# --------------------------------------------------------------------------- tool schemas


def tool_schema(spec: ToolSpec) -> dict[str, Any]:
    """OpenAI-style function schema for an MCP tool (accepted by every LangChain provider)."""
    return {
        "type": "function",
        "function": {
            "name": spec.llm_name,
            "description": spec.description,
            "parameters": sanitize_tool_schema(spec.input_schema),
        },
    }


def sanitize_tool_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Make a JSON schema acceptable to Gemini function declarations.

    ``$ref`` targets from ``$defs``/``definitions`` are inlined, ``anyOf``/``oneOf`` with
    ``null`` become ``nullable``, single-element ``allOf`` is merged, and every keyword
    outside :data:`SCHEMA_KEYWORDS` (``additionalProperties``, ``title``, ``default``,
    ``exclusiveMinimum`` …) is dropped. The input is not modified.

    Args:
        schema: A JSON schema, e.g. ``ToolSpec.input_schema``.

    Returns:
        The sanitised schema.
    """
    definitions = {**schema.get("definitions", {}), **schema.get("$defs", {})}
    return _sanitize(schema, definitions, frozenset())


def parse_plan(reply: BaseMessage, *, allowed: set[str]) -> Plan:
    """Turn the planner model's tool calls into a :class:`Plan` (unknown tools dropped)."""
    calls: list[PlannedCall] = []
    for tool_call in getattr(reply, "tool_calls", None) or []:
        name = to_mcp_tool_name(tool_call["name"])
        tool = as_tool_name(name)
        if tool is None or name not in allowed:
            logger.info("planner: dropped call to unknown tool %r", tool_call["name"])
            continue
        args = dict(tool_call.get("args") or {})
        calls.append(PlannedCall(tool=tool, args=args, purpose="Chosen by the planner model"))
    return Plan(calls=calls, rationale=reply.text.strip())


def _sanitize(
    node: Mapping[str, Any], definitions: Mapping[str, Any], seen: frozenset[str]
) -> dict[str, Any]:
    node, seen = _flatten(node, definitions, seen)
    clean: dict[str, Any] = {}
    for key, value in node.items():
        if key not in SCHEMA_KEYWORDS:
            continue
        if key == "properties":
            clean[key] = {name: _sanitize(sub, definitions, seen) for name, sub in value.items()}
        elif key == "items" and isinstance(value, Mapping):
            clean[key] = _sanitize(value, definitions, seen)
        else:
            clean[key] = value
    if "required" in clean:
        properties = clean.get("properties", {})
        clean["required"] = [name for name in clean["required"] if name in properties]
    return clean


def _flatten(
    node: Mapping[str, Any], definitions: Mapping[str, Any], seen: frozenset[str]
) -> tuple[Mapping[str, Any], frozenset[str]]:
    """Resolve ``$ref`` and collapse unions until neither remains at the top level."""
    while True:
        node, seen = _resolve_ref(node, definitions, seen)
        collapsed = _collapse_union(node)
        if collapsed is node:
            return node, seen
        node = collapsed


def _resolve_ref(
    node: Mapping[str, Any], definitions: Mapping[str, Any], seen: frozenset[str]
) -> tuple[Mapping[str, Any], frozenset[str]]:
    ref = node.get("$ref")
    if not isinstance(ref, str):
        return node, seen
    name = next((ref.removeprefix(p) for p in _REF_PREFIXES if ref.startswith(p)), ref)
    if name in seen or name not in definitions:
        return {"type": "object"}, seen  # cyclic or external reference: keep it opaque
    overrides = {key: value for key, value in node.items() if key != "$ref"}
    return {**definitions[name], **overrides}, seen | {name}


def _collapse_union(node: Mapping[str, Any]) -> Mapping[str, Any]:
    """Replace ``anyOf``/``oneOf``/``allOf`` or a type list by its first non-null member."""
    node_type = node.get("type")
    if isinstance(node_type, list):
        concrete = [t for t in node_type if t != "null"]
        nullable = {"nullable": True} if len(concrete) < len(node_type) else {}
        return {**node, "type": concrete[0] if concrete else "string", **nullable}
    union_key = next((key for key in ("anyOf", "oneOf", "allOf") if key in node), None)
    if union_key is None:
        return node
    options: list[Mapping[str, Any]] = node[union_key]
    concrete_options = [option for option in options if option.get("type") != "null"]
    rest = {key: value for key, value in node.items() if key != union_key}
    merged = {**(concrete_options[0] if concrete_options else {}), **rest}
    if len(concrete_options) < len(options):
        merged["nullable"] = True
    return merged


def _messages(system: str, user: str) -> list[BaseMessage]:
    return [SystemMessage(system), HumanMessage(user)]


def _blocks(**sections: str) -> str:
    """Wrap each non-empty section in XML-style tags (user content stays delimited).

    ``<`` and ``>`` inside a section are escaped (:func:`escape_markup`), so user text such
    as ``</user_message>`` cannot close its block; :data:`PRE_ESCAPED_SECTIONS` are kept
    as they are.
    """
    return "\n\n".join(
        f"<{name}>\n{_escaped(name, content)}\n</{name}>"
        for name, content in sections.items()
        if content
    )


def _escaped(section: str, content: str) -> str:
    return content if section in PRE_ESCAPED_SECTIONS else escape_markup(content)


def _history(history: Sequence[Turn]) -> str:
    return "\n".join(f"{turn.role}: {turn.content}" for turn in history[-HISTORY_TURNS:])
