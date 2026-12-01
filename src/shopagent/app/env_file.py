"""Rewrite a few lines of the local ``.env`` file, keeping everything else as it was.

Used when "Remember on this computer" is ticked in the "Model API" dialog. Existing
``NAME=value`` lines are edited in place (an inline ``# comment`` is kept), missing names
are appended, and the file is replaced atomically with owner-only permissions. Values are
checked before anything is read or written, so a rejected value leaves the disk untouched.
"""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Final

UNSAFE_VALUE: Final = re.compile(r"[\s#'\"\\\\]")
"""Characters a value may not contain: they would need quoting or start a new line."""
PRIVATE_MODE: Final = 0o600


def update_env_file(
    path: Path, updates: Mapping[str, str], *, template: Path | None = None
) -> None:
    """Set ``updates`` in the env file at ``path``.

    Args:
        path: The ``.env`` file to edit.
        updates: Variable name → value.
        template: File copied first when ``path`` does not exist (``.env.example``).

    Raises:
        ValueError: A value contains whitespace, a quote, ``#`` or a backslash; nothing is
            written and the message never contains the value.
        OSError: The file could not be read or replaced (``path`` is left as it was).
    """
    for name, value in updates.items():
        if UNSAFE_VALUE.search(value):
            msg = f"The value for {name} cannot contain spaces, quotes, '#' or backslashes."
            raise ValueError(msg)
    if path.exists():
        text = _read(path)
    elif template is not None and template.exists():
        text = _read(template)
    else:
        text = ""
    _write_private(path, _rewrite(text, updates))


def _read(path: Path) -> str:
    return path.read_bytes().decode("utf-8")  # bytes: keep the line endings as they are


def _rewrite(text: str, updates: Mapping[str, str]) -> str:
    """Edit the existing ``NAME=`` lines of ``text`` and append the missing names."""
    patterns = {name: _line_pattern(name) for name in updates}
    missing = dict(updates)
    lines = text.split("\n")
    for index, line in enumerate(lines):
        body = line.removesuffix("\r")
        for name, pattern in patterns.items():
            if match := pattern.fullmatch(body):
                old = match["value"]
                space = old[: len(old) - len(old.lstrip())] if old.strip() else ""  # `NAME = v`
                tail = match["tail"] or ""
                lines[index] = f"{match['head']}{space}{updates[name]}{tail}{line[len(body) :]}"
                missing.pop(name, None)
                break
    result = "\n".join(lines)
    if missing:
        if result and not result.endswith("\n"):
            result += "\n"
        result += "".join(f"{name}={value}\n" for name, value in missing.items())
    return result


def _line_pattern(name: str) -> re.Pattern[str]:
    """``NAME=value`` with an optional inline comment (whitespace, then ``#``)."""
    return re.compile(rf"(?P<head>\s*{re.escape(name)}\s*=)(?P<value>.*?)(?P<tail>\s+#.*)?")


def _write_private(path: Path, text: str) -> None:
    """Write ``text`` to a temporary file next to ``path`` (mode 600), then replace ``path``."""
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as file:
            file.write(text)
        tmp.chmod(PRIVATE_MODE)
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
