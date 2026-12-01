"""The hero component: the data it renders and the requests it sends back."""

from __future__ import annotations

import base64
import re
from pathlib import Path
from typing import Any

import pytest

from shopagent.app import hero, icons, styles
from shopagent.app.hero import (
    HERO_DIR,
    PICK_TITLE_CHARS,
    HeroRejected,
    HeroRequest,
    hero_data,
    request_from_event,
    short_title,
)
from shopagent.app.styles import contrast_ratio
from tests.fakes import make_agent_result


def test_short_title_cuts_at_the_first_separator() -> None:
    assert (
        short_title("Method Stainless Steel Cleaner + Polish, Apple Orchard, Cleans Fingerprints")
        == "Method Stainless Steel Cleaner + Polish"
    )
    assert (
        short_title("Magic Stainless Steel Cleaner Aerosol - 17 Ounce - Removes Fingerprints")
        == "Magic Stainless Steel Cleaner Aerosol"
    )


def test_short_title_cuts_long_titles_at_a_word() -> None:
    title = short_title("Alpha " + "Bravo " * 20)
    assert len(title) <= PICK_TITLE_CHARS
    assert not title.endswith(" ")
    assert title.split()[-1] == "Bravo"


def test_hero_data_has_the_top_picks_with_prices() -> None:
    data = hero_data(
        make_agent_result(), handled=1, live_search=True, runner_ready=True, speak=True, fresh=False
    )
    picks = data["picks"]
    assert 1 <= len(picks) <= 3
    assert picks[0]["rank"] == 1
    assert picks[0]["price"].startswith("$")
    assert re.fullmatch(r"\d\.\d", picks[0]["rating"])
    assert "detail" not in picks[0]
    assert "examples" not in data
    assert {pick["tint"] for pick in picks} <= {"mint", "lilac", "peach"}
    assert data["audio"] is None
    assert data["status"] == "live"
    assert data["status_label"] == "Live search on"
    assert data["turn_id"] == "run-test"
    assert data["handled"] == 1


def test_hero_data_when_the_assistant_is_offline() -> None:
    data = hero_data(
        None, handled=0, live_search=False, runner_ready=False, speak=True, fresh=False
    )
    assert data["status"] == "offline"
    assert data["status_label"] == "Assistant offline"
    assert data["disabled"] is True
    assert data["picks"] == []


def test_hero_data_when_the_turn_was_degraded() -> None:
    result = make_agent_result().model_copy(update={"degraded": True})
    data = hero_data(
        result, handled=2, live_search=True, runner_ready=True, speak=True, fresh=False
    )
    assert data["status"] == "catalog"
    assert data["status_label"] == "Catalog only"


def test_hero_data_without_live_search_is_catalog_only() -> None:
    data = hero_data(
        make_agent_result(),
        handled=1,
        live_search=False,
        runner_ready=True,
        speak=True,
        fresh=False,
    )
    assert (data["status"], data["status_label"]) == ("catalog", "Catalog only")


def test_hero_data_attaches_audio_only_to_a_fresh_spoken_turn(tmp_path: Path) -> None:
    wav = tmp_path / "answer.wav"
    wav.write_bytes(b"RIFF....WAVEfmt ")
    result = make_agent_result().model_copy(update={"audio_path": str(wav)})

    fresh = hero_data(
        result, handled=1, live_search=True, runner_ready=True, speak=True, fresh=True
    )
    assert fresh["audio"] is not None
    assert fresh["audio"]["mime"] == "audio/wav"
    assert base64.b64decode(fresh["audio"]["b64"]) == wav.read_bytes()

    for speak, is_fresh in ((True, False), (False, True)):
        data = hero_data(
            result, handled=1, live_search=True, runner_ready=True, speak=speak, fresh=is_fresh
        )
        assert data["audio"] is None


def test_hero_data_passes_an_error_notice_through() -> None:
    data = hero_data(
        None,
        handled=3,
        live_search=True,
        runner_ready=True,
        speak=True,
        fresh=False,
        error=hero.TURN_FAILED,
    )
    assert data["error"] == {"title": "No answer this time", "body": "Try again, or rephrase it."}


def test_hero_data_hints_where_to_add_a_key() -> None:
    assert hero.KEY_HINT == "Add your API key in the sidebar \u2192 Models \u2192 Configure"
    keyless = hero_data(
        None,
        handled=0,
        live_search=False,
        runner_ready=True,
        speak=True,
        fresh=False,
        has_credentials=False,
    )
    assert keyless["hint"] == hero.KEY_HINT
    keyed = hero_data(None, handled=0, live_search=True, runner_ready=True, speak=True, fresh=False)
    assert keyed["hint"] is None


def test_hero_shows_the_hint_under_the_status_pill() -> None:
    html, css, js = _asset("hero.html"), _asset("hero.css"), _asset("hero.js")
    status = re.search(r'<div class="status">(.*?)</canvas>', html, re.S)
    assert status is not None
    pill, hint = status.group(1).find('class="pill'), status.group(1).find('class="status-hint"')
    assert -1 < pill < hint  # inside the status block, after the pill
    assert re.search(r'<p class="status-hint"[^>]*hidden', html)
    assert ".status-hint" in css
    # In the one-column layout the pill sits on the left: the hint flows under it there.
    narrow = css[css.index("@container (max-width: 980px)") :]
    assert re.search(r"\.status-hint \{[^}]*position: static", narrow)
    # Narrower layouts put it over the butter-to-peach blob: readable on white and on the blob.
    color = re.search(r"\.status-hint \{[^}]*color: var\(--(\w+)\)", css)
    assert color is not None
    ink = {"ink": "#22262A", "muted": "#646A71"}[color.group(1)]
    for background in ("#FFFFFF", "#FFF0A6", "#F9CF52", "#F6A283"):
        assert contrast_ratio(ink, background) >= 4.5, background
    assert "this.q('.status-hint')" in js
    assert re.search(r"hint\.textContent = data\.hint \|\| ''", js)
    assert re.search(r"hint\.hidden = !data\.hint", js)


def test_request_from_event_reads_typed_text() -> None:
    assert request_from_event("ask", {"text": "  glass cleaner  "}) == HeroRequest(
        text="glass cleaner"
    )
    assert request_from_event("ask", {"text": "   "}) is None
    assert request_from_event("ask", {"text": "x" * 501}) is None


def test_request_from_event_reads_recorded_audio() -> None:
    b64 = base64.b64encode(b"RIFF1234").decode()
    assert request_from_event(
        "audio", {"b64": b64, "mime": "audio/wav", "source": "mic"}
    ) == HeroRequest(audio=b"RIFF1234", source="mic")
    assert request_from_event(
        "audio", {"b64": b64, "mime": "audio/mpeg", "source": "upload"}
    ) == HeroRequest(audio=b"RIFF1234", source="upload")


def test_request_from_event_rejects_bad_payloads() -> None:
    assert request_from_event("audio", {"b64": "!!not base64!!", "mime": "audio/wav"}) is None
    assert request_from_event("audio", {"b64": "AAAA", "mime": "text/html"}) is None
    assert request_from_event("audio", {"b64": "", "mime": "audio/wav"}) is None
    assert request_from_event("audio", None) is None
    assert request_from_event("ask", "glass cleaner") is None
    assert request_from_event("other", {"text": "hi"}) is None


SAMPLE_DATA = hero_data(
    None, handled=0, live_search=True, runner_ready=True, speak=True, fresh=False
)


def test_hero_assets_exist_and_write_text_safely() -> None:
    for name in ("hero.html", "hero.css", "hero.js", "mic-fallback.png"):
        assert (HERO_DIR / name).is_file(), name
    js = (HERO_DIR / "hero.js").read_text(encoding="utf-8")
    assert ".innerHTML" not in js  # untrusted text only ever goes through textContent
    assert "insertAdjacentHTML" not in js
    assert "/app/static/vendor/three.module.min.js" in js
    assert "cdn." not in js
    assert "prefers-reduced-motion" in js
    assert "getUserMedia" in js


def test_mount_hero_returns_the_triggered_request(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    def renderer(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"ask": {"text": "glass cleaner"}, "audio": None}

    monkeypatch.setattr(hero, "_renderer", lambda: renderer)

    assert hero.mount_hero(SAMPLE_DATA) == HeroRequest(text="glass cleaner")
    [call] = calls
    assert call["key"] == hero.HERO_KEY
    assert call["data"] == SAMPLE_DATA


def test_mount_hero_prefers_audio_and_ignores_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    b64 = base64.b64encode(b"RIFF").decode()
    results = iter([{"ask": None, "audio": {"b64": b64, "mime": "audio/wav"}}, {}])
    monkeypatch.setattr(hero, "_renderer", lambda: lambda **_: next(results))

    assert hero.mount_hero(SAMPLE_DATA) == HeroRequest(audio=b"RIFF", source="mic")
    assert hero.mount_hero(SAMPLE_DATA) is None


def test_hero_js_imports_static_modules_by_absolute_url() -> None:
    # Streamlit loads the component JS from a blob: URL, where "/app/static/..." does not
    # resolve; the 3D mic silently fell back to the PNG in the real app.
    js = (HERO_DIR / "hero.js").read_text(encoding="utf-8")
    assert "new URL(THREE_URL, window.location.origin)" in js
    assert "new URL(ROOM_URL, window.location.origin)" in js
    assert "new URL(ROUNDED_URL, window.location.origin)" in js


def test_mount_hero_reports_a_rejected_trigger(monkeypatch: pytest.MonkeyPatch) -> None:
    # A trigger Python rejects must still reach the hero, or it waits in "thinking" forever.
    empty_upload = {"b64": "", "mime": "audio/wav", "source": "upload"}
    monkeypatch.setattr(hero, "_renderer", lambda: lambda **_: {"ask": None, "audio": empty_upload})

    outcome = hero.mount_hero(SAMPLE_DATA)

    assert outcome == HeroRejected(
        {
            "title": "Recording can't be used",
            "body": "Upload a WAV, MP3 or M4A under 25 MB, or type.",
        }
    )


def test_hero_placeholder_text_meets_wcag_aa() -> None:
    css = (HERO_DIR / "hero.css").read_text(encoding="utf-8")
    match = re.search(r"\.field::placeholder \{ color: (#[0-9A-Fa-f]{6}); \}", css)
    assert match is not None
    assert contrast_ratio(match.group(1), "#FFFFFF") >= 4.5


def _asset(name: str) -> str:
    return (HERO_DIR / name).read_text(encoding="utf-8")


def test_hero_has_no_example_chips() -> None:
    for name in ("hero.html", "hero.js", "hero.css"):
        text = _asset(name)
        assert "Not sure where to start" not in text
        assert "chip" not in text, name


def test_hero_copy_is_the_v3_copy() -> None:
    html = _asset("hero.html")
    assert "Picks products and checks prices for you." in html
    assert "Your top picks" in html
    assert "<br>picks" not in html  # the title stays on one line


def test_hero_has_no_floating_spheres_but_keeps_the_pebble() -> None:
    html, css = _asset("hero.html"), _asset("hero.css")
    for name in ("lilac", "gold", "blush"):
        assert f"sphere {name}" not in html and f".sphere.{name}" not in css
    assert "sphere bean" in html


def test_hero_picks_is_a_section_with_an_empty_state() -> None:
    html, js = _asset("hero.html"), _asset("hero.js")
    assert "Top 3 from the catalog" in html
    assert "Ask for a product and your top 3 show up here." in html
    assert html.count('<li class="ghost">') == 3
    assert "var(--sa-i-cart)" in html
    assert "is-empty" in js
    assert ".picks-title').hidden" not in js  # the title stays visible before results


def test_hero_error_dialog_is_a_viewport_modal() -> None:
    html, css = _asset("hero.html"), _asset("hero.css")
    assert 'role="alertdialog"' in html and 'aria-modal="true"' in html
    assert ">Got it<" in html
    host = re.search(r":host \{[^}]*\}", css)
    # A container on :host would trap the position: fixed dialog inside the component.
    assert host is not None and "container-type" not in host.group(0)
    assert re.search(r"\.frame \{[^}]*container-type: inline-size", css)
    assert re.search(r"\.overlay \{[^}]*position: fixed", css)
    # Above Streamlit 1.67's header (999990) and sidebar (999991, mobile 999995), so both blur too.
    z_index = re.search(r"\.overlay \{[^}]*z-index: (\d+)", css)
    assert z_index is not None and int(z_index.group(1)) > 999995


def test_hero_js_has_every_dialog_message() -> None:
    js = _asset("hero.js")
    for title in (
        "Microphone blocked",
        "Didn't catch that",
        "Recording unreadable",
        "File too large",
        "Unsupported file",
        "Empty file",
    ):
        assert title in js
    assert "'Escape'" in js  # Esc closes the dialog


def test_hero_buttons_and_rank_dots_are_flat() -> None:
    html, css = _asset("hero.html"), _asset("hero.css")
    rule = re.search(r"\.flat-dark \{([^}]*)\}", css)
    assert rule is not None and "background: #2A2E33" in rule.group(1)
    assert "gradient" not in rule.group(1) and "inset" not in rule.group(1)
    assert ".flat-dark::after" not in css and "dark-acrylic" not in html + css
    assert html.count("flat-dark") == 2  # send and Got it
    for color in ("#1E8263", "#7B5BC6", "#C2502F"):
        assert re.search(rf"\.rk \{{ background: {color}; \}}", css), color
        assert contrast_ratio("#FFFFFF", color) >= 4.5


def test_hero_icons_are_known_and_tiles_are_flat() -> None:
    html, css, js = _asset("hero.html"), _asset("hero.css"), _asset("hero.js")
    used = set(re.findall(r"--sa-i-([a-z-]+)", html + css + js))
    assert used and used <= set(icons.SOLAR_NAMES)
    for tint, (background, icon) in styles.TILE_TINTS.items():
        assert f".t-{tint} {{ --bg: {background}; --dk: {icon}; }}" in css
    tile = re.search(r"\.tile \{([^}]*)\}", css)
    assert tile is not None and "gradient" not in tile.group(1) and "inset" not in tile.group(1)
    for name in ("hero.html", "hero.css", "hero.js"):
        assert "http" not in _asset(name), name


def test_hero_mic_is_the_lavender_night_model_and_does_not_turn() -> None:
    js = _asset("hero.js")
    assert "0x9C7FDB" in js and "0x31353C" in js  # lavender head, night handle
    assert "0x12C95F" in js and "0x1E9BFF" in js  # green recording light, sky speaking light
    assert "pointermove" not in js  # no pointer-follow rotation
    assert "rotation.y = state === 'thinking'" not in js  # no spin while thinking


def test_hero_mic_eases_in_and_out_of_recording_and_speaking() -> None:
    # Playback end and recording start must not snap the float or jerk the wing beat.
    js = _asset("hero.js")
    assert "this.activeEase" in js and "this.wingPhase" in js
    assert "Math.max(this.activeEase, hover)" in js
    assert "amp = active ? 1 : hover" not in js
    assert "Math.sin(t * (active ? 11 : 7))" not in js


def test_hero_has_the_thinking_and_status_models() -> None:
    js = _asset("hero.js")
    assert "buildMagnifier" in js
    assert "buildRobot" in js
    assert "status3d" in js
