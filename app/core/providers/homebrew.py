"""Provider Homebrew Cask : version courante d'un cask correspondant à l'app.

L'index officiel (~19 Mo) est réduit à une table compacte conservée sur
disque. La correspondance est exacte et refuse les cas ambigus, comme les
autres providers : aucun résultat vaut mieux qu'un mauvais rapprochement.
"""

import json
import logging
import os
from pathlib import Path
import re
import tempfile
import threading
import time

import requests

from app.core.http_utils import bounded_get
from app.core.providers.base import BaseProvider, product_key

INDEX_URL = "https://formulae.brew.sh/api/cask.json"
DEFAULT_INDEX_PATH = "data/homebrew_index.json"
MAX_INDEX_BYTES = 40 * 1024 * 1024
INDEX_TTL = 24 * 3600
RETRY_DELAY = 600

TOKEN_PATTERN = re.compile(r"[a-z0-9][a-z0-9@._+-]*")
NUMERIC_VERSION = re.compile(r"[0-9]+(?:\.[0-9]+)*")
GITHUB_REPO = re.compile(
    r"https://github\.com/([A-Za-z0-9][A-Za-z0-9-]*)/([A-Za-z0-9._-]+)(?:[/?#]|$)"
)


def clean_version(value) -> str | None:
    """Garde une version strictement numérique ; ignore 'latest' et les builds."""
    if not isinstance(value, str):
        return None
    version = value.split(",", 1)[0].strip()
    return version if NUMERIC_VERSION.fullmatch(version) else None


def github_repo_of(value) -> str | None:
    """Déduit 'propriétaire/dépôt' d'une URL github.com, sinon None."""
    if not isinstance(value, str):
        return None
    match = GITHUB_REPO.match(value)
    return f"{match[1]}/{match[2]}" if match else None


def compact_index(payload) -> dict:
    """Réduit l'index Homebrew aux casks d'applications exploitables."""
    if not isinstance(payload, list):
        raise ValueError("Index Homebrew invalide")

    casks = {}
    for cask in payload:
        if not isinstance(cask, dict):
            continue
        token = cask.get("token")
        version = clean_version(cask.get("version"))
        if (
            not isinstance(token, str)
            or not TOKEN_PATTERN.fullmatch(token)
            or version is None
            or cask.get("deprecated")
            or cask.get("disabled")
        ):
            continue

        names = [
            name for name in cask.get("name") or [] if isinstance(name, str)
        ]
        for artifact in cask.get("artifacts") or []:
            if not isinstance(artifact, dict):
                continue
            for entry in artifact.get("app") or []:
                if isinstance(entry, str) and entry.endswith(".app"):
                    names.append(entry[:-4])

        keys = sorted({key for key in map(product_key, names) if key})
        if keys:
            casks[token] = {"version": version, "keys": keys}
            repo = github_repo_of(cask.get("url")) or github_repo_of(
                cask.get("homepage")
            )
            if repo:
                casks[token]["repo"] = repo

    return casks


class HomebrewCaskProvider(BaseProvider):
    name = "homebrew"
    label = "Homebrew"
    editable_fields = frozenset({"label", "is_torrent"})

    def __init__(
        self,
        base_url: str = "https://formulae.brew.sh",
        index_path: str = DEFAULT_INDEX_PATH,
    ) -> None:
        super().__init__(base_url)
        self.index_path = Path(index_path)
        self._lock = threading.Lock()
        self._lookup: dict[str, list[str]] | None = None
        self._casks: dict = {}
        self._failed_at: float | None = None

    def _empty(self) -> dict:
        return self._empty_result()

    def _read_disk(self) -> dict | None:
        """Retourne l'index sur disque s'il est lisible et assez récent."""
        try:
            payload = json.loads(self.index_path.read_text(encoding="utf-8"))
            fetched_at = float(payload["fetched_at"])
            casks = payload["casks"]
        except (OSError, ValueError, KeyError, TypeError):
            return None

        if not isinstance(casks, dict) or time.time() - fetched_at > INDEX_TTL:
            return None
        return casks

    def _write_disk(self, casks: dict) -> None:
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, filename = tempfile.mkstemp(
            dir=self.index_path.parent,
            prefix=f".{self.index_path.name}.",
            suffix=".tmp",
        )
        temporary = Path(filename)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump({"fetched_at": time.time(), "casks": casks}, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.index_path)
        finally:
            temporary.unlink(missing_ok=True)

    def _download_index(self) -> dict:
        content, _ = bounded_get(
            self.session,
            INDEX_URL,
            self._validate_page_url,
            max_bytes=MAX_INDEX_BYTES,
            deadline=90,
            too_slow="Téléchargement de l'index Homebrew trop long",
            too_large="Index Homebrew trop volumineux",
        )
        return compact_index(json.loads(content))

    def _load(self) -> bool:
        """Charge l'index en mémoire ; un échec n'est retenté qu'après un délai."""
        if self._lookup is not None:
            return True
        if (
            self._failed_at is not None
            and time.monotonic() - self._failed_at < RETRY_DELAY
        ):
            return False

        casks = self._read_disk()
        if casks is None:
            try:
                casks = self._download_index()
            except (requests.RequestException, ValueError) as exc:
                self._failed_at = time.monotonic()
                logging.warning(
                    "[homebrew] Index indisponible (%s)", type(exc).__name__
                )
                return False
            try:
                self._write_disk(casks)
            except OSError as exc:
                logging.warning("[homebrew] Index non mémorisé : %s", exc)

        lookup: dict[str, list[str]] = {}
        for token, entry in casks.items():
            for key in entry.get("keys", []):
                lookup.setdefault(key, []).append(token)

        self._casks = casks
        self._lookup = lookup
        return True

    def warm_up(self) -> bool:
        """Charge l'index avant la fan-out (évite de bloquer les autres)."""
        with self._lock:
            return self._load()

    def _match(self, app_name: str) -> str | None:
        """Cask unique pour ce nom, ou None si absent ou ambigu."""
        key = product_key(app_name)
        tokens = (self._lookup or {}).get(key, []) if key else []
        if len(tokens) > 1:
            exact = [t for t in tokens if product_key(t) == key]
            tokens = exact if len(exact) == 1 else []
        return tokens[0] if len(tokens) == 1 else None

    def github_repo(self, app_name: str) -> str | None:
        """Dépôt GitHub du cask correspondant, si le cask est non ambigu."""
        with self._lock:
            if not self._load():
                return None
            token = self._match(" ".join((app_name or "").split()))
            return self._casks[token].get("repo") if token else None

    def search(self, app_name: str) -> dict:
        with self._lock:
            if not self._load():
                return self._empty_result("error", "IndexUnavailable")
            token = self._match(" ".join((app_name or "").split()))
            version = self._casks[token]["version"] if token else None

        if token is None:
            logging.info("[homebrew] Aucun cask non ambigu pour %s", app_name)
            return self._empty()

        result = self._empty()
        result["latest_version"] = version
        result["status"] = "found"
        result["update_url"] = f"{self.base_url}/cask/{token}"
        return result
