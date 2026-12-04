"""Analyse d'une saisie multi-termes (mode Search)."""

import re
import unicodedata

# Nombre maximal de termes conservés (les suivants sont ignorés).
MAX_TERMS = 50

# Séparateurs : virgule et sauts de ligne uniquement (« ; » n'en est pas un).
_SPLIT = re.compile(r"[,\r\n]+")


def _key(term: str) -> str:
    """Clé de dédoublonnage : insensible à la casse, aux accents, aux espaces."""
    text = unicodedata.normalize("NFKD", term)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(text.casefold().split())


def _unique_terms(text: str) -> list[str]:
    """Tous les termes distincts de la saisie, sans plafond."""
    terms: list[str] = []
    seen: set[str] = set()
    for part in _SPLIT.split(text or ""):
        term = part.strip()
        if not term:
            continue
        key = _key(term)
        if key in seen:
            continue
        seen.add(key)
        terms.append(term)
    return terms


def parse_terms(text: str) -> list[str]:
    """Termes d'une saisie : séparés par virgule ou retour à la ligne.

    Espaces de bord retirés, termes vides supprimés, doublons (casse et
    accents ignorés) écartés en gardant la première occurrence et son
    orthographe d'origine. Au plus MAX_TERMS termes.
    """
    return _unique_terms(text)[:MAX_TERMS]


def dropped_terms_count(text: str) -> int:
    """Nombre de termes distincts ignorés au-delà de MAX_TERMS."""
    return max(0, len(_unique_terms(text)) - MAX_TERMS)
