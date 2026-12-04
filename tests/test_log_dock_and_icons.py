"""Journal (dock), boutons icônes homogènes, bouton segmenté, grille compacte."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import QApplication, QDockWidget, QPushButton, QToolButton

from app.core.settings_manager import SettingsManager
from app.ui import icons, theme
from app.ui import main_window as mw
from app.ui.compact_grid import compact_grid


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def make_window(qapp, tmp_path, monkeypatch):
    path = str(tmp_path / "settings.json")
    monkeypatch.setattr(
        mw, "SettingsManager", lambda _path: SettingsManager(path)
    )
    provider = SimpleNamespace(name="torrentmac", label="TorrentMac", base_url="")
    monkeypatch.setattr(mw, "build_providers", lambda _cfg: [provider])
    windows = []

    def build():
        cache = Mock()
        cache.load.return_value = {}
        win = mw.MainWindow(Mock(), SimpleNamespace(providers=[provider]), cache)
        windows.append(win)
        return win

    build.path = path
    yield build
    for win in windows:
        win.close()


def test_toggle_opens_closes_and_changes_icon(make_window):
    win = make_window()
    win.show()
    assert win.log_dock.isHidden()
    assert win._log_icon_state == "open"
    before = win.log_toggle_btn.icon().cacheKey()
    assert win.log_toggle_btn.toolTip() == "Afficher le journal"

    win.toggle_log()
    assert not win.log_dock.isHidden()
    assert win._log_icon_state == "close"
    assert win.log_toggle_btn.icon().cacheKey() != before
    assert win.log_toggle_btn.toolTip() == "Masquer le journal"

    win.toggle_log()
    assert win.log_dock.isHidden()
    assert win._log_icon_state == "open"


def test_dock_features_and_title_bar(make_window):
    win = make_window()
    dock = win.log_dock
    assert dock.objectName() == "log_dock"
    features = dock.features()
    assert not features & QDockWidget.DockWidgetFeature.DockWidgetClosable
    assert features & QDockWidget.DockWidgetFeature.DockWidgetFloatable
    bar = dock.titleBarWidget()
    assert bar is win.log_title_bar
    assert {b.toolTip() for b in bar.findChildren(QToolButton)} == {
        "Copier le journal",
        "Effacer le journal",
        "Détacher le journal",
    }


def test_clear_and_detach(make_window):
    win = make_window()
    win.show()
    win.toggle_log()
    win.log_panel.append("[TEST] ligne")
    assert "ligne" in win.log_panel.toPlainText()
    win.log_title_bar.clear_btn.click()
    assert win.log_panel.toPlainText() == ""

    win.log_title_bar.detach_btn.click()
    assert win.log_dock.isFloating()
    assert win.log_title_bar.detach_btn.toolTip() == "Rattacher le journal"
    win.log_title_bar.detach_btn.click()
    assert not win.log_dock.isFloating()
    assert win.log_title_bar.detach_btn.toolTip() == "Détacher le journal"


def test_reopen_after_hide_reattaches(make_window):
    win = make_window()
    win.show()
    win.toggle_log()
    win.log_title_bar.detach_btn.click()
    assert win.log_dock.isFloating()
    win.log_dock.hide()  # fermeture par le système
    assert win._log_icon_state == "open"
    win.toggle_log()
    assert not win.log_dock.isFloating()
    assert win.log_dock.isVisible()
    assert win._log_icon_state == "close"


def test_width_is_persisted_and_restored(make_window):
    win = make_window()
    assert win.settings.get_ui_option("log_panel_width") == theme.LOG_PANEL_WIDTH
    win.show()
    win.toggle_log()
    win.resizeDocks([win.log_dock], [560], Qt.Orientation.Horizontal)
    QApplication.processEvents()
    win.toggle_log()  # masque : mémorise
    saved = SettingsManager(make_window.path).get_ui_option("log_panel_width")
    assert abs(saved - 560) <= 4

    other = make_window()
    other.show()
    other.toggle_log()
    QApplication.processEvents()
    assert other._log_panel_width() == saved
    assert abs(other.log_dock.width() - saved) <= 8


def test_width_option_is_bounded(tmp_path):
    settings = SettingsManager(str(tmp_path / "s.json"))
    assert settings.set_ui_option("log_panel_width", 700)
    assert not settings.set_ui_option("log_panel_width", 100)
    assert not settings.set_ui_option("log_panel_width", 5000)
    assert not settings.set_ui_option("log_panel_width", True)
    assert not settings.set_ui_option("log_panel_width", "700")
    assert settings.get_ui_option("log_panel_width") == 700


def test_icon_buttons_share_size(make_window):
    win = make_window()
    win.show()
    buttons = [
        win.actions_btn,
        win.log_toggle_btn,
        win.source_status.retry_button,
    ]
    for button in buttons:
        assert button.iconSize().width() == theme.ICON_SIZE
        assert button.iconSize().height() == theme.ICON_SIZE
        assert button.width() == button.height() == theme.ICON_BUTTON_SIZE
        assert button.property("iconButton") is True
        assert not button.icon().isNull()
    assert win.source_status.retry_button.text() == ""
    for button in win.log_title_bar.findChildren(QToolButton):
        assert button.iconSize().width() == theme.ICON_SIZE
        assert button.width() == theme.ICON_BUTTON_SIZE_DOCK
    assert win.table.iconSize().width() == theme.APP_ICON_SIZE


def test_top_bar_controls_have_same_height(make_window):
    win = make_window()
    win.show()
    QApplication.processEvents()
    for widget in (
        win.add_source_btn,
        win.segmented,
        win.log_toggle_btn,
        win.actions_btn,
    ):
        assert widget.height() == theme.CONTROL_HEIGHT
    centers = {
        widget.mapTo(win, widget.rect().center()).y()
        for widget in (win.segmented, win.log_toggle_btn, win.actions_btn)
    }
    assert len(centers) == 1


def test_segmented_group_is_exclusive_and_borderless(make_window):
    win = make_window()
    assert win.view_standard_btn.isChecked()
    win.view_compact_btn.click()
    assert win.view_compact_btn.isChecked()
    assert not win.view_standard_btn.isChecked()
    for button in (win.view_standard_btn, win.view_compact_btn):
        assert button.parentWidget() is win.segmented
        assert button.focusPolicy() == Qt.FocusPolicy.TabFocus
    from app.ui.styles import app_stylesheet

    assert "QFrame#segmented" in app_stylesheet()
    assert "border-left: none" not in app_stylesheet()


@pytest.mark.parametrize(
    "factory",
    [
        icons.menu_icon,
        icons.sidepanel_open_icon,
        icons.sidepanel_close_icon,
        icons.refresh_icon,
        icons.clear_icon,
        icons.detach_icon,
        icons.sliders_icon,
    ],
)
def test_icons_are_hidpi_and_non_empty(qapp, factory):
    icon = factory()
    assert isinstance(icon, QIcon)
    pixmap = icon.pixmap(theme.ICON_SIZE, theme.ICON_SIZE)
    assert not pixmap.isNull()
    assert not pixmap.toImage().isNull()
    assert icon.pixmap(theme.ICON_SIZE).devicePixelRatio() >= 1
    assert icons.sidepanel_open_icon().cacheKey() != icons.sidepanel_close_icon().cacheKey()


@pytest.mark.parametrize("width", [600, 900, 1400])
def test_compact_grid_keeps_name_column(width):
    rect = QRect(0, 0, width, theme.COMPACT_ROW_HEIGHT)
    grid = compact_grid(rect, QFont())
    assert grid["name"].width() >= theme.COMPACT_NAME_MIN
    order = ["icon", "name", "installed", "source", "update"]
    for left, right in zip(order, order[1:]):
        assert grid[left].right() < grid[right].left()
    for zone in grid.values():
        assert zone.width() > 0
        assert rect.contains(zone)
    if width == 1400:
        assert grid["source"].width() == theme.COMPACT_COL_SOURCE
        assert grid["installed"].width() == theme.COMPACT_COL_INSTALLED
    if width == 600:
        assert grid["source"].width() >= theme.COMPACT_MIN_SOURCE
