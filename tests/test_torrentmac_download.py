"""Tests du vrai lien torrent et du refus des fausses réponses."""

import pytest

from app.core.torrentmac_download import (
    extract_torrent_url,
    validate_torrent,
    validate_url,
)
from app.core.providers.torrentmac import TorrentMacProvider

PAGE = "https://www.torrentmac.net/appcleaner-3-6-7/"
TORRENT = (
    "https://www.torrentmac.net/wp-content/uploads/"
    "tr_files/2022/AppCleaner_3.6.7_Torrentmac.net.zip.torrent"
)


def valid_torrent():
    return (
        b"d4:infod6:lengthi1e4:name4:test"
        b"12:piece lengthi16384e6:pieces20:"
        + b"x" * 20
        + b"ee"
    )


def test_download_torrent_link_is_selected():
    content = (
        '<article><a href="/other-app/">Other TorrentMac page</a>'
        f'<a href="{TORRENT}">Download Torrent</a></article>'
    ).encode()

    assert extract_torrent_url(content, PAGE) == TORRENT


def test_hostname_does_not_make_a_page_a_torrent():
    content = (
        '<article><a href="https://www.torrentmac.net/other-app/">'
        "Download</a></article>"
    ).encode()

    with pytest.raises(ValueError, match="Aucun"):
        extract_torrent_url(content, PAGE)


def test_torrent_outside_article_is_not_selected():
    content = (
        f'<aside><a href="{TORRENT}">Download Torrent</a></aside>'
        "<article><p>No download</p></article>"
    ).encode()

    with pytest.raises(ValueError):
        extract_torrent_url(content, PAGE)


def test_multiple_distinct_torrents_are_not_guessed():
    content = (
        '<article><a href="/a.torrent">Download Torrent</a>'
        '<a href="/b.torrent">Download Torrent</a></article>'
    ).encode()

    with pytest.raises(ValueError, match="Plusieurs"):
        extract_torrent_url(content, PAGE)


@pytest.mark.parametrize(
    "url",
    [
        "http://www.torrentmac.net/a.torrent",
        "https://www.torrentmac.net.evil.example/a.torrent",
        "https://example.org/a.torrent",
        "file:///tmp/a.torrent",
    ],
)
def test_unexpected_destination_is_rejected(url):
    with pytest.raises(ValueError):
        validate_url(url)


def test_valid_bencode_metainfo_is_accepted():
    validate_torrent(valid_torrent())


@pytest.mark.parametrize(
    "content",
    [
        b"<html>Access denied</html>",
        b"PK\x03\x04not-a-torrent",
        b"d4:infodee",
        valid_torrent()[:-1],
        valid_torrent() + b"extra",
    ],
)
def test_invalid_or_non_torrent_response_is_rejected(content):
    with pytest.raises(ValueError):
        validate_torrent(content)


def test_provider_no_longer_classifies_all_site_links_as_torrents():
    provider = TorrentMacProvider()
    content = (
        '<article><a href="/another-app/">TorrentMac page</a>'
        f'<a href="{TORRENT}">Download Torrent</a></article>'
    ).encode()

    try:
        result = provider._extract_downloads(content)
    finally:
        provider.session.close()

    torrents = [
        item for item in result if item["kind"] == "torrent"
    ]
    assert torrents == [{
        "label": "torrent",
        "url": TORRENT,
        "kind": "torrent",
    }]
