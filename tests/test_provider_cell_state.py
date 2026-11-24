"""États par cellule provider, entrées compactes et meilleure version."""

import pytest

from app.ui.table_model import (
    ApplicationTableModel,
    best_version,
    compact_entries,
    provider_cell_state,
)
from PySide6.QtCore import Qt


def row(version="1.0", **by_provider):
    return {
        "name": "Example",
        "path": "/Applications/Example.app",
        "version": version,
        "by_provider": by_provider,
    }


def test_missing_provider_key_is_pending():
    assert provider_cell_state(row(), "torrentmac")[0] == "pending"


def test_error_status_carries_error_name():
    r = row(torrentmac={"status": "error", "error": "Timeout"})
    assert provider_cell_state(r, "torrentmac") == ("error", "Timeout")


def test_no_latest_version_is_not_found():
    r = row(torrentmac={"status": "not_found", "latest_version": None})
    assert provider_cell_state(r, "torrentmac")[0] == "not_found"


@pytest.mark.parametrize(
    "latest, expected",
    [
        ("2.0", "available"),
        ("1.0", "current"),
        ("1.0.0", "current"),
        ("0.9", "current"),
        ("2.0-beta", "current"),
    ],
)
def test_version_comparison(latest, expected):
    r = row(torrentmac={"status": "found", "latest_version": latest})
    assert provider_cell_state(r, "torrentmac")[0] == expected


def test_non_numeric_installed_version_is_not_available():
    r = row("unknown", torrentmac={"latest_version": "2.0"})
    assert provider_cell_state(r, "torrentmac")[0] == "current"


def test_user_role_exposes_state_and_keeps_existing_keys():
    model = ApplicationTableModel()
    model.set_provider_columns(["torrentmac", "github"])
    model.add_rows([
        row(torrentmac={
            "latest_version": "2.0",
            "update_url": "https://example.org/page",
        })
    ])

    first = model.data(model.index(0, 3), Qt.UserRole)
    second = model.data(model.index(0, 4), Qt.UserRole)

    assert first["state"] == "available"
    assert first["display_value"] == "2.0"
    assert first["version"] == "2.0"
    assert first["clickable"] is True
    assert second["state"] == "pending"
    tip = model.data(model.index(0, 3), Qt.ToolTipRole)
    assert "Version 2.0 disponible sur TorrentMac" in tip
    assert "cliquer pour ouvrir la page" in tip


def test_error_tooltip_contains_error_name():
    model = ApplicationTableModel()
    model.set_provider_columns(["torrentmac"])
    model.add_rows([
        row(torrentmac={"status": "error", "error": "HTTPError"})
    ])
    assert "HTTPError" in model.data(model.index(0, 3), Qt.ToolTipRole)


def test_compact_entries_only_strictly_newer_sources():
    r = row(
        "1.0",
        torrentmac={
            "latest_version": "2.0",
            "update_url": "https://example.org/tm",
        },
        github={"latest_version": "1.0"},
        homebrew={"latest_version": "3.0", "update_url": "javascript:x"},
    )
    entries = compact_entries(r, {"torrentmac": "TorrentMac"})

    assert [(e["label"], e["version"], e["url"]) for e in entries] == [
        ("TorrentMac", "2.0", "https://example.org/tm"),
        ("Homebrew", "3.0", None),
    ]
    assert best_version(entries) == "3.0"


def test_compact_entries_include_available_official_version():
    r = row(
        "1.0",
        torrentmac={"latest_version": "1.5"},
    )
    r["build_version"] = "100"
    r["official_update"] = {
        "status": "available",
        "installed_version": "1.0",
        "installed_build": "100",
        "latest_version": "2.0",
        "latest_build": "200",
    }
    entries = compact_entries(r)

    assert [e["label"] for e in entries] == ["TorrentMac", "Officiel"]
    assert best_version(entries) == "2.0"


def test_best_version_is_numeric_not_lexicographic():
    entries = [
        {"label": "A", "version": "9.0", "url": None},
        {"label": "B", "version": "10.0", "url": None},
    ]
    assert best_version(entries) == "10.0"
    assert best_version([]) is None


def test_no_entries_when_nothing_is_newer():
    assert compact_entries(row(torrentmac={"latest_version": "1.0"})) == []
