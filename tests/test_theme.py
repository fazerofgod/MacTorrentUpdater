"""Thème centralisé : contrastes WCAG AA et états."""

import re
from pathlib import Path

from app.ui import theme
from app.ui.source_status import COLORS
from app.ui.styles import app_stylesheet, light_clean_table_style


def luminance(color):
    channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [
        c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
        for c in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(first, second):
    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_text_contrast_meets_aa_on_backgrounds():
    for background in (theme.BG_BASE, theme.BG_SURFACE, theme.BG_ROW_ALT):
        assert contrast(theme.TEXT_PRIMARY, background) >= 4.5
        assert contrast(theme.TEXT_SECONDARY, background) >= 4.5
        assert contrast(theme.TEXT_MUTED, background) >= 4.5


def test_semantic_text_colors_are_readable():
    for background in (theme.BG_BASE, theme.BG_SURFACE):
        for color in (
            theme.ACCENT, theme.ACCENT_STRONG, theme.SUCCESS,
            theme.DANGER, theme.WARNING,
        ):
            assert contrast(color, background) >= 4.5
    assert contrast(theme.ACCENT_FG, theme.ACCENT) >= 4.5
    assert contrast(theme.PLACEHOLDER_FG, theme.PLACEHOLDER_BG) >= 4.5
    assert contrast(theme.TEXT_PRIMARY, theme.BG_SELECTION) >= 4.5


def test_light_theme_and_constant_radii():
    assert luminance(theme.BG_BASE) > 0.9
    assert luminance(theme.BG_SURFACE) > 0.9
    assert (theme.RADIUS_SM, theme.RADIUS_MD, theme.RADIUS_LG) == (6, 8, 12)


def test_stylesheet_uses_only_theme_radii():
    allowed = {
        0, 4, theme.RADIUS_SM // 2, theme.RADIUS_SM,
        theme.RADIUS_MD, theme.RADIUS_LG,
    }
    radii = {
        int(value)
        for value in re.findall(r"radius:\s*(\d+)px", app_stylesheet())
    }
    assert radii <= allowed


def test_no_hardcoded_colors_outside_theme():
    root = Path(__file__).resolve().parents[1] / "app" / "ui"
    offenders = []
    for path in root.rglob("*.py"):
        if path.name == "theme.py":
            continue
        if re.search(r"#[0-9a-fA-F]{6}\b", path.read_text(encoding="utf-8")):
            offenders.append(path.name)
    assert offenders == []


def test_state_badges_are_readable():
    for style in theme.STATE_STYLES.values():
        assert contrast(style["fg"], style["bg"]) >= 4.5


def test_state_styles_complete():
    assert set(theme.STATE_STYLES) == {
        "available", "current", "not_found",
        "error", "pending", "unconfirmed",
    }
    for style in theme.STATE_STYLES.values():
        assert {"label", "fg", "bg", "icon"} <= set(style)
    assert (
        theme.STATE_STYLES["current"]["fg"]
        != theme.STATE_STYLES["error"]["fg"]
    )


def test_stylesheet_alias_and_source_colors():
    assert light_clean_table_style() == app_stylesheet()
    assert "font-family" not in app_stylesheet()
    assert set(COLORS) == {"pending", "available", "unavailable"}
