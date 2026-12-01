"""The app's icons: Solar "line duotone" SVGs vendored in ``ICON_DIR``.

Each icon is drawn as a CSS mask over ``currentColor``, so it takes the colour of the text
around it (the duotone half keeps its 50% opacity). ``icon_css`` inlines every SVG as a
percent-encoded data URI, so the page never fetches an icon and the stylesheet keeps no
``<`` that would make ``st.html``'s sanitiser drop it. ``styles.APP_CSS`` appends that CSS;
this module does not import ``styles``.

The SVGs are Solar Icons by 480 Design (CC BY 4.0, see ``ICON_DIR / "LICENSE.txt"``), with
the stroke width raised from 1.5 to 2.2 and the files renamed to the keys of ``SOLAR_NAMES``.
"""

from __future__ import annotations

import functools
from collections.abc import Mapping
from pathlib import Path
from typing import Final
from urllib.parse import quote

ICON_DIR: Final = Path(__file__).resolve().parent / "static" / "vendor" / "solar"

SOLAR_NAMES: Final[Mapping[str, str]] = {
    # input bar
    "upload": "upload-minimalistic",
    "speaker-on": "volume-loud",
    "speaker-off": "volume-cross",
    "send": "arrow-up",
    # error dialogs
    "mic-blocked": "microphone-off",
    "silent": "muted",
    "unreadable": "file-corrupted",
    "too-large": "maximize-square-minimalistic",
    "unsupported": "file-remove",
    "empty-file": "file",
    "too-long": "text-field",
    "no-answer": "danger-circle",
    # badges
    "search": "magnifer",
    "critic-ok": "verified-check",
    "critic-flag": "shield-warning",
    "live": "global",
    "live-off": "unlink",
    "cached": "bolt",
    "time": "clock-circle",
    "degraded": "cloud-cross",
    "template": "document",
    # cards
    "route": "routing-2",
    "user": "user-rounded",
    "sources": "library",
    "table": "clipboard-list",
    "document": "document-text",
    "price": "tag-price",
    "budget": "piggy-bank",
    "steps": "branching-paths-down",
    "expand": "alt-arrow-down",
    # sidebar
    "brand": "soundwave",
    "llm": "magic-stick-3",
    "embeddings": "atom",
    "speech": "microphone",
    "add": "add-circle",
    "refresh": "refresh",
    # v3.1: empty picks panel, history fold, model settings
    "cart": "cart-large-2",
    "history": "history",
    "settings": "settings",
}


@functools.cache
def icon_svg(name: str) -> str:
    """The SVG markup of icon ``name`` (one of ``SOLAR_NAMES``)."""
    return (ICON_DIR / f"{name}.svg").read_text(encoding="utf-8").strip()


def icon_css() -> str:
    """CSS for ``<i class="sa-ic sa-i-<name>">``: one data-URI variable and class per icon."""
    variables = "\n".join(
        f'  --sa-i-{name}: url("data:image/svg+xml,{quote(icon_svg(name), safe="")}");'
        for name in SOLAR_NAMES
    )
    classes = "\n".join(f".sa-i-{name} {{ --sa-i: var(--sa-i-{name}); }}" for name in SOLAR_NAMES)
    return (
        "/* ---------- icons (Solar line duotone, icons.py) ---------- */\n"
        f":root {{\n{variables}\n}}\n"
        ".sa-ic {\n"
        "  display: inline-block; width: 1em; height: 1em; background-color: currentColor;\n"
        "  -webkit-mask: var(--sa-i) center / contain no-repeat;\n"
        "  mask: var(--sa-i) center / contain no-repeat;\n"
        "}\n"
        f"{classes}\n"
    )


def icon_html(name: str) -> str:
    """A decorative ``<i>`` that draws icon ``name``; raises ``KeyError`` for an unknown name."""
    if name not in SOLAR_NAMES:
        raise KeyError(name)
    return f'<i class="sa-ic sa-i-{name}" aria-hidden="true"></i>'
