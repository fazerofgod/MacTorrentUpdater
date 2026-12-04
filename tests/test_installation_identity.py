"""Tests d'identité, migration du cache et isolation des workers."""

from copy import deepcopy
from pathlib import Path

import pytest

from app.core.cache_manager import CacheManager
from app.core.installation_identity import index_cache, installation_id
from app.ui.workers import ScanWorker, UpdateWorker


class FakeScraper:
    def __init__(self):
        self.calls = []

    def search(self, name):
        self.calls.append(name)
        return {
            "latest_version": "2.0",
            "by_provider": {
                "example": {"latest_version": "2.0"}
            },
        }


class FakeScanner:
    def __init__(self, rows):
        self.rows = rows

    def scan_apps(self):
        return {
            installation_id(row): deepcopy(row)
            for row in self.rows
        }


def rows_for(root: Path) -> list[dict]:
    return [
        {
            "name": "Same Name",
            "path": str(root / filename),
            "version": "1.0",
            "build_version": "100",
            "bundle_id": "org.example.same",
        }
        for filename in ("First.app", "Second.app")
    ]


def test_identity_preserves_case(tmp_path: Path) -> None:
    first = {"path": str(tmp_path / "Example.app")}
    second = {"path": str(tmp_path / "example.app")}

    assert installation_id(first) != installation_id(second)


def test_missing_path_is_rejected() -> None:
    with pytest.raises(ValueError):
        installation_id({"name": "Example"})


def test_relative_path_is_rejected() -> None:
    with pytest.raises(ValueError):
        installation_id({"path": "Example.app"})


def test_legacy_cache_is_indexed_without_mutation(tmp_path: Path) -> None:
    row = rows_for(tmp_path)[0]
    original = {"same name": row}
    before = deepcopy(original)

    migrated = index_cache(original)

    assert original == before
    assert installation_id(row) in migrated
    assert "same name" not in migrated


def test_canonical_cache_entry_has_priority(tmp_path: Path) -> None:
    old = rows_for(tmp_path)[0]
    new = {**old, "latest_version": "3.0"}
    key = installation_id(new)

    migrated = index_cache({"same name": old, key: new})

    assert migrated[key]["latest_version"] == "3.0"


def test_pathless_legacy_entry_is_preserved() -> None:
    original = {"unknown": {"name": "Unknown", "latest_version": "1.0"}}

    assert index_cache(original) == original


def test_scan_worker_keeps_homonyms_and_metadata(tmp_path: Path) -> None:
    rows = rows_for(tmp_path)
    cache = CacheManager(str(tmp_path / "cache.json"))
    scraper = FakeScraper()

    worker = ScanWorker(FakeScanner(rows), scraper, cache)
    worker.run()

    saved = cache.load()

    assert len(saved) == 2
    assert len(scraper.calls) == 2
    assert set(saved) == {installation_id(row) for row in rows}
    assert all(row["build_version"] == "100" for row in saved.values())


def test_legacy_cache_is_not_shared_by_homonyms(tmp_path: Path) -> None:
    rows = rows_for(tmp_path)
    cache = CacheManager(str(tmp_path / "cache.json"))
    cache.save({
        "same name": {**rows[0], "latest_version": "9.0"}
    })
    scraper = FakeScraper()

    worker = ScanWorker(FakeScanner(rows), scraper, cache)
    worker.run()

    saved = cache.load()

    assert len(saved) == 2
    assert saved[installation_id(rows[0])]["latest_version"] == "9.0"
    assert saved[installation_id(rows[1])]["latest_version"] == "2.0"
    assert scraper.calls == ["Same Name"]


def test_update_worker_does_not_mutate_ui_rows(tmp_path: Path) -> None:
    rows = rows_for(tmp_path)
    before = deepcopy(rows)
    cache = CacheManager(str(tmp_path / "cache.json"))

    worker = UpdateWorker(FakeScraper(), cache, rows)
    worker.run()

    assert rows == before
    assert len(cache.load()) == 2


class BadRowScanner:
    """Un enregistrement sans chemin parmi des lignes valides."""

    def __init__(self, rows, bad):
        self.rows, self.bad = rows, bad

    def scan_apps(self):
        result = {installation_id(row): deepcopy(row) for row in self.rows}
        result["broken"] = deepcopy(self.bad)
        return result


@pytest.mark.parametrize(
    "bad", [{"name": "Cassée"}, {"name": "Relative", "path": "x.app"}]
)
def test_scan_worker_survives_an_unidentifiable_row(
    tmp_path: Path, bad: dict
) -> None:
    rows = rows_for(tmp_path)
    cache = CacheManager(str(tmp_path / "cache.json"))
    scraper = FakeScraper()
    worker = ScanWorker(BadRowScanner(rows, bad), scraper, cache)
    progress, items, logs, finished = [], [], [], []
    worker.progress.connect(lambda *a: progress.append(a))
    worker.item_done.connect(items.append)
    worker.log.connect(logs.append)
    worker.done.connect(finished.append)

    worker.run()

    assert len(items) == 2 and len(finished[0]) == 2  # lignes valides intactes
    assert len(scraper.calls) == 2
    assert set(cache.load()) == {installation_id(row) for row in rows}
    assert progress[-1][0] == "Scan terminé"
    assert any(e.level == "WARN" and "ignorée" in e.message for e in logs)
    # la ligne ignorée est tout de même comptée : la barre atteint 100 %
    counted = [a for a in progress if "ignorée" in a[0]]
    assert counted and counted[-1][2] == 3 and counted[-1][1] == 100


def test_scan_worker_with_only_bad_rows_still_finishes(tmp_path: Path) -> None:
    cache = CacheManager(str(tmp_path / "cache.json"))
    worker = ScanWorker(BadRowScanner([], {"name": "Cassée"}), FakeScraper(), cache)
    progress, finished = [], []
    worker.progress.connect(lambda *a: progress.append(a))
    worker.done.connect(finished.append)

    worker.run()

    assert finished == [[]]
    assert progress[-1][0] == "Scan terminé"
