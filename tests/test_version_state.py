"""Tests des états communs, conflits et cellules sans résultat."""

from copy import deepcopy

from PySide6.QtCore import Qt

from app.core.version_utils import evaluate_version_state
from app.ui import theme
from app.ui.provider_cell_delegate import version_presentation
from app.ui.table_model import ApplicationTableModel


def row(status="current", version="3.7.0"):
    return {
        "name": "Example",
        "path": "/Applications/Example.app",
        "version": version,
        "build_version": "4485",
        "official_update": {
            "source": "sparkle",
            "status": status,
            "installed_version": version,
            "installed_build": "4485",
            "latest_version": "3.7.0",
            "latest_build": "4485",
        },
    }


def test_current_label_is_preserved():
    text, color = version_presentation(row())
    assert text == "3.7.0 · À jour ✓"
    assert color == theme.STATE_STYLES["current"]["fg"]


def test_official_update_label_is_preserved():
    text, color = version_presentation(row("available", "3.6.8"))
    assert text == "3.6.8  →  3.7.0"
    assert "✓" not in text


def test_newer_provider_removes_green_check():
    app = row()
    app["by_provider"] = {
        "torrentmac": {"latest_version": "3.8.0"}
    }

    state = evaluate_version_state(app)
    text, color = version_presentation(app)

    assert state["status"] == "conflict"
    assert state["is_current"] is False
    assert state["has_update"] is True
    assert "✓" not in text
    assert "contradictoires" in text


def test_provider_alone_never_confirms_current():
    app = row()
    del app["official_update"]
    app["by_provider"] = {
        "torrentmac": {"latest_version": "3.7.0"}
    }
    assert evaluate_version_state(app)["is_current"] is False


def test_prerelease_is_not_compared_by_extracting_digits():
    app = row(version="160.0a1")
    app["by_provider"] = {
        "torrentmac": {"latest_version": "160.0"}
    }
    assert evaluate_version_state(app)["has_provider_update"] is False


def test_numeric_versions_ignore_trailing_zeros():
    app = row(version="3.7")
    app["by_provider"] = {
        "torrentmac": {"latest_version": "3.7.0"}
    }
    assert evaluate_version_state(app)["has_provider_update"] is False


def test_old_build_cannot_confirm_current():
    app = row()
    app["official_update"]["installed_build"] = "1"
    assert evaluate_version_state(app)["status"] == "stale"
    assert "✓" not in version_presentation(app)[0]


def test_state_does_not_modify_input():
    app = row()
    before = deepcopy(app)
    evaluate_version_state(app)
    assert app == before


def test_empty_provider_cell_is_na_and_not_clickable():
    model = ApplicationTableModel()
    model.set_provider_columns(["torrentmac"])
    model.add_rows([row()])

    index = model.index(0, 3)
    assert model.data(index) == "n/a"
    assert model.data(index, Qt.UserRole)["clickable"] is False
    assert model.data(index, Qt.TextAlignmentRole) == Qt.AlignCenter


def test_download_button_does_not_use_another_provider():
    app = row()
    app["by_provider"] = {
        "macappdownload": {
            "torrent_url": "https://example.org/file.torrent",
            "update_url": "https://example.org/page/",
        }
    }
    model = ApplicationTableModel()
    model.add_rows([app])

    index = model.index(0, model.torrent_column)
    assert model.data(index) == "n/a"
    assert model.data(index, Qt.UserRole)["links"] == []


def test_torrentmac_button_requires_a_valid_page():
    app = row()
    app["by_provider"] = {
        "torrentmac": {
            "torrent_url": "https://www.torrentmac.net/file.torrent",
            "update_url": "https://example.org/wrong-page/",
        }
    }
    model = ApplicationTableModel()
    model.add_rows([app])

    assert model.rows[0]["torrent_links"] == []


def test_valid_torrentmac_download_stays_available():
    app = row()
    app["by_provider"] = {
        "torrentmac": {
            "torrent_url": "https://www.torrentmac.net/file.torrent",
            "update_url": "https://www.torrentmac.net/example/",
        }
    }
    model = ApplicationTableModel()
    model.add_rows([app])

    assert len(model.rows[0]["torrent_links"]) == 1
