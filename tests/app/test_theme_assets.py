"""The clay theme: palette contrast, vendored static assets and the Streamlit config."""

from __future__ import annotations

import re
import tomllib

from shopagent.app import styles
from shopagent.config import PROJECT_ROOT

WCAG_AA = 4.5


def test_palette_text_meets_wcag_aa() -> None:
    palette = styles.PALETTE
    assert styles.contrast_ratio(palette["ink"], palette["page"]) >= WCAG_AA
    assert styles.contrast_ratio(palette["muted"], palette["panel"]) >= WCAG_AA
    assert styles.contrast_ratio("#FFFFFF", palette["night"]) >= WCAG_AA
    assert styles.contrast_ratio(palette["ink"], palette["butter"]) >= WCAG_AA  # headline on blob


def test_contrast_ratio_matches_the_wcag_formula() -> None:
    assert styles.contrast_ratio("#000000", "#FFFFFF") == 21.0
    assert styles.contrast_ratio("#777777", "#777777") == 1.0


def test_static_assets_are_vendored() -> None:
    for rel in (
        "fonts/Outfit-Variable.ttf",
        "fonts/OFL.txt",
        "vendor/three.module.min.js",
        "vendor/RoomEnvironment.js",
        "vendor/RoundedBoxGeometry.js",
        "vendor/LICENSE-three.txt",
    ):
        assert (styles.STATIC_DIR / rel).is_file(), rel
    room = (styles.STATIC_DIR / "vendor/RoomEnvironment.js").read_text(encoding="utf-8")
    assert "from 'three'" not in room
    assert "./three.module.min.js" in room
    rounded = (styles.STATIC_DIR / "vendor/RoundedBoxGeometry.js").read_text(encoding="utf-8")
    assert "from 'three'" not in rounded
    assert "./three.module.min.js" in rounded


def test_config_serves_static_files_and_outfit() -> None:
    config = tomllib.loads((PROJECT_ROOT / ".streamlit/config.toml").read_text(encoding="utf-8"))
    assert config["server"]["enableStaticServing"] is True
    faces = config["theme"]["fontFaces"]
    assert faces[0]["family"] == "Outfit"
    assert (styles.STATIC_DIR / faces[0]["url"].removeprefix("app/static/")).is_file()
    assert config["theme"]["backgroundColor"] == styles.PALETTE["page"]


def test_page_is_only_served_to_this_computer() -> None:
    config = tomllib.loads((PROJECT_ROOT / ".streamlit/config.toml").read_text(encoding="utf-8"))
    assert config["server"]["address"] == "127.0.0.1"


def test_env_file_is_never_committed() -> None:
    lines = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".env" in lines
    assert "!.env.example" in lines


def test_configure_button_is_a_text_button_with_the_settings_icon() -> None:
    css = styles.APP_CSS
    assert re.search(r"\.st-key-sb_models \.st-key-configure_model \{[^}]*position: absolute", css)
    rules = re.findall(r"\.st-key-configure_model button p::before \{([^}]*)\}", css)
    assert any("mask-image: var(--sa-i-settings)" in rule for rule in rules)
    assert re.search(r"\.sa-sb-cfg \{[^}]*padding-right", css)  # room for the button


def test_model_dialog_is_styled_like_the_clay_cards() -> None:
    css = styles.APP_CSS
    for selector in (
        '.st-key-model_dialog [data-testid="stTextInputRootElement"]',
        ".sa-dlg-note {",
        ".st-key-model_dialog_reset button {",
    ):
        assert selector in css, selector
    rules = re.findall(r"\.st-key-model_dialog_apply button \{([^}]*)\}", css)
    assert any("background: #2A2E33" in rule for rule in rules)  # flat dark, like the hero's
    assert not any("gradient" in rule or "inset" in rule for rule in rules)
    note = re.search(r"\.sa-dlg-note \{([^}]*)\}", css)
    assert note is not None and "background: #EEF7F2" in note.group(1)
    assert styles.contrast_ratio("#24563F", "#EEF7F2") >= WCAG_AA


def test_model_dialog_hides_the_press_enter_hint() -> None:
    # Streamlit's "Press Enter to apply" under a text field reads as "Enter applies the
    # dialog"; only Apply does. Hidden in the dialog only.
    css = styles.APP_CSS
    rules = re.findall(r'([^{}]*)\[data-testid="InputInstructions"\] \{([^}]*)\}', css)
    assert rules, "no rule for InputInstructions"
    for selector, body in rules:
        assert selector.strip() == ".st-key-model_dialog", selector
        assert "display: none" in body


def test_css_respects_reduced_motion_and_keeps_stale_elements_opaque() -> None:
    assert "prefers-reduced-motion" in styles.APP_CSS
    assert '[data-stale="true"]' in styles.APP_CSS


def test_css_body_survives_the_st_html_sanitiser() -> None:
    # st.html runs DOMPurify, which drops a <style> whose text contains "<" + a letter or "/"
    # (or "]>" / "-->"). A literal "<number>" (an @property syntax) once removed the whole
    # stylesheet; child combinators are fine with spaces around ">".
    body = styles.APP_CSS.strip().removeprefix("<style>").removesuffix("</style>")
    assert re.search(r"<[/\w]", body) is None
    assert "]>" not in body
    assert "-->" not in body


def test_rank_dots_are_flat_and_readable() -> None:
    for tint, color in styles.RANK_COLORS.items():
        assert f".sa-rank--{tint} {{ background: {color}; }}" in styles.APP_CSS
        assert styles.contrast_ratio("#FFFFFF", color) >= WCAG_AA


def test_new_conversation_button_is_flat() -> None:
    rule = re.search(r"\.st-key-new_conversation button \{([^}]*)\}", styles.APP_CSS)
    assert rule is not None and "background: #2A2E33" in rule.group(1)
    assert "gradient" not in rule.group(1) and "inset" not in rule.group(1)


def test_sidebar_chips_are_readable() -> None:
    for tone, (background, color) in styles.CHIP_TONES.items():
        assert f".sa-chip--{tone} {{ background: {background}; color: {color}; }}" in styles.APP_CSS
        assert styles.contrast_ratio(color, background) >= WCAG_AA
