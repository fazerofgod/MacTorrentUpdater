"""Contrat des providers et recherche conservatrice partagée."""

import logging
import re
import threading
import unicodedata
from urllib.parse import quote_plus, urljoin, urlsplit

import requests
from lxml import etree

from app.core.http_utils import BROWSER_HEADERS, bounded_get, parse_html
from app.core.query_template import PLACEHOLDER

MAX_PAGE_BYTES = 3 * 1024 * 1024

TITLE_PATTERN = re.compile(
    r"^(?P<product>.+?)\s+"
    r"(?P<version>[0-9]+(?:\.[0-9]+)+)"
    r"(?P<suffix>.*)$"
)

# Variante tolérant « v » devant la version (sources personnalisées).
TITLE_PATTERN_V = re.compile(
    r"^(?P<product>.+?)\s+[vV]?"
    r"(?P<version>[0-9]+(?:\.[0-9]+)+)"
    r"(?P<suffix>.*)$"
)

ALLOWED_SUFFIXES = {
    "",
    "mac",
    "macos",
    "for mac",
    "for macos",
    "(mac)",
    "(macos)",
}


def product_key(value: str) -> str:
    """Normalise casse et séparateurs, sans retirer chiffres ou éditions."""
    text = unicodedata.normalize("NFKC", value).casefold()
    return "".join(character for character in text if character.isalnum())


def version_key(value: str) -> tuple[int, ...]:
    """Compare uniquement les versions numériques reconnues."""
    parts = [int(part) for part in value.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def match_title(
    title: str, query: str, allow_v_prefix: bool = False
) -> str | None:
    """Retourne une version si le titre correspond au produit recherché.

    Les suffixes non reconnus sont refusés : pas d'assimilation implicite
    d'une beta, d'un build ou d'une édition à une publication stable.
    allow_v_prefix accepte « Produit v1.2.3 » (sources personnalisées).
    """
    pattern = TITLE_PATTERN_V if allow_v_prefix else TITLE_PATTERN
    match = pattern.fullmatch(" ".join(title.split()))
    if match is None:
        return None

    suffix = match["suffix"].strip().casefold()
    if suffix not in ALLOWED_SUFFIXES:
        return None

    product = product_key(match["product"])
    query_key = product_key(query)
    version = match["version"]

    if not query_key:
        return None

    if product == query_key:
        return version

    # Exemple : recherche "Bartender 6", titre "Bartender 6.6.2".
    # Une édition numérique explicite ne doit pas accepter la branche 5.
    edition = re.fullmatch(r"(.+?)[\s_-]+([0-9]+)", query.strip())
    if edition is not None:
        same_product = product_key(edition[1]) == product
        same_major = int(edition[2]) == int(version.split(".")[0])
        if same_product and same_major:
            return version

    return None


def select_best(entries) -> dict | None:
    """Plus haute version parmi des entrées {title, version, url}.

    Dédoublonnage par URL ; deux pages distinctes pour la plus haute
    version : pas de sélection arbitraire (None).
    """
    candidates = {}
    for entry in entries:
        candidates[entry["url"]] = entry

    if not candidates:
        return None

    highest = max(
        version_key(candidate["version"])
        for candidate in candidates.values()
    )
    best = [
        candidate
        for candidate in candidates.values()
        if version_key(candidate["version"]) == highest
    ]
    return best[0] if len(best) == 1 else None


def select_candidate(
    nodes,
    query: str,
    base_url: str,
    validate_url,
    allow_v_prefix: bool = False,
) -> dict | None:
    """Choisit la plus haute version reconnue, sans départager au hasard."""
    entries = []

    if not isinstance(nodes, list):
        nodes = []

    for node in nodes:
        # Chaînes (@href, text()) ou nombres : pas des éléments exploitables.
        if not hasattr(node, "text_content") or not hasattr(node, "get"):
            continue
        title = " ".join(node.text_content().split())
        version = match_title(title, query, allow_v_prefix)
        if version is None:
            continue

        url = urljoin(base_url + "/", node.get("href") or "")
        try:
            validate_url(url)
        except ValueError:
            continue

        entries.append({"title": title, "version": version, "url": url})

    return select_best(entries)


STRUCTURE_KEYS = ("item_xpath", "name_xpath", "version_xpath", "link_xpath")
# Champs modifiables d'une source intégrée de type HTML (cf. editable_fields).
HTML_EDITABLE_FIELDS = frozenset(
    {"label", "search_url", "is_torrent", *STRUCTURE_KEYS}
)


def _hosts_of(url: str) -> set[str]:
    host = urlsplit(url).hostname or ""
    plain_host = host.removeprefix("www.")
    return {plain_host, f"www.{plain_host}"}


class BaseProvider:
    """Contrat public et outils communs aux providers HTML."""

    name = "base"
    label = "Base"
    # Site de type torrent (utilisé pour départager les meilleures sources).
    is_torrent = False
    search_xpath = ""
    # Titre H1 de la page détail (vérification de cohérence).
    detail_title_xpath = (
        "//article//h1"
        " | //h1[contains(@class, 'entry-title')]"
        " | //h1[contains(@class, 'post-title')]"
    )
    # Chemin de recherche relatif à base_url ({query} = terme encodé).
    search_path = "/?s=" + PLACEHOLDER
    # Champs surchargeables par l'utilisateur (voir apply_override).
    editable_fields = HTML_EDITABLE_FIELDS
    # Structure par défaut (item_xpath, name_xpath, ...) ; jamais mutée.
    default_structure: dict = {}

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self._allowed_hosts = _hosts_of(self.base_url)
        self._search_template = None
        self.structure = dict(self.default_structure)
        self._local = threading.local()

        self.session = requests.Session()
        self.session.headers.update(BROWSER_HEADERS)

    @property
    def search_template(self) -> str:
        """Gabarit effectif de l'URL de recherche (contient {query})."""
        return self._search_template or self.base_url + self.search_path

    def apply_override(self, config: dict) -> None:
        """Applique une surcharge validée sur CETTE instance.

        Ne retient que les champs de editable_fields ; les champs vides ou
        absents gardent leur valeur par défaut. À n'appeler que sur une
        instance dédiée (jamais sur DEFAULT_PROVIDERS) : voir
        app.core.sources.build_providers. Les attributs sont remplacés,
        jamais mutés en place, pour que copy.copy() reste sûr.
        """
        config = config or {}
        if "is_torrent" in self.editable_fields and isinstance(
            config.get("is_torrent"), bool
        ):
            self.is_torrent = config["is_torrent"]
        if "item_xpath" in self.editable_fields and config.get("result_xpath"):
            self.search_xpath = config["result_xpath"]
        config = {
            key: value
            for key, value in config.items()
            if key in self.editable_fields and value
        }
        if "label" in config:
            self.label = config["label"]
        if "search_url" in config:
            template = config["search_url"]
            parts = urlsplit(template.replace(PLACEHOLDER, "x"))
            self._search_template = template
            self.base_url = f"{parts.scheme}://{parts.netloc}"
            self._allowed_hosts = self._allowed_hosts | _hosts_of(
                self.base_url
            )
        if any(key in config for key in STRUCTURE_KEYS):
            self.structure = {
                **self.default_structure,
                **{k: config[k] for k in STRUCTURE_KEYS if k in config},
            }

    def _parse(self, content: bytes):
        """Arbre lxml des octets reçus (meta charset ou Content-Type)."""
        return parse_html(
            content, getattr(self._local, "content_type", None)
        )

    def _validate_page_url(self, url: str) -> str:
        """Refuse les liens et redirections sortant du provider."""
        if any(character.isspace() for character in url):
            raise ValueError("URL invalide")

        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or parsed.hostname not in self._allowed_hosts
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in {None, 443}
        ):
            raise ValueError("URL extérieure au provider ou non HTTPS")

        return url

    def _get_page(self, url: str) -> bytes:
        """Charge une page limitée en taille et contrôle les redirections."""
        return self._get_page_final(url)[0]

    def _get_page_final(self, url: str) -> tuple[bytes, str]:
        """Comme _get_page, avec l'URL finale après redirections."""
        info: dict = {}
        self._local.content_type = None
        result = bounded_get(
            self.session,
            url,
            self._validate_page_url,
            max_bytes=MAX_PAGE_BYTES,
            deadline=45,
            too_slow="Durée de consultation dépassée",
            too_large="Page trop volumineuse",
            info=info,
        )
        self._local.content_type = info.get("content_type")
        return result

    def search_url(self, query: str) -> str:
        """URL de la page de résultats pour une requête."""
        return self.search_template.replace(PLACEHOLDER, quote_plus(query))

    def _empty_result(
        self,
        status: str = "not_found",
        error: str | None = None,
    ) -> dict:
        result = {
            "provider": self.name,
            "latest_version": None,
            "update_url": None,
            "torrent_url": None,
            "downloads": [],
            "status": status,
        }
        if error is not None:
            result["error"] = error
        return result

    def _check_detail_title(self, detail, candidate: dict, query: str):
        """Détail cohérent ? (version, mode strict historique ou souple).

        Mode strict (sans structure configurée) : titre H1 obligatoire,
        reconnu strictement et de même version que le résultat.
        Mode structure : un H1 absent ou d'un autre format n'est pas un
        échec ; un H1 lisible doit en revanche citer le même produit et la
        même version que le résultat retenu.
        Retourne la version, ou None si la page est incohérente.
        """
        headings = detail.xpath(self.detail_title_xpath)
        if not self.structure:
            if not headings:
                logging.warning(
                    "[%s] Titre détaillé absent pour %s", self.name, query
                )
                return None
            title = " ".join(headings[0].text_content().split())
            version = match_title(title, query)
            if version is None or version_key(version) != version_key(
                candidate["version"]
            ):
                return None
            return version

        title = " ".join(headings[0].text_content().split()) if headings else ""
        parsed = TITLE_PATTERN_V.fullmatch(title)
        if parsed is None:
            logging.info(
                "[%s] Titre détaillé non vérifiable pour %s", self.name, query
            )
            return candidate["version"]
        same_product = (
            product_key(parsed["product"]) == product_key(candidate["title"])
            or match_title(title, query, allow_v_prefix=True) is not None
        )
        if not same_product or version_key(parsed["version"]) != version_key(
            candidate["version"]
        ):
            return None
        return candidate["version"]

    def _search_verified(self, app_name: str) -> dict:
        """Sélectionne un résultat puis contrôle le titre de sa page."""
        query = " ".join(app_name.split())
        if not query:
            return self._empty_result()

        search_url = self.search_url(query)
        logging.info("[%s] Recherche : %s", self.name, query)

        try:
            if self.structure:
                content, final_url = self._get_page_final(search_url)
                tree = self._parse(content)
                from app.core.providers.custom_structure import (
                    select_from_structure,
                )

                candidate = select_from_structure(
                    tree,
                    self.structure,
                    query,
                    final_url,
                    self._validate_page_url,
                )
            else:
                tree = self._parse(self._get_page(search_url))
                candidate = select_candidate(
                    tree.xpath(self.search_xpath),
                    query,
                    self.base_url,
                    self._validate_page_url,
                )
            if candidate is None:
                logging.info(
                    "[%s] Aucun résultat non ambigu pour %s",
                    self.name,
                    query,
                )
                return self._empty_result()

            content = self._get_page(candidate["url"])
            detail = self._parse(content)
            detail_version = self._check_detail_title(
                detail, candidate, query
            )
            if detail_version is None:
                logging.warning(
                    "[%s] Page détaillée incohérente pour %s",
                    self.name,
                    query,
                )
                return self._empty_result()

            downloads = self._extract_downloads(content)
            torrent_url = next(
                (
                    entry["url"]
                    for entry in downloads
                    if entry.get("kind") == "torrent"
                ),
                None,
            )
            return {
                "provider": self.name,
                "latest_version": detail_version,
                "update_url": candidate["url"],
                "torrent_url": torrent_url,
                "downloads": downloads,
                "status": "found",
            }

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

    def _extract_downloads(self, detail_html: bytes) -> list[dict]:
        raise NotImplementedError

    def search(self, app_name: str) -> dict:
        raise NotImplementedError("Provider must implement search()")
