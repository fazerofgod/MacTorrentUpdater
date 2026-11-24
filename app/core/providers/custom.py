"""Source de recherche personnalisée : un site WordPress-like configurable.

Même principe conservateur que les providers intégrés : seul un titre de
résultat strictement reconnu est retenu, aucun résultat vaut mieux qu'un
mauvais rapprochement.
"""

import ipaddress
import logging
import re
import unicodedata
from urllib.parse import quote_plus, urlsplit

import requests
from lxml import etree

from app.core.providers.base import BaseProvider
from app.core.providers.custom_structure import (
    BLOCK_REASON,
    BLOCK_STATUS_CODES,
    STRUCTURE_KEYS,
    check_xpath,
    detect_block,
    detect_structures,
    diagnose_items,
    extract_blocks,
    first_result,
    select_first,
)
from app.core.query_template import PLACEHOLDER

DEFAULT_RESULT_XPATH = (
    "//article//h2//a[@href]"
    " | //h2[contains(@class, 'entry-title')]/a[@href]"
    " | //h3[contains(@class, 'entry-title')]/a[@href]"
    " | //h2/a[@href]"
)
MAX_LABEL_LENGTH = 40
XPATH_NODES_MESSAGE = "Le XPath doit sélectionner des liens (éléments <a>)"
STRUCTURE_LABELS = {
    "item_xpath": "du bloc de résultat",
    "name_xpath": "du nom",
    "version_xpath": "de la version",
    "link_xpath": "du lien",
}


def slugify(label: str) -> str:
    """Dérive un identifiant [a-z0-9-] d'un libellé."""
    text = unicodedata.normalize("NFKD", label)
    text = text.encode("ascii", "ignore").decode("ascii").casefold()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


def validate_search_url(search_url: str) -> None:
    """Valide un gabarit d'URL de recherche ou lève ValueError (message FR)."""
    if not search_url:
        raise ValueError("L'URL de recherche est obligatoire.")
    if any(character.isspace() for character in search_url):
        raise ValueError("L'URL de recherche ne doit pas contenir d'espace.")
    if search_url.count(PLACEHOLDER) != 1:
        raise ValueError(
            "L'URL de recherche doit contenir exactement une fois {query}."
        )

    try:
        parsed = urlsplit(search_url.replace(PLACEHOLDER, "x"))
        port = parsed.port
    except ValueError:
        raise ValueError("L'URL de recherche est invalide.") from None

    if parsed.scheme != "https":
        raise ValueError("L'URL de recherche doit utiliser HTTPS.")
    if not parsed.hostname:
        raise ValueError("L'URL de recherche ne contient pas de site.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(
            "L'URL de recherche ne doit pas contenir d'identifiants."
        )
    if port not in {None, 443}:
        raise ValueError("Seul le port HTTPS standard est accepté.")
    host = parsed.hostname.rstrip(".").lower()
    is_ip = True
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        is_ip = False
    if host == "localhost" or host.endswith(".localhost") or is_ip:
        raise ValueError(
            "L'adresse du site ne peut pas être localhost ni une adresse IP."
        )
    if PLACEHOLDER in parsed_netloc(search_url):
        raise ValueError("{query} ne peut pas se trouver dans le nom du site.")


def validate_source_config(config: dict, *, reserved_names=()) -> dict:
    """Normalise une configuration de source ou lève ValueError (message FR)."""
    if not isinstance(config, dict):
        raise ValueError("Configuration de source invalide.")

    label = " ".join(str(config.get("label") or "").split())
    if not label:
        raise ValueError("Le nom de la source est obligatoire.")
    if len(label) > MAX_LABEL_LENGTH:
        raise ValueError(
            f"Le nom de la source est trop long ({MAX_LABEL_LENGTH} "
            "caractères maximum)."
        )

    name = str(config.get("name") or "").strip() or slugify(label)
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise ValueError(
            "L'identifiant de la source est invalide : utilise des "
            "lettres, chiffres et tirets."
        )
    if name in set(reserved_names):
        raise ValueError(f"Une source nommée « {name} » existe déjà.")

    search_url = str(config.get("search_url") or "").strip()
    validate_search_url(search_url)

    xpath = str(config.get("result_xpath") or "").strip()
    if xpath:
        _check_xpath(xpath, "des résultats", must_list=True)
    else:
        xpath = DEFAULT_RESULT_XPATH

    result = {
        "name": name,
        "label": label,
        "search_url": search_url,
        "result_xpath": xpath,
        "is_torrent": config.get("is_torrent") is True,
    }

    for key in STRUCTURE_KEYS:
        value = str(config.get(key) or "").strip()
        if not value:
            continue
        relative = key != "item_xpath"
        _check_xpath(
            value,
            STRUCTURE_LABELS[key],
            must_list=key == "item_xpath",
            relative=relative,
        )
        result[key] = value

    if (
        any(key in result for key in STRUCTURE_KEYS)
        and "item_xpath" not in result
    ):
        raise ValueError(
            "Le XPath du bloc de résultat est obligatoire dès qu'un XPath "
            "de nom, de version ou de lien est renseigné."
        )
    return result


def _check_xpath(
    xpath: str, label: str, *, must_list: bool = False, relative: bool = False
) -> None:
    """Valide un XPath (compilation, évaluation à vide) ou lève ValueError."""
    problem = check_xpath(xpath, relative)
    if problem is not None:
        raise ValueError(f"{problem} (XPath {label}).")
    if must_list and not isinstance(
        etree.XPath(xpath)(etree.HTML("<html/>")), list
    ):
        raise ValueError(
            XPATH_NODES_MESSAGE
            if label == "des résultats"
            else f"Le XPath {label} doit sélectionner des éléments."
        )


def parsed_netloc(url: str) -> str:
    """Partie hôte d'une URL, lue sans interpréter le gabarit."""
    rest = url.split("://", 1)[-1]
    return re.split(r"[/?#]", rest, maxsplit=1)[0]


class CustomSiteProvider(BaseProvider):
    """Recherche sur un site ajouté par l'utilisateur."""

    custom = True

    def __init__(self, config: dict) -> None:
        normalized = validate_source_config(config)
        parsed = urlsplit(normalized["search_url"].replace(PLACEHOLDER, "x"))
        super().__init__(f"{parsed.scheme}://{parsed.netloc}")
        self.name = normalized["name"]
        self.label = normalized["label"]
        self.is_torrent = normalized["is_torrent"]
        self.config = normalized
        self._template = normalized["search_url"]
        self.result_xpath = normalized["result_xpath"]
        self.structure = {
            key: normalized[key]
            for key in STRUCTURE_KEYS
            if key in normalized
        }

    def search_url(self, query: str) -> str:
        return self._template.replace(PLACEHOLDER, quote_plus(query))

    def _fetch(self, url: str) -> tuple[bytes, str, str | None]:
        """Page, URL finale et raison de blocage anti-robot éventuelle."""
        try:
            content, final_url = self._get_page_final(url)
        except requests.HTTPError as exc:
            status = getattr(exc.response, "status_code", None)
            if status in BLOCK_STATUS_CODES:
                return b"", url, BLOCK_REASON
            raise
        return content, final_url, detect_block(content, final_url, url)

    def _blocked_result(self, reason: str) -> dict:
        result = self._empty_result("error", "blocked")
        result["reason"] = reason
        return result

    def effective_structure(self) -> dict:
        """Structure configurée, sinon le result_xpath historique comme bloc.

        Un bloc legacy est un lien : nom = son texte, lien = son href.
        """
        return self.structure or {"item_xpath": self.result_xpath}

    def search(self, app_name: str) -> dict:
        query = " ".join((app_name or "").split())
        if not query:
            return self._empty_result()

        logging.info("[%s] Recherche : %s", self.name, query)
        try:
            content, final_url, blocked = self._fetch(self.search_url(query))
            if blocked:
                logging.warning(
                    "[%s] Blocage anti-robot pour %s", self.name, query
                )
                return self._blocked_result(blocked)

            rows = extract_blocks(
                self._parse(content),
                self.effective_structure(),
                final_url,
                self._validate_page_url,
            )
            candidate = select_first(rows, query)
        except (
            requests.RequestException,
            ValueError,
            etree.LxmlError,
        ) as exc:
            logging.warning(
                "[%s] Recherche non exploitable pour %s (%s)",
                self.name,
                query,
                type(exc).__name__,
            )
            return self._empty_result("error", type(exc).__name__)

        if candidate is None:
            logging.info(
                "[%s] Aucun résultat correspondant pour %s", self.name, query
            )
            return self._empty_result()

        return {
            "provider": self.name,
            "latest_version": candidate["version"],
            "update_url": candidate["url"],
            "torrent_url": None,
            "downloads": [],
            "status": "found",
        }


def analyze_source(config: dict, app_name: str) -> dict:
    """Télécharge la page de recherche et propose des structures (réseau).

    config : label et search_url (la structure éventuelle est ignorée).
    Retourne {"blocked": raison|None, "final_url", "structures": [...],
    "first_result": {name, version, url, match}|None}. first_result est le
    premier bloc non vide de la meilleure structure, qu'il corresponde ou
    non strictement à l'application (match). Chaque structure contient
    aussi son propre « first_result ».
    Les erreurs réseau remontent à l'appelant (thread de l'UI).
    """
    base = {
        key: value
        for key, value in config.items()
        if key not in STRUCTURE_KEYS
    }
    provider = CustomSiteProvider(base)
    query = " ".join((app_name or "").split())
    url = provider.search_url(query)

    content, final_url, blocked = provider._fetch(url)
    if blocked:
        return {
            "blocked": blocked,
            "final_url": final_url,
            "structures": [],
            "first_result": None,
        }
    structures = detect_structures(
        content, final_url, query, provider._validate_page_url
    )
    return {
        "blocked": None,
        "final_url": final_url,
        "structures": structures,
        "first_result": structures[0]["first_result"] if structures else None,
    }


def _outcome(status, message, first=None, result=None) -> dict:
    return {
        "status": status,
        "message": message,
        "first_result": first,
        "result": result,
    }


def _describe_first(first: dict) -> str:
    name, version = first["name"], first["version"] or ""
    text = name if not version or name.endswith(version) else f"{name} {version}"
    return f"{text} → {first['url']}"


def _fetch_error_message(exc: Exception) -> str:
    """Message FR pour une erreur de téléchargement de la page."""
    if isinstance(exc, requests.Timeout):
        return "Délai dépassé : le site n'a pas répondu à temps"
    if isinstance(exc, requests.HTTPError):
        code = getattr(exc.response, "status_code", None)
        return f"Erreur HTTP {code}" if code else "Erreur HTTP"
    if isinstance(exc, requests.ConnectionError):
        return "Connexion impossible : site ou réseau inaccessible"
    if isinstance(exc, requests.RequestException):
        return f"Erreur réseau ({type(exc).__name__})"
    text = str(exc)
    if "Durée" in text:
        return "Délai dépassé : la page met trop de temps à se charger"
    return f"Réponse du site non exploitable : {text}"


def _test_source(config: dict, app_name: str) -> dict:
    query = " ".join((app_name or "").split())
    if not query:
        return _outcome("error", "Indique le nom d'une application à tester")
    try:
        provider = CustomSiteProvider(config)
    except ValueError as exc:
        return _outcome("error", str(exc))

    try:
        content, final_url, blocked = provider._fetch(
            provider.search_url(query)
        )
    except (requests.RequestException, ValueError) as exc:
        return _outcome("error", _fetch_error_message(exc))
    if blocked:
        return _outcome("blocked", blocked)

    try:
        tree = provider._parse(content)
    except (etree.LxmlError, ValueError):
        return _outcome("error", "Page illisible : le HTML n'est pas exploitable")

    structure = provider.effective_structure()
    try:
        problem = diagnose_items(tree, structure["item_xpath"])
        if problem is not None:
            status = "not_found" if "aucun élément" in problem else "error"
            return _outcome(status, problem)
        rows = extract_blocks(
            tree, structure, final_url, provider._validate_page_url
        )
    except etree.LxmlError as exc:
        return _outcome("error", f"XPath invalide : {exc}")

    if not rows:
        return _outcome(
            "not_found",
            "Aucun résultat exploitable : les blocs n'ont pas de lien valide "
            "sur ce site ou leur version est illisible",
        )

    first = first_result(rows, query)
    candidate = select_first(rows, query)
    if candidate is None:
        return _outcome(
            "not_found",
            f"1er résultat : {_describe_first(first)} "
            f"(ne correspond pas exactement à « {query} »)",
            first,
        )
    result = {
        "provider": provider.name,
        "latest_version": candidate["version"],
        "update_url": candidate["url"],
        "torrent_url": None,
        "downloads": [],
        "status": "found",
    }
    return _outcome(
        "found", f"1er résultat : {_describe_first(first)}", first, result
    )


def test_source(config: dict, app_name: str) -> dict:
    """Teste une source sur une application (réseau ; thread de l'UI).

    config : label, search_url et XPath éventuels (même format que
    validate_source_config). Ne lève jamais. Retourne
    {"status": "found"|"not_found"|"blocked"|"error",
     "message": str (FR),
     "first_result": {name, version, url, match}|None,
     "result": dict provider (latest_version, update_url, ...)|None}.
    """
    try:
        return _test_source(config, app_name)
    except Exception:  # dernier recours : l'UI ne doit jamais planter
        logging.exception("[SOURCES] Test de source inattendu")
        return _outcome("error", "Erreur inattendue pendant le test")


test_source.__test__ = False  # pas un test pytest malgré le nom
