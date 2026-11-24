"""Workers par installation, avec Sparkle partagé et repli App Store."""

from copy import deepcopy
from datetime import datetime, timezone
import logging
import threading

from PySide6.QtCore import QThread, Signal

from app.core.app_store import AppStoreLookup
from app.core.installation_identity import index_cache, installation_id
from app.core.link_anchor import resolve_download_url
from app.core.sparkle import check_sparkle

REMOTE_FIELDS = (
    "latest_version",
    "update_url",
    "torrent_url",
    "provider",
    "by_provider",
    "providers_order",
    "downloads",
)


def _apply_search(row: dict, found: dict) -> None:
    """Applique les données distantes sans remplacer l'identité locale."""
    for field in REMOTE_FIELDS:
        if field == "by_provider":
            default = {}
        elif field in {"providers_order", "downloads"}:
            default = []
        else:
            default = None
        row[field] = deepcopy(found.get(field, default))


def _has_provider_result(row: dict) -> bool:
    """Détecte un résultat exploitable, pas seulement une clé de provider."""
    providers = row.get("by_provider")
    if not isinstance(providers, dict):
        return False

    return any(
        isinstance(result, dict)
        and (
            result.get("latest_version")
            or result.get("update_url")
            or result.get("torrent_url")
        )
        for result in providers.values()
    )


class OfficialBatch:
    """Connecteurs officiels et caches exclusivement limités à un lot."""

    def __init__(self):
        self.feed_cache = {}
        self.app_store = AppStoreLookup()

    def __call__(self, row: dict) -> dict:
        sparkle = check_sparkle(row, feed_cache=self.feed_cache)

        if sparkle.get("status") in {"available", "current", "ahead"}:
            return sparkle

        if _has_provider_result(row):
            return sparkle

        apple = self.app_store.check(row)
        attempts = [
            {
                "source": "sparkle",
                "status": sparkle.get("status"),
                "reason": sparkle.get("reason"),
            },
            {
                "source": "appstore",
                "status": apple.get("status"),
                "reason": apple.get("reason"),
            },
        ]

        if apple.get("catalog_found"):
            apple["attempts"] = attempts
            return apple

        sparkle["attempts"] = attempts
        sparkle["reason"] = (
            f"{sparkle.get('reason') or 'Sparkle non concluant'} ; "
            f"App Store : {apple.get('reason') or 'aucun résultat'}"
        )
        return sparkle


def _refresh_official(row: dict, checker) -> None:
    """Ajoute un résultat officiel horodaté, séparé des providers."""
    try:
        result = checker(deepcopy(row))
        if not isinstance(result, dict):
            raise TypeError("Le détecteur doit retourner un dictionnaire")
        result = deepcopy(result)
    except Exception as exc:
        logging.error(
            "Vérification officielle impossible pour %s (%s)",
            row.get("name", "?"),
            type(exc).__name__,
        )
        result = {
            "source": "official",
            "status": "error",
            "latest_version": None,
            "latest_build": None,
            "reason": f"Échec du détecteur ({type(exc).__name__})",
        }

    result["checked_at"] = datetime.now(timezone.utc).isoformat(
        timespec="seconds"
    )
    result["installed_version"] = row.get("version")
    result["installed_build"] = row.get("build_version")
    row["official_update"] = result


CHECKPOINT_EVERY = 10


def _checkpoint(cache, data: dict) -> None:
    """Sauve le travail en cours ; un échec ne doit pas interrompre le lot."""
    try:
        cache.save(data)
    except OSError:
        logging.exception("Sauvegarde intermédiaire du cache impossible")


class CancellableWorker(QThread):
    """Thread dont l'arrêt est demandé entre deux applications."""

    def __init__(self):
        super().__init__()
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()


def _covers_sources(cached: dict, scraper) -> bool:
    """Vrai si le cache contient un résultat pour chaque source active."""
    providers = getattr(scraper, "providers", None)
    if not providers:
        return True
    names = [getattr(p, "name", None) for p in providers]
    stored = cached.get("by_provider")
    stored = stored if isinstance(stored, dict) else {}
    return all(name in stored for name in names if name)


class ScanWorker(CancellableWorker):
    progress = Signal(str, int, int, int)
    item_done = Signal(dict)
    done = Signal(list)

    def __init__(
        self,
        scanner,
        scraper,
        cache_manager,
        force=False,
        official_checker=None,
    ):
        super().__init__()
        self.scanner = scanner
        self.scraper = scraper
        self.cache = cache_manager
        self.force = force
        self.official_checker = official_checker

    def run(self):
        results = []

        try:
            checker = (
                self.official_checker
                if self.official_checker is not None
                else OfficialBatch()
            )
            cache_data = index_cache(self.cache.load())
            apps = list(self.scanner.scan_apps().values())
            total = len(apps)
            self.progress.emit("Scan démarré", 0, 0, total)

            processed = 0

            for position, app in enumerate(apps, start=1):
                if self.cancelled:
                    break

                key = installation_id(app)
                cached = cache_data.get(key)
                cache_hit = (
                    isinstance(cached, dict)
                    and not self.force
                    and _covers_sources(cached, self.scraper)
                )
                row = deepcopy(app)
                row["installation_id"] = key

                if isinstance(cached, dict):
                    _apply_search(row, cached)

                self.progress.emit(
                    f"[{position}/{total}] {row['name']} : vérification",
                    int((position - 1) * 100 / total),
                    position - 1,
                    total,
                )

                if not cache_hit:
                    try:
                        found = self.scraper.search(row["name"])
                        if isinstance(found, dict):
                            _apply_search(row, found)
                    except Exception:
                        logging.exception(
                            "Recherche providers impossible pour %s",
                            row["name"],
                        )

                _refresh_official(row, checker)
                row.setdefault("by_provider", {})
                row.setdefault("providers_order", [])
                row.setdefault("downloads", [])

                cache_data[key] = deepcopy(row)
                results.append(deepcopy(row))
                self.item_done.emit(deepcopy(row))

                official = row["official_update"]
                self.progress.emit(
                    f"[{position}/{total}] {row['name']} | "
                    f"{official.get('source')}={official.get('status')} | "
                    f"providers={'cache' if cache_hit else 'vérifiés'}",
                    int(position * 100 / total),
                    position,
                    total,
                )

                processed = position
                if position % CHECKPOINT_EVERY == 0:
                    _checkpoint(self.cache, cache_data)

            self.cache.save(cache_data)
            if self.cancelled:
                self.progress.emit(
                    "Scan annulé",
                    int(processed * 100 / total) if total else 0,
                    processed,
                    total,
                )
            else:
                self.progress.emit("Scan terminé", 100, total, total)

        except Exception:
            logging.exception("Échec du scan")
            self.progress.emit(
                "Échec du scan : consulter les logs", 100, 0, 0
            )
        finally:
            self.done.emit(deepcopy(results))


class UpdateWorker(CancellableWorker):
    progress = Signal(str, int, int, int)
    row_update = Signal(int, dict)
    done = Signal()

    def __init__(
        self,
        scraper,
        cache_manager,
        rows,
        official_checker=None,
    ):
        super().__init__()
        self.scraper = scraper
        self.cache = cache_manager
        self.rows = deepcopy(rows)
        self.official_checker = official_checker

    def run(self):
        total = len(self.rows)

        try:
            checker = (
                self.official_checker
                if self.official_checker is not None
                else OfficialBatch()
            )
            cache_data = index_cache(self.cache.load())

            processed = 0

            for position, original in enumerate(self.rows, start=1):
                if self.cancelled:
                    break

                try:
                    row = deepcopy(original)
                    key = installation_id(row)
                    row["installation_id"] = key

                    self.progress.emit(
                        f"[{position}/{total}] {row['name']} : vérification",
                        int((position - 1) * 100 / total),
                        position - 1,
                        total,
                    )

                    try:
                        found = self.scraper.search(row["name"])
                        if isinstance(found, dict):
                            _apply_search(row, found)
                    except Exception:
                        logging.exception(
                            "Recherche providers impossible pour %s",
                            row["name"],
                        )

                    _refresh_official(row, checker)
                    cache_data[key] = deepcopy(row)
                    self.row_update.emit(position - 1, deepcopy(row))

                except Exception:
                    logging.exception(
                        "Échec de vérification pour %s",
                        original.get("name", "?"),
                    )

                self.progress.emit(
                    f"[{position}/{total}] {original.get('name', '?')}",
                    int(position * 100 / total),
                    position,
                    total,
                )

                processed = position
                if position % CHECKPOINT_EVERY == 0:
                    _checkpoint(self.cache, cache_data)

            self.cache.save(cache_data)
            if self.cancelled:
                self.progress.emit(
                    "Vérification annulée",
                    int(processed * 100 / total) if total else 0,
                    processed,
                    total,
                )
            else:
                self.progress.emit(
                    "Vérification terminée", 100, total, total
                )

        except Exception:
            logging.exception("Échec du worker de vérification")
            self.progress.emit(
                "Échec de vérification : consulter les logs",
                100,
                0,
                total,
            )
        finally:
            self.done.emit()


# Threads de résolution gardés en référence jusqu'à leur fin, même si la
# fenêtre qui les a lancés disparaît entre-temps.
_link_orphans: list = []


def _release_link_worker(worker) -> None:
    if worker in _link_orphans:
        _link_orphans.remove(worker)
    worker.deleteLater()


class LinkResolveWorker(QThread):
    """Résout l'ancre « zone de téléchargement » d'une page, hors thread UI."""

    resolved = Signal(str, str)  # URL d'origine, URL à ouvrir

    def __init__(self, url: str, parent=None) -> None:
        super().__init__(parent)
        self.url = url

    def run(self) -> None:
        try:
            target = resolve_download_url(self.url)
        except Exception:  # jamais bloquer l'ouverture d'un lien
            logging.exception("[ANCRE] Résolution impossible")
            target = self.url
        self.resolved.emit(self.url, target if isinstance(target, str) else self.url)

    def start_detached(self) -> None:
        """Démarre le thread en le gardant référencé jusqu'à `finished`."""
        self.setParent(None)
        _link_orphans.append(self)
        self.finished.connect(lambda w=self: _release_link_worker(w))
        self.start()
