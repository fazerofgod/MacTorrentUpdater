"""Consultation prudente du catalogue Mac App Store, sans installation."""

from copy import deepcopy
import json
import os
from pathlib import Path
import platform
import re
import threading
import time
from urllib.parse import urlsplit

import requests

from app.core.sparkle import numeric_version

LOOKUP_URL = "https://itunes.apple.com/lookup"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


def empty_result(reason: str, *, status: str = "unknown") -> dict:
    """Construit un résultat compatible avec les vérifications officielles."""
    return {
        "source": "appstore",
        "status": status,
        "latest_version": None,
        "latest_build": None,
        "update_url": None,
        "catalog_found": False,
        "matching_method": "bundle_id_exact",
        "reason": reason,
    }


def store_page(value) -> str | None:
    """Accepte uniquement une page HTTPS Apple sans identifiants intégrés."""
    if not isinstance(value, str) or not value:
        return None
    if any(character.isspace() for character in value):
        return None

    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme == "https"
            and parsed.hostname in {"apps.apple.com", "itunes.apple.com"}
            and parsed.username is None
            and parsed.password is None
            and parsed.port in {None, 443}
        ):
            return value
    except ValueError:
        return None

    return None


def inspect_catalog(
    payload: dict,
    app: dict,
    *,
    installed_from_store: bool,
    system_version: str,
) -> dict:
    """Vérifie identité, plateforme et version sans effectuer de réseau."""
    bundle_id = app.get("bundle_id")
    results = payload.get("results")
    if not isinstance(results, list):
        return empty_result("Réponse du catalogue invalide")

    matches = [
        item
        for item in results
        if isinstance(item, dict)
        and item.get("bundleId") == bundle_id
        and item.get("kind") == "mac-software"
    ]

    if len(matches) != 1:
        return empty_result(
            "Aucune correspondance Mac unique pour cet identifiant"
        )

    item = matches[0]
    version = item.get("version")
    url = store_page(item.get("trackViewUrl"))
    result = {
        **empty_result(""),
        "latest_version": version if isinstance(version, str) else None,
        "update_url": url,
        "catalog_found": True,
        "minimum_system_version": item.get("minimumOsVersion"),
        "distribution_verified": installed_from_store,
    }

    if not installed_from_store:
        result["reason"] = (
            "Produit identifié dans le catalogue App Store, "
            "mais installation locale non identifiée comme App Store. "
            "Comparaison entre distributions non confirmée."
        )
        return result

    try:
        minimum = item.get("minimumOsVersion")
        if minimum:
            if numeric_version(system_version) < numeric_version(minimum):
                result["status"] = "incompatible"
                result["reason"] = (
                    "La version du catalogue exige un macOS plus récent"
                )
                return result

        remote = numeric_version(version)
        installed = numeric_version(app.get("version") or "")
    except (TypeError, ValueError):
        result["reason"] = (
            "Versions absentes ou non comparables par le comparateur numérique"
        )
        return result

    if remote > installed:
        result["status"] = "available"
    elif remote == installed:
        result["status"] = "current"
    else:
        result["status"] = "ahead"

    return result


class AppStoreLookup:
    """Consultation par bundle_id, avec cache limité au lot courant."""

    def __init__(
        self,
        country: str | None = None,
        *,
        minimum_interval: float = 3.2,
        clock=time.monotonic,
        sleep=time.sleep,
    ) -> None:
        country = country or os.environ.get(
            "MACTORRENT_APPSTORE_COUNTRY", "US"
        )
        if not re.fullmatch(r"[A-Za-z]{2}", country):
            raise ValueError("Le pays App Store doit avoir deux lettres")

        self.country = country.upper()
        self.minimum_interval = minimum_interval
        self._payloads = {}
        self._errors = {}
        self._clock = clock
        self._sleep = sleep
        # Sous threads : le créneau est réservé sous verrou, l'attente a lieu
        # hors verrou ; les requêtes restent espacées de minimum_interval.
        self._slot_lock = threading.Lock()
        self._next_slot = None
        self._cache_lock = threading.Lock()
        self._key_locks = {}

    def _wait_for_slot(self) -> None:
        """Réserve le prochain créneau de requête puis l'attend."""
        with self._slot_lock:
            now = self._clock()
            slot = now if self._next_slot is None else max(
                now, self._next_slot
            )
            self._next_slot = slot + self.minimum_interval
        if slot > now:
            self._sleep(slot - now)

    def _lookup(self, bundle_id: str) -> dict:
        """Consulte Apple avec taille limitée et sans redirection implicite."""
        self._wait_for_slot()
        started = time.monotonic()

        with requests.Session() as session:
            session.trust_env = False
            session.headers["User-Agent"] = "MacTorrentUpdaterBeta6"

            with session.get(
                LOOKUP_URL,
                params={
                    "bundleId": bundle_id,
                    "entity": "macSoftware",
                    "country": self.country,
                },
                timeout=(5, 10),
                stream=True,
                allow_redirects=False,
            ) as response:
                response.raise_for_status()
                if response.status_code != 200:
                    raise ValueError("Réponse HTTP Apple inattendue")

                content = bytearray()
                for block in response.iter_content(chunk_size=16384):
                    if time.monotonic() - started > 30:
                        raise ValueError("Consultation Apple trop longue")
                    content.extend(block)
                    if len(content) > MAX_RESPONSE_BYTES:
                        raise ValueError("Réponse Apple trop volumineuse")

        payload = json.loads(bytes(content))
        if not isinstance(payload, dict):
            raise ValueError("Racine JSON Apple invalide")
        return payload

    def check(self, app: dict) -> dict:
        """Compare le catalogue avec cette installation particulière."""
        bundle_id = app.get("bundle_id")
        if (
            not isinstance(bundle_id, str)
            or not bundle_id
            or any(character.isspace() for character in bundle_id)
        ):
            return empty_result("Identifiant de bundle absent ou invalide")

        key = (self.country, bundle_id)
        with self._cache_lock:
            key_lock = self._key_locks.setdefault(key, threading.Lock())
        # Un verrou par clé : un seul appel réseau par bundle_id, sans
        # bloquer les consultations d'autres identifiants.
        with key_lock:
            if key not in self._payloads and key not in self._errors:
                try:
                    self._payloads[key] = self._lookup(bundle_id)
                except (
                    requests.RequestException,
                    ValueError,
                    UnicodeError,
                ) as exc:
                    self._errors[key] = type(exc).__name__

        if key in self._errors:
            return empty_result(
                f"Catalogue Apple inaccessible ({self._errors[key]})",
                status="error",
            )

        path = app.get("path")
        installed_from_store = False
        if isinstance(path, str) and Path(path).is_absolute():
            receipt = Path(path) / "Contents" / "_MASReceipt" / "receipt"
            installed_from_store = receipt.is_file()

        result = inspect_catalog(
            deepcopy(self._payloads[key]),
            app,
            installed_from_store=installed_from_store,
            system_version=platform.mac_ver()[0],
        )
        result["country"] = self.country
        return result
