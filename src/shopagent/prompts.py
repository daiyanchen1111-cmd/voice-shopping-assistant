"""Prompt library: the `prompts/` folder is the single source of truth for every prompt.

Prompts are plain Markdown files rendered with :class:`string.Template` (``$variable``),
so JSON examples inside prompts need no escaping. What is disclosed in `prompts/` is
exactly what the code sends to the model.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path
from string import Template
from typing import Any

_HEADING = re.compile(r"^##\s+(?P<title>.+?)\s*$", re.MULTILINE)


class PromptLibrary:
    """Loads, renders and slices prompt files from a directory."""

    def __init__(self, prompts_dir: Path) -> None:
        self.prompts_dir = prompts_dir

    def get(self, name: str) -> str:
        """Return the raw text of ``<prompts_dir>/<name>.md``.

        Raises:
            FileNotFoundError: If the prompt file does not exist.
        """
        path = self.prompts_dir / f"{name}.md"
        if not path.is_file():
            msg = f"Prompt file not found: {path}"
            raise FileNotFoundError(msg)
        # Keyed on mtime so edited prompts are picked up without restarting the app.
        return _read(path, path.stat().st_mtime_ns)

    def render(self, prompt: str, /, **variables: Any) -> str:
        """Render a prompt, substituting ``$variable`` placeholders.

        ``prompt`` is positional-only so any template variable name (even ``name``) is
        allowed. Unknown placeholders are left untouched so a missing variable is visible
        in logs instead of raising mid-conversation.
        """
        values = {key: str(value) for key, value in variables.items()}
        return Template(self.get(prompt)).safe_substitute(values).strip()

    def section(self, name: str, heading: str) -> str:
        """Return the text under the ``## heading`` of a prompt file.

        Raises:
            KeyError: If the heading does not exist in the file.
        """
        text = self.get(name)
        matches = list(_HEADING.finditer(text))
        for index, match in enumerate(matches):
            if match.group("title") == heading:
                end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
                return text[match.end() : end].strip()
        msg = f"Section '## {heading}' not found in prompt '{name}'"
        raise KeyError(msg)


@cache
def _read(path: Path, _mtime_ns: int) -> str:
    return path.read_text(encoding="utf-8")
