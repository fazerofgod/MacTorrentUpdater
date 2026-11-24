# app/core/scraper.py
from concurrent.futures import ThreadPoolExecutor
import logging
from typing import Dict, Any, List

from app.core.providers import DEFAULT_PROVIDERS
from app.core.providers.base import BaseProvider


class MultiProviderScraper:
    def __init__(self, providers: List[BaseProvider] | None = None) -> None:
        self.providers = (
            DEFAULT_PROVIDERS if providers is None else list(providers)
        )
        logging.info(
            "[SCRAPER] providers loaded: %s",
            [getattr(p, "name", p.__class__.__name__) for p in self.providers],
        )

    @staticmethod
    def _name(provider) -> str:
        return getattr(provider, "name", provider.__class__.__name__)

    def _search_one(self, provider, app_name: str) -> tuple[str, dict]:
        """Interroge un provider ; une erreur ne contamine pas les autres."""
        pname = self._name(provider)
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

    def search(self, app_name: str) -> Dict[str, Any]:
        # Chaque provider vise son propre site et sa propre session : les
        # interroger ensemble ramène la durée à celle du plus lent. L'ordre
        # des résultats reste celui des providers.
        with ThreadPoolExecutor(
            max_workers=max(1, len(self.providers)),
            thread_name_prefix="provider",
        ) as pool:
            futures = [
                pool.submit(self._search_one, provider, app_name)
                for provider in self.providers
            ]
            by_provider: Dict[str, Dict[str, Any]] = dict(
                future.result() for future in futures
            )

        # fallback rétro-compatible
        latest_version = None
        update_url = None
        torrent_url = None
        provider_name = None

        for provider in self.providers:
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
            "providers_order": [self._name(p) for p in self.providers],
        }
