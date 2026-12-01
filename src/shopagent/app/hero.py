"""The hero: the 3D winged microphone at the top of the Assistant tab.

The hero is a ``st.components.v2`` component (``static/hero/``). It records speech, takes
typed text and uploads, lists the top picks of the latest answer and plays the spoken
answer. This module holds its Python side:

- ``hero_data`` builds the JSON the component renders (``HeroData``);
- ``request_from_event`` validates what the component sends back (``HeroRequest``);
- ``mount_hero`` mounts the component and returns this run's request, if any.

The component never receives HTML: every string is written with ``textContent`` in the
browser, so agent, user and web text cannot inject markup.
"""

from __future__ import annotations

import base64
import binascii
import functools
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal, TypedDict

import streamlit as st
from streamlit.runtime import Runtime

from shopagent.app import view_models as vm
from shopagent.schemas import AgentResult

HERO_DIR: Final = Path(__file__).resolve().parent / "static" / "hero"
HERO_KEY: Final = "hero"
HERO_COMPONENT: Final = "shopagent.hero"
HERO_TRIGGERS: Final = ("ask", "audio")

HeroStatus = Literal["live", "catalog", "offline"]
RequestSource = Literal["text", "mic", "upload"]
Tint = Literal["mint", "lilac", "peach"]

MAX_TEXT_CHARS: Final = 500
MAX_AUDIO_BYTES: Final = 25 * 1024 * 1024
ALLOWED_AUDIO_MIME: Final = frozenset(
    {"audio/wav", "audio/x-wav", "audio/wave", "audio/mpeg", "audio/mp4", "audio/x-m4a"}
)
PICK_TITLE_CHARS: Final = 42
PICK_LIMIT: Final = 3
TINTS: Final[tuple[Tint, ...]] = ("mint", "lilac", "peach")
AUDIO_MIME_TYPES: Final[Mapping[str, str]] = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aif": "audio/aiff",
    ".aiff": "audio/aiff",
    ".ogg": "audio/ogg",
}
DEFAULT_AUDIO_MIME: Final = "audio/wav"
STATUS_LABELS: Final[Mapping[HeroStatus, str]] = {
    "live": "Live search on",
    "catalog": "Catalog only",
    "offline": "Assistant offline",
}
KEY_HINT: Final = "Add your API key in the sidebar → Models → Configure"
"""Shown under the status pill while no LLM key is configured."""
_TITLE_SEPARATORS: Final = re.compile(r",|\s[-–—|]\s|\s\(")


class HeroNotice(TypedDict):
    """An error the hero shows: a short title and one sentence on what to do."""

    title: str
    body: str


class HeroPick(TypedDict):
    """One of the top picks listed beside the microphone; ``rating`` is like ``"4.6"``."""

    rank: int
    title: str
    rating: str
    price: str
    tint: Tint


class HeroAudio(TypedDict):
    """The spoken answer, sent once so the hero can play it."""

    b64: str
    mime: str


class HeroData(TypedDict):
    """Everything the hero component renders.

    ``handled`` counts the requests the server has finished; the component leaves its
    "thinking" state once it exceeds the count it saw when it sent its request. ``hint`` is
    the line under the status pill (``KEY_HINT`` while no key is configured).
    """

    handled: int
    turn_id: str | None
    picks: list[HeroPick]
    status: HeroStatus
    status_label: str
    hint: str | None
    disabled: bool
    speak: bool
    audio: HeroAudio | None
    error: HeroNotice | None


@dataclass(frozen=True)
class HeroRejected:
    """A trigger the server refused; the hero shows ``notice`` and leaves "thinking"."""

    notice: HeroNotice


REJECTED_NOTICES: Final[Mapping[str, HeroNotice]] = {
    "ask": {"title": "Request too long", "body": "Try a shorter one."},
    "audio": {
        "title": "Recording can't be used",
        "body": "Upload a WAV, MP3 or M4A under 25 MB, or type.",
    },
}
TURN_FAILED: Final[HeroNotice] = {
    "title": "No answer this time",
    "body": "Try again, or rephrase it.",
}


@dataclass(frozen=True)
class HeroRequest:
    """A request the hero sent: typed text, or recorded / uploaded audio."""

    text: str | None = None
    audio: bytes | None = None
    source: RequestSource = "text"


def short_title(title: str, limit: int = PICK_TITLE_CHARS) -> str:
    """A product title short enough for the picks list.

    Cuts at the first separator (comma, spaced dash or bar, opening parenthesis), then at a
    word boundary so the result fits in ``limit`` characters.
    """
    head = _TITLE_SEPARATORS.split(" ".join(title.split()), maxsplit=1)[0].strip()
    if len(head) <= limit:
        return head
    words: list[str] = []
    for word in head.split():
        if len(" ".join([*words, word])) > limit:
            break
        words.append(word)
    return " ".join(words) or head[:limit]


def _picks(result: AgentResult | None) -> list[HeroPick]:
    if result is None:
        return []
    return [
        HeroPick(
            rank=row.rank,
            title=short_title(row.product),
            rating=f"{row.rating:.1f}",
            price=vm.format_price(row.price),
            tint=TINTS[index % len(TINTS)],
        )
        for index, row in enumerate(result.table[:PICK_LIMIT])
    ]


def _audio(result: AgentResult | None) -> HeroAudio | None:
    if result is None or not result.audio_path:
        return None
    path = Path(result.audio_path)
    if not path.is_file():
        return None
    mime = AUDIO_MIME_TYPES.get(path.suffix.lower(), DEFAULT_AUDIO_MIME)
    return HeroAudio(b64=base64.b64encode(path.read_bytes()).decode("ascii"), mime=mime)


def _status(
    result: AgentResult | None, *, live_search: bool, runner_ready: bool
) -> tuple[HeroStatus, str]:
    if not runner_ready:
        return "offline", STATUS_LABELS["offline"]
    if result is not None and result.degraded:
        return "catalog", STATUS_LABELS["catalog"]
    status: HeroStatus = "live" if live_search else "catalog"
    return status, STATUS_LABELS[status]


def hero_data(
    result: AgentResult | None,
    *,
    handled: int,
    live_search: bool,
    runner_ready: bool,
    speak: bool,
    fresh: bool,
    error: HeroNotice | None = None,
    has_credentials: bool = True,
) -> HeroData:
    """Build the data the hero renders for this run.

    Args:
        result: The latest turn of the conversation, if any.
        handled: How many requests the server has finished in this session.
        live_search: Whether ``web.search`` has a live provider.
        runner_ready: Whether the agent runner started.
        speak: Whether spoken answers are on.
        fresh: Whether ``result`` was produced in this run (its audio is played once).
        error: A notice to show when the last request failed or was refused.
        has_credentials: Whether an LLM key is configured; without one the hero points to
            the sidebar's Configure button.

    Returns:
        JSON-serialisable component data.
    """
    status, label = _status(result, live_search=live_search, runner_ready=runner_ready)
    return HeroData(
        handled=handled,
        turn_id=result.run_id if result is not None else None,
        picks=_picks(result),
        status=status,
        status_label=label,
        hint=None if has_credentials else KEY_HINT,
        disabled=not runner_ready,
        speak=speak,
        audio=_audio(result) if fresh and speak else None,
        error=error,
    )


def _text_request(value: Mapping[str, object]) -> HeroRequest | None:
    text = value.get("text")
    if not isinstance(text, str):
        return None
    text = " ".join(text.split())
    if not text or len(text) > MAX_TEXT_CHARS:
        return None
    return HeroRequest(text=text)


def _audio_request(value: Mapping[str, object]) -> HeroRequest | None:
    encoded, mime, source = value.get("b64"), value.get("mime"), value.get("source", "mic")
    if not isinstance(encoded, str) or not encoded or mime not in ALLOWED_AUDIO_MIME:
        return None
    if len(encoded) > MAX_AUDIO_BYTES * 4 // 3 + 4:
        return None
    try:
        audio = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        return None
    if not audio or len(audio) > MAX_AUDIO_BYTES:
        return None
    return HeroRequest(audio=audio, source="upload" if source == "upload" else "mic")


def request_from_event(name: str, value: object) -> HeroRequest | None:
    """Validate a hero trigger and turn it into a request.

    Args:
        name: The trigger name: ``ask`` (typed text) or ``audio`` (recording / upload).
        value: The trigger payload: ``{"text": str}`` or ``{"b64", "mime", "source"}``.

    Returns:
        The request, or ``None`` when the payload is missing, empty, too large or malformed.
    """
    if not isinstance(value, Mapping):
        return None
    if name == "ask":
        return _text_request(value)
    if name == "audio":
        return _audio_request(value)
    return None


# --------------------------------------------------------------------------- mounting

_RENDERERS: dict[int, Callable[..., Any]] = {}


@functools.cache
def _assets() -> tuple[str, str, str]:
    """The component's HTML, CSS and JavaScript (read once per process)."""
    return tuple(  # type: ignore[return-value]
        (HERO_DIR / name).read_text(encoding="utf-8")
        for name in ("hero.html", "hero.css", "hero.js")
    )


def _renderer() -> Callable[..., Any]:
    """The mount command, registered once per Streamlit runtime (AppTest starts several)."""
    runtime = id(Runtime.instance()) if Runtime.exists() else 0
    if runtime not in _RENDERERS:
        html, css, js = _assets()
        _RENDERERS[runtime] = st.components.v2.component(
            HERO_COMPONENT, html=html, css=css, js=js, isolate_styles=True
        )
    return _RENDERERS[runtime]


def _ignore() -> None:
    """Trigger callback: the value is read from the mount result instead."""


def mount_hero(data: HeroData) -> HeroRequest | HeroRejected | None:
    """Mount the hero and return what it sent in this run, if anything.

    Args:
        data: What the hero renders (``hero_data``).

    Returns:
        The validated request from an ``ask`` or ``audio`` trigger; ``HeroRejected`` when a
        trigger failed validation (the caller must count it as handled so the hero stops
        waiting); ``None`` when nothing was sent.
    """
    result = _renderer()(
        key=HERO_KEY,
        data=data,
        default={"speak": data["speak"]},
        on_ask_change=_ignore,
        on_audio_change=_ignore,
        on_speak_change=_ignore,
        width="stretch",
        height="content",
    )
    for name in HERO_TRIGGERS:
        value = result.get(name) if result else None
        if value is None:
            continue
        request = request_from_event(name, value)
        return request if request is not None else HeroRejected(REJECTED_NOTICES[name])
    return None


def spoken_answers_on(default: bool = True) -> bool:
    """Whether the hero's speaker toggle is on (its component state), else ``default``."""
    state = st.session_state.get(HERO_KEY)
    value = state.get("speak") if isinstance(state, Mapping) else None
    return value if isinstance(value, bool) else default
