"""Worker de la recherche libre (mode Search) : une requête, annulable."""

from copy import deepcopy
import logging
import time

from PySide6.QtCore import Signal

from app.core.installed_match import (
    InstalledIndex,
    DEFAULT_APPLICATIONS_DIR,
    title_version,
)
from app.core.scraper import SearchCancelled
from app.core.search_relevance import clean_query
from app.ui.log_events import redact
from app.ui.search_model import INSTALL_PROVIDERS
from app.ui.workers import CancellableWorker, _warm_up

STAGE = "recherche"
# Clé d'erreur d'un échec qui n'est imputable à aucun provider.
GLOBAL_ERROR_KEY = "recherche"
PREPARING = "Préparation des sources…"


def _clean_result(result) -> tuple[list, dict, list]:
    """(hits, erreurs, ignorés) d'un retour de `search_free`, assainis : les
    raisons d'erreur passent par `redact` (elles peuvent citer une URL)."""
    if not isinstance(result, dict):
        return [], {}, []
    hits = [h for h in result.get("hits") or [] if isinstance(h, dict)]
    errors = {
        str(name): redact(str(reason or "Erreur"))
        for name, reason in (result.get("errors") or {}).items()
    }
    skipped = [str(name) for name in result.get("skipped") or []]
    return hits, errors, skipped


def progress_label(order, outcomes, label_of=lambda name: name) -> str:
    """« TorrentMac ✓ · MacAppDownload… (2/3) » : sources terminées (✓ ou ✗
    en cas d'erreur) puis sources encore en cours, et le décompte."""
    done = [
        f"{label_of(name)} {'✗' if isinstance(outcome, str) else '✓'}"
        for name, outcome in outcomes.items()
    ]
    pending = [f"{label_of(name)}…" for name in order if name not in outcomes]
    return f"{' · '.join(done + pending)} ({len(outcomes)}/{len(order)})"


class SearchWorker(CancellableWorker):
    # Le worker possède sa barre, son bouton Annuler et sa ligne d'état
    # (page Search) : la fenêtre n'affiche pas les siens.
    own_ui = True

    # Message, pourcentage, providers terminés, total (0 : indéterminé).
    progress = Signal(str, int, int, int)
    # Requête, résultats (liste de dicts), erreurs {provider: raison},
    # providers sans recherche libre.
    search_done = Signal(str, object, object, object)
    done = Signal()
    log = Signal(object)

    def __init__(
        self,
        scraper,
        query,
        inventory=(),
        applications_dir=DEFAULT_APPLICATIONS_DIR,
        label_of=lambda name: name,
    ):
        """`query` : saisie brute, une seule requête (la virgule n'est pas un
        séparateur). `inventory` : lignes du mode Updates (copie légère) pour
        reconnaître les applications installées ; `applications_dir` : repli."""
        super().__init__()
        self.scraper = scraper
        self.query = clean_query(query)
        self.inventory = list(inventory or [])
        self.applications_dir = applications_dir
        self.label_of = label_of

    def _log(self, level, message, app=None, stage=STAGE, key=None):
        # Un message peut citer une URL (clé d'API) : toujours masqué.
        super()._log(level, redact(str(message)), app, stage, key)

    def _provider_names(self) -> list[str]:
        """Noms des providers réellement interrogés (total de la barre)."""
        names = getattr(self.scraper, "free_search_names", None)
        if callable(names):
            try:
                return [str(n) for n in names()]
            except Exception:  # noqa: BLE001 - total inconnu : indéterminé
                return []
        return [
            str(getattr(p, "name", ""))
            for p in getattr(self.scraper, "providers", []) or []
            if getattr(p, "supports_free_search", False) is True
        ]

    def _search(self, order, outcomes):
        search = self.scraper.search_free
        kwargs = {}
        if getattr(self.scraper, "supports_cancel", False) is True:
            kwargs["cancel"] = self._cancel
        if getattr(self.scraper, "supports_progress", False) is True:
            def provider_done(name, outcome):
                outcomes[name] = outcome
                self._emit_progress(order, outcomes)
                detail = (
                    f"{outcome} résultat(s)"
                    if isinstance(outcome, int)
                    else f"erreur ({outcome})"
                )
                self._log("DEBUG", f"{name} : {detail}")

            kwargs["on_provider_done"] = provider_done
        return search(self.query, **kwargs)

    def _emit_progress(self, order, outcomes) -> None:
        total = len(order)
        done = len(outcomes)
        self.progress.emit(
            progress_label(order, outcomes, self.label_of),
            int(done * 100 / total) if total else 0,
            done,
            total,
        )

    def _annotate(self, hits) -> None:
        """Ajoute `local` (application installée rapprochée) aux résultats
        TorrentMac ; sans effet de bord hors du worker."""
        index = None
        for hit in hits:
            if str(hit.get("provider") or "").lower() not in INSTALL_PROVIDERS:
                continue
            if index is None:
                index = InstalledIndex(self.inventory, self.applications_dir)
            title = str(hit.get("title") or "")
            local = index.lookup(title)
            if local is not None:
                hit["local"] = local
                if not hit.get("version"):
                    hit["version"] = title_version(title)

    def run(self):
        query = self.query
        started = time.monotonic()
        try:
            self._log("INFO", f"Recherche libre : « {query} »")
            if not query or self.cancelled:
                return
            order = self._provider_names()
            outcomes: dict = {}
            self.progress.emit(PREPARING, 0, 0, 0)
            _warm_up(self.scraper, "warm_up_free_search")
            if self.cancelled:
                raise SearchCancelled(query)
            if order:
                self._emit_progress(order, outcomes)
            else:
                self.progress.emit("Recherche en cours…", 0, 0, 0)
            result = self._search(order, outcomes)
            hits, issues, skipped = _clean_result(result)
            hits = deepcopy(hits)
            self._annotate(hits)
            self._log("INFO", f"« {query} » : {len(hits)} résultat(s)")
            for provider, reason in issues.items():
                self._log("WARN", f"{provider} : {reason}")
            self.search_done.emit(query, hits, dict(issues), list(skipped))
            self.progress.emit("Recherche terminée", 100, len(order), len(order))
            self._log(
                "INFO",
                f"Bilan : {len(hits)} résultat(s), {len(issues)} erreur(s), "
                f"{time.monotonic() - started:.1f} s",
            )
        except SearchCancelled:
            self._log("WARN", "Recherche annulée")
            self.progress.emit("Recherche annulée", 0, 0, 0)
        except Exception as exc:
            logging.error(
                "Recherche libre « %s » impossible (%s)",
                query, type(exc).__name__,
            )
            self._log(
                "ERROR",
                f"« {query} » : échec de la recherche "
                f"({type(exc).__name__})",
            )
            self.search_done.emit(
                query, [], {GLOBAL_ERROR_KEY: type(exc).__name__}, []
            )
            self.progress.emit(
                "Échec de la recherche : consulter les logs", 100, 0, 0
            )
        finally:
            self.done.emit()
