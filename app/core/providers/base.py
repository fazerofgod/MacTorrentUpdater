"""Contrat des providers et recherche conservatrice partagée."""

import logging
import re
import threading
import unicodedata
import weakref
from urllib.parse import (
    parse_qs,
    quote_plus,
    urldefrag,
    urljoin,
    urlsplit,
)

import requests
from lxml import etree
from requests.adapters import HTTPAdapter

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


class FreeSearchError(Exception):
    """Échec d'une recherche libre ; `reason` est sûr à afficher (sans URL)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _safe_reason(exc: Exception) -> str:
    """Motif court sans URL ni message d'origine."""
    if isinstance(exc, requests.HTTPError):
        status = getattr(exc.response, "status_code", None)
        if isinstance(status, int):
            return f"HTTP {status}"
    return type(exc).__name__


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
    # Recherche libre (mode Search) : contrat optionnel, voir search_results.
    supports_free_search = False
    # Faux tant qu'une source à configurer (URL, clé) ne l'est pas : elle est
    # alors exclue de build_providers et n'effectue aucun appel réseau.
    is_configured = True

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self._allowed_hosts = _hosts_of(self.base_url)
        self._search_template = None
        self.structure = dict(self.default_structure)
        self._local = threading.local()

        # Une session par thread (requests.Session n'est pas garanti sûr
        # entre threads) ; `session = x` impose une session à tous.
        self._session_local = threading.local()
        self._session_override = None
        self._sessions = weakref.WeakSet()
        self._sessions_lock = threading.Lock()

    @staticmethod
    def _new_session() -> requests.Session:
        session = requests.Session()
        session.headers.update(BROWSER_HEADERS)
        adapter = HTTPAdapter(pool_maxsize=16)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        return session

    @property
    def session(self):
        """Session HTTP du thread courant (créée à la demande)."""
        if self._session_override is not None:
            return self._session_override
        session = getattr(self._session_local, "session", None)
        if session is None:
            session = self._new_session()
            self._session_local.session = session
            with self._sessions_lock:
                self._sessions.add(session)
        return session

    @session.setter
    def session(self, value) -> None:
        self._session_override = value

    def close_sessions(self) -> None:
        """Ferme les sessions créées par les threads (pas une session imposée)."""
        with self._sessions_lock:
            sessions = list(self._sessions)
            self._sessions.clear()
        for session in sessions:
            try:
                session.close()
            except Exception:  # pragma: no cover - fermeture best effort
                logging.debug("[%s] Fermeture de session", self.name)
        self._session_local = threading.local()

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

    def _single_result_candidate(
        self, content: bytes, final_url: str, search_url: str, query: str
    ) -> dict | None:
        """Candidat issu d'une redirection vers la page d'une application.

        WordPress redirige vers l'article quand la recherche n'a qu'un
        résultat. Conservateur : None sans redirection, si l'URL finale est
        encore une recherche, ou si le H1 ne désigne pas exactement le
        produit demandé (le flux de sélection habituel reprend alors).
        """
        if final_url == search_url:
            return None
        parts = urlsplit(final_url)
        if not parts.path.strip("/") or "s" in parse_qs(parts.query):
            return None

        headings = self._parse(content).xpath(self.detail_title_xpath)
        if not headings:
            return None
        title = " ".join(headings[0].text_content().split())
        if not title:
            return None
        version = match_title(
            title, query, allow_v_prefix=bool(self.structure)
        )
        if version is None:
            return None
        return {"title": title, "version": version, "url": final_url}

    def _search_verified(self, app_name: str) -> dict:
        """Sélectionne un résultat puis contrôle le titre de sa page."""
        query = " ".join(app_name.split())
        if not query:
            return self._empty_result()

        search_url = self.search_url(query)
        logging.info("[%s] Recherche : %s", self.name, query)

        try:
            content, final_url = self._get_page_final(search_url)
            candidate = self._single_result_candidate(
                content, final_url, search_url, query
            )
            redirected = candidate is not None
            if redirected:
                logging.info(
                    "[%s] Redirection directe vers la page de %s",
                    self.name,
                    query,
                )
            elif self.structure:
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
                tree = self._parse(content)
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

            if not redirected:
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

    def search_results(self, query: str, limit: int = 20) -> list[dict]:
        """Recherche libre : résultats bruts, sans vérification de produit.

        Contrat optionnel (supports_free_search = True). Chaque résultat :
        {provider, title, version ('' si inconnue), page_url, torrent_url,
        downloads: [{label, url, kind}], size, seeders, published, guid}.
        Implémentation HTML par défaut (une seule requête, aucune page
        détail) pour les providers qui activent supports_free_search sans
        la surcharger ; sinon NotImplementedError. Les échecs réseau ou de
        lecture lèvent FreeSearchError (motif assaini, sans URL).
        """
        if not self.supports_free_search:
            raise NotImplementedError("Free search is not supported")
        query = " ".join((query or "").split())
        if not query:
            return []
        limit = max(1, int(limit))
        try:
            candidates = self._list_candidates(query, limit)
        except (
            requests.RequestException,
            ValueError,
            etree.LxmlError,
        ) as exc:
            reason = _safe_reason(exc)
            logging.warning(
                "[%s] Recherche libre non exploitable pour %s (%s)",
                self.name,
                query,
                reason,
            )
            raise FreeSearchError(reason) from None
        return [self._free_hit(candidate) for candidate in candidates]

    def _free_hit(self, candidate: dict) -> dict:
        downloads = list(candidate.get("downloads") or [])
        torrent_url = next(
            (e["url"] for e in downloads if e.get("kind") == "torrent"),
            None,
        )
        return {
            "provider": self.name,
            "title": candidate["title"],
            "version": candidate.get("version") or "",
            "page_url": candidate["url"],
            "torrent_url": torrent_url,
            "downloads": downloads,
            "size": None,
            "seeders": None,
            "published": "",
            "guid": candidate["url"],
        }

    @staticmethod
    def _title_version(title: str) -> str:
        parsed = TITLE_PATTERN_V.fullmatch(title)
        return parsed["version"] if parsed else ""

    def _article_candidate(
        self, content: bytes, final_url: str, search_url: str
    ) -> dict | None:
        """Candidat unique si la recherche a redirigé vers un article.

        None sans redirection, si l'URL finale est encore une recherche
        (?s= / ?q=), est vide, hors provider, ou sans H1 lisible. La page
        étant déjà chargée, ses liens de téléchargement sont lus sans
        requête supplémentaire.
        """
        if final_url == search_url:
            return None
        parts = urlsplit(final_url)
        if not parts.path.strip("/"):
            return None
        params = parse_qs(parts.query)
        if "s" in params or "q" in params:
            return None
        try:
            self._validate_page_url(final_url)
        except ValueError:
            return None
        tree = self._parse(content)
        headings = tree.xpath(self.detail_title_xpath)
        title = (
            " ".join(headings[0].text_content().split()) if headings else ""
        )
        if not title:
            return None
        try:
            downloads = self._extract_downloads(content)
        except (NotImplementedError, ValueError, etree.LxmlError):
            downloads = []
        return {
            "title": title,
            "version": self._title_version(title),
            "url": final_url,
            "downloads": downloads,
        }

    def _list_candidates(self, query: str, limit: int) -> list[dict]:
        """Tous les résultats listés par la page de recherche (une requête).

        Sans filtre de produit (texte libre), dédoublonnés par URL, bornés
        par `limit`, liens validés par l'hôte du provider. Une redirection
        directe vers un article donne exactement un résultat. Retourne
        [{title, version, url, downloads}].
        """
        search_url = self.search_url(query)
        logging.info("[%s] Recherche libre : %s", self.name, query)
        content, final_url = self._get_page_final(search_url)

        article = self._article_candidate(content, final_url, search_url)
        if article is not None:
            return [article]

        tree = self._parse(content)
        rows = []
        if self.structure:
            from app.core.providers.custom_structure import extract_blocks

            for row in extract_blocks(
                tree, self.structure, final_url, self._validate_page_url
            ):
                title = row["name"]
                version = row["version"] or self._title_version(title)
                if row["version"] and row["version"] not in title:
                    title = f"{title} {row['version']}"
                rows.append((title, version, row["url"]))
        else:
            nodes = tree.xpath(self.search_xpath) if self.search_xpath else []
            for node in nodes if isinstance(nodes, list) else []:
                if not hasattr(node, "text_content") or not hasattr(
                    node, "get"
                ):
                    continue
                title = " ".join(node.text_content().split())
                url = urljoin(final_url, node.get("href") or "")
                if title:
                    rows.append((title, self._title_version(title), url))

        candidates = []
        seen = set()
        for title, version, url in rows:
            url = urldefrag(url)[0]
            try:
                self._validate_page_url(url)
            except ValueError:
                continue
            if url in seen:
                continue
            seen.add(url)
            candidates.append(
                {
                    "title": title,
                    "version": version,
                    "url": url,
                    "downloads": [],
                }
            )
            if len(candidates) >= limit:
                break
        return candidates
