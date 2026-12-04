"""Doublures partagées par les tests de câblage des mises à jour parallèles."""

import time
from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from app.core.settings_manager import SettingsManager
from app.ui import main_window as mw

PAGE = "https://torrentmac.net/demo/"


def pump(times=3):
    """Livre les signaux en file (relais du manager, minuteries à 0 ms)."""
    for _ in range(times):
        QApplication.processEvents()


def wait_until(condition, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QApplication.processEvents()
        if condition():
            return True
        time.sleep(0.005)
    return condition()


class FakeInstallWorker(QObject):
    """Même interface que AppInstallWorker, pilotée à la main par le test."""

    progress = Signal(str, int, int, int)
    stage_changed = Signal(str, str)
    installed = Signal(dict)
    failed = Signal(str, str)
    event = Signal(str, str, str)
    finished = Signal()

    def __init__(self, row, page_url, **kwargs):
        super().__init__()
        self.row = row
        self.page_url = page_url
        self.kwargs = kwargs
        self.critical = False
        self.cancelled = False
        self.started = False
        self.cancel_calls = 0
        self.wait_calls = []
        self.wait_result = True
        self.wait_delay = 0.0
        self.app_name = str(row.get("display_name") or row.get("name") or "")

    def start(self):
        self.started = True

    def cancel(self):
        self.cancel_calls += 1
        self.cancelled = True

    def wait(self, msecs=None):
        self.wait_calls.append(msecs)
        if self.wait_delay:
            time.sleep(self.wait_delay)
        return self.wait_result

    def isRunning(self):
        return False

    # -- pilotage ---------------------------------------------------------

    def stage(self, key, text=""):
        self.stage_changed.emit(key, text or key)
        pump()

    def advance(self, percent, message="..."):
        self.progress.emit(message, percent, 1, 5)
        pump()

    def succeed(self, path=None, warnings=()):
        self.installed.emit(
            {
                "installation_id": self.row.get("installation_id"),
                "name": self.row.get("name"),
                "path": path or self.row["path"],
                "page_url": self.page_url,
                "warnings": list(warnings),
            }
        )
        pump()

    def fail(self, stage_key, message):
        self.failed.emit(stage_key, message)
        pump()

    def end(self):
        self.finished.emit()
        pump()


class FakeFactory:
    """`worker_factory` du manager : mémorise les workers créés."""

    def __init__(self):
        self.workers = []

    def __call__(self, row, page_url, **kwargs):
        worker = FakeInstallWorker(row, page_url, **kwargs)
        self.workers.append(worker)
        return worker

    def by_name(self, name):
        return next(w for w in self.workers if w.row.get("name") == name)


class FakeBatchWorker(QObject):
    """Worker de scan/vérification factice (signaux du vrai worker)."""

    progress = Signal(str, int, int, int)
    row_started = Signal(dict)
    item_done = Signal(dict)
    row_update = Signal(int, dict)
    done = Signal(object)
    log = Signal(object)
    finished = Signal()

    instances = []

    def __init__(self, *args, **kwargs):
        super().__init__()
        self.args = args
        self.kwargs = kwargs
        self.started = False
        self.cancelled = False
        self.cancel_calls = 0
        self.wait_calls = []
        self.wait_result = True
        self.wait_delay = 0.0
        FakeBatchWorker.instances.append(self)

    def start(self):
        self.started = True

    def cancel(self):
        self.cancel_calls += 1
        self.cancelled = True

    def wait(self, msecs=None):
        self.wait_calls.append(msecs)
        if self.wait_delay:
            time.sleep(self.wait_delay)
        return self.wait_result

    def finish(self):
        self.finished.emit()
        pump()


def make_window(tmp_path, monkeypatch, factory=None):
    """MainWindow isolée (réglages temporaires, une source, cache factice)."""
    path = str(tmp_path / "settings.json")
    monkeypatch.setattr(
        mw, "SettingsManager", lambda _path: SettingsManager(path)
    )
    provider = SimpleNamespace(
        name="torrentmac", label="TorrentMac", base_url=""
    )
    monkeypatch.setattr(mw, "build_providers", lambda _cfg: [provider])
    # Jamais de lecture du vrai dossier Applications après une installation.
    monkeypatch.setattr(
        mw, "read_app",
        lambda p: {"name": str(p).rsplit("/", 1)[-1][:-4], "path": str(p),
                   "version": "2.0"},
    )
    cache = Mock()
    cache.load.return_value = {}
    scanner = Mock()
    # Le mode Search ne liste jamais le vrai dossier Applications.
    scanner.applications_dir = tmp_path / "Applications"
    window = mw.MainWindow(
        scanner, SimpleNamespace(providers=[provider]), cache
    )
    pump()
    window._ensure_provider_columns()
    if factory is not None:
        window.install_manager._worker_factory = factory
    return window


def drain_and_close(window, factory=None):
    """Termine les doublures encore actives puis ferme sans dialogue."""
    # La file est vidée d'abord : terminer un worker n'en démarre pas un autre.
    window.install_manager.shutdown(0)
    for worker in list(getattr(factory, "workers", [])):
        if not isValid(worker):  # déjà libérée par le manager (deleteLater)
            continue
        worker.cancelled = True
        worker.finished.emit()
    pump()
    active = window._active_worker
    if active is not None and hasattr(active, "finished"):
        window._worker_finished()
    window._active_worker = None
    window.provider_delegate.set_active_row(None)
    window.close()


def demo_row(name, *, version="1.0", enabled=True):
    return {
        "name": name,
        "path": f"/Applications/{name}.app",
        "version": version,
        "installation_id": f"path:/Applications/{name}.app",
        "by_provider": {"torrentmac": {"latest_version": "2.0"}},
    }


def key_of(name):
    return f"path:/Applications/{name}.app"


def add_rows(window, names, *, enabled=True):
    """Ajoute des lignes avec une action de mise à jour active."""
    rows = [demo_row(name) for name in names]
    window.model.add_rows(rows)
    for position in range(len(window.model.rows)):
        window.model.rows[position]["update_action"] = {
            "enabled": enabled,
            "page_url": PAGE,
            "version": "2.0",
        }
    return rows


def proxy_index(window, source_row, column=1):
    return window.proxy.mapFromSource(window.model.index(source_row, column))


def fake_aria2(window, tmp_path):
    path = tmp_path / "aria2c"
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    window._set_aria2(path)
    return path


def click(window, name):
    position = window._find_row(key_of(name))
    window._on_delegate_update_clicked(proxy_index(window, position))
    pump()
