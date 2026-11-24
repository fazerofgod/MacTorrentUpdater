"""Téléchargement HTTP borné, partagé par les connecteurs réseau."""

import codecs
import re
import time
from urllib.parse import urljoin

from lxml import html

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/142.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
}

REDIRECT_CODES = {301, 302, 303, 307, 308}
MAX_REDIRECTS = 5
CHUNK_SIZE = 16384


def bounded_get(
    session,
    url: str,
    validate,
    *,
    max_bytes: int,
    deadline: float,
    too_slow: str,
    too_large: str,
    headers: dict | None = None,
    timeout=(5, 10),
    info: dict | None = None,
) -> tuple[bytes, str]:
    """Télécharge en limitant taille, durée et redirections.

    Chaque URL, redirections comprises, passe par validate() avant requête.
    Retourne le contenu et l'URL finale. Si info est fourni, il reçoit
    l'en-tête Content-Type de la réponse finale (clé « content_type »).
    """
    started = time.monotonic()

    for _ in range(MAX_REDIRECTS):
        validate(url)
        if time.monotonic() - started > deadline:
            raise ValueError(too_slow)

        kwargs = {"headers": headers} if headers else {}
        with session.get(
            url,
            timeout=timeout,
            stream=True,
            allow_redirects=False,
            **kwargs,
        ) as response:
            if response.status_code in REDIRECT_CODES:
                location = response.headers.get("Location")
                if not location:
                    raise ValueError("Redirection sans destination")
                url = urljoin(url, location)
                continue

            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError("Réponse HTTP inattendue")

            data = bytearray()
            for block in response.iter_content(chunk_size=CHUNK_SIZE):
                if time.monotonic() - started > deadline:
                    raise ValueError(too_slow)
                data.extend(block)
                if len(data) > max_bytes:
                    raise ValueError(too_large)

            if info is not None:
                info["content_type"] = response.headers.get("Content-Type")
            return bytes(data), url

    raise ValueError("Trop de redirections")


META_CHARSET = re.compile(
    rb"<meta[^>]+charset\s*=\s*[\"']?\s*([A-Za-z0-9_.:-]+)", re.I
)
HEADER_CHARSET = re.compile(r"charset\s*=\s*[\"']?([A-Za-z0-9_.:-]+)", re.I)


def header_charset(content_type: str | None) -> str | None:
    """Charset déclaré par un en-tête Content-Type, s'il est connu de Python."""
    match = HEADER_CHARSET.search(content_type or "")
    if match is None:
        return None
    try:
        return codecs.lookup(match[1]).name
    except LookupError:
        return None


def parse_html(content: bytes, content_type: str | None = None):
    """Analyse des octets HTML avec lxml (lève lxml.etree.LxmlError).

    Le meta charset de la page prime ; sans lui, le charset de l'en-tête
    Content-Type est utilisé ; sans aucun des deux, UTF-8 si valide.
    """
    if META_CHARSET.search(content[:4096]) is None:
        charset = header_charset(content_type)
        if charset is None:
            try:
                content.decode("utf-8")
                charset = "utf-8"
            except UnicodeDecodeError:
                charset = None
        if charset is not None:
            return html.fromstring(
                content, parser=html.HTMLParser(encoding=charset)
            )
    return html.fromstring(content)
