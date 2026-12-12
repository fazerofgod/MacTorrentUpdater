"""Workers par installation, avec Sparkle partagé et repli App Store."""

from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from copy import deepcopy
from datetime import datetime, timezone
import logging
import threading
import time
from typing import Callable

from PySide6.QtCore import QThread, Signal

from app.core.app_store import AppStoreLookup
from app.core.app_scanner import read_app
from app.core.installation_identity import index_cache, installation_id
from app.core.link_anchor import resolve_download_url
from app.core.scraper import SearchCancelled
from app.core.sparkle import FeedCache, check_sparkle
from app.core.version_utils import evaluate_version_state
from app.ui.display_order import DisplayOrder
from app.ui.log_events import LogEvent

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
        self.feed_cache = FeedCache()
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
# Applications vérifiées simultanément (réglage : max_parallel_apps).
MAX_PARALLEL_APPS = 6
_POLL_INTERVAL = 0.2


def _checkpoint(cache, data: dict) -> None:
    """Sauve le travail en cours ; un échec ne doit pas interrompre le lot."""
    try:
        cache.save(data)
    except OSError:
        logging.exception("Sauvegarde intermédiaire du cache impossible")


def _search_providers(scraper, name: str, cancel: threading.Event):
    """Recherche providers ; `cancel` n'est transmis qu'aux scrapers prévus."""
    if getattr(scraper, "supports_cancel", False) is True:
        return scraper.search(name, cancel=cancel)
    return scraper.search(name)


def _warm_up(scraper, method: str = "warm_up") -> None:
    """Prépare les providers (index, caches) une fois avant la fan-out.

    `method` : "warm_up" (tous les providers, mode Updates) ou
    "warm_up_free_search" (recherche libre seulement).
    """
    warm = getattr(scraper, method, None)
    if not callable(warm):
        return
    try:
        warm()
    except Exception:
        logging.exception("Préparation des sources impossible")


def _run_bounded(items, work, *, limit, cancelled, on_start, on_finish):
    """Exécute `work(item)` avec au plus `limit` éléments simultanés.

    `items` est soit un itérable (positions 1, 2, … dans l'ordre), soit un
    appelable `next_item()` renvoyant le prochain `(pos, item)` ou None quand
    il ne reste rien (ordre dynamique, voir `_OrderedPicker`).

    À appeler depuis le thread orchestrateur (le QThread) : `on_start(pos,
    item)` y est appelé dans l'ordre de soumission, juste avant celle-ci, et
    `on_finish(pos, item, future)` y est appelé pour chaque élément terminé.
    Une fois `cancelled()` vrai, plus rien n'est soumis ; les éléments en
    cours se terminent. `pos` commence à 1.
    """
    limit = max(1, int(limit))
    if callable(items):
        next_item = items
    else:
        iterator = enumerate(items, start=1)

        def next_item():
            return next(iterator, None)

    exhausted = False
    pending: dict = {}

    with ThreadPoolExecutor(
        max_workers=limit, thread_name_prefix="app-check"
    ) as pool:
        while True:
            while not exhausted and len(pending) < limit and not cancelled():
                picked = next_item()
                if picked is None:
                    exhausted = True
                    break
                position, item = picked
                on_start(position, item)
                pending[pool.submit(work, item)] = (position, item)

            if not pending:
                return

            done, _ = wait(
                list(pending), timeout=_POLL_INTERVAL, return_when=FIRST_COMPLETED
            )
            for future in sorted(done, key=lambda f: pending[f][0]):
                position, item = pending.pop(future)
                on_finish(position, item, future)


class _OrderedPicker:
    """Choisit le prochain élément : visibles d'abord, masqués ensuite.

    `pending` est indexé par identifiant d'installation (clé de repli
    `#<pos>` pour une ligne sans identité) ; chaque clé porte la file de ses
    éléments (doublons éventuels). À chaque appel, le premier identifiant en
    attente présent dans l'ordre affiché COURANT (`order.snapshot()`) est
    pris : un tri ou un filtre en cours de route réordonne le travail restant.
    Si aucun n'est visible, on prend le plus ancien dans l'ordre du modèle.
    Appelé par le seul thread orchestrateur.
    """

    def __init__(self, items, key_of: Callable, order: DisplayOrder | None):
        self._order = order
        self.pending: dict[str, deque] = {}
        for position, item in enumerate(items, start=1):
            try:
                key = key_of(item)
            except Exception:
                key = None
            key = key if isinstance(key, str) and key else f"#{position}"
            self.pending.setdefault(key, deque()).append((position, item))

    def __len__(self) -> int:
        return sum(len(queue) for queue in self.pending.values())

    def _take(self, key: str):
        queue = self.pending[key]
        picked = queue.popleft()
        if not queue:
            del self.pending[key]
        return picked

    def __call__(self):
        if not self.pending:
            return None
        if self._order is not None:
            for key in self._order.snapshot():
                if key in self.pending:
                    return self._take(key)
        # Rien de visible : ordre d'origine du modèle.
        key = min(self.pending, key=lambda k: self.pending[k][0][0])
        return self._take(key)


def _source_for(items, key_of, order):
    """Itérable d'origine sans ordre ; sinon sélecteur dynamique."""
    if order is None:
        return list(items)
    return _OrderedPicker(items, key_of, order)


def _safe_installation_id(entry_app: dict):
    try:
        return installation_id(entry_app)
    except ValueError:
        return None


def _remote_payload(row: dict) -> dict:
    """Seuls les champs calculés par la vérification (jamais les champs locaux).

    Contient en plus l'identité (`installation_id`, `path`) : nécessaire pour
    retrouver la ligne (`MainWindow.on_row_update` appelle `installation_id`
    sur ce dict) et immuable par définition (l'identifiant dérive du chemin).
    Ni `version`, ni `build_version`, ni `bundle_id`, ni champs d'affichage.
    """
    payload = {
        field: deepcopy(row[field])
        for field in (*REMOTE_FIELDS, "official_update")
        if field in row
    }
    for field in ("installation_id", "path"):
        if field in row:
            payload[field] = row[field]
    return payload


def _disk_version(row: dict) -> dict:
    """Version relue dans Info.plist (le cache peut être périmé) ; {} si illisible."""
    try:
        fresh = read_app(row["path"])
        return {f: fresh[f] for f in ("version", "build_version")}
    except Exception:
        return {}


def _identity_payload(row: dict) -> dict:
    """Mise à jour sans donnée : libère l'état « en cours » sans rien écraser."""
    return {f: row[f] for f in ("installation_id", "path") if f in row}


def _clean_version(version) -> str:
    text = str(version).strip()
    return text[1:] if text[:1] in {"v", "V"} and text[1:2].isdigit() else text


def _provider_labels(scraper) -> dict:
    labels = {}
    for provider in getattr(scraper, "providers", None) or []:
        name = getattr(provider, "name", None)
        label = getattr(provider, "label", None)
        if name and isinstance(label, str) and label:
            labels[name] = label
    return labels


def _label(labels: dict, name: str) -> str:
    return labels.get(name) or {
        "torrentmac": "TorrentMac",
        "macappdownload": "MacAppDownload",
        "homebrew": "Homebrew",
        "github": "GitHub",
    }.get(name, str(name).title())


def _describe_versions(row: dict, labels: dict) -> str:
    """« TorrentMac v1.2 · Homebrew v1.3 · Officiel v1.4 » (sources trouvées)."""
    providers = row.get("by_provider")
    providers = providers if isinstance(providers, dict) else {}
    order = [n for n in row.get("providers_order") or [] if n in providers]
    order += [n for n in providers if n not in order]
    parts = []
    for name in order:
        entry = providers[name]
        if isinstance(entry, dict) and entry.get("latest_version"):
            parts.append(
                f"{_label(labels, name)} v{_clean_version(entry['latest_version'])}"
            )
    official = row.get("official_update")
    if isinstance(official, dict) and official.get("latest_version"):
        parts.append(f"Officiel v{_clean_version(official['latest_version'])}")
    return " · ".join(parts) if parts else "aucune version trouvée"


def _source_issues(row: dict, labels: dict) -> list[tuple[str, str]]:
    """(source, raison) pour chaque provider/officiel en erreur ou délai dépassé."""
    issues = []
    providers = row.get("by_provider")
    for name, entry in (providers if isinstance(providers, dict) else {}).items():
        if isinstance(entry, dict) and entry.get("status") == "error":
            reason = str(entry.get("error") or "erreur")
            if reason == "Timeout":
                reason = "délai dépassé"
            issues.append((_label(labels, name), reason))
    official = row.get("official_update")
    if isinstance(official, dict) and official.get("status") == "error":
        issues.append(("Officiel", str(official.get("reason") or "erreur")))
    return issues


class _RunStats:
    """Compteurs du lot, écrits par le seul thread orchestrateur."""

    def __init__(self):
        self.started_at = time.monotonic()
        self.apps = 0
        self.updates = 0
        self.errors = 0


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

    def _log(self, level, message, app=None, stage="vérification", key=None):
        """Émet un LogEvent ; ne doit jamais perturber le traitement."""
        try:
            self.log.emit(
                LogEvent(time.time(), level, app, stage, message, key)
            )
        except Exception:
            logging.debug("Événement de journal perdu", exc_info=True)

    def _log_row_result(self, row, started_at, cache_hit, stats, labels):
        """Résultat d'une application : versions par source, durée, incidents."""
        name = str(row.get("name") or "?")
        key = row.get("installation_id")
        stats.apps += 1
        duration = time.monotonic() - started_at
        self._log(
            "INFO",
            f"{_describe_versions(row, labels)} — {duration:.1f} s",
            app=name,
            key=key,
        )
        if cache_hit:
            self._log(
                "DEBUG", "sources en cache, aucune recherche", app=name, key=key
            )
        for source, reason in _source_issues(row, labels):
            stats.errors += 1
            self._log("WARN", f"{source} : {reason}", app=name, key=key)
        try:
            if evaluate_version_state(row).get("has_update"):
                stats.updates += 1
        except Exception:
            logging.debug("État de version indéterminé", exc_info=True)

    def _log_summary(self, stats, total, stage):
        elapsed = time.monotonic() - stats.started_at
        if self.cancelled:
            self._log(
                "WARN",
                f"Annulé : {stats.apps}/{total} applications traitées",
                stage=stage,
            )
        rate = stats.apps / elapsed if elapsed > 0 else 0.0
        self._log(
            "INFO",
            f"Bilan : {stats.apps} applications, "
            f"{stats.updates} mises à jour trouvées, "
            f"{stats.errors} erreurs, {elapsed:.1f} s "
            f"({rate:.1f} app/s)",
            stage=stage,
        )


def _scanned_row(entry: dict, error: Exception) -> dict:
    """Ligne telle que scannée, sans données providers (échec inattendu)."""
    row = deepcopy(entry["app"])
    row["installation_id"] = entry.get("key") or installation_id(row)
    row["by_provider"] = {}
    row["providers_order"] = []
    row["downloads"] = []
    row["official_update"] = {
        "source": "official",
        "status": "error",
        "latest_version": None,
        "latest_build": None,
        "reason": f"Vérification interrompue ({type(error).__name__})",
        "installed_version": row.get("version"),
        "installed_build": row.get("build_version"),
    }
    return row


def _is_timeout(entry) -> bool:
    return isinstance(entry, dict) and entry.get("error") == "Timeout"


def _cacheable(row: dict) -> dict:
    """Copie à mettre en cache : sans les délais dépassés (non concluants)."""
    copy = deepcopy(row)
    providers = copy.get("by_provider")
    if isinstance(providers, dict):
        copy["by_provider"] = {
            name: entry
            for name, entry in providers.items()
            if not _is_timeout(entry)
        }
    return copy


def _covers_sources(cached: dict, scraper) -> bool:
    """Vrai si le cache contient un résultat pour chaque source active.

    Un délai dépassé n'est pas un résultat : la source sera réinterrogée.
    """
    providers = getattr(scraper, "providers", None)
    if not providers:
        return True
    names = [getattr(p, "name", None) for p in providers]
    stored = cached.get("by_provider")
    stored = stored if isinstance(stored, dict) else {}
    return all(
        name in stored and not _is_timeout(stored[name])
        for name in names
        if name
    )


class ScanWorker(CancellableWorker):
    progress = Signal(str, int, int, int)
    item_done = Signal(dict)
    # Ligne de base (avec `installation_id`), juste avant sa recherche.
    row_started = Signal(dict)
    done = Signal(list)
    # LogEvent riches (démarrage, résultat par application, bilan).
    log = Signal(object)

    def __init__(
        self,
        scanner,
        scraper,
        cache_manager,
        force=False,
        official_checker=None,
        max_parallel=MAX_PARALLEL_APPS,
        order: DisplayOrder | None = None,
    ):
        super().__init__()
        self.order = order
        self.scanner = scanner
        self.scraper = scraper
        self.cache = cache_manager
        self.force = force
        self.official_checker = official_checker
        self.max_parallel = max_parallel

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
            stats = _RunStats()
            labels = _provider_labels(self.scraper)
            self._log(
                "INFO",
                f"Démarrage : {total} applications, fenêtre de "
                f"{max(1, int(self.max_parallel))}, ordre "
                f"{'visibles d’abord' if self.order else 'du modèle'}"
                f"{', forcé' if self.force else ''}",
                stage="scan",
            )

            def is_cache_hit(app) -> bool:
                cached = cache_data.get(_safe_installation_id(app))
                return (
                    isinstance(cached, dict)
                    and not self.force
                    and _covers_sources(cached, self.scraper)
                )

            if not self.cancelled and any(
                not is_cache_hit(app) for app in apps
            ):
                self.progress.emit("Préparation des sources…", 0, 0, total)
                _warm_up(self.scraper)

            completed = 0

            def work(entry):
                # Thread du pool : ne touche qu'à sa propre ligne.
                row = entry["row"]
                if row is None:  # identité illisible : rien à vérifier
                    return
                if not entry["cache_hit"]:
                    try:
                        found = _search_providers(
                            self.scraper, row["name"], self._cancel
                        )
                        if isinstance(found, dict):
                            _apply_search(row, found)
                    except SearchCancelled:
                        raise
                    except Exception:
                        logging.exception(
                            "Recherche providers impossible pour %s",
                            row["name"],
                        )

                _refresh_official(row, checker)
                row.setdefault("by_provider", {})
                row.setdefault("providers_order", [])
                row.setdefault("downloads", [])

            def on_start(position, entry):
                app = entry["app"]
                entry["row"] = None
                entry["started_at"] = time.monotonic()
                try:
                    key = installation_id(app)
                except Exception as exc:  # noqa: BLE001 - une ligne ne bloque pas le scan
                    # Ligne ignorée mais comptée (voir on_finish) : un seul
                    # enregistrement illisible n'interrompt pas tout le scan.
                    entry["key"] = None
                    entry["cache_hit"] = False
                    self._log(
                        "WARN",
                        "identité d'installation illisible "
                        f"({type(exc).__name__}) : application ignorée",
                        app=app.get("name") if isinstance(app, dict) else None,
                        stage="scan",
                    )
                    logging.debug(
                        "installation_id impossible", exc_info=True
                    )
                    return
                cached = cache_data.get(key)
                entry["key"] = key
                entry["cache_hit"] = is_cache_hit(app)
                row = deepcopy(app)
                row["installation_id"] = key
                self.row_started.emit(deepcopy(row))

                if isinstance(cached, dict):
                    _apply_search(row, cached)
                entry["row"] = row

                self.progress.emit(
                    f"[{position}/{total}] {row['name']} : vérification",
                    int(completed * 100 / total),
                    completed,
                    total,
                )

            def on_finish(position, entry, future):
                # QThread : seul écrivain du cache, des résultats et des
                # signaux de fin.
                nonlocal completed
                error = future.exception()
                if isinstance(error, SearchCancelled):
                    return  # recherche abandonnée : rien en cache
                row = entry["row"]
                if row is None:
                    # Identité illisible (journalisée à on_start) : ignorée
                    # mais comptée, pour que la progression arrive à 100 %.
                    stats.apps += 1
                    stats.errors += 1
                    completed += 1
                    ignored = entry["app"]
                    self.progress.emit(
                        f"[{position}/{total}] "
                        f"{ignored.get('name', '?') if isinstance(ignored, dict) else '?'}"
                        " : ignorée",
                        int(completed * 100 / total),
                        completed,
                        total,
                    )
                    if completed % CHECKPOINT_EVERY == 0:
                        _checkpoint(self.cache, cache_data)
                    return
                if error is not None:
                    logging.error(
                        "Échec de vérification pour %s (%s)",
                        row.get("name", "?"),
                        type(error).__name__,
                    )
                    # Jamais en cache ; la ligne reste dans le tableau.
                    fallback = _scanned_row(entry, error)
                    stats.apps += 1
                    stats.errors += 1
                    self._log(
                        "ERROR",
                        f"échec de vérification ({type(error).__name__})",
                        app=row.get("name"),
                        key=entry.get("key"),
                    )
                    results.append(deepcopy(fallback))
                    self.item_done.emit(fallback)
                else:
                    cache_data[entry["key"]] = _cacheable(row)
                    results.append(deepcopy(row))
                    self.item_done.emit(deepcopy(row))
                    self._log_row_result(
                        row,
                        entry["started_at"],
                        entry["cache_hit"],
                        stats,
                        labels,
                    )

                completed += 1
                if error is None:
                    official = row["official_update"]
                    self.progress.emit(
                        f"[{position}/{total}] {row['name']} | "
                        f"{official.get('source')}="
                        f"{official.get('status')} | "
                        f"providers="
                        f"{'cache' if entry['cache_hit'] else 'vérifiés'}",
                        int(completed * 100 / total),
                        completed,
                        total,
                    )
                if completed % CHECKPOINT_EVERY == 0:
                    _checkpoint(self.cache, cache_data)

            _run_bounded(
                _source_for(
                    [{"app": app} for app in apps],
                    lambda entry: _safe_installation_id(entry["app"]),
                    self.order,
                ),
                work,
                limit=self.max_parallel,
                cancelled=lambda: self.cancelled,
                on_start=on_start,
                on_finish=on_finish,
            )

            self.cache.save(cache_data)
            if self.cancelled:
                self.progress.emit(
                    "Scan annulé",
                    int(completed * 100 / total) if total else 0,
                    completed,
                    total,
                )
            else:
                self.progress.emit("Scan terminé", 100, total, total)
            self._log_summary(stats, total, "scan")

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
    # Ligne (avec `installation_id`), juste avant sa recherche.
    row_started = Signal(dict)
    done = Signal()
    # LogEvent riches (démarrage, résultat par application, bilan).
    log = Signal(object)

    def __init__(
        self,
        scraper,
        cache_manager,
        rows,
        official_checker=None,
        max_parallel=MAX_PARALLEL_APPS,
        order: DisplayOrder | None = None,
        skip_ids: Callable[[], set[str]] | None = None,
    ):
        """`row_update(pos - 1, dict)` n'émet que les champs distants et
        l'identité (voir `_remote_payload`) ; `pos` est la position d'origine
        dans `rows`, quel que soit l'ordre de traitement.

        `skip_ids()` renvoie les installations à ne pas vérifier (par ex.
        installation en cours) ; évalué au choix ET à la fin de chaque ligne.
        Limite connue : le cache est écrit depuis la copie de ligne reçue à
        la construction ; seuls les champs distants écrasent une entrée de
        cache déjà présente, ce qui préserve ses champs locaux.
        """
        super().__init__()
        self.order = order
        self.skip_ids = skip_ids
        self.scraper = scraper
        self.cache = cache_manager
        self.rows = deepcopy(rows)
        self.official_checker = official_checker
        self.max_parallel = max_parallel

    def run(self):
        total = len(self.rows)

        try:
            checker = (
                self.official_checker
                if self.official_checker is not None
                else OfficialBatch()
            )
            cache_data = index_cache(self.cache.load())

            stats = _RunStats()
            labels = _provider_labels(self.scraper)
            self._log(
                "INFO",
                f"Démarrage : {total} applications, fenêtre de "
                f"{max(1, int(self.max_parallel))}, ordre "
                f"{'visibles d’abord' if self.order else 'du modèle'}",
            )

            if self.rows and not self.cancelled:
                self.progress.emit("Préparation des sources…", 0, 0, total)
                _warm_up(self.scraper)

            completed = 0

            def skipped_ids() -> set:
                if self.skip_ids is None:
                    return set()
                try:
                    return set(self.skip_ids() or ())
                except Exception:
                    logging.exception("skip_ids a échoué")
                    return set()

            def work(entry):
                # Thread du pool : ne touche qu'à sa propre ligne.
                row = entry.get("row")
                if row is None or entry.get("skipped"):
                    return
                try:
                    found = _search_providers(
                        self.scraper, row["name"], self._cancel
                    )
                    if isinstance(found, dict):
                        _apply_search(row, found)
                except SearchCancelled:
                    raise
                except Exception:
                    logging.exception(
                        "Recherche providers impossible pour %s",
                        row["name"],
                    )

                _refresh_official(row, checker)

            def on_start(position, entry):
                original = entry["original"]
                entry["started_at"] = time.monotonic()
                try:
                    row = deepcopy(original)
                    entry["local"] = _disk_version(row)
                    row.update(entry["local"])
                    key = installation_id(row)
                    row["installation_id"] = key
                    entry["key"] = key
                    entry["row"] = row
                    if key in skipped_ids():
                        entry["skipped"] = True
                        return  # ni row_started, ni recherche
                    self.row_started.emit(deepcopy(row))

                    self.progress.emit(
                        f"[{position}/{total}] {row['name']} : vérification",
                        int(completed * 100 / total),
                        completed,
                        total,
                    )
                except Exception:
                    entry["row"] = None
                    logging.exception(
                        "Échec de vérification pour %s",
                        original.get("name", "?"),
                    )

            def on_finish(position, entry, future):
                # QThread : seul écrivain du cache et des signaux de fin.
                nonlocal completed
                error = future.exception()
                if isinstance(error, SearchCancelled):
                    return  # recherche abandonnée : rien en cache
                original = entry["original"]
                row = entry.get("row")
                if entry.get("skipped") or (
                    row is not None and entry.get("key") in skipped_ids()
                ):
                    # Installation fraîche : aucun row_update, aucun cache.
                    self._log(
                        "DEBUG",
                        "ignorée : installation en cours ou récente",
                        app=original.get("name"),
                        key=entry.get("key"),
                    )
                    completed += 1
                    self.progress.emit(
                        f"[{position}/{total}] {original.get('name', '?')}",
                        int(completed * 100 / total),
                        completed,
                        total,
                    )
                    if completed % CHECKPOINT_EVERY == 0:
                        _checkpoint(self.cache, cache_data)
                    return
                if error is not None or row is None:
                    stats.apps += 1
                    stats.errors += 1
                    self._log(
                        "ERROR",
                        "échec de vérification "
                        f"({type(error).__name__ if error else 'préparation'})",
                        app=original.get("name"),
                        key=entry.get("key"),
                    )
                    logging.error(
                        "Échec de vérification pour %s (%s)",
                        original.get("name", "?"),
                        type(error).__name__ if error else "préparation",
                    )
                    # Ligne inchangée : libère l'état « en cours » du tableau
                    # (identité seule : aucun champ local écrasé).
                    unchanged = deepcopy(original)
                    try:
                        unchanged["installation_id"] = (
                            entry.get("key") or installation_id(unchanged)
                        )
                        self.row_update.emit(
                            position - 1, _identity_payload(unchanged)
                        )
                    except Exception:
                        logging.exception(
                            "Ligne inchangée non restituée pour %s",
                            original.get("name", "?"),
                        )
                elif row is not None:
                    try:
                        cacheable = _cacheable(row)
                        existing = cache_data.get(entry["key"])
                        if isinstance(existing, dict):
                            # Champs locaux de l'entrée existante conservés.
                            cacheable = {
                                **existing,
                                **_remote_payload(cacheable),
                                **entry["local"],
                            }
                        cache_data[entry["key"]] = cacheable
                        self.row_update.emit(
                            position - 1,
                            {**_remote_payload(row), **entry["local"]},
                        )
                        self._log_row_result(
                            row,
                            entry["started_at"],
                            False,
                            stats,
                            labels,
                        )
                    except Exception:
                        logging.exception(
                            "Échec de vérification pour %s",
                            original.get("name", "?"),
                        )

                completed += 1
                self.progress.emit(
                    f"[{position}/{total}] {original.get('name', '?')}",
                    int(completed * 100 / total),
                    completed,
                    total,
                )
                if completed % CHECKPOINT_EVERY == 0:
                    _checkpoint(self.cache, cache_data)

            _run_bounded(
                _source_for(
                    [{"original": original} for original in self.rows],
                    lambda entry: _safe_installation_id(entry["original"]),
                    self.order,
                ),
                work,
                limit=self.max_parallel,
                cancelled=lambda: self.cancelled,
                on_start=on_start,
                on_finish=on_finish,
            )

            self.cache.save(cache_data)
            if self.cancelled:
                self.progress.emit(
                    "Vérification annulée",
                    int(completed * 100 / total) if total else 0,
                    completed,
                    total,
                )
            else:
                self.progress.emit(
                    "Vérification terminée", 100, total, total
                )
            self._log_summary(stats, total, "vérification")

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
