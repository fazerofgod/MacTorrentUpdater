"""Provider MacAppDownload avec sélection conservatrice des résultats."""

from urllib.parse import urljoin, urlsplit

from app.core.providers.base import BaseProvider


def _has_class(name: str) -> str:
    return f"contains(concat(' ', normalize-space(@class), ' '), ' {name} ')"


class MacAppDownloadProvider(BaseProvider):
    """macappdownload.com (gabarit « Appked »).

    Recherche : /search/?q={query}. Chaque résultat est un li.row avec le
    nom (.row-name-text), la version (.row-ver-tag) et le lien (a.row-name).
    """

    name = "macappdownload"
    label = "MacAppDownload"
    supports_free_search = True
    search_path = "/search/?q={query}"
    default_structure = {
        "item_xpath": f"//ul[{_has_class('index')}]/li[{_has_class('row')}]",
        "name_xpath": f".//span[{_has_class('row-name-text')}]",
        "version_xpath": f".//span[{_has_class('row-ver-tag')}]",
        "link_xpath": f".//a[{_has_class('row-name')}]",
    }
    detail_title_xpath = (
        f"//h1[{_has_class('app-hero-title')}]"
        " | //article//h1"
        " | //h1[contains(@class, 'entry-title')]"
        " | //h1[contains(@class, 'post-title')]"
    )

    def __init__(
        self,
        base_url: str = "https://macappdownload.com",
    ) -> None:
        super().__init__(base_url)

    def _extract_downloads(self, detail_html: bytes) -> list[dict]:
        tree = self._parse(detail_html)
        downloads = []
        seen = set()

        # Appked : les boutons de la version courante sont a.dl-btn ; les
        # liens « history-dl-link » concernent des versions plus anciennes.
        anchors = tree.xpath(f"//a[@href][{_has_class('dl-btn')}]")
        for anchor in anchors or tree.xpath("//a[@href]"):
            href = anchor.get("href") or ""
            text = " ".join(anchor.text_content().split())
            url = urljoin(self.base_url + "/", href)

            try:
                parsed = urlsplit(url)
            except ValueError:
                continue

            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or url in seen
            ):
                continue

            low = (href + " " + text).casefold()
            if parsed.path.casefold().endswith(".torrent"):
                label, kind = "torrent", "torrent"
            elif "rapidgator" in low:
                label, kind = "rapidgator", "hoster"
            elif "nitroflare" in low:
                label, kind = "nitroflare", "hoster"
            elif "download" in low:
                label, kind = text or "download", "hoster"
            else:
                continue

            seen.add(url)
            downloads.append({
                "label": label,
                "url": url,
                "kind": kind,
            })

        return downloads

    def search(self, app_name: str) -> dict:
        return self._search_verified(app_name)
