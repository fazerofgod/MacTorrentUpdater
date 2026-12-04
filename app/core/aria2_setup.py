"""Installation d'aria2 via Homebrew (sous-processus annulable, sans shell).

Ce module ne dépend pas de Qt : le worker qui l'utilise vit dans
app/ui/aria2_install_worker.py. Homebrew lui-même n'est jamais installé ici.
"""

from __future__ import annotations

import collections
import os
import queue
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

BREW_FALLBACKS = ("/opt/homebrew/bin/brew", "/usr/local/bin/brew")
BREW_MISSING_MESSAGE = (
    "Homebrew est introuvable : installe-le depuis https://brew.sh "
    "puis réessaie."
)
INSTALL_TIMEOUT = 15 * 60.0
CANCEL_POLL = 0.2
KILL_GRACE = 5.0
# Délai laissé au lecteur de sortie une fois brew terminé : un petit-enfant
# qui garde le tube ouvert ne doit pas retarder le retour.
EXIT_GRACE = 1.5
TAIL_LINES = 12
SAFE_PATH = (
    "/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/local/sbin:"
    "/usr/bin:/bin:/usr/sbin:/sbin"
)


class Aria2SetupError(Exception):
    """Échec de l'installation ; le message est destiné à l'utilisateur."""


class Aria2SetupCancelled(Exception):
    """Installation interrompue à la demande de l'utilisateur."""


def _is_executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def find_brew(
    env: dict | None = None,
    *,
    which: Callable = shutil.which,
    fallbacks: tuple[str, ...] = BREW_FALLBACKS,
    is_executable: Callable[[Path], bool] = _is_executable,
) -> Path | None:
    """Chemin absolu de `brew` : PATH d'abord, puis les emplacements usuels."""
    env = os.environ if env is None else env
    found = which("brew", path=env.get("PATH"))
    if found:
        candidate = Path(found)
        if candidate.is_absolute():
            return candidate
    for fixed in fallbacks:
        candidate = Path(fixed)
        if is_executable(candidate):
            return candidate
    return None


def install_env(base: dict | None = None) -> dict:
    """Environnement non interactif, sans mise à jour ni télémétrie brew."""
    env = dict(os.environ if base is None else base)
    env.update(
        HOMEBREW_NO_AUTO_UPDATE="1",
        HOMEBREW_NO_ANALYTICS="1",
        NONINTERACTIVE="1",
        PATH=SAFE_PATH,
    )
    return env


def brew_install_command(brew: Path | str) -> list[str]:
    return [str(brew), "install", "aria2"]


def _stop(proc, *, group: bool) -> None:
    """Termine brew (et ses enfants si possible), puis force après un délai."""

    def send(sig) -> None:
        if group:
            try:
                os.killpg(proc.pid, sig)
                return
            except (OSError, ProcessLookupError):
                pass
        if sig == signal.SIGKILL:
            proc.kill()
        else:
            proc.terminate()

    send(signal.SIGTERM)
    try:
        proc.wait(timeout=KILL_GRACE)
    except subprocess.TimeoutExpired:
        send(signal.SIGKILL)
        try:
            proc.wait(timeout=KILL_GRACE)
        except subprocess.TimeoutExpired:
            pass


def run_brew_install(
    brew: Path | str,
    *,
    on_line: Callable[[str], None] | None = None,
    is_cancelled: Callable[[], bool] = lambda: False,
    popen: Callable = subprocess.Popen,
    timeout: float = INSTALL_TIMEOUT,
    env: dict | None = None,
) -> None:
    """Lance `brew install aria2` ; relaie chaque ligne de sortie à `on_line`.

    Lève Aria2SetupCancelled (annulation), Aria2SetupError (échec, délai
    dépassé, brew inexécutable). `on_line` est appelée depuis ce thread.
    """
    cmd = brew_install_command(brew)
    real = popen is subprocess.Popen
    kwargs = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "env": install_env() if env is None else env,
        "text": True,
        "errors": "replace",
        "shell": False,
    }
    if real:
        kwargs["start_new_session"] = True
    try:
        proc = popen(cmd, **kwargs)
    except OSError as exc:
        raise Aria2SetupError(
            f"Impossible de lancer Homebrew ({exc})."
        ) from exc

    lines: queue.Queue = queue.Queue()

    def reader() -> None:
        try:
            for line in proc.stdout:
                lines.put(line)
        except (OSError, ValueError):
            pass
        finally:
            lines.put(None)

    thread = threading.Thread(target=reader, name="brew-output", daemon=True)
    thread.start()

    tail: collections.deque = collections.deque(maxlen=TAIL_LINES)
    deadline = time.monotonic() + timeout
    eof = False
    exited_at: float | None = None

    def drain(block: float) -> None:
        nonlocal eof
        try:
            item = lines.get(timeout=block)
        except queue.Empty:
            return
        while True:
            if item is None:
                eof = True
            else:
                text = item.rstrip()
                if text:
                    tail.append(text)
                    if on_line is not None:
                        on_line(text)
            try:
                item = lines.get_nowait()
            except queue.Empty:
                return

    try:
        while True:
            if is_cancelled():
                _stop(proc, group=real)
                raise Aria2SetupCancelled()
            if time.monotonic() >= deadline:
                _stop(proc, group=real)
                raise Aria2SetupError(
                    f"L'installation d'aria2 a dépassé {int(timeout // 60)} "
                    "minutes et a été interrompue."
                )
            drain(CANCEL_POLL)
            if eof:
                break
            if proc.poll() is not None:
                # brew est fini mais le tube reste ouvert (petit-enfant) :
                # courte marge pour lire la fin de la sortie, puis on rend
                # le statut sans attendre l'EOF.
                now = time.monotonic()
                if exited_at is None:
                    exited_at = now
                elif now - exited_at >= EXIT_GRACE:
                    break
        try:
            code = proc.wait(timeout=KILL_GRACE)
        except subprocess.TimeoutExpired:
            _stop(proc, group=real)
            raise Aria2SetupError(
                "Homebrew ne se termine pas : installation interrompue."
            ) from None
    except BaseException:
        if proc.poll() is None:
            _stop(proc, group=real)
        raise

    if eof:
        thread.join(timeout=1.0)
    drain(0)
    if code != 0:
        details = "\n".join(tail)
        message = f"brew install aria2 a échoué (code {code})."
        if details:
            message += f"\n{details}"
        raise Aria2SetupError(message)
