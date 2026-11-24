"""Provider GitHub Releases : dernier tag stable du flux releases.atom.

Le dépôt est déduit des URLs du cask Homebrew (téléchargement, puis page
d'accueil). Le flux Atom n'indique pas les préversions : seuls les tags
strictement numériques (v1.2.3) sont retenus, les autres sont ignorés.
"""

import copy
import logging
import re
from urllib.parse import urlsplit

import requests
from lxml import etree

from app.core.providers.base import BaseProvider, version_key
from app.core.providers.homebrew import HomebrewCaskProvider

ATOM_NS = "http://www.w3.org/2005/Atom"
TAG_PATTERN = re.compile(r"[vV]?([0-9]+(?:\.[0-9]+)*)")


def parse_releases(content: bytes, repo: str) -> tuple[str, str] | None:
    """Retourne (version, page) de la plus haute version stable du flux."""
    parser = etree.XMLParser(
        resolve_entities=False,
        load_dtd=False,
        no_network=True,
        recover=False,
        huge_tree=False,
    )
    root = etree.fromstring(content, parser=parser)
    if root.getroottree().docinfo.doctype:
        raise ValueError("DTD interdite")
    if root.tag != f"{{{ATOM_NS}}}feed":
        raise ValueError("Flux Atom attendu")

    prefix = f"/{repo}/releases/tag/".casefold()
    best = None

    for link in root.iterfind(f"{{{ATOM_NS}}}entry/{{{ATOM_NS}}}link"):
        href = link.get("href") or ""
        parsed = urlsplit(href)
        if (
            parsed.scheme != "https"
            or parsed.hostname != "github.com"
            or not parsed.path.casefold().startswith(prefix)
        ):
            continue

        match = TAG_PATTERN.fullmatch(parsed.path[len(prefix):])
        if match is None:
            continue

        key = version_key(match[1])
        if best is None or key > best[0]:
            best = (key, match[1], href)

    return None if best is None else (best[1], best[2])


class GitHubReleasesProvider(BaseProvider):
    name = "github"
    label = "GitHub"
    editable_fields = frozenset({"label", "is_torrent"})

    def __init__(
        self,
        homebrew: HomebrewCaskProvider,
        base_url: str = "https://github.com",
    ) -> None:
        super().__init__(base_url)
        self._homebrew = homebrew

    def with_homebrew(self, homebrew: HomebrewCaskProvider):
        """Copie liée à un autre index Homebrew (l'original reste intact)."""
        clone = copy.copy(self)
        clone._homebrew = homebrew
        return clone

    def search(self, app_name: str) -> dict:
        query = " ".join((app_name or "").split())
        repo = self._homebrew.github_repo(query) if query else None
        if repo is None:
            return self._empty_result()

        try:
            content = self._get_page(f"{self.base_url}/{repo}/releases.atom")
            found = parse_releases(content, repo)
        except (
            requests.RequestException,
            ValueError,
            etree.LxmlError,
        ) as exc:
            logging.warning(
                "[github] Flux non exploitable pour %s (%s)",
                query,
                type(exc).__name__,
            )
            return self._empty_result("error", type(exc).__name__)

        if found is None:
            logging.info("[github] Aucune version stable pour %s", query)
            return self._empty_result()

        result = self._empty_result("found")
        result["latest_version"], result["update_url"] = found
        return result
