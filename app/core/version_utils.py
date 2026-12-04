"""Normalisation historique et calcul partagé des états de version."""

from copy import deepcopy
from functools import lru_cache
import re

from app.core.sparkle import numeric_version

_TRAILING_VERSION = re.compile(r"[\s_\-]?\d+(\.\d+)*$")
_WHITESPACE = re.compile(r"\s+")


@lru_cache(maxsize=2048)
def normalize_app_name(app_name: str) -> str:
    """Conserve la normalisation historique des exclusions."""
    if not app_name:
        return ""

    name = _TRAILING_VERSION.sub("", app_name.strip())
    return _WHITESPACE.sub(" ", name).strip()


def extract_version_from_title(title: str) -> str | None:
    """Extrait une version à points depuis un titre."""
    match = re.search(r"\d+(?:\.\d+)+", title)
    return match.group(0) if match else None


def is_newer(latest: str, current: str) -> bool:
    """Comparaison historique, conservée pour compatibilité."""
    def parse(value):
        return [int(part) for part in re.findall(r"\d+", value)]

    try:
        return parse(latest) > parse(current)
    except (TypeError, ValueError):
        return False


def _strictly_newer(latest, installed) -> bool:
    """Refuse de comparer des versions ambiguës ou non numériques."""
    try:
        return numeric_version(latest) > numeric_version(installed)
    except (TypeError, ValueError):
        return False


def is_strictly_newer(latest, installed) -> bool:
    """Vrai si `latest` est strictement supérieure à `installed`.

    Les versions ambiguës ou non numériques ne sont jamais considérées
    comme plus récentes.
    """
    return _strictly_newer(latest, installed)


def evaluate_version_state(row: dict) -> dict:
    """Calcule un état sans modifier la ligne fournie.

    current : résultat officiel cohérent, sans contradiction détectée.
    available : mise à jour officielle détectée.
    conflict : résultat officiel à jour/ahead contredit par un autre numéro.
    unconfirmed : version supérieure annoncée uniquement par un provider.
    stale : résultat officiel associé à une autre version locale.
    unknown/error/ahead : aucun check vert.

    Un résultat de provider n'est jamais promu en version officielle.
    """
    original = row.get("official_update")
    official = deepcopy(original) if isinstance(original, dict) else {}
    installed = row.get("version")
    providers = row.get("by_provider")
    providers = providers if isinstance(providers, dict) else {}

    newer_providers = []
    for name, result in providers.items():
        if (
            isinstance(result, dict)
            and _strictly_newer(result.get("latest_version"), installed)
        ):
            newer_providers.append(str(name))

    stale = bool(official) and (
        official.get("installed_version") != installed
        or official.get("installed_build") != row.get("build_version")
    )
    if stale:
        official["status"] = "unknown"
        official["reason"] = (
            "Version locale différente : revérification nécessaire"
        )

    status = official.get("status", "unknown")
    if status not in {
        "current", "available", "ahead", "unknown", "error"
    }:
        status = "unknown"

    # Un état current exige au moins une identité de version locale.
    if status == "current" and not (
        installed and str(installed).lower() != "unknown"
        or row.get("build_version")
    ):
        status = "unknown"

    official_number_conflict = (
        status in {"current", "ahead"}
        and _strictly_newer(official.get("latest_version"), installed)
    )

    if status in {"current", "ahead"} and (
        newer_providers or official_number_conflict
    ):
        state = "conflict"
    elif stale:
        state = "stale"
    elif status == "available":
        state = "available"
    elif newer_providers:
        state = "unconfirmed"
    else:
        state = status

    reason = str(official.get("reason") or "")
    if state == "conflict":
        sources = ", ".join(newer_providers) or "la version du flux"
        reason = (
            "Informations contradictoires : "
            f"{sources} annonce une version supérieure. "
            "Aucun statut À jour n'est confirmé."
        )

    return {
        "status": state,
        "official": official,
        "reason": reason,
        "has_official_update": status == "available",
        "has_provider_update": bool(newer_providers),
        "has_update": status == "available" or bool(newer_providers),
        "is_current": state == "current",
        "newer_providers": newer_providers,
    }
