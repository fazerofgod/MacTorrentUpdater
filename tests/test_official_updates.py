"""Tests de l'intégration officielle sans réseau ni données utilisateur."""

from copy import deepcopy

import pytest
from PySide6.QtCore import QCoreApplication, Qt

from app.core.cache_manager import CacheManager
from app.core.installation_identity import installation_id
from app.ui.filter_model import ApplicationFilterModel
from app.ui.table_model import ApplicationTableModel
from app.ui.workers import ScanWorker, UpdateWorker


@pytest.fixture(scope="module")
def qt_app():
    app = QCoreApplication.instance() or QCoreApplication([])
    yield app


def app_row(tmp_path):
    return {
        "name": "Example",
        "display_name": "Example Desktop",
        "path": str(tmp_path / "Example.app"),
        "version": "1.0",
        "build_version": "100",
    }


def available(app):
    return {
        "source": "sparkle",
        "status": "available",
        "latest_version": "2.0",
        "latest_build": "200",
        "reason": "",
    }


class FakeScraper:
    def search(self, name):
        return {
            "latest_version": "9.0",
            "by_provider": {
                "example": {
                    "latest_version": "9.0",
                    "update_url": "https://example.org/",
                }
            },
        }


class FakeScanner:
    def __init__(self, row):
        self.row = row

    def scan_apps(self):
        return {installation_id(self.row): deepcopy(self.row)}


def test_scan_stores_official_separately(tmp_path, qt_app):
    row = app_row(tmp_path)
    cache = CacheManager(str(tmp_path / "cache.json"))
    worker = ScanWorker(
        FakeScanner(row),
        FakeScraper(),
        cache,
        official_checker=available,
    )

    worker.run()
    saved = cache.load()[installation_id(row)]

    assert saved["latest_version"] == "9.0"
    assert saved["official_update"]["latest_version"] == "2.0"
    assert saved["official_update"]["installed_build"] == "100"
    assert saved["official_update"]["checked_at"]


def test_scan_checks_official_even_on_provider_cache_hit(tmp_path, qt_app):
    row = app_row(tmp_path)
    cache = CacheManager(str(tmp_path / "cache.json"))
    cache.save({
        installation_id(row): {**row, "latest_version": "8.0"}
    })
    calls = []

    def checker(app):
        calls.append(app["path"])
        return available(app)

    worker = ScanWorker(
        FakeScanner(row),
        FakeScraper(),
        cache,
        official_checker=checker,
    )
    worker.run()

    assert calls == [row["path"]]
    assert cache.load()[installation_id(row)]["latest_version"] == "8.0"


def test_checker_error_does_not_remove_provider_result(tmp_path, qt_app):
    row = app_row(tmp_path)
    cache = CacheManager(str(tmp_path / "cache.json"))

    def broken_checker(app):
        raise RuntimeError("simulated failure")

    worker = UpdateWorker(
        FakeScraper(), cache, [row], official_checker=broken_checker
    )
    worker.run()
    saved = cache.load()[installation_id(row)]

    assert saved["official_update"]["status"] == "error"
    assert saved["latest_version"] == "9.0"


def test_model_keeps_display_name_and_provider_positions(tmp_path, qt_app):
    model = ApplicationTableModel()
    model.set_provider_columns(["example"])
    model.add_rows([app_row(tmp_path)])

    assert model.data(model.index(0, 1)) == "Example Desktop"
    assert model.official_column == 4
    assert model.data(model.index(0, 3), Qt.UserRole)["kind"] == "provider_cell"
    assert model.data(model.index(0, 4), Qt.UserRole)["kind"] == "official_version"


def test_official_update_is_visible_to_update_filter(tmp_path, qt_app):
    row = app_row(tmp_path)
    row["official_update"] = {
        **available(row),
        "installed_version": row["version"],
        "installed_build": row["build_version"],
    }
    model = ApplicationTableModel()
    model.add_rows([row])

    proxy = ApplicationFilterModel()
    proxy.setSourceModel(model)
    proxy.set_update_only(True)

    assert model.rows[0]["has_official_update"] is True
    assert proxy.rowCount() == 1


def test_unknown_official_result_is_not_an_update(tmp_path, qt_app):
    row = app_row(tmp_path)
    row["official_update"] = {
        "status": "unknown",
        "installed_version": row["version"],
        "installed_build": row["build_version"],
    }
    model = ApplicationTableModel()
    model.add_rows([row])

    assert model.rows[0]["has_update"] is False
    assert model.data(model.index(0, model.official_column)) == "Non déterminée"


def test_result_for_old_build_is_not_reported_available(tmp_path, qt_app):
    row = app_row(tmp_path)
    row["official_update"] = {
        **available(row),
        "installed_version": row["version"],
        "installed_build": "99",
    }
    model = ApplicationTableModel()
    model.add_rows([row])

    assert model.rows[0]["has_official_update"] is False
    assert model.rows[0]["official_display"] == "Non déterminée"


def test_model_does_not_mutate_input(tmp_path, qt_app):
    row = app_row(tmp_path)
    before = deepcopy(row)
    model = ApplicationTableModel()
    model.add_rows([row])

    assert row == before
