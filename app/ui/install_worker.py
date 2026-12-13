"""Worker de mise à jour : torrent, téléchargement, extraction, installation."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import inspect
import logging
import os
from pathlib import Path
import re
import threading
import time
import uuid
from typing import Callable

import requests
from PySide6.QtCore import Signal

from app.core import aria2_client, installer
from app.core.aria2_client import Aria2Cancelled, Aria2Error
from app.core.installer import InstallCancelled, InstallError
from app.core.sparkle import numeric_version
from app.core.version_utils import is_strictly_newer
from app.core.torrentmac_download import download_torrent
from app.ui.log_events import NO_JOURNAL, redact, set_log_context
from app.ui.row_key import is_search_key
from app.ui.workers import CancellableWorker

TOTAL_STAGES = 5
EMIT_INTERVAL = 0.4

# (clé, libellé, pourcentage de début, pourcentage de fin) : progression
# cumulative 0-100. L'étape « quarantine » porte aussi la réparation.
STAGES = (
    ("torrent", "Récupération du torrent", 0, 3),
    ("download", "Téléchargement", 3, 70),
    ("extract", "Décompressage", 70, 88),
    ("install", "Installation", 88, 95),
    ("quarantine", "Vérification des droits", 95, 100),
)

# Sous-plages de l'étape « extract » : première extraction puis, si une
# archive imbriquée est détectée, re-décompressage.
EXTRACT_RANGE = (70, 82)
REEXTRACT_RANGE = (82, 88)

# Libellés affichés par l'interface, par clé d'étape (« reextract » est un
# événement de sous-étape de « extract », hors numérotation n/5).
PROGRESS_LABELS = {
    "torrent": "Téléchargement",
    "download": "Téléchargement",
    "extract": "Décompressage",
    "reextract": "Re-décompressage",
    "install": "Installation",
    "quarantine": "Vérification des droits",
}

# Nom d'étape affiché dans le journal (contexte `logging` et événements) :
# en minuscules, distinct des libellés courts de la pilule de la ligne.
LOG_STAGES = {
    "torrent": "téléchargement",
    "download": "téléchargement",
    "extract": "décompressage",
    "reextract": "re-décompressage",
    "install": "installation",
    "quarantine": "réparation des droits",
}


def log_stage_name(stage_key: str | None) -> str | None:
    """Nom d'étape du journal pour une clé d'étape (None si inconnue)."""
    if not stage_key:
        return None
    name = LOG_STAGES.get(stage_key)
    if name is None:
        label = PROGRESS_LABELS.get(stage_key)
        name = label.lower() if label else None
    return name


@dataclass
class InstallSteps:
    """Étapes injectables (les tests remplacent chacune d'elles).

    - fetch_torrent(page_url, torrents_dir) -> Path
    - find_aria2c() -> Path | None
    - download(torrent, content_dir, control_dir, *, aria2c, on_progress,
      is_cancelled) -> list[Path]
    - extract(content_dir, row, stage_dir, mnt_dir, *, is_cancelled
      [, on_progress(key, fraction)]) -> Path ; on_progress n'est transmis
      que si la fonction l'accepte
    - replace(staged_app, target, *, critical) -> list[str]
    - repair(target) -> list[str]  (non fatal ; retire aussi la quarantaine)
    - unquarantine(target) -> list[str]  (repli, seulement si repair est None)
    """

    fetch_torrent: Callable = download_torrent
    download: Callable = aria2_client.download_content
    extract: Callable = installer.extract_payload
    replace: Callable = installer.replace_app
    unquarantine: Callable | None = installer.remove_quarantine
    repair: Callable | None = installer.repair_app
    find_aria2c: Callable = aria2_client.find_aria2c


def _accepts_on_progress(func: Callable) -> bool:
    try:
        parameters = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False
    return "on_progress" in parameters or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()
    )


def accepted_kwargs(func: Callable, candidates: dict) -> dict:
    """Sous-ensemble de `candidates` que `func` accepte (étapes optionnelles)."""
    try:
        parameters = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return {}
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()):
        return dict(candidates)
    return {k: v for k, v in candidates.items() if k in parameters}


def _format_duration(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    if seconds < 60:
        return f"{seconds:.1f} s"
    minutes, rest = divmod(int(round(seconds)), 60)
    return f"{minutes} min {rest:02d} s"


class _LogTap(logging.Handler):
    """Capte les messages du journal qui concernent un chemin donné.

    Sert à savoir quelles actions de réparation ont réellement eu lieu ;
    filtré par chemin, donc sans croisement entre installations parallèles.
    """

    def __init__(self, needle: str):
        super().__init__(level=logging.DEBUG)
        self.needle = needle
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001
            return
        if self.needle in message:
            self.messages.append(message)


def _format_size(value: float) -> str:
    for unit in ("o", "Ko", "Mo", "Go"):
        if value < 1024 or unit == "Go":
            return f"{value:.0f} {unit}" if unit == "o" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} Go"


# Libellés du journal par nature de contenu (ordre : installer._NESTED_KINDS).
_PAYLOAD_LABELS = {
    "dmg": "image disque (.dmg)",
    "pkg": "paquet (.pkg)",
    "zip": "archive zip",
    "tar": "archive tar",
}

_STALE_LEFTOVER = re.compile(r"^\..+\.mtu-(?:new|old)-[0-9a-f]+$")


def _has_mount(directory: Path) -> bool:
    try:
        return os.path.ismount(directory) or any(
            os.path.ismount(p) for p in (directory / "mnt").iterdir()
        )
    except OSError:
        return False


def purge_stale_work(
    work_root: Path, applications_dir: Path = Path("/Applications")
) -> list[Path]:
    """Purge les restes d'installations interrompues, dans `work_root` seul.

    Supprime les zones de travail sans montage actif et les fichiers cachés
    `.*.mtu-new-*` / `.*.mtu-old-*` du dossier. `applications_dir` n'est
    jamais modifié : une sauvegarde `.mtu-old-*` peut être la seule copie de
    l'ancienne app, elle est seulement signalée dans le journal.
    Ne lève jamais ; retourne les chemins supprimés.
    """
    removed: list[Path] = []
    work_root = Path(work_root)
    try:
        entries = sorted(work_root.iterdir())  # instantané avant tout travail
    except OSError:
        entries = []
    for entry in entries:
        try:
            if _STALE_LEFTOVER.match(entry.name):
                pass  # reste caché d'un échange interrompu
            elif entry.is_symlink() or not entry.is_dir():
                continue
            elif _has_mount(entry):
                logging.warning("Zone de travail encore montée : %s", entry)
                continue
            if entry.is_dir() and not entry.is_symlink():
                installer.remove_tree(entry)
            else:
                entry.unlink()
            if entry.exists() or entry.is_symlink():
                logging.warning("Reste non supprimé : %s", entry)
            else:
                removed.append(entry)
        except Exception:  # noqa: BLE001 - nettoyage au mieux
            logging.exception("Purge de %s impossible", entry)

    try:
        backups = sorted(Path(applications_dir).glob(".*.mtu-old-*"))
    except OSError:
        backups = []
    if backups:
        logging.warning(
            "Sauvegardes d'anciennes versions trouvées dans %s (non "
            "supprimées, supprime-les à la main si la mise à jour a "
            "réussi) : %s",
            applications_dir,
            ", ".join(p.name for p in backups),
        )
    return removed


class AppInstallWorker(CancellableWorker):
    # message, pourcentage global, étape (1..5), nombre d'étapes
    progress = Signal(str, int, int, int)
    # clé d'étape, texte « Étape n/5 : libellé »
    stage_changed = Signal(str, str)
    installed = Signal(dict)
    # clé d'étape, message complet « Échec à l'étape n/5 « … » : … »
    failed = Signal(str, str)
    # niveau (INFO/WARN/ERROR), clé d'étape, message détaillé (journal riche)
    event = Signal(str, str, str)

    def __init__(
        self,
        row: dict,
        page_url: str,
        *,
        torrents_dir: Path,
        work_root: Path,
        applications_dir: Path = Path("/Applications"),
        steps: InstallSteps | None = None,
    ):
        super().__init__()
        self.row = deepcopy(row)
        self.page_url = page_url
        self.torrents_dir = Path(torrents_dir)
        self.work_root = Path(work_root)
        self.applications_dir = Path(applications_dir)
        self.steps = steps or InstallSteps()
        self.clock: Callable[[], float] = time.monotonic
        self._critical = threading.Event()
        self._stage = 0
        self._last_emit = float("-inf")
        self._last_percent = -1
        self._reextract_announced = False
        self._stage_started: float | None = None
        self._started_at: float | None = None
        self._dl_started: float | None = None
        self._dl_completed = 0
        self._dl_total = 0
        self._dl_peers = 0

    # -- identité --------------------------------------------------------

    @property
    def installation_id(self) -> str | None:
        return self.row.get("installation_id")

    @property
    def app_name(self) -> str:
        return str(self.row.get("display_name") or self.row.get("name") or "")

    # -- état ------------------------------------------------------------

    @property
    def critical(self) -> bool:
        """Vrai pendant l'échange par renommage (ne pas fermer l'app)."""
        return self._critical.is_set()

    def _set_critical(self, value: bool) -> None:
        if value:
            self._critical.set()
        else:
            self._critical.clear()

    # -- émission --------------------------------------------------------

    def _emit(self, message: str, percent: int, *, force: bool = False):
        percent = max(0, min(100, int(percent)))
        now = self.clock()
        if (
            not force
            and percent == self._last_percent
            and now - self._last_emit < EMIT_INTERVAL
        ):
            return
        self._last_emit = now
        self._last_percent = percent
        self.progress.emit(message, percent, self._stage, TOTAL_STAGES)

    def _event(self, level: str, message: str, stage_key: str | None = None):
        if stage_key is None:
            stage_key = STAGES[self._stage - 1][0] if self._stage else "torrent"
        self.event.emit(level, stage_key, message)

    def _end_stage(self, outcome: str = "terminée") -> None:
        """Événement de fin d'étape avec la durée écoulée."""
        if self._stage_started is None or not self._stage:
            return
        label = STAGES[self._stage - 1][1]
        elapsed = self.clock() - self._stage_started
        self._stage_started = None
        self._event(
            "INFO" if outcome == "terminée" else "WARN",
            f"Étape « {label} » {outcome} en {_format_duration(elapsed)}",
        )

    def _begin(self, number: int) -> tuple[str, str, int, int]:
        self._end_stage()
        key, label, start, end = STAGES[number - 1]
        self._stage = number
        self._stage_started = self.clock()
        set_log_context(self.app_name or None, log_stage_name(key))
        self.stage_changed.emit(key, f"Étape {number}/{TOTAL_STAGES} : {label}")
        self._event("INFO", f"Début de l'étape {number}/{TOTAL_STAGES} : {label}")
        self._emit(f"{label}…", start, force=True)
        return STAGES[number - 1]

    def _on_download_info(self, info: dict) -> None:
        """Informations non sensibles d'aria2 (jamais le secret RPC)."""
        if "binary" in info:
            self._event(
                "INFO",
                f"aria2 lancé : {info.get('binary')} (RPC 127.0.0.1:"
                f"{info.get('rpc_port')}, BitTorrent port "
                f"{info.get('listen_port')}, DHT port {info.get('dht_port')})",
            )
        total = int(info.get("total") or 0)
        if total > 0 and total != self._dl_total:
            self._dl_total = total
            self._event("INFO", f"Taille à télécharger : {_format_size(total)}")
        peers = int(info.get("connections") or 0)
        self._dl_peers = max(self._dl_peers, peers)

    def _on_download(self, completed: int, total: int, speed: int) -> None:
        self._dl_completed = max(self._dl_completed, completed)
        _, _, start, end = STAGES[1]
        if total > 0:
            fraction = min(1.0, completed / total)
            message = (
                f"Téléchargement : {fraction * 100:.0f} % "
                f"({_format_size(completed)} / {_format_size(total)}"
                f", {_format_size(speed)}/s)"
            )
        else:
            fraction = 0.0
            message = "Téléchargement : recherche de sources…"
        self._emit(message, start + (end - start) * fraction)

    def _on_extract(self, key: str, fraction: float) -> None:
        """Progression de l'extraction : « extract » puis « reextract »."""
        fraction = max(0.0, min(1.0, float(fraction)))
        if key == "reextract":
            if not self._reextract_announced:
                self._reextract_announced = True
                set_log_context(self.app_name or None, log_stage_name("reextract"))
                self.stage_changed.emit(
                    "reextract",
                    f"Étape {self._stage}/{TOTAL_STAGES} : "
                    f"{PROGRESS_LABELS['reextract']}",
                )
            start, end = REEXTRACT_RANGE
        else:
            start, end = EXTRACT_RANGE
        label = PROGRESS_LABELS["reextract" if key == "reextract" else "extract"]
        self._emit(f"{label}…", start + (end - start) * fraction)

    # -- zone de travail -------------------------------------------------

    def _make_work_area(self) -> dict[str, Path]:
        self.work_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        base = self.work_root / uuid.uuid4().hex
        base.mkdir(mode=0o700)
        os.chmod(base, 0o700)
        area = {"base": base}
        for name in ("content", "control", "stage", "mnt"):
            path = base / name
            path.mkdir(mode=0o700)
            os.chmod(path, 0o700)
            area[name] = path
        return area

    @staticmethod
    def _cleanup(area: dict[str, Path] | None) -> None:
        if not area:
            return
        base, mnt = area["base"], area["mnt"]
        try:
            if any(os.path.ismount(p) for p in mnt.iterdir()):
                logging.error(
                    "Image disque encore montée : %s conservé", base
                )
                return
        except OSError:
            pass
        try:
            installer.remove_tree(base)
        except OSError as exc:
            logging.debug("Nettoyage de %s incomplet : %s", base, exc)
        if base.exists():
            logging.warning("Zone de travail non supprimée : %s", base)

    # -- exécution -------------------------------------------------------

    def _check_cancel(self) -> None:
        if self.cancelled:
            raise Aria2Cancelled()

    def run(self):
        area = None
        self._started_at = self.clock()
        # Les appels `logging` faits sur ce thread (installer, aria2) sont
        # attribués à l'application et à l'étape courantes.
        previous_context = set_log_context(self.app_name or None, None)
        try:
            area = self._make_work_area()
            installed = self._pipeline(area)
            self._end_stage()
            self._event(
                "INFO",
                "Mise à jour terminée en "
                f"{_format_duration(self.clock() - self._started_at)}",
                "quarantine",
            )
            self.installed.emit(installed)
        except (Aria2Cancelled, InstallCancelled):
            logging.info(
                "Mise à jour annulée par l'utilisateur", extra=NO_JOURNAL
            )
            self._end_stage("interrompue")
            self._event("WARN", "Mise à jour annulée par l'utilisateur")
            self._emit("Mise à jour annulée", max(self._last_percent, 0),
                       force=True)
        except Exception as exc:  # noqa: BLE001 - jamais de trace à l'écran
            self._fail(exc)
        finally:
            self._set_critical(False)
            try:
                self._cleanup(area)
            except Exception:  # noqa: BLE001
                logging.exception("Nettoyage de la zone de travail")
            set_log_context(*previous_context)

    def _fail(self, exc: Exception) -> None:
        number = self._stage or 1
        key, label, _, _ = STAGES[number - 1]
        if isinstance(exc, (InstallError, Aria2Error)):
            detail = getattr(exc, "message", None) or str(exc)
            logging.error(
                "Mise à jour : étape %s : %s", key, detail, extra=NO_JOURNAL
            )
        elif isinstance(exc, requests.RequestException):
            logging.exception("Mise à jour : erreur réseau", extra=NO_JOURNAL)
            detail = "erreur réseau (voir le journal)."
        elif isinstance(exc, ValueError):
            logging.exception("Mise à jour : valeur invalide", extra=NO_JOURNAL)
            detail = redact(str(exc)) or "données invalides."
        elif isinstance(exc, PermissionError):
            logging.exception("Mise à jour : droits insuffisants", extra=NO_JOURNAL)
            detail = "droits insuffisants (voir le journal)."
        else:
            logging.exception("Mise à jour : erreur inattendue", extra=NO_JOURNAL)
            detail = "erreur inattendue (voir le journal)."
        message = f"Échec à l'étape {number}/{TOTAL_STAGES} « {label} » : {detail}"
        self._end_stage("interrompue")
        self._event("ERROR", message, key)
        self.failed.emit(key, message)

    @staticmethod
    def _extend_unique(warnings: list[str], new) -> None:
        for warning in new or []:
            if warning not in warnings:
                warnings.append(warning)

    # -- descriptions pour le journal riche ---------------------------------

    @staticmethod
    def _bundle_version(path: Path) -> str | None:
        try:
            info = installer.bundle_info(path)
        except Exception:  # noqa: BLE001
            return None
        for field_name in ("CFBundleShortVersionString", "CFBundleVersion"):
            value = info.get(field_name)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    @staticmethod
    def _bundle_version_fields(path: Path) -> dict[str, str]:
        """Versions du bundle par champ Info.plist (champs non vides)."""
        try:
            info = installer.bundle_info(path)
        except Exception:  # noqa: BLE001
            return {}
        found = {}
        for field_name in ("CFBundleShortVersionString", "CFBundleVersion"):
            value = info.get(field_name)
            if isinstance(value, str) and value.strip():
                found[field_name] = value.strip()
        return found

    @staticmethod
    def _shown(version: str | None) -> str:
        """Version prête à afficher (imprimable, longueur bornée)."""
        text = "".join(ch for ch in (version or "") if ch.isprintable())
        return text[:40] or "inconnue"

    def _refuse_unless_newer(self, target: Path, staged: Path) -> None:
        """Lève `InstallError` si la version à installer n'est pas
        strictement supérieure à celle de `target` (ou si la comparaison
        est impossible). Ne touche à rien sur le disque."""
        installed = self._bundle_version_fields(target)
        incoming = self._bundle_version_fields(staged)
        for field_name in ("CFBundleShortVersionString", "CFBundleVersion"):
            old = installed.get(field_name)
            new = incoming.get(field_name)
            if not old or not new:
                continue
            try:
                old_key, new_key = numeric_version(old), numeric_version(new)
            except ValueError:
                continue
            if is_strictly_newer(new, old):
                return
            if old_key == new_key:
                message = (
                    f"Application déjà installée à la version "
                    f"{self._shown(old)} : installation annulée pour ne "
                    "pas la réinstaller inutilement."
                )
            else:
                message = (
                    f"Version installée ({self._shown(old)}) supérieure à "
                    f"celle à installer ({self._shown(new)}) : installation "
                    "annulée pour ne pas rétrograder."
                )
            raise InstallError("install", message)
        message = (
            "Impossible de comparer les versions (installée : "
            f"{self._shown(self._bundle_version(target))}, à installer : "
            f"{self._shown(self._bundle_version(staged))}) : installation "
            "annulée par sécurité."
        )
        raise InstallError("install", message)

    @staticmethod
    def _describe_payload(content_dir: Path) -> str:
        try:
            payloads = installer._list_payloads(content_dir)
        except Exception:  # noqa: BLE001
            return "inconnu"
        if payloads.get("app"):
            return "application (.app) directe"
        for kind, _ in installer._NESTED_KINDS:  # même priorité que l'installateur
            if payloads.get(kind):
                return _PAYLOAD_LABELS[kind]
        return "inconnu"

    def _run_repair(self, target: Path) -> list[str]:
        """Réparation avec événement détaillant les actions réellement faites."""
        steps = self.steps
        warnings: list[str] = []
        tap = _LogTap(str(target))
        root = logging.getLogger()
        root.addHandler(tap)
        try:
            extras = accepted_kwargs(
                steps.repair, {"is_cancelled": lambda: self.cancelled}
            )
            self._extend_unique(warnings, steps.repair(target, **extras))
        except Exception:  # noqa: BLE001 - non fatal
            logging.exception("Réparation de l'application")
            self._extend_unique(
                warnings,
                ["Réparation de l'application impossible (voir le journal)."],
            )
        finally:
            root.removeHandler(tap)
        text = " | ".join(tap.messages)
        if "Signature ad-hoc appliquée" in text:
            signing = "signature ad-hoc appliquée"
        elif "Signature valide" in text:
            signing = "signature valide, inchangée"
        else:
            signing = "signature non modifiée"
        elevated = "oui" if "élévation administrateur" in text else "non détectée"
        result = "réussie" if not warnings else f"{len(warnings)} avertissement(s)"
        self._event(
            "INFO" if not warnings else "WARN",
            "Réparation : quarantaine retirée (si présente), "
            f"{signing}, élévation administrateur : {elevated} ; "
            f"résultat : {result}",
        )
        return warnings

    def _pipeline(self, area: dict[str, Path]) -> dict:
        steps = self.steps
        row = self.row

        # 1. torrent
        self._check_cancel()
        self._begin(1)
        torrent = Path(steps.fetch_torrent(self.page_url, self.torrents_dir))
        try:
            size = f" ({_format_size(torrent.stat().st_size)})"
        except OSError:
            size = ""
        self._event("INFO", f"Torrent récupéré : {torrent.name}{size}")
        self._emit("Torrent récupéré", STAGES[0][3], force=True)

        # 2. téléchargement
        self._check_cancel()
        self._begin(2)
        aria2c = steps.find_aria2c()
        if not aria2c:
            raise aria2_client.Aria2NotFound()
        self._dl_started = self.clock()
        steps.download(
            torrent,
            area["content"],
            area["control"],
            aria2c=aria2c,
            on_progress=self._on_download,
            is_cancelled=lambda: self.cancelled,
            **accepted_kwargs(steps.download, {"on_info": self._on_download_info}),
        )
        duration = max(0.0, self.clock() - self._dl_started)
        done = self._dl_completed or self._dl_total
        details = f"{_format_size(done)} en {_format_duration(duration)}"
        if done and duration > 0:
            details += f", vitesse moyenne {_format_size(done / duration)}/s"
        if self._dl_peers:
            details += f", jusqu'à {self._dl_peers} connexion(s)"
        self._event("INFO", f"Téléchargement terminé : {details}")
        self._emit("Téléchargement terminé", STAGES[1][3], force=True)

        # 3. extraction
        self._check_cancel()
        self._begin(3)
        self._event(
            "INFO",
            f"Extraction : {self._describe_payload(area['content'])}",
        )
        extra = {}
        if _accepts_on_progress(steps.extract):
            extra["on_progress"] = self._on_extract
        # Avertissements de l'extraction (ex. scripts .pkg non exécutés) :
        # transmis seulement si l'étape sait les remplir.
        extract_warnings: list[str] = []
        extra.update(
            accepted_kwargs(steps.extract, {"warnings": extract_warnings})
        )
        staged = Path(
            steps.extract(
                area["content"],
                row,
                area["stage"],
                area["mnt"],
                is_cancelled=lambda: self.cancelled,
                **extra,
            )
        )
        try:
            entries, nbytes = installer._tree_size(staged)
            volume = f"{entries} élément(s), {_format_size(nbytes)}"
        except Exception:  # noqa: BLE001
            volume = "volume inconnu"
        nested = (
            "archive imbriquée détectée (niveau 2)"
            if self._reextract_announced
            else "pas d'archive imbriquée (niveau 1)"
        )
        self._event("INFO", f"Extraction terminée : {nested}, {volume}")
        warnings: list[str] = []
        for warning in extract_warnings:
            if warning not in warnings:
                warnings.append(warning)
                self._event("WARN", warning)
        # Saut à la fin de la plage même sans archive imbriquée : la barre
        # cumulative ne reste jamais bloquée.
        self._emit("Application extraite", STAGES[2][3], force=True)

        # 4. installation : plus d'annulation une fois l'échange engagé
        self._check_cancel()
        self._begin(4)
        target = installer.resolve_target(staged, row, self.applications_dir)
        existed = target.exists() or target.is_symlink()
        if existed and is_search_key(row.get("installation_id")):
            # Mode Search seulement : jamais de rétrogradation ni de
            # réinstallation inutile, avant toute étape destructive.
            self._refuse_unless_newer(target, staged)
        if existed:
            old = self._bundle_version(target) or "inconnue"
            new = self._bundle_version(staged) or "inconnue"
            self._event(
                "INFO",
                f"Cible : {target} ; remplacement de l'application "
                f"existante (version {old} -> {new})",
            )
        else:
            self._event(
                "INFO", f"Cible : {target} ; nouvelle installation"
            )
        replace_extras = accepted_kwargs(
            steps.replace, {"is_cancelled": lambda: self.cancelled}
        )
        replace_warnings = list(
            steps.replace(
                staged, target, critical=self._set_critical, **replace_extras
            )
            or []
        )
        self._set_critical(False)
        for warning in replace_warnings:
            self._event("WARN", warning)
        warnings.extend(replace_warnings)
        self._emit("Application installée", STAGES[3][3], force=True)

        # 5. réparation (non fatale, jamais annulée : l'application est déjà
        # installée). `repair` commence lui-même par retirer la quarantaine :
        # `unquarantine` ne sert que de repli quand `repair` est absent, afin
        # de ne pas faire le travail deux fois ni de garder un avertissement
        # périmé quand la réparation (élévation) a réussi.
        self._begin(5)
        if steps.repair is not None:
            self._extend_unique(warnings, self._run_repair(target))
        elif steps.unquarantine is not None:
            try:
                self._extend_unique(warnings, steps.unquarantine(target))
                self._event("INFO", "Quarantaine retirée (repli sans réparation)")
            except Exception:  # noqa: BLE001 - non fatal
                logging.exception("Retrait de la quarantaine")
                self._extend_unique(
                    warnings, ["Quarantaine non retirée (voir le journal)."]
                )
                self._event("WARN", "Quarantaine non retirée (voir le journal)")
        self._emit("Mise à jour terminée", 100, force=True)

        return {
            "installation_id": row.get("installation_id"),
            "name": row.get("name"),
            "path": str(target),
            "page_url": self.page_url,
            "warnings": warnings,
        }
