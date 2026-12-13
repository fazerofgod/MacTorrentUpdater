"""Vérification parallèle bornée : workers, scraper, caches partagés."""

from copy import deepcopy
from types import SimpleNamespace
import threading
import time

import pytest

from app.core.app_store import AppStoreLookup
from app.core.cache_manager import CacheManager
from app.core.installation_identity import installation_id
from app.core.providers.base import BaseProvider
from app.core import scraper as scraper_module
from app.core.scraper import (
    PROVIDER_TIMEOUT,
    MultiProviderScraper,
    SearchCancelled,
)
from app.core.settings_manager import SettingsManager
from app.core.sparkle import FeedCache
from app.ui import workers
from app.ui.workers import ScanWorker, UpdateWorker


def make_apps(root, count):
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


class SlowScraper:
    """Scraper factice : délai fixe, compte les recherches simultanées."""

    supports_cancel = True

    def __init__(self, delay=0.05):
        self.delay = delay
        self.lock = threading.Lock()
        self.active = 0
        self.peak = 0
        self.calls = []
        self.warm_ups = 0

    def warm_up(self):
        self.warm_ups += 1

    def search(self, name, cancel=None):
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.calls.append(name)
        try:
            deadline = time.monotonic() + self.delay
            while time.monotonic() < deadline:
                if cancel is not None and cancel.is_set():
                    raise SearchCancelled(name)
                time.sleep(0.005)
            return {"latest_version": "2.0", "by_provider": {}}
        finally:
            with self.lock:
                self.active -= 1


def run_scan(tmp_path, scraper, count, max_parallel, **kwargs):
    cache = CacheManager(str(tmp_path / "cache.json"))
    worker = ScanWorker(
        Scanner(make_apps(tmp_path, count)),
        scraper,
        cache,
        official_checker=official,
        max_parallel=max_parallel,
        **kwargs,
    )
    events = []
    worker.progress.connect(lambda *args: events.append(args))
    done = []
    worker.item_done.connect(done.append)
    started = time.monotonic()
    worker.run()
    return worker, cache, events, done, time.monotonic() - started


# --- performances et bornes ---------------------------------------------------


def test_parallel_is_much_faster_than_sequential(tmp_path):
    slow = SlowScraper(delay=0.1)
    _, _, _, _, sequential = run_scan(tmp_path, slow, 12, 1)
    (tmp_path / "cache.json").unlink()
    fast = SlowScraper(delay=0.1)
    _, _, _, done, parallel = run_scan(tmp_path, fast, 12, 6)

    assert len(done) == 12
    assert sequential > 3 * parallel, (sequential, parallel)


def test_never_more_than_limit_apps_in_flight(tmp_path):
    scraper = SlowScraper(delay=0.05)
    run_scan(tmp_path, scraper, 12, 3)

    assert scraper.peak <= 3
    assert scraper.peak >= 2


def test_max_parallel_one_is_strictly_sequential(tmp_path):
    scraper = SlowScraper(delay=0.01)
    _, _, events, _, _ = run_scan(tmp_path, scraper, 5, 1)

    assert scraper.peak == 1
    assert scraper.calls == [f"App{i:02d}" for i in range(5)]
    messages = [e[0] for e in events]
    assert messages[0] == "Scan démarré"
    assert messages[-1] == "Scan terminé"


def test_warm_up_called_once_before_fan_out(tmp_path):
    scraper = SlowScraper(delay=0.0)
    _, _, events, _, _ = run_scan(tmp_path, scraper, 4, 4)

    assert scraper.warm_ups == 1
    assert "Préparation des sources…" in [e[0] for e in events]


def test_warm_up_skipped_when_everything_is_cached(tmp_path):
    first = SlowScraper(delay=0.0)
    run_scan(tmp_path, first, 3, 2)

    class Covering(SlowScraper):
        providers = []

    again = Covering(delay=0.0)
    run_scan(tmp_path, again, 3, 2)
    assert again.calls == []
    assert again.warm_ups == 0


def test_scraper_without_cancel_support_still_works(tmp_path):
    class Legacy:
        def __init__(self):
            self.calls = []

        def search(self, name):
            self.calls.append(name)
            return {"latest_version": "2.0", "by_provider": {}}

    legacy = Legacy()
    _, cache, _, done, _ = run_scan(tmp_path, legacy, 4, 3)

    assert sorted(legacy.calls) == [f"App{i:02d}" for i in range(4)]
    assert len(done) == 4 and len(cache.load()) == 4


# --- progression et checkpoints ----------------------------------------------


def test_progress_counter_is_completion_based_and_monotonic(tmp_path):
    class Reverse(SlowScraper):
        """Les premières applications sont les plus lentes."""

        def search(self, name, cancel=None):
            self.delay = 0.25 - int(name[-2:]) * 0.04
            return super().search(name, cancel)

    _, _, events, _, _ = run_scan(tmp_path, Reverse(), 6, 6)

    counts = [e[2] for e in events if e[0].startswith("[")]
    percents = [e[1] for e in events]
    assert counts == sorted(counts)
    assert percents == sorted(percents)
    assert events[-1][0] == "Scan terminé"
    assert events[-1][2:] == (6, 6)
    # Les messages de fin arrivent dans l'ordre de complétion.
    finished = [e for e in events if "|" in e[0]]
    assert [e[2] for e in finished] == [1, 2, 3, 4, 5, 6]
    assert finished[0][0].startswith("[6/6]")


def test_checkpoints_follow_completed_count(tmp_path, monkeypatch):
    monkeypatch.setattr(workers, "CHECKPOINT_EVERY", 3)
    cache = CacheManager(str(tmp_path / "cache.json"))
    sizes = []
    real_save = cache.save
    cache.save = lambda data: (sizes.append(len(data)), real_save(data))[1]
    worker = ScanWorker(
        Scanner(make_apps(tmp_path, 8)),
        SlowScraper(0.02),
        cache,
        official_checker=official,
        max_parallel=4,
    )
    worker.run()

    assert sizes == [3, 6, 8]


# --- annulation -------------------------------------------------------------


def test_cancellation_stops_submission_and_drops_half_searched(tmp_path):
    scraper = SlowScraper(delay=2.0)
    cache = CacheManager(str(tmp_path / "cache.json"))
    worker = ScanWorker(
        Scanner(make_apps(tmp_path, 10)),
        scraper,
        cache,
        official_checker=official,
        max_parallel=3,
    )
    messages = []
    worker.progress.connect(lambda m, *rest: messages.append(m))
    started = []
    worker.row_started.connect(started.append)
    done = []
    worker.done.connect(done.append)

    threading.Timer(0.15, worker.cancel).start()
    begin = time.monotonic()
    worker.run()

    assert time.monotonic() - begin < 1.5
    assert len(started) == 3  # rien de plus n'est soumis après l'annulation
    assert len(scraper.calls) == 3
    assert done[0] == []
    assert cache.load() == {}
    assert messages[-1] == "Scan annulé"


def test_update_worker_cancellation_drops_half_searched(tmp_path):
    scraper = SlowScraper(delay=2.0)
    cache = CacheManager(str(tmp_path / "cache.json"))
    worker = UpdateWorker(
        scraper,
        cache,
        make_apps(tmp_path, 6),
        official_checker=official,
        max_parallel=2,
    )
    updates = []
    worker.row_update.connect(lambda i, row: updates.append(i))
    messages = []
    worker.progress.connect(lambda m, *rest: messages.append(m))

    threading.Timer(0.1, worker.cancel).start()
    worker.run()

    assert updates == []
    assert cache.load() == {}
    assert messages[-1] == "Vérification annulée"


def test_update_worker_runs_in_parallel(tmp_path):
    scraper = SlowScraper(delay=0.05)
    cache = CacheManager(str(tmp_path / "cache.json"))
    worker = UpdateWorker(
        scraper, cache, make_apps(tmp_path, 9), official_checker=official,
        max_parallel=3,
    )
    updates = []
    worker.row_update.connect(lambda i, row: updates.append(i))
    started = []
    worker.row_started.connect(lambda row: started.append(row["name"]))

    worker.run()

    assert sorted(updates) == list(range(9))
    assert started == [f"App{i:02d}" for i in range(9)]  # démarrages ordonnés
    assert scraper.peak <= 3
    assert len(cache.load()) == 9


# --- scraper ----------------------------------------------------------------


class Fake:
    def __init__(self, name, delay=0.0, version=None, hang=None):
        self.name = name
        self.delay = delay
        self.version = version
        self.hang = hang

    def search(self, app_name):
        if self.hang is not None:
            self.hang.wait(30)
        time.sleep(self.delay)
        return {"latest_version": self.version, "update_url": f"u/{self.name}"}


def test_hung_provider_times_out_without_blocking_others():
    release = threading.Event()
    scraper = MultiProviderScraper(
        [Fake("stuck", hang=release), Fake("ok", 0.0, "3.0")], timeout=0.5
    )

    started = time.monotonic()
    result = scraper.search("App")
    elapsed = time.monotonic() - started
    release.set()

    assert 0.4 < elapsed < 2.0
    stuck = result["by_provider"]["stuck"]
    assert stuck["status"] == "error"
    assert stuck["error"] == "Timeout"
    assert stuck["reason"].startswith("Délai dépassé")
    assert result["by_provider"]["ok"]["latest_version"] == "3.0"
    assert result["provider"] == "ok"
    assert result["providers_order"] == ["stuck", "ok"]
    assert list(result["by_provider"]) == ["stuck", "ok"]


def test_default_timeout_is_sixty_seconds():
    assert PROVIDER_TIMEOUT == 60.0
    assert MultiProviderScraper([]).timeout == 60.0
    assert MultiProviderScraper([]).supports_cancel is True


def test_search_cancelled_returns_no_partial_result():
    release = threading.Event()
    cancel = threading.Event()
    scraper = MultiProviderScraper(
        [Fake("stuck", hang=release), Fake("ok", 0.0, "3.0")], timeout=30
    )
    threading.Timer(0.1, cancel.set).start()

    started = time.monotonic()
    with pytest.raises(SearchCancelled):
        scraper.search("App", cancel=cancel)
    release.set()

    assert time.monotonic() - started < 2.0


def test_providers_are_snapshotted_once_per_search():
    first = Fake("a", 0.05, "1.0")
    second = Fake("b", 0.0, "2.0")
    scraper = MultiProviderScraper([first])

    def swap():
        time.sleep(0.01)
        scraper.providers = [second]

    thread = threading.Thread(target=swap)
    thread.start()
    result = scraper.search("App")
    thread.join()

    assert result["providers_order"] == ["a"]
    assert set(result["by_provider"]) == {"a"}
    assert result["latest_version"] == "1.0"


def test_default_providers_list_is_copied():
    from app.core.providers import DEFAULT_PROVIDERS

    scraper = MultiProviderScraper()
    assert scraper.providers == list(DEFAULT_PROVIDERS)
    assert scraper.providers is not DEFAULT_PROVIDERS


def test_per_provider_limit_bounds_simultaneous_queries():
    state = {"active": 0, "peak": 0}
    lock = threading.Lock()

    class Counting:
        name = "same"

        def search(self, app_name):
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            time.sleep(0.05)
            with lock:
                state["active"] -= 1
            return {}

    scraper = MultiProviderScraper([Counting()], per_provider_limit=2)
    threads = [
        threading.Thread(target=scraper.search, args=("App",))
        for _ in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert state["peak"] <= 2


def test_scraper_warm_up_calls_each_provider_and_isolates_errors():
    calls = []

    class Warm:
        name = "warm"

        def warm_up(self):
            calls.append("warm")

    class Broken:
        name = "broken"

        def warm_up(self):
            raise RuntimeError("boom")

    scraper = MultiProviderScraper([Broken(), Fake("plain"), Warm()])
    scraper.warm_up()

    assert calls == ["warm"]


# --- sessions par thread ----------------------------------------------------


class Provider(BaseProvider):
    name = "t"

    def __init__(self):
        super().__init__("https://example.org")


def test_session_is_per_thread_with_pooled_adapter():
    provider = Provider()
    main = provider.session
    seen = []
    thread = threading.Thread(target=lambda: seen.append(provider.session))
    thread.start()
    thread.join()

    assert provider.session is main
    assert seen[0] is not main
    assert main.get_adapter("https://example.org")._pool_maxsize == 16
    assert "User-Agent" in main.headers
    provider.close_sessions()


def test_session_override_applies_to_every_thread():
    provider = Provider()
    fake = object()
    provider.session = fake
    seen = []
    thread = threading.Thread(target=lambda: seen.append(provider.session))
    thread.start()
    thread.join()

    assert seen == [fake] and provider.session is fake


# --- caches partagés --------------------------------------------------------


def test_feed_cache_downloads_once_per_url_under_threads():
    cache = FeedCache()
    calls = []
    barrier = threading.Barrier(8)

    def fetch(url):
        calls.append(url)
        time.sleep(0.05)
        return {"content": b"x"}

    def worker(url):
        barrier.wait()
        assert cache.get_or_fetch(url, fetch) == {"content": b"x"}

    threads = [
        threading.Thread(target=worker, args=(f"https://e/{i % 2}",))
        for i in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(calls) == ["https://e/0", "https://e/1"]


def test_check_sparkle_uses_feed_cache_single_flight(monkeypatch):
    from app.core import sparkle

    calls = []

    def download(url):
        calls.append(url)
        time.sleep(0.05)
        raise sparkle.requests.Timeout()

    monkeypatch.setattr(sparkle, "_download_feed", download)
    cache = FeedCache()
    app = {"sparkle_feed_url": "https://example.org/a.xml", "build_version": "1"}
    results = []
    threads = [
        threading.Thread(
            target=lambda: results.append(
                sparkle.check_sparkle(app, feed_cache=cache)["status"]
            )
        )
        for _ in range(6)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results == ["error"] * 6
    assert len(calls) == 1


def test_app_store_slots_are_reserved_with_a_fake_clock():
    now = [100.0]
    sleeps = []
    lookup = AppStoreLookup(
        "US",
        minimum_interval=3.2,
        clock=lambda: now[0],
        sleep=sleeps.append,
    )

    lookup._wait_for_slot()  # premier appel : immédiat
    lookup._wait_for_slot()
    lookup._wait_for_slot()
    now[0] += 10  # long silence : pas de rattrapage
    lookup._wait_for_slot()
    lookup._wait_for_slot()

    assert sleeps == pytest.approx([3.2, 6.4, 3.2])


def test_app_store_interval_is_respected_under_threads():
    interval = 0.05
    lookup = AppStoreLookup("US", minimum_interval=interval)
    stamps = []
    lock = threading.Lock()

    def hit():
        lookup._wait_for_slot()
        with lock:
            stamps.append(time.monotonic())

    threads = [threading.Thread(target=hit) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    stamps.sort()
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    assert min(gaps) >= interval * 0.8, gaps


def test_app_store_fetches_one_bundle_once_under_threads(monkeypatch):
    lookup = AppStoreLookup("US", minimum_interval=0)
    calls = []

    def fake_lookup(bundle_id):
        calls.append(bundle_id)
        time.sleep(0.05)
        return {"results": []}

    monkeypatch.setattr(lookup, "_lookup", fake_lookup)
    app = {"bundle_id": "com.example.app", "version": "1.0"}
    threads = [
        threading.Thread(target=lookup.check, args=(app,)) for _ in range(6)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert calls == ["com.example.app"]


# --- réglage ----------------------------------------------------------------


def test_max_parallel_apps_option_has_its_own_range(tmp_path):
    settings = SettingsManager(str(tmp_path / "settings.json"))

    assert settings.get_ui_option("max_parallel_apps") == 6
    assert settings.set_ui_option("max_parallel_apps", 12)
    assert settings.set_ui_option("max_parallel_apps", 1)
    assert not settings.set_ui_option("max_parallel_apps", 0)
    assert not settings.set_ui_option("max_parallel_apps", 13)
    assert not settings.set_ui_option("max_parallel_apps", True)
    assert settings.get_ui_option("max_parallel_apps") == 1
    # La plage de log_panel_width ne s'applique pas à cette option.
    assert settings.set_ui_option("log_panel_width", 700)
    assert not settings.set_ui_option("log_panel_width", 12)


# --- délai par provider, hors file d'attente ---------------------------------


def test_queued_search_is_not_timed_out_while_waiting_for_a_slot():
    scraper = MultiProviderScraper(
        [Fake("slow", 0.4, "1.0")], timeout=0.6, per_provider_limit=1
    )
    results = []

    def go():
        results.append(scraper.search("App")["by_provider"]["slow"])

    threads = [threading.Thread(target=go) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert [r["status"] for r in results] == ["found"] * 3
    assert all(r.get("error") != "Timeout" for r in results)


def test_wait_for_a_slot_is_still_bounded(monkeypatch):
    monkeypatch.setattr(scraper_module, "QUEUE_WAIT_FACTOR", 2)
    release = threading.Event()
    scraper = MultiProviderScraper(
        [Fake("stuck", hang=release)], timeout=0.3, per_provider_limit=1
    )
    first = threading.Thread(target=scraper.search, args=("App",))
    first.start()
    time.sleep(0.05)

    started = time.monotonic()
    result = scraper.search("App")
    elapsed = time.monotonic() - started
    release.set()
    first.join()

    assert elapsed < 2.0
    assert result["by_provider"]["stuck"]["error"] == "Timeout"


# --- les délais dépassés ne sont jamais mis en cache --------------------------


TIMEOUT_ENTRY = {
    "latest_version": None, "update_url": None, "torrent_url": None,
    "downloads": [], "status": "error", "is_torrent": False,
    "error": "Timeout", "reason": "Délai dépassé (60 s)",
}


class TimeoutScraper:
    supports_cancel = True

    def __init__(self, bad_entry):
        self.providers = [SimpleNamespace(name="a"), SimpleNamespace(name="b")]
        self.bad_entry = bad_entry
        self.searches = 0

    def search(self, name, cancel=None):
        self.searches += 1
        return {
            "latest_version": "2.0",
            "by_provider": {
                "a": {"status": "found", "latest_version": "2.0"},
                "b": dict(self.bad_entry),
            },
            "providers_order": ["a", "b"],
        }


def test_timeout_entries_are_stripped_from_cache_and_retried(tmp_path):
    scraper = TimeoutScraper(TIMEOUT_ENTRY)
    _, cache, _, done, _ = run_scan(tmp_path, scraper, 1, 1)

    assert done[0]["by_provider"]["b"]["error"] == "Timeout"  # affiché
    (stored,) = cache.load().values()
    assert list(stored["by_provider"]) == ["a"]

    run_scan(tmp_path, scraper, 1, 1)

    assert scraper.searches == 2  # la source en délai dépassé est réinterrogée


def test_other_cached_errors_are_still_trusted(tmp_path):
    scraper = TimeoutScraper(
        {"status": "error", "error": "HTTPError", "latest_version": None}
    )
    _, cache, _, _, _ = run_scan(tmp_path, scraper, 1, 1)

    run_scan(tmp_path, scraper, 1, 1)

    assert scraper.searches == 1


def test_covers_sources_rejects_legacy_timeout_entries():
    scraper = SimpleNamespace(
        providers=[SimpleNamespace(name="a"), SimpleNamespace(name="b")]
    )
    ok = {"status": "found"}

    assert workers._covers_sources({"by_provider": {"a": ok, "b": ok}}, scraper)
    assert not workers._covers_sources(
        {"by_provider": {"a": ok, "b": TIMEOUT_ENTRY}}, scraper
    )
    assert not workers._covers_sources({"by_provider": {"a": ok}}, scraper)


def test_update_worker_strips_timeouts_from_cache(tmp_path):
    scraper = TimeoutScraper(TIMEOUT_ENTRY)
    cache = CacheManager(str(tmp_path / "cache.json"))
    worker = UpdateWorker(
        scraper, cache, make_apps(tmp_path, 1), official_checker=official,
        max_parallel=1,
    )
    updates = []
    worker.row_update.connect(lambda i, row: updates.append(row))

    worker.run()

    assert updates[0]["by_provider"]["b"]["error"] == "Timeout"
    (stored,) = cache.load().values()
    assert list(stored["by_provider"]) == ["a"]


# --- disjoncteur par provider ------------------------------------------------


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class CountingFake(Fake):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls = 0

    def search(self, app_name):
        self.calls += 1
        return super().search(app_name)


def trip_breaker(scraper, count=3):
    for _ in range(count):
        entry = scraper.search("App")["by_provider"]["stuck"]
        assert entry["error"] == "Timeout"


def test_breaker_opens_after_three_timeouts_and_skips_provider():
    release = threading.Event()
    stuck = CountingFake("stuck", hang=release)
    ok = CountingFake("ok", 0.0, "3.0")
    scraper = MultiProviderScraper(
        [stuck, ok], timeout=0.2, per_provider_limit=5
    )
    try:
        trip_breaker(scraper)
        assert stuck.calls == 3

        started = time.monotonic()
        result = scraper.search("App")
        elapsed = time.monotonic() - started
    finally:
        release.set()

    assert elapsed < 0.1
    assert stuck.calls == 3  # pas de nouvel appel
    entry = result["by_provider"]["stuck"]
    assert entry["status"] == "error"
    assert entry["error"] == "Timeout"
    assert entry["reason"] == scraper_module.BREAKER_REASON
    assert result["by_provider"]["ok"]["latest_version"] == "3.0"
    assert result["provider"] == "ok"
    assert list(result["by_provider"]) == ["stuck", "ok"]


class BlockedFake(CountingFake):
    error = "blocked"

    def search(self, app_name):
        self.calls += 1
        return {"status": "error", "error": self.error, "reason": "anti-robot"}


@pytest.mark.parametrize("error", ["blocked", "HTTPError (429)"])
def test_breaker_opens_after_three_blocks(error):
    blocked = BlockedFake("blocked")
    blocked.error = error  # 429 : limite de débit (C411), même traitement
    scraper = MultiProviderScraper([blocked], timeout=1, per_provider_limit=5)
    for _ in range(3):
        scraper.search("App")
    entry = scraper.search("App")["by_provider"]["blocked"]
    assert blocked.calls == 3
    assert entry["reason"] == scraper_module.BREAKER_REASON


def test_breaker_not_open_before_threshold():
    release = threading.Event()
    stuck = CountingFake("stuck", hang=release)
    scraper = MultiProviderScraper([stuck], timeout=0.1, per_provider_limit=5)
    try:
        trip_breaker(scraper, 2)
        entry = scraper.search("App")["by_provider"]["stuck"]
    finally:
        release.set()

    assert stuck.calls == 3
    assert entry["reason"].startswith("Délai dépassé")


def test_breaker_does_not_slow_healthy_provider_under_load():
    release = threading.Event()
    stuck = CountingFake("stuck", hang=release)
    ok = CountingFake("ok", 0.05, "3.0")
    scraper = MultiProviderScraper(
        [stuck, ok], timeout=0.3, per_provider_limit=3
    )
    results = []

    def go():
        results.append(scraper.search("App"))

    started = time.monotonic()
    threads = [threading.Thread(target=go) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = time.monotonic() - started
    release.set()

    assert elapsed < 1.5  # sans disjoncteur : 4 vagues x 0,3 s ou pire
    assert stuck.calls <= 6
    assert all(r["by_provider"]["ok"]["latest_version"] == "3.0" for r in results)
    assert all(r["by_provider"]["stuck"]["error"] == "Timeout" for r in results)


def test_breaker_closes_on_success_after_cooldown():
    clock = Clock()
    release = threading.Event()
    flaky = CountingFake("stuck", hang=release, version="2.0")
    scraper = MultiProviderScraper(
        [flaky], timeout=0.1, per_provider_limit=10, clock=clock
    )
    try:
        trip_breaker(scraper)
        assert scraper.search("App")["by_provider"]["stuck"]["reason"] == (
            scraper_module.BREAKER_REASON
        )
        clock.now += scraper_module.PROVIDER_BREAKER_COOLDOWN - 1
        assert scraper.search("App")["by_provider"]["stuck"]["reason"] == (
            scraper_module.BREAKER_REASON
        )
        assert flaky.calls == 3
    finally:
        release.set()

    flaky.hang = None
    clock.now += 2  # repos écoulé : une sonde passe
    entry = scraper.search("App")["by_provider"]["stuck"]
    assert flaky.calls == 4
    assert entry["status"] == "found"

    for _ in range(3):  # refermé : tous les appels passent
        assert scraper.search("App")["by_provider"]["stuck"]["status"] == "found"
    assert flaky.calls == 7


def test_failed_probe_reopens_breaker():
    clock = Clock()
    release = threading.Event()
    stuck = CountingFake("stuck", hang=release)
    scraper = MultiProviderScraper(
        [stuck], timeout=0.1, per_provider_limit=10, clock=clock
    )
    try:
        trip_breaker(scraper)
        clock.now += scraper_module.PROVIDER_BREAKER_COOLDOWN + 1
        probe = scraper.search("App")["by_provider"]["stuck"]
        assert stuck.calls == 4
        assert probe["reason"].startswith("Délai dépassé")
        after = scraper.search("App")["by_provider"]["stuck"]
    finally:
        release.set()

    assert stuck.calls == 4
    assert after["reason"] == scraper_module.BREAKER_REASON


def test_warm_up_resets_breakers():
    release = threading.Event()
    stuck = CountingFake("stuck", hang=release)
    scraper = MultiProviderScraper([stuck], timeout=0.1, per_provider_limit=10)
    try:
        trip_breaker(scraper)
        scraper.warm_up()
        entry = scraper.search("App")["by_provider"]["stuck"]
    finally:
        release.set()

    assert stuck.calls == 4
    assert entry["reason"].startswith("Délai dépassé")


def test_breaker_entries_are_not_cached(tmp_path):
    entry = MultiProviderScraper([SimpleNamespace(name="x")])._breaker_entry(
        SimpleNamespace(name="x")
    )
    assert workers._is_timeout(entry)

    scraper = TimeoutScraper(entry)
    _, cache, _, done, _ = run_scan(tmp_path, scraper, 1, 1)

    assert done[0]["by_provider"]["b"]["reason"] == scraper_module.BREAKER_REASON
    (stored,) = cache.load().values()
    assert list(stored["by_provider"]) == ["a"]
    assert not workers._covers_sources(
        {"by_provider": {"a": {"status": "found"}, "b": entry}},
        scraper,
    )


# --- échec inattendu d'une ligne : jamais perdue ni bloquée ------------------


def test_scan_worker_keeps_row_when_pool_future_fails(tmp_path, monkeypatch):
    def exploding(row, checker):
        raise RuntimeError("inattendu")

    monkeypatch.setattr(workers, "_refresh_official", exploding)
    scraper = SlowScraper(delay=0.0)

    _, cache, _, done, _ = run_scan(tmp_path, scraper, 2, 2)

    assert sorted(r["name"] for r in done) == ["App00", "App01"]
    for row in done:
        assert row["installation_id"] == installation_id(row)
        assert row["by_provider"] == {} and row["downloads"] == []
        assert row["official_update"]["status"] == "error"
        assert row["version"] == "1.0"
    assert cache.load() == {}


def test_update_worker_returns_unchanged_row_when_pool_future_fails(
    tmp_path, monkeypatch
):
    def exploding(row, checker):
        raise RuntimeError("inattendu")

    monkeypatch.setattr(workers, "_refresh_official", exploding)
    cache = CacheManager(str(tmp_path / "cache.json"))
    rows = make_apps(tmp_path, 2)
    worker = UpdateWorker(
        SlowScraper(delay=0.0), cache, rows, official_checker=official,
        max_parallel=2,
    )
    updates = []
    worker.row_update.connect(lambda i, row: updates.append((i, row)))

    worker.run()

    assert sorted(i for i, _ in updates) == [0, 1]
    for index, row in updates:
        # Identité seule : jamais de champ local (version…) réécrit.
        assert row == {
            "installation_id": installation_id(rows[index]),
            "path": rows[index]["path"],
        }
    assert cache.load() == {}


def test_update_worker_rereads_version_from_disk(tmp_path):
    import plistlib

    bundle = tmp_path / "Dato.app" / "Contents"
    bundle.mkdir(parents=True)
    with (bundle / "Info.plist").open("wb") as handle:
        plistlib.dump(
            {"CFBundleShortVersionString": "5.8.4", "CFBundleVersion": "217"},
            handle,
        )
    row = {
        "name": "Dato",
        "path": str(tmp_path / "Dato.app"),
        "version": "5.8.3",
        "build_version": "216",
    }
    cache = CacheManager(str(tmp_path / "cache.json"))
    worker = UpdateWorker(
        SlowScraper(delay=0.0), cache, [row], official_checker=official,
        max_parallel=1,
    )
    updates = []
    worker.row_update.connect(lambda i, payload: updates.append(payload))

    worker.run()

    assert updates[0]["version"] == "5.8.4"
    (stored,) = cache.load().values()
    assert (stored["version"], stored["build_version"]) == ("5.8.4", "217")
