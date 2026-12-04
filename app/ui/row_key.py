"""Clés de ligne de l'interface (inventaire `path:...`, recherche `search:...`)."""

from __future__ import annotations

import hashlib
import re
from typing import Any, Optional
from urllib.parse import urlsplit

from app.core.installation_identity import installation_id

SEARCH_PREFIX = "search:"


def row_key(row: dict[str, Any]) -> Optional[str]:
    """Clé d'une ligne : champ `installation_id` d'abord, sinon dérivée du
    chemin ; `None` si aucune clé n'est exploitable (jamais d'exception)."""
    key = row.get("installation_id")
    if isinstance(key, str) and key:
        return key
    try:
        return installation_id(row)
    except ValueError:
        return None


def _normalise(value: str) -> str:
    text = str(value or "").strip()
    parts = urlsplit(text)
    if parts.scheme and parts.netloc:
        path = parts.path.rstrip("/")
        query = f"?{parts.query}" if parts.query else ""
        return f"{parts.netloc.lower()}{path}{query}"
    return re.sub(r"\s+", " ", text).casefold()


def search_row_key(provider: str, url_or_title: str) -> str:
    """`search:<provider>:<sha1 hex[:16]>` d'une URL (ou titre) normalisé(e).

    La normalisation ignore schéma, casse de l'hôte, fragment et `/` final
    d'une URL ; pour un titre : espaces réduits et casse ignorée.
    """
    digest = hashlib.sha1(
        _normalise(url_or_title).encode("utf-8")
    ).hexdigest()[:16]
    return f"{SEARCH_PREFIX}{provider}:{digest}"


def is_search_key(key: Any) -> bool:
    return isinstance(key, str) and key.startswith(SEARCH_PREFIX)
