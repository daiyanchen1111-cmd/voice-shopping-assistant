"""The vendored Solar icons and the CSS that draws them."""

from __future__ import annotations

import re

import pytest

from shopagent.app import icons, styles


def test_every_icon_has_a_thickened_svg() -> None:
    assert len(icons.SOLAR_NAMES) == 39
    for name in icons.SOLAR_NAMES:
        svg = icons.icon_svg(name)
        assert svg.startswith("<svg") and 'viewBox="0 0 24 24"' in svg, name
        assert 'stroke-width="1.5"' not in svg and 'stroke-width="2.2"' in svg, name


def test_new_v31_icons_are_vendored() -> None:
    assert icons.SOLAR_NAMES["cart"] == "cart-large-2"
    assert icons.SOLAR_NAMES["history"] == "history"
    assert icons.SOLAR_NAMES["settings"] == "settings"


def test_icon_svgs_are_inert() -> None:
    for name in icons.SOLAR_NAMES:
        svg = icons.icon_svg(name).lower()
        assert "<script" not in svg and "href" not in svg, name
        assert re.search(r"\son\w+=", svg) is None, name
        assert re.findall(r"https?://[^\"']+", svg) == ["http://www.w3.org/2000/svg"], name


def test_icon_license_names_the_author() -> None:
    text = (icons.ICON_DIR / "LICENSE.txt").read_text(encoding="utf-8")
    assert "480 Design" in text and "CC BY 4.0" in text


def test_icon_css_defines_every_icon_and_survives_the_sanitiser() -> None:
    css = icons.icon_css()
    assert re.search(r"<[/\w]", css) is None and "]>" not in css and "-->" not in css
    for name in icons.SOLAR_NAMES:
        assert f'--sa-i-{name}: url("data:image/svg+xml,' in css
        assert f".sa-i-{name} {{ --sa-i: var(--sa-i-{name}); }}" in css
    assert css in styles.APP_CSS


def test_icon_html_names_a_known_icon() -> None:
    assert icons.icon_html("search") == '<i class="sa-ic sa-i-search" aria-hidden="true"></i>'
    with pytest.raises(KeyError):
        icons.icon_html("nope")


def test_tile_tints_are_readable() -> None:
    assert len(styles.TILE_TINTS) == 7
    for tint, (background, icon) in styles.TILE_TINTS.items():
        assert styles.contrast_ratio(icon, background) >= 3.0, tint
