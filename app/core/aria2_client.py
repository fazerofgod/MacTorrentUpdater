"""Téléchargement d'un torrent local via aria2c (sous-processus, JSON-RPC).

Sécurité : aria2c est lancé avec une liste d'arguments (jamais de shell), un
secret RPC aléatoire stocké dans un fichier 0600 (hors de la ligne de
commande), une écoute limitée à 127.0.0.1 et un arrêt lié à notre processus.
"""

from __future__ import annotations

import logging
import os
import secrets
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

import requests

INSTALL_HINT = "aria2 est introuvable. Installe-le avec : brew install aria2"

ENV_VAR = "MACTORRENT_ARIA2C"
STARTUP_TIMEOUT = 10.0
TERMINATE_TIMEOUT = 5.0
POLL_INTERVAL = 0.5
RPC_TIMEOUT = 3
# Délai de la sonde « aria2c --version » (appelée depuis le thread UI).
PROBE_TIMEOUT = 2.0
MAX_RPC_FAILURES = 10
DISK_MARGIN = 256 * 2**20
FIXED_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin")
STATUS_KEYS = [
    "gid",
    "status",
    "totalLength",
    "completedLength",
    "downloadSpeed",
    "errorCode",
    "errorMessage",
    "seeder",
    "connections",
]
# Intervalle de sondage du verrou de démarrage (annulation possible).
START_LOCK_POLL = 0.2


class Aria2Error(Exception):
    """Échec du téléchargement ; le message est destiné à l'utilisateur."""


class Aria2NotFound(Aria2Error):
    """aria2c est absent de la machine."""

    def __init__(self, message: str = INSTALL_HINT):
        super().__init__(message)


class Aria2Cancelled(Exception):
    """Téléchargement interrompu à la demande de l'utilisateur."""


# --------------------------------------------------------------------------
# Localisation du binaire
# --------------------------------------------------------------------------


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


# Dernier aria2c trouvé avec la configuration par défaut (évite de relancer
# la sonde à chaque clic).
_found: Path | None = None


def invalidate_aria2_cache() -> None:
    """Oublie le dernier aria2c trouvé (après une installation, par ex.)."""
    global _found
    _found = None


def _is_aria2(
    path: Path, run: Callable, timeout: float = PROBE_TIMEOUT
) -> bool:
    if not path.is_file() or not os.access(path, os.X_OK):
        return False
    try:
        result = run(
            [str(path), "--version"],
            capture_output=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    output = (result.stdout or b"") + (result.stderr or b"")
    if isinstance(output, str):
        output = output.encode()
    return result.returncode == 0 and b"aria2" in output.lower()


def find_aria2c(
    *,
    env: dict | None = None,
    which: Callable = shutil.which,
    run: Callable = subprocess.run,
    repo_root: Path | None = None,
    probe_timeout: float = PROBE_TIMEOUT,
) -> Path | None:
    """Retourne le chemin absolu d'aria2c, ou None s'il est introuvable.

    Avec les paramètres par défaut, le premier succès est mémorisé (revérifié
    sans lancer de processus : fichier présent et exécutable).
    """
    global _found
    cacheable = (
        env is None
        and which is shutil.which
        and run is subprocess.run
        and repo_root is None
    )
    if cacheable and _found is not None:
        if _found.is_file() and os.access(_found, os.X_OK):
            return _found
        _found = None
    env = os.environ if env is None else env
    root = repo_root if repo_root is not None else _repo_root()

    candidates: list[Path] = []
    configured = env.get(ENV_VAR)
    if configured:
        candidates.append(Path(configured))
    candidates.append(root / "bin" / "aria2c")
    found = which("aria2c")
    if found:
        candidates.append(Path(found))
    candidates.extend(Path(directory) / "aria2c" for directory in FIXED_DIRS)

    seen: set[Path] = set()
    for candidate in candidates:
        if not candidate.is_absolute():
            continue
        if candidate in seen:
            continue
        seen.add(candidate)
        if _is_aria2(candidate, run, probe_timeout):
            if cacheable:
                _found = candidate
            return candidate
    return None


def require_aria2c(**kwargs) -> Path:
    """Comme find_aria2c, mais lève Aria2NotFound si absent."""
    path = find_aria2c(**kwargs)
    if path is None:
        raise Aria2NotFound()
    return path


# --------------------------------------------------------------------------
# Lancement
# --------------------------------------------------------------------------


# Verrou global : free_port -> écriture de la conf -> Popen -> RPC prêt. Il
# évite que deux téléchargements simultanés se disputent le même port (la
# fenêtre entre « port libre » et « aria2 écoute » est inévitable).
aria2_start_lock = threading.Lock()


def free_port(udp: bool = False) -> int:
    """Réserve brièvement un port libre sur 127.0.0.1 (TCP, ou UDP)."""
    kind = socket.SOCK_DGRAM if udp else socket.SOCK_STREAM
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _distinct_ports() -> tuple[int, int, int]:
    """(RPC, écoute BitTorrent TCP, DHT UDP) tous différents."""
    ports: list[int] = []
    for udp in (False, False, True):
        for _ in range(20):
            candidate = free_port(udp)
            if candidate not in ports:
                break
        ports.append(candidate)
    return ports[0], ports[1], ports[2]


def _acquire_cancellable(
    lock, cancelled: Callable[[], bool], interval: float = START_LOCK_POLL
) -> None:
    """Prend `lock` par sondage ; lève Aria2Cancelled si annulé en attendant."""
    while not lock.acquire(timeout=interval):
        if cancelled():
            raise Aria2Cancelled()


def write_conf(
    control_dir: Path,
    content_dir: Path,
    *,
    port: int,
    secret: str,
    pid: int | None = None,
    listen_port: int | None = None,
    dht_port: int | None = None,
) -> Path:
    """Écrit aria2.conf (O_EXCL, 0600) dans le dossier de contrôle.

    Chaque instance a ses propres ports d'écoute BitTorrent/DHT et son
    fichier DHT dans `control_dir` : deux aria2 simultanés ne se gênent pas.
    """
    control_dir = Path(control_dir).absolute()
    content_dir = Path(content_dir).absolute()
    lines = [
        "enable-rpc=true",
        "rpc-listen-all=false",
        f"rpc-listen-port={port}",
        f"rpc-secret={secret}",
        f"dir={content_dir}",
        "seed-time=0",
        "allow-overwrite=false",
        "auto-file-renaming=false",
        "file-allocation=none",
        "bt-enable-lpd=false",
        "bt-save-metadata=false",
        f"stop-with-process={pid if pid is not None else os.getpid()}",
        "console-log-level=warn",
        "summary-interval=0",
        "check-certificate=true",
        f"log={control_dir / 'aria2.log'}",
        "log-level=warn",
        f"dht-file-path={control_dir / 'dht.dat'}",
        f"dht-file-path6={control_dir / 'dht6.dat'}",
    ]
    if listen_port is not None:
        lines.append(f"listen-port={listen_port}")
    if dht_port is not None:
        lines.append(f"dht-listen-port={dht_port}")
    conf = control_dir / "aria2.conf"
    descriptor = os.open(
        conf, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
    )
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return conf


def build_command(
    aria2c: Path, conf_path: Path, torrent: Path
) -> list[str]:
    """Ligne de commande : liste d'arguments, chemins absolus, sans shell."""
    return [
        str(Path(aria2c).absolute()),
        f"--conf-path={Path(conf_path).absolute()}",
        str(Path(torrent).absolute()),
    ]


def _make_rpc(port: int, secret: str) -> Callable:
    session = requests.Session()
    session.trust_env = False
    url = f"http://127.0.0.1:{port}/jsonrpc"

    def call(method: str, params: list | None = None):
        payload = {
            "jsonrpc": "2.0",
            "id": "mtu",
            "method": method,
            "params": [f"token:{secret}", *(params or [])],
        }
        response = session.post(url, json=payload, timeout=RPC_TIMEOUT)
        data = response.json()
        if "error" in data:
            error = data["error"]
            message = (
                error.get("message") if isinstance(error, dict) else error
            )
            raise Aria2Error(f"aria2 a refusé la requête : {message}")
        return data.get("result")

    return call


def _terminate(proc, timeout: float = TERMINATE_TIMEOUT) -> None:
    """terminate, attente bornée, puis kill ; ne lève jamais."""
    try:
        if proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=timeout)
            return
        except subprocess.TimeoutExpired:
            pass
        proc.kill()
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            logging.error("aria2c ne s'arrête pas (pid %s)", proc.pid)
    except OSError as exc:
        logging.warning("Arrêt d'aria2c : %s", exc)


# --------------------------------------------------------------------------
# Contrôle des résultats
# --------------------------------------------------------------------------


def remove_control_files(content_dir: Path) -> None:
    for path in Path(content_dir).rglob("*.aria2"):
        try:
            if path.is_file() and not path.is_symlink():
                path.unlink()
        except OSError as exc:
            logging.warning("Suppression de %s impossible : %s", path, exc)


def collect_results(content_dir: Path) -> list[Path]:
    """Vérifie que tout reste dans content_dir et retourne les entrées."""
    root = Path(os.path.realpath(content_dir))
    for current, dirs, files in os.walk(content_dir, followlinks=False):
        for name in dirs + files:
            path = Path(current) / name
            real = Path(os.path.realpath(path))
            if real != root and root not in real.parents:
                raise Aria2Error(
                    "Le téléchargement contient un lien qui sort de son "
                    "dossier : opération refusée."
                )
    entries = sorted(Path(content_dir).iterdir())
    if not entries:
        raise Aria2Error("Le téléchargement n'a produit aucun fichier.")
    return entries


def _describe_error(item: dict) -> str:
    code = str(item.get("errorCode", "?"))
    detail = item.get("errorMessage") or ""
    known = {
        "9": "espace disque insuffisant",
        "19": "résolution DNS impossible",
        "6": "problème réseau",
        "7": "arrêt avant la fin du téléchargement",
        "24": "autorisation refusée",
        "13": "un fichier existe déjà et n'est pas écrasé",
        "12": "ce torrent est déjà en cours de téléchargement",
    }.get(code)
    text = f"aria2 a signalé une erreur (code {code}"
    text += f", {known})" if known else ")"
    return f"{text} : {detail}" if detail else text


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def download_content(
    torrent: Path,
    content_dir: Path,
    control_dir: Path,
    *,
    aria2c: Path,
    on_progress: Callable[[int, int, int], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    popen: Callable = subprocess.Popen,
    rpc: Callable | None = None,
    stall_seconds: float = 180,
    max_bytes: int = 20 * 2**30,
    disk_usage: Callable = shutil.disk_usage,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    poll_interval: float = POLL_INTERVAL,
    startup_timeout: float = STARTUP_TIMEOUT,
    reserve_bytes: Callable[[int], None] | None = None,
    on_info: Callable[[dict], None] | None = None,
    start_lock=None,
) -> list[Path]:
    """Télécharge le contenu du torrent et retourne les entrées de content_dir.

    on_progress(completed, total, speed) est appelé à chaque cycle de polling.
    rpc(method, params) est injectable ; par défaut JSON-RPC sur 127.0.0.1.
    reserve_bytes(total) est appelé une fois, dès que la taille totale est
    connue et avant le téléchargement ; il peut lever Aria2Error (espace
    disque promis à d'autres installations en parallèle).
    on_info(dict) reçoit des informations non sensibles : au démarrage
    {binary, rpc_port, listen_port, dht_port}, puis à chaque cycle
    {total, connections}. Jamais le secret RPC.
    start_lock : verrou de démarrage (par défaut `aria2_start_lock`) tenu
    pendant « port libre -> conf -> Popen -> RPC prêt ».
    Lève Aria2Error (message français) ou Aria2Cancelled.
    """
    torrent = Path(torrent).absolute()
    content_dir = Path(content_dir).absolute()
    control_dir = Path(control_dir).absolute()
    cancelled = is_cancelled or (lambda: False)

    if not torrent.is_file():
        raise Aria2Error("Le fichier .torrent local est introuvable.")
    content_dir.mkdir(parents=True, exist_ok=True)
    control_dir.mkdir(parents=True, exist_ok=True)

    lock = aria2_start_lock if start_lock is None else start_lock
    _acquire_cancellable(lock, cancelled)
    proc = None
    try:
        try:
            port, listen_port, dht_port = _distinct_ports()
            token = secrets.token_urlsafe(24)
            call = rpc if rpc is not None else _make_rpc(port, token)
            conf = write_conf(
                control_dir,
                content_dir,
                port=port,
                secret=token,
                pid=os.getpid(),
                listen_port=listen_port,
                dht_port=dht_port,
            )
            command = build_command(aria2c, conf, torrent)
            try:
                proc = popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    cwd=str(control_dir),
                    close_fds=True,
                    shell=False,
                )
            except OSError as exc:
                raise Aria2Error(
                    f"Impossible de lancer aria2 : {exc.strerror or exc}"
                )
            _wait_ready(
                proc, call, cancelled, sleep, monotonic, startup_timeout
            )
        finally:
            # Relâché dès que le RPC répond (ou en cas d'échec).
            lock.release()
        _notify_info(
            on_info,
            {
                "binary": Path(aria2c).name,
                "rpc_port": port,
                "listen_port": listen_port,
                "dht_port": dht_port,
            },
        )
        _poll_until_complete(
            proc,
            call,
            on_progress,
            cancelled,
            content_dir,
            stall_seconds,
            max_bytes,
            disk_usage,
            sleep,
            monotonic,
            poll_interval,
            reserve_bytes,
            on_info,
        )
        try:
            call("aria2.shutdown", [])
        except Exception as exc:  # noqa: BLE001 - repli terminate/kill
            logging.debug("aria2.shutdown a échoué : %s", exc)
        _terminate(proc)
    finally:
        if proc is not None:
            _terminate(proc)

    remove_control_files(content_dir)
    return collect_results(content_dir)


def _notify_info(on_info, info: dict) -> None:
    """Transmet des informations d'affichage ; ne casse jamais le flux."""
    if on_info is None:
        return
    try:
        on_info(info)
    except Exception:  # noqa: BLE001 - simple affichage
        logging.debug("on_info a échoué", exc_info=True)


def _wait_ready(proc, call, cancelled, sleep, monotonic, timeout) -> None:
    deadline = monotonic() + timeout
    while True:
        if cancelled():
            raise Aria2Cancelled()
        code = proc.poll()
        if code is not None:
            raise Aria2Error(
                f"aria2 s'est arrêté au démarrage (code {code})."
            )
        try:
            call("aria2.getVersion", [])
            return
        except Aria2Error:
            raise
        except Exception:  # noqa: BLE001 - pas encore à l'écoute
            pass
        if monotonic() >= deadline:
            raise Aria2Error(
                "aria2 n'a pas répondu au démarrage "
                f"(délai de {int(timeout)} s dépassé)."
            )
        sleep(0.2)


def _poll_until_complete(
    proc,
    call,
    on_progress,
    cancelled,
    content_dir,
    stall_seconds,
    max_bytes,
    disk_usage,
    sleep,
    monotonic,
    poll_interval,
    reserve_bytes=None,
    on_info=None,
) -> None:
    last_completed = -1
    reserved = False
    last_change = monotonic()
    failures = 0
    disk_checked_total = -1

    while True:
        if cancelled():
            raise Aria2Cancelled()

        try:
            active = call("aria2.tellActive", [STATUS_KEYS]) or []
            waiting = call("aria2.tellWaiting", [0, 100, STATUS_KEYS]) or []
            stopped = call("aria2.tellStopped", [0, 100, STATUS_KEYS]) or []
            failures = 0
        except Aria2Error:
            raise
        except Exception as exc:  # noqa: BLE001 - erreurs réseau transitoires
            failures += 1
            code = proc.poll()
            if code is not None:
                raise Aria2Error(
                    f"aria2 s'est arrêté de façon inattendue (code {code})."
                )
            if failures >= MAX_RPC_FAILURES:
                raise Aria2Error(
                    "Communication avec aria2 perdue : "
                    f"{type(exc).__name__}."
                )
            sleep(poll_interval)
            continue

        for item in stopped:
            status = item.get("status")
            if status == "error":
                raise Aria2Error(_describe_error(item))
            if status == "removed":
                raise Aria2Error("Le téléchargement a été retiré d'aria2.")

        items = [*active, *waiting, *stopped]
        total = sum(_int(i.get("totalLength")) for i in items)
        completed = sum(_int(i.get("completedLength")) for i in items)
        speed = sum(_int(i.get("downloadSpeed")) for i in active)

        if total > max_bytes:
            raise Aria2Error(
                "Téléchargement trop volumineux : "
                f"{total / 2**30:.1f} Go (plafond {max_bytes / 2**30:.0f} Go)."
            )
        if total and not reserved and reserve_bytes is not None:
            reserved = True
            reserve_bytes(total)  # peut lever Aria2Error
        if total and total != disk_checked_total:
            disk_checked_total = total
            try:
                free = disk_usage(content_dir).free
            except OSError:
                free = None
            if free is not None and total - completed > free - DISK_MARGIN:
                raise Aria2Error(
                    "Espace disque insuffisant : "
                    f"{total / 2**30:.1f} Go requis, "
                    f"{free / 2**30:.1f} Go libres."
                )

        if on_progress is not None:
            on_progress(completed, total, speed)
        if on_info is not None:
            _notify_info(
                on_info,
                {
                    "total": total,
                    "connections": sum(
                        _int(i.get("connections")) for i in active
                    ),
                },
            )

        seeding = bool(active) and all(
            i.get("seeder") == "true"
            or (
                _int(i.get("totalLength")) > 0
                and _int(i.get("completedLength"))
                == _int(i.get("totalLength"))
            )
            for i in active
        )
        finished = bool(
            not waiting
            and stopped
            and all(i.get("status") == "complete" for i in stopped)
            and (not active or seeding)
        ) or bool(not waiting and seeding and not stopped)
        if finished:
            if on_progress is not None and total:
                on_progress(total, total, 0)
            return

        code = proc.poll()
        if code is not None:
            raise Aria2Error(
                "aria2 s'est arrêté avant la fin du téléchargement "
                f"(code {code})."
            )

        now = monotonic()
        if completed > last_completed:
            last_completed = completed
            last_change = now
        elif now - last_change >= stall_seconds:
            raise Aria2Error(
                f"Téléchargement bloqué : aucune progression depuis "
                f"{int(stall_seconds)} s (aucune source disponible ?)."
            )

        sleep(poll_interval)
