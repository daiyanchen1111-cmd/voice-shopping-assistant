"""Logging helpers: secret/PII redaction and append-only JSONL audit logs."""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

REDACTED = "[REDACTED]"
LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"

# Public numbers that must survive redaction (they are part of safety answers).
_PUBLIC_NUMBERS = frozenset({"1-800-222-1222"})
_LUHN_MAX_DIGIT = 9

_SECRET_PATTERNS = (
    re.compile(r"AIza[0-9A-Za-z_\-]{30,}"),  # Google API keys
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"),  # OpenAI / Anthropic style keys
    re.compile(r"\b[0-9a-fA-F]{32,}\b"),  # long hex tokens (e.g. Serper keys)
)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Not preceded by a digit or a decimal point, so float fractions are never "cards".
_CARD = re.compile(r"(?<![\d.])(?:\d[ -]?){12,18}\d(?!\d)")
_PHONE = re.compile(r"(?<![\w$])(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\w)")
# Extra personal-data patterns for user text that is passed on (not needed for logs).
_SSN = re.compile(r"(?<![\d-])\d{3}-\d{2}-\d{4}(?![\d-])")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b")
_SHORT_PHONE = re.compile(r"(?<![\w$])\+\d{1,3}[\s.-]?\d{3}[\s.-]\d{4}(?!\w)")


def _passes_luhn(candidate: str) -> bool:
    digits = [int(ch) for ch in candidate if ch.isdigit()]
    checksum = 0
    for index, digit in enumerate(reversed(digits)):
        if index % 2 == 1:
            digit *= 2
            if digit > _LUHN_MAX_DIGIT:
                digit -= 9
        checksum += digit
    return checksum % 10 == 0


def _mask_card(match: re.Match[str]) -> str:
    return REDACTED if _passes_luhn(match.group(0)) else match.group(0)


def _mask_phone(match: re.Match[str]) -> str:
    return match.group(0) if match.group(0) in _PUBLIC_NUMBERS else REDACTED


def redact(text: str) -> str:
    """Mask API keys, tokens, e-mail addresses, phone numbers and card numbers.

    Args:
        text: Arbitrary text that may be written to a log.

    Returns:
        The text with sensitive substrings replaced by ``[REDACTED]``.
    """
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(REDACTED, text)
    text = _EMAIL.sub(REDACTED, text)
    text = _CARD.sub(_mask_card, text)
    return _PHONE.sub(_mask_phone, text)


def redact_personal_data(text: str) -> str:
    """Mask everything :func:`redact` does, plus SSNs, IBANs and card numbers of any checksum.

    Used on user text that the agent passes on after declining the personal data in it
    (``pii`` requests that also ask for products). Names and free-text details cannot be
    found by pattern; the guardrails forbid repeating them.

    Args:
        text: User text.

    Returns:
        The text with personal identifiers replaced by ``[REDACTED]``.
    """
    for pattern in (_IBAN, _SSN):  # before the card pattern, which would eat IBAN digits
        text = pattern.sub(REDACTED, text)
    text = _CARD.sub(REDACTED, redact(text))
    return _SHORT_PHONE.sub(REDACTED, text)


def redact_data(value: Any) -> Any:
    """Recursively redact the string leaves of JSON-like data; numbers are left untouched.

    Redacting structured data (instead of a serialised JSON string) can never corrupt the
    JSON syntax or rewrite numeric values.

    Args:
        value: A JSON-compatible value (dict, list, str, number, bool or None).

    Returns:
        A copy of ``value`` with every string passed through :func:`redact`.
    """
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, Mapping):
        return {key: redact_data(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [redact_data(item) for item in value]
    return value


def _to_json_data(record: Any) -> Any:
    """Convert arbitrary values (datetimes, paths …) to plain JSON data."""
    return json.loads(json.dumps(record, default=str, ensure_ascii=False))


def write_json(path: Path, payload: Mapping[str, Any]) -> None:
    """Write ``payload`` as a pretty-printed, redacted JSON document.

    Args:
        path: Destination file; parent directories are created.
        payload: A JSON-serialisable mapping; non-JSON values are stringified.
    """
    data = redact_data(_to_json_data(dict(payload)))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


class JsonlWriter:
    """Thread-safe, append-only JSON Lines writer that redacts every record."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def write(self, record: Mapping[str, Any]) -> None:
        """Append ``record`` as one redacted JSON line.

        Args:
            record: A JSON-serialisable mapping; non-JSON values are stringified.
        """
        line = json.dumps(redact_data(_to_json_data(dict(record))), ensure_ascii=False)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")


def configure_logging(level: str = "INFO") -> None:
    """Configure root logging once for CLI entry points."""
    logging.basicConfig(level=level, format=LOG_FORMAT)
