"""aria2_client : localisation, commande, polling RPC (sans réseau)."""

import os
import stat
import subprocess
from collections import namedtuple
from pathlib import Path

import pytest

from app.core import aria2_client as ac
from app.core.aria2_client import (
    Aria2Cancelled,
    Aria2Error,
    Aria2NotFound,
)

Usage = namedtuple("Usage", "total used free")


class Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeProc:
    def __init__(self, hang_on_terminate=False):
        self.pid = 4242
        self.code = None
        self.terminated = False
        self.killed = False
        self.hang = hang_on_terminate

    def poll(self):
        return self.code

    def terminate(self):
        self.terminated = True
        if not self.hang:
            self.code = -15

    def kill(self):
        self.killed = True
        self.code = -9

    def wait(self, timeout=None):
        if self.code is None:
            raise subprocess.TimeoutExpired("aria2c", timeout)
        return self.code


class Env:
    """Banc d'essai : horloge, faux processus, RPC scénarisé."""

    def __init__(self, tmp_path):
        self.clock = Clock()
        self.proc = FakeProc()
        self.calls = []
        self.popen_calls = []
        self.content = tmp_path / "content"
        self.control = tmp_path / "control"
        self.torrent = tmp_path / "t.torrent"
        self.torrent.write_bytes(b"d4:infod4:name1:xee")
        self.script = None  # callable(poll_index) -> (active, stopped)
        self.polls = 0
        self.version_failures = 0

    def popen(self, cmd, **kwargs):
        self.popen_calls.append((cmd, kwargs))
        return self.proc

    def rpc(self, method, params=None):
        self.calls.append(method)
        if method == "aria2.getVersion":
            if self.version_failures > 0:
                self.version_failures -= 1
                raise ConnectionError("pas prêt")
            return {"version": "1.37"}
        if method == "aria2.tellActive":
            self.polls += 1
            self._state = self.script(self.polls)
            return self._state[0]
        if method == "aria2.tellWaiting":
            return []
        if method == "aria2.tellStopped":
            return self._state[1]
        if method == "aria2.shutdown":
            return "OK"
        raise AssertionError(method)

    def run(self, **overrides):
        kwargs = dict(
            aria2c=Path("/opt/homebrew/bin/aria2c"),
            popen=self.popen,
            rpc=self.rpc,
            sleep=self.clock.sleep,
            monotonic=self.clock.monotonic,
            disk_usage=lambda p: Usage(10**13, 0, 10**13),
        )
        kwargs.update(overrides)
        return ac.download_content(
            self.torrent, self.content, self.control, **kwargs
        )


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def item(status, total, done, speed=100, **extra):
    data = {
        "status": status,
        "totalLength": str(total),
        "completedLength": str(done),
        "downloadSpeed": str(speed),
    }
    data.update(extra)
    return data


# -- find_aria2c ---------------------------------------------------------


def make_binary(path: Path, output: str, executable=True):
    path.write_text(f"#!/bin/sh\necho '{output}'\n")
    path.chmod(0o755 if executable else 0o644)
    return path


@pytest.fixture
def no_fixed_dirs(monkeypatch):
    monkeypatch.setattr(ac, "FIXED_DIRS", ())


def test_find_uses_env_first(tmp_path, no_fixed_dirs):
    env_bin = make_binary(tmp_path / "env_aria2c", "aria2 version 1.37")
    path_dir = tmp_path / "path"
    path_dir.mkdir()
    path_bin = make_binary(path_dir / "aria2c", "aria2 version 1.36")

    found = ac.find_aria2c(
        env={"MACTORRENT_ARIA2C": str(env_bin)},
        which=lambda name: str(path_bin),
        repo_root=tmp_path / "repo",
    )

    assert found == env_bin


def test_find_prefers_repo_bin_over_path(tmp_path, no_fixed_dirs):
    repo = tmp_path / "repo"
    (repo / "bin").mkdir(parents=True)
    repo_bin = make_binary(repo / "bin" / "aria2c", "aria2 version 1.37")
    path_bin = make_binary(tmp_path / "other", "aria2 version 1.36")

    found = ac.find_aria2c(
        env={}, which=lambda n: str(path_bin), repo_root=repo
    )

    assert found == repo_bin


def test_find_rejects_foreign_or_non_executable(tmp_path, no_fixed_dirs):
    foreign = make_binary(tmp_path / "foreign", "hello")
    inert = make_binary(
        tmp_path / "inert", "aria2 version", executable=False
    )

    assert ac.find_aria2c(
        env={"MACTORRENT_ARIA2C": str(foreign)},
        which=lambda n: str(inert),
        repo_root=tmp_path / "repo",
    ) is None


def test_find_ignores_relative_candidates(tmp_path, no_fixed_dirs):
    assert ac.find_aria2c(
        env={"MACTORRENT_ARIA2C": "aria2c"},
        which=lambda n: None,
        repo_root=tmp_path,
    ) is None


def test_find_searches_fixed_dirs(tmp_path, monkeypatch):
    fixed = tmp_path / "opt"
    fixed.mkdir()
    binary = make_binary(fixed / "aria2c", "aria2 version 1.37")
    monkeypatch.setattr(ac, "FIXED_DIRS", (str(fixed),))

    assert ac.find_aria2c(
        env={}, which=lambda n: None, repo_root=tmp_path / "repo"
    ) == binary


def test_probe_uses_short_timeout_and_is_injectable(tmp_path, no_fixed_dirs):
    binary = make_binary(tmp_path / "aria2c", "aria2 version 1.37")
    seen = []

    def run(cmd, **kwargs):
        seen.append(kwargs["timeout"])
        return subprocess.CompletedProcess(cmd, 0, b"aria2 version", b"")

    ac.find_aria2c(env={}, which=lambda n: str(binary), run=run,
                   repo_root=tmp_path / "repo")
    ac.find_aria2c(env={}, which=lambda n: str(binary), run=run,
                   repo_root=tmp_path / "repo", probe_timeout=0.5)

    assert seen == [2.0, 0.5]
    assert ac.PROBE_TIMEOUT <= 2.0


def test_default_lookup_caches_first_success(tmp_path, monkeypatch):
    binary = make_binary(tmp_path / "aria2c", "aria2 version 1.37")
    monkeypatch.setattr(ac, "_found", None)
    monkeypatch.setenv("MACTORRENT_ARIA2C", str(binary))
    probes = []
    monkeypatch.setattr(
        ac, "_is_aria2",
        lambda path, run, timeout=0: probes.append(path) or path.is_file(),
    )

    assert ac.find_aria2c() == binary
    assert ac.find_aria2c() == binary

    assert probes == [binary]  # une seule sonde, la seconde vient du cache

    binary.unlink()  # cache périmé : on relance la recherche complète
    ac.find_aria2c()
    assert probes.count(binary) == 2
    assert ac._found != binary


def test_failed_default_lookup_is_not_cached(tmp_path, monkeypatch):
    monkeypatch.setattr(ac, "_found", None)
    monkeypatch.setattr(ac, "_is_aria2", lambda *a, **k: False)

    assert ac.find_aria2c() is None
    assert ac._found is None


def test_injected_lookup_never_touches_the_cache(tmp_path, no_fixed_dirs,
                                                 monkeypatch):
    monkeypatch.setattr(ac, "_found", None)
    binary = make_binary(tmp_path / "aria2c", "aria2 version 1.37")

    assert ac.find_aria2c(
        env={}, which=lambda n: str(binary), repo_root=tmp_path / "repo"
    ) == binary

    assert ac._found is None


def test_require_raises_with_install_hint(tmp_path, no_fixed_dirs):
    with pytest.raises(Aria2NotFound) as caught:
        ac.require_aria2c(
            env={}, which=lambda n: None, repo_root=tmp_path
        )

    assert str(caught.value) == (
        "aria2 est introuvable. Installe-le avec : brew install aria2"
    )
    assert ac.INSTALL_HINT in str(caught.value)


# -- commande et configuration ------------------------------------------


def test_build_command_is_list_with_absolute_paths(tmp_path):
    command = ac.build_command(
        Path("/opt/homebrew/bin/aria2c"),
        tmp_path / "aria2.conf",
        tmp_path / "x.torrent",
    )

    assert isinstance(command, list)
    assert command[0] == "/opt/homebrew/bin/aria2c"
    assert all(os.path.isabs(a.split("=", 1)[-1]) for a in command)
    assert not any("secret" in a for a in command)


def test_write_conf_is_private_exclusive_and_hardened(tmp_path):
    control = tmp_path / "control"
    control.mkdir()
    content = tmp_path / "content"

    conf = ac.write_conf(
        control, content, port=6801, secret="s3cret", pid=77
    )

    assert stat.S_IMODE(conf.stat().st_mode) == 0o600
    text = conf.read_text()
    for line in (
        "enable-rpc=true",
        "rpc-listen-all=false",
        "rpc-listen-port=6801",
        "rpc-secret=s3cret",
        f"dir={content}",
        "seed-time=0",
        "allow-overwrite=false",
        "auto-file-renaming=false",
        "file-allocation=none",
        "bt-enable-lpd=false",
        "bt-save-metadata=false",
        "stop-with-process=77",
    ):
        assert line in text.splitlines()
    with pytest.raises(FileExistsError):
        ac.write_conf(control, content, port=1, secret="x", pid=1)


def test_free_port_is_usable():
    assert 1024 <= ac.free_port() <= 65535


def test_default_rpc_adds_token_and_ignores_proxies(monkeypatch):
    seen = {}

    class Response:
        def json(self):
            return {"result": {"version": "1"}}

    class Session:
        trust_env = True

        def post(self, url, json=None, timeout=None):
            seen.update(url=url, json=json, timeout=timeout)
            return Response()

    session = Session()
    monkeypatch.setattr(ac.requests, "Session", lambda: session)

    call = ac._make_rpc(6805, "tok")
    assert call("aria2.getVersion") == {"version": "1"}

    assert session.trust_env is False
    assert seen["url"] == "http://127.0.0.1:6805/jsonrpc"
    assert seen["timeout"] == 3
    assert seen["json"]["params"][0] == "token:tok"


def test_default_rpc_error_becomes_aria2error(monkeypatch):
    class Response:
        def json(self):
            return {"error": {"code": 1, "message": "Unauthorized"}}

    class Session:
        trust_env = True

        def post(self, *a, **k):
            return Response()

    monkeypatch.setattr(ac.requests, "Session", Session)

    with pytest.raises(Aria2Error, match="Unauthorized"):
        ac._make_rpc(1, "x")("aria2.getVersion")


# -- download_content ----------------------------------------------------


def test_success_reports_progress_and_shuts_down(env):
    def script(poll):
        if poll == 1:
            return [item("active", 1000, 0)], []
        if poll == 2:
            return [item("active", 1000, 500)], []
        (env.content / "App.zip").write_bytes(b"PK")
        (env.content / "App.zip.aria2").write_bytes(b"x")
        return [], [item("complete", 1000, 1000)]

    env.script = script
    progress = []

    result = env.run(
        on_progress=lambda done, total, speed: progress.append(
            (done, total, speed)
        )
    )

    assert result == [env.content / "App.zip"]
    assert not list(env.content.glob("*.aria2"))
    assert progress[0] == (0, 1000, 100)
    assert (500, 1000, 100) in progress
    assert progress[-1][0] == progress[-1][1] == 1000
    assert "aria2.shutdown" in env.calls
    assert env.proc.terminated or env.proc.code is not None


def test_popen_receives_safe_arguments(env):
    env.script = lambda p: (
        (env.content / "f").write_bytes(b"1"),
        ([], [item("complete", 1, 1)]),
    )[1]

    env.run()

    command, kwargs = env.popen_calls[0]
    assert isinstance(command, list)
    assert kwargs.get("shell", False) is False
    assert kwargs["stdin"] == subprocess.DEVNULL
    secret = (env.control / "aria2.conf").read_text().split(
        "rpc-secret=", 1
    )[1].split("\n", 1)[0]
    assert secret and secret not in " ".join(command)


def test_waits_for_rpc_to_come_up(env):
    env.version_failures = 3
    env.script = lambda p: (
        (env.content / "f").write_bytes(b"1"),
        ([], [item("complete", 1, 1)]),
    )[1]

    assert env.run() == [env.content / "f"]
    assert env.calls.count("aria2.getVersion") == 4


def test_rpc_startup_timeout(env):
    env.version_failures = 10**6

    with pytest.raises(Aria2Error, match="démarrage"):
        env.run()

    assert env.proc.terminated


def test_process_dying_at_startup(env):
    env.proc.code = 1

    with pytest.raises(Aria2Error, match="démarrage"):
        env.run()


def test_aria2_error_status_is_reported_in_french(env):
    env.script = lambda p: (
        [],
        [item("error", 10, 0, errorCode="9", errorMessage="No space")],
    )

    with pytest.raises(Aria2Error) as caught:
        env.run()

    assert "code 9" in str(caught.value)
    assert "espace disque" in str(caught.value)
    assert env.proc.terminated


def test_removed_status_is_error(env):
    env.script = lambda p: ([], [item("removed", 10, 0)])

    with pytest.raises(Aria2Error, match="retiré"):
        env.run()


def test_stall_detection(env):
    env.script = lambda p: ([item("active", 1000, 10, speed=0)], [])

    with pytest.raises(Aria2Error, match="bloqué"):
        env.run(stall_seconds=5, poll_interval=1)

    assert env.proc.terminated
    assert env.clock.now < 30


def test_progress_resets_stall_timer(env):
    def script(poll):
        if poll < 12:
            return [item("active", 1000, poll * 10)], []
        (env.content / "f").write_bytes(b"1")
        return [], [item("complete", 1000, 1000)]

    env.script = script

    assert env.run(stall_seconds=3, poll_interval=1) == [env.content / "f"]


def test_size_cap(env):
    env.script = lambda p: ([item("active", 5 * 2**30, 0)], [])

    with pytest.raises(Aria2Error, match="trop volumineux"):
        env.run(max_bytes=2**30)

    assert env.proc.terminated


def test_disk_space_check(env):
    env.script = lambda p: ([item("active", 10 * 2**30, 0)], [])

    with pytest.raises(Aria2Error, match="Espace disque insuffisant"):
        env.run(disk_usage=lambda p: Usage(2**40, 0, 2**30))


def test_cancellation_terminates_and_raises(env):
    env.script = lambda p: ([item("active", 1000, p)], [])
    state = {"n": 0}

    def cancelled():
        state["n"] += 1
        return state["n"] > 4

    with pytest.raises(Aria2Cancelled):
        env.run(is_cancelled=cancelled)

    assert env.proc.terminated


def test_cancel_before_start_never_polls(env):
    env.script = lambda p: ([], [])

    with pytest.raises(Aria2Cancelled):
        env.run(is_cancelled=lambda: True)

    assert env.proc.terminated
    assert "aria2.tellActive" not in env.calls


def test_kill_fallback_when_terminate_hangs():
    proc = FakeProc(hang_on_terminate=True)

    ac._terminate(proc, timeout=0.01)

    assert proc.terminated and proc.killed


def test_unexpected_exit_mid_download(env):
    def script(poll):
        if poll == 2:
            env.proc.code = 1
        return [item("active", 1000, 10 * poll)], []

    env.script = script

    with pytest.raises(Aria2Error, match="arrêté"):
        env.run()


def test_transient_rpc_failures_are_tolerated(env):
    original = env.rpc
    state = {"fail": 3}

    def flaky(method, params=None):
        if method == "aria2.tellActive" and state["fail"] > 0:
            state["fail"] -= 1
            raise ConnectionError("blip")
        return original(method, params)

    env.script = lambda p: (
        (env.content / "f").write_bytes(b"1"),
        ([], [item("complete", 1, 1)]),
    )[1]

    assert env.run(rpc=flaky) == [env.content / "f"]


def test_escaping_symlink_is_rejected(env, tmp_path):
    outside = tmp_path / "outside"
    outside.write_text("secret")

    def script(poll):
        os.symlink(outside, env.content / "link")
        return [], [item("complete", 1, 1)]

    env.script = script

    with pytest.raises(Aria2Error, match="lien"):
        env.run()


def test_internal_symlink_is_accepted(env):
    def script(poll):
        (env.content / "real").write_bytes(b"1")
        if not (env.content / "alias").is_symlink():
            os.symlink("real", env.content / "alias")
        return [], [item("complete", 1, 1)]

    env.script = script

    assert len(env.run()) == 2


def test_empty_result_is_error(env):
    env.script = lambda p: ([], [item("complete", 1, 1)])

    with pytest.raises(Aria2Error, match="aucun fichier"):
        env.run()


def test_missing_torrent(env):
    env.torrent.unlink()

    with pytest.raises(Aria2Error, match="torrent"):
        env.run()
    assert env.popen_calls == []


def test_popen_oserror_becomes_aria2error(env):
    def failing(cmd, **kw):
        raise PermissionError(13, "Permission denied")

    with pytest.raises(Aria2Error, match="lancer aria2"):
        env.run(popen=failing)


# -- instances parallèles : ports, verrou de démarrage, réservation disque -------


def _finish_script(env, total=1000):
    def script(poll):
        (env.content / "f").write_bytes(b"1")
        return [], [item("complete", total, total)]

    env.script = script


def test_write_conf_gives_each_instance_its_own_ports_and_dht_file(tmp_path):
    control = tmp_path / "control"
    control.mkdir()

    conf = ac.write_conf(
        control, tmp_path / "content", port=6801, secret="s",
        pid=1, listen_port=6902, dht_port=6903,
    )

    lines = conf.read_text().splitlines()
    assert "listen-port=6902" in lines
    assert "dht-listen-port=6903" in lines
    assert f"dht-file-path={control / 'dht.dat'}" in lines
    assert f"dht-file-path6={control / 'dht6.dat'}" in lines


def test_write_conf_without_ports_keeps_aria2_defaults(tmp_path):
    control = tmp_path / "control"
    control.mkdir()
    conf = ac.write_conf(control, tmp_path / "c", port=1, secret="s", pid=1)
    text = conf.read_text()
    assert "listen-port=" not in text.replace("rpc-listen-port=", "")
    assert "dht-file-path=" in text


def test_download_content_writes_distinct_ports_in_conf(env):
    _finish_script(env)
    env.run()
    values = dict(
        line.split("=", 1)
        for line in (env.control / "aria2.conf").read_text().splitlines()
    )
    ports = {
        values["rpc-listen-port"],
        values["listen-port"],
        values["dht-listen-port"],
    }
    assert len(ports) == 3


class SpyLock:
    """Verrou réel qui enregistre acquire/release dans un journal commun."""

    def __init__(self, journal):
        import threading

        self._lock = threading.Lock()
        self.journal = journal

    def acquire(self, blocking=True, timeout=-1):
        ok = self._lock.acquire(blocking, timeout)
        if ok:
            self.journal.append("acquire")
        return ok

    def release(self):
        self.journal.append("release")
        self._lock.release()


def test_start_lock_covers_port_popen_and_rpc_ready_then_is_released(env):
    journal = []
    lock = SpyLock(journal)
    _finish_script(env)
    real_popen, real_rpc = env.popen, env.rpc

    def popen(cmd, **kw):
        journal.append("popen")
        return real_popen(cmd, **kw)

    def rpc(method, params=None):
        journal.append(method)
        return real_rpc(method, params)

    env.run(popen=popen, rpc=rpc, start_lock=lock)

    assert journal[:4] == ["acquire", "popen", "aria2.getVersion", "release"]
    assert journal.index("release") < journal.index("aria2.tellActive")
    assert journal.count("acquire") == journal.count("release") == 1


def test_start_lock_is_released_when_startup_fails(env):
    journal = []
    lock = SpyLock(journal)
    env.proc.code = 1  # meurt au démarrage
    with pytest.raises(Aria2Error):
        env.run(start_lock=lock)
    assert journal == ["acquire", "release"]
    assert env.proc.terminated or env.proc.code is not None


def test_start_lock_is_released_when_popen_fails(env):
    journal = []
    lock = SpyLock(journal)

    def popen(cmd, **kw):
        raise OSError(2, "introuvable")

    with pytest.raises(Aria2Error):
        env.run(popen=popen, start_lock=lock)
    assert journal == ["acquire", "release"]


def test_cancel_while_waiting_for_start_lock_never_starts_aria2(env, monkeypatch):
    import threading

    monkeypatch.setattr(ac, "START_LOCK_POLL", 0.01)
    lock = threading.Lock()
    lock.acquire()  # un autre téléchargement démarre
    try:
        with pytest.raises(Aria2Cancelled):
            env.run(start_lock=lock, is_cancelled=lambda: True)
    finally:
        lock.release()
    assert env.popen_calls == []


def test_module_start_lock_is_used_by_default(env, monkeypatch):
    journal = []
    spy = SpyLock(journal)
    monkeypatch.setattr(ac, "aria2_start_lock", spy)
    _finish_script(env)
    env.run()
    assert journal == ["acquire", "release"]


def test_two_concurrent_downloads_never_overlap_their_startup(tmp_path):
    import threading
    import time

    state = {"in_start": 0, "max": 0}
    guard = threading.Lock()
    lock = threading.Lock()

    def make(index):
        env = Env(tmp_path / f"e{index}")
        env.control = tmp_path / f"e{index}" / "control"
        _finish_script(env)
        real_popen, real_rpc = env.popen, env.rpc

        def popen(cmd, **kw):
            with guard:
                state["in_start"] += 1
                state["max"] = max(state["max"], state["in_start"])
            time.sleep(0.05)  # fenêtre « port libre -> écoute »
            return real_popen(cmd, **kw)

        def rpc(method, params=None):
            if method == "aria2.getVersion":
                with guard:
                    state["in_start"] -= 1
            return real_rpc(method, params)

        return env, popen, rpc

    envs = []
    for index in range(2):
        (tmp_path / f"e{index}").mkdir()
        envs.append(make(index))
    errors = []

    def go(env, popen, rpc):
        try:
            env.run(popen=popen, rpc=rpc, start_lock=lock)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=go, args=e) for e in envs]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    assert state["max"] == 1


def test_reserve_bytes_called_once_with_total_before_downloading(env):
    reserved = []

    def script(poll):
        if poll < 3:
            return [item("active", 4000, poll * 1000)], []
        (env.content / "f").write_bytes(b"1")
        return [], [item("complete", 4000, 4000)]

    env.script = script
    seen_polls = []
    env.run(
        reserve_bytes=lambda n: (reserved.append(n), seen_polls.append(env.polls)),
    )
    assert reserved == [4000]
    assert seen_polls == [1]  # dès le premier cycle, avant tout téléchargement


def test_reserve_bytes_failure_aborts_and_stops_aria2(env):
    env.script = lambda p: ([item("active", 4000, 0)], [])

    def refuse(nbytes):
        raise Aria2Error("Espace disque insuffisant en parallèle : test")

    with pytest.raises(Aria2Error, match="en parallèle"):
        env.run(reserve_bytes=refuse)
    assert env.proc.terminated
    assert "aria2.shutdown" not in env.calls


def test_on_info_reports_ports_and_connections_but_never_the_secret(env):
    infos = []
    env.script = lambda p: (
        ([item("active", 1000, 100, connections="7")], [])
        if p == 1
        else (
            (env.content / "f").write_bytes(b"1"),
            ([], [item("complete", 1000, 1000)]),
        )[1]
    )
    env.run(on_info=infos.append)

    first = infos[0]
    assert first["binary"] == "aria2c"
    assert {"rpc_port", "listen_port", "dht_port"} <= set(first)
    assert any(i.get("connections") == 7 and i.get("total") == 1000 for i in infos)
    secret = (env.control / "aria2.conf").read_text().split(
        "rpc-secret=", 1
    )[1].split("\n", 1)[0]
    assert secret and secret not in repr(infos)


def test_failing_on_info_never_breaks_the_download(env):
    _finish_script(env)

    def broken(info):
        raise RuntimeError("affichage cassé")

    assert env.run(on_info=broken) == [env.content / "f"]
