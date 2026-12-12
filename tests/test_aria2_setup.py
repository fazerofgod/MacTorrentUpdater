"""Installation d'aria2 via Homebrew : recherche de brew, worker, notification,
vérification au démarrage, entrée de menu."""

import io
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QMessageBox

from app.core import aria2_client, aria2_setup
from app.core.settings_manager import SettingsManager
from app.ui import aria2_install_worker as aiw
from app.ui import main_window as mw
from app.ui import notify as notify_module

BREW = Path("/opt/homebrew/bin/brew")
# Version réelle, lue avant que conftest ne la neutralise.
ORIGINAL_SCHEDULE = mw.MainWindow._schedule_aria2_check


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def wait_for(condition, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QApplication.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    return condition()


# --- find_brew ------------------------------------------------------------


def test_find_brew_prefers_path_then_fixed_locations():
    seen = {}

    def which(name, path=None):
        seen["args"] = (name, path)
        return "/custom/bin/brew"

    found = aria2_setup.find_brew(
        {"PATH": "/custom/bin"}, which=which, is_executable=lambda p: True
    )

    assert found == Path("/custom/bin/brew")
    assert seen["args"] == ("brew", "/custom/bin")


def test_find_brew_fallback_order():
    checked = []

    def is_executable(path):
        checked.append(str(path))
        return str(path) == "/usr/local/bin/brew"

    found = aria2_setup.find_brew(
        {}, which=lambda name, path=None: None, is_executable=is_executable
    )

    assert found == Path("/usr/local/bin/brew")
    assert checked == ["/opt/homebrew/bin/brew", "/usr/local/bin/brew"]


def test_find_brew_apple_silicon_wins_over_intel():
    found = aria2_setup.find_brew(
        {}, which=lambda name, path=None: None, is_executable=lambda p: True
    )

    assert found == Path("/opt/homebrew/bin/brew")


def test_find_brew_missing():
    assert aria2_setup.find_brew(
        {}, which=lambda name, path=None: None, is_executable=lambda p: False
    ) is None


def test_find_brew_ignores_relative_path_result():
    found = aria2_setup.find_brew(
        {}, which=lambda name, path=None: "brew", is_executable=lambda p: False
    )

    assert found is None


def test_invalidate_aria2_cache_resets_found(monkeypatch):
    monkeypatch.setattr(aria2_client, "_found", Path("/x/aria2c"))

    aria2_client.invalidate_aria2_cache()

    assert aria2_client._found is None


# --- run_brew_install ------------------------------------------------------


class FakeProc:
    def __init__(self, lines=(), code=0, hang=False):
        self.stdout = io.StringIO("".join(f"{line}\n" for line in lines))
        self.code = code
        self.hang = hang
        self.terminated = False
        self.pid = 999999

    def poll(self):
        return None if self.hang and not self.terminated else self.code

    def wait(self, timeout=None):
        if self.hang and not self.terminated:
            raise subprocess.TimeoutExpired("brew", timeout)
        return self.code

    def terminate(self):
        self.terminated = True
        self.stdout = io.StringIO("")

    def kill(self):
        self.terminate()


class BlockingStdout:
    """stdout qui ne rend la main qu'à l'arrêt du processus."""

    def __init__(self, proc):
        self.proc = proc

    def __iter__(self):
        while not self.proc.terminated:
            time.sleep(0.01)
        return iter(())


def make_popen(proc, record):
    def popen(cmd, **kwargs):
        record.append((cmd, kwargs))
        return proc

    return popen


def test_run_brew_install_args_env_and_lines():
    record, lines = [], []
    proc = FakeProc(["==> Downloading aria2", "==> Pouring aria2"])

    aria2_setup.run_brew_install(
        BREW, on_line=lines.append, popen=make_popen(proc, record)
    )

    (cmd, kwargs), = record
    assert cmd == [str(BREW), "install", "aria2"]
    assert isinstance(cmd, list)
    assert kwargs["shell"] is False
    assert kwargs["stdin"] == subprocess.DEVNULL
    env = kwargs["env"]
    assert env["HOMEBREW_NO_AUTO_UPDATE"] == "1"
    assert env["HOMEBREW_NO_ANALYTICS"] == "1"
    assert env["NONINTERACTIVE"] == "1"
    for directory in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"):
        assert directory in env["PATH"].split(":")
    assert lines == ["==> Downloading aria2", "==> Pouring aria2"]


def test_run_brew_install_failure_message_has_output_tail():
    proc = FakeProc(["Error: boom", "Error: disque plein"], code=1)

    with pytest.raises(aria2_setup.Aria2SetupError) as caught:
        aria2_setup.run_brew_install(BREW, popen=make_popen(proc, []))

    assert "code 1" in str(caught.value)
    assert "Error: disque plein" in str(caught.value)


def test_run_brew_install_cannot_launch():
    def popen(cmd, **kwargs):
        raise PermissionError("refusé")

    with pytest.raises(aria2_setup.Aria2SetupError) as caught:
        aria2_setup.run_brew_install(BREW, popen=popen)

    assert "refusé" in str(caught.value)


def test_run_brew_install_cancel_terminates_process():
    proc = FakeProc(hang=True)
    proc.stdout = BlockingStdout(proc)
    cancelled = threading.Event()
    threading.Timer(0.1, cancelled.set).start()

    with pytest.raises(aria2_setup.Aria2SetupCancelled):
        aria2_setup.run_brew_install(
            BREW, popen=make_popen(proc, []), is_cancelled=cancelled.is_set
        )

    assert proc.terminated


def test_run_brew_install_timeout_terminates_process():
    proc = FakeProc(hang=True)
    proc.stdout = BlockingStdout(proc)

    with pytest.raises(aria2_setup.Aria2SetupError) as caught:
        aria2_setup.run_brew_install(
            BREW, popen=make_popen(proc, []), timeout=0.2
        )

    assert "dépassé" in str(caught.value)
    assert proc.terminated


class HeldStdout:
    """stdout dont le tube reste ouvert (petit-enfant) : pas d'EOF."""

    def __init__(self, lines, release):
        self.lines = list(lines)
        self.release = release

    def __iter__(self):
        for line in self.lines:
            yield line + "\n"
        self.release.wait(30)


def test_run_brew_install_returns_when_brew_exited_but_pipe_stays_open(
    monkeypatch,
):
    monkeypatch.setattr(aria2_setup, "EXIT_GRACE", 0.3)
    release = threading.Event()
    proc = FakeProc(code=0)
    proc.stdout = HeldStdout(["==> Pouring aria2"], release)
    lines = []
    started = time.monotonic()

    try:
        aria2_setup.run_brew_install(
            BREW, on_line=lines.append, popen=make_popen(proc, [])
        )
    finally:
        release.set()

    assert time.monotonic() - started < 5
    assert lines == ["==> Pouring aria2"]  # sortie déjà reçue conservée


def test_run_brew_install_failure_status_survives_open_pipe(monkeypatch):
    monkeypatch.setattr(aria2_setup, "EXIT_GRACE", 0.2)
    release = threading.Event()
    proc = FakeProc(code=3)
    proc.stdout = HeldStdout(["Error: boom"], release)

    try:
        with pytest.raises(aria2_setup.Aria2SetupError) as caught:
            aria2_setup.run_brew_install(BREW, popen=make_popen(proc, []))
    finally:
        release.set()

    assert "code 3" in str(caught.value) and "Error: boom" in str(caught.value)


def test_run_brew_install_cancel_still_works_while_pipe_is_open():
    release = threading.Event()
    proc = FakeProc(hang=True)
    proc.stdout = HeldStdout([], release)
    cancelled = threading.Event()
    threading.Timer(0.1, cancelled.set).start()

    try:
        with pytest.raises(aria2_setup.Aria2SetupCancelled):
            aria2_setup.run_brew_install(
                BREW, popen=make_popen(proc, []), is_cancelled=cancelled.is_set
            )
    finally:
        release.set()

    assert proc.terminated


def test_run_brew_install_with_real_grandchild_holding_the_pipe(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(aria2_setup, "EXIT_GRACE", 0.3)
    brew = tmp_path / "brew"
    brew.write_text("#!/bin/sh\necho hello\n(sleep 4 &)\nexit 0\n")
    brew.chmod(0o755)
    lines = []
    started = time.monotonic()

    aria2_setup.run_brew_install(brew, on_line=lines.append, env={"PATH": "/bin:/usr/bin"})

    assert time.monotonic() - started < 3
    assert lines == ["hello"]


# --- Aria2InstallWorker ------------------------------------------------------


def collect(worker):
    events = {"installed": [], "failed": [], "log": [], "progress": []}
    worker.installed.connect(events["installed"].append)
    worker.failed.connect(events["failed"].append)
    worker.log.connect(events["log"].append)
    worker.progress.connect(lambda *args: events["progress"].append(args))
    return events


def make_worker(proc=None, *, brew=BREW, aria2="/opt/homebrew/bin/aria2c",
                record=None, invalidated=None, **kwargs):
    record = [] if record is None else record
    invalidated = [] if invalidated is None else invalidated
    return aiw.Aria2InstallWorker(
        find_brew=lambda: brew,
        popen=make_popen(proc or FakeProc(), record),
        find_aria2c=lambda: aria2,
        invalidate_cache=lambda: invalidated.append(True),
        **kwargs,
    )


def test_worker_success_emits_installed_after_cache_invalidation(qapp):
    invalidated, record = [], []
    order = []
    worker = aiw.Aria2InstallWorker(
        find_brew=lambda: BREW,
        popen=make_popen(FakeProc(["==> ok"]), record),
        find_aria2c=lambda: order.append("find") or "/opt/homebrew/bin/aria2c",
        invalidate_cache=lambda: order.append("invalidate"),
    )
    events = collect(worker)

    worker.run()

    assert order == ["invalidate", "find"]
    assert events["installed"] == ["/opt/homebrew/bin/aria2c"]
    assert events["failed"] == []
    assert "==> ok" in events["log"]
    assert events["progress"][0][1] == 0  # progression indéterminée
    assert "Installation d'aria2 en cours" in events["progress"][0][0]
    assert record[0][0] == [str(BREW), "install", "aria2"]


def test_worker_failure_reports_tail(qapp):
    worker = make_worker(FakeProc(["Error: nope"], code=1))
    events = collect(worker)

    worker.run()

    assert events["installed"] == []
    (message,) = events["failed"]
    assert "Error: nope" in message


def test_worker_missing_brew_does_not_try_anything(qapp):
    record = []
    worker = make_worker(brew=None, record=record)
    events = collect(worker)

    worker.run()

    assert record == []
    assert events["failed"] == [
        "Homebrew est introuvable : installe-le depuis https://brew.sh "
        "puis réessaie."
    ]


def test_worker_fails_when_aria2_still_missing_after_brew(qapp):
    worker = make_worker(aria2=None)
    events = collect(worker)

    worker.run()

    assert events["installed"] == []
    assert "aria2c reste introuvable" in events["failed"][0]


def test_worker_cancel_emits_neither_installed_nor_failed(qapp):
    proc = FakeProc(hang=True)
    proc.stdout = BlockingStdout(proc)
    worker = make_worker(proc)
    events = collect(worker)
    threading.Timer(0.1, worker.cancel).start()

    worker.run()

    assert proc.terminated
    assert events["installed"] == [] and events["failed"] == []
    assert "Installation annulée." in events["log"]


def test_worker_never_raises(qapp):
    def boom():
        raise RuntimeError("inattendu")

    worker = aiw.Aria2InstallWorker(find_brew=boom)
    events = collect(worker)

    worker.run()

    assert "inattendu" in events["failed"][0]


# --- notify -----------------------------------------------------------------


def test_applescript_quote_escapes_backslash_and_quote():
    assert notify_module.applescript_quote('a"b\\c') == '"a\\"b\\\\c"'
    assert notify_module.applescript_quote("l1\nl2") == '"l1 l2"'


def test_notify_builds_list_command_with_escaping():
    calls = []

    def run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return SimpleNamespace(returncode=0)

    ok = notify_module.notify('Ti"tle', 'Mess\\age "x"', run=run)

    assert ok is True
    (cmd, kwargs), = calls
    assert cmd[:2] == ["/usr/bin/osascript", "-e"]
    assert cmd[2] == (
        'display notification "Mess\\\\age \\"x\\"" with title "Ti\\"tle"'
    )
    assert len(cmd) == 3
    assert kwargs["timeout"] <= 10
    assert "shell" not in kwargs


@pytest.mark.parametrize(
    "error", [OSError("absent"), subprocess.TimeoutExpired("osascript", 5),
              RuntimeError("x")],
)
def test_notify_never_raises(error):
    def run(cmd, **kwargs):
        raise error

    assert notify_module.notify("t", "m", run=run) is False


def test_notify_reports_nonzero_exit_without_raising():
    run = lambda cmd, **kwargs: SimpleNamespace(returncode=1)  # noqa: E731

    assert notify_module.notify("t", "m", run=run) is False


def test_notify_async_runs_off_the_calling_thread():
    seen = {}

    def run(cmd, **kwargs):
        seen["thread"] = threading.current_thread()
        return SimpleNamespace(returncode=0)

    thread = notify_module.notify_async("t", "m", run=run)
    thread.join(5)

    assert seen["thread"] is not threading.main_thread()


# --- fenêtre ------------------------------------------------------------------


@pytest.fixture
def win(qapp, tmp_path, monkeypatch):
    path = str(tmp_path / "settings.json")
    monkeypatch.setattr(
        mw, "SettingsManager", lambda _path: SettingsManager(path)
    )
    provider = SimpleNamespace(name="torrentmac", label="TorrentMac", base_url="")
    monkeypatch.setattr(mw, "build_providers", lambda _cfg: [provider])
    cache = Mock()
    cache.load.return_value = {}
    window = mw.MainWindow(Mock(), SimpleNamespace(providers=[provider]), cache)
    for _ in range(3):
        QApplication.processEvents()
    yield window
    window.close()


class Calls(list):
    state: dict


@pytest.fixture
def dialogs(monkeypatch):
    """Enregistre les boîtes de dialogue ; réponse de `question` réglable."""
    calls = Calls()
    state = {"answer": QMessageBox.Yes}
    for kind in ("warning", "information"):
        monkeypatch.setattr(
            mw.QMessageBox, kind,
            staticmethod(
                lambda parent, title, text, _k=kind: calls.append(
                    (_k, title, text)
                )
            ),
        )

    def question(parent, title, text, buttons=None, default=None):
        calls.append(("question", title, text, default))
        calls.append(("thread", threading.current_thread()))
        return state["answer"]

    monkeypatch.setattr(mw.QMessageBox, "question", staticmethod(question))
    calls.state = state
    return calls


def kinds(dialogs):
    return [c[0] for c in dialogs if c[0] != "thread"]


class FakeAria2Worker(QObject):
    progress = Signal(str, int, int, int)
    finished = Signal()
    log = Signal(str)
    installed = Signal(str)
    failed = Signal(str)

    def __init__(self, *args, **kwargs):
        super().__init__()
        self.started = False

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True


@pytest.fixture
def fake_worker(monkeypatch):
    workers = []

    def factory(*args, **kwargs):
        workers.append(FakeAria2Worker())
        return workers[-1]

    monkeypatch.setattr(mw, "Aria2InstallWorker", factory)
    return workers


MISSING_STATUS = (
    "aria2 n'est pas installé : les mises à jour automatiques sont "
    "indisponibles. Menu ▸ Installer aria2."
)


def test_startup_probe_runs_off_ui_thread_and_callback_on_ui_thread(
    win, dialogs, monkeypatch
):
    seen = {}

    def probe():
        seen["probe"] = threading.current_thread()
        return Path("/opt/homebrew/bin/aria2c")

    monkeypatch.setattr(mw, "find_aria2c", probe)
    called = []
    original = win._on_startup_aria2_probe
    monkeypatch.setattr(
        win, "_on_startup_aria2_probe",
        lambda path: called.append(
            (path, threading.current_thread())
        ) or original(path),
    )

    win._startup_aria2_check()

    assert wait_for(lambda: called)
    assert seen["probe"] is not threading.main_thread()
    assert called[0][1] is threading.main_thread()
    assert called[0][0] == Path("/opt/homebrew/bin/aria2c")
    assert win._aria2_checked
    assert kinds(dialogs) == []  # présent : rien de visible


def test_schedule_runs_startup_check_via_timer(win, monkeypatch):
    scheduled = []
    monkeypatch.setattr(
        mw.QTimer, "singleShot",
        staticmethod(lambda delay, fn: scheduled.append((delay, fn))),
    )

    ORIGINAL_SCHEDULE(win)

    assert scheduled == [(0, win._startup_aria2_check)]


def test_conftest_neutralises_the_startup_probe(win):
    assert win._aria2_checked is False  # rien n'a été sondé à la création


def test_startup_missing_asks_and_yes_installs(win, dialogs, fake_worker):
    win._on_startup_aria2_probe(None)

    (_, title, text, default), _thread = dialogs
    assert (title, text) == (
        "aria2 requis",
        "aria2 est nécessaire pour les mises à jour automatiques. "
        "Voulez-vous l'installer maintenant ?",
    )
    assert default == QMessageBox.Yes
    (worker,) = fake_worker
    assert worker.started
    assert win._active_worker is worker
    win._worker_finished()


def test_startup_question_asked_on_ui_thread_after_async_probe(
    win, dialogs, fake_worker, monkeypatch
):
    monkeypatch.setattr(mw, "find_aria2c", lambda: None)

    win._startup_aria2_check()

    assert wait_for(lambda: fake_worker)
    threads = [c[1] for c in dialogs if c[0] == "thread"]
    assert threads == [threading.main_thread()]
    win._worker_finished()


def test_startup_missing_no_keeps_menu_and_explains(win, dialogs, fake_worker):
    dialogs.state["answer"] = QMessageBox.No

    win._on_startup_aria2_probe(None)

    assert fake_worker == []
    assert win.status_line.text() == MISSING_STATUS
    assert f"[aria2] {MISSING_STATUS}" in win.log_panel.toPlainText()
    assert win.action_install_aria2.isEnabled()


def test_startup_does_not_prompt_twice(win, dialogs, fake_worker):
    dialogs.state["answer"] = QMessageBox.No

    win._on_startup_aria2_probe(None)
    win._on_startup_aria2_probe(None)

    assert kinds(dialogs).count("question") == 1


def test_startup_skips_prompt_when_busy(win, dialogs, fake_worker):
    busy = FakeAria2Worker()
    win._active_worker = busy

    win._on_startup_aria2_probe(None)

    assert kinds(dialogs) == []
    assert fake_worker == []
    assert "traitement en cours" in win.log_panel.toPlainText()
    win._active_worker = None


def test_skipped_startup_prompt_is_retried_when_the_worker_finishes(
    win, dialogs, fake_worker, monkeypatch
):
    dialogs.state["answer"] = QMessageBox.No
    monkeypatch.setattr(mw, "find_aria2c", lambda: None)
    win._active_worker = FakeAria2Worker()

    win._on_startup_aria2_probe(None)  # sautée : traitement en cours

    assert kinds(dialogs) == [] and win._aria2_prompt_skipped
    win._worker_finished()

    assert wait_for(lambda: kinds(dialogs).count("question") == 1)
    assert win._aria2_prompt_skipped is False
    assert win._aria2_prompted
    # un nouveau traitement qui se termine ne repose pas la question
    win._active_worker = FakeAria2Worker()
    win._worker_finished()
    wait_for(lambda: False, timeout=0.3)
    assert kinds(dialogs).count("question") == 1


def test_no_retry_when_startup_prompt_was_not_skipped(
    win, dialogs, fake_worker, monkeypatch
):
    monkeypatch.setattr(
        mw, "find_aria2c", lambda: pytest.fail("pas de nouvelle sonde")
    )
    win._active_worker = FakeAria2Worker()

    win._worker_finished()

    wait_for(lambda: False, timeout=0.3)
    assert kinds(dialogs) == []


def test_skipped_prompt_is_not_retried_after_the_aria2_install_itself(
    win, dialogs, fake_worker, monkeypatch
):
    monkeypatch.setattr(
        mw, "find_aria2c", lambda: pytest.fail("pas de nouvelle sonde")
    )
    win._aria2_prompt_skipped = True
    win._active_worker = aiw.Aria2InstallWorker()

    win._worker_finished()

    wait_for(lambda: False, timeout=0.3)
    assert kinds(dialogs) == []
    assert win._aria2_prompt_skipped is True


def test_skipped_prompt_retry_finds_aria2_installed_meanwhile(
    win, dialogs, fake_worker, monkeypatch
):
    monkeypatch.setattr(mw, "find_aria2c", lambda: Path("/x/aria2c"))
    win._active_worker = FakeAria2Worker()
    win._on_startup_aria2_probe(None)

    win._worker_finished()

    assert wait_for(lambda: win._aria2_path == Path("/x/aria2c"))
    assert kinds(dialogs) == []  # trouvé entre-temps : aucune question


def test_cancelling_aria2_install_says_so(win, fake_worker):
    worker = aiw.Aria2InstallWorker()
    win._active_worker = worker
    worker.cancel()

    win._worker_finished()

    assert win.status_line.text() == "Installation d'aria2 annulée."
    assert "Traitement annulé" not in win.status_line.text()


def test_startup_found_never_prompts(win, dialogs):
    win._on_startup_aria2_probe(Path("/opt/homebrew/bin/aria2c"))

    assert kinds(dialogs) == []


def test_menu_action_exists_and_is_connected(win):
    assert win.action_install_aria2.text() == "Installer aria2"
    assert win.action_install_aria2 in win.actions_menu.actions()
    assert win.action_changelog in win.actions_menu.actions()


def test_menu_when_present_shows_info_with_path(win, dialogs, fake_worker, tmp_path):
    fake = tmp_path / "aria2c"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    win._set_aria2(fake)

    win.install_aria2_from_menu()

    assert dialogs == [
        ("information", "aria2", f"aria2 est déjà installé ({fake}).")
    ]
    assert fake_worker == []


def test_menu_when_missing_installs_without_question(
    win, dialogs, fake_worker, monkeypatch
):
    monkeypatch.setattr(mw, "find_aria2c", lambda: None)

    win.install_aria2_from_menu()

    assert wait_for(lambda: fake_worker)
    assert kinds(dialogs) == []
    assert fake_worker[0].started
    win._worker_finished()


def test_menu_probe_finding_aria2_shows_info(win, dialogs, fake_worker, monkeypatch):
    monkeypatch.setattr(mw, "find_aria2c", lambda: Path("/x/aria2c"))

    win.install_aria2_from_menu()

    assert wait_for(lambda: dialogs)
    assert dialogs == [
        ("information", "aria2", "aria2 est déjà installé (/x/aria2c).")
    ]
    assert fake_worker == []


def test_menu_ignored_while_busy(win, dialogs, fake_worker):
    win._active_worker = FakeAria2Worker()

    win.install_aria2_from_menu()

    assert fake_worker == [] and dialogs == []
    win._active_worker = None


def test_actions_disabled_during_install_and_restored(win, fake_worker):
    win._start_aria2_install()

    for action in (
        win.action_refresh, win.action_check_updates, win.action_clear_cache,
        win.action_manage_sources, win.action_install_aria2,
    ):
        assert not action.isEnabled()
    assert win.progress.maximum() == 0  # indéterminée
    assert win.cancel_btn.isEnabled()

    win._worker_finished()

    for action in (
        win.action_refresh, win.action_check_updates, win.action_clear_cache,
        win.action_manage_sources, win.action_install_aria2,
    ):
        assert action.isEnabled()
    assert (win.progress.minimum(), win.progress.maximum()) == (0, 100)


def test_install_logs_brew_lines_and_status(win, fake_worker):
    win._start_aria2_install()
    (worker,) = fake_worker

    worker.log.emit("==> Pouring aria2")
    worker.progress.emit("Installation d'aria2 en cours…", 0, 1, 1)

    assert "[aria2] ==> Pouring aria2" in win.log_panel.toPlainText()
    assert win.status_line.text() == "Installation d'aria2 en cours…"
    win._worker_finished()


def test_cancel_button_cancels_aria2_install(win, fake_worker):
    win._start_aria2_install()
    (worker,) = fake_worker

    win._cancel_worker()

    assert worker.cancelled
    win._worker_finished()


def test_installed_notifies_and_informs(win, dialogs, notifications, fake_worker):
    win._start_aria2_install()
    (worker,) = fake_worker

    worker.installed.emit("/opt/homebrew/bin/aria2c")

    text = (
        "aria2 est installé : les mises à jour automatiques sont "
        "disponibles."
    )
    assert "[aria2] aria2 installé : /opt/homebrew/bin/aria2c" in (
        win.log_panel.toPlainText()
    )
    assert notifications == [("aria2 installé", text)]
    assert dialogs == [("information", "aria2 installé", text)]
    assert win._aria2_path == Path("/opt/homebrew/bin/aria2c")
    win._worker_finished()


def test_installed_invalidates_cache(win, dialogs, monkeypatch):
    called = []
    monkeypatch.setattr(mw, "invalidate_aria2_cache", lambda: called.append(1))

    win._aria2_installed("/x/aria2c")

    assert called == [1]


def test_failed_warns_and_logs(win, dialogs, notifications):
    win._aria2_failed("Homebrew est introuvable : x")

    assert dialogs == [
        ("warning", "Installation d'aria2 impossible",
         "Homebrew est introuvable : x")
    ]
    assert "[aria2] Échec : Homebrew est introuvable : x" in (
        win.log_panel.toPlainText()
    )
    assert notifications == []


def test_close_while_installing_asks_to_cancel_install(win, monkeypatch):
    asked = []
    monkeypatch.setattr(
        mw.QMessageBox, "question",
        staticmethod(
            lambda parent, title, text, *a: asked.append(text) or QMessageBox.No
        ),
    )
    worker = aiw.Aria2InstallWorker()
    win._active_worker = worker

    event = Mock()
    win.closeEvent(event)

    assert asked == ["Annuler l'installation d'aria2 et fermer ?"]
    event.ignore.assert_called_once()
    win._active_worker = None
