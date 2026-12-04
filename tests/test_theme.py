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


def test_active_row_background_keeps_text_readable():
    background = theme.BG_ACTIVE_ROW
    for color in (
        theme.TEXT_PRIMARY, theme.TEXT_SECONDARY, theme.TEXT_MUTED,
        theme.ACCENT, theme.ACCENT_STRONG,
    ):
        assert contrast(color, background) >= 4.5
    # Le fond « en cours » reste une teinte claire.
    assert luminance(background) > 0.75


def test_active_pill_and_progress_are_green_and_readable():
    assert contrast(theme.UPDATE_ACTIVE_FG, theme.UPDATE_ACTIVE_BG) >= 4.5
    # La pilule se détache du fond de la ligne active.
    assert theme.UPDATE_ACTIVE_BG != theme.BG_ACTIVE_ROW
    for name in ("PROGRESS_FILL", "PROGRESS_TRACK", "ACTIVE_BAR",
                 "ACTIVE_BAR_TRACK", "BG_ACTIVE_ROW", "UPDATE_ACTIVE_BG"):
        red, green, blue = (
            int(getattr(theme, name)[i:i + 2], 16) for i in (1, 3, 5)
        )
        assert green > red and green > blue, name
    assert theme.ACTIVE_BAR == theme.PROGRESS_FILL
    assert theme.ACTIVE_BAR_TRACK == theme.PROGRESS_TRACK
    assert theme.PROGRESS_FILL != theme.PROGRESS_TRACK
    # L'accent reste indigo pour le reste de l'interface.
    assert theme.ACCENT == "#4F46E5"


def test_progress_bar_stylesheet_uses_progress_colors():
    css = app_stylesheet()
    chunk = css.split("QProgressBar::chunk", 1)[1].split("}", 1)[0]
    assert theme.PROGRESS_FILL in chunk
    base = css.split("QProgressBar {", 1)[1].split("}", 1)[0]
    assert theme.PROGRESS_TRACK in base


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


LOG_COLORS = (
    "LOG_TIME", "LOG_DEBUG", "LOG_INFO", "LOG_WARN", "LOG_ERROR", "LOG_STAGE",
)


def test_log_colors_exist_and_are_readable_on_the_log_panel():
    # Le journal est un QPlainTextEdit : fond BG_RAISED (voir styles.py).
    assert theme.BG_RAISED in app_stylesheet().split(
        "QPlainTextEdit", 1
    )[1].split("}", 1)[0]
    for name in LOG_COLORS:
        color = getattr(theme, name)
        assert re.fullmatch(r"#[0-9A-Fa-f]{6}", color), name
        for background in (theme.BG_RAISED, theme.BG_SURFACE, theme.BG_BASE):
            assert contrast(color, background) >= 4.5, (name, background)
    # Chaque type de ligne a sa couleur.
    assert len({getattr(theme, name) for name in LOG_COLORS}) == len(LOG_COLORS)


def test_log_colors_have_the_expected_semantics():
    def channels(color):
        return [int(color[i:i + 2], 16) for i in (1, 3, 5)]

    red, green, blue = channels(theme.LOG_ERROR)
    assert red > green and red > blue
    red, green, blue = channels(theme.LOG_WARN)
    assert red > blue and green > blue  # orange / ambre
    # Les lignes d'information sont les plus contrastées (texte principal).
    assert contrast(theme.LOG_INFO, theme.BG_RAISED) >= contrast(
        theme.LOG_TIME, theme.BG_RAISED
    )
    assert contrast(theme.LOG_INFO, theme.BG_RAISED) >= contrast(
        theme.LOG_DEBUG, theme.BG_RAISED
    )


def test_error_pill_is_red_and_readable():
    assert contrast(theme.UPDATE_ERROR_FG, theme.UPDATE_ERROR_BG) >= 4.5
    red, green, blue = (
        int(theme.UPDATE_ERROR_BG[i:i + 2], 16) for i in (1, 3, 5)
    )
    assert red > green and red > blue
    # Distincte de la pilule verte d'installation.
    assert theme.UPDATE_ERROR_BG != theme.UPDATE_ACTIVE_BG
    assert contrast(theme.UPDATE_ERROR_BG, theme.BG_SURFACE) >= 3


def test_source_button_colors_are_readable():
    assert contrast(
        theme.SOURCE_BUTTON_FG, theme.SOURCE_BUTTON_BG
    ) >= 4.5
    assert contrast(
        theme.SOURCE_BUTTON_DISABLED_FG, theme.SOURCE_BUTTON_DISABLED_BG
    ) >= 4.5
    assert theme.SOURCE_BUTTON_BG != theme.SOURCE_BUTTON_DISABLED_BG
    assert theme.SOURCE_BUTTON_DIVIDER not in (
        theme.SOURCE_BUTTON_BG, theme.SOURCE_BUTTON_FG,
    )
    assert contrast(theme.UPDATE_FG, theme.UPDATE_BG) >= 4.5


def test_compact_grid_constants_are_consistent():
    assert theme.COMPACT_COL_UPDATE >= theme.COMPACT_MIN_UPDATE
    assert theme.COMPACT_COL_SOURCE >= theme.COMPACT_MIN_SOURCE
    assert theme.COMPACT_COL_INSTALLED >= theme.COMPACT_MIN_INSTALLED
    # Le chevron laisse de la place au libellé, même au minimum.
    assert theme.COMPACT_SOURCE_ARROW_WIDTH * 2 < theme.COMPACT_MIN_SOURCE
    assert theme.COMPACT_UPDATE_ZONE_HEIGHT <= theme.COMPACT_ROW_HEIGHT
    for name in ("COMPACT_COL_AVAILABLE", "COMPACT_MIN_AVAILABLE",
                 "COMPACT_MIN_HIDE"):
        assert not hasattr(theme, name)
