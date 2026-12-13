"""Clic « Mettre à jour » d'une ligne dont la meilleure version vient de C411."""

from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from tests.install_fakes import (
    FakeFactory,
    click,
    drain_and_close,
    fake_aria2,
    make_window,
)

INFOHASH = "9b3b37e48a347aa081aa9a965c8b01c4fe782bf9"


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_c411_update_click_downloads_through_current_provider(
    qapp, tmp_path, monkeypatch
):
    factory = FakeFactory()
    win = make_window(tmp_path, monkeypatch, factory)
    try:
        fake_aria2(win, tmp_path)
        calls = []
        win.scraper.providers.append(SimpleNamespace(
            name="c411", label="C411", is_torrent=True, base_url="",
            download_torrent=lambda tid, folder: calls.append((tid, folder))
            or folder / "c411.torrent",
        ))
        win._ensure_provider_columns()  # C411 est une colonne, comme en vrai
        win.model.add_rows([{
            "name": "Demo",
            "path": "/Applications/Demo.app",
            "version": "1.0",
            "installation_id": "path:/Applications/Demo.app",
            "by_provider": {"c411": {
                "latest_version": "2.0",
                "update_url": f"https://c411.org/torrents/{INFOHASH}",
                "torrent_url": None,
                "downloads": [],
                "status": "found",
                "is_torrent": True,
                "torrent_id": INFOHASH,
            }},
        }])
        action = win.model.rows[0]["update_action"]
        assert action["enabled"], action.get("reason")
        assert action["provider"] == "c411"
        assert action["torrent_id"] == INFOHASH

        click(win, "Demo")

        worker = factory.by_name("Demo")
        path = worker.kwargs["steps"].fetch_torrent(worker.page_url, tmp_path)
        assert calls == [(INFOHASH, tmp_path)]
        assert path == tmp_path / "c411.torrent"
    finally:
        drain_and_close(win, factory)
