# app/core/scraper.py
import concurrent.futures
from concurrent.futures import ThreadPoolExecutor
import logging
import threading
import time
from typing import Dict, Any, List

from app.core.providers import DEFAULT_PROVIDERS
from app.core.providers.base import BaseProvider
from app.core.search_relevance import filter_hits

# Durée maximale accordée à chaque provider, comptée dès qu'il obtient sa
# place (l'attente derrière d'autres applications n'en fait pas partie).
PROVIDER_TIMEOUT = 60.0
# Borne absolue de l'attente d'une place, en multiples de `timeout` : évite
# qu'un provider bloqué n'immobilise indéfiniment les recherches suivantes.
QUEUE_WAIT_FACTOR = 5
# Requêtes simultanées maximales vers un même provider (toutes apps confondues).
PER_PROVIDER_LIMIT = 3
_POLL_INTERVAL = 0.2
# Disjoncteur par provider : après ce nombre de délais dépassés consécutifs,
# la source est ignorée (réponse immédiate, sans file d'attente ni thread)
# pendant `PROVIDER_BREAKER_COOLDOWN` secondes ou jusqu'à la prochaine analyse.
PROVIDER_BREAKER_THRESHOLD = 3
PROVIDER_BREAKER_COOLDOWN = 120.0
BREAKER_REASON = (
    "Source ignorée : trop de délais dépassés ou de blocages anti-robot"
)


class SearchCancelled(Exception):
    """Recherche abandonnée à la demande : aucun résultat partiel."""


class MultiProviderScraper:
    # Indique que search() accepte `cancel` (voir workers.py).
    supports_cancel = True

    def __init__(
        self,
        providers: List[BaseProvider] | None = None,
        *,
        timeout: float = PROVIDER_TIMEOUT,
        per_provider_limit: int = PER_PROVIDER_LIMIT,
        clock=time.monotonic,
    ) -> None:
        self.providers = (
            list(DEFAULT_PROVIDERS) if providers is None else list(providers)
        )
        self.timeout = timeout
        self.per_provider_limit = max(1, int(per_provider_limit))
        self._limits: Dict[str, threading.BoundedSemaphore] = {}
        self._limits_lock = threading.Lock()
        self._clock = clock
        # nom -> [délais consécutifs, instant d'ouverture ou None]
        self._breakers: Dict[str, list] = {}
        self._breaker_lock = threading.Lock()
        logging.info(
            "[SCRAPER] providers loaded: %s",
            [getattr(p, "name", p.__class__.__name__) for p in self.providers],
        )

    @staticmethod
    def _name(provider) -> str:
        return getattr(provider, "name", provider.__class__.__name__)

    def _limit_for(self, pname: str) -> threading.BoundedSemaphore:
        with self._limits_lock:
            semaphore = self._limits.get(pname)
            if semaphore is None:
                semaphore = threading.BoundedSemaphore(
                    self.per_provider_limit
                )
                self._limits[pname] = semaphore
            return semaphore

    def reset_breakers(self) -> None:
        """Referme tous les disjoncteurs (début d'une nouvelle analyse)."""
        with self._breaker_lock:
            self._breakers.clear()

    def _breaker_allows(self, pname: str) -> bool:
        """Faux tant que le disjoncteur du provider est ouvert.

        Une fois le délai de repos écoulé, un appel est laissé passer comme
        sonde et la fenêtre est rouverte : les autres restent ignorés jusqu'à
        la réponse de la sonde (succès = fermeture, délai dépassé = réouverture).
        """
        with self._breaker_lock:
            state = self._breakers.get(pname)
            if state is None or state[1] is None:
                return True
            now = self._clock()
            if now - state[1] < PROVIDER_BREAKER_COOLDOWN:
                return False
            state[1] = now
            return True

    def _breaker_record(self, pname: str, timed_out: bool) -> None:
        with self._breaker_lock:
            if not timed_out:
                self._breakers.pop(pname, None)
                return
            state = self._breakers.setdefault(pname, [0, None])
            state[0] += 1
            if state[0] >= PROVIDER_BREAKER_THRESHOLD:
                if state[1] is None:
                    logging.warning(
                        "[SCRAPER] source ignorée (délais ou blocages répétés): %s", pname
                    )
                state[1] = self._clock()

    def warm_up(self) -> None:
        """Prépare les providers qui le demandent (ex. index Homebrew)."""
        self._warm_up_providers(free_search_only=False)

    def warm_up_free_search(self) -> None:
        """Comme warm_up, limité aux providers de recherche libre.

        La recherche libre n'utilise pas les index des autres sources
        (ex. Homebrew) : inutile de les télécharger.
        """
        self._warm_up_providers(free_search_only=True)

    def _warm_up_providers(self, free_search_only: bool) -> None:
        self.reset_breakers()
        for provider in list(self.providers):
            if free_search_only and not getattr(
                provider, "supports_free_search", False
            ):
                continue
            warm = getattr(provider, "warm_up", None)
            if not callable(warm):
                continue
            try:
                warm()
            except Exception:
                logging.exception(
                    "[SCRAPER] warm_up impossible: %s", self._name(provider)
                )

    def _timeout_entry(self, provider) -> dict:
        return {
            "latest_version": None,
            "update_url": None,
            "torrent_url": None,
            "downloads": [],
            "status": "error",
            "is_torrent": bool(getattr(provider, "is_torrent", False)),
            "error": "Timeout",
            "reason": f"Délai dépassé ({self.timeout:g} s)",
        }

    def _breaker_entry(self, provider) -> dict:
        entry = self._timeout_entry(provider)
        entry["reason"] = BREAKER_REASON
        return entry

    def _breaker_observe(self, pname: str, entry: dict) -> None:
        if entry.get("reason") == BREAKER_REASON:
            return  # produit par le disjoncteur : ne compte pas comme un délai
        # Un blocage anti-robot ou une limite de débit (HTTP 429) dure :
        # inutile de réinterroger la source pendant cette analyse.
        error = str(entry.get("error") or "")
        self._breaker_record(
            pname, error in {"Timeout", "blocked"} or "(429)" in error
        )

    def _search_one(
        self,
        provider,
        app_name: str,
        stop: threading.Event | None = None,
        deadline: float | None = None,
        starts: dict | None = None,
        slot: int = 0,
        run=None,
    ) -> tuple[str, dict]:
        """Interroge un provider ; une erreur ne contamine pas les autres.

        `deadline` borne l'attente d'une place ; le délai du provider lui-même
        démarre à l'obtention de la place (publiée dans `starts[slot]`).
        """
        pname = self._name(provider)
        semaphore = self._limit_for(pname)
        while True:
            wait = _POLL_INTERVAL
            if deadline is not None:
                wait = max(0.0, min(wait, deadline - time.monotonic()))
            if semaphore.acquire(timeout=wait):
                break
            if stop is not None and stop.is_set():
                return pname, self._timeout_entry(provider)
            if not self._breaker_allows(pname):
                return pname, self._breaker_entry(provider)
            if deadline is not None and time.monotonic() >= deadline:
                return pname, self._timeout_entry(provider)
        try:
            if stop is not None and stop.is_set():
                return pname, self._timeout_entry(provider)
            if starts is not None:
                starts[slot] = time.monotonic()
            return (run or self._query)(provider, pname, app_name)
        finally:
            semaphore.release()

    def _query(self, provider, pname: str, app_name: str) -> tuple[str, dict]:
        try:
            result = provider.search(app_name)
            latest = result.get("latest_version")
            status = result.get("status")
            if status not in {"found", "not_found", "error"}:
                status = "found" if latest else "not_found"
            entry = {
                "latest_version": latest,
                "update_url": result.get("update_url"),
                "torrent_url": result.get("torrent_url"),
                "downloads": result.get("downloads", []),
                "status": status,
                "is_torrent": bool(getattr(provider, "is_torrent", False)),
            }
            if result.get("torrent_id"):
                entry["torrent_id"] = result["torrent_id"]
            if status == "error":
                entry["error"] = result.get("error")
                if result.get("reason"):
                    entry["reason"] = result["reason"]
            return pname, entry
        except Exception as exc:
            logging.exception("[SCRAPER] provider error: %s", pname)
            return pname, {
                "latest_version": None,
                "update_url": None,
                "torrent_url": None,
                "downloads": [],
                "status": "error",
                "is_torrent": bool(getattr(provider, "is_torrent", False)),
                "error": type(exc).__name__,
            }

    def _collect(
        self,
        providers,
        app_name: str,
        cancel: threading.Event | None,
        run=None,
        on_done=None,
    ) -> Dict[str, Dict[str, Any]]:
        """Interroge `providers` en parallèle ; une entrée par provider.

        Socle commun de search() et search_free() : exécuteur, places par
        provider, PROVIDER_TIMEOUT, disjoncteur et annulation. `run`
        (défaut : `_query`) produit l'entrée d'un provider ; les échecs,
        délais et sources ignorées donnent des entrées status « error ».
        `on_done(nom, entrée)` est appelé (thread appelant) dès qu'un
        provider a fini : succès, erreur, délai ou disjoncteur ouvert.
        """
        def notify(name, entry):
            if on_done is None:
                return
            try:
                on_done(name, entry)
            except Exception:  # un observateur ne doit jamais casser la recherche
                logging.exception("[SCRAPER] observateur de progression")

        # Chaque provider vise son propre site : les interroger ensemble
        # ramène la durée à celle du plus lent, bornée par `timeout`.
        # Pas de `with` : l'arrêt ne doit pas attendre un provider bloqué.
        stop = threading.Event()
        queue_deadline = time.monotonic() + self.timeout * QUEUE_WAIT_FACTOR
        starts: Dict[int, float] = {}
        pool = ThreadPoolExecutor(
            max_workers=max(1, len(providers)),
            thread_name_prefix="provider",
        )
        by_provider: Dict[str, Dict[str, Any]] = {}
        try:
            active = []
            for slot, provider in enumerate(providers):
                pname = self._name(provider)
                if self._breaker_allows(pname):
                    active.append((slot, provider))
                else:
                    by_provider[pname] = self._breaker_entry(provider)
                    notify(pname, by_provider[pname])
            futures = {
                pool.submit(
                    self._search_one,
                    provider,
                    app_name,
                    stop,
                    queue_deadline,
                    starts,
                    slot,
                    run,
                ): (slot, provider)
                for slot, provider in active
            }
            pending = set(futures)
            while pending:
                if cancel is not None and cancel.is_set():
                    raise SearchCancelled(app_name)
                done, pending = concurrent.futures.wait(
                    pending,
                    timeout=_POLL_INTERVAL,
                    return_when=concurrent.futures.FIRST_COMPLETED,
                )
                for future in done:
                    pname, entry = future.result()
                    by_provider[pname] = entry
                    self._breaker_observe(pname, entry)
                    notify(pname, entry)
                now = time.monotonic()
                for future in list(pending):
                    slot, provider = futures[future]
                    began = starts.get(slot)
                    if now >= queue_deadline or (
                        began is not None and now >= began + self.timeout
                    ):
                        pending.discard(future)
                        logging.warning(
                            "[SCRAPER] timeout: %s", self._name(provider)
                        )
                        entry = self._timeout_entry(provider)
                        by_provider[self._name(provider)] = entry
                        self._breaker_observe(self._name(provider), entry)
                        notify(self._name(provider), entry)
            if cancel is not None and cancel.is_set():
                raise SearchCancelled(app_name)
        finally:
            stop.set()
            pool.shutdown(wait=False, cancel_futures=True)

        # Ordre des providers (et non d'arrivée) pour des résultats stables.
        return {
            self._name(p): by_provider[self._name(p)]
            for p in providers
            if self._name(p) in by_provider
        }

    def _query_free(
        self, provider, pname: str, query: str
    ) -> tuple[str, dict]:
        """Entrée de recherche libre : {"hits": [...]} ou status « error ».

        Les résultats sans rapport avec la requête (voir `search_relevance`)
        sont écartés ici, pour tous les providers (Torznab compris).
        """
        try:
            raw = list(provider.search_results(query) or [])
            hits, dropped = filter_hits(raw, query)
            if dropped:
                logging.debug(
                    "[SCRAPER] pertinence: %s écarte %d/%d résultat(s)",
                    pname, dropped, len(raw),
                )
            return pname, {
                "status": "found" if hits else "not_found",
                "hits": hits,
                "dropped": dropped,
            }
        except Exception as exc:
            # Pas de trace complète : un message d'exception pourrait citer
            # une URL contenant un secret (clé d'API).
            logging.warning(
                "[SCRAPER] recherche libre impossible: %s (%s)",
                pname,
                type(exc).__name__,
            )
            return pname, {
                "status": "error",
                "hits": [],
                "error": getattr(exc, "reason", None) or type(exc).__name__,
            }

    # Indique au worker de recherche que `search_free` accepte
    # `on_provider_done` (les doublures de test n'ont pas ce paramètre).
    supports_progress = True

    def free_search_names(self) -> list[str]:
        """Noms des providers interrogés par `search_free` (le total d'une
        barre de progression ; les sources sans recherche libre n'y sont
        pas)."""
        return [
            self._name(p) for p in self.providers
            if getattr(p, "supports_free_search", False)
        ]

    def search_free(
        self,
        query: str,
        cancel: threading.Event | None = None,
        on_provider_done=None,
    ) -> Dict[str, Any]:
        """Recherche libre (mode Search) auprès des providers compatibles.

        Retourne {"hits": [...], "errors": {provider: raison}, "skipped":
        [providers sans recherche libre]}. Les hits suivent l'ordre des
        providers. Lève SearchCancelled si `cancel` est positionné.
        `on_provider_done(nom, nb_résultats | message_d_erreur)` est appelé
        à mesure que chaque provider interrogé termine (succès, erreur,
        délai ou source suspendue) ; les sources sans recherche libre n'en
        déclenchent aucun.
        """
        providers = self.providers
        capable = [
            p for p in providers
            if getattr(p, "supports_free_search", False)
        ]
        skipped = [
            self._name(p) for p in providers
            if not getattr(p, "supports_free_search", False)
        ]
        query = " ".join((query or "").split())
        hits: List[Dict[str, Any]] = []
        errors: Dict[str, str] = {}
        if query and capable:
            def progress(pname, entry):
                if on_provider_done is None:
                    return
                if entry.get("status") == "error":
                    outcome = (
                        entry.get("reason") or entry.get("error") or "Erreur"
                    )
                else:
                    outcome = len(entry.get("hits") or [])
                on_provider_done(pname, outcome)

            by_provider = self._collect(
                capable, query, cancel, run=self._query_free,
                on_done=progress,
            )
            for pname, entry in by_provider.items():
                if entry.get("status") == "error":
                    errors[pname] = (
                        entry.get("reason") or entry.get("error") or "Erreur"
                    )
                hits.extend(entry.get("hits") or [])
        return {"hits": hits, "errors": errors, "skipped": skipped}

    def search(
        self, app_name: str, cancel: threading.Event | None = None
    ) -> Dict[str, Any]:
        # Les providers sont figés une fois pour tout l'appel : une liste
        # remplacée en cours de route ne doit pas désaligner les résultats.
        providers = self.providers
        by_provider = self._collect(providers, app_name, cancel)

        # fallback rétro-compatible
        latest_version = None
        update_url = None
        torrent_url = None
        provider_name = None

        for provider in providers:
            pname = self._name(provider)
            p = by_provider.get(pname, {})
            if p.get("latest_version"):
                latest_version = p.get("latest_version")
                update_url = p.get("update_url")
                torrent_url = p.get("torrent_url")
                provider_name = pname
                break

        return {
            "name": app_name,
            "latest_version": latest_version,
            "update_url": update_url,
            "torrent_url": torrent_url,
            "provider": provider_name,
            "by_provider": by_provider,
            "providers_order": [self._name(p) for p in providers],
        }
