"""Provider TorrentMac avec correspondance conservatrice des produits."""

import re
from urllib.parse import urljoin

from app.core.providers.base import BaseProvider
from app.core.torrentmac_download import extract_torrent_url


class TorrentMacProvider(BaseProvider):
    name = "torrentmac"
    label = "TorrentMac"
    is_torrent = True
    supports_free_search = True
    search_xpath = (
        "//article//header//h2//a[@href]"
        " | //h2[contains(@class, 'entry-title')]/a[@href]"
    )

    def __init__(
        self,
        base_url: str = "https://www.torrentmac.net",
    ) -> None:
        super().__init__(base_url)

    def _extract_downloads(self, detail_html: bytes) -> list[dict]:
        """Réutilise l'extraction stricte du fichier torrent."""
        downloads = []
        seen = set()

        try:
            torrent_url = extract_torrent_url(
                detail_html, self.base_url + "/"
            )
        except ValueError:
            torrent_url = None

        if torrent_url:
            downloads.append({
                "label": "torrent",
                "url": torrent_url,
                "kind": "torrent",
            })
            seen.add(torrent_url)

        tree = self._parse(detail_html)
        for anchor in tree.xpath("//a[@href]"):
            href = anchor.get("href") or ""
            text = " ".join(anchor.text_content().split())
            url = urljoin(self.base_url + "/", href)
            low = (href + " " + text).casefold()

            if url in seen:
                continue

            label = None
            if "rapidgator" in low:
                label = "rapidgator"
            elif "nitroflare" in low:
                label = "nitroflare"
            elif "download" in low and "torrent" not in low:
                label = text or "download"

            if label:
                seen.add(url)
                downloads.append({
                    "label": label,
                    "url": url,
                    "kind": "hoster",
                })

        return downloads

    def search(self, app_name: str) -> dict:
        # Version finale séparée par un espace retirée : « Bartender 6 » doit
        # trouver « Bartender 7.0.4 » (« Things3 » reste inchangé).
        query = re.sub(r"\s+[vV]?\d+(?:\.\d+)*$", "", app_name).strip()
        return self._search_verified(query or app_name)
