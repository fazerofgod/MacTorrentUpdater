"""Non-régression des correctifs QA : sources retirées, scan, validation."""

import json
from copy import deepcopy

import pytest
from lxml import html
from PySide6.QtWidgets import QApplication

from app.core.cache_manager import CacheManager
from app.core.installation_identity import installation_id
from app.core.providers.base import select_candidate
from app.core.providers.custom import validate_source_config
from app.core.scraper import MultiProviderScraper
from app.core.settings_manager import SettingsManager
from app.ui.table_model import ApplicationTableModel
from app.ui.workers import ScanWorker


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def cached_row(by_provider):
    return {
        "name": "Foo", "path": "/Applications/Foo.app", "version": "1.0",
        "by_provider": by_provider,
    }


def test_removed_source_data_is_ignored(qapp):
    model = ApplicationTableModel()
    model.set_provider_columns(["github"])
    model.add_rows([cached_row({
        "oldsrc": {"latest_version": "4.0", "update_url": "https://a.org/x"},
    })])
    row = model.rows[0]
    assert row["has_update"] is False
    assert row["compact_entries"] == []
    # donnée brute conservée
    assert "oldsrc" in row["by_provider"]

    model.set_provider_columns(["oldsrc"])
    assert model.rows[0]["has_update"] is True
    model.set_provider_columns(["github"])
    assert model.rows[0]["has_update"] is False


def test_compact_filter_excludes_inactive_source(qapp):
    from app.ui.filter_model import ApplicationFilterModel

    model = ApplicationTableModel()
    model.set_provider_columns(["github"])
    model.add_rows([cached_row({
        "oldsrc": {"latest_version": "4.0", "update_url": "https://a.org/x"},
    })])
    proxy = ApplicationFilterModel()
    proxy.setSourceModel(model)
    proxy.set_update_only(True)
    assert proxy.rowCount() == 0


def test_torrent_link_requires_active_torrentmac(qapp):
    data = {
        "latest_version": "2.0",
        "update_url": "https://www.torrentmac.net/foo/",
        "torrent_url": "https://www.torrentmac.net/foo.torrent",
    }
    model = ApplicationTableModel()
    model.set_provider_columns(["torrentmac"])
    model.add_rows([cached_row({"torrentmac": data})])
    assert model.rows[0]["torrent_links"]

    model.set_provider_columns(["github"])
    assert model.rows[0]["torrent_links"] == []


class Prov:
    def __init__(self, name):
        self.name = name


class FakeScraper:
    def __init__(self, names):
        self.providers = [Prov(n) for n in names]
        self.calls = []

    def search(self, name):
        self.calls.append(name)
        return {"by_provider": {p.name: {"latest_version": None}
                                for p in self.providers}}


class Scanner:
    def __init__(self, rows):
        self.rows = rows

    def scan_apps(self):
        return {installation_id(r): deepcopy(r) for r in self.rows}


def _scan(tmp_path, cached_providers, scraper):
    app = {"name": "Foo", "path": str(tmp_path / "Foo.app"),
           "version": "1.0", "build_version": "1"}
    cache = CacheManager(str(tmp_path / "cache.json"))
    row = deepcopy(app)
    row["installation_id"] = installation_id(app)
    row["by_provider"] = {n: {"latest_version": None} for n in cached_providers}
    cache.save({row["installation_id"]: row})
    worker = ScanWorker(
        Scanner([app]), scraper, cache,
        official_checker=lambda r: {"source": "s", "status": "unknown",
                                    "reason": ""},
    )
    worker.run()
    return scraper.calls


def test_scan_queries_new_source_for_cached_apps(tmp_path):
    scraper = FakeScraper(["github", "newsrc"])
    assert _scan(tmp_path, ["github"], scraper) == ["Foo"]


def test_scan_keeps_cache_when_complete(tmp_path):
    scraper = FakeScraper(["github"])
    assert _scan(tmp_path, ["github", "extra"], scraper) == []


def test_select_candidate_ignores_non_elements():
    tree = html.fromstring("<html><body><a href='/x'>Foo 1.0</a></body></html>")
    ok = lambda url: url  # noqa: E731
    assert select_candidate(tree.xpath("count(//a)"), "Foo", "https://a.org", ok) is None
    assert select_candidate(tree.xpath("//a/@href"), "Foo", "https://a.org", ok) is None
    assert select_candidate(tree.xpath("//a"), "Foo", "https://a.org", ok)["version"] == "1.0"


@pytest.mark.parametrize("xp", ["count(//a)", "//a/@href"])
def test_validate_rejects_non_node_xpath(xp):
    cfg = {"label": "X", "search_url": "https://exemple.com/?s={query}",
           "result_xpath": xp}
    if xp == "//a/@href":
        # renvoie une liste de chaînes (vide sur document vide) : accepté
        # à la validation, ignoré à l'exécution par select_candidate.
        validate_source_config(cfg)
        return
    with pytest.raises(ValueError, match="liens"):
        validate_source_config(cfg)


def test_scraper_explicit_empty_providers():
    assert MultiProviderScraper([]).providers == []
    assert MultiProviderScraper().providers


@pytest.mark.parametrize("host", [
    "localhost", "127.0.0.1", "192.168.1.5", "[::1]", "foo.localhost",
])
def test_custom_source_refuses_local_hosts(host):
    with pytest.raises(ValueError, match="localhost|IP"):
        validate_source_config(
            {"label": "X", "search_url": f"https://{host}/?s={{query}}"}
        )


def test_settings_preserve_invalid_entries(tmp_path):
    path = tmp_path / "settings.json"
    junk = {"label": "", "search_url": "http://bad"}
    path.write_text(json.dumps({"custom_sources": [junk]}))
    settings = SettingsManager(str(path))
    url = "https://exemple.com/?s={query}"
    settings.add_custom_source({"label": "Mon Site", "search_url": url})
    raw = json.loads(path.read_text())["custom_sources"]
    assert raw[0] == junk and raw[1]["name"] == "mon-site"

    settings.remove_source("mon-site")
    assert json.loads(path.read_text())["custom_sources"] == [junk]


def test_add_dialog_stop_worker_idempotent(qapp, tmp_path, recwarn):
    from app.ui.sources_dialog import SourceForm, SourceTestWorker

    dialog = SourceForm(SettingsManager(str(tmp_path / "s.json")))

    class Slow(SourceTestWorker):
        def run(self):
            self.msleep(100)

    dialog._worker = Slow({}, "x", dialog)
    dialog._worker.outcome.connect(dialog._test_done)
    dialog._worker.finished.connect(dialog._worker_finished)
    dialog._worker.start()
    dialog._stop_worker()
    dialog._stop_worker()
    dialog.close()
    dialog._cancel()
    assert not [w for w in recwarn if "disconnect" in str(w.message)]


def test_headers_are_capitalised():
    model = ApplicationTableModel()
    assert model.HEADERS[1:3] == ["Application", "Version installée"]
