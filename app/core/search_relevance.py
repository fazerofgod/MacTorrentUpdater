"""Pertinence des résultats de la recherche libre (mode Search).

Les sites interrogés renvoient parfois des résultats sans rapport avec la
requête (recherche floue ou sur le contenu de la page). Un résultat n'est
conservé que si CHAQUE mot de la requête est le début d'un mot de son titre :
« mole » correspond à « Mole 1.22.0 for Mac » mais ni à « SnapGene 8.2.3 »
ni à « CrystalMaker X ».
"""

import re
import unicodedata

# « v1.22 » et « 1.22 » se valent : le « v » collé à un chiffre est ignoré.
_VERSION_PREFIX = re.compile(r"(?<![a-z0-9])v(?=\d)")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def clean_query(text) -> str:
    """Saisie nettoyée : espaces de bord retirés, espaces internes réduits.
    Une saisie est UNE requête (la virgule n'est pas un séparateur)."""
    return " ".join(str(text or "").split())


def normalize(text) -> str:
    """Minuscules, sans accents, ponctuation remplacée par des espaces."""
    decomposed = unicodedata.normalize("NFKD", str(text or "")).casefold()
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    plain = _NON_ALNUM.sub(" ", plain)
    return " ".join(_VERSION_PREFIX.sub("", plain).split())


def query_tokens(query) -> list[str]:
    """Mots significatifs de la requête.

    Les mots d'un seul caractère (« 0 » d'une version, « x ») sont ignorés
    tant qu'il reste d'autres mots ; une requête qui n'en compte que de
    tels mots les garde.
    """
    tokens = normalize(query).split()
    long_tokens = [token for token in tokens if len(token) > 1]
    return long_tokens or tokens


def title_matches(title, tokens) -> bool:
    """Vrai si chaque mot de `tokens` débute un mot de `title`."""
    words = normalize(title).split()
    return all(
        any(word.startswith(token) for word in words) for token in tokens
    )


def filter_hits(hits, query) -> tuple[list, int]:
    """(résultats pertinents, nombre écartés). Sans mot exploitable dans la
    requête, rien n'est écarté."""
    kept = list(hits or [])
    tokens = query_tokens(query)
    if not tokens:
        return kept, 0
    relevant = [
        hit for hit in kept
        if isinstance(hit, dict)
        and title_matches(hit.get("title") or hit.get("name") or "", tokens)
    ]
    return relevant, len(kept) - len(relevant)
