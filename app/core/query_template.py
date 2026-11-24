"""Aide à la saisie du gabarit d'URL de recherche (marqueur {query})."""

import re
from urllib.parse import quote, quote_plus

PLACEHOLDER = "{query}"


def auto_query(url: str) -> str:
    """Ajoute {query} si l'URL se termine par « = » et n'en contient pas."""
    stripped = url.strip()
    if PLACEHOLDER not in stripped and stripped.endswith("="):
        return stripped + PLACEHOLDER
    return url


def insert_query(url: str, position: int) -> str:
    """Insère {query} à la position donnée (sans doublon)."""
    if PLACEHOLDER in url:
        return url
    position = max(0, min(int(position), len(url)))
    return url[:position] + PLACEHOLDER + url[position:]


def _host_end(url: str) -> int:
    """Indice de fin de la partie hôte (schéma et autorité compris)."""
    scheme_end = url.find("://")
    start = scheme_end + 3 if scheme_end >= 0 else 0
    match = re.search(r"[/?#]", url[start:])
    return start + match.start() if match else len(url)


def replace_sample(url: str, sample: str) -> str | None:
    """Remplace l'application de test par {query} (chemin ou requête).

    Retourne None si rien à remplacer : nom absent, ou présent seulement
    dans l'hôte, ou gabarit déjà renseigné.
    """
    sample = " ".join((sample or "").split())
    if not sample or PLACEHOLDER in url:
        return None

    variants = sorted(
        {sample, quote_plus(sample), quote(sample, safe="")},
        key=len,
        reverse=True,
    )
    pattern = re.compile("|".join(re.escape(v) for v in variants), re.I)
    start = _host_end(url)
    match = pattern.search(url, start)
    if match is None:
        return None
    return url[: match.start()] + PLACEHOLDER + url[match.end():]
