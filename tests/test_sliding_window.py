"""Fenêtre glissante suivant l'ordre affiché : visibles d'abord, masqués ensuite."""

from copy import deepcopy
import threading
import time

import pytest
from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt

from app.core.cache_manager import CacheManager
from app.core.installation_identity import installation_id
from app.core.scraper import SearchCancelled
from app.ui import workers
from app.ui.display_order import DisplayOrder, visible_installation_ids
from app.ui.workers import (
    REMOTE_FIELDS,
    ScanWorker,
    UpdateWorker,
    _OrderedPicker,
    _run_bounded,
)


def make_rows(root, count):
    return [
        {
            "name": f"App{index:02d}",
            "path": str(root / f"App{index:02d}.app"),
            "version": "1.0",
            "build_version": "1",
            "bundle_id": f"com.test.app{index}",
        }
        for index in range(count)
    ]


def ids_of(rows, *indexes):
    return [installation_id(rows[i]) for i in indexes]


class Scanner:
    def __init__(self, rows):
        self.rows = rows

    def scan_apps(self):
        return {installation_id(r): deepcopy(r) for r in self.rows}


def official(row):
    return {"source": "sparkle", "status": "unknown", "reason": ""}


class Scraper:
    supports_cancel = True

    def __init__(self, delay=0.0, on_search=None):
        self.delay = delay
        self.on_search = on_search
        self.lock = threading.Lock()
        self.active = 0
        self.peak = 0
        self.calls = []

    def search(self, name, cancel=None):
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.calls.append(name)
        try:
            if self.on_search:
                self.on_search(name)
            deadline = time.monotonic() + self.delay
            while time.monotonic() < deadline:
                if cancel is not None and cancel.is_set():
                    raise SearchCancelled(name)
                time.sleep(0.002)
            return {"latest_version": "2.0", "by_provider": {}}
        finally:
            with self.lock:
                self.active -= 1


def update_worker(tmp_path, rows, scraper=None, **kwargs):
    kwargs.setdefault("max_parallel", 1)
    worker = UpdateWorker(
        scraper or Scraper(),
        CacheManager(str(tmp_path / "cache.json")),
        rows,
        official_checker=official,
        **kwargs,
    )
    started = []
    updates = []
    worker.row_started.connect(lambda row: started.append(row["name"]))
    worker.row_update.connect(lambda i, payload: updates.append((i, payload)))
    return worker, started, updates


def names(*indexes):
    return [f"App{i:02d}" for i in indexes]


# --- DisplayOrder -------------------------------------------------------------


def test_display_order_publish_snapshot_version():
    order = DisplayOrder()
    assert order.snapshot() == [] and order.version == 0
    order.publish(["a", "b"])
    assert order.snapshot() == ["a", "b"] and order.version == 1
    order.publish(["a", "b"])  # inchangé : pas de nouvelle version
    assert order.version == 1
    snap = order.snapshot()
    snap.append("zzz")  # copie : l'état interne reste intact
    assert order.snapshot() == ["a", "b"]
    order.publish(("b", "a"))
    assert order.snapshot() == ["b", "a"] and order.version == 2


def test_display_order_is_thread_safe():
    order = DisplayOrder()

    def spin(tag):
        for i in range(200):
            order.publish([f"{tag}{i}", "x"])
            assert len(order.snapshot()) == 2

    threads = [threading.Thread(target=spin, args=(t,)) for t in "abcd"]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert order.version >= 1


class FakeModel(QAbstractTableModel):
    def __init__(self, rows):
        super().__init__()
        self.rows = rows

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 3

    def data(self, index, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and index.column() == 1:
            return self.rows[index.row()]["name"]
        return None


def test_visible_installation_ids_follows_proxy_sort_and_filter(tmp_path):
    rows = make_rows(tmp_path, 4)
    rows[2].pop("path")  # sans installation_id : ignorée
    for row in rows:
        if "path" in row:
            row["installation_id"] = installation_id(row)
    model = FakeModel(rows)
    proxy = QSortFilterProxyModel()
    proxy.setSourceModel(model)
    proxy.setFilterKeyColumn(1)

    assert visible_installation_ids(proxy, model) == ids_of(rows, 0, 1, 3)
    proxy.sort(1, Qt.DescendingOrder)
    assert visible_installation_ids(proxy, model) == ids_of(rows, 3, 1, 0)
    proxy.setFilterFixedString("App01")
    assert visible_installation_ids(proxy, model) == ids_of(rows, 1)


# --- _run_bounded / _OrderedPicker -----------------------------------------


def test_run_bounded_accepts_callable_source():
    queue = [(7, "a"), (3, "b"), (5, "c")]
    started, finished = [], []

    _run_bounded(
        lambda: queue.pop(0) if queue else None,
        lambda item: item.upper(),
        limit=1,
        cancelled=lambda: False,
        on_start=lambda pos, item: started.append((pos, item)),
        on_finish=lambda pos, item, fut: finished.append((pos, fut.result())),
    )

    assert started == [(7, "a"), (3, "b"), (5, "c")]
    assert finished == [(7, "A"), (3, "B"), (5, "C")]


def test_run_bounded_iterable_unchanged():
    started = []
    _run_bounded(
        ["x", "y"],
        lambda item: item,
        limit=1,
        cancelled=lambda: False,
        on_start=lambda pos, item: started.append((pos, item)),
        on_finish=lambda *a: None,
    )
    assert started == [(1, "x"), (2, "y")]


def test_picker_fallback_key_duplicates_and_exactly_once():
    items = [{"id": "a"}, {"id": None}, {"id": "a"}, {"id": "b"}]
    picker = _OrderedPicker(items, lambda i: i["id"], DisplayOrder(["b"]))

    taken = []
    while (picked := picker()) is not None:
        taken.append(picked[0])

    assert taken == [4, 1, 2, 3]  # b visible ; puis ordre du modèle
    assert sorted(taken) == [1, 2, 3, 4]
    assert len(picker) == 0


# --- fenêtre glissante : UpdateWorker ----------------------------------------


def test_update_visible_first_then_hidden_in_model_order(tmp_path):
    rows = make_rows(tmp_path, 6)
    order = DisplayOrder(ids_of(rows, 4, 2))
    worker, started, updates = update_worker(tmp_path, rows, order=order)

    worker.run()

    assert started == names(4, 2, 0, 1, 3, 5)
    # row_update garde la position d'origine, pas l'ordre de traitement.
    assert [i for i, _ in updates] == [4, 2, 0, 1, 3, 5]
    for index, payload in updates:
        assert payload["installation_id"] == installation_id(rows[index])


def test_update_without_order_is_unchanged(tmp_path):
    rows = make_rows(tmp_path, 5)
    worker, started, updates = update_worker(tmp_path, rows)

    worker.run()

    assert started == names(0, 1, 2, 3, 4)
    assert [i for i, _ in updates] == [0, 1, 2, 3, 4]


def test_update_empty_order_falls_back_to_model_order(tmp_path):
    rows = make_rows(tmp_path, 4)
    worker, started, _ = update_worker(tmp_path, rows, order=DisplayOrder())

    worker.run()

    assert started == names(0, 1, 2, 3)


def test_resort_mid_run_reorders_remaining_work(tmp_path):
    rows = make_rows(tmp_path, 6)
    order = DisplayOrder(ids_of(rows, 0, 1, 2, 3, 4, 5))

    def on_search(name):
        if name == "App01":  # l'utilisateur inverse le tri en cours de route
            order.publish(ids_of(rows, 5, 4, 3, 2, 1, 0))

    worker, started, _ = update_worker(
        tmp_path, rows, Scraper(on_search=on_search), order=order
    )

    worker.run()

    assert started == names(0, 1, 5, 4, 3, 2)


def test_filter_mid_run_pushes_filtered_rows_last(tmp_path):
    rows = make_rows(tmp_path, 5)
    order = DisplayOrder(ids_of(rows, 0, 1, 2, 3, 4))

    def on_search(name):
        if name == "App00":  # filtre : seules 3 et 4 restent visibles
            order.publish(ids_of(rows, 4, 3))

    worker, started, _ = update_worker(
        tmp_path, rows, Scraper(on_search=on_search), order=order
    )

    worker.run()

    assert started == names(0, 4, 3, 1, 2)


def test_each_row_exactly_once_and_limit_respected(tmp_path):
    rows = make_rows(tmp_path, 14)
    order = DisplayOrder(ids_of(rows, *range(13, -1, -1)))
    scraper = Scraper(delay=0.02)
    worker, started, updates = update_worker(
        tmp_path, rows, scraper, order=order, max_parallel=3
    )

    worker.run()

    assert sorted(started) == names(*range(14))
    assert len(set(started)) == 14
    assert sorted(i for i, _ in updates) == list(range(14))
    assert sorted(scraper.calls) == names(*range(14))
    assert scraper.peak <= 3 and scraper.peak >= 2
    assert started[:3] == names(13, 12, 11)


def test_progress_is_completion_based_and_checkpoints(tmp_path, monkeypatch):
    monkeypatch.setattr(workers, "CHECKPOINT_EVERY", 2)
    rows = make_rows(tmp_path, 5)
    worker, _, _ = update_worker(
        tmp_path, rows, order=DisplayOrder(ids_of(rows, 4, 3))
    )
    progress = []
    worker.progress.connect(lambda m, v, c, t: progress.append((m, c, t)))
    saves = []
    real_save = worker.cache.save
    worker.cache.save = lambda data: (saves.append(len(data)), real_save(data))

    worker.run()

    assert progress[-1] == ("Vérification terminée", 5, 5)
    assert saves[:2] == [2, 4]  # points de reprise tous les 2 terminés
    # Les compteurs de fin ne décroissent jamais, quel que soit l'ordre.
    counts = [c for _, c, _ in progress]
    assert counts == sorted(counts)


def test_cancel_stops_picking_and_keeps_inflight(tmp_path):
    rows = make_rows(tmp_path, 8)
    box = {}
    scraper = Scraper(on_search=lambda n: box["w"].cancel() if n == "App06" else None)
    order = DisplayOrder(ids_of(rows, 6, 7, 0))
    worker, started, updates = update_worker(tmp_path, rows, scraper, order=order)
    box["w"] = worker
    messages = []
    worker.progress.connect(lambda m, *rest: messages.append(m))

    worker.run()

    assert started == names(6)  # rien de plus après l'annulation
    assert messages[-1] == "Vérification annulée"


# --- skip_ids ---------------------------------------------------------------


def test_skip_ids_are_not_searched_emitted_or_cached(tmp_path):
    rows = make_rows(tmp_path, 4)
    skip = set(ids_of(rows, 1))
    scraper = Scraper()
    worker, started, updates = update_worker(
        tmp_path, rows, scraper, skip_ids=lambda: skip
    )
    progress = []
    worker.progress.connect(lambda m, v, c, t: progress.append((m, c, t)))

    worker.run()

    assert "App01" not in scraper.calls
    assert "App01" not in started
    assert sorted(i for i, _ in updates) == [0, 2, 3]
    assert set(worker.cache.load()) == set(ids_of(rows, 0, 2, 3))
    assert progress[-1] == ("Vérification terminée", 4, 4)


def test_skip_ids_evaluated_again_at_finish(tmp_path):
    rows = make_rows(tmp_path, 3)
    skip = set()
    scraper = Scraper(on_search=lambda n: skip.add(installation_id(rows[1])) if n == "App01" else None)
    worker, started, updates = update_worker(
        tmp_path, rows, scraper, skip_ids=lambda: skip
    )

    worker.run()

    assert started == names(0, 1, 2)  # App01 était déjà parti
    assert sorted(i for i, _ in updates) == [0, 2]  # mais rien n'est émis
    assert set(worker.cache.load()) == set(ids_of(rows, 0, 2))


def test_skip_ids_failure_is_ignored(tmp_path):
    rows = make_rows(tmp_path, 2)

    def boom():
        raise RuntimeError("x")

    worker, started, updates = update_worker(tmp_path, rows, skip_ids=boom)
    worker.run()
    assert len(updates) == 2


# --- row_update partiel -----------------------------------------------------


def test_row_update_is_partial_and_never_carries_local_fields(tmp_path):
    rows = make_rows(tmp_path, 2)
    worker, _, updates = update_worker(tmp_path, rows)

    worker.run()

    allowed = set(REMOTE_FIELDS) | {
        "official_update", "installation_id", "path",
    }
    for index, payload in updates:
        assert set(payload) <= allowed
        assert payload["latest_version"] == "2.0"
        assert "version" not in payload
        assert "build_version" not in payload
        assert "bundle_id" not in payload
        # La fusion du modèle (`{**ligne, **payload}`) garde la version locale.
        current = {**rows[index], "version": "9.9"}
        assert {**current, **payload}["version"] == "9.9"


def test_cache_keeps_local_fields_of_existing_entry(tmp_path):
    rows = make_rows(tmp_path, 1)
    key = installation_id(rows[0])
    cache = CacheManager(str(tmp_path / "cache.json"))
    cache.save({key: {**rows[0], "version": "3.0", "installation_id": key}})

    worker, _, _ = update_worker(tmp_path, rows)
    worker.run()

    stored = cache.load()[key]
    assert stored["version"] == "3.0"  # champ local de l'entrée existante
    assert stored["latest_version"] == "2.0"


# --- fenêtre glissante : ScanWorker -----------------------------------------


def test_scan_visible_first_then_model_order(tmp_path):
    rows = make_rows(tmp_path, 5)
    order = DisplayOrder(ids_of(rows, 3, 1))
    worker = ScanWorker(
        Scanner(rows), Scraper(), CacheManager(str(tmp_path / "c.json")),
        official_checker=official, max_parallel=1, order=order,
    )
    started, done = [], []
    worker.row_started.connect(lambda r: started.append(r["name"]))
    worker.item_done.connect(lambda r: done.append(r["name"]))

    worker.run()

    assert started == names(3, 1, 0, 2, 4)
    assert sorted(done) == names(0, 1, 2, 3, 4)


def test_scan_without_order_is_unchanged(tmp_path):
    rows = make_rows(tmp_path, 4)
    worker = ScanWorker(
        Scanner(rows), Scraper(), CacheManager(str(tmp_path / "c.json")),
        official_checker=official, max_parallel=1,
    )
    started = []
    worker.row_started.connect(lambda r: started.append(r["name"]))

    worker.run()

    assert started == names(0, 1, 2, 3)
