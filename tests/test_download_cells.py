"""Tests des téléchargements et des sous-titres, sans réseau."""

from app.ui.provider_cell_delegate import version_presentation
from app.ui.table_model import (
    ApplicationTableModel,
    safe_link,
    torrent_links,
)
from PySide6.QtCore import Qt


def test_unsafe_link_is_rejected():
    assert safe_link("javascript:alert(1)") is None
    assert safe_link("file:///etc/passwd") is None


def test_web_link_is_accepted():
    assert safe_link("https://example.org/app") == "https://example.org/app"


def test_magnet_requires_explicit_permission():
    url = "magnet:?xt=urn:btih:0123456789abcdef"
    assert safe_link(url) is None
    assert safe_link(url, allow_magnet=True) == url


def test_duplicate_torrent_links_are_grouped():
    url = "https://example.org/app.torrent"
    row = {
        "torrent_url": url,
        "by_provider": {
            "torrentmac": {
                "torrent_url": url,
                "downloads": [{"kind": "torrent", "url": url}],
            }
        },
    }
    assert torrent_links(row) == [
        {"provider": "torrentmac", "url": url}
    ]


def test_distinct_torrent_sources_are_preserved():
    row = {
        "by_provider": {
            "first": {"torrent_url": "https://example.org/a.torrent"},
            "second": {"torrent_url": "https://example.org/b.torrent"},
        }
    }
    assert len(torrent_links(row)) == 2


def test_download_column_is_last():
    model = ApplicationTableModel()
    model.set_provider_columns(["torrentmac", "macappdownload"])

    assert model.torrent_column == model.columnCount() - 1
    assert model.headerData(
        model.torrent_column, Qt.Horizontal
    ) == "Téléchargements"


def test_unknown_version_diagnostic_is_not_shown_under_name():
    row = {
        "version": "1.0",
        "build_version": "100",
        "official_update": {
            "status": "unknown",
            "installed_version": "1.0",
            "installed_build": "100",
            "reason": "Aucun flux déclaré",
        },
    }
    text, color = version_presentation(row)
    assert text == "1.0"


def test_current_version_has_explicit_label():
    row = {
        "version": "1.0",
        "build_version": "100",
        "official_update": {
            "status": "current",
            "installed_version": "1.0",
            "installed_build": "100",
        },
    }
    text, color = version_presentation(row)
    assert "À jour" in text
    assert "✓" in text
