"""Gestionnaire de mises à jour en parallèle (une AppInstallWorker par app).

Chaque installation est identifiée par une clé (`installation_id`) ; l'état,
la progression et les signaux sont isolés par clé. La concurrence est bornée
(`max_parallel`, relu à chaque dispatch) et les ressources partagées sont
protégées :

- réparation : une seule invite administrateur (osascript) à la fois ;
- disque : `DiskLedger` comptabilise les octets promis aux autres installs ;
- cible : deux installations vers la même app ne s'échangent jamais ensemble.

Le verrou de démarrage d'aria2 (ports) vit dans `aria2_client`.
"""

from __future__ import annotations

import dataclasses
import logging
import os
import shutil
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, Qt, Signal

from app.core.aria2_client import DISK_MARGIN, Aria2Error
from app.core.installer import InstallCancelled
from app.ui.install_worker import (
    PROGRESS_LABELS,
    AppInstallWorker,
    InstallSteps,
    accepted_kwargs,
)

LOCK_POLL = 0.2
DEFAULT_LABEL = "En cours"
REPAIR_CANCELLED_WARNING = "Réparation des droits annulée."
UNEXPECTED_END = "Mise à jour interrompue de façon inattendue (voir le journal)."

TERMINAL = ("done", "failed", "cancelled")


# --------------------------------------------------------------------------
# Ressources partagées
# --------------------------------------------------------------------------


def acquire_polling(
    lock,
    is_cancelled: Callable[[], bool] | None = None,
    interval: float = LOCK_POLL,
    on_wait: Callable[[], None] | None = None,
) -> bool:
    """Prend `lock` par sondage. False si annulé pendant l'attente."""
    if lock.acquire(blocking=False):
        return True
    if on_wait is not None:
        try:
            on_wait()
        except Exception:  # noqa: BLE001 - simple affichage
            logging.debug("on_wait a échoué", exc_info=True)
    while not lock.acquire(timeout=interval):
        if is_cancelled is not None and is_cancelled():
            return False
    return True


class DiskLedger:
    """Octets déjà promis aux installations en cours (thread-safe).

    Estimation prudente : les octets déjà écrits par les autres téléchargements
    sont aussi vus dans l'espace libre, donc comptés deux fois.
    """

    def __init__(self, margin: int = DISK_MARGIN):
        self._lock = threading.Lock()
        self._reserved: dict[str, int] = {}
        self.margin = margin

    def reserve(self, key: str, nbytes: int, free_bytes: int) -> None:
        """Réserve `nbytes` pour `key` ou lève Aria2Error (rien n'est noté)."""
        nbytes = max(0, int(nbytes))
        with self._lock:
            others = sum(v for k, v in self._reserved.items() if k != key)
            if nbytes + others + self.margin > free_bytes:
                raise Aria2Error(
                    "Espace disque insuffisant en parallèle : "
                    f"{nbytes / 2**30:.1f} Go requis, "
                    f"{others / 2**30:.1f} Go déjà réservés par d'autres "
                    f"mises à jour, {free_bytes / 2**30:.1f} Go libres."
                )
            self._reserved[key] = nbytes

    def release(self, key: str) -> None:
        with self._lock:
            self._reserved.pop(key, None)

    def reserved(self, key: str) -> int:
        with self._lock:
            return self._reserved.get(key, 0)

    def total_reserved(self) -> int:
        with self._lock:
            return sum(self._reserved.values())


class TargetLocks:
    """Un verrou par chemin cible résolu (compté, nettoyé à la libération)."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, list] = {}  # chemin -> [verrou, références]

    @staticmethod
    def normalize(target) -> str:
        return os.path.realpath(str(target))

    def acquire(
        self,
        target,
        is_cancelled: Callable[[], bool] | None = None,
        interval: float = LOCK_POLL,
        on_wait: Callable[[], None] | None = None,
    ) -> str | None:
        """Retourne le jeton à passer à release(), ou None si annulé."""
        path = self.normalize(target)
        with self._guard:
            entry = self._locks.setdefault(path, [threading.Lock(), 0])
            entry[1] += 1
        if acquire_polling(entry[0], is_cancelled, interval, on_wait):
            return path
        self._drop(path)
        return None

    def release(self, token: str) -> None:
        with self._guard:
            entry = self._locks.get(token)
        if entry is not None:
            entry[0].release()
        self._drop(token)

    def _drop(self, path: str) -> None:
        with self._guard:
            entry = self._locks.get(path)
            if entry is None:
                return
            entry[1] -= 1
            if entry[1] <= 0:
                del self._locks[path]

    def active_paths(self) -> list[str]:
        with self._guard:
            return sorted(self._locks)


# --------------------------------------------------------------------------
# Gestionnaire
# --------------------------------------------------------------------------


@dataclass
class _Job:
    key: str
    row: dict
    page_url: str
    torrents_dir: Path
    work_root: Path
    applications_dir: Path | None
    name: str = ""
    provider: str = ""
    torrent_id: str = ""


class _Relay(QObject):
    """Associe les signaux (sans clé) d'un worker à sa clé, côté manager."""

    def __init__(self, manager: "InstallManager", key: str):
        super().__init__(manager)
        self._manager = manager
        self._key = key

    def on_progress(self, message, percent, stage, total):
        self._manager._on_progress(self._key, message, percent)

    def on_stage(self, stage_key, text):
        self._manager._on_stage(self._key, stage_key, text)

    def on_installed(self, info):
        self._manager._on_installed(self._key, info)

    def on_failed(self, stage_key, message):
        self._manager._on_failed(self._key, stage_key, message)

    def on_event(self, level, stage_key, message):
        self._manager._on_worker_event(self._key, level, stage_key, message)

    def on_finished(self):
        self._manager._on_finished(self._key)


@dataclass
class _Run:
    job: _Job
    worker: object
    relay: _Relay


class InstallManager(QObject):
    """File FIFO + pool borné d'installations, état isolé par clé."""

    queued = Signal(str)
    started = Signal(str)
    stage_changed = Signal(str, str, str)  # clé, clé d'étape, texte
    progress = Signal(str, int, str)  # clé, pourcentage, libellé d'étape
    installed = Signal(str, dict)
    failed = Signal(str, str, str)  # clé, clé d'étape, message
    cancelled = Signal(str)
    # clé, nom de l'app, niveau INFO/WARN/ERROR, clé d'étape, message
    event = Signal(str, str, str, str, str)
    finished = Signal(str)
    idle = Signal()

    # Émis depuis les threads de travail, relayé dans le thread du manager.
    _cross_event = Signal(str, str, str, str, str)

    def __init__(
        self,
        *,
        max_parallel: Callable[[], int] = lambda: 2,
        worker_factory: Callable = AppInstallWorker,
        steps_factory: Callable[[], InstallSteps] = InstallSteps,
        provider_resolver: Callable[[str], object] | None = None,
        disk_usage: Callable = shutil.disk_usage,
        clock: Callable[[], float] = time.monotonic,
        poll_interval: float = LOCK_POLL,
        repair_lock=None,
        ledger: DiskLedger | None = None,
        target_locks: TargetLocks | None = None,
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self._max_parallel = max_parallel
        self._worker_factory = worker_factory
        self._steps_factory = steps_factory
        # nom -> provider COURANT (sources reconstruites au changement).
        self._provider_resolver = provider_resolver
        self._disk_usage = disk_usage
        self._clock = clock
        self._poll = poll_interval
        self.repair_lock = repair_lock or threading.Lock()
        self.ledger = ledger or DiskLedger()
        self.target_locks = target_locks or TargetLocks()
        self._queue: deque[_Job] = deque()
        self._running: dict[str, _Run] = {}
        self._states: dict[str, dict] = {}
        self._busy = False
        self._closed = False
        self._dispatching = False
        self._cross_event.connect(
            self._forward_event, Qt.ConnectionType.QueuedConnection
        )

    # -- API publique ------------------------------------------------------

    def submit(
        self,
        key: str,
        row: dict,
        page_url: str,
        *,
        torrents_dir,
        work_root,
        applications_dir=None,
        provider: str = "",
        torrent_id: str = "",
    ) -> bool:
        """Met l'installation en file ; False si `key` est déjà active."""
        if self._closed or not key or self.is_active(key):
            return False
        job = _Job(
            key=key,
            row=row,
            page_url=page_url,
            torrents_dir=Path(torrents_dir),
            work_root=Path(work_root),
            applications_dir=(
                Path(applications_dir) if applications_dir is not None else None
            ),
            name=str(row.get("display_name") or row.get("name") or ""),
            provider=provider or "",
            torrent_id=torrent_id or "",
        )
        self._states[key] = {
            "percent": 0,
            "stage_key": "",
            "label": "En attente",
            "message": "",
            "status": "queued",
            "error": None,
        }
        self._queue.append(job)
        self._busy = True
        self._dispatch()
        if key in self.queued_keys():
            self.queued.emit(key)
            self._emit_event(
                job, "INFO", "torrent", "En attente d'une place libre."
            )
        return True

    def pump(self) -> None:
        """Relit `max_parallel` et démarre ce qui peut l'être."""
        self._dispatch()

    def cancel(self, key: str | None = None) -> None:
        keys = self.active_keys() if key is None else [key]
        for k in keys:
            job = next((j for j in self._queue if j.key == k), None)
            if job is not None:
                self._queue.remove(job)
                self._set_terminal(k, "cancelled")
                self.cancelled.emit(k)
                self.finished.emit(k)
                continue
            run = self._running.get(k)
            if run is not None:
                try:
                    run.worker.cancel()
                except Exception:  # noqa: BLE001
                    logging.exception("Annulation de %s", k)
        self._check_idle()

    def is_active(self, key: str) -> bool:
        return key in self._running or any(j.key == key for j in self._queue)

    def display_name(self, key: str) -> str:
        """Nom de la ligne au moment de la mise en file (vide si inconnu)."""
        run = self._running.get(key)
        if run is not None:
            return run.job.name
        return next((j.name for j in self._queue if j.key == key), "")

    def active_keys(self) -> list[str]:
        return self.running_keys() + self.queued_keys()

    def running_keys(self) -> list[str]:
        return list(self._running)

    def queued_keys(self) -> list[str]:
        return [j.key for j in self._queue]

    def critical_keys(self) -> list[str]:
        return [
            k
            for k, run in self._running.items()
            if getattr(run.worker, "critical", False)
        ]

    def any_critical(self) -> bool:
        return bool(self.critical_keys())

    def state(self, key: str) -> dict | None:
        state = self._states.get(key)
        return dict(state) if state is not None else None

    def forget(self, key: str) -> None:
        """Oublie l'état d'une installation terminée."""
        if not self.is_active(key):
            self._states.pop(key, None)

    def wait_all(self, timeout_ms: int) -> bool:
        """Attend les workers en cours avec UNE échéance globale.

        Les installations en file ne sont pas attendues (voir shutdown()).
        """
        deadline = self._clock() + max(0, timeout_ms) / 1000.0
        done = True
        for run in list(self._running.values()):
            remaining = max(0, int((deadline - self._clock()) * 1000))
            try:
                if not run.worker.wait(remaining):
                    done = False
            except Exception:  # noqa: BLE001
                logging.exception("Attente d'un worker")
                done = False
        return done

    def shutdown(self, timeout_ms: int = 5000) -> bool:
        """Vide la file, annule les workers puis les attend (échéance globale)."""
        self._closed = True
        for job in list(self._queue):
            self._queue.remove(job)
            self._set_terminal(job.key, "cancelled")
            self.cancelled.emit(job.key)
            self.finished.emit(job.key)
        for run in list(self._running.values()):
            try:
                run.worker.cancel()
            except Exception:  # noqa: BLE001
                logging.exception("Annulation de %s", run.job.key)
        ok = self.wait_all(timeout_ms)
        self._check_idle()
        return ok

    # -- dispatch ----------------------------------------------------------

    def _cap(self) -> int:
        try:
            return max(1, int(self._max_parallel()))
        except Exception:  # noqa: BLE001 - réglage illisible : prudence
            logging.exception("max_parallel illisible")
            return 1

    def _dispatch(self) -> None:
        if self._dispatching:
            return
        self._dispatching = True
        try:
            while self._queue and len(self._running) < self._cap():
                self._start(self._queue.popleft())
        finally:
            self._dispatching = False
        self._check_idle()

    def _check_idle(self) -> None:
        if self._busy and not self._running and not self._queue:
            self._busy = False
            self.idle.emit()

    def _start(self, job: _Job) -> None:
        key = job.key
        try:
            kwargs = {
                "torrents_dir": job.torrents_dir,
                "work_root": job.work_root,
            }
            if job.applications_dir is not None:
                kwargs["applications_dir"] = job.applications_dir
            worker = self._worker_factory(
                job.row, job.page_url, steps=self._build_steps(job), **kwargs
            )
        except Exception:  # noqa: BLE001 - un échec n'affecte pas les autres
            logging.exception("Création du worker de %s", key)
            self._abort_start(job, None, None)
            return

        relay = _Relay(self, key)
        run = _Run(job, worker, relay)
        queued = Qt.ConnectionType.QueuedConnection
        try:
            worker.progress.connect(relay.on_progress, queued)
            worker.stage_changed.connect(relay.on_stage, queued)
            worker.installed.connect(relay.on_installed, queued)
            worker.failed.connect(relay.on_failed, queued)
            if hasattr(worker, "event"):
                worker.event.connect(relay.on_event, queued)
            worker.finished.connect(relay.on_finished, queued)
            self._running[key] = run
            self._states[key].update(status="running", label=DEFAULT_LABEL)
            self.started.emit(key)
            worker.start()
        except Exception:  # noqa: BLE001
            logging.exception("Démarrage du worker de %s", key)
            self._running.pop(key, None)
            self._abort_start(job, worker, relay)

    def _abort_start(self, job: _Job, worker, relay) -> None:
        message = "Impossible de démarrer la mise à jour (voir le journal)."
        self._set_terminal(job.key, "failed", error=message)
        self.failed.emit(job.key, "torrent", message)
        self._dispose(worker, relay)
        self.finished.emit(job.key)

    # -- étapes enveloppées (ressources partagées) ----------------------------

    def _emit_event(self, job: _Job, level, stage_key, message) -> None:
        # Signal privé : sûr depuis un thread de travail (relayé en file).
        self._cross_event.emit(job.key, job.name, level, stage_key, message)

    def _forward_event(self, key, name, level, stage_key, message) -> None:
        self.event.emit(key, name, level, stage_key, message)

    def _build_steps(self, job: _Job) -> InstallSteps:
        base = self._steps_factory()
        return dataclasses.replace(
            base,
            fetch_torrent=self._route_fetch(job, base.fetch_torrent),
            download=self._wrap_download(job, base.download),
            replace=self._wrap_replace(job, base.replace),
            repair=(
                self._wrap_repair(job, base.repair)
                if base.repair is not None
                else None
            ),
        )

    def _route_fetch(self, job: _Job, original: Callable) -> Callable:
        """TorrentMac (ou source inconnue) : étape d'origine ; sinon le
        `download_torrent(torrent_id, dossier)` du provider courant."""
        if job.provider in ("", "torrentmac"):
            return original

        def fetch(_page_url, torrents_dir):
            provider = (
                self._provider_resolver(job.provider)
                if self._provider_resolver
                else None
            )
            download = getattr(provider, "download_torrent", None)
            if download is None:
                raise ValueError("Source indisponible : installation impossible")
            return download(job.torrent_id, torrents_dir)

        return fetch

    def _wrap_download(self, job: _Job, original: Callable) -> Callable:
        key = job.key

        def download(torrent, content_dir, control_dir, **kwargs):
            def reserve(nbytes: int) -> None:
                try:
                    free = self._disk_usage(content_dir).free
                except OSError:
                    return
                self.ledger.reserve(key, nbytes, free)

            kwargs = dict(kwargs)
            core = {
                name: kwargs.pop(name)
                for name in ("aria2c", "on_progress", "is_cancelled")
                if name in kwargs
            }
            kwargs["reserve_bytes"] = reserve
            return original(
                torrent,
                content_dir,
                control_dir,
                **core,
                **accepted_kwargs(original, kwargs),
            )

        return download

    def _wrap_replace(self, job: _Job, original: Callable) -> Callable:
        def replace(staged, target, *, critical, is_cancelled=None, **kwargs):
            cancelled = is_cancelled or (lambda: False)
            token = self.target_locks.acquire(
                target,
                cancelled,
                self._poll,
                lambda: self._emit_event(
                    job,
                    "WARN",
                    "install",
                    "Une autre mise à jour vise la même application : attente.",
                ),
            )
            if token is None:
                raise InstallCancelled()
            try:
                return original(staged, target, critical=critical, **kwargs)
            finally:
                self.target_locks.release(token)

        return replace

    def _wrap_repair(self, job: _Job, original: Callable) -> Callable:
        def repair(app_path, *, is_cancelled=None):
            cancelled = is_cancelled or (lambda: False)
            acquired = acquire_polling(
                self.repair_lock,
                cancelled,
                self._poll,
                lambda: self._emit_event(
                    job,
                    "INFO",
                    "quarantine",
                    "Réparation des droits en attente "
                    "(une autre réparation est en cours).",
                ),
            )
            if not acquired:
                self._emit_event(
                    job, "WARN", "quarantine", REPAIR_CANCELLED_WARNING
                )
                return [REPAIR_CANCELLED_WARNING]
            try:
                return original(app_path)
            finally:
                self.repair_lock.release()

        return repair

    # -- réception des signaux des workers -------------------------------------

    def _on_progress(self, key: str, message: str, percent: int) -> None:
        state = self._states.get(key)
        if state is None or key not in self._running:
            return
        state["percent"] = int(percent)
        state["message"] = message
        state["label"] = PROGRESS_LABELS.get(state["stage_key"], DEFAULT_LABEL)
        self.progress.emit(key, int(percent), state["label"])

    def _on_stage(self, key: str, stage_key: str, text: str) -> None:
        state = self._states.get(key)
        if state is None or key not in self._running:
            return
        state["stage_key"] = stage_key
        state["label"] = PROGRESS_LABELS.get(stage_key, DEFAULT_LABEL)
        self.stage_changed.emit(key, stage_key, text)

    def _on_installed(self, key: str, info: dict) -> None:
        if key not in self._running:
            return
        self._set_terminal(key, "done")
        self._states[key]["percent"] = 100
        self.installed.emit(key, info)

    def _on_failed(self, key: str, stage_key: str, message: str) -> None:
        if key not in self._running:
            return
        self._set_terminal(key, "failed", error=message)
        self.failed.emit(key, stage_key, message)

    def _on_worker_event(self, key, level, stage_key, message) -> None:
        run = self._running.get(key)
        if run is None:
            return
        name = getattr(run.worker, "app_name", "") or run.job.name
        self.event.emit(key, name, level, stage_key, message)

    def _on_finished(self, key: str) -> None:
        run = self._running.pop(key, None)
        if run is None:
            return
        try:
            state = self._states.get(key) or {}
            if state.get("status") not in TERMINAL:
                if getattr(run.worker, "cancelled", False):
                    self._set_terminal(key, "cancelled")
                    self.cancelled.emit(key)
                else:
                    self._set_terminal(key, "failed", error=UNEXPECTED_END)
                    self.failed.emit(key, state.get("stage_key", ""), UNEXPECTED_END)
        finally:
            self.ledger.release(key)
            self._dispose(run.worker, run.relay)
            self.finished.emit(key)
            self._dispatch()

    def _set_terminal(self, key: str, status: str, error: str | None = None):
        state = self._states.setdefault(
            key,
            {"percent": 0, "stage_key": "", "label": "", "message": ""},
        )
        state["status"] = status
        state["error"] = error

    @staticmethod
    def _dispose(worker, relay) -> None:
        """Libère worker et relais (deleteLater) sans jamais lever."""
        try:
            if worker is not None:
                if getattr(worker, "isRunning", None) and worker.isRunning():
                    worker.wait(200)
                worker.deleteLater()
            if relay is not None:
                relay.deleteLater()
        except Exception:  # noqa: BLE001
            logging.debug("Libération du worker", exc_info=True)
