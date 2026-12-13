"""Données dans Application Support : copie unique depuis data/ du projet."""

import os
from pathlib import Path

from app.core.paths import use_support_dir


def make_legacy(root: Path) -> Path:
    legacy = root / "legacy"
    (legacy / "logs").mkdir(parents=True)
    (legacy / "logs" / "app.log").write_text("x")
    (legacy / "downloads").mkdir()
    (legacy / "favicons").mkdir()
    (legacy / "favicons" / "c411.png").write_bytes(b"png")
    settings = legacy / "settings.json"
    settings.write_text('{"k": 1}')
    settings.chmod(0o600)
    return legacy


def test_first_run_copies_data_once_and_moves_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    legacy = make_legacy(tmp_path)
    support = tmp_path / "Support"

    data = use_support_dir(support, legacy)

    assert data == support / "data"
    assert Path.cwd() == support.resolve()
    assert sorted(p.name for p in data.iterdir()) == ["favicons", "settings.json"]
    assert (data / "favicons" / "c411.png").read_bytes() == b"png"
    assert (data / "settings.json").stat().st_mode & 0o777 == 0o600
    assert not (support / "data.migration").exists()
    assert (legacy / "settings.json").exists()  # le projet garde sa copie

    # Données déjà là : rien n'est recopié ni écrasé.
    (data / "settings.json").write_text('{"k": 2}')
    (legacy / "settings.json").write_text('{"k": 3}')
    use_support_dir(support, legacy)
    assert (data / "settings.json").read_text() == '{"k": 2}'


def test_without_legacy_creates_empty_private_dir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    support = tmp_path / "Support"
    data = use_support_dir(support, tmp_path / "absent")
    assert list(data.iterdir()) == []
    assert support.stat().st_mode & 0o777 == 0o700


def test_interrupted_migration_is_redone(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    legacy = make_legacy(tmp_path)
    support = tmp_path / "Support"
    (support / "data.migration").mkdir(parents=True)
    (support / "data.migration" / "partial").write_text("?")
    data = use_support_dir(support, legacy)
    assert not (data / "partial").exists()
    assert (data / "settings.json").exists()
    os.chdir(tmp_path)
