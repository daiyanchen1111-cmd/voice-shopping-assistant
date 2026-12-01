"""The clay stylesheet layered on the Streamlit theme in ``.streamlit/config.toml``.

The theme sets the palette, the Outfit typeface and the radii. This module styles what the
theme cannot reach: the white page panel, the pill tabs, the clay cards emitted by
``cards`` (``sa-`` classes) and the keyed containers (``st-key-<key>`` classes). Streamlit's
own widgets are reached through ``data-testid`` / ARIA selectors only (stable test hooks,
re-checked by eye after a Streamlit upgrade), never through generated class names. The icon
classes (``sa-ic``, ``sa-i-<name>``) come from ``icons.icon_css()`` at the end of the sheet.

Static assets (font, three.js, the hero component) live in ``STATIC_DIR`` and are served
by Streamlit at ``app/static/`` (``server.enableStaticServing``).
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Final

import streamlit as st

from shopagent.app import icons

STATIC_DIR: Final = Path(__file__).resolve().parent / "static"

PALETTE: Final[Mapping[str, str]] = {
    "page": "#E9EBEE",
    "panel": "#FFFFFF",
    "panel_end": "#F5F6F7",
    "ink": "#22262A",
    "muted": "#646A71",
    "butter": "#F9CF52",
    "butter_light": "#FFF0A6",
    "peach": "#F6A283",
    "coral": "#EE7458",
    "lilac": "#CDB8F2",
    "night": "#2A2E33",
    "night_hover": "#3A3F46",
    "sand": "#E7E1D6",
}

# Flat icon tiles: tint -> (light background, icon colour).
TILE_TINTS: Final[Mapping[str, tuple[str, str]]] = {
    "peach": ("#FDE8DF", "#C2502F"),
    "lilac": ("#EEE8FB", "#6F52C2"),
    "mint": ("#DDF3EA", "#1E8263"),
    "sky": ("#E2F0FC", "#2D6FB8"),
    "butter": ("#FDF1CC", "#A86410"),
    "coral": ("#FDE4DE", "#C23A2E"),
    "sand": ("#F2ECE1", "#6E6250"),
}

# Sidebar status chips: tone (``view_models.Tone``) -> (background, text), AA at 12.5 px.
CHIP_TONES: Final[Mapping[str, tuple[str, str]]] = {
    "neutral": ("#F2ECE1", "#6E6250"),
    "info": ("#E2F0FC", "#245F99"),
    "success": ("#E1F5EA", "#1F7A50"),
    "warning": ("#FDF1CC", "#8F5A0C"),
    "danger": ("#FDE4DE", "#B3261E"),
}

CARD_GAP_PX: Final = 20  # between the answer cards, across (st.columns) and down (CSS)

# Flat rank dots (the hero's picks and the comparison table): rank 1, 2, 3, white numbers.
RANK_COLORS: Final[Mapping[str, str]] = {"mint": "#1E8263", "lilac": "#7B5BC6", "peach": "#C2502F"}

_SRGB_THRESHOLD: Final = 0.04045
_HEX_DIGITS: Final = 6


def _luminance(hex_color: str) -> float:
    """WCAG 2.x relative luminance of a ``#RRGGBB`` colour."""
    digits = hex_color.lstrip("#")
    if len(digits) != _HEX_DIGITS:
        msg = f"expected #RRGGBB, got {hex_color!r}"
        raise ValueError(msg)
    channels = [int(digits[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= _SRGB_THRESHOLD else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast_ratio(foreground: str, background: str) -> float:
    """WCAG contrast ratio of two ``#RRGGBB`` colours, rounded to two decimals."""
    light, dark = sorted((_luminance(foreground), _luminance(background)), reverse=True)
    return round((light + 0.05) / (dark + 0.05), 2)


_P = PALETTE
# Generated rules are spliced in as values, so their braces stay literal.
_ICON_CSS: Final = icons.icon_css()
_TILE_CSS: Final = "\n".join(
    f".sa-t-{tint} {{ --bg: {background}; --dk: {icon}; }}"
    for tint, (background, icon) in TILE_TINTS.items()
)
_RANK_CSS: Final = "\n".join(
    f".sa-rank--{tint} {{ background: {color}; }}" for tint, color in RANK_COLORS.items()
)
_CHIP_CSS: Final = "\n".join(
    f".sa-chip--{tone} {{ background: {background}; color: {color}; }}"
    for tone, (background, color) in CHIP_TONES.items()
)

APP_CSS: Final = f"""
<style>
/* ---------- page panel ---------- */
[data-testid="stAppViewContainer"] {{ background: {_P["page"]}; }}
[data-testid="stMainBlockContainer"] {{
  max-width: 1400px;
  margin: 28px auto 40px;
  padding: 28px 40px 48px;
  border-radius: 56px;
  background: linear-gradient(180deg, {_P["panel"]}, {_P["panel_end"]});
  box-shadow: 0 50px 90px rgba(34, 38, 42, .10), 0 8px 24px rgba(34, 38, 42, .05);
}}
[data-testid="stHeader"] {{ background: transparent; }}

/* ---------- pill tabs (Streamlit 1.67: role="tablist" / data-testid="stTab") ---------- */
[data-testid="stTabs"] [role="tablist"] {{
  gap: 6px;
  padding: 6px;
  width: fit-content;
  margin-left: auto;
  border-radius: 999px;
  background: #EDEEF0;
  box-shadow: inset 5px 5px 12px rgba(34, 38, 42, .10), inset -5px -5px 12px #FFFFFF;
}}
[data-testid="stTabs"] [role="tablist"]::after,
[data-testid="stTab"]::before,
[data-testid="stTab"]::after,
[data-testid="stTab"] > div:not(:has(p)) {{ display: none; }}
[data-testid="stTab"] {{
  height: auto;
  padding: 10px 22px;
  border-radius: 999px;
  color: {_P["muted"]};
  background: transparent;
}}
[data-testid="stTab"][aria-selected="true"] {{
  background: {_P["night"]};
  color: #FFFFFF;
}}
[data-testid="stTab"] p {{ font-size: 16px; }}

/* ---------- clay cards (sa- classes come from cards.py) ---------- */
.sa-card {{
  position: relative;
  border-radius: 30px;
  padding: 24px 26px;
  background: #FFFFFF;
  color: {_P["ink"]};
  box-shadow: 0 22px 46px rgba(34, 38, 42, .07), 0 2px 6px rgba(34, 38, 42, .04);
  min-width: 0;
}}
.sa-card--night {{ background: {_P["night"]}; color: #F4F4F5; }}
.sa-card--sand {{ background: {_P["sand"]}; }}
.sa-label {{ display: flex; align-items: center; gap: 8px; font-size: 14px; color: {_P["muted"]}; }}
.sa-label--tile {{ gap: 10px; margin-bottom: 14px; font-size: 15px; font-weight: 500; }}
.sa-card--night .sa-label {{ color: #B9BDC3; }}
.sa-ell {{ min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }}
.sa-empty {{ margin: 12px 0 0; color: {_P["muted"]}; }}
.sa-label--tile + .sa-empty {{ margin-top: 0; }}

/* Flat icon tiles: a pastel square (or circle) with the icon in the tint's deep colour. */
.sa-tile {{
  --sa-tile-size: 30px;
  flex: none; display: inline-grid; place-items: center;
  width: var(--sa-tile-size); height: var(--sa-tile-size); border-radius: 10px;
  background: var(--bg); color: var(--dk);
}}
.sa-tile .sa-ic {{ font-size: calc(var(--sa-tile-size) * .6); }}
.sa-tile--round {{ border-radius: 50%; }}
{_TILE_CSS}

/* ---------- status pills above the answer ---------- */
.sa-pills {{ display: flex; flex-wrap: wrap; gap: 12px; padding: 4px 0 6px; }}
.sa-pill {{
  height: 46px; display: inline-flex; align-items: center; gap: 10px;
  padding: 0 18px 0 7px; border-radius: 23px; white-space: nowrap;
  font-size: 16px; font-weight: 500; color: {_P["ink"]}; background: #F3F4F6;
  box-shadow: 7px 9px 18px rgba(34, 38, 42, .08), -6px -6px 14px #FFFFFF, inset 0 1px 0 #FFFFFF;
}}
.sa-pill .sa-tile {{ --sa-tile-size: 34px; }}

/* ---------- answer grid: cards in a row share their top and bottom edges ----------
   Streamlit 1.67 nests stColumn > stVerticalBlock > stLayoutWrapper > keyed stVerticalBlock
   > stElementContainer > stHtml > .sa-card; every level stretches. Columns get their
   CARD_GAP_PX gap from st.columns(gap=...), the rows inside a column get it here. */
.st-key-answer_grid [data-testid="stHorizontalBlock"] {{ align-items: stretch; }}
.st-key-answer_grid [data-testid="stColumn"] > [data-testid="stVerticalBlock"] {{
  height: 100%; gap: {CARD_GAP_PX}px;
}}
.st-key-answer_grid [data-testid="stLayoutWrapper"]:has(> [data-testid="stHorizontalBlock"]),
.st-key-answer_grid [data-testid="stLayoutWrapper"]:has(> .st-key-heard_card),
.st-key-answer_grid [data-testid="stLayoutWrapper"]:has(> .st-key-sources_card),
.st-key-answer_grid [data-testid="stLayoutWrapper"]:has(> .st-key-trace_card) {{ flex: 1 1 auto; }}
.st-key-heard_card, .st-key-sources_card, .st-key-trace_card {{ height: 100%; }}
.st-key-heard_card [data-testid="stElementContainer"],
.st-key-sources_card [data-testid="stElementContainer"],
.st-key-trace_card [data-testid="stElementContainer"] {{ flex: 1 1 auto; }}
.st-key-heard_card [data-testid="stHtml"],
.st-key-sources_card [data-testid="stHtml"],
.st-key-trace_card [data-testid="stHtml"] {{ height: 100%; }}
.st-key-heard_card .sa-card, .st-key-sources_card .sa-card, .st-key-trace_card .sa-card {{
  height: 100%; box-sizing: border-box; display: flex; flex-direction: column;
}}

/* Keyed Streamlit container that holds a card around a native widget (the audio player). */
.st-key-said_card {{
  border-radius: 30px;
  padding: 24px 26px 18px;
  background: #FFFFFF;
  box-shadow: 0 22px 46px rgba(34, 38, 42, .07), 0 2px 6px rgba(34, 38, 42, .04);
}}

/* ---------- answer cards ---------- */
.sa-said .sa-quote {{
  margin: 0 0 18px; max-width: 60ch;
  font-size: 22px; line-height: 1.45; font-weight: 500; letter-spacing: -.005em;
}}
.sa-wave {{ display: flex; align-items: center; gap: 4px; height: 44px; }}
.sa-wave i {{
  flex: 1; border-radius: 4px; height: 30%; transform: scaleY(.45);
  background: linear-gradient(180deg, {_P["butter"]}, {_P["coral"]}); opacity: .35;
}}
.sa-wave.is-playing i {{
  opacity: 1;
  animation: sa-eq 0.55s ease-in-out var(--sa-beats, 2) alternate;
}}
@keyframes sa-eq {{ 0% {{ transform: scaleY(.35); }} 100% {{ transform: scaleY(1); }} }}
.sa-heard-text {{ margin: 0 0 12px; font-size: 18px; line-height: 1.45; font-weight: 500; }}
.sa-heard-src {{ margin: 0 0 10px; font-size: 13px; color: {_P["muted"]}; }}
/* Lists carry two classes: st.html's own "ul" rule (0,1,1) would indent them otherwise. */
.sa-heard .sa-segments {{ list-style: none; margin: 0; padding: 0; display: grid; gap: 6px; }}
.sa-segment {{
  display: grid; grid-template-columns: 132px minmax(0, 1fr); gap: 10px;
  font-size: 13.5px; color: {_P["muted"]};
}}
.sa-time {{ font-variant-numeric: tabular-nums; white-space: nowrap; }}
.sa-seg-text {{ color: {_P["ink"]}; }}
.sa-srcs .sa-sources {{ list-style: none; margin: 0; padding: 0; display: grid; gap: 4px; }}
.sa-source {{
  display: flex; align-items: center; gap: 10px; min-width: 0; height: 36px; font-size: 14.5px;
}}
.sa-num {{
  flex: none; width: 26px; height: 26px; border-radius: 9px; display: grid; place-items: center;
  font-size: 12.5px; font-weight: 600; background: #F1EDFB; color: #5E43B8;
}}
.sa-num--web {{ background: #E3F2FD; color: #2D6FB8; }}
.sa-source-title {{ flex: 1 1 auto; }}
.sa-source-id {{
  flex: none; max-width: 45%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  font-size: 12.5px; color: {_P["muted"]};
}}
a.sa-source-id {{ color: #2D6FB8; text-decoration: none; }}
a.sa-source-id:hover {{ text-decoration: underline; }}
.sa-trace .sa-steps {{ list-style: none; margin: 0; padding: 0; display: grid; gap: 4px; }}
.sa-trace .sa-steps, .sa-trace .sa-empty {{ margin-bottom: 12px; }}  /* .sa-total sits below */
.sa-step {{
  display: grid; grid-template-columns: 22px minmax(0, 1fr) auto; column-gap: 10px; row-gap: 6px;
  align-items: center; padding: 6px 0; font-size: 14.5px;
}}
.sa-dot {{
  width: 22px; height: 22px; border-radius: 50%; display: grid; place-items: center;
  font-size: 11px; font-weight: 600; background: rgba(255, 255, 255, .1); color: #D6D9DE;
  animation: sa-lit .5s var(--sa-delay, 0s) both;
}}
@keyframes sa-lit {{ from {{ background: rgba(255, 255, 255, .02); color: #6B7178; }} }}
.sa-ms {{ color: #9EA3AA; font-size: 13px; font-variant-numeric: tabular-nums; }}
.sa-bar {{
  grid-column: 2 / 4; height: 4px; border-radius: 2px; overflow: hidden;
  background: rgba(255, 255, 255, .08);
}}
.sa-bar i {{
  display: block; height: 100%; border-radius: 2px; transform-origin: left;
  background: linear-gradient(90deg, {_P["lilac"]}, {_P["butter"]});
  animation: sa-grow .6s var(--sa-delay, 0s) ease-out both;
}}
@keyframes sa-grow {{ from {{ transform: scaleX(0); }} }}
.sa-total {{
  display: flex; justify-content: space-between; align-items: baseline;
  margin-top: auto; padding-top: 14px; border-top: 1px solid rgba(255, 255, 255, .1);
  font-size: 14px; color: #B9BDC3;
}}
.sa-total b {{ font-size: 16px; font-weight: 600; color: #FFFFFF; }}

/* ---------- notes, comparison table, full answer ---------- */
.sa-notes {{ display: grid; gap: 12px; }}
.sa-note {{
  display: flex; align-items: center; gap: 14px; min-width: 0;
  padding: 16px 20px; border-radius: 24px; font-size: 15px; color: {_P["ink"]};
}}
.sa-note .sa-ell {{ flex: 1; }}
.sa-note .sa-tile {{ --sa-tile-size: 36px; border-radius: 12px; }}
.sa-note--warn {{
  background: linear-gradient(100deg, #FFF3E6, #FFF9F2); box-shadow: inset 0 0 0 1.5px #F8D9B8;
}}
.sa-note--info {{
  background: linear-gradient(100deg, #EAF4FD, #F5FAFE); box-shadow: inset 0 0 0 1.5px #C9E0F6;
}}
.sa-cite {{
  display: inline-grid; place-items: center; min-width: 26px; height: 22px; padding: 0 6px;
  border-radius: 8px; font-size: 12px; font-weight: 600; line-height: 1;
  background: #F1EDFB; color: #5E43B8; vertical-align: 2px;
}}
.sa-cite--web {{ background: #E3F2FD; color: #2D6FB8; }}
.sa-rank {{
  display: inline-grid; place-items: center; width: 26px; height: 26px; border-radius: 50%;
  color: #FFFFFF; font-size: 12.5px; font-weight: 600;
}}
{_RANK_CSS}
.sa-table-scroll {{ overflow-x: auto; }}
.sa-table {{ width: 100%; border-collapse: separate; border-spacing: 0; font-size: 14.5px; }}
.sa-table th {{
  text-align: left; vertical-align: bottom; font-weight: 500; color: {_P["muted"]};
  padding: 0 12px 12px; font-size: 13px;
}}
.sa-table td {{
  padding: 14px 12px; border-top: 1px solid rgba(34, 38, 42, .08);
  vertical-align: middle; white-space: nowrap;
}}
.sa-table td.sa-wrap {{ white-space: normal; min-width: 96px; }}
.sa-prod {{ max-width: 270px; overflow: hidden; text-overflow: ellipsis; font-weight: 500; }}
.sa-answer .sa-answer-body p, .sa-answer .sa-answer-body ol, .sa-answer .sa-answer-body ul {{
  margin: 0 0 12px; max-width: 78ch; font-size: 16.5px; line-height: 1.65;
}}
.sa-answer .sa-answer-body ol, .sa-answer .sa-answer-body ul {{ padding-left: 1.4em; }}
.sa-answer .sa-answer-body > :last-child {{ margin-bottom: 0; }}
.sa-answer-body strong {{ font-weight: 600; }}

/* ---------- earlier turns: one native details fold (cards.history_html) ---------- */
.sa-hist {{
  border-radius: 24px; background: #FFFFFF; color: {_P["ink"]};
  box-shadow: 0 16px 36px rgba(34, 38, 42, .06);
}}
.sa-hist > summary {{
  display: flex; align-items: center; gap: 12px; padding: 16px 20px; border-radius: 24px;
  list-style: none; cursor: pointer; font-size: 15.5px; font-weight: 500;
}}
.sa-hist > summary::-webkit-details-marker {{ display: none; }}
.sa-hist > summary:focus-visible {{ outline: 3px solid {_P["night"]}; outline-offset: 3px; }}
.sa-hist-count {{ color: {_P["muted"]}; font-weight: 400; }}
.sa-hist > summary > .sa-ic {{
  margin-left: auto; font-size: 18px; color: {_P["muted"]}; transition: transform .2s ease;
}}
.sa-hist[open] > summary > .sa-ic {{ transform: rotate(180deg); }}
.sa-hist-body {{ border-top: 1px solid rgba(34, 38, 42, .08); padding: 6px 20px 18px; }}
.sa-turn {{ padding: 14px 0; }}
.sa-turn + .sa-turn {{ border-top: 1px solid rgba(34, 38, 42, .08); }}
.sa-turn .sa-turn-q {{ margin: 0 0 6px; font-size: 15px; font-weight: 600; line-height: 1.45; }}
.sa-turn .sa-turn-q span {{ margin-right: 6px; color: {_P["muted"]}; font-weight: 500; }}
.sa-turn .sa-turn-r {{ margin: 0; font-size: 14.5px; line-height: 1.5; color: #3C4248; }}
.sa-turn .sa-turn-picks {{
  list-style: none; margin: 10px 0 0; padding: 0; display: grid; gap: 6px;
}}
.sa-turn .sa-turn-picks li {{
  display: grid; grid-template-columns: 22px minmax(0, 1fr) auto; gap: 8px; align-items: center;
  margin: 0; padding: 0; font-size: 13.5px;
}}
.sa-turn-picks li > span:last-child {{ white-space: nowrap; font-variant-numeric: tabular-nums; }}
.sa-turn-picks .sa-rank {{ width: 22px; height: 22px; font-size: 11px; }}

/* ---------- evaluation scorecards ---------- */
.sa-eval {{
  display: grid; gap: 24px;
  grid-template-columns: minmax(0, 2fr) minmax(0, 1fr);
}}
.sa-eval-score {{ min-height: 360px; }}
.sa-legend {{
  position: absolute; left: 26px; bottom: 28px; display: grid; gap: 12px; font-size: 15px;
}}
.sa-legend span {{ display: flex; align-items: center; gap: 10px; }}
.sa-key {{ width: 30px; height: 10px; border-radius: 6px; display: inline-block; }}
.sa-key--butter {{ background: {_P["butter"]}; }}
.sa-key--coral {{ background: {_P["coral"]}; }}
.sa-key--night {{ background: {_P["night"]}; }}
.sa-key--lilac {{ background: {_P["lilac"]}; }}
.sa-key--mint {{ background: #7FD1B9; }}
.sa-balls {{ position: absolute; right: 50px; top: 14px; width: 480px; height: 330px; }}
.sa-ball {{
  position: absolute; border-radius: 50%; display: grid; place-content: center; text-align: center;
}}
.sa-ball b {{ display: block; font-size: 42px; font-weight: 500; }}
.sa-ball small {{ font-size: 14px; }}
.sa-ball--text {{
  left: 170px; top: 10px; width: 290px; height: 290px;
  background: radial-gradient(circle at 36% 30%, #FFF6C8 0%, {_P["butter"]} 50%, #F3B83C 100%);
  box-shadow: 0 0 0 14px rgba(255, 255, 255, .35), 0 30px 50px rgba(190, 140, 40, .25);
  animation: sa-breathe 6s ease-in-out infinite;
}}
.sa-ball--voice {{
  left: 50px; top: 140px; width: 180px; height: 180px;
  background: radial-gradient(circle at 36% 30%, #FFD9CC 0%, #F59A7F 50%, {_P["coral"]} 100%);
  box-shadow: 0 0 0 12px rgba(255, 255, 255, .3), 0 24px 40px rgba(200, 90, 60, .25);
  animation: sa-breathe 7s ease-in-out infinite reverse;
}}
.sa-ball--voice b {{ font-size: 34px; }}
.sa-ball--grounded {{
  left: 100px; top: 30px; width: 110px; height: 110px; color: #FFFFFF;
  background: radial-gradient(circle at 36% 30%, #5A6068 0%, {_P["night"]} 70%);
  box-shadow: 0 18px 30px rgba(42, 46, 51, .3); animation: sa-breathe 5s ease-in-out infinite;
}}
.sa-ball--grounded b {{ font-size: 26px; }}
@keyframes sa-breathe {{ 50% {{ transform: scale(1.04) translate(4px, -6px); }} }}
.sa-eval-suite {{ min-height: 360px; }}
.sa-eval-note {{
  margin: 12px 0 0; max-width: 150px; font-size: 15px; line-height: 1.5; color: #D5D8DC;
}}
.sa-eval-note code {{ color: #FFFFFF; background: none; font-family: inherit; }}
@property --sa-p {{ syntax: "\\3C number\\3E"; inherits: false; initial-value: 0; }}
@keyframes sa-fill {{ from {{ --sa-p: 0; }} }}
.sa-ring {{
  position: absolute; right: 30px; top: 60px; width: 160px; height: 160px; border-radius: 50%;
  background: conic-gradient({_P["butter"]} calc(var(--sa-p) * 1turn), #40454C 0);
  -webkit-mask: radial-gradient(
    farthest-side, transparent calc(100% - 16px), #000 calc(100% - 15px)
  );
  mask: radial-gradient(farthest-side, transparent calc(100% - 16px), #000 calc(100% - 15px));
  animation: sa-fill 1.6s .2s cubic-bezier(.3, .9, .3, 1) both;
}}
.sa-ring-num {{
  position: absolute; right: 30px; top: 60px; width: 160px; height: 160px;
  display: grid; place-content: center; text-align: center; color: #B9BDC3; font-size: 14px;
}}
.sa-ring-num b {{ display: block; font-size: 36px; font-weight: 500; color: #FFFFFF; }}
.sa-cats {{
  position: absolute; left: 26px; right: 26px; bottom: 26px;
  display: grid; grid-template-columns: repeat(2, 1fr); gap: 8px; font-size: 14px; color: #D5D8DC;
}}
.sa-cats span {{ display: flex; align-items: center; gap: 8px; }}
.sa-cats i {{ width: 10px; height: 10px; border-radius: 50%; background: {_P["butter"]}; }}
.sa-cats .is-fail i {{ background: {_P["coral"]}; }}
.sa-eval-rag {{ min-height: 300px; }}
.sa-gauge {{ width: 280px; height: 140px; margin: 22px auto 0; overflow: hidden; }}
.sa-gauge-arc {{
  width: 280px; height: 280px; border-radius: 50%;
  background: conic-gradient(from -90deg, {_P["coral"]} calc(var(--sa-p) * .5turn),
    #ECEDEF 0 .5turn, transparent 0);
  -webkit-mask: radial-gradient(
    farthest-side, transparent calc(100% - 22px), #000 calc(100% - 21px)
  );
  mask: radial-gradient(farthest-side, transparent calc(100% - 22px), #000 calc(100% - 21px));
  animation: sa-fill 1.6s .2s cubic-bezier(.3, .9, .3, 1) both;
}}
.sa-gauge-num {{ text-align: center; margin-top: -78px; color: {_P["muted"]}; font-size: 14px; }}
.sa-gauge-num b {{ display: block; font-size: 40px; font-weight: 500; color: {_P["ink"]}; }}
.sa-facts {{
  display: flex; justify-content: space-between; margin-top: 22px;
  font-size: 15px; color: {_P["muted"]};
}}
.sa-facts b {{ display: block; font-size: 20px; font-weight: 500; color: {_P["ink"]}; }}
.sa-dim {{
  display: grid; grid-template-columns: 18px minmax(0, 1fr) minmax(0, 260px) 52px; gap: 14px;
  align-items: center; min-height: 52px; margin-top: 10px; padding: 0 16px; border-radius: 20px;
  background: #F6F7F8; font-size: 16px;
}}
.sa-dim-dot {{ width: 14px; height: 14px; border-radius: 50%; }}
.sa-segs {{ display: flex; gap: 3px; }}
.sa-seg {{ flex: 1; height: 18px; border-radius: 5px; background: #E1E3E6; }}
.sa-seg.is-on {{ background: linear-gradient(180deg, #F59A7F, {_P["coral"]}); }}
.sa-dim-value {{ text-align: right; font-weight: 600; font-variant-numeric: tabular-nums; }}
.sr-only {{
  position: absolute; width: 1px; height: 1px; overflow: hidden;
  clip: rect(0 0 0 0); white-space: nowrap;
}}

/* ---------- Streamlit widgets ---------- */
[data-testid="stExpander"] details {{
  border: 0;
  border-radius: 26px;
  background: #FFFFFF;
  box-shadow: 0 16px 36px rgba(34, 38, 42, .06);
}}
.st-key-execution [data-testid="stExpander"] details {{
  border-radius: 24px; background: #F3F4F6; box-shadow: none;
}}
.st-key-execution [data-testid="stExpander"] summary {{ padding: 16px 22px; }}
.st-key-execution [data-testid="stExpander"] summary p {{ font-size: 15px; font-weight: 500; }}
[data-testid="stBaseButton-primary"], [data-testid="stBaseButton-secondary"] {{
  transition: transform .12s ease, box-shadow .12s ease;
}}
[data-testid="stBaseButton-primary"]:active, [data-testid="stBaseButton-secondary"]:active {{
  transform: scale(.96);
}}

/* ---------- sidebar (sidebar_cards.py; buttons are st.button in keyed containers) ---------- */
[data-testid="stSidebar"] {{
  background: linear-gradient(180deg, #F7F8FA, #F1F2F5);
  box-shadow: 20px 0 50px rgba(34, 38, 42, .06);
}}
[data-testid="stSidebarUserContent"] [data-testid="stVerticalBlock"] {{ gap: 22px; }}
.sa-sb-brand, .sa-sb-sec {{ line-height: normal; }}
.sa-sb-brand {{
  display: flex; align-items: center; gap: 12px; margin: 0 6px 6px; white-space: nowrap;
  font-size: 16.5px; font-weight: 600; color: {_P["ink"]};
}}
.sa-sb-mark {{
  flex: none; width: 40px; height: 40px; border-radius: 14px; display: grid; place-items: center;
  background: {_P["night"]}; color: {_P["butter"]}; font-size: 22px;
}}
.sa-sb-sec .sa-sb-head {{
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  margin: 0 8px 10px; padding: 0; font-size: 14px; font-weight: 500; line-height: 24px;
  letter-spacing: 0; color: {_P["muted"]};
}}
.sa-sb-card {{
  border-radius: 22px; padding: 6px 14px; background: #FFFFFF; color: {_P["ink"]};
  box-shadow: 0 10px 22px rgba(34, 38, 42, .05);
}}
.sa-sb-card > * + * {{ border-top: 1px solid rgba(34, 38, 42, .08); }}
.sa-sb-row {{
  display: grid; grid-template-columns: 34px minmax(0, 1fr); gap: 12px; align-items: center;
  padding: 10px 0;
}}
.sa-sb-row .sa-tile {{ --sa-tile-size: 34px; border-radius: 12px; }}
.sa-sb-text {{ min-width: 0; }}
.sa-sb-text small {{ display: block; font-size: 12.5px; color: {_P["muted"]}; }}
.sa-sb-text b {{ display: block; font-size: 14.5px; font-weight: 500; }}
.sa-sb-text .sa-sb-wrap {{ line-height: 1.35; overflow-wrap: anywhere; }}
.sa-chip {{
  display: inline-flex; align-items: center; gap: 6px; padding: 2px 10px; border-radius: 999px;
  white-space: nowrap; font-size: 12.5px; font-weight: 600; line-height: 20px;
}}
.sa-chip i {{ width: 7px; height: 7px; border-radius: 50%; background: currentColor; }}
{_CHIP_CSS}
.sa-sb-tool {{
  display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 10px; align-items: center;
  padding: 10px 0; font-size: 13.5px; color: {_P["muted"]};
}}
.sa-sb-card code.sa-tool {{
  padding: 4px 9px; border-radius: 9px; font-family: inherit; font-size: 13px; font-weight: 600;
  background: #F1EDFB; color: #5E43B8;
}}
.sa-sb-card .sa-sb-hint {{
  margin: 0; padding: 10px 0; font-size: 13px; line-height: 1.45; color: {_P["muted"]};
}}
.sa-sb-hint code {{
  padding: 0; font-family: inherit; font-size: inherit; font-weight: 600;
  background: none; color: {_P["ink"]};
}}
/* The models card ends with where the key comes from; its right end is left for
   "Configure" (.st-key-configure_model). */
.sa-sb-cfg {{
  display: flex; align-items: center; min-height: 40px; padding-right: 104px;
  font-size: 12.5px; color: {_P["muted"]};
}}
/* The endpoint row keeps its right end free for "Check again" (.st-key-refresh_tools). */
.sa-sb-ep {{
  display: flex; align-items: center; min-height: 40px; padding-right: 112px;
  font-size: 12.5px; color: {_P["muted"]};
}}
.sa-sb-conv {{
  display: flex; align-items: baseline; justify-content: space-between; gap: 10px;
  padding: 12px 2px 10px;
}}
.sa-sb-conv b {{ font-size: 15px; font-weight: 600; }}
.sa-sb-conv small {{ flex: none; font-size: 13px; color: {_P["muted"]}; }}
.sa-sb-card--button {{ padding-bottom: 62px; }}  /* the foot holds "New conversation" */
.sa-sb-stats {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }}
.sa-sb-stats > div {{
  padding: 12px 6px; border-radius: 18px; text-align: center; background: #FFFFFF;
  box-shadow: 0 10px 22px rgba(34, 38, 42, .05);
}}
.sa-sb-stats b {{
  display: block; white-space: nowrap; font-size: 19px; font-weight: 600;
  font-variant-numeric: tabular-nums; color: {_P["ink"]};
}}
.sa-sb-stats small {{ font-size: 12.5px; color: {_P["muted"]}; }}
.sa-sb-card .sa-sb-empty {{
  margin: 0; padding: 10px 0; font-size: 13.5px; line-height: 1.45; color: {_P["muted"]};
}}
/* The keyed containers end with their card, so the buttons are placed from its bottom edge. */
.st-key-sb_models, .st-key-sb_tools, .st-key-sb_conversation {{ position: relative; }}
.st-key-sb_models .st-key-configure_model {{
  position: absolute; right: 14px; bottom: 10px; width: auto;
}}
.st-key-sb_tools .st-key-refresh_tools {{
  position: absolute; right: 14px; bottom: 10px; width: auto;
}}
.st-key-sb_conversation .st-key-new_conversation {{
  position: absolute; left: 14px; right: 14px; bottom: 16px; width: auto;
}}
.st-key-refresh_tools button, .st-key-configure_model button {{
  min-height: 0; height: 30px; padding: 0 4px; border: 0; background: none; box-shadow: none;
  color: {_P["ink"]};
}}
.st-key-refresh_tools button p, .st-key-configure_model button p {{
  font-size: 13px; font-weight: 600;
}}
.st-key-refresh_tools button:hover p, .st-key-configure_model button:hover p {{
  text-decoration: underline;
}}
.st-key-new_conversation button {{
  width: 100%; height: 44px; min-height: 44px; padding: 0 18px; border: 0; border-radius: 22px;
  background: {_P["night"]}; color: #FFFFFF; box-shadow: none;
}}
.st-key-new_conversation button:hover {{ background: {_P["night_hover"]}; color: #FFFFFF; }}
.st-key-sb_conversation .st-key-new_conversation button:focus,
.st-key-sb_conversation .st-key-new_conversation button:active {{
  border: 0; color: #FFFFFF;
}}
.st-key-new_conversation button p {{ font-size: 15px; font-weight: 600; }}
/* st.button's icon= takes Material icons only, so the Solar icons are drawn before the label. */
.st-key-new_conversation button p::before, .st-key-refresh_tools button p::before,
.st-key-configure_model button p::before {{
  content: ""; display: inline-block; width: 1em; height: 1em; margin-right: 6px;
  vertical-align: -0.15em; background-color: currentColor;
  -webkit-mask: var(--sa-i-add) center / contain no-repeat;
  mask: var(--sa-i-add) center / contain no-repeat;
}}
.st-key-refresh_tools button p::before {{
  -webkit-mask-image: var(--sa-i-refresh); mask-image: var(--sa-i-refresh);
}}
.st-key-configure_model button p::before {{
  -webkit-mask-image: var(--sa-i-settings); mask-image: var(--sa-i-settings);
}}

/* ---------- "Model API" dialog (components.render_model_dialog) ----------
   Streamlit 1.67 paints the dialog on the parent of [role="dialog"] and builds its fields
   with react-aria; the fields sit in .st-key-model_dialog. Its "Press Enter to apply" hint
   under a text field is hidden: Enter only commits the field, Apply applies the dialog. */
[data-testid="stDialog"] div:has(> [role="dialog"]) {{
  border-radius: 30px; background: #FFFFFF; box-shadow: 0 30px 70px rgba(34, 38, 42, .16);
}}
.st-key-model_dialog [data-testid="stWidgetLabel"] p {{
  font-size: 13px; color: {_P["muted"]};
}}
.st-key-model_dialog [data-testid="stTextInputRootElement"],
.st-key-model_dialog [data-testid="stSelectbox"] .react-aria-ComboBox > div {{
  min-height: 44px; border: 1px solid transparent; border-radius: 14px; background: #F3F4F6;
}}
.st-key-model_dialog [data-testid="stTextInputRootElement"]:focus-within,
.st-key-model_dialog [data-testid="stSelectbox"] .react-aria-ComboBox > div:focus-within {{
  border-color: {_P["night"]};
}}
.st-key-model_dialog [data-testid="stCheckbox"] p {{
  font-size: 15px; font-weight: 500; color: {_P["ink"]};
}}
.st-key-model_dialog [data-testid="InputInstructions"] {{ display: none; }}
.sa-dlg-note {{
  display: flex; gap: 10px; align-items: flex-start; padding: 12px 14px; border-radius: 16px;
  background: #EEF7F2; color: #24563F; font-size: 13.5px; line-height: 1.45;
}}
.sa-dlg-note .sa-tile {{ --sa-tile-size: 26px; border-radius: 9px; }}
.st-key-model_dialog_reset button, .st-key-model_dialog_apply button {{
  height: 44px; min-height: 44px; padding: 0 22px; border: 0; border-radius: 22px;
  box-shadow: none;
}}
.st-key-model_dialog_reset button p, .st-key-model_dialog_apply button p {{
  font-size: 15px; font-weight: 600;
}}
.st-key-model_dialog_reset button {{ background: #F3F4F6; color: {_P["ink"]}; }}
.st-key-model_dialog_reset button:hover {{ background: #E9EBEE; color: {_P["ink"]}; }}
.st-key-model_dialog_apply button {{ background: {_P["night"]}; color: #FFFFFF; }}
.st-key-model_dialog_apply button:hover {{ background: {_P["night_hover"]}; color: #FFFFFF; }}

/* A rerun marks old elements stale and fades them; the hero keeps animating instead. */
[data-stale="true"] {{ opacity: 1 !important; transition: none !important; }}

a:focus-visible, button:focus-visible, [role="tab"]:focus-visible {{
  outline: 3px solid {_P["night"]};
  outline-offset: 3px;
}}

@media (max-width: 900px) {{
  [data-testid="stMainBlockContainer"] {{ margin: 0; padding: 16px; border-radius: 0; }}
  .sa-eval {{ grid-template-columns: minmax(0, 1fr); }}
  .sa-balls {{ position: relative; right: auto; width: 100%; margin-top: 12px; }}
  .sa-legend {{ position: relative; left: auto; bottom: auto; margin-top: 12px; }}
  [data-testid="stTabs"] [role="tablist"] {{ margin-left: 0; }}
}}

@media (prefers-reduced-motion: reduce) {{
  *, *::before, *::after {{ animation: none !important; transition: none !important; }}
}}

{_ICON_CSS}</style>
"""


def inject_styles() -> None:
    """Add the app stylesheet to the page (call once per script run, before any content).

    ``st.html`` sends style-only content to Streamlit's event container, so unlike
    ``st.markdown(..., unsafe_allow_html=True)`` it adds no empty block to the layout.
    """
    st.html(APP_CSS)
