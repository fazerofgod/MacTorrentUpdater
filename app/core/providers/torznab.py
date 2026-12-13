"""Provider Torznab générique (Prowlarr, Jackett, indexeur compatible).

Protocole Torznab standard uniquement : GET <point d'accès>?t=search&q=…
&apikey=… et t=caps pour tester la connexion. Rien de spécifique à un
indexeur : l'URL du point d'accès et la clé d'API sont fournies par
l'utilisateur. La clé d'API ne doit jamais apparaître dans un journal, un
message d'exception ou une raison d'erreur (voir _safe_text).
"""

import ipaddress
import logging
import re
import threading
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests
from lxml import etree

from app.core.http_utils import bounded_get
from app.core.torrentmac_download import write_torrent
from app.core.providers.base import (
    BaseProvider,
    match_title,
    version_key,
)

MAX_FEED_BYTES = 5 * 1024 * 1024
MAX_LIMIT = 100
MAX_API_KEY_LENGTH = 256
FEED_HEADERS = {"Accept": "application/rss+xml, application/xml, text/xml"}
ENDPOINT_PARAMS = ("t", "q", "apikey", "limit")

# Version numérique pointée dans un titre de release (« App 1.2.3 », « v1.2 »).
VERSION_IN_TITLE = re.compile(r"(?<![A-Za-z0-9])[vV]?(\d+(?:\.\d+)+)")
TAG_GROUP = re.compile(r"\[[^\]]*\]")
# C411 : 4030 = PC/Mac (mêlé à Linux). Catégories par défaut si l'URL n'a pas
# son propre « cat » et sans réglage « Catégories » ; le titre tranche.
MAC_CATEGORIES = "4030"
# Ids de catégories séparés par des virgules (espaces déjà retirés).
CATEGORIES_RE = re.compile(r"\d{1,6}(?:,\d{1,6})*")
INFOHASH_RE = re.compile(r"[0-9a-fA-F]{40}")
MAX_TORRENT_BYTES = 5 * 1024 * 1024
# Point hors d'un numéro de version, et « -GROUPE » final d'un nom de release.
SEPARATOR_DOT = re.compile(r"(?<!\d)\.|\.(?!\d)")
RELEASE_GROUP = re.compile(r"\s*[-–][A-Za-z0-9]+$")
MAC_TITLE = re.compile(r"mac\s?os|os\s?x|\bmac\b", re.IGNORECASE)
_APIKEY_QUERY = re.compile(
    r"(?i)((?:api[-_]?key|token|passkey)=)[^&\s#'\"]*"
)
# Paramètres d'URL qui portent un secret : refusés dans l'URL de base.
SENSITIVE_PARAMS = frozenset(
    {"apikey", "api_key", "api-key", "jackett_apikey", "token", "passkey", "key"}
)
API_KEY_IN_URL_MESSAGE = (
    "Ne collez pas la clé API dans l'URL : utilisez le champ Clé API"
)
NOT_TORZNAB_REASON = (
    "Réponse non Torznab : vérifiez l'URL de l'API (ex. https://site/api)"
)
# Noms d'hôte de réseau local (http toléré) en plus des IP privées.
_LOCAL_SUFFIXES = (".localhost", ".local", ".lan", ".internal", ".home.arpa")


class TorznabError(ValueError):
    """Échec Torznab dont le message est sûr (aucune clé d'API).

    `reason` est la raison courte affichable et journalisable.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _is_local_host(host: str) -> bool:
    """Boucle locale, réseau privé ou nom d'hôte de réseau local."""
    host = host.lower().rstrip(".")
    if not host:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return (
            host == "localhost"
            or "." not in host  # nom court : hôte du réseau local / Docker
            or host.endswith(_LOCAL_SUFFIXES)
        )
    return address.is_loopback or address.is_private


def check_endpoint(url: str, *, reject_secrets: bool = True) -> str:
    """Valide l'URL d'un point d'accès Torznab (ValueError en français).

    https partout ; http uniquement vers un hôte local ou privé. Pas
    d'identifiants dans l'URL, ni de clé d'API dans sa requête
    (reject_secrets=False : URL de requête complète, clé ajoutée par nous).
    """
    if not isinstance(url, str) or not url or any(
        character.isspace() for character in url
    ):
        raise ValueError("URL Torznab invalide.")
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        parsed.port  # noqa: B018 - lève ValueError si le port est invalide
    except ValueError:
        raise ValueError("URL Torznab invalide.") from None
    if parsed.scheme not in {"http", "https"} or not host:
        raise ValueError("L'URL Torznab doit commencer par https://.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(
            "L'URL Torznab ne doit pas contenir d'identifiants."
        )
    if reject_secrets and any(
        name.lower() in SENSITIVE_PARAMS
        for name, _ in parse_qsl(parsed.query, keep_blank_values=True)
    ):
        raise ValueError(API_KEY_IN_URL_MESSAGE + ".")
    if parsed.scheme == "http" and not _is_local_host(host):
        raise ValueError(
            "http:// n'est accepté que pour un hôte local ou privé "
            "(localhost, réseau privé) ; utilisez https://."
        )
    return url


def check_api_key(value: str) -> str:
    """Clé d'API plausible : une seule « chaîne », longueur bornée."""
    if (
        not isinstance(value, str)
        or not value
        or len(value) > MAX_API_KEY_LENGTH
        or any(c.isspace() or not c.isprintable() for c in value)
    ):
        raise ValueError("Clé d'API invalide.")
    return value


def _reason(exc: Exception) -> str:
    """Raison courte et sûre d'un échec réseau/analyse (jamais l'URL)."""
    name = type(exc).__name__
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return f"{name} ({status})" if status else name


def _text(node, name: str) -> str:
    child = node.find(name)
    return (child.text or "").strip() if child is not None else ""


def _int(value) -> int | None:
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _web_link(value: str) -> str:
    """Lien http(s) sans espace, sinon chaîne vide."""
    value = (value or "").strip()
    if not value or any(c.isspace() for c in value):
        return ""
    try:
        parsed = urlsplit(value)
    except ValueError:
        return ""
    return value if parsed.scheme in {"http", "https"} and parsed.hostname else ""


def _download_link(value: str) -> str:
    """Lien de téléchargement : http(s) ou magnet, tel que fourni."""
    value = (value or "").strip()
    if value[:7].lower() == "magnet:" and not any(c.isspace() for c in value):
        return value
    return _web_link(value)


def version_from_title(title: str) -> str:
    """Première version numérique pointée d'un titre, ou chaîne vide."""
    match = VERSION_IN_TITLE.search(title or "")
    return match[1] if match else ""


def parse_feed(
    content: bytes, provider: str, limit: int, api_key: str = ""
) -> list[dict]:
    """Résultats d'un flux RSS Torznab (lève TorznabError/LxmlError)."""
    root = _parse_xml(content, api_key)
    if etree.QName(root).localname != "rss":
        raise TorznabError("Réponse Torznab invalide")
    hits = []
    for item in root.iterfind("./channel/item"):
        hit = _parse_item(item, provider)
        if hit is not None:
            hits.append(hit)
            if len(hits) >= limit:
                break
    return hits


def _parse_xml(content: bytes, api_key: str = ""):
    """Racine XML ; un document <error> Torznab devient TorznabError.

    La clé d'API est masquée avant toute troncature (une coupe pourrait
    en laisser un préfixe lisible).
    """
    parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        huge_tree=False,
    )
    try:
        root = etree.fromstring(content, parser)
    except etree.XMLSyntaxError:
        # Souvent une page HTML : URL du site au lieu de celle de l'API.
        raise TorznabError(NOT_TORZNAB_REASON) from None
    if etree.QName(root).localname == "error":
        code = _safe_text((root.get("code") or "").strip(), api_key)[:10]
        raw = root.get("description") or "".join(root.itertext())
        description = _safe_text(" ".join(raw.split()), api_key)[:80]
        reason = f"Erreur Torznab {code}".strip()
        if description:
            reason = f"{reason} : {description}"
        raise TorznabError(_safe_text(reason, api_key))
    return root


def _attrs(item) -> dict[str, str]:
    """Paires torznab:attr / newznab:attr (espace de noms indifférent)."""
    pairs: dict[str, str] = {}
    for child in item:
        if not isinstance(child.tag, str):
            continue
        if etree.QName(child).localname == "attr":
            name = child.get("name")
            if name and name not in pairs:
                pairs[name] = child.get("value") or ""
    return pairs


def _parse_item(item, provider: str) -> dict | None:
    title = " ".join(_text(item, "title").split())
    if not title:
        return None
    attrs = _attrs(item)
    enclosure = item.find("enclosure")
    enclosure_url = enclosure.get("url") if enclosure is not None else ""
    enclosure_size = enclosure.get("length") if enclosure is not None else None

    guid = _text(item, "guid")
    # Le lien <link> est la page web (connexion requise) ; l'enclosure porte
    # la clé d'API : on ne retient que l'infohash, l'URL est rebâtie au
    # téléchargement (TorznabProvider.download_torrent).
    torrent_id = next(
        (
            value
            for value in (attrs.get("infohash", "").strip(), guid)
            if INFOHASH_RE.fullmatch(value)
        ),
        "",
    )
    link = _text(item, "link")
    # <link> = page du torrent (cite l'infohash) : ni téléchargement, ni
    # repli sur l'enclosure (elle porte la clé d'API).
    is_page = bool(torrent_id) and torrent_id.lower() in link.lower()
    torrent_url = (
        ""
        if is_page
        else _download_link(link) or _download_link(enclosure_url)
    )
    downloads = []
    if torrent_url:
        label = "magnet" if torrent_url.startswith("magnet:") else "torrent"
        downloads.append(
            {"label": label, "url": torrent_url, "kind": "torrent"}
        )
    magnet = _download_link(attrs.get("magneturl", ""))
    if magnet.startswith("magnet:") and magnet != torrent_url:
        downloads.append({"label": "magnet", "url": magnet, "kind": "torrent"})

    page_url = (
        _web_link(_text(item, "comments"))
        or _web_link(guid)
        or (_web_link(link) if is_page else "")
    )
    size = _int(attrs.get("size"))
    if size is None:
        size = _int(_text(item, "size")) or _int(enclosure_size)
    return {
        "provider": provider,
        "title": title,
        "version": version_from_title(title),
        "page_url": page_url,
        "torrent_url": torrent_url or None,
        "downloads": downloads,
        "size": size,
        "seeders": _int(attrs.get("seeders")),
        "published": _text(item, "pubDate"),
        "guid": guid,
        **({"torrent_id": torrent_id.lower()} if torrent_id else {}),
    }


def parse_caps(content: bytes, api_key: str = "") -> list[dict]:
    """Catégories {id, name} d'une réponse t=caps (lève si invalide)."""
    root = _parse_xml(content, api_key)
    if etree.QName(root).localname != "caps":
        raise TorznabError("Réponse Torznab invalide")
    categories: dict[str, dict] = {}
    # Les sous-catégories (4030 « PC/Mac ») sont celles qu'on veut cibler.
    for node in root.iterfind("./categories//*"):
        if etree.QName(node).localname not in {"category", "subcat"}:
            continue
        identifier = node.get("id") or ""
        name = node.get("name") or ""
        entry = categories.setdefault(identifier, {"id": identifier, "name": ""})
        # Un même id peut porter plusieurs noms (C411 : 4030 = PC/0day et
        # PC/Mac) : tous affichés, sinon « Mac » n'apparaît jamais.
        names = entry["name"].split(" · ") if entry["name"] else []
        if name and name not in names:
            entry["name"] = " · ".join([*names, name])
    return list(categories.values())


def _safe_text(text: str, api_key: str = "") -> str:
    """Masque tout paramètre apikey (et la clé elle-même) d'un texte."""
    if api_key:
        text = text.replace(api_key, "***")
    return _APIKEY_QUERY.sub(r"\1***", text)


class TorznabProvider(BaseProvider):
    name = "c411"
    label = "C411"
    is_torrent = True
    supports_free_search = True
    editable_fields = frozenset({"label", "base_url", "api_key", "categories"})

    # C411 répond HTTP 429 au-delà d'environ 20 requêtes par minute glissante
    # (mesuré dans le journal) : 3,5 s entre deux requêtes, tous threads et
    # toutes instances confondus (la limite est celle du compte).
    MIN_INTERVAL = 3.5
    _slot_lock = threading.Lock()
    _next_slot = 0.0
    _clock = staticmethod(time.monotonic)
    _sleep = staticmethod(time.sleep)

    def __init__(self, base_url: str = "", api_key: str = "") -> None:
        super().__init__(base_url)
        # L'URL est conservée telle quelle (une barre finale peut compter).
        self.base_url = base_url.strip()
        self.api_key = api_key.strip()
        self.categories = MAC_CATEGORIES

    def __repr__(self) -> str:
        return f"<TorznabProvider {self.name} configured={self.is_configured}>"

    @property
    def is_configured(self) -> bool:
        if not self.base_url or not self.api_key:
            return False
        try:
            check_endpoint(self.base_url)
            check_api_key(self.api_key)
        except ValueError:
            return False
        return True

    def apply_override(self, config: dict) -> None:
        super().apply_override(config)
        config = config or {}
        if config.get("base_url"):
            self.base_url = config["base_url"].strip()
            self._allowed_hosts = self._allowed_hosts | {
                urlsplit(self.base_url).hostname or ""
            }
        if config.get("api_key"):
            self.api_key = config["api_key"].strip()
        if config.get("categories"):
            self.categories = config["categories"].strip()

    # --- réseau ---------------------------------------------------------

    @staticmethod
    def _validator(base_url: str):
        """Contrôle d'URL : même hôte que le point d'accès configuré."""
        host = (urlsplit(base_url).hostname or "").lower()

        def validate(url: str) -> str:
            check_endpoint(url, reject_secrets=False)
            if (urlsplit(url).hostname or "").lower() != host:
                raise ValueError("URL extérieure au point d'accès Torznab")
            return url

        return validate

    @staticmethod
    def _api_url(base_url: str, api_key: str, params: dict) -> str:
        """Point d'accès + paramètres, en conservant une requête existante."""
        parts = urlsplit(base_url)
        kept = [
            (key, value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if key not in ENDPOINT_PARAMS
        ]
        query = urlencode([*kept, *params.items(), ("apikey", api_key)])
        return urlunsplit(
            (parts.scheme, parts.netloc, parts.path, query, "")
        )

    @classmethod
    def _wait_for_slot(cls) -> None:
        """Réserve le prochain créneau de requête puis l'attend (hors verrou)."""
        with cls._slot_lock:
            now = cls._clock()
            slot = max(now, cls._next_slot)
            cls._next_slot = slot + cls.MIN_INTERVAL
        if slot > now:
            cls._sleep(slot - now)

    def _request(
        self,
        params: dict,
        parse,
        base_url: str | None = None,
        api_key: str | None = None,
    ):
        """GET Torznab puis analyse ; n'émet que des TorznabError sûres."""
        base_url = self.base_url if base_url is None else base_url
        api_key = self.api_key if api_key is None else api_key
        url = self._api_url(base_url, api_key, params)
        self._wait_for_slot()
        reason = None
        try:
            content, _ = bounded_get(
                self.session,
                url,
                self._validator(base_url),
                max_bytes=MAX_FEED_BYTES,
                deadline=30,
                too_slow="Durée de consultation dépassée",
                too_large="Réponse trop volumineuse",
                headers=FEED_HEADERS,
            )
            return parse(content)
        except TorznabError as exc:
            # Dernier filet : aucune raison ne sort avec la clé configurée.
            reason = _safe_text(exc.reason, api_key)
        except (
            requests.RequestException,
            ValueError,
            etree.LxmlError,
        ) as exc:
            # Message d'origine écarté : il peut citer l'URL (et la clé).
            reason = _reason(exc)
        # Levée hors du bloc except : pas de contexte chaîné vers l'original.
        raise TorznabError(reason)

    def search_results(self, query: str, limit: int = 20) -> list[dict]:
        query = " ".join((query or "").split())
        if not query or not self.is_configured:
            return []
        limit = max(1, min(int(limit), MAX_LIMIT))
        logging.info("[%s] Recherche : %s", self.name, query)
        params = {"t": "search", "q": query, "limit": limit}
        if "cat" not in dict(parse_qsl(urlsplit(self.base_url).query)):
            params["cat"] = self.categories
        hits = self._request(
            params,
            lambda content: parse_feed(
                content, self.name, limit, self.api_key
            ),
        )
        # Sans ce filtre : films, musique, Linux et Windows (« VLC » -> un film).
        return [hit for hit in hits if MAC_TITLE.search(hit["title"])]

    def download_torrent(self, torrent_id: str, destination: Path) -> Path:
        """Télécharge le .torrent (t=get) d'un infohash ; TorznabError sûre.

        L'URL, qui porte la clé d'API, n'est bâtie qu'ici et n'est jamais
        exposée ; le créneau de débit est partagé avec les recherches.
        """
        if not isinstance(torrent_id, str) or not INFOHASH_RE.fullmatch(
            torrent_id
        ):
            raise TorznabError("Identifiant de torrent invalide")
        if not self.is_configured:
            raise TorznabError("Source non configurée")
        url = self._api_url(
            self.base_url, self.api_key, {"t": "get", "id": torrent_id}
        )
        self._wait_for_slot()
        try:
            content, _ = bounded_get(
                self.session,
                url,
                self._validator(self.base_url),
                max_bytes=MAX_TORRENT_BYTES,
                deadline=45,
                too_slow="Durée de téléchargement dépassée",
                too_large="Réponse trop volumineuse",
            )
        except (requests.RequestException, ValueError) as exc:
            # Message d'origine écarté : il peut citer l'URL (et la clé).
            reason = _reason(exc)
        else:
            try:
                return write_torrent(content, destination, f"c411_{torrent_id}")
            except ValueError as exc:  # validation bencode : messages FR fixes
                reason = _safe_text(str(exc), self.api_key)
        raise TorznabError(reason)

    def test_connection(
        self, base_url: str | None = None, api_key: str | None = None
    ) -> dict:
        """Teste t=caps ; ne lève jamais.

        Retourne {"ok": bool, "error": str|None, "categories": [{id,
        name}]}. base_url/api_key permettent de tester une saisie non
        enregistrée ; sans eux, la configuration courante est utilisée.
        """
        base_url = self.base_url if base_url is None else base_url.strip()
        api_key = self.api_key if api_key is None else api_key.strip()
        try:
            if not base_url or not api_key:
                raise TorznabError("Source non configurée")
            check_endpoint(base_url)
            check_api_key(api_key)
            categories = self._request(
                {"t": "caps"},
                lambda content: parse_caps(content, api_key),
                base_url,
                api_key,
            )
        except TorznabError as exc:
            return {"ok": False, "error": exc.reason, "categories": []}
        except ValueError as exc:  # check_endpoint / check_api_key (FR, sûrs)
            return {"ok": False, "error": str(exc), "categories": []}
        return {"ok": True, "error": None, "categories": categories}

    # --- mode Updates ---------------------------------------------------

    @staticmethod
    def _title_for_match(title: str) -> str:
        """Titre sans étiquettes entre crochets (« [TNT] »), points séparateurs
        ni groupe final : « Little.Snitch.v6.4.1-MELKIO » -> « Little Snitch v6.4.1 »."""
        title = SEPARATOR_DOT.sub(" ", TAG_GROUP.sub(" ", title))
        return RELEASE_GROUP.sub("", " ".join(title.split()))

    def search(self, app_name: str) -> dict:
        """Adapte search_results au contrat historique (mode Updates).

        Titre conservateur (match_title) ; parmi les releases de la plus
        haute version, celle qui a le plus de seeders (puis la première).
        Source non configurée : aucun appel réseau, « not_found ».
        """
        query = " ".join((app_name or "").split())
        if not query or not self.is_configured:
            return self._empty_result()
        try:
            hits = self.search_results(query)
        except TorznabError as exc:
            logging.warning(
                "[%s] Recherche non exploitable pour %s (%s)",
                self.name,
                query,
                exc.reason,
            )
            return self._empty_result("error", exc.reason)

        matched = []
        for hit in hits:
            version = match_title(
                self._title_for_match(hit["title"]),
                query,
                allow_v_prefix=True,
            )
            if version is not None:
                matched.append((version, hit))
        if not matched:
            return self._empty_result()

        highest = max(version_key(version) for version, _ in matched)
        best_version, best = max(
            (
                (version, hit)
                for version, hit in matched
                if version_key(version) == highest
            ),
            key=lambda pair: pair[1].get("seeders") or 0,
        )
        return {
            "provider": self.name,
            "latest_version": best_version,
            "update_url": best["page_url"] or best["torrent_url"],
            "torrent_url": best["torrent_url"],
            "downloads": list(best["downloads"]),
            "status": "found",
            **({"torrent_id": best["torrent_id"]} if best.get("torrent_id") else {}),
        }
