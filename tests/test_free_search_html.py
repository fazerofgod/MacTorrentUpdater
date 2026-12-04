"""Recherche libre (search_results) des providers HTML, sans réseau."""

import pytest
import requests

from app.core.providers.base import BaseProvider, FreeSearchError
from app.core.providers.custom import CustomSiteProvider
from app.core.providers.macappdownload import MacAppDownloadProvider
from app.core.providers.torrentmac import TorrentMacProvider
from app.core.scraper import MultiProviderScraper

TM = "https://www.torrentmac.net"
MAD = "https://macappdownload.com"
TORRENT = f"{TM}/wp-content/uploads/tr_files/2026/Mole_1.21.0.zip.torrent"


def listing(*items):
    body = "".join(
        f'<article><header><h2 class="entry-title">'
        f'<a href="{href}">{title}</a></h2></header></article>'
        for title, href in items
    )
    return f"<html><body>{body}</body></html>".encode()


def article(title):
    return (
        '<html><body><article>'
        f'<h1 class="single-title post-title">{title}</h1>'
        f'<a href="{TORRENT}">Download Torrent</a>'
        '</article></body></html>'
    ).encode()


def appked(*rows):
    body = "".join(
        '<li class="row"><a class="row-name" href="%s">'
        '<span class="row-name-text">%s</span>'
        '<span class="row-ver-tag">%s</span></a></li>' % (h, n, v)
        for n, v, h in rows
    )
    return (
        f'<html><body><ul class="index">{body}</ul></body></html>'
    ).encode()


@pytest.fixture
def tm():
    provider = TorrentMacProvider()
    yield provider
    provider.session.close()


def serve(provider, page, final=None):
    calls = []

    def fake(url):
        calls.append(url)
        return page, final or url

    provider._get_page_final = fake
    return calls


def test_flags():
    assert TorrentMacProvider.supports_free_search is True
    assert MacAppDownloadProvider.supports_free_search is True
    assert BaseProvider.supports_free_search is False


def test_multiple_results_no_product_filter(tm):
    calls = serve(
        tm,
        listing(
            ("Mole 1.21.0 for Mac", f"{TM}/mole-1-21-0/"),
            ("Totally Other App 3.2 macOS", "/other-3-2/"),
            ("Some Tool", "/some-tool/"),
        ),
    )

    hits = tm.search_results("mole")

    assert len(calls) == 1 and calls[0] == tm.search_url("mole")
    assert [h["title"] for h in hits] == [
        "Mole 1.21.0 for Mac",
        "Totally Other App 3.2 macOS",
        "Some Tool",
    ]
    assert [h["version"] for h in hits] == ["1.21.0", "3.2", ""]
    assert hits[1]["page_url"] == f"{TM}/other-3-2/"
    first = hits[0]
    assert first["provider"] == "torrentmac"
    assert first["torrent_url"] is None and first["downloads"] == []
    assert first["size"] is None and first["seeders"] is None
    assert first["guid"] == first["page_url"]


def test_empty_page_and_blank_query(tm):
    calls = serve(tm, b"<html><body></body></html>")
    assert tm.search_results("zzz") == []
    assert tm.search_results("   ") == []
    assert len(calls) == 1


def test_single_article_redirect(tm):
    final = f"{TM}/mole-1-21-0/"
    serve(tm, article("Mole 1.21.0 for Mac"), final)

    hits = tm.search_results("mole")

    assert len(hits) == 1
    hit = hits[0]
    assert hit["page_url"] == final
    assert hit["title"] == "Mole 1.21.0 for Mac"
    assert hit["version"] == "1.21.0"
    assert hit["torrent_url"] == TORRENT
    assert hit["downloads"][0]["kind"] == "torrent"


def test_redirect_to_search_or_home_is_not_an_article(tm):
    page = listing(("A 1.0", "/a-1-0/"))
    for final in (f"{TM}/?s=mole&paged=1", f"{TM}/"):
        serve(tm, page, final)
        hits = tm.search_results("mole")
        assert [h["page_url"] for h in hits] == [f"{TM}/a-1-0/"]


def test_foreign_host_links_dropped(tm):
    serve(
        tm,
        listing(
            ("Evil 1.0", "https://www.torrentmac.net.evil.example/x/"),
            ("Plain 1.0", "http://www.torrentmac.net/plain/"),
            ("Good 2.0", "/good-2-0/"),
        ),
    )
    hits = tm.search_results("x")
    assert [h["page_url"] for h in hits] == [f"{TM}/good-2-0/"]


def test_duplicate_urls_deduped(tm):
    serve(
        tm,
        listing(
            ("App 1.0", "/app/"),
            ("App 1.0 again", "/app/#comments"),
            ("Other 2.0", "/other/"),
        ),
    )
    hits = tm.search_results("app")
    assert [h["page_url"] for h in hits] == [f"{TM}/app/", f"{TM}/other/"]
    assert hits[0]["title"] == "App 1.0"


def test_limit_respected(tm):
    serve(tm, listing(*((f"App {i}.0", f"/app-{i}/") for i in range(1, 8))))
    assert len(tm.search_results("app", limit=3)) == 3
    assert len(tm.search_results("app", limit=0)) == 1
    assert len(tm.search_results("app")) == 7


def test_error_is_sanitized(tm):
    secret = "https://www.torrentmac.net/?s=mole&token=SECRET"

    def boom(url):
        raise requests.ConnectionError(f"failed {secret}")

    tm._get_page_final = boom
    with pytest.raises(FreeSearchError) as info:
        tm.search_results("mole")
    assert info.value.reason == "ConnectionError"
    assert "SECRET" not in str(info.value)
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__

    response = requests.Response()
    response.status_code = 403

    def forbidden(url):
        raise requests.HTTPError(secret, response=response)

    tm._get_page_final = forbidden
    with pytest.raises(FreeSearchError) as info:
        tm.search_results("mole")
    assert info.value.reason == "HTTP 403"

    def foreign(url):
        raise ValueError(secret)

    tm._get_page_final = foreign
    with pytest.raises(FreeSearchError) as info:
        tm.search_results("mole")
    assert "SECRET" not in info.value.reason


def test_macappdownload_listing_and_foreign_link():
    provider = MacAppDownloadProvider()
    try:
        page = appked(
            ("Adobe Audition 2026", "v26.3.0", "/adobe-audition-2026/"),
            ("Adobe Photoshop 2026", "v27.6.0", "/adobe-photoshop-2026/"),
            ("Evil", "v1.0", "https://evil.example/x/"),
            ("Adobe Audition 2026", "v26.3.0", "/adobe-audition-2026/"),
        )
        calls = serve(provider, page)

        hits = provider.search_results("adobe")

        assert len(calls) == 1 and "/search/?q=adobe" in calls[0]
        assert [h["page_url"] for h in hits] == [
            f"{MAD}/adobe-audition-2026/",
            f"{MAD}/adobe-photoshop-2026/",
        ]
        assert [h["version"] for h in hits] == ["26.3.0", "27.6.0"]
        assert hits[0]["title"] == "Adobe Audition 2026 26.3.0"
        assert hits[0]["provider"] == "macappdownload"
    finally:
        provider.session.close()


def test_macappdownload_search_url_is_not_an_article():
    provider = MacAppDownloadProvider()
    try:
        final = f"{MAD}/search/?q=adobe&page=2"
        serve(provider, appked(("A", "v1.0", "/a/")), final)
        hits = provider.search_results("adobe")
        assert [h["page_url"] for h in hits] == [f"{MAD}/a/"]
    finally:
        provider.session.close()


def test_search_free_includes_torrentmac_hits(tm):
    serve(tm, listing(("Mole 1.21.0 for Mac", "/mole-1-21-0/")))
    scraper = MultiProviderScraper(providers=[tm])
    result = scraper.search_free("mole")

    assert result["errors"] == {}
    assert result["skipped"] == []
    assert [h["page_url"] for h in result["hits"]] == [
        f"{TM}/mole-1-21-0/"
    ]


def test_search_free_reports_sanitized_error(tm):
    def boom(url):
        raise requests.ConnectionError("https://x/?apikey=SECRET")

    tm._get_page_final = boom
    scraper = MultiProviderScraper(providers=[tm])
    result = scraper.search_free("mole")
    assert result["hits"] == []
    assert result["errors"] == {"torrentmac": "ConnectionError"}


def test_custom_site_provider_unaffected():
    provider = CustomSiteProvider({
        "name": "site",
        "label": "Site",
        "search_url": "https://example.org/?s={query}",
        "result_xpath": "//a[@href]",
    })
    try:
        assert provider.supports_free_search is False
        with pytest.raises(NotImplementedError):
            provider.search_results("x")
    finally:
        provider.session.close()
