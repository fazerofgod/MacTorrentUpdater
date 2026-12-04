"""Tests du démarrage sans inventaire ou vérification automatique."""

from types import SimpleNamespace
from unittest.mock import Mock

from app.core.version_utils import normalize_app_name
from app.ui.main_window import MainWindow


def test_startup_loads_cache_only():
    window = SimpleNamespace(
        _ensure_provider_columns=Mock(),
        load_cache_only=Mock(),
        scanner=Mock(),
        scraper=Mock(),
        refresh=Mock(),
        refresh_updates_only=Mock(),
    )

    MainWindow.init_load(window)

    window._ensure_provider_columns.assert_called_once_with()
    window.load_cache_only.assert_called_once_with()
    window.scanner.scan_apps.assert_not_called()
    window.scraper.search.assert_not_called()
    window.refresh.assert_not_called()
    window.refresh_updates_only.assert_not_called()


def test_startup_does_not_schedule_delayed_rescan(monkeypatch):
    from app.ui import main_window

    schedule = Mock()
    monkeypatch.setattr(main_window.QTimer, "singleShot", schedule)
    window = SimpleNamespace(
        _ensure_provider_columns=Mock(),
        load_cache_only=Mock(),
    )

    MainWindow.init_load(window)

    schedule.assert_not_called()


def test_scan_for_match_uses_existing_inventory(monkeypatch):
    from app.ui import main_window

    worker = Mock()
    factory = Mock(return_value=worker)
    monkeypatch.setattr(main_window, "UpdateWorker", factory)

    rows = [{
        "name": "Example",
        "path": "/Applications/Example.app",
    }]
    window = SimpleNamespace(
        _busy=lambda: False,
        scraper=object(),
        cache=object(),
        scanner=Mock(),
        model=SimpleNamespace(rows=rows),
        on_row_started=Mock(),
        on_row_update=Mock(),
        on_updates_done=Mock(),
        _start_worker=Mock(),
        _max_parallel=lambda: 6,
        _publish_display_order=Mock(),
        display_order=object(),
        _skip_ids=Mock(),
        _on_worker_log=Mock(),
    )

    MainWindow.refresh_updates_only(window)

    window._publish_display_order.assert_called_once_with()
    factory.assert_called_once_with(
        window.scraper,
        window.cache,
        rows,
        max_parallel=6,
        order=window.display_order,
        skip_ids=window._skip_ids,
    )
    window.scanner.scan_apps.assert_not_called()
    window._start_worker.assert_called_once_with(worker)


def test_normalization_does_not_log_at_info_level(caplog):
    with caplog.at_level("INFO"):
        result = normalize_app_name("Bartender 6")

    assert result == "Bartender"
    assert "[NORMALIZE]" not in caplog.text
