"""Ancre de défilement vers la zone de téléchargement d'une page.

À l'ouverture d'un lien depuis l'application, un fragment (#id ou
#:~:text=...) amène le navigateur directement sur le bouton ou la zone de
téléchargement. Tout est optionnel : en cas d'échec l'URL d'origine reste
inchangée.
"""

import ipaddress
import logging
import re
import threading
from collections import OrderedDict
from urllib.parse import quote, urlsplit

import requests
from lxml import etree

from app.core.http_utils import BROWSER_HEADERS, bounded_get, parse_html

MAX_PAGE_BYTES = 3 * 1024 * 1024
CACHE_SIZE = 128

ID_PATTERN = re.compile(
    r"(?i)(^|[-_])(download|downloads|dl|dl[-_]?box|telecharg\w*|téléchar\w*)"
    r"([-_]|$)"
)
SKIPPED_TAGS = {
    "script", "style", "meta", "link", "head", "title", "template",
    "noscript", "option", "html", "body",
}
EXACT_LABELS = {"download", "télécharger"}
LINK_WORDS = ("download", "telecharg", "téléchar", "rapidgator", "nitroflare")
LINK_SUFFIXES = (
    ".dmg", ".pkg", ".zip", ".torrent", ".iso", ".rar", ".7z", ".tar.gz",
)
HTML_TYPES = ("text/html", "application/xhtml+xml")


def _norm(text: str) -> str:
    return " ".join((text or "").split())


def _is_download_link(anchor) -> bool:
    href = (anchor.get("href") or "").strip()
    if not href or href.startswith(("#", "javascript:")):
        return False
    text = (href + " " + _norm(anchor.text_content())).casefold()
    path = urlsplit(href).path.casefold()
    return any(word in text for word in LINK_WORDS) or path.endswith(
        LINK_SUFFIXES
    )


def _contains_download_link(element) -> bool:
    anchors = [element] if element.tag == "a" else []
    anchors.extend(element.iter("a"))
    return any(_is_download_link(anchor) for anchor in anchors)


def _anchor_value(element) -> str | None:
    """Identifiant exploitable comme fragment (id, ou name d'un <a>)."""
    candidates = [element.get("id")]
    if element.tag == "a":
        candidates.append(element.get("name"))
    for value in candidates:
        value = (value or "").strip()
        if value and not any(ch.isspace() for ch in value) and (
            ID_PATTERN.search(value) or "download" in value.casefold()
        ):
            return value
    return None


def find_download_fragment(content: bytes, page_url: str) -> str | None:
    """Fragment d'URL menant à la zone de téléchargement, sinon None.

    Priorité 1 : un id (ou <a name>) évoquant le téléchargement ; on préfère
    celui dont l'élément est ou contient un lien de téléchargement, sinon le
    premier du document -> « #id ».
    Priorité 2 : premier <a>, <button> ou <input type=submit|button> dont le
    texte est exactement « Download » ou « Télécharger » (casse et
    espaces ignorés) -> « #:~:text=<texte> ».
    page_url n'est pas utilisé pour l'instant (réservé : liens relatifs).
    """
    try:
        tree = parse_html(content)
    except (etree.LxmlError, ValueError):
        return None

    matches = []
    for element in tree.iter():
        if not isinstance(element.tag, str) or element.tag in SKIPPED_TAGS:
            continue
        value = _anchor_value(element)
        if value is not None:
            matches.append((element, value))
    if matches:
        chosen = next(
            (
                value
                for element, value in matches
                if _contains_download_link(element)
            ),
            matches[0][1],
        )
        return "#" + quote(chosen, safe="-_.:~")

    for element in tree.iter("a", "button", "input"):
        if element.tag == "input":
            if (element.get("type") or "").casefold() not in {
                "submit", "button",
            }:
                continue
            text = _norm(element.get("value") or "")
        else:
            text = _norm(element.text_content())
        if text.casefold() in EXACT_LABELS:
            return "#:~:text=" + quote(text, safe="")
    return None


def with_fragment(url: str, fragment: str | None) -> str:
    """Ajoute le fragment à l'URL, sans toucher au chemin ni à la requête.

    Concaténation sur la chaîne d'origine (aucune re-sérialisation) ;
    inchangée si fragment est vide ou si l'URL en a déjà un.
    """
    if not fragment or "#" in url:
        return url
    return url + fragment


def validate_public_url(url: str) -> str:
    """Accepte tout hôte public http(s) ; ValueError pour le reste.

    Refuse : autre schéma, identifiants, ports inhabituels, localhost,
    adresses IP littérales (privées ou non). Pas de résolution DNS.
    """
    if any(character.isspace() for character in url):
        raise ValueError("URL invalide")
    parsed = urlsplit(url)
    host = (parsed.hostname or "").rstrip(".").lower()
    if (
        parsed.scheme not in {"http", "https"}
        or not host
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in {None, 80, 443}
        or host == "localhost"
        or host.endswith((".localhost", ".local", ".internal"))
    ):
        raise ValueError("URL non autorisée")
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return url
    raise ValueError("Adresse IP littérale refusée")


_cache: "OrderedDict[str, str]" = OrderedDict()
_cache_lock = threading.Lock()


def _cache_get(url: str) -> str | None:
    with _cache_lock:
        if url in _cache:
            _cache.move_to_end(url)
            return _cache[url]
    return None


def _cache_put(url: str, value: str) -> None:
    with _cache_lock:
        _cache[url] = value
        _cache.move_to_end(url)
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def resolve_download_url(
    url: str, *, session=None, timeout_s: float = 6
) -> str:
    """URL d'origine + fragment vers la zone de téléchargement (réseau).

    À appeler hors du thread de l'interface. Seules les URL http(s) sont
    consultées (page <= 3 Mo, délai global timeout_s, redirections
    validées). Toute erreur, ou l'absence d'ancre, renvoie l'URL d'origine
    intacte. Les réussites sont mises en cache (LRU, 128 URL).
    """
    try:
        if urlsplit(url).scheme not in {"http", "https"}:
            return url
    except ValueError:
        return url

    cached = _cache_get(url)
    if cached is not None:
        return cached

    own_session = session is None
    if own_session:
        session = requests.Session()
        session.headers.update(BROWSER_HEADERS)
    try:
        info: dict = {}
        content, final_url = bounded_get(
            session,
            url,
            validate_public_url,
            max_bytes=MAX_PAGE_BYTES,
            deadline=timeout_s,
            too_slow="Durée de consultation dépassée",
            too_large="Page trop volumineuse",
            timeout=(timeout_s, timeout_s),
            info=info,
        )
        content_type = (info.get("content_type") or "").casefold()
        if content_type and not content_type.startswith(HTML_TYPES):
            result = url
        else:
            result = with_fragment(
                url, find_download_fragment(content, final_url)
            )
    except (requests.RequestException, ValueError, etree.LxmlError) as exc:
        logging.info(
            "[ANCRE] Page non exploitable (%s) : lien inchangé",
            type(exc).__name__,
        )
        return url
    except Exception:  # jamais bloquer l'ouverture d'un lien
        logging.exception("[ANCRE] Erreur inattendue : lien inchangé")
        return url
    finally:
        if own_session:
            session.close()

    _cache_put(url, result)
    return result
