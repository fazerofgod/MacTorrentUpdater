"""Registre des sources de recherche : intégrées et personnalisées."""

import copy
import logging
from urllib.parse import urlsplit

from app.core.providers import DEFAULT_PROVIDERS
from app.core.providers.base import STRUCTURE_KEYS
from app.core.providers.custom import (
    MAX_LABEL_LENGTH,
    CustomSiteProvider,
    _check_xpath,
    validate_search_url,
)
from app.core.providers.torznab import (
    CATEGORIES_RE,
    MAC_CATEGORIES,
    check_api_key,
    check_endpoint,
)

# Liste d'origine, jamais mutée : les providers sont construits une fois.
BUILTIN_SOURCES = list(DEFAULT_PROVIDERS)

OVERRIDE_KEYS = (
    "label", "search_url", *STRUCTURE_KEYS, "result_xpath", "base_url", "api_key",
    "categories",
)
XPATH_LABELS = {
    "item_xpath": "du bloc de résultat",
    "name_xpath": "du nom",
    "version_xpath": "de la version",
    "link_xpath": "du lien",
    "result_xpath": "des résultats",
}


def builtin_names() -> list[str]:
    return [provider.name for provider in BUILTIN_SOURCES]


def builtin_provider(name: str):
    """Instance partagée (lecture seule !) de la source intégrée, ou None."""
    return next((p for p in BUILTIN_SOURCES if p.name == name), None)


def _disabled(sources_config: dict) -> set[str]:
    return set((sources_config or {}).get("disabled_sources") or [])


def _hidden(sources_config: dict) -> set[str]:
    return set((sources_config or {}).get("hidden_builtin_sources") or [])


def _defaults(provider) -> dict:
    """Valeurs par défaut des champs surchargeables d'une source intégrée."""
    structure = provider.default_structure
    return {
        "label": provider.label,
        "search_url": provider.search_template,
        "result_xpath": provider.search_xpath,
        "is_torrent": provider.is_torrent,
        # Sources à configurer (Torznab) : vides par défaut.
        "base_url": "",
        "api_key": "",
        "categories": MAC_CATEGORIES,
        **{key: structure.get(key, "") for key in STRUCTURE_KEYS},
    }


def _check_override_field(key: str, value: str) -> None:
    if key == "label":
        if len(value) > MAX_LABEL_LENGTH:
            raise ValueError(
                f"Le nom de la source est trop long ({MAX_LABEL_LENGTH} "
                "caractères maximum)."
            )
    elif key == "search_url":
        validate_search_url(value)
    elif key == "base_url":
        check_endpoint(value)
    elif key == "api_key":
        check_api_key(value)
    elif key == "categories":
        if not CATEGORIES_RE.fullmatch(value):
            raise ValueError(
                "Catégories invalides : numéros séparés par des virgules "
                "(ex. 4030)."
            )
    else:
        _check_xpath(
            value,
            XPATH_LABELS[key],
            must_list=key in ("item_xpath", "result_xpath"),
            relative=key in ("name_xpath", "version_xpath", "link_xpath"),
        )


def normalize_builtin_override(
    name: str, config: dict, *, strict: bool = True
) -> dict:
    """Surcharge normalisée d'une source intégrée : seules les différences.

    Ne garde que les champs modifiables de la source (editable_fields, plus
    result_xpath pour les sources HTML). Un champ vide ou égal à la valeur
    par défaut n'est pas conservé. strict=True lève ValueError (message
    FR) à la première valeur invalide ; strict=False l'ignore (lecture de
    réglages édités à la main).
    """
    provider = builtin_provider(name)
    if provider is None:
        raise ValueError(f"Source intégrée inconnue : {name}")
    if not isinstance(config, dict):
        if strict:
            raise ValueError("Configuration de source invalide.")
        return {}

    allowed = set(provider.editable_fields)
    if "item_xpath" in allowed:
        allowed.add("result_xpath")
    defaults = _defaults(provider)

    result = {}
    flag = config.get("is_torrent")
    if (
        "is_torrent" in allowed
        and isinstance(flag, bool)
        and flag != defaults["is_torrent"]
    ):
        result["is_torrent"] = flag
    for key in OVERRIDE_KEYS:
        if key not in allowed:
            continue
        value = config.get(key)
        if not isinstance(value, str):
            value = ""
        if key == "label":
            value = " ".join(value.split())
        elif key == "categories":
            value = "".join(value.split())  # espaces tolérés, retirés
        else:
            value = value.strip()
        if not value or value == defaults[key]:
            continue
        try:
            _check_override_field(key, value)
        except ValueError:
            if strict:
                raise
            continue
        result[key] = value

    has_detail = any(key in result for key in STRUCTURE_KEYS)
    if has_detail and not (
        result.get("item_xpath") or defaults["item_xpath"]
    ):
        if strict:
            raise ValueError(
                "Le XPath du bloc de résultat est obligatoire dès qu'un "
                "XPath de nom, de version ou de lien est renseigné."
            )
        for key in STRUCTURE_KEYS:
            result.pop(key, None)
    return result


def _with_override(provider, override: dict | None):
    """Le provider partagé tel quel, ou une copie surchargée (jamais mutée)."""
    if not override:
        return provider
    clone = copy.copy(provider)
    clone.apply_override(override)
    return clone


def _builtin_instances(overrides: dict) -> dict:
    """Instances à utiliser par source intégrée (partage homebrew→github)."""
    chosen = {
        p.name: _with_override(p, overrides.get(p.name))
        for p in BUILTIN_SOURCES
    }
    homebrew, github = chosen.get("homebrew"), chosen.get("github")
    if (
        homebrew is not None
        and github is not None
        and getattr(github, "_homebrew", None) is not homebrew
    ):
        chosen["github"] = github.with_homebrew(homebrew)
    return chosen


def _overrides(sources_config: dict) -> dict:
    raw = (sources_config or {}).get("builtin_overrides")
    if not isinstance(raw, dict):
        return {}
    overrides = {}
    for name, entry in raw.items():
        if builtin_provider(name) is None:
            continue
        cleaned = normalize_builtin_override(name, entry, strict=False)
        if cleaned:
            overrides[name] = cleaned
    return overrides


def build_providers(sources_config: dict) -> list:
    """Intégrées actives (ordre d'origine) puis sources perso valides.

    Les intégrées surchargées sont des copies : DEFAULT_PROVIDERS et
    BUILTIN_SOURCES ne sont jamais modifiés. Les intégrées désactivées ou
    supprimées (cachées) sont omises.
    """
    off = _disabled(sources_config) | _hidden(sources_config)
    instances = _builtin_instances(_overrides(sources_config))
    # Une intégrée à configurer (Torznab) et non configurée est omise :
    # aucun appel réseau ni ligne d'erreur en mode Updates.
    providers = [
        instances[p.name]
        for p in BUILTIN_SOURCES
        if p.name not in off
        and getattr(instances[p.name], "is_configured", True)
    ]
    taken = set(builtin_names())

    for entry in (sources_config or {}).get("custom_sources") or []:
        try:
            provider = CustomSiteProvider(entry)
        except ValueError as exc:
            logging.warning("[SOURCES] Source personnalisée ignorée : %s", exc)
            continue
        if provider.name in taken:
            logging.warning(
                "[SOURCES] Source personnalisée en double ignorée : %s",
                provider.name,
            )
            continue
        taken.add(provider.name)
        if provider.name not in off:
            providers.append(provider)

    return providers


def _host_of(url: str) -> str:
    return urlsplit(url.replace("{query}", "x")).hostname or ""


def describe_sources(sources_config: dict) -> list[dict]:
    """Description pour l'UI : une ligne par source, y compris désactivées.

    Clés : name, label, builtin, enabled, hidden, search_url (effective,
    None si la source n'a pas de page de recherche modifiable), host (pour
    le favicon), editable_fields (liste triée), overridden (bool) et config
    (valeurs effectives pour pré-remplir le formulaire : label, search_url,
    item_xpath, name_xpath, version_xpath, link_xpath, result_xpath,
    is_torrent) ; is_torrent (bool) est aussi exposé au niveau de la ligne.
    « configured » (bool) est faux pour une intégrée à configurer (Torznab)
    qui ne l'est pas. Pour une source à clé d'API, config ajoute base_url,
    has_api_key (bool) et api_key, toujours vide : la clé n'est jamais
    exposée (la description peut être journalisée).
    """
    disabled = _disabled(sources_config)
    hidden = _hidden(sources_config)
    overrides = _overrides(sources_config)
    instances = _builtin_instances(overrides)

    rows = []
    for p in BUILTIN_SOURCES:
        effective = instances[p.name]
        has_url = "search_url" in p.editable_fields
        config = {
            "label": effective.label,
            "search_url": effective.search_template if has_url else "",
            "result_xpath": effective.search_xpath,
            "is_torrent": effective.is_torrent,
            **{
                key: effective.structure.get(key, "")
                for key in STRUCTURE_KEYS
            },
        }
        if "base_url" in p.editable_fields:
            config["base_url"] = effective.base_url
        if "api_key" in p.editable_fields:
            # Jamais la clé elle-même : cette description peut être journalisée.
            config["api_key"] = ""
            config["has_api_key"] = bool(effective.api_key)
        if "categories" in p.editable_fields:
            config["categories"] = effective.categories
        rows.append({
            "name": p.name,
            "label": effective.label,
            "builtin": True,
            "is_torrent": effective.is_torrent,
            "enabled": p.name not in disabled and p.name not in hidden,
            "hidden": p.name in hidden,
            "configured": bool(getattr(effective, "is_configured", True)),
            "search_url": effective.search_template if has_url else None,
            "host": _host_of(effective.base_url),
            "editable_fields": sorted(p.editable_fields),
            "overridden": p.name in overrides,
            "config": config,
        })
    taken = set(builtin_names())

    for entry in (sources_config or {}).get("custom_sources") or []:
        try:
            provider = CustomSiteProvider(entry)
        except ValueError:
            continue
        if provider.name in taken:
            continue
        taken.add(provider.name)
        rows.append({
            "name": provider.name,
            "label": provider.label,
            "builtin": False,
            "is_torrent": provider.is_torrent,
            "enabled": True,
            "hidden": False,
            "search_url": provider.config["search_url"],
            "host": _host_of(provider.base_url),
            "editable_fields": sorted(provider.editable_fields),
            "overridden": False,
            "config": {
                **{key: "" for key in STRUCTURE_KEYS},
                **provider.config,
            },
        })
    return rows
