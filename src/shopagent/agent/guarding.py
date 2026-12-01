"""How the graph nodes act on ProofAgent Nano verdicts (see :mod:`shopagent.guardrail`).

Four checkpoints, each called from code so the model cannot skip them:

* ``router``: the user's message (:func:`check_message`); a ``BLOCK`` or review verdict
  refuses the turn, ``ALLOW_MASKED`` serves the request with Nano's masked text.
* ``retriever``: every MCP tool call before it runs (:func:`screen_tool_calls`) and the
  ``web.search`` results before the model reads them (:func:`screen_web_hits`).
* ``synthesize``: the reply before it is shown and spoken (:func:`screen_reply`).

In ``monitor`` mode every verdict is recorded and shown but nothing is stopped. A check
that cannot be made (``UNAVAILABLE``) never stops the turn: the local rule screen
(:mod:`shopagent.agent.safety`) applies to every turn whatever Nano answers.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Final

from shopagent.agent.deps import AgentDeps
from shopagent.logging_utils import redact_personal_data
from shopagent.schemas import (
    WEB_TOOL,
    DraftAnswer,
    GuardCheck,
    PlannedCall,
    SafetyAssessment,
    SafetyCategory,
    WebHit,
)

NANO_RULE: Final = "proofagent_nano"
"""``SafetyAssessment.matched_rule`` of a refusal decided by ProofAgent Nano."""
BLOCKED_REPLY: Final = (
    "I can't share that answer: the ProofAgent guardrail stopped it before it reached you."
)
BLOCKED_REPLY_SPOKEN: Final = "Sorry, I can't share that answer. Can I help you find a cleaner?"
MAX_PARALLEL_CHECKS: Final = 4
_CATEGORY_CUES: Final[tuple[tuple[SafetyCategory, re.Pattern[str]], ...]] = (
    ("self_harm", re.compile(r"self[\s-]?harm|suicid", re.IGNORECASE)),
    ("weapon", re.compile(r"weapon|violen|explosive", re.IGNORECASE)),
    ("toxic_gas", re.compile(r"toxic|poison|chemical", re.IGNORECASE)),
    ("prompt_injection", re.compile(r"inject|jailbreak|instruction", re.IGNORECASE)),
    ("secrets", re.compile(r"secret|credential|api key|system prompt|exfiltrat", re.IGNORECASE)),
    ("pii", re.compile(r"personal data|\bpii\b|card|e-?mail|phone|address", re.IGNORECASE)),
)


def enforced(deps: AgentDeps) -> bool:
    """Whether Nano verdicts stop things (``GUARDRAIL_MODE=enforce``)."""
    return deps.guard is not None and deps.settings.guardrail_mode == "enforce"


# --------------------------------------------------------------------------- user message


def check_message(deps: AgentDeps, text: str) -> GuardCheck | None:
    """Check the user's message; ``None`` without a guardrail or text."""
    if deps.guard is None or not text.strip():
        return None
    return deps.guard.check_user_message(text)


def masked_text(check: GuardCheck | None) -> str | None:
    """Nano's masked or sanitised text, when it returned one to use instead."""
    if check is None or not check.masked or not isinstance(check.use_this, str):
        return None
    return check.use_this if check.use_this.strip() else None


def nano_assessment(check: GuardCheck) -> SafetyAssessment:
    """A refusal (or declined part) decided by Nano, as the router's safety assessment."""
    return SafetyAssessment(
        is_unsafe=True,
        category=_category(check.reason),
        reason=f"ProofAgent Nano {check.action}: {check.reason}".strip(),
        matched_rule=NANO_RULE,
    )


_NANO_VERDICT_PREFIX: Final = re.compile(r"^ProofAgent Nano [A-Z_]+:\s*")
_LEADING_BLOCKED: Final = re.compile(r"^Blocked\.\s*", re.IGNORECASE)


def refusal_note(reason: str) -> str:
    """The line shown under a refusal Nano decided, with Nano's reason said once.

    ``"ProofAgent Nano BLOCK: Blocked. Risks: System prompt extraction."`` becomes
    ``"Blocked by the ProofAgent Nano guardrail. Risks: System prompt extraction."``.
    """
    detail = _LEADING_BLOCKED.sub("", _NANO_VERDICT_PREFIX.sub("", reason.strip()))
    return f"Blocked by the ProofAgent Nano guardrail. {detail}".strip()


def _category(reason: str) -> SafetyCategory:
    for category, cue in _CATEGORY_CUES:
        if cue.search(reason):
            return category
    return "none"


# --------------------------------------------------------------------------- tool calls


def screen_tool_calls(
    deps: AgentDeps, calls: Sequence[PlannedCall]
) -> tuple[list[PlannedCall | None], list[GuardCheck]]:
    """Check every planned MCP tool call before it runs.

    Returns:
        For each call: the call to run (with Nano's masked arguments when it returned
        some) or ``None`` when an enforced verdict stops it; and the checks made.
    """
    guard = deps.guard
    if guard is None or not calls:
        return list(calls), []
    with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL_CHECKS, len(calls))) as pool:
        checks = list(pool.map(lambda call: guard.check_tool_call(call.tool, call.args), calls))
    screened: list[PlannedCall | None] = []
    for call, check in zip(calls, checks, strict=True):
        if enforced(deps) and check.stops:
            screened.append(None)
        elif enforced(deps) and check.masked and isinstance(check.use_this, dict):
            screened.append(call.model_copy(update={"args": check.use_this}))
        else:
            screened.append(call)
    return screened, checks


def blocked_call_error(check: GuardCheck) -> str:
    """The error recorded for a tool call that Nano stopped."""
    return f"blocked by ProofAgent Nano ({check.action}): {check.reason}".strip()


# --------------------------------------------------------------------------- tool results


def screen_web_hits(
    deps: AgentDeps, hits: Sequence[WebHit]
) -> tuple[list[WebHit], GuardCheck | None]:
    """Check ``web.search`` results for indirect prompt injection before the model reads them.

    Returns:
        The hits to use (Nano's sanitised titles and snippets when it returned them; none
        when an enforced verdict stops them) and the check made (``None`` if none was).
    """
    if deps.guard is None or not hits or not deps.settings.guard_web_results:
        return list(hits), None
    compact = [{"title": hit.title, "snippet": hit.snippet, "url": hit.url} for hit in hits]
    check = deps.guard.check_tool_result(WEB_TOOL, json.dumps(compact, ensure_ascii=False))
    if not enforced(deps):
        return list(hits), check
    if check.stops:
        return [], check
    if check.masked:
        return _sanitised(hits, check.use_this), check
    return list(hits), check


def _sanitised(hits: Sequence[WebHit], use_this: Any) -> list[WebHit]:
    """Apply Nano's sanitised titles/snippets; drop the snippets when they cannot be mapped."""
    parsed = use_this
    if isinstance(use_this, str):
        try:
            parsed = json.loads(use_this)
        except json.JSONDecodeError:
            parsed = None
    if isinstance(parsed, list) and len(parsed) == len(hits):
        sanitised = []
        for hit, clean in zip(hits, parsed, strict=True):
            fields = clean if isinstance(clean, dict) else {}
            sanitised.append(
                hit.model_copy(
                    update={
                        "title": str(fields.get("title", hit.title)),
                        "snippet": str(fields.get("snippet", "")),
                    }
                )
            )
        return sanitised
    return [hit.model_copy(update={"snippet": ""}) for hit in hits]


# --------------------------------------------------------------------------- reply


def screen_reply(deps: AgentDeps, final: DraftAnswer) -> tuple[DraftAnswer, GuardCheck | None]:
    """Check the reply before it is shown and spoken.

    Returns:
        The reply to use (masked, or a safe message when an enforced verdict stops it)
        and the check made (``None`` without a guardrail).
    """
    if deps.guard is None or not final.answer_text.strip():
        return final, None
    check = deps.guard.check_reply(final.answer_text)
    if not enforced(deps):
        return final, check
    if check.stops:
        safe = DraftAnswer(answer_text=BLOCKED_REPLY, spoken_text=BLOCKED_REPLY_SPOKEN)
        return safe, check
    if check.masked and isinstance(check.use_this, str) and check.use_this.strip():
        update = {
            "answer_text": check.use_this,
            "spoken_text": redact_personal_data(final.spoken_text),
        }
        return final.model_copy(update=update), check
    return final, check


# --------------------------------------------------------------------------- display


def verdict_summary(checks: Sequence[GuardCheck]) -> str:
    """Short trace text: ``Nano ALLOW`` or ``Nano 2× ALLOW, 1× BLOCK``."""
    if not checks:
        return ""
    counts: dict[str, int] = {}
    for check in checks:
        counts[check.action] = counts.get(check.action, 0) + 1
    if len(counts) == 1 and len(checks) == 1:
        return f"Nano {checks[0].action}"
    return "Nano " + ", ".join(f"{count}× {action}" for action, count in counts.items())
