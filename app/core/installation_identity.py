"""Identité des installations et indexation compatible du cache."""

from copy import deepcopy
import logging
from pathlib import Path
from typing import Any


def installation_id(app: dict[str, Any]) -> str:
    """Identifie une installation par son chemin absolu.

    Ne normalise ni la casse, ni le nom de l'application.
    Ne résout pas les liens symboliques.
    """
    raw_path = app.get("path")
    if not isinstance(raw_path, str) or not raw_path:
        raise ValueError("Chemin d'installation absent ou invalide")

    path = Path(raw_path)
    if not path.is_absolute():
        raise ValueError("Le chemin d'installation doit être absolu")

    return f"path:{path}"


def index_cache(payload: dict[str, Any]) -> dict[str, Any]:
    """Réindexe les entrées possédant un chemin, sans modifier l'original.

    Une entrée déjà rangée sous sa clé canonique est prioritaire.
    Les entrées sans chemin sont préservées sous leur ancienne clé.
    Aucun rapprochement par nom ou bundle_id n'est effectué.
    """
    indexed: dict[str, Any] = {}
    canonical: dict[str, Any] = {}

    for old_key, value in payload.items():
        if not isinstance(value, dict):
            indexed[old_key] = deepcopy(value)
            continue

        try:
            key = installation_id(value)
        except ValueError:
            indexed[old_key] = deepcopy(value)
            continue

        row = deepcopy(value)
        row["installation_id"] = key

        if old_key == key:
            canonical[key] = row
        elif key not in indexed:
            indexed[key] = row
        else:
            logging.warning(
                "Plusieurs anciennes entrées pour une même installation ; "
                "première entrée conservée : %s",
                key,
            )

    indexed.update(canonical)
    return indexed
