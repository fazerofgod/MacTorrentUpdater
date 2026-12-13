"""Progression réelle de la recherche : scraper, worker, barre de la page."""

import threading
import time
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from app.core.scraper import MultiProviderScraper, SearchCancelled
from app.ui.search_page import SearchPage
from app.ui.search_worker import PREPARING, SearchWorker, progress_label


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class FreeProvider:
    supports_free_search = True
    is_torrent = True

    def __init__(self, name, hits=None, error=None, delay=0.0, label=None):
        self.name = name
        self.label = label or name.title()
        self._hits = hits or []
        self._error = error
        self._delay = delay

    def search(self, app_name):  # pragma: no cover
        raise AssertionError("search() ne doit pas être appelé")

    def search_results(self, query, limit=20):
        if self._delay:
            time.sleep(self._delay)
        if self._error:
            raise self._error
        return [dict(h, provider=self.name) for h in self._hits]


class PlainProvider:
    def __init__(self, name):
        self.name = name

    def search(self, app_name):  # pragma: no cover
        raise AssertionError("ne doit pas être appelé")


class Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, name, outcome):
        self.calls.append((name, outcome))


# --- search_free : on_provider_done -------------------------------------


def test_on_provider_done_reports_hits_and_errors_per_provider():
    scraper = MultiProviderScraper([
        PlainProvider("html"),
        FreeProvider("a", [{"title": "Mole 1"}, {"title": "Mole 2"}]),
        FreeProvider("b", error=RuntimeError("boom apikey=SECRET")),
        FreeProvider("c", [{"title": "Autre chose"}]),
    ])
    seen = Recorder()
    result = scraper.search_free("mole", on_provider_done=seen)
    assert dict(seen.calls) == {
        "a": 2, "b": "RuntimeError", "c": 0,  # « c » : filtré (hors sujet)
    }
    assert len(seen.calls) == 3  # la source sans recherche libre : aucun appel
    assert scraper.free_search_names() == ["a", "b", "c"]
    assert result["skipped"] == ["html"]
    assert "SECRET" not in str(seen.calls)


def test_on_provider_done_is_called_as_each_provider_finishes():
    slow = FreeProvider("slow", [{"title": "Mole"}], delay=0.4)
    fast = FreeProvider("fast", [{"title": "Mole"}])
    scraper = MultiProviderScraper([slow, fast])
    stamps = []
    started = time.monotonic()
    scraper.search_free(
        "mole",
        on_provider_done=lambda n, o: stamps.append(
            (n, time.monotonic() - started)
        ),
    )
    assert [n for n, _ in stamps] == ["fast", "slow"]
    assert stamps[0][1] < 0.3 < stamps[1][1]


def test_on_provider_done_reports_timeouts_and_open_breakers():
    slow = FreeProvider("slow", delay=3)
    fast = FreeProvider("fast", [{"title": "Mole"}])
    scraper = MultiProviderScraper([slow, fast], timeout=0.2)
    seen = Recorder()
    scraper.search_free("mole", on_provider_done=seen)
    outcomes = dict(seen.calls)
    assert outcomes["fast"] == 1 and isinstance(outcomes["slow"], str)

    only = MultiProviderScraper([FreeProvider("slow", delay=1)], timeout=0.1)
    for _ in range(3):
        only.search_free("mole")
    seen = Recorder()
    only.search_free("mole", on_provider_done=seen)
    assert seen.calls and "ignorée" in seen.calls[0][1]


def test_failing_observer_never_breaks_the_search():
    scraper = MultiProviderScraper([FreeProvider("a", [{"title": "Mole"}])])

    def boom(name, outcome):
        raise RuntimeError("observateur")

    result = scraper.search_free("mole", on_provider_done=boom)
    assert [h["title"] for h in result["hits"]] == ["Mole"]


def test_search_free_stays_backwards_compatible_and_cancellable():
    scraper = MultiProviderScraper([FreeProvider("a", [{"title": "Mole"}])])
    assert len(scraper.search_free("mole")["hits"]) == 1
    assert len(scraper.search_free("mole", None)["hits"]) == 1
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(SearchCancelled):
        scraper.search_free("mole", cancel=cancel, on_provider_done=Recorder())


def test_relevance_filter_applies_to_every_provider_and_counts_in_debug(caplog):
    scraper = MultiProviderScraper([
        FreeProvider("macappdownload", [
            {"title": "SnapGene 8.2.3"}, {"title": "CrystalMaker X"},
            {"title": "Mole 1.22.0 for Mac"},
        ]),
        FreeProvider("c411", [
            {"title": "Mole.1.22.0.MacOS-GRP"}, {"title": "Autre 1.0"},
        ]),
    ])
    with caplog.at_level("DEBUG"):
        result = scraper.search_free("mole")
    assert [h["title"] for h in result["hits"]] == [
        "Mole 1.22.0 for Mac", "Mole.1.22.0.MacOS-GRP",
    ]
    messages = [r.getMessage() for r in caplog.records]
    assert any("macappdownload écarte 2/3" in m for m in messages)
    assert any("c411 écarte 1/2" in m for m in messages)


# --- worker : progress(done, total) -----------------------------------


def run_worker(scraper, query="mole", **kwargs):
    worker = SearchWorker(scraper, query, **kwargs)
    progress, results, logs = [], [], []
    worker.progress.connect(lambda *a: progress.append(a))
    worker.search_done.connect(lambda *a: results.append(a))
    worker.log.connect(logs.append)
    worker.run()
    return worker, progress, results, logs


def test_worker_emits_real_progress_with_total_of_queried_providers(qapp):
    scraper = MultiProviderScraper([
        PlainProvider("html"),
        FreeProvider("a", [{"title": "Mole"}], label="Alpha"),
        FreeProvider("b", error=RuntimeError("x"), label="Beta"),
    ])
    _w, progress, results, _logs = run_worker(
        scraper, label_of=lambda n: {"a": "Alpha", "b": "Beta"}[n]
    )
    assert progress[0] == (PREPARING, 0, 0, 0)  # indéterminé : pas de faux 0 %
    determinate = [(d, t) for _m, _v, d, t in progress if t]
    assert determinate[0] == (0, 2)  # total = providers interrogés (pas html)
    assert (1, 2) in determinate and (2, 2) in determinate
    labels = [m for m, _v, d, t in progress if d == 1 and t == 2]
    assert labels[0] in ("Alpha ✓ · Beta… (1/2)", "Beta ✗ · Alpha… (1/2)")
    assert progress[-1][0] == "Recherche terminée"
    (query, hits, errors, skipped), = results
    assert query == "mole" and [h["title"] for h in hits] == ["Mole"]
    assert errors == {"b": "RuntimeError"} and skipped == ["html"]


def test_worker_without_progress_support_stays_indeterminate(qapp):
    class Plain:
        providers = [SimpleNamespace(name="a", supports_free_search=True)]

        def search_free(self, query):
            return {"hits": [], "errors": {}, "skipped": []}

    _w, progress, results, _l = run_worker(Plain())
    assert all(total in (0, 1) for *_x, total in progress)
    assert results and results[0][1] == []


def test_progress_label_format():
    label = progress_label(
        ["torrentmac", "macappdownload", "c411"],
        {"torrentmac": 3, "c411": "Délai dépassé"},
        lambda n: {"torrentmac": "TorrentMac", "macappdownload":
                   "MacAppDownload", "c411": "C411"}[n],
    )
    assert label == "TorrentMac ✓ · C411 ✗ · MacAppDownload… (2/3)"


def test_worker_annotates_torrentmac_hits_with_installed_apps(qapp, tmp_path):
    class Scraper:
        supports_cancel = True

        def search_free(self, query, cancel=None):
            return {"hits": [
                {"provider": "torrentmac", "title": "Mole 1.22.0 for Mac",
                 "version": "", "page_url": "https://torrentmac.net/mole/"},
                {"provider": "github", "title": "Mole 1.22.0"},
            ], "errors": {}, "skipped": []}

    inventory = [{
        "installation_id": "path:/Applications/Mole.app", "name": "Mole",
        "path": "/Applications/Mole.app", "version": "1.20.0",
    }]
    _w, _p, results, _l = run_worker(
        Scraper(), inventory=inventory, applications_dir=tmp_path
    )
    hits = results[0][1]
    assert hits[0]["local"]["key"] == "path:/Applications/Mole.app"
    assert hits[0]["version"] == "1.22.0"
    assert "local" not in hits[1]  # seuls TorrentMac et C411 sont installables


# --- page : barre déterminée, cycle de vie ----------------------------


def test_page_progress_bar_lifecycle(qapp):
    page = SearchPage()
    page.show()
    try:
        assert page.progress_row.isHidden()  # inactif : masquée
        page.begin_run("mole")
        assert page.progress_row.isVisible()
        assert (page.progress.minimum(), page.progress.maximum()) == (0, 0)
        assert page.status_label.text() == PREPARING
        assert page.cancel_btn.isEnabled()

        page.set_progress("A ✓ · B… (1/3)", 1, 3)
        assert (page.progress.maximum(), page.progress.value()) == (3, 1)
        assert page.status_label.text() == "A ✓ · B… (1/3)"
        page.set_progress("A ✓ · B ✓ · C… (2/3)", 2, 3)
        assert page.progress.value() == 2

        page.finish_run(False)
        assert page.progress_row.isHidden()

        page.begin_run("mole")
        page.cancel_btn.click()
        assert not page.cancel_btn.isEnabled()
        page.set_progress("ignoré pendant l'annulation", 1, 3)
        assert page.status_label.text() == "Annulation demandée…"
        page.finish_run(True)
        assert page.progress_row.isHidden()
        assert page.status_label.text() == "Recherche annulée"
    finally:
        page.close()


def test_page_progress_hidden_after_error_and_cancel_signal(qapp):
    page = SearchPage()
    page.model.sync_providers([FreeProvider("a"), FreeProvider("b")])
    heard = []
    page.cancel_requested.connect(lambda: heard.append(True))
    page.begin_run("x")
    page.cancel_btn.click()
    assert heard == [True]
    page.apply_result("x", [], {"a": "Délai", "b": "Délai"}, [])
    page.finish_run(False)
    assert page.progress_row.isHidden()
    assert page.overlay.text().startswith("Recherche impossible")
