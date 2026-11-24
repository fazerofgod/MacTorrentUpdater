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
from app.ui.compact_grid import compact_grid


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


def test_compact_grid_is_deterministic_and_ordered():
    rect = QRect(0, 0, 1000, 56)
    first = compact_grid(rect, QFont())
    assert first == compact_grid(rect, QFont())
    order = ["icon", "name", "installed", "available", "source", "hide"]
    for left, right in zip(order, order[1:]):
        assert first[left].right() < first[right].left()
    for zone in first.values():
        assert rect.contains(zone)
    narrow = compact_grid(QRect(0, 0, 300, 56), QFont())
    assert narrow["name"].width() == 0
