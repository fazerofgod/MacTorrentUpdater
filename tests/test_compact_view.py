"""Vue compacte, persistance et rendu hors écran, sans réseau."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QModelIndex, QRect
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from app.core.settings_manager import SettingsManager
from app.ui import main_window as mw
from app.ui import theme
from app.ui.compact_grid import HEADER_LABELS, compact_grid


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def app_row(name, version="1.0", latest=None):
    by_provider = {}
    if latest:
        by_provider["torrentmac"] = {
            "latest_version": latest,
            "update_url": "https://example.org/" + name,
        }
    else:
        by_provider["torrentmac"] = {"latest_version": None}
    return {
        "name": name,
        "path": f"/Applications/{name}.app",
        "version": version,
        "by_provider": by_provider,
    }


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    path = str(tmp_path / "settings.json")
    monkeypatch.setattr(
        mw, "SettingsManager", lambda _path: SettingsManager(path)
    )
    provider = SimpleNamespace(
        name="torrentmac", label="TorrentMac", base_url=""
    )
    monkeypatch.setattr(mw, "build_providers", lambda _cfg: [provider])
    scraper = SimpleNamespace(providers=[provider])
    cache = Mock()
    cache.load.return_value = {}
    win = mw.MainWindow(Mock(), scraper, cache)
    win._ensure_provider_columns()
    win.model.add_rows([
        app_row("Alpha", latest="2.0"),
        app_row("Beta", latest="1.0"),
        app_row("Gamma"),
    ])
    win.settings_path = path
    yield win
    win.close()


def visible_columns(win):
    return [
        c for c in range(win.model.columnCount())
        if not win.table.isColumnHidden(c)
    ]


def test_compact_hides_columns_and_filters_rows(window):
    assert window.proxy.rowCount() == 3

    window.set_view_mode("compact")

    assert visible_columns(window) == [1]
    assert window.proxy.is_update_only()
    assert window.proxy.rowCount() == 1
    assert window.provider_delegate.compact is True
    assert not window.action_toggle_update_only.isEnabled()
    assert window.action_compact_view.isChecked()
    assert window.view_compact_btn.isChecked()
    assert "(1)" in window.view_compact_btn.text()


def test_standard_restores_previous_update_only_and_columns(window):
    window.proxy.set_update_only(True)
    window.set_view_mode("compact")
    window.set_view_mode("standard")

    assert window.proxy.is_update_only() is True
    assert window.action_toggle_update_only.isEnabled()
    assert window.provider_delegate.compact is False
    assert 0 not in visible_columns(window)  # icône dessinée en colonne 1
    assert 1 in visible_columns(window)
    assert 3 in visible_columns(window)
    assert window.model.torrent_column in visible_columns(window)
    assert window.model.official_column not in visible_columns(window)

    window.proxy.set_update_only(False)
    window.set_view_mode("compact")
    window.set_view_mode("standard")
    assert window.proxy.is_update_only() is False
    assert window.proxy.rowCount() == 3


def test_model_reset_keeps_compact_hiding(window):
    window.set_view_mode("compact")
    window.model.reset()
    window.model.add_rows([app_row("Alpha", latest="2.0")])
    window.adjust_column_widths()

    assert visible_columns(window) == [1]


def test_mode_is_persisted_and_restored(window, qapp, monkeypatch):
    window.set_view_mode("compact")
    saved = json.loads(open(window.settings_path).read())
    assert saved["view_mode"] == "compact"

    other = mw.MainWindow(Mock(), SimpleNamespace(providers=[]), Mock())
    assert other.is_compact()
    assert visible_columns(other) == [1]
    other.close()


def test_persist_false_does_not_write(window):
    window.set_view_mode("compact", persist=False)
    assert window.settings.get_view_mode() == "standard"


def test_persistence_error_does_not_crash(window, monkeypatch):
    def boom(_mode):
        raise OSError("disque plein")

    monkeypatch.setattr(window.settings, "set_view_mode", boom)
    window.set_view_mode("compact")
    assert window.is_compact()


def test_empty_state_message(window):
    window.model.reset()
    window.set_view_mode("compact")
    assert window.empty_overlay.isHidden() is False

    window.model.add_rows([app_row("Alpha", latest="2.0")])
    assert window.empty_overlay.isHidden() is True

    window.set_view_mode("standard")
    window.model.reset()
    assert window.empty_overlay.isHidden() is True


def test_invalid_mode_rejected(window):
    with pytest.raises(ValueError):
        window.set_view_mode("grille")


def test_cache_columns_come_only_from_enabled_providers(qapp, tmp_path, monkeypatch):
    path = str(tmp_path / "settings.json")
    monkeypatch.setattr(
        mw, "SettingsManager", lambda _path: SettingsManager(path)
    )
    monkeypatch.setattr(mw, "build_providers", lambda _cfg: [])
    cache = Mock()
    cache.load.return_value = {
        "x": app_row("Alpha", latest="2.0")
    }
    win = mw.MainWindow(Mock(), SimpleNamespace(providers=[]), cache)
    win.init_load()

    assert win.model.provider_columns == []
    assert len(win.model.rows) == 1
    win.close()


def test_smoke_toggle_and_paint(window):
    window.show()
    window.set_view_mode("standard")
    assert not window.table.grab().isNull()
    window.set_view_mode("compact")
    assert not window.table.grab().isNull()
    window.set_view_mode("standard")
    assert not window.table.grab().isNull()


ZONES = ["icon", "name", "installed", "source", "update"]


@pytest.mark.parametrize("width", [560, 700, 1000, 1600])
def test_compact_grid_is_deterministic_and_ordered(width):
    rect = QRect(0, 0, width, 56)
    first = compact_grid(rect, QFont())
    assert first == compact_grid(rect, QFont())
    # Ordre gauche -> droite, sans recouvrement, tout dans la cellule.
    for left, right in zip(ZONES, ZONES[1:]):
        assert first[left].right() < first[right].left()
    for zone in first.values():
        assert rect.contains(zone)
        assert zone.width() > 0
    assert first["name"].width() >= theme.COMPACT_NAME_MIN


def test_compact_grid_has_no_hide_nor_available_zone():
    grid = compact_grid(QRect(0, 0, 1000, 56), QFont())
    assert set(grid) == {
        "icon", "name", "installed", "source", "update",
        "source_main", "source_arrow",
    }
    assert "hide" not in grid and "available" not in grid


def test_compact_grid_source_is_split_in_main_and_arrow():
    grid = compact_grid(QRect(0, 0, 1000, 56), QFont())
    source, main, arrow = (
        grid["source"], grid["source_main"], grid["source_arrow"]
    )
    assert main.left() == source.left() and arrow.right() == source.right()
    assert main.right() + 1 == arrow.left()  # jointifs, sans recouvrement
    assert arrow.width() == theme.COMPACT_SOURCE_ARROW_WIDTH
    assert main.width() + arrow.width() == source.width()
    assert source.width() == theme.COMPACT_COL_SOURCE
    assert grid["installed"].width() == theme.COMPACT_COL_INSTALLED
    assert grid["update"].width() == theme.COMPACT_COL_UPDATE


def test_compact_grid_name_shrinks_first_then_columns_to_minimum():
    wide = compact_grid(QRect(0, 0, 1000, 56), QFont())
    mid = compact_grid(QRect(0, 0, 600, 56), QFont())
    assert mid["name"].width() < wide["name"].width()
    assert mid["name"].width() >= theme.COMPACT_NAME_MIN
    assert mid["source"].width() >= theme.COMPACT_MIN_SOURCE
    assert mid["installed"].width() >= theme.COMPACT_MIN_INSTALLED
    assert mid["update"].width() >= theme.COMPACT_MIN_UPDATE
    # À la limite : colonnes au minimum, nom au minimum.
    limit = 6 * theme.SPACE_MD + theme.APP_ICON_SIZE + theme.COMPACT_NAME_MIN + (
        theme.COMPACT_MIN_INSTALLED + theme.COMPACT_MIN_SOURCE
        + theme.COMPACT_MIN_UPDATE
    )
    tight = compact_grid(QRect(0, 0, limit, 56), QFont())
    assert tight["name"].width() == theme.COMPACT_NAME_MIN
    assert tight["source"].width() == theme.COMPACT_MIN_SOURCE
    assert tight["update"].width() == theme.COMPACT_MIN_UPDATE


def test_compact_grid_very_narrow_stays_inside_the_cell():
    rect = QRect(0, 0, 300, 56)
    narrow = compact_grid(rect, QFont())
    assert narrow["name"].width() == 0
    for key in ("icon", "installed", "source", "update"):
        assert rect.contains(narrow[key])
    for left, right in zip(ZONES[2:], ZONES[3:]):
        assert narrow[left].right() < narrow[right].left()


def test_compact_grid_follows_the_cell_origin():
    base = compact_grid(QRect(0, 0, 900, 56), QFont())
    shifted = compact_grid(QRect(40, 100, 900, 56), QFont())
    for key, zone in base.items():
        assert shifted[key] == zone.translated(40, 100)


def test_update_zone_fits_the_two_line_pill():
    grid = compact_grid(QRect(0, 0, 900, theme.COMPACT_ROW_HEIGHT), QFont())
    assert grid["update"].height() == theme.COMPACT_UPDATE_ZONE_HEIGHT
    assert abs(grid["update"].center().y() - theme.COMPACT_ROW_HEIGHT // 2) <= 1


def test_header_labels_follow_the_grid_keys():
    keys = [key for key, _ in HEADER_LABELS]
    assert keys == ["name", "installed", "source", "update"]
    assert dict(HEADER_LABELS) == {
        "name": "Application",
        "installed": "Installée",
        "source": "Source disponible",
        "update": "Action",
    }
    grid = compact_grid(QRect(0, 0, 900, 56), QFont())
    assert all(key in grid for key in keys)
    # Colonnes de l'en-tête dans l'ordre de la grille.
    lefts = [grid[key].left() for key in keys]
    assert lefts == sorted(lefts)


def test_header_paints_in_compact_mode(window):
    window.show()
    window.set_view_mode("compact")
    header = window.table.horizontalHeader()
    assert header.compact is True
    assert not header.grab().isNull()
