"""C411 installable : infohash, téléchargement t=get, choix de source, routage."""

import json
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from app.core.providers.torznab import (
    TorznabError,
    TorznabProvider,
    parse_caps,
    parse_feed,
)
from app.core.scraper import MultiProviderScraper
from app.core.settings_manager import SettingsManager
from app.core.sources import describe_sources
from app.ui.install_manager import InstallManager, _Job
from app.ui.table_model import ApplicationTableModel
from test_torznab_provider import (
    BASE,
    CAPS,
    KEY,
    FakeResponse,
    FakeSession,
    make,
    ok,
)

HASH = "9b3b" + "a" * 36
OTHER = "c" * 40
PAGE = f"https://c411.org/torrents/{HASH}"
ITEM_FEED = f"""<?xml version="1.0"?>
<rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed">
<channel><item>
<title>Mole 2.1.0 macOS</title><guid>{HASH}</guid><link>{PAGE}</link>
<enclosure url="https://c411.org/api?t=get&amp;id={HASH}&amp;apikey={KEY}"
 length="10" type="application/x-bittorrent"/>
<torznab:attr name="infohash" value="{HASH}"/>
<torznab:attr name="seeders" value="3"/>
</item></channel></rss>""".encode()
TORRENT = (
    b"d4:infod6:lengthi1e4:name1:a12:piece lengthi16384e6:pieces20:"
    + b"x" * 20 + b"ee"
)
TM_PAGE = "https://torrentmac.net/mole/"
TM_TORRENT = "https://torrentmac.net/mole.torrent"


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


# --- analyse ------------------------------------------------------------


def test_item_keeps_infohash_only_and_never_the_key():
    (hit,) = parse_feed(ITEM_FEED, "c411", 5, KEY)
    assert hit["torrent_id"] == HASH
    assert hit["page_url"] == PAGE and hit["torrent_url"] is None
    assert hit["downloads"] == []
    assert KEY not in json.dumps(hit)


def test_item_without_infohash_has_no_torrent_id():
    feed = ITEM_FEED.replace(HASH.encode(), b"abc")
    (hit,) = parse_feed(feed, "c411", 5)
    assert "torrent_id" not in hit


def test_parse_caps_reads_subcategories_once():
    caps = CAPS.replace(
        b"</categories>",
        b'<category id="4030" name="PC/0day"/>'
        b'<category id="4030" name="PC/Mac"/></categories>',
    )
    # Un id, une entrée ; ses noms distincts sont tous gardés (C411 : 4030).
    assert parse_caps(caps) == [
        {"id": "4000", "name": "PC"},
        {"id": "4030", "name": "PC/Mac · PC/0day"},
        {"id": "2000", "name": "Movies"},
    ]


# --- download_torrent ---------------------------------------------------


def test_download_torrent_builds_get_url_and_writes_file(tmp_path):
    provider = make(FakeResponse(200, TORRENT), base="https://c411.org/api")
    path = provider.download_torrent(HASH, tmp_path)
    url, _ = provider.session.calls[0]
    assert url == f"https://c411.org/api?t=get&id={HASH}&apikey={KEY}"
    assert path.read_bytes() == TORRENT and path.parent == tmp_path


def test_download_torrent_refuses_bad_id_without_request(tmp_path):
    provider = make()
    for bad in ("", "abc", HASH + "0", "../" + HASH[3:], None):
        with pytest.raises(TorznabError):
            provider.download_torrent(bad, tmp_path)
    assert provider.session.calls == []


def test_download_torrent_refuses_other_host_redirect(tmp_path):
    redirect = FakeResponse(302, b"", {"Location": "https://evil.example/x"})
    provider = make(redirect, base="https://c411.org/api")
    with pytest.raises(TorznabError) as caught:
        provider.download_torrent(HASH, tmp_path)
    assert len(provider.session.calls) == 1
    assert KEY not in caught.value.reason


def test_download_torrent_network_error_hides_the_key(tmp_path):
    provider = make(FakeResponse(500), base="https://c411.org/api")
    with pytest.raises(TorznabError) as caught:
        provider.download_torrent(HASH, tmp_path)
    assert KEY not in caught.value.reason and KEY not in str(caught.value)
    assert caught.value.__cause__ is None


def test_download_torrent_rejects_non_torrent_body(tmp_path):
    provider = make(ok(b"<html>login</html>"), base="https://c411.org/api")
    with pytest.raises(TorznabError):
        provider.download_torrent(HASH, tmp_path)
    assert list(tmp_path.iterdir()) == []


# --- catégories ---------------------------------------------------------


def test_categories_default_override_and_validation(tmp_path):
    settings = SettingsManager(tmp_path / "settings.json")
    settings.update_builtin_source(
        "c411", {"base_url": BASE, "api_key": KEY, "categories": "4030, 4050"}
    )
    row = {r["name"]: r for r in describe_sources(
        settings.get_sources_config())}["c411"]
    assert row["config"]["categories"] == "4030,4050"
    with pytest.raises(ValueError):
        settings.update_builtin_source("c411", {"categories": "abc"})
    settings.update_builtin_source("c411", {"categories": "4030"})  # défaut
    assert "categories" not in settings.get_builtin_override("c411")


def test_search_uses_configured_categories():
    provider = make(ok(ITEM_FEED))
    provider.apply_override({"categories": "4030,4050"})
    provider.search_results("Mole")
    assert "cat=4030%2C4050" in provider.session.calls[0][0]


# --- choix de source (Updates) -----------------------------------------


def action_for(tm_version, c411_version, *, torrent_id=HASH, installed="1.0"):
    providers = {}
    if tm_version:
        providers["torrentmac"] = {
            "latest_version": tm_version, "update_url": TM_PAGE,
            "torrent_url": TM_TORRENT,
        }
    if c411_version:
        providers["c411"] = {
            "latest_version": c411_version, "update_url": PAGE,
            "torrent_url": None, **({"torrent_id": torrent_id} if torrent_id else {}),
        }
    model = ApplicationTableModel()
    model.add_rows([{
        "name": "Mole", "path": "/Applications/Mole.app",
        "version": installed, "by_provider": providers,
    }])
    return model.rows[0]["update_action"]


def test_newer_c411_wins():
    action = action_for("2.0", "2.1")
    assert action["enabled"] and action["provider"] == "c411"
    assert action["torrent_id"] == HASH and action["version"] == "2.1"
    assert action["page_url"] == PAGE
    assert KEY not in json.dumps(action)


def test_tie_goes_to_torrentmac():
    action = action_for("2.0", "2.0")
    assert action["provider"] == "torrentmac" and action["page_url"] == TM_PAGE


def test_older_c411_loses_and_c411_alone_is_installable():
    assert action_for("2.0", "1.5")["provider"] == "torrentmac"
    alone = action_for(None, "2.1")
    assert alone["enabled"] and alone["provider"] == "c411"


def test_c411_without_torrent_id_is_never_installable():
    action = action_for("2.0", "2.5", torrent_id="")
    assert action["provider"] == "torrentmac" and action["version"] == "2.0"
    assert not action_for(None, "2.5", torrent_id="")["enabled"]


def test_c411_not_newer_than_installed_is_not_proposed():
    assert not action_for(None, "1.0")["enabled"]


# --- scraper : aucune clé dans by_provider -----------------------------


def test_scraper_entry_carries_torrent_id_not_the_key():
    provider = make(ok(ITEM_FEED))
    scraper = MultiProviderScraper(providers=[provider])
    _name, entry = scraper._query(provider, "c411", "Mole")
    assert entry["torrent_id"] == HASH
    assert KEY not in json.dumps(entry)


# --- routage de l'étape fetch_torrent ----------------------------------


class Recorder:
    def __init__(self):
        self.calls = []

    def download_torrent(self, torrent_id, destination):
        self.calls.append((torrent_id, destination))
        return Path(destination) / "x.torrent"


def route(manager, provider, torrent_id=""):
    job = _Job("k", {}, TM_PAGE, Path("t"), Path("w"), None,
               provider=provider, torrent_id=torrent_id)
    return manager._route_fetch(job, lambda page, d: ("torrentmac", page, d))


def test_fetch_torrent_routing(qapp):
    recorder = Recorder()
    manager = InstallManager(
        provider_resolver=lambda name: recorder if name == "c411" else None
    )
    assert route(manager, "torrentmac")(TM_PAGE, "d") == (
        "torrentmac", TM_PAGE, "d"
    )
    assert route(manager, "")(TM_PAGE, "d")[0] == "torrentmac"
    route(manager, "c411", HASH)(PAGE, "dir")
    assert recorder.calls == [(HASH, "dir")]
    with pytest.raises(ValueError):
        route(manager, "inconnu", HASH)(PAGE, "dir")
    manager.deleteLater()
