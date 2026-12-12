"""Tests du matching des providers sans réseau."""

from html import escape

import pytest
from lxml import html

from app.core.providers.base import match_title, select_candidate
from app.core.providers.torrentmac import TorrentMacProvider


@pytest.mark.parametrize(
    ("query", "title", "expected"),
    [
        ("Mp3tag", "Mp3tag 1.14.1", "1.14.1"),
        ("Mp3tag", "Tidy Up 6.0.10", None),
        ("Firefox", "Firefox Nightly 160.0", None),
        ("Firefox", "Firefox 145.0", "145.0"),
        ("Firefox Nightly", "Firefox 145.0", None),
        ("AppCleaner", "AppCleaner 3.6.7", "3.6.7"),
        ("App Cleaner", "AppCleaner 3.6.7", "3.6.7"),
        ("Bartender 6", "Bartender 6.6.2", "6.6.2"),
        ("Bartender 6", "Bartender 5.4.0", None),
        ("Gemini 2", "Gemini 2.9.11", "2.9.11"),
        ("Example", "Example Pro 2.0", None),
        ("Example Pro", "Example 2.0", None),
        ("Example", "Example 2.0 beta", None),
        ("Example", "Example 2.0 macOS", "2.0"),
        ("1Password", "1Password 8.12.0", "8.12.0"),
        ("Example", "Unrelated Example Tool 2.0", None),
    ],
)
def test_product_and_edition_are_checked(query, title, expected):
    assert match_title(title, query) == expected


def test_highest_recognized_version_is_selected():
    tree = html.fromstring(
        '<div><a href="/older/">Example 2.9</a>'
        '<a href="/newer/">Example 2.10</a></div>'
    )

    result = select_candidate(
        tree.xpath("//a"),
        "Example",
        "https://example.org",
        lambda url: url,
    )

    assert result["version"] == "2.10"
    assert result["url"] == "https://example.org/newer/"


def test_distinct_pages_for_same_version_are_ambiguous():
    tree = html.fromstring(
        '<div><a href="/first/">Example 2.0</a>'
        '<a href="/second/">Example 2.0</a></div>'
    )

    assert select_candidate(
        tree.xpath("//a"),
        "Example",
        "https://example.org",
        lambda url: url,
    ) is None


@pytest.mark.parametrize("provider_class", [TorrentMacProvider])
def test_provider_skips_wrong_first_result(provider_class, monkeypatch):
    provider = provider_class()

    search_page = b"""
    <div class="post-inner">
      <article><header><h2 class="post-title entry-title">
        <a href="/wrong/">Tidy Up 6.0.10</a>
      </h2></header></article>
      <article><header><h2 class="post-title entry-title">
        <a href="/correct/"><span>Mp3tag</span> 1.14.1</a>
      </h2></header></article>
    </div>
    """
    detail_page = b"<article><h1>Mp3tag 1.14.1</h1></article>"

    def fake_get(url):
        return (search_page if "?s=" in url else detail_page), url

    monkeypatch.setattr(provider, "_get_page_final", fake_get)

    try:
        result = provider.search("Mp3tag")
    finally:
        provider.session.close()

    assert result["latest_version"] == "1.14.1"
    assert result["update_url"].endswith("/correct/")


@pytest.mark.parametrize("provider_class", [TorrentMacProvider])
def test_incoherent_detail_page_is_rejected(provider_class, monkeypatch):
    provider = provider_class()
    search_page = """
    <div class="post-inner">
      <article><header><h2 class="post-title entry-title">
        <a href="/candidate/">{title}</a>
      </h2></header></article>
    </div>
    """.format(title=escape("Mp3tag 1.14.1")).encode()

    monkeypatch.setattr(
        provider,
        "_get_page_final",
        lambda url: (
            (
                search_page
                if "?s=" in url
                else b"<article><h1>Tidy Up 6.0.10</h1></article>"
            ),
            url,
        ),
    )

    try:
        result = provider.search("Mp3tag")
    finally:
        provider.session.close()

    assert result["latest_version"] is None
    assert result["update_url"] is None


def test_external_provider_page_is_rejected():
    provider = TorrentMacProvider()
    try:
        with pytest.raises(ValueError):
            provider._validate_page_url(
                "https://www.torrentmac.net.evil.example/app/"
            )
    finally:
        provider.session.close()


MOLE_URL = "https://www.torrentmac.net/mole-1-21-0/"
MOLE_TORRENT = (
    "https://www.torrentmac.net/wp-content/uploads/"
    "tr_files/2026/Mole_1.21.0_Torrentmac.net.zip.torrent"
)
OLDER_VERSIONS_OVERRIDE = {
    "item_xpath": (
        "//table[contains(concat(' ', normalize-space(@class), ' '),"
        " ' tm-older-versions__table ')]/tbody/tr"
    ),
    "name_xpath": (
        ".//a[contains(concat(' ', normalize-space(@class), ' '),"
        " ' tm-older-versions__link ')]"
    ),
}


def _detail_page(
    title: str,
    latest: str = "Mole v1.21.0",
    older: str = "Mole v1.20.1",
    older_href: str = "/mole-1-20-1/",
) -> bytes:
    return (
        '<html><body><article>'
        f'<h1 class="single-title post-title">{title}</h1>'
        f'<a href="{MOLE_TORRENT}">Download Torrent</a>'
        '<table class="tm-older-versions__table"><tbody>'
        '<tr class="is-latest is-current"><td>'
        '<span class="tm-older-versions__version">'
        f'<span class="tm-older-versions__name">{latest}</span>'
        '</span></td></tr>'
        f'<tr><td><a class="tm-older-versions__link" href="{older_href}">'
        f'{older}</a></td></tr>'
        '</tbody></table></article></body></html>'
    ).encode()


def _search_mole(monkeypatch, pages, override=None):
    """Recherche 'Mole' avec _get_page_final simulé (url -> (page, finale))."""
    provider = TorrentMacProvider()
    if override:
        provider.apply_override(override)
    monkeypatch.setattr(provider, "_get_page_final", lambda url: pages[url])
    try:
        return provider, provider.search("Mole")
    finally:
        provider.session.close()


@pytest.mark.parametrize("override", [None, OLDER_VERSIONS_OVERRIDE])
def test_single_result_redirect_uses_detail_page(monkeypatch, override):
    search_url = TorrentMacProvider().search_url("Mole")
    pages = {search_url: (_detail_page("Mole 1.21.0 for Mac"), MOLE_URL)}

    _, result = _search_mole(monkeypatch, pages, override)

    assert result["status"] == "found"
    assert result["latest_version"] == "1.21.0"
    assert result["update_url"] == MOLE_URL
    assert result["torrent_url"] == MOLE_TORRENT


@pytest.mark.parametrize("override", [None, OLDER_VERSIONS_OVERRIDE])
def test_redirect_to_another_app_is_not_accepted(monkeypatch, override):
    search_url = TorrentMacProvider().search_url("Mole")
    other = "https://www.torrentmac.net/tidy-up-6-0-10/"
    page = _detail_page(
        "Tidy Up 6.0.10 for Mac",
        latest="Tidy Up v6.0.10",
        older="Tidy Up v6.0.9",
        older_href="/tidy-up-6-0-9/",
    )
    pages = {search_url: (page, other)}

    _, result = _search_mole(monkeypatch, pages, override)

    assert result["latest_version"] is None
    assert result["update_url"] is None


def test_redirect_to_search_page_is_not_a_single_result():
    provider = TorrentMacProvider()
    try:
        page = _detail_page("Mole 1.21.0 for Mac")
        search_url = provider.search_url("Mole")
        for final in (
            "https://www.torrentmac.net/?s=Mole&paged=1",
            "https://www.torrentmac.net/",
        ):
            assert provider._single_result_candidate(
                page, final, search_url, "Mole"
            ) is None
        assert provider._single_result_candidate(
            page, search_url, search_url, "Mole"
        ) is None
    finally:
        provider.session.close()


def test_search_without_result_is_not_found(monkeypatch):
    provider = TorrentMacProvider()
    search_url = provider.search_url("zzzxxqq")
    page = b"<html><body><div class='post-inner'></div></body></html>"
    monkeypatch.setattr(
        provider, "_get_page_final", lambda url: (page, search_url)
    )
    try:
        result = provider.search("zzzxxqq")
    finally:
        provider.session.close()

    assert result["status"] == "not_found"
    assert result["latest_version"] is None


@pytest.mark.parametrize(
    ("name", "queried"),
    [
        ("Bartender 6", "Bartender"),
        ("Foo v2.1", "Foo"),
        ("Things3", "Things3"),
        ("6", "6"),
    ],
)
def test_torrentmac_strips_trailing_version_from_query(name, queried):
    provider = TorrentMacProvider()
    seen = []
    provider._search_verified = lambda q: seen.append(q)
    provider.search(name)
    provider.session.close()
    assert seen == [queried]
