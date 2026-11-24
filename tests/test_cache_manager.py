"""Tests du gestionnaire de cache, sans accès aux données réelles."""
import json
from pathlib import Path

import pytest

from app.core.cache_manager import CacheManager


@pytest.fixture
def cache(tmp_path: Path) -> CacheManager:
    """Construit un cache isolé dans un dossier temporaire."""
    return CacheManager(str(tmp_path / "cache.json"))


def test_load_missing_returns_empty(cache: CacheManager) -> None:
    assert cache.exists() is False
    assert cache.load() == {}


def test_save_then_load_roundtrip(cache: CacheManager) -> None:
    data = {"vlc": {"name": "VLC", "version": "3.0.23", "note": "é"}}
    cache.save(data)
    assert cache.exists() is True
    assert cache.load() == data


def test_save_leaves_no_temporary_file(
    cache: CacheManager, tmp_path: Path
) -> None:
    cache.save({"a": 1})
    assert sorted(path.name for path in tmp_path.iterdir()) == ["cache.json"]


def test_failed_save_keeps_existing_cache(
    cache: CacheManager, tmp_path: Path
) -> None:
    cache.save({"ok": 1})

    with pytest.raises(TypeError):
        cache.save({"bad": object()})

    assert cache.load() == {"ok": 1}
    assert sorted(path.name for path in tmp_path.iterdir()) == ["cache.json"]


def test_corrupted_json_is_quarantined(
    cache: CacheManager, tmp_path: Path
) -> None:
    path = tmp_path / "cache.json"
    path.write_text('{"a": ', encoding="utf-8")

    assert cache.load() == {}
    assert not path.exists()

    backups = list(tmp_path.glob("cache_corrupted_*.json"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == '{"a": '


def test_successive_corruptions_keep_all_backups(
    cache: CacheManager, tmp_path: Path
) -> None:
    for _ in range(3):
        (tmp_path / "cache.json").write_text("not json", encoding="utf-8")
        cache.load()

    assert len(list(tmp_path.glob("cache_corrupted_*.json"))) == 3


def test_non_dict_root_is_quarantined(
    cache: CacheManager, tmp_path: Path
) -> None:
    (tmp_path / "cache.json").write_text(
        json.dumps([1, 2]), encoding="utf-8"
    )

    assert cache.load() == {}
    assert len(list(tmp_path.glob("cache_corrupted_*.json"))) == 1


def test_invalid_encoding_is_quarantined(
    cache: CacheManager, tmp_path: Path
) -> None:
    (tmp_path / "cache.json").write_bytes(b"\xff\xfe\x00bad")

    assert cache.load() == {}
    assert len(list(tmp_path.glob("cache_corrupted_*.json"))) == 1


def test_clear_removes_file_and_is_idempotent(cache: CacheManager) -> None:
    cache.save({"a": 1})
    cache.clear()

    assert cache.exists() is False
    cache.clear()
