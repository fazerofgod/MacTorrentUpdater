"""Câblage de la chaîne d'installation dans la fenêtre principale."""

import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QMessageBox

from app.core.settings_manager import SettingsManager
from app.ui import main_window as mw
from install_fakes import (
    PAGE,
    FakeFactory,
    add_rows,
    click,
    drain_and_close,
    fake_aria2,
    make_window,
    pump,
)


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def factory():
    return FakeFactory()


@pytest.fixture
def win(qapp, tmp_path, monkeypatch, factory):
    window = make_window(tmp_path, monkeypatch, factory)
    yield window
    drain_and_close(window, factory)


@pytest.fixture
def boxes(monkeypatch):
    calls = []
    for kind in ("warning", "information"):
        monkeypatch.setattr(
            mw.QMessageBox, kind,
            staticmethod(
                lambda parent, title, text, _k=kind: calls.append(
                    (_k, title, text)
                )
            ),
        )
    return calls


def add_row(win, action):
    row = {
        "name": "Demo",
        "path": "/Applications/Demo.app",
        "version": "1.0",
        "by_provider": {"torrentmac": {"latest_version": "2.0"}},
    }
    win.model.add_rows([row])
    win.model.rows[0]["update_action"] = action
    return win.proxy.mapFromSource(win.model.index(0, 0))


def log_text(win):
    win.log_buffer.flush()
    return win.log_panel.toPlainText()


class FakeWorker(QObject):
    progress = Signal(str, int, int, int)
    finished = Signal()

    def __init__(self, critical=False, stops=True):
        super().__init__()
        self.critical = critical
        self.started = False
        self.cancelled_calls = 0
        self.cancelled = False
        self.stops = stops
        self.wait_calls = []

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled_calls += 1
        self.cancelled = True

    def wait(self, msecs=None):
        self.wait_calls.append(msecs)
        return self.stops


# --- clic « Mettre à jour » ----------------------------------------------------


def ask(monkeypatch, answer):
    """Remplace QMessageBox.question ; retourne la liste des questions posées."""
    asked = []
    monkeypatch.setattr(
        mw.QMessageBox, "question",
        staticmethod(
            lambda parent, title, text, *a: asked.append((title, text))
            or answer
        ),
    )
    return asked


def spy_submit(win, monkeypatch):
    calls = []
    monkeypatch.setattr(
        win.install_manager, "submit",
        lambda *a, **k: calls.append((a, k)) or True,
    )
    return calls


def test_click_without_aria2_declined_explains_and_starts_nothing(
    win, boxes, monkeypatch
):
    index = add_row(win, {"enabled": True, "page_url": PAGE, "version": "2.0"})
    win._set_aria2(None)  # la sonde de démarrage a répondu : absent
    monkeypatch.setattr(
        mw, "find_aria2c", lambda: pytest.fail("pas de sonde synchrone")
    )
    asked = ask(monkeypatch, QMessageBox.No)
    submitted = spy_submit(win, monkeypatch)

    win._on_delegate_update_clicked(index)

    assert submitted == []
    assert win._active_worker is None
    assert asked == [
        ("aria2 requis",
         "aria2 est nécessaire pour mettre à jour. L'installer maintenant ?")
    ]
    (kind, title, text), = boxes
    assert kind == "information"
    assert "Installer aria2" in text
    assert win.provider_delegate.active_row is None


def test_click_without_aria2_accepted_starts_aria2_install_only(
    win, boxes, monkeypatch
):
    index = add_row(win, {"enabled": True, "page_url": PAGE, "version": "2.0"})
    win._set_aria2(None)
    monkeypatch.setattr(
        mw, "find_aria2c", lambda: pytest.fail("pas de sonde synchrone")
    )
    ask(monkeypatch, QMessageBox.Yes)
    started = []
    monkeypatch.setattr(
        win, "_start_worker",
        lambda worker, slot=None, **kw: started.append((worker, kw)),
    )
    submitted = spy_submit(win, monkeypatch)

    win._on_delegate_update_clicked(index)

    assert submitted == []
    (worker, kwargs), = started
    assert isinstance(worker, mw.Aria2InstallWorker)
    assert kwargs == {"indeterminate": True}
    assert boxes == []


def test_click_uses_known_aria2_without_probing(
    win, boxes, monkeypatch, tmp_path
):
    index = add_row(win, {"enabled": True, "page_url": PAGE, "version": "2.0"})
    fake = tmp_path / "aria2c"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    win._set_aria2(fake)
    monkeypatch.setattr(
        mw, "find_aria2c", lambda: pytest.fail("pas de sonde synchrone")
    )
    ask(monkeypatch, QMessageBox.No)
    submitted = spy_submit(win, monkeypatch)

    win._on_delegate_update_clicked(index)

    assert len(submitted) == 1


def test_click_disabled_action_shows_reason(win, boxes, monkeypatch):
    index = add_row(
        win, {"enabled": False, "reason": "Déjà à jour", "page_url": None}
    )
    monkeypatch.setattr(
        mw, "find_aria2c", lambda: pytest.fail("aria2 ne doit pas être testé")
    )

    win._on_delegate_update_clicked(index)

    assert boxes == [("information", "Mise à jour", "Déjà à jour")]
    assert win._active_worker is None


def test_click_invalid_index_does_nothing(win, monkeypatch):
    from PySide6.QtCore import QModelIndex

    submitted = spy_submit(win, monkeypatch)

    win._on_delegate_update_clicked(QModelIndex())

    assert submitted == []


def test_click_submits_to_the_manager_never_to_start_worker(
    win, boxes, monkeypatch, tmp_path, factory
):
    index = add_row(win, {"enabled": True, "page_url": PAGE, "version": "2.0"})
    fake = tmp_path / "aria2c"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    win._set_aria2(fake)
    monkeypatch.setattr(
        win, "_start_worker",
        lambda *a, **k: pytest.fail("une installation n'est pas un worker"),
    )

    win._on_delegate_update_clicked(index)
    pump()

    (worker,) = factory.workers
    assert worker.page_url == PAGE
    assert worker.kwargs["torrents_dir"].parts[-3:] == (
        "data", "downloads", "torrents"
    )
    assert worker.kwargs["work_root"].parts[-3:] == (
        "data", "downloads", "work"
    )
    assert win._active_worker is None
    assert win.install_manager.is_active("path:/Applications/Demo.app")
    assert win.provider_delegate.row_state("path:/Applications/Demo.app") == (
        "progress"
    )
    assert "l'application existante sera remplacée" in log_text(win)


# --- _start_worker / progression -----------------------------------------------


def test_start_worker_connects_custom_progress_slot(win):
    worker = FakeWorker()
    received = []

    win._start_worker(worker, lambda *args: received.append(args))
    worker.progress.emit("msg", 10, 1, 5)

    assert worker.started
    assert received == [("msg", 10, 1, 5)]
    win._worker_finished()


def test_start_worker_default_slot_is_on_progress(win):
    worker = FakeWorker()

    win._start_worker(worker)
    worker.progress.emit("Analyse", 40, 2, 5)

    assert win.progress.value() == 40
    assert "Analyse — 2/5" in win.status_line.text()
    win._worker_finished()


# --- signaux du manager --------------------------------------------------------


def test_manager_stage_and_progress_drive_the_row_pill(win, monkeypatch):
    monkeypatch.setattr(
        mw.install_worker_module, "PROGRESS_LABELS",
        {"download": "Téléchargement", "extract": "Décompressage"},
        raising=False,
    )
    key = "path:/Applications/Demo.app"

    win.install_manager.stage_changed.emit(key, "download", "Étape 2/5")
    win.provider_delegate.set_row_progress(key, 0.0, "x")
    win._on_install_progress(key, 42, "Téléchargement")

    fraction, label = win.provider_delegate.row_progress(key)
    assert fraction == pytest.approx(0.42)
    assert label == "Téléchargement"
    assert win._install_label(key, "extract") == "Décompressage"
    assert win._install_label(key, "inconnue") == "En cours"


# --- fin d'installation --------------------------------------------------------


def test_installed_logs_warnings_once_and_marks_recent(win, monkeypatch):
    add_row(win, {"enabled": True, "page_url": PAGE, "version": "2.0"})
    monkeypatch.setattr(
        mw, "read_app",
        lambda path: {"name": "Demo", "path": str(path), "version": "2.0"},
    )
    key = "path:/Applications/Demo.app"
    win._install_seen[key] = {"Déjà vu"}

    win._on_install_installed(
        key,
        {"installation_id": key, "name": "Demo",
         "path": "/Applications/Demo.app",
         "warnings": ["App ouverte", "Déjà vu"]},
    )

    text = log_text(win)
    assert "App ouverte" in text
    assert "Déjà vu" not in text
    assert key in win._recent_installs
    assert key in win._skip_ids()


def test_recheck_installed_never_crashes(win, monkeypatch):
    def boom(path):
        raise OSError("illisible")

    monkeypatch.setattr(mw, "read_app", boom)

    win._recheck_installed({"path": "/A/Demo.app", "installation_id": "x"})

    assert "Relecture impossible : illisible" in log_text(win)


def test_recheck_installed_updates_local_fields_without_a_worker(
    win, monkeypatch
):
    add_row(win, {"enabled": True, "page_url": PAGE, "version": "2.0"})
    monkeypatch.setattr(
        mw, "read_app",
        lambda path: {"name": "Demo", "path": str(path), "version": "2.0",
                      "latest_version": None},
    )
    monkeypatch.setattr(
        win, "_update_single_row",
        lambda *a: pytest.fail("aucune vérification complète"),
    )

    win._recheck_installed(
        {"installation_id": "path:/Applications/Demo.app",
         "path": "/Applications/Demo.app"}
    )

    row = win.model.rows[0]
    assert row["version"] == "2.0"
    assert row["by_provider"]["torrentmac"]["latest_version"] == "2.0"
    assert win._active_worker is None


def test_install_failed_shows_row_error_and_no_modal(win, boxes):
    key = "path:/Applications/Demo.app"
    add_row(win, {"enabled": True, "page_url": PAGE, "version": "2.0"})

    win._on_install_failed(
        key, "download", "Échec à l'étape 2/5 « Téléchargement » : x"
    )

    assert boxes == []
    assert win.provider_delegate.row_state(key) == "error"
    assert win.provider_delegate.row_error(key) == "x"
    assert "Échec à l'étape 2/5" in log_text(win)
    assert "Demo impossible : x" in win.status_line.text()


# --- fermeture -----------------------------------------------------------------


def test_close_blocked_when_install_is_critical(
    win, boxes, factory, tmp_path
):
    add_rows(win, ["Demo"])
    fake_aria2(win, tmp_path)
    click(win, "Demo")
    (worker,) = factory.workers
    worker.critical = True
    event = Mock()

    win.closeEvent(event)

    event.ignore.assert_called_once()
    assert worker.cancel_calls == 0
    assert boxes[0][1] == "Mise à jour en cours"
    assert (
        "Remplacement en cours : attends la fin avant de fermer."
        in boxes[0][2]
    )


def test_close_scan_worker_asks_cancel_check(win, monkeypatch):
    asked = []
    monkeypatch.setattr(
        mw.QMessageBox, "question",
        staticmethod(
            lambda parent, title, text, *a: asked.append(text) or QMessageBox.No
        ),
    )
    win._active_worker = FakeWorker()
    event = Mock()

    win.closeEvent(event)

    assert asked == [
        "Annuler la vérification et fermer ?\n"
        "Les applications déjà vérifiées sont conservées."
    ]
    event.ignore.assert_called_once()
    win._active_worker = None


def yes(monkeypatch):
    monkeypatch.setattr(
        mw.QMessageBox, "question",
        staticmethod(lambda *a, **k: QMessageBox.Yes),
    )


def test_close_wait_is_bounded_and_close_is_ignored_while_stopping(
    win, monkeypatch
):
    yes(monkeypatch)
    worker = FakeWorker(stops=False)
    win._active_worker = worker
    event = Mock()

    win.closeEvent(event)

    assert worker.cancelled_calls == 1
    assert worker.wait_calls == [mw.CLOSE_WAIT_MS]
    assert mw.CLOSE_WAIT_MS <= 5000
    event.ignore.assert_called_once()
    assert win.status_line.text() == (
        "Annulation en cours : réessaie dans un instant."
    )
    assert win.isEnabled()
    win._active_worker = None


def test_close_proceeds_when_worker_stops_in_time(win, monkeypatch):
    yes(monkeypatch)
    worker = FakeWorker(stops=True)
    win._active_worker = worker
    event = QCloseEvent()

    win.closeEvent(event)

    assert event.isAccepted()
    assert worker.wait_calls == [mw.CLOSE_WAIT_MS]
    win.setEnabled(True)
    win._active_worker = None


def test_close_does_not_ask_again_after_cancel_was_requested(win, monkeypatch):
    monkeypatch.setattr(
        mw.QMessageBox, "question",
        staticmethod(lambda *a, **k: pytest.fail("pas de seconde question")),
    )
    worker = FakeWorker(stops=True)
    worker.cancelled = True
    win._active_worker = worker

    win.closeEvent(QCloseEvent())

    assert worker.wait_calls == [mw.CLOSE_WAIT_MS]
    win.setEnabled(True)
    win._active_worker = None


# --- statut après annulation ---------------------------------------------------


def test_status_says_cancelled_when_nothing_was_installed(win):
    worker = FakeWorker()
    win._active_worker = worker
    worker.cancel()

    win._worker_finished()

    assert win.status_line.text().startswith("Traitement annulé")


def test_status_says_aria2_install_cancelled(win):
    worker = mw.Aria2InstallWorker()
    win._active_worker = worker
    worker.cancel()

    win._worker_finished()

    assert win.status_line.text() == "Installation d'aria2 annulée."


def test_scan_cancellation_message_is_unchanged(win):
    worker = FakeWorker()
    win._active_worker = worker
    worker.cancel()

    win._worker_finished()

    assert win.status_line.text() == (
        "Traitement annulé. Les applications déjà vérifiées sont "
        "conservées dans le cache."
    )


# --- sonde aria2 : jamais synchrone sur le thread UI ---------------------------


def wait_until(condition, timeout=5.0):
    import time
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QApplication.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    return condition()


def test_click_before_startup_probe_answers_probes_off_the_ui_thread(
    win, boxes, monkeypatch
):
    index = add_row(win, {"enabled": True, "page_url": PAGE, "version": "2.0"})
    threads = []
    monkeypatch.setattr(
        mw, "find_aria2c",
        lambda: threads.append(threading.current_thread()) or None,
    )
    asked = ask(monkeypatch, QMessageBox.No)
    assert win._aria2_checked is False

    win._on_delegate_update_clicked(index)  # rien de bloquant ici

    assert threads == [] or threads[0] is not threading.main_thread()
    assert wait_until(lambda: asked)
    assert threads and threads[0] is not threading.main_thread()
    assert asked == [
        ("aria2 requis",
         "aria2 est nécessaire pour mettre à jour. L'installer maintenant ?")
    ]
    assert win._aria2_checked  # résultat négatif conservé pour la session


def test_deferred_click_is_replayed_once_aria2_is_found(
    win, boxes, monkeypatch, tmp_path, factory
):
    index = add_row(win, {"enabled": True, "page_url": PAGE, "version": "2.0"})
    fake = tmp_path / "aria2c"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    monkeypatch.setattr(mw, "find_aria2c", lambda: fake)

    win._on_delegate_update_clicked(index)
    win._on_delegate_update_clicked(index)  # second clic : une seule sonde

    assert wait_until(lambda: factory.workers)
    wait_until(lambda: False, timeout=0.2)
    assert len(factory.workers) == 1


def test_negative_probe_result_is_cached_for_later_clicks(
    win, boxes, monkeypatch
):
    index = add_row(win, {"enabled": True, "page_url": PAGE, "version": "2.0"})
    probes = []
    monkeypatch.setattr(
        mw, "find_aria2c", lambda: probes.append(1) or None
    )
    asked = ask(monkeypatch, QMessageBox.No)

    win._on_delegate_update_clicked(index)
    assert wait_until(lambda: asked)
    win._on_delegate_update_clicked(index)
    win._on_delegate_update_clicked(index)

    assert len(asked) == 3 and probes == [1]


# --- purge au démarrage ---------------------------------------------------------


def test_startup_purges_stale_work_off_the_ui_thread(qapp, tmp_path, monkeypatch):
    seen = {}
    done = threading.Event()

    def purge(work_root):
        seen["root"] = work_root
        seen["thread"] = threading.current_thread()
        done.set()

    monkeypatch.setattr(mw, "purge_stale_work", purge)
    path = str(tmp_path / "settings.json")
    monkeypatch.setattr(
        mw, "SettingsManager", lambda _path: SettingsManager(path)
    )
    provider = SimpleNamespace(name="torrentmac", label="TorrentMac", base_url="")
    monkeypatch.setattr(mw, "build_providers", lambda _cfg: [provider])
    cache = Mock()
    cache.load.return_value = {}

    window = mw.MainWindow(Mock(), SimpleNamespace(providers=[provider]), cache)
    try:
        assert done.wait(5)
        assert seen["root"].parts[-3:] == ("data", "downloads", "work")
        assert seen["thread"] is not threading.main_thread()
    finally:
        window.close()


def test_purge_failure_never_propagates(win, monkeypatch, caplog):
    done = threading.Event()

    def boom(work_root):
        done.set()
        raise OSError("disque")

    monkeypatch.setattr(mw, "purge_stale_work", boom)

    win._purge_stale_downloads()

    assert done.wait(5)


# --- lignes actives parallèles -------------------------------------------------


def test_row_handlers_activate_and_deactivate(win):
    add_row(win, {"enabled": False})
    row = win.model.rows[0]
    key = "path:/Applications/Demo.app"

    win.on_row_started(row)
    assert key in win.provider_delegate._active_ids
    win.on_row_update(0, row)
    assert key not in win.provider_delegate._active_ids

    win.on_row_started(row)
    win.on_item_done(row)
    assert key not in win.provider_delegate._active_ids
