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
        return search_page if "?s=" in url else detail_page

    monkeypatch.setattr(provider, "_get_page", fake_get)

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
        "_get_page",
        lambda url: (
            search_page
            if "?s=" in url
            else b"<article><h1>Tidy Up 6.0.10</h1></article>"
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
