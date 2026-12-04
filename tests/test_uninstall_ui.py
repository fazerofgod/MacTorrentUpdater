"""Désinstallation côté interface (hors écran, sans disque réel ni osascript)."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QDialog, QMessageBox

from app.core import uninstaller as core
from app.core.installation_identity import installation_id
from app.ui.main_window_parts import uninstall_controller as uc
from app.ui.uninstall_dialog import UninstallDialog
from tests.test_ui_light_features import make_window, qapp  # noqa: F401

ROW = {"name": "Foo", "path": "/Applications/Foo.app", "version": "1"}
TRACES = [
    core.Trace(Path("/Applications/Foo.app"), "Application", 1000),
    core.Trace(Path("/Library/Foo"), "Support d'application", 500, True),
]


@pytest.fixture(autouse=True)
def no_real_disk(monkeypatch):
    monkeypatch.setattr(core, "installed_bundle_ids", lambda home=None: set())
    monkeypatch.setattr(core, "installed_groups", lambda *a, **k: set())


def wait(worker):
    worker.wait(5000)
    from PySide6.QtWidgets import QApplication
    QApplication.processEvents()


def test_dialog_lists_and_totals(qapp):
    d = UninstallDialog("Foo", TRACES)
    assert d.tree.topLevelItemCount() == 2 and d.selected() == TRACES
    assert d.total_bytes() == 1500
    assert "admin" in d.tree.topLevelItem(1).text(0)
    d.tree.topLevelItem(1).setCheckState(0, Qt.Unchecked)
    assert d.selected() == TRACES[:1] and d.total_bytes() == 1000
    d.tree.topLevelItem(0).setCheckState(0, Qt.Unchecked)
    assert not d.ok_btn.isEnabled()


def menu_for(win, monkeypatch, row):
    win.model.add_rows([row])
    win.proxy.invalidate()
    menus = []
    monkeypatch.setattr(win, "_exec_menu", lambda m, pos: menus.append(m))
    monkeypatch.setattr(win, "_resolve_view_row",
                        lambda view, index: (win.model, 0, win.model.rows[0]))
    monkeypatch.setattr(win.table, "indexAt", lambda p: win.model.index(0, 1))
    win._show_row_menu(QPoint(1, 1))
    return {a.text(): a for a in menus[0].actions()}


def test_menu_entry_states(make_window, monkeypatch):
    win = make_window()
    acts = menu_for(win, monkeypatch, dict(ROW))
    assert acts["Désinstaller…"].isEnabled()
    win2 = make_window()
    acts = menu_for(win2, monkeypatch, {"name": "Foo", "path": ""})
    assert not acts["Désinstaller…"].isEnabled()
    win3 = make_window()
    monkeypatch.setattr(win3.install_manager, "is_active", lambda k: True)
    acts = menu_for(win3, monkeypatch, dict(ROW))
    assert not acts["Désinstaller…"].isEnabled()


def test_refusal_shows_message(make_window, monkeypatch):
    win = make_window()
    def refuse(path, **kw):
        raise core.UninstallError("Quittez Foo avant de la désinstaller.")
    monkeypatch.setattr(core, "find_traces", refuse)
    box = Mock()
    monkeypatch.setattr(uc.QMessageBox, "warning", box)
    win.uninstaller.start(dict(ROW))
    wait(win.uninstaller._worker)
    box.assert_called_once()
    assert "Quittez Foo" in box.call_args[0][2]
    assert not win.uninstaller.busy


def test_success_removes_row_and_cache(make_window, monkeypatch):
    win = make_window()
    wait(Mock())  # laisse passer le chargement initial du cache (reset du modèle)
    win.model.add_rows([dict(ROW)])
    key = installation_id(ROW)
    assert win._find_row(key) >= 0
    win.cache.load.return_value = {key: {"path": ROW["path"], "name": "Foo"}}
    monkeypatch.setattr(core, "find_traces", lambda path, **kw: TRACES)
    monkeypatch.setattr(core, "move_to_trash",
                        lambda traces: core.TrashResult(trashed=[t.path for t in traces]))
    monkeypatch.setattr(UninstallDialog, "exec", lambda self: QDialog.Accepted)
    win.uninstaller.start(dict(ROW))
    wait(win.uninstaller._worker)           # recherche
    wait(win.uninstaller._worker)           # corbeille
    assert win._find_row(key) < 0
    saved = win.cache.save.call_args[0][0]
    assert key not in saved
    assert "désinstallée (2 éléments" in win.status_line.text()


def test_partial_failure_keeps_row(make_window, monkeypatch):
    win = make_window()
    wait(Mock())  # laisse passer le chargement initial du cache (reset du modèle)
    win.model.add_rows([dict(ROW)])
    monkeypatch.setattr(core, "find_traces", lambda path, **kw: TRACES)
    monkeypatch.setattr(core, "move_to_trash", lambda traces: core.TrashResult(
        trashed=[TRACES[1].path], failed=[(TRACES[0].path, "Autorisation refusée")]))
    monkeypatch.setattr(UninstallDialog, "exec", lambda self: QDialog.Accepted)
    box = Mock()
    monkeypatch.setattr(uc.QMessageBox, "warning", box)
    win.uninstaller.start(dict(ROW))
    wait(win.uninstaller._worker)
    wait(win.uninstaller._worker)
    box.assert_called_once()
    assert win._find_row(installation_id(ROW)) >= 0


def test_cancel_dialog_does_nothing(make_window, monkeypatch):
    win = make_window()
    monkeypatch.setattr(core, "find_traces", lambda path, **kw: TRACES)
    trash = Mock()
    monkeypatch.setattr(core, "move_to_trash", trash)
    monkeypatch.setattr(UninstallDialog, "exec", lambda self: QDialog.Rejected)
    win.uninstaller.start(dict(ROW))
    wait(win.uninstaller._worker)
    trash.assert_not_called()
    assert not win.uninstaller.busy


def test_status_reset_on_refusal_and_cancel(make_window, monkeypatch):
    win = make_window()
    monkeypatch.setattr(uc.QMessageBox, "warning", Mock())
    monkeypatch.setattr(core, "find_traces", Mock(side_effect=core.UninstallError("non")))
    win.uninstaller.start(dict(ROW))
    assert "Recherche" in win.status_line.text()
    wait(win.uninstaller._worker)
    assert win.status_line.text() == ""
    monkeypatch.setattr(core, "find_traces", lambda path, **kw: TRACES)
    monkeypatch.setattr(UninstallDialog, "exec", lambda self: QDialog.Rejected)
    win.uninstaller.start(dict(ROW))
    wait(win.uninstaller._worker)
    assert win.status_line.text() == ""


def test_trailing_slash_path_still_removes_row(make_window, monkeypatch):
    win = make_window()
    wait(Mock())
    row = dict(ROW, path=ROW["path"] + "/")
    win.model.add_rows([row])
    win.uninstaller._on_done(row, "Foo", core.TrashResult(trashed=[Path(ROW["path"])]))
    assert win._find_row(installation_id(row)) < 0


def test_menu_disabled_while_worker_busy(make_window, monkeypatch):
    win = make_window()
    win._active_worker = object()
    acts = menu_for(win, monkeypatch, dict(ROW))
    assert not acts["Désinstaller…"].isEnabled()
    win._active_worker = None


def test_close_waits_for_uninstall_thread(make_window, monkeypatch):
    win = make_window()
    monkeypatch.setattr(win.uninstaller, "shutdown", lambda ms: False)
    info = Mock()
    monkeypatch.setattr("app.ui.main_window.QMessageBox.information", info)
    event = Mock()
    win.closeEvent(event)
    event.ignore.assert_called_once()
    info.assert_called_once()
