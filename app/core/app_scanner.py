"""Inventaire local des applications, sans réseau ni écriture du cache."""

import logging
import plistlib
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.core.cache_manager import CacheManager
from app.core.installation_identity import installation_id

APPLICATIONS_DIR = "/Applications"


class AppScanner:
    """Inventorie les bundles par installation, sans fusion par nom."""

    def __init__(
        self,
        cache: CacheManager,
        applications_dir: str | Path | None = None,
    ) -> None:
        self.cache = cache
        self.applications_dir = Path(
            applications_dir
            if applications_dir is not None
            else APPLICATIONS_DIR
        ).absolute()

    @staticmethod
    def _text(value: Any) -> str:
        """Retourne une métadonnée textuelle nettoyée."""
        return value.strip() if isinstance(value, str) else ""

    def _resolve_icon_path(
        self,
        app_path: str,
        icon_file: str,
    ) -> str | None:
        """Résout une icône sans sortir du dossier Resources."""
        if not icon_file:
            return None

        resources = Path(app_path) / "Contents" / "Resources"
        icon_name = Path(icon_file)
        if not icon_name.suffix:
            icon_name = icon_name.with_suffix(".icns")

        candidate = resources / icon_name

        try:
            resolved = candidate.resolve()
            if not resolved.is_relative_to(resources.resolve()):
                return None
            return str(candidate) if candidate.is_file() else None
        except (OSError, RuntimeError) as exc:
            logging.warning(
                "Impossible de résoudre l'icône de %s : %s",
                app_path,
                exc,
            )
            return None

    def _feed_url(self, value: Any) -> str | None:
        """Valide la syntaxe HTTP(S), sans contacter le serveur."""
        url = self._text(value)
        if not url or any(character.isspace() for character in url):
            return None

        try:
            parsed = urlsplit(url)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
            ):
                return None
            _ = parsed.port
        except ValueError:
            return None

        return url

    def _read_app(self, app_path: Path) -> dict[str, Any]:
        """Lit les métadonnées d'un bundle d'application."""
        info_path = app_path / "Contents" / "Info.plist"
        with info_path.open("rb") as handle:
            info = plistlib.load(handle)

        if not isinstance(info, dict):
            raise ValueError("Info.plist doit contenir un dictionnaire")

        name = self._text(info.get("CFBundleName")) or app_path.stem
        bundle_id = self._text(info.get("CFBundleIdentifier"))
        icon = self._text(info.get("CFBundleIconFile"))
        feed_url = self._feed_url(info.get("SUFeedURL"))

        app = {
            "name": name,
            "display_name": (
                self._text(info.get("CFBundleDisplayName")) or name
            ),
            "bundle_id": bundle_id or None,
            "version": (
                self._text(info.get("CFBundleShortVersionString"))
                or "Unknown"
            ),
            "build_version": (
                self._text(info.get("CFBundleVersion")) or None
            ),
            "sparkle_feed_url": feed_url,
            "source_hint": "sparkle" if feed_url else "unknown",
            "icon": icon,
            "icon_path": self._resolve_icon_path(str(app_path), icon),
            "path": str(app_path),
            "latest_version": None,
            "update_url": None,
        }

        app["installation_id"] = installation_id(app)

        # Champ historique conservé pour les consommateurs existants.
        app["app_id"] = (
            f"bundle:{bundle_id}"
            if bundle_id
            else app["installation_id"]
        )
        return app

    def scan_apps(self) -> dict[str, Any]:
        """Retourne une entrée par chemin d'installation."""
        logging.info("Scan des applications : %s", self.applications_dir)

        try:
            entries = sorted(
                self.applications_dir.iterdir(),
                key=lambda path: path.name.casefold(),
            )
        except OSError as exc:
            logging.error("Dossier inaccessible : %s", exc)
            return {}

        apps: dict[str, Any] = {}

        for app_path in entries:
            # Entrées cachées (« .X.app.mtu-new-* » / « .mtu-old-* » d'un
            # échange en cours, « .X.app » résiduel) : jamais des apps.
            if app_path.name.startswith("."):
                continue
            if app_path.suffix != ".app" or not app_path.is_dir():
                continue

            try:
                app = self._read_app(app_path)
            except (
                OSError,
                ValueError,
                plistlib.InvalidFileException,
            ) as exc:
                logging.warning(
                    "Métadonnées illisibles : %s (%s)",
                    app_path,
                    exc,
                )
                continue

            apps[app["installation_id"]] = app

        logging.info(
            "Inventaire terminé : %d installation(s)",
            len(apps),
        )
        return apps


def read_app(path: str | Path) -> dict[str, Any]:
    """Relit un bundle isolé (public) et retourne sa ligne d'inventaire.

    Lève OSError, ValueError ou plistlib.InvalidFileException si le bundle
    est illisible.
    """
    app_path = Path(path).absolute()
    return AppScanner(None, app_path.parent)._read_app(app_path)
