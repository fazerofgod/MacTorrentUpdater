"""InstallManager : file, concurrence bornée, isolation par clé, verrous."""

import threading
import time
from collections import namedtuple
from pathlib import Path

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from app.core.aria2_client import Aria2Error
from app.core.settings_manager import (
    UI_INT_RANGES,
    UI_OPTION_DEFAULTS,
    SettingsManager,
)
from app.ui.install_manager import (
    REPAIR_CANCELLED_WARNING,
    DiskLedger,
    InstallManager,
    TargetLocks,
    acquire_polling,
)
from app.ui.install_worker import InstallSteps

Usage = namedtuple("Usage", "total used free")
GB = 2**30


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def pump(qapp, condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not condition():
        qapp.processEvents()
        if time.monotonic() > deadline:
            raise AssertionError("condition non atteinte")
        time.sleep(0.002)
    qapp.processEvents()


# -- faux worker ---------------------------------------------------------------


class FakeWorker(QObject):
    progress = Signal(str, int, int, int)
    stage_changed = Signal(str, str)
    installed = Signal(dict)
    failed = Signal(str, str)
    event = Signal(str, str, str)
    finished = Signal()

    def __init__(self, row, page_url, *, steps=None, **kwargs):
        super().__init__()
        self.row = row
        self.page_url = page_url
        self.steps = steps
        self.kwargs = kwargs
        self.installation_id = row.get("installation_id")
        self.app_name = row.get("name", "")
        self.critical = False
        self._cancelled = False
        self.start_count = 0
        self.wait_calls = []
        self.wait_cost_ms = 0
        self.running = False

    # API QThread utilisée par le manager
    def start(self):
        self.start_count += 1
        self.running = True

    def cancel(self):
        self._cancelled = True

    @property
    def cancelled(self):
        return self._cancelled

    def isRunning(self):
        return False

    def wait(self, ms):
        self.wait_calls.append(ms)
        return self.wait_cost_ms <= ms

    # pilotage par le test
    def ok(self, **info):
        self.installed.emit({"installation_id": self.installation_id, **info})
        self.finished.emit()

    def fail(self, stage="download", message="boom"):
        self.failed.emit(stage, message)
        self.finished.emit()

    def end(self):
        self.finished.emit()


class Env:
    def __init__(self, qapp, tmp_path, cap=2, **manager_kwargs):
        self.qapp = qapp
        self.tmp = tmp_path
        self.cap = cap
        self.workers = {}
        self.log = []
        self.manager = InstallManager(
            max_parallel=lambda: self.cap,
            worker_factory=self.factory,
            steps_factory=manager_kwargs.pop("steps_factory", InstallSteps),
            **manager_kwargs,
        )
        m = self.manager
        m.queued.connect(lambda k: self.log.append(("queued", k)))
        m.started.connect(lambda k: self.log.append(("started", k)))
        m.stage_changed.connect(lambda *a: self.log.append(("stage", *a)))
        m.progress.connect(lambda *a: self.log.append(("progress", *a)))
        m.installed.connect(lambda k, i: self.log.append(("installed", k, i)))
        m.failed.connect(lambda *a: self.log.append(("failed", *a)))
        m.cancelled.connect(lambda k: self.log.append(("cancelled", k)))
        m.event.connect(lambda *a: self.log.append(("event", *a)))
        m.finished.connect(lambda k: self.log.append(("finished", k)))
        m.idle.connect(lambda: self.log.append(("idle",)))

    def factory(self, row, page_url, **kwargs):
        worker = FakeWorker(row, page_url, **kwargs)
        self.workers[row["installation_id"]] = worker
        return worker

    def submit(self, key, **kwargs):
        return self.manager.submit(
            key,
            {"name": key.upper(), "installation_id": key},
            "https://example.test/" + key,
            torrents_dir=self.tmp / "t",
            work_root=self.tmp / "w",
            **kwargs,
        )

    def events(self, name):
        return [e for e in self.log if e[0] == name]

    def flush(self):
        self.qapp.processEvents()


@pytest.fixture
def env(qapp, tmp_path):
    return Env(qapp, tmp_path)


# -- concurrence et file ---------------------------------------------------------


def test_cap_and_fifo_order(env):
    for key in "abcd":
        assert env.submit(key)
    assert env.manager.running_keys() == ["a", "b"]
    assert env.manager.queued_keys() == ["c", "d"]
    assert env.events("queued") == [("queued", "c"), ("queued", "d")]
    assert env.events("started") == [("started", "a"), ("started", "b")]

    env.workers["a"].ok()
    pump(env.qapp, lambda: "c" in env.manager.running_keys())
    assert env.manager.running_keys() == ["b", "c"]
    assert len(env.manager.running_keys()) <= 2

    env.workers["b"].ok()
    pump(env.qapp, lambda: "d" in env.manager.running_keys())
    assert [e[1] for e in env.events("started")] == ["a", "b", "c", "d"]
    assert env.manager.queued_keys() == []


def test_immediate_start_does_not_emit_queued(env):
    env.submit("a")
    assert env.events("queued") == []
    assert env.workers["a"].start_count == 1


def test_duplicate_key_is_refused_while_active(env):
    assert env.submit("a")
    assert not env.submit("a")  # en cours
    env.submit("b")
    env.submit("c")
    assert not env.submit("c")  # en file
    assert len(env.workers) == 2 and env.manager.queued_keys() == ["c"]
    env.workers["a"].ok()
    pump(env.qapp, lambda: "a" not in env.manager.running_keys())
    assert env.submit("a")  # de nouveau possible


def test_factory_receives_paths_and_optional_applications_dir(env, tmp_path):
    env.submit("a", applications_dir=tmp_path / "Apps")
    env.submit("b")
    assert env.workers["a"].kwargs["applications_dir"] == tmp_path / "Apps"
    assert "applications_dir" not in env.workers["b"].kwargs
    assert env.workers["a"].kwargs["torrents_dir"] == tmp_path / "t"
    assert env.workers["a"].kwargs["work_root"] == tmp_path / "w"


def test_max_parallel_callable_is_reread_at_runtime(env):
    env.cap = 1
    env.submit("a")
    env.submit("b")
    env.submit("c")
    assert env.manager.running_keys() == ["a"]
    env.cap = 3
    env.manager.pump()
    assert env.manager.running_keys() == ["a", "b", "c"]
    # baisser le plafond n'interrompt personne ; il s'applique aux suivants
    env.cap = 1
    env.submit("d")
    assert env.manager.queued_keys() == ["d"]
    for key in "abc":
        env.workers[key].ok()
    pump(env.qapp, lambda: env.manager.running_keys() == ["d"])


def test_unreadable_or_zero_cap_falls_back_to_one(qapp, tmp_path):
    env = Env(qapp, tmp_path, cap=0)
    env.submit("a")
    env.submit("b")
    assert env.manager.running_keys() == ["a"]
    env.cap = "n'importe quoi"
    env.manager.pump()
    assert env.manager.running_keys() == ["a"]


# -- annulation ------------------------------------------------------------------------


def test_cancel_queued_removes_it_and_emits_signals(env):
    for key in "abc":
        env.submit(key)
    env.manager.cancel("c")
    assert env.manager.queued_keys() == []
    assert ("cancelled", "c") in env.log
    assert env.log.index(("cancelled", "c")) < env.log.index(("finished", "c"))
    assert "c" not in env.workers
    assert env.manager.state("c")["status"] == "cancelled"
    env.workers["a"].ok()
    env.workers["b"].ok()
    pump(env.qapp, lambda: env.events("idle"))
    assert "c" not in env.workers  # jamais démarré


def test_cancel_running_calls_worker_then_reports_cancelled(env):
    env.submit("a")
    env.manager.cancel("a")
    assert env.workers["a"].cancelled
    assert env.manager.is_active("a")  # jusqu'à la fin du worker
    env.workers["a"].end()
    pump(env.qapp, lambda: env.events("cancelled"))
    assert ("finished", "a") in env.log
    assert env.manager.state("a")["status"] == "cancelled"
    assert not env.manager.is_active("a")


def test_cancel_all(env):
    for key in "abc":
        env.submit(key)
    env.manager.cancel()
    assert env.workers["a"].cancelled and env.workers["b"].cancelled
    assert env.manager.queued_keys() == []
    for key in "ab":
        env.workers[key].end()
    pump(env.qapp, lambda: len(env.events("cancelled")) == 3)
    assert len(env.events("idle")) == 1


# -- isolation -----------------------------------------------------------------------------


def test_failing_worker_does_not_affect_others(env):
    env.submit("a")
    env.submit("b")
    env.submit("c")
    env.workers["a"].fail("download", "Échec à l'étape 2")
    pump(env.qapp, lambda: "c" in env.manager.running_keys())
    assert ("failed", "a", "download", "Échec à l'étape 2") in env.log
    assert env.manager.state("a")["status"] == "failed"
    assert env.manager.state("a")["error"] == "Échec à l'étape 2"
    assert env.manager.state("b")["status"] == "running"
    env.workers["b"].progress.emit("x", 40, 2, 5)
    env.workers["b"].ok()
    pump(env.qapp, lambda: env.manager.state("b")["status"] == "done")
    assert env.manager.state("b")["error"] is None


def test_worker_without_terminal_signal_becomes_failed(env):
    env.submit("a")
    env.workers["a"].end()
    pump(env.qapp, lambda: env.events("failed"))
    assert env.manager.state("a")["status"] == "failed"
    assert ("finished", "a") in env.log


def test_factory_crash_becomes_failed_and_queue_goes_on(qapp, tmp_path):
    calls = []

    def factory(row, page_url, **kwargs):
        calls.append(row["installation_id"])
        if row["installation_id"] == "a":
            raise RuntimeError("secret interne")
        return FakeWorker(row, page_url, **kwargs)

    manager = InstallManager(max_parallel=lambda: 1, worker_factory=factory)
    seen = []
    manager.failed.connect(lambda *a: seen.append(a))
    manager.started.connect(lambda k: seen.append(("started", k)))
    for key in "ab":
        manager.submit(
            key, {"name": key, "installation_id": key}, "u",
            torrents_dir=tmp_path, work_root=tmp_path,
        )
    assert seen[0][0] == "a" and "secret interne" not in seen[0][2]
    assert manager.running_keys() == ["b"]
    assert manager.state("a")["status"] == "failed"


def test_keyed_signals_and_state_never_cross(env):
    env.submit("a")
    env.submit("b")
    wa, wb = env.workers["a"], env.workers["b"]
    wa.stage_changed.emit("download", "Étape 2/5 : Téléchargement")
    wa.progress.emit("dl", 30, 2, 5)
    wb.stage_changed.emit("extract", "Étape 3/5 : Décompressage")
    wb.progress.emit("ex", 80, 3, 5)
    pump(env.qapp, lambda: len(env.events("progress")) == 2)

    assert env.manager.state("a") == {
        "percent": 30, "stage_key": "download", "label": "Téléchargement",
        "message": "dl", "status": "running", "error": None,
    }
    assert env.manager.state("b")["percent"] == 80
    assert env.manager.state("b")["stage_key"] == "extract"
    assert env.manager.state("b")["label"] == "Décompressage"
    assert ("progress", "a", 30, "Téléchargement") in env.log
    assert ("progress", "b", 80, "Décompressage") in env.log
    assert ("stage", "a", "download", "Étape 2/5 : Téléchargement") in env.log

    wb.stage_changed.emit("reextract", "Étape 3/5 : Re-décompressage")
    wb.progress.emit("re", 85, 3, 5)
    pump(env.qapp, lambda: env.manager.state("b")["percent"] == 85)
    assert env.manager.state("b")["label"] == "Re-décompressage"
    assert env.manager.state("a")["percent"] == 30


def test_unknown_stage_label_defaults_to_en_cours(env):
    env.submit("a")
    env.workers["a"].progress.emit("x", 5, 1, 5)
    pump(env.qapp, lambda: env.events("progress"))
    assert env.events("progress")[0] == ("progress", "a", 5, "En cours")


def test_installed_carries_key_and_info(env):
    env.submit("a")
    env.workers["a"].ok(path="/Applications/A.app")
    pump(env.qapp, lambda: env.events("finished"))
    installed = env.events("installed")[0]
    assert installed[1] == "a" and installed[2]["path"] == "/Applications/A.app"
    assert env.manager.state("a")["status"] == "done"
    assert env.manager.state("a")["percent"] == 100
    assert env.log.index(installed) < env.log.index(("finished", "a"))


def test_idle_is_emitted_once_when_everything_is_done(env):
    for key in "abc":
        env.submit(key)
    for key in "abc":
        if key in env.workers and env.workers[key].start_count:
            env.workers[key].ok()
        pump(env.qapp, lambda k=key: not env.manager.is_active(k) or k == "c")
    env.workers["c"].ok()
    pump(env.qapp, lambda: env.events("idle"))
    env.flush()
    assert len(env.events("idle")) == 1
    assert env.manager.active_keys() == []
    env.submit("d")
    env.workers["d"].ok()
    pump(env.qapp, lambda: len(env.events("idle")) == 2)


def test_event_signal_contents(env):
    env.submit("a")
    env.workers["a"].event.emit("WARN", "install", "App ouverte")
    pump(env.qapp, lambda: env.events("event"))
    assert env.events("event")[0] == (
        "event", "a", "A", "WARN", "install", "App ouverte"
    )


def test_queued_event_is_emitted_for_waiting_jobs(env):
    env.cap = 1
    env.submit("a")
    env.submit("b")
    pump(env.qapp, lambda: env.events("event"))
    key, name, level, stage, message = env.events("event")[0][1:]
    assert (key, name, level) == ("b", "B", "INFO")
    assert "attente" in message.lower()


def test_critical_keys(env):
    env.submit("a")
    env.submit("b")
    assert env.manager.critical_keys() == [] and not env.manager.any_critical()
    env.workers["b"].critical = True
    assert env.manager.critical_keys() == ["b"]
    assert env.manager.any_critical()


def test_state_unknown_key_and_forget(env):
    assert env.manager.state("zz") is None
    env.submit("a")
    state = env.manager.state("a")
    state["percent"] = 99  # copie
    assert env.manager.state("a")["percent"] == 0
    env.workers["a"].ok()
    pump(env.qapp, lambda: not env.manager.is_active("a"))
    env.manager.forget("a")
    assert env.manager.state("a") is None


def test_no_reference_leak_after_finish(env):
    env.submit("a")
    env.workers["a"].ok()
    pump(env.qapp, lambda: not env.manager.is_active("a"))
    assert env.manager._running == {}
    assert env.manager.children() == []  # relais détruit (deleteLater)
    # le relais est supprimé au prochain tour de la boucle d'événements
    from PySide6.QtCore import QCoreApplication, QEvent

    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert env.manager.children() == []


# -- attente globale et arrêt -------------------------------------------------------------


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def test_wait_all_uses_one_global_deadline(qapp, tmp_path):
    clock = FakeClock()
    env = Env(qapp, tmp_path, cap=3, clock=clock)
    for key in "abc":
        env.submit(key)
    for worker in env.workers.values():
        def wait(ms, worker=worker):
            worker.wait_calls.append(ms)
            clock.now += 0.3  # chaque attente consomme 300 ms
            return False

        worker.wait = wait

    assert env.manager.wait_all(500) is False
    calls = [env.workers[k].wait_calls[0] for k in "abc"]
    assert calls[0] == 500
    assert calls[1] == pytest.approx(200, abs=1)
    assert calls[2] == 0
    assert sum(1 for c in calls if c > 0) == 2


def test_wait_all_true_when_workers_finish(env):
    env.submit("a")
    assert env.manager.wait_all(1000) is True
    assert env.workers["a"].wait_calls == [pytest.approx(1000, abs=5)]


def test_shutdown_cancels_everything_and_refuses_new_work(env):
    for key in "abc":
        env.submit(key)
    assert env.manager.shutdown(500) is True
    assert env.workers["a"].cancelled and env.workers["b"].cancelled
    assert env.manager.queued_keys() == []
    assert ("cancelled", "c") in env.log
    assert not env.submit("z")


# -- DiskLedger ------------------------------------------------------------------------------


def test_disk_ledger_accounts_for_other_installs():
    ledger = DiskLedger(margin=GB // 4)
    ledger.reserve("a", 5 * GB, 10 * GB)
    ledger.reserve("b", 4 * GB, 10 * GB)
    assert ledger.total_reserved() == 9 * GB
    with pytest.raises(Aria2Error, match="Espace disque insuffisant en parallèle"):
        ledger.reserve("c", 1 * GB, 10 * GB)
    assert ledger.reserved("c") == 0  # échec : rien de noté
    ledger.release("a")
    ledger.reserve("c", 1 * GB, 10 * GB)
    assert ledger.total_reserved() == 5 * GB


def test_disk_ledger_same_key_replaces_and_release_is_idempotent():
    ledger = DiskLedger(margin=0)
    ledger.reserve("a", 6 * GB, 10 * GB)
    ledger.reserve("a", 7 * GB, 10 * GB)  # ne se compte pas deux fois
    assert ledger.reserved("a") == 7 * GB
    ledger.release("a")
    ledger.release("a")
    assert ledger.total_reserved() == 0


def test_disk_ledger_is_thread_safe():
    ledger = DiskLedger(margin=0)
    ok = []

    def grab(key):
        try:
            ledger.reserve(key, 3 * GB, 10 * GB)
            ok.append(key)
        except Aria2Error:
            pass

    threads = [threading.Thread(target=grab, args=(f"k{i}",)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(ok) == 3  # 3 x 3 Go <= 10 Go, jamais plus
    assert ledger.total_reserved() == 9 * GB


def make_download(calls, total=4 * GB):
    def download(torrent, content, control, *, aria2c=None, on_progress=None,
                 is_cancelled=None, reserve_bytes=None):
        calls.append((torrent, reserve_bytes is not None))
        reserve_bytes(total)

    return download


def test_manager_download_wrapper_reserves_and_releases_on_every_path(qapp, tmp_path):
    reserved_calls = []
    steps = lambda: InstallSteps(download=make_download(reserved_calls))
    env = Env(
        qapp, tmp_path, cap=4, steps_factory=steps,
        disk_usage=lambda p: Usage(100 * GB, 0, 10 * GB),
        ledger=DiskLedger(margin=0),
    )
    for key in ("ok", "ko", "cx"):
        env.submit(key)
    ledger = env.manager.ledger

    def run_download(key):
        env.workers[key].steps.download(
            Path("t.torrent"), tmp_path / "c", tmp_path / "k",
            aria2c=Path("/x"), on_progress=None, is_cancelled=None,
        )

    run_download("ok")
    run_download("ko")
    assert ledger.reserved("ok") == ledger.reserved("ko") == 4 * GB
    # un troisième ne rentre pas (4 + 4 + 4 > 10) : échec propre
    with pytest.raises(Aria2Error, match="en parallèle"):
        run_download("cx")
    assert ledger.reserved("cx") == 0

    env.workers["ok"].ok()
    env.workers["ko"].fail()
    env.workers["cx"].cancel()
    env.workers["cx"].end()
    pump(env.qapp, lambda: env.events("idle"))
    assert ledger.total_reserved() == 0


def test_download_wrapper_only_passes_options_the_step_accepts(qapp, tmp_path):
    seen = {}

    def legacy(torrent, content, control, *, aria2c, on_progress, is_cancelled):
        seen["called"] = True

    env = Env(qapp, tmp_path, steps_factory=lambda: InstallSteps(download=legacy))
    env.submit("a")
    env.workers["a"].steps.download(
        Path("t"), tmp_path, tmp_path, aria2c=Path("/x"),
        on_progress=None, is_cancelled=None, on_info=lambda i: None,
    )
    assert seen == {"called": True}


# -- verrou de réparation ----------------------------------------------------------------------


def test_repair_wrapper_waits_for_lock_and_skips_when_cancelled(qapp, tmp_path):
    ran = []
    env = Env(
        qapp, tmp_path, poll_interval=0.01,
        steps_factory=lambda: InstallSteps(repair=lambda p: ran.append(p) or []),
    )
    env.submit("a")
    repair = env.workers["a"].steps.repair
    env.manager.repair_lock.acquire()
    try:
        assert repair(Path("/A.app"), is_cancelled=lambda: True) == [
            REPAIR_CANCELLED_WARNING
        ]
    finally:
        env.manager.repair_lock.release()
    assert ran == []
    pump(env.qapp, lambda: len(env.events("event")) >= 2)
    messages = [e[5] for e in env.events("event")]
    assert REPAIR_CANCELLED_WARNING in messages
    assert any("en attente" in m for m in messages)
    # verrou libre : la réparation s'exécute et le verrou est relâché
    assert repair(Path("/A.app")) == []
    assert ran == [Path("/A.app")]
    assert env.manager.repair_lock.acquire(blocking=False)
    env.manager.repair_lock.release()


def test_repair_wrapper_keeps_worker_signature_and_none_repair(qapp, tmp_path):
    import inspect

    env = Env(qapp, tmp_path)
    env.submit("a")
    params = inspect.signature(env.workers["a"].steps.repair).parameters
    assert list(params) == ["app_path", "is_cancelled"]
    assert params["is_cancelled"].kind is inspect.Parameter.KEYWORD_ONLY

    env2 = Env(qapp, tmp_path, steps_factory=lambda: InstallSteps(repair=None))
    env2.submit("a")
    assert env2.workers["a"].steps.repair is None


# -- verrou par cible ------------------------------------------------------------------------


def test_target_locks_serialise_and_resolve_symlinks(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    locks = TargetLocks()

    first = locks.acquire(real / "App.app")
    assert first is not None
    assert locks.acquire(link / "App.app", lambda: True, 0.01) is None  # même cible
    other = locks.acquire(tmp_path / "Other.app")  # autre cible : libre
    assert other is not None
    locks.release(first)
    again = locks.acquire(link / "App.app")
    assert again == first
    locks.release(again)
    locks.release(other)
    assert locks.active_paths() == []  # registre nettoyé


def test_replace_wrapper_serialises_same_target_only(qapp, tmp_path):
    state = {"active": 0, "max": 0}
    guard = threading.Lock()

    def replace(staged, target, *, critical):
        with guard:
            state["active"] += 1
            state["max"] = max(state["max"], state["active"])
        time.sleep(0.05)
        with guard:
            state["active"] -= 1
        return []

    env = Env(
        qapp, tmp_path, cap=4, poll_interval=0.01,
        steps_factory=lambda: InstallSteps(replace=replace),
    )
    for key in "ab":
        env.submit(key)
    results = []

    def go(key, target):
        env.workers[key].steps.replace(
            Path("s.app"), target, critical=lambda v: None
        )
        results.append(key)

    same = tmp_path / "Same.app"
    threads = [
        threading.Thread(target=go, args=("a", same)),
        threading.Thread(target=go, args=("b", same)),
    ]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert state["max"] == 1 and sorted(results) == ["a", "b"]

    state["max"] = 0
    threads = [
        threading.Thread(target=go, args=("a", tmp_path / "X.app")),
        threading.Thread(target=go, args=("b", tmp_path / "Y.app")),
    ]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert state["max"] == 2  # cibles différentes : en parallèle


def test_replace_wrapper_cancelled_while_waiting_raises_install_cancelled(
    qapp, tmp_path
):
    from app.core.installer import InstallCancelled

    env = Env(
        qapp, tmp_path, poll_interval=0.01,
        steps_factory=lambda: InstallSteps(replace=lambda s, t, *, critical: []),
    )
    env.submit("a")
    token = env.manager.target_locks.acquire(tmp_path / "T.app")
    try:
        with pytest.raises(InstallCancelled):
            env.workers["a"].steps.replace(
                Path("s"), tmp_path / "T.app", critical=lambda v: None,
                is_cancelled=lambda: True,
            )
    finally:
        env.manager.target_locks.release(token)


def test_acquire_polling_reports_cancellation():
    lock = threading.Lock()
    assert acquire_polling(lock, lambda: False, 0.01) is True
    assert acquire_polling(lock, lambda: True, 0.01) is False
    lock.release()


# -- intégration avec de vrais AppInstallWorker (threads, étapes factices) -------------------------


class PipelineSteps:
    """Étapes factices ; mesure les chevauchements de réparation / remplacement."""

    def __init__(self, tmp_path, app_name=lambda key: "App"):
        self.tmp = tmp_path
        self.guard = threading.Lock()
        self.active = {"repair": 0, "replace": 0}
        self.max = {"repair": 0, "replace": 0}
        self.order = []
        self.app_name = app_name
        self.fail_download_for = set()

    def _enter(self, name):
        with self.guard:
            self.active[name] += 1
            self.max[name] = max(self.max[name], self.active[name])

    def _leave(self, name):
        with self.guard:
            self.active[name] -= 1

    def steps(self, key_holder):
        def fetch_torrent(page_url, torrents_dir):
            path = Path(torrents_dir) / (page_url.rsplit("/", 1)[1] + ".torrent")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"t")
            return path

        def download(torrent, content, control, *, aria2c, on_progress,
                     is_cancelled):
            if torrent.stem in self.fail_download_for:
                raise Aria2Error("pas de source")
            on_progress(10, 100, 5)
            (content / "x.zip").write_bytes(b"PK")

        def extract(content, row, stage, mnt, *, is_cancelled=None):
            app = stage / f"{self.app_name(row['installation_id'])}.app"
            (app / "Contents").mkdir(parents=True)
            return app

        def replace(staged, target, *, critical):
            self._enter("replace")
            critical(True)
            time.sleep(0.08)
            critical(False)
            self._leave("replace")
            return []

        def repair(target):
            self._enter("repair")
            self.order.append(("repair-start", target.name))
            time.sleep(0.08)
            self.order.append(("repair-end", target.name))
            self._leave("repair")
            return []

        return InstallSteps(
            fetch_torrent=fetch_torrent,
            download=download,
            extract=extract,
            replace=replace,
            unquarantine=None,
            repair=repair,
            find_aria2c=lambda: Path("/opt/homebrew/bin/aria2c"),
        )


def real_manager(qapp, tmp_path, fake, cap=3):
    manager = InstallManager(
        max_parallel=lambda: cap,
        steps_factory=lambda: fake.steps(None),
        poll_interval=0.01,
    )
    log = []
    manager.installed.connect(lambda k, i: log.append(("installed", k, i)))
    manager.failed.connect(lambda *a: log.append(("failed", *a)))
    manager.event.connect(lambda *a: log.append(("event", *a)))
    manager.progress.connect(lambda *a: log.append(("progress", *a)))
    manager.idle.connect(lambda: log.append(("idle",)))

    def submit(key):
        return manager.submit(
            key,
            {"name": f"App{key}", "installation_id": key},
            f"https://example.test/{key}",
            torrents_dir=tmp_path / "torrents",
            work_root=tmp_path / "work",
            applications_dir=tmp_path / "Applications",
        )

    return manager, log, submit


def test_repairs_of_parallel_workers_never_overlap(qapp, tmp_path):
    fake = PipelineSteps(tmp_path, app_name=lambda key: f"App{key}")
    manager, log, submit = real_manager(qapp, tmp_path, fake, cap=3)
    for key in ("a", "b", "c"):
        assert submit(key)
    pump(qapp, lambda: any(e[0] == "idle" for e in log), timeout=20)

    assert sorted(e[1] for e in log if e[0] == "installed") == ["a", "b", "c"]
    assert fake.max["repair"] == 1
    # les remplacements, eux, se sont bien chevauchés (cibles différentes)
    assert fake.max["replace"] >= 2
    starts = [o for o in fake.order if o[0] == "repair-start"]
    assert len(starts) == 3
    # alternance stricte start/end
    assert [o[0] for o in fake.order] == ["repair-start", "repair-end"] * 3


def test_same_target_installs_never_swap_together(qapp, tmp_path):
    fake = PipelineSteps(tmp_path, app_name=lambda key: "Same")
    manager, log, submit = real_manager(qapp, tmp_path, fake, cap=3)
    for key in ("a", "b"):
        submit(key)
    pump(qapp, lambda: any(e[0] == "idle" for e in log), timeout=20)
    assert fake.max["replace"] == 1
    assert sorted(e[1] for e in log if e[0] == "installed") == ["a", "b"]


def test_parallel_workers_isolate_failures_and_state(qapp, tmp_path):
    fake = PipelineSteps(tmp_path, app_name=lambda key: f"App{key}")
    fake.fail_download_for = {"a"}
    manager, log, submit = real_manager(qapp, tmp_path, fake, cap=2)
    submit("a")
    submit("b")
    pump(qapp, lambda: any(e[0] == "idle" for e in log), timeout=20)
    failed = [e for e in log if e[0] == "failed"]
    assert [f[1] for f in failed] == ["a"] and failed[0][2] == "download"
    assert [e[1] for e in log if e[0] == "installed"] == ["b"]
    assert manager.state("a")["status"] == "failed"
    assert manager.state("b")["status"] == "done"
    assert manager.state("b")["percent"] == 100
    # événements riches par clé, avec le nom de l'app
    names = {(e[1], e[2]) for e in log if e[0] == "event"}
    assert names == {("a", "Appa"), ("b", "Appb")}
    assert [e for e in log if e[0] == "idle"] == [("idle",)]


def test_real_worker_cancelled_while_waiting_for_repair_lock(qapp, tmp_path):
    fake = PipelineSteps(tmp_path, app_name=lambda key: f"App{key}")
    manager, log, submit = real_manager(qapp, tmp_path, fake, cap=1)
    manager.repair_lock.acquire()  # une réparation « externe » bloque
    try:
        submit("a")
        pump(
            qapp,
            lambda: any(
                e[0] == "event" and "en attente" in e[5] for e in log
            ),
            timeout=20,
        )
        manager.cancel("a")
        # Jusqu'à « idle » (pas seulement « installed ») : le thread doit être
        # terminé et libéré ici, pas pendant le processEvents du test suivant.
        pump(qapp, lambda: any(e[0] == "idle" for e in log), timeout=20)
    finally:
        manager.repair_lock.release()
    info = next(e[2] for e in log if e[0] == "installed")
    assert REPAIR_CANCELLED_WARNING in info["warnings"]
    assert fake.order == []  # la réparation n'a jamais tourné


# -- réglage -----------------------------------------------------------------------------------------


def test_max_parallel_updates_setting(tmp_path):
    assert UI_OPTION_DEFAULTS["max_parallel_updates"] == 2
    assert UI_INT_RANGES["max_parallel_updates"] == (1, 4)
    settings = SettingsManager(str(tmp_path / "s.json"))
    assert settings.get_ui_option("max_parallel_updates") == 2
    assert settings.set_ui_option("max_parallel_updates", 4)
    assert settings.set_ui_option("max_parallel_updates", 1)
    for bad in (0, 5, True, "3", 2.0):
        assert not settings.set_ui_option("max_parallel_updates", bad)
    assert settings.get_ui_option("max_parallel_updates") == 1
