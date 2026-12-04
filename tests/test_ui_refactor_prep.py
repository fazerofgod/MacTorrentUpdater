"""Préparation du mode Recherche : refactor UI sans changement de comportement."""

import pytest
from PySide6.QtCore import QModelIndex, QPoint, QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QStyleOptionViewItem,
    QWidget,
)

from app.ui import theme
from app.ui.main_window_parts.results_table import build_results_table
from app.ui.main_window_parts.segmented import build_segmented
from app.ui.provider_cell_delegate import ProviderCellDelegate
from app.ui.row_key import is_search_key, row_key, search_row_key
from app.ui.table_model import ApplicationTableModel
from tests.install_fakes import (
    add_rows,
    drain_and_close,
    make_window,
    pump,
    proxy_index,
)

CELL = QRect(0, 0, 125, 60)
PAGE = "https://www.torrentmac.net/app-1/"
TORRENT = "https://www.torrentmac.net/files/app.torrent"


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def torrent_model():
    model = ApplicationTableModel()
    model.add_rows([{
        "name": "Demo",
        "path": "/Applications/Demo.app",
        "version": "1.0",
        "by_provider": {
            "torrentmac": {
                "latest_version": "2.0",
                "update_url": PAGE,
                "torrent_url": TORRENT,
            }
        },
    }])
    return model


def paint_update(delegate, model):
    image = QImage(CELL.size(), QImage.Format_ARGB32)
    image.fill(QColor(theme.BG_SURFACE))
    option = QStyleOptionViewItem()
    option.rect = QRect(CELL)
    option.font = QApplication.font()
    painter = QPainter(image)
    try:
        index = model.index(0, model.torrent_column)
        delegate._paint_update(painter, option, index, index.data(Qt.UserRole))
    finally:
        painter.end()
    return image


# --- delegate : action_label ---------------------------------------------


def test_action_label_default_and_override(qapp):
    assert ProviderCellDelegate().action_label == "Mettre à jour"
    assert ProviderCellDelegate.UPDATE_LABEL == "Mettre à jour"
    assert ProviderCellDelegate(action_label=None).action_label == (
        ProviderCellDelegate.UPDATE_LABEL
    )
    assert ProviderCellDelegate(action_label="Installer").action_label == (
        "Installer"
    )


def test_action_label_is_painted_and_hit_unchanged(qapp):
    model = torrent_model()
    default = paint_update(ProviderCellDelegate(), model)
    again = paint_update(ProviderCellDelegate(), model)
    install = paint_update(ProviderCellDelegate(action_label="Installer"), model)
    assert default == again
    assert default != install  # le libellé est bien celui de l'instance

    index = model.index(0, model.torrent_column)
    delegate = ProviderCellDelegate(action_label="Installer")
    assert delegate.hit_action(
        index, CELL, CELL.center(), QApplication.font()
    ) == ("update", None)
    assert delegate.hit_action(
        index, CELL, QPoint(1, 1), QApplication.font()
    ) == (None, None)


# --- build_segmented -----------------------------------------------------


def test_build_segmented_exclusive_checkable(qapp):
    parent = QWidget()
    frame, group, buttons = build_segmented(
        parent, [("a", "A"), ("b", "B"), ("c", "C")]
    )
    assert frame.objectName() == "segmented"
    assert list(buttons) == ["a", "b", "c"]
    assert group.exclusive()
    assert [b.objectName() for b in buttons.values()] == [
        "segment_left", "segment_mid", "segment_right",
    ]
    assert all(b.isCheckable() for b in buttons.values())
    assert [b.text() for b in buttons.values()] == ["A", "B", "C"]

    buttons["a"].setChecked(True)
    buttons["b"].click()
    assert [b.isChecked() for b in buttons.values()] == [False, True, False]
    buttons["c"].click()
    assert [b.isChecked() for b in buttons.values()] == [False, False, True]


def test_build_segmented_prefix(qapp):
    frame, _group, buttons = build_segmented(
        QWidget(), [("u", "Updates"), ("s", "Search")], object_prefix="mode"
    )
    assert buttons["u"].objectName() == "mode_left"
    assert buttons["s"].objectName() == "mode_right"
    assert frame.findChild(QWidget, "mode_sep") is not None


# --- build_results_table -------------------------------------------------


def test_build_results_table_setup(qapp):
    from app.ui.filter_model import ApplicationFilterModel

    model = ApplicationTableModel()
    proxy = ApplicationFilterModel()
    proxy.setSourceModel(model)
    delegate = ProviderCellDelegate()
    table = build_results_table(None, model, proxy, delegate)
    assert table.model() is proxy
    assert table.itemDelegate() is delegate
    assert table.isSortingEnabled()
    assert table.selectionBehavior() == (
        QAbstractItemView.SelectionBehavior.SelectRows
    )
    assert table.selectionMode() == (
        QAbstractItemView.SelectionMode.ExtendedSelection
    )
    assert table.editTriggers() == QAbstractItemView.EditTrigger.NoEditTriggers
    assert not table.verticalHeader().isVisible()
    assert table.verticalHeader().defaultSectionSize() == theme.ROW_HEIGHT


# --- row_key -------------------------------------------------------------


def test_search_row_key_stable_and_prefixed():
    url = "https://www.example.com/app/Demo/"
    key = search_row_key("torrentmac", url)
    assert key == search_row_key("torrentmac", url)
    assert key.startswith("search:torrentmac:")
    digest = key.rsplit(":", 1)[1]
    assert len(digest) == 16 and int(digest, 16) >= 0
    # URL normalisée : schéma, casse de l'hôte, "/" final, fragment ignorés.
    assert key == search_row_key(
        "torrentmac", "http://WWW.Example.com/app/Demo#frag"
    )
    assert key != search_row_key("torrentmac", "https://www.example.com/other")
    assert key.split(":")[1] == "torrentmac"
    assert search_row_key("c411", url) != key


def test_is_search_key():
    assert is_search_key(search_row_key("p", "x"))
    assert not is_search_key("path:/Applications/Demo.app")
    assert not is_search_key(None)
    assert not is_search_key("")


def test_row_key_helper():
    assert row_key({"installation_id": "search:p:abc"}) == "search:p:abc"
    assert row_key({"path": "/Applications/A.app"}) == "path:/Applications/A.app"
    assert row_key({"name": "sans chemin"}) is None
    assert ProviderCellDelegate._row_key({"name": "x"}) is None


# --- tolérance aux lignes `search:` ---------------------------------------


def test_filter_and_display_order_tolerate_search_rows(qapp):
    from app.ui.display_order import visible_installation_ids
    from app.ui.filter_model import ApplicationFilterModel

    key = search_row_key("torrentmac", "https://x.test/a")
    model = ApplicationTableModel()
    model.add_rows([{"name": "Sans chemin", "installation_id": key}])
    proxy = ApplicationFilterModel()
    proxy.setSourceModel(model)
    row = model.rows[0]
    assert not proxy.is_hidden_row({"name": "Sans chemin"})  # pas de clé
    assert not proxy.is_hidden_row(row)
    proxy.set_hidden_installations([key])
    assert proxy.is_hidden_row(row)
    proxy.set_hidden_installations([])
    assert visible_installation_ids(proxy, model) == [key]


# --- MainWindow._resolve_view_row ----------------------------------------


def test_resolve_view_row_on_main_table(tmp_path, monkeypatch, qapp):
    window = make_window(tmp_path, monkeypatch)
    try:
        add_rows(window, ["Alpha", "Beta"])
        pump()
        # Le tableau de Search y est aussi enregistré (mode Search).
        assert window._result_views[window.table] == (
            window.proxy, window.model
        )
        assert set(window._result_views) == {
            window.table, window.search_page.table
        }
        index = proxy_index(window, 1)
        model, source_row, row = window._resolve_view_row(window.table, index)
        assert model is window.model
        assert source_row == 1
        assert row is window.model.rows[1]
        assert row["name"] == "Beta"

        assert window._resolve_view_row(window.table, QModelIndex()) is None
        assert window._resolve_view_row(QWidget(), index) is None
    finally:
        drain_and_close(window)
