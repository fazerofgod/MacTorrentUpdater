"""Extraction et téléchargement contrôlé des torrents de TorrentMac."""

import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urljoin, urlsplit

import requests
from lxml import html

from app.core.http_utils import bounded_get

MAX_BYTES = 5 * 1024 * 1024
ALLOWED_HOSTS = {"torrentmac.net", "www.torrentmac.net"}
TORRENT_XPATH = "/html/body/div[1]/div/div/div[2]/article/div/div[1]/div[2]/a"


def validate_url(url: str) -> str:
    """Accepte uniquement HTTPS sur les domaines TorrentMac attendus."""
    if not isinstance(url, str) or not url:
        raise ValueError("URL absente")
    if any(character.isspace() for character in url):
        raise ValueError("URL invalide")

    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname not in ALLOWED_HOSTS
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in {None, 443}
    ):
        raise ValueError("Lien extérieur à TorrentMac ou non HTTPS")

    return url


def extract_torrent_url(content: bytes, page_url: str) -> str:
    """Extrait un fichier .torrent de l'article, jamais une page par son nom."""
    validate_url(page_url)
    if len(content) > MAX_BYTES:
        raise ValueError("Page trop volumineuse")

    tree = html.fromstring(content)
    nodes = tree.xpath("//article//a[@href]")
    if not nodes:
        nodes = tree.xpath(TORRENT_XPATH)

    candidates = []
    for node in nodes:
        url = urljoin(page_url, node.get("href") or "")
        try:
            validate_url(url)
        except ValueError:
            continue

        if not urlsplit(url).path.lower().endswith(".torrent"):
            continue

        label = " ".join(node.text_content().split()).casefold()
        candidates.append((label == "download torrent", url))

    preferred = list(dict.fromkeys(
        url for explicit, url in candidates if explicit
    ))
    remaining = list(dict.fromkeys(url for _, url in candidates))
    links = preferred or remaining

    if not links:
        raise ValueError("Aucun fichier .torrent trouvé dans l'article")
    if len(links) != 1:
        raise ValueError(
            "Plusieurs fichiers torrent distincts dans l'article : "
            "sélection automatique refusée"
        )

    return links[0]


def validate_torrent(content: bytes) -> None:
    """Contrôle une structure bencode et les champs essentiels d'un torrent v1."""
    if not content or len(content) > MAX_BYTES:
        raise ValueError("Taille de fichier torrent invalide")

    position = 0
    nodes = 0

    def read(depth=0):
        nonlocal position, nodes
        nodes += 1
        if depth > 32 or nodes > 100000 or position >= len(content):
            raise ValueError("Structure torrent invalide ou trop complexe")

        token = content[position:position + 1]
        if token == b"i":
            end = content.find(b"e", position + 1)
            raw = content[position + 1:end] if end >= 0 else b""
            if (
                len(raw) > 100
                or not re.fullmatch(rb"0|-?[1-9][0-9]*", raw)
            ):
                raise ValueError("Entier bencode invalide")
            position = end + 1
            return int(raw)

        if token in {b"l", b"d"}:
            position += 1
            result = [] if token == b"l" else {}
            previous = None

            while position < len(content) and content[position:position + 1] != b"e":
                key = read(depth + 1)
                if token == b"l":
                    result.append(key)
                else:
                    if not isinstance(key, bytes):
                        raise ValueError("Clé bencode invalide")
                    if previous is not None and key <= previous:
                        raise ValueError("Dictionnaire bencode non canonique")
                    previous = key
                    result[key] = read(depth + 1)

            if position >= len(content):
                raise ValueError("Torrent tronqué")
            position += 1
            return result

        colon = content.find(b":", position)
        raw = content[position:colon] if colon >= 0 else b""
        if len(raw) > 10 or not re.fullmatch(rb"0|[1-9][0-9]*", raw):
            raise ValueError("Chaîne bencode invalide")

        size = int(raw)
        start = colon + 1
        position = start + size
        if position > len(content):
            raise ValueError("Torrent tronqué")
        return content[start:position]

    metadata = read()
    if position != len(content) or not isinstance(metadata, dict):
        raise ValueError("Le fichier reçu n'est pas un torrent reconnu")

    info = metadata.get(b"info")
    if not isinstance(info, dict) or not isinstance(info.get(b"name"), bytes):
        raise ValueError("Métadonnées info absentes")
    if not info[b"name"]:
        raise ValueError("Nom du torrent absent")

    pieces = info.get(b"pieces")
    piece_length = info.get(b"piece length")
    if (
        not isinstance(pieces, bytes)
        or len(pieces) % 20
        or not isinstance(piece_length, int)
        or piece_length <= 0
    ):
        raise ValueError("Torrent v1 non reconnu")

    if (b"length" in info) == (b"files" in info):
        raise ValueError("Description des fichiers invalide")
    if b"length" in info:
        if not isinstance(info[b"length"], int) or info[b"length"] < 0:
            raise ValueError("Taille déclarée invalide")
    elif not isinstance(info[b"files"], list) or not info[b"files"]:
        raise ValueError("Liste des fichiers invalide")


def _get(session, url: str, *, referer: str | None = None) -> tuple[bytes, str]:
    """Télécharge avec limites et validation de chaque redirection."""
    return bounded_get(
        session,
        url,
        validate_url,
        max_bytes=MAX_BYTES,
        deadline=45,
        too_slow="Durée de téléchargement dépassée",
        too_large="Réponse trop volumineuse",
        headers={"Referer": referer} if referer else None,
    )


def write_torrent(content: bytes, destination: Path, slug: str) -> Path:
    """Valide un torrent puis l'écrit atomiquement dans `destination`."""
    validate_torrent(content)
    destination.mkdir(parents=True, exist_ok=True)

    slug = re.sub(r"[^a-zA-Z0-9_-]", "_", slug)[:80] or "torrentmac"

    descriptor, filename = tempfile.mkstemp(
        dir=destination,
        prefix=f"{slug}_",
        suffix=".torrent",
    )
    path = Path(filename)

    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise

    return path


def download_torrent(page_url: str, destination: Path) -> Path:
    """Relit la page, télécharge son torrent et retourne le fichier local."""
    validate_url(page_url)

    with requests.Session() as session:
        session.trust_env = False
        session.headers["User-Agent"] = "MacTorrentUpdaterBeta6"
        page, final_page = _get(session, page_url)
        torrent_url = extract_torrent_url(page, final_page)
        content, _ = _get(session, torrent_url, referer=final_page)

    slug = Path(urlsplit(page_url).path).name
    return write_torrent(content, destination, slug)
