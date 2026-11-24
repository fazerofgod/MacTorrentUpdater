"""Détection Sparkle en lecture seule, avec mutualisation optionnelle."""

import platform
import re
from typing import Any
from urllib.parse import urlsplit

import requests
from lxml import etree

from app.core.http_utils import bounded_get

SPARKLE_NS = "http://www.andymatuschak.org/xml-namespaces/sparkle"
MAX_FEED_BYTES = 2 * 1024 * 1024


def numeric_version(value: str) -> tuple[int, ...]:
    """Normalise une version strictement numérique."""
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]+(?:\.[0-9]+)*", value
    ):
        raise ValueError("Version non numérique ou absente")

    parts = [int(part) for part in value.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _field(item: Any, enclosure: Any, name: str) -> str:
    """Lit une propriété Sparkle sur l'item, puis l'enclosure."""
    key = f"{{{SPARKLE_NS}}}{name}"
    text = item.findtext(key)
    if text is not None:
        return text.strip()
    if enclosure is not None:
        return (enclosure.get(key) or "").strip()
    return ""


def _https_url(value: str) -> str:
    """Valide une URL HTTPS sans identifiants intégrés."""
    if (
        not isinstance(value, str)
        or not value
        or any(character.isspace() for character in value)
    ):
        raise ValueError("URL absente ou invalide")

    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("URL HTTPS sans identifiants requise")

    _ = parsed.port
    return value


def _release(item: Any, system: str, architecture: str) -> dict | None:
    """Lit une publication stable compatible dans le périmètre supporté."""
    enclosure = item.find("enclosure")

    if _field(item, enclosure, "channel"):
        return None

    if enclosure is not None:
        os_name = enclosure.get(f"{{{SPARKLE_NS}}}os", "macos")
        if os_name not in {"macos", "osx"}:
            raise ValueError("Plateforme d'enclosure non prise en charge")

    build = _field(item, enclosure, "version")
    build_key = numeric_version(build)
    system_key = numeric_version(system)

    minimum = _field(item, enclosure, "minimumSystemVersion")
    maximum = _field(item, enclosure, "maximumSystemVersion")
    hardware = _field(item, enclosure, "hardwareRequirements")

    if minimum and system_key < numeric_version(minimum):
        return None
    if maximum and system_key > numeric_version(maximum):
        return None

    if hardware:
        if hardware != "arm64":
            raise ValueError("Contrainte matérielle non prise en charge")
        if architecture == "x86_64":
            return None
        if architecture != "arm64":
            raise ValueError("Architecture matérielle indéterminée")

    return {
        "latest_version": (
            _field(item, enclosure, "shortVersionString") or None
        ),
        "latest_build": build,
        "build_key": build_key,
    }


def inspect_appcast(
    content: bytes,
    app: dict,
    *,
    system_version: str,
    architecture: str,
) -> dict:
    """Analyse un flux sans réseau ni modification de l'application."""
    result = {
        "source": "sparkle",
        "status": "unknown",
        "latest_version": None,
        "latest_build": None,
        "reason": "",
    }

    try:
        if len(content) > MAX_FEED_BYTES:
            raise ValueError("Flux trop volumineux")

        parser = etree.XMLParser(
            resolve_entities=False,
            load_dtd=False,
            no_network=True,
            recover=False,
            huge_tree=False,
        )
        root = etree.fromstring(content, parser=parser)
        if root.getroottree().docinfo.doctype:
            raise ValueError("DTD interdite")
        if root.tag != "rss":
            raise ValueError("Racine RSS attendue")

        items = root.findall("./channel/item")
        if not items:
            raise ValueError("Aucune publication dans le flux")

        releases = []
        for item in items:
            release = _release(item, system_version, architecture)
            if release is not None:
                releases.append(release)

        if not releases:
            result["reason"] = (
                "Aucune publication stable compatible "
                "dans le périmètre supporté"
            )
            return result

        latest = max(releases, key=lambda release: release["build_key"])
        result["latest_version"] = latest["latest_version"]
        result["latest_build"] = latest["latest_build"]

        installed = numeric_version(app.get("build_version") or "")
        remote = latest["build_key"]
        if remote > installed:
            result["status"] = "available"
        elif remote == installed:
            result["status"] = "current"
        else:
            result["status"] = "ahead"

    except (ValueError, etree.XMLSyntaxError) as exc:
        result["reason"] = str(exc)

    return result


def _download_feed(url: str) -> bytes:
    """Charge un flux HTTPS limité en taille et en redirections."""
    with requests.Session() as session:
        session.trust_env = False
        session.headers["User-Agent"] = "MacTorrentUpdaterBeta6"
        content, _ = bounded_get(
            session,
            url,
            _https_url,
            max_bytes=MAX_FEED_BYTES,
            deadline=30,
            too_slow="Durée de consultation dépassée",
            too_large="Flux trop volumineux",
        )
    return content


def check_sparkle(app: dict, *, feed_cache: dict | None = None) -> dict:
    """Vérifie une installation ; partage seulement les octets du flux.

    feed_cache doit être limité à un lot et utilisé séquentiellement.
    Aucun verdict n'est mémorisé pour une autre installation.
    """
    feed_url = app.get("sparkle_feed_url")
    if not feed_url:
        return {
            "source": "sparkle",
            "status": "unknown",
            "latest_version": None,
            "latest_build": None,
            "reason": "Aucun flux déclaré",
        }

    try:
        _https_url(feed_url)
    except ValueError:
        return {
            "source": "sparkle",
            "status": "error",
            "latest_version": None,
            "latest_build": None,
            "reason": "Adresse du flux invalide ou non HTTPS",
        }

    cache = feed_cache if feed_cache is not None else {}

    if feed_url not in cache:
        try:
            cache[feed_url] = {"content": _download_feed(feed_url)}
        except (ValueError, requests.RequestException) as exc:
            cache[feed_url] = {"error": type(exc).__name__}

    entry = cache[feed_url]
    if "error" in entry:
        return {
            "source": "sparkle",
            "status": "error",
            "latest_version": None,
            "latest_build": None,
            "reason": f"Consultation impossible ({entry['error']})",
        }

    return inspect_appcast(
        entry["content"],
        app,
        system_version=platform.mac_ver()[0],
        architecture=platform.machine(),
    )
