"""Rapprochement d'un résultat de recherche avec les applications installées.

Sert au mode Search : un résultat TorrentMac propose « Installer » (rien de
tel n'est installé), « Mettre à jour » (installé et résultat plus récent) ou
« À jour ». Le rapprochement se fait par nom de produit normalisé
(`product_key`), d'abord sur l'inventaire déjà connu du mode Updates, puis,
à défaut, sur le contenu du dossier Applications.

Sans Qt : `InstalledIndex` est construit et interrogé dans le thread du
worker de recherche (la lecture des bundles ne bloque jamais l'interface).
"""

import logging
import os
import re
from pathlib import Path

from app.core.app_scanner import read_app
from app.core.providers.base import TITLE_PATTERN_V, product_key

DEFAULT_APPLICATIONS_DIR = Path("/Applications")

_TAGS = re.compile(r"[\[\(][^\]\)]*[\]\)]")
_PLATFORM_TAIL = re.compile(
    r"(?i)[\s_-]+(?:for[\s_-]+)?(?:mac\s?os(?:\s?x)?|os\s?x|mac)\s*$"
)
_UNKNOWN_VERSIONS = {"", "unknown", "none"}


def product_name(title: str) -> str:
    """Nom du produit d'un titre de résultat.

    « Mole 1.22.0 for Mac » -> « Mole » ; « Foo [TNT] » -> « Foo ».
    """
    text = " ".join(_TAGS.sub(" ", str(title or "")).split())
    parsed = TITLE_PATTERN_V.fullmatch(text)
    name = parsed["product"] if parsed else text
    return _PLATFORM_TAIL.sub("", name).strip(" -–_")


def title_version(title: str, version: str = "") -> str:
    """Version du résultat : celle fournie, sinon celle du titre."""
    version = str(version or "").strip()
    if version:
        return version
    parsed = TITLE_PATTERN_V.fullmatch(
        " ".join(_TAGS.sub(" ", str(title or "")).split())
    )
    return parsed["version"] if parsed else ""


def _clean_version(value) -> str:
    text = str(value or "").strip()
    return "" if text.casefold() in _UNKNOWN_VERSIONS else text


def snapshot_inventory(rows) -> list[dict]:
    """Copie légère des lignes de l'inventaire (thread UI) pour le worker."""
    snapshot = []
    for row in rows or []:
        if not isinstance(row, dict) or not row.get("path"):
            continue
        snapshot.append({
            "installation_id": row.get("installation_id"),
            "name": row.get("name"),
            "display_name": row.get("display_name"),
            "path": row.get("path"),
            "version": row.get("version"),
        })
    return snapshot


class InstalledIndex:
    """Applications installées, indexées par nom de produit normalisé.

    `inventory` : lignes de l'inventaire (voir `snapshot_inventory`).
    `applications_dir` : dossier listé en repli (une seule fois, paresseux).
    `reader(path)` : lecteur de bundle (`read_app`), appelé seulement pour les
    applications rapprochées et mémorisé.
    """

    def __init__(
        self,
        inventory=(),
        applications_dir=DEFAULT_APPLICATIONS_DIR,
        reader=None,
    ):
        self.applications_dir = Path(applications_dir)
        self._reader = reader or read_app
        self._inventory: dict[str, dict] = {}
        for row in inventory or []:
            if not isinstance(row, dict):
                continue
            for name in (
                row.get("name"),
                row.get("display_name"),
                Path(str(row.get("path") or "")).stem,
            ):
                key = product_key(str(name or ""))
                if key:
                    self._inventory.setdefault(key, row)
        self._disk: dict[str, Path] | None = None
        self._versions: dict[str, str] = {}

    def _listing(self) -> dict[str, Path]:
        if self._disk is None:
            self._disk = {}
            try:
                with os.scandir(self.applications_dir) as entries:
                    for entry in entries:
                        name = entry.name
                        if name.startswith(".") or not name.endswith(".app"):
                            continue
                        key = product_key(name[: -len(".app")])
                        if key:
                            self._disk.setdefault(key, Path(entry.path))
            except OSError as exc:
                logging.warning(
                    "Dossier Applications illisible : %s", type(exc).__name__
                )
        return self._disk

    def _disk_version(self, path: Path) -> str:
        key = str(path)
        if key not in self._versions:
            try:
                self._versions[key] = _clean_version(
                    self._reader(path).get("version")
                )
            except Exception:  # noqa: BLE001 - bundle illisible : inconnue
                self._versions[key] = ""
        return self._versions[key]

    def lookup(self, title: str):
        """Application installée correspondant au résultat `title`, ou None.

        {"name", "version", "path", "key"} : `key` est la clé d'installation
        de l'inventaire (`path:...`), None pour une application trouvée
        seulement dans le dossier Applications.
        """
        key = product_key(product_name(title))
        if not key:
            return None
        row = self._inventory.get(key)
        if row is not None:
            return {
                "name": str(row.get("display_name") or row.get("name") or ""),
                "version": _clean_version(row.get("version")),
                "path": str(row.get("path") or ""),
                "key": row.get("installation_id") or None,
            }
        path = self._listing().get(key)
        if path is not None:
            return {
                "name": path.stem,
                "version": self._disk_version(path),
                "path": str(path),
                "key": None,
            }
        return None
