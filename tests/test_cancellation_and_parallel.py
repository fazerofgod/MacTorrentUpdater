"""Annulation, sauvegarde par lots et providers interrogés ensemble."""

from copy import deepcopy
import threading
import time

from app.core.cache_manager import CacheManager
from app.core.installation_identity import installation_id
from app.core.scraper import MultiProviderScraper
from app.ui import workers
from app.ui.workers import ScanWorker, UpdateWorker


def apps(root, count):
    return [
        {
            "name": f"App{index:02d}",
            "path": str(root / f"App{index:02d}.app"),
            "version": "1.0",
            "build_version": "1",
        }
        for index in range(count)
    ]


class Scanner:
    def __init__(self, rows):
        self.rows = rows

    def scan_apps(self):
        return {installation_id(r): deepcopy(r) for r in self.rows}


def official(row):
    return {"source": "sparkle", "status": "unknown", "reason": ""}


class CancellingScraper:
    """Demande l'annulation pendant la recherche de la n-ième application."""

    def __init__(self, worker_box, cancel_at):
        self.box = worker_box
        self.cancel_at = cancel_at
        self.calls = []

    def search(self, name):
        self.calls.append(name)
        if len(self.calls) == self.cancel_at:
            self.box["worker"].cancel()
        return {"latest_version": "2.0", "by_provider": {}}


def test_scan_stops_between_apps_and_keeps_finished_ones(tmp_path):
    rows = apps(tmp_path, 6)
    cache = CacheManager(str(tmp_path / "cache.json"))
    box = {}
    scraper = CancellingScraper(box, cancel_at=3)
    worker = ScanWorker(
        Scanner(rows), scraper, cache, official_checker=official,
        max_parallel=1,
    )
    box["worker"] = worker
    messages = []
    worker.progress.connect(lambda m, *rest: messages.append(m))
    results = []
    worker.done.connect(results.append)

    worker.run()

    assert scraper.calls == ["App00", "App01", "App02"]
    assert len(cache.load()) == 3
    assert len(results[0]) == 3
    assert messages[-1] == "Scan annulé"


def test_update_worker_cancellation_saves_progress(tmp_path):
    rows = apps(tmp_path, 5)
    cache = CacheManager(str(tmp_path / "cache.json"))
    box = {}
    scraper = CancellingScraper(box, cancel_at=2)
    worker = UpdateWorker(
        scraper, cache, rows, official_checker=official, max_parallel=1
    )
    box["worker"] = worker
    messages = []
    worker.progress.connect(lambda m, *rest: messages.append(m))

    worker.run()

    assert scraper.calls == ["App00", "App01"]
    assert len(cache.load()) == 2
    assert messages[-1] == "Vérification annulée"


def test_uncancelled_scan_still_completes(tmp_path):
    rows = apps(tmp_path, 4)
    cache = CacheManager(str(tmp_path / "cache.json"))
    messages = []
    worker = ScanWorker(
        Scanner(rows), CancellingScraper({}, cancel_at=99), cache,
        official_checker=official,
    )
    worker.progress.connect(lambda m, *rest: messages.append(m))

    worker.run()

    assert len(cache.load()) == 4
    assert messages[-1] == "Scan terminé"


def test_cache_is_saved_every_batch_before_the_end(tmp_path, monkeypatch):
    monkeypatch.setattr(workers, "CHECKPOINT_EVERY", 2)
    rows = apps(tmp_path, 5)
    cache = CacheManager(str(tmp_path / "cache.json"))
    sizes = []
    real_save = cache.save

    def recording_save(data):
        sizes.append(len(data))
        real_save(data)

    cache.save = recording_save
    worker = ScanWorker(
        Scanner(rows), CancellingScraper({}, cancel_at=99), cache,
        official_checker=official,
    )

    worker.run()

    assert sizes == [2, 4, 5]


def test_failed_checkpoint_does_not_abort_the_scan(tmp_path, monkeypatch):
    monkeypatch.setattr(workers, "CHECKPOINT_EVERY", 1)
    rows = apps(tmp_path, 3)
    cache = CacheManager(str(tmp_path / "cache.json"))
    real_save = cache.save
    attempts = []

    def flaky(data):
        attempts.append(len(data))
        if len(attempts) < 3:
            raise OSError("disque plein")
        real_save(data)

    cache.save = flaky
    worker = ScanWorker(
        Scanner(rows), CancellingScraper({}, cancel_at=99), cache,
        official_checker=official,
    )
    results = []
    worker.done.connect(results.append)

    worker.run()

    assert len(results[0]) == 3


class SlowProvider:
    def __init__(self, name, delay, version):
        self.name = name
        self.delay = delay
        self.version = version

    def search(self, app_name):
        time.sleep(self.delay)
        return {"latest_version": self.version, "update_url": f"u/{self.name}"}


class BrokenProvider:
    name = "broken"

    def search(self, app_name):
        raise RuntimeError("panne")


def test_providers_run_concurrently():
    providers = [SlowProvider(f"p{i}", 0.3, f"{i}.0") for i in range(4)]
    scraper = MultiProviderScraper(providers)

    started = time.monotonic()
    result = scraper.search("App")
    elapsed = time.monotonic() - started

    assert elapsed < 0.8, f"séquentiel ? {elapsed:.2f}s"
    assert set(result["by_provider"]) == {"p0", "p1", "p2", "p3"}


def test_provider_order_and_priority_are_preserved():
    providers = [
        SlowProvider("slow", 0.2, "1.0"),
        SlowProvider("fast", 0.0, "2.0"),
    ]
    result = MultiProviderScraper(providers).search("App")

    assert result["providers_order"] == ["slow", "fast"]
    assert result["provider"] == "slow"
    assert result["latest_version"] == "1.0"


def test_one_broken_provider_does_not_affect_others():
    providers = [BrokenProvider(), SlowProvider("ok", 0.0, "3.0")]
    result = MultiProviderScraper(providers).search("App")

    assert result["by_provider"]["broken"]["latest_version"] is None
    assert result["by_provider"]["ok"]["latest_version"] == "3.0"
    assert result["provider"] == "ok"


def test_searches_use_separate_threads():
    seen = set()

    class Recorder:
        def __init__(self, name):
            self.name = name

        def search(self, app_name):
            seen.add(threading.get_ident())
            time.sleep(0.1)
            return {}

    MultiProviderScraper([Recorder("a"), Recorder("b")]).search("App")

    assert len(seen) == 2
