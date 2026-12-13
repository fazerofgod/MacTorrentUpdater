"""Modèle des résultats de Search : cumul, doublons, suppression, charges."""

from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from app.ui.row_key import is_search_key, search_row_key
from app.ui.search_model import (
    INSTALL_ONLY_REASON,
    SearchResultsModel,
    mask_url,
)

TM_PAGE = "https://torrentmac.net/alpha-1-0/"
TM_PAGE_2 = "https://torrentmac.net/beta-2-0/"
C411_PAGE = "http://localhost:9696/details/42"
C411_TORRENT = "http://localhost:9696/dl/42.torrent?apikey=SECRET123"


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def providers():
    return [
        SimpleNamespace(name="torrentmac", label="TorrentMac", is_torrent=True),
        SimpleNamespace(name="c411", label="C411", is_torrent=True),
    ]


@pytest.fixture
def model(qapp):
    result = SearchResultsModel()
    result.sync_providers(providers())
    return result


def tm_hit(title="Alpha 1.0", page=TM_PAGE, version="1.0", **extra):
    return {
        "provider": "torrentmac", "title": title, "version": version,
        "page_url": page, "torrent_url": "", "downloads": [],
        "size": None, "seeders": None, "published": "", "guid": page,
        **extra,
    }


def c411_hit(title="Gamma 3", **extra):
    return {
        "provider": "c411", "title": title, "version": "",
        "page_url": C411_PAGE, "torrent_url": C411_TORRENT,
        "downloads": [
            {"label": "Torrent", "url": C411_TORRENT, "kind": "torrent"}
        ],
        "size": 1_500_000_000, "seeders": 12, "published": "", "guid": "g",
        **extra,
    }


def column_of(model, name):
    return len(model.BASE_HEADERS) + model.provider_columns.index(name)


def test_columns_are_application_sources_action(model):
    assert model.HEADERS == ["", "Application", "TorrentMac", "C411", "Action"]
    assert model.columnCount() == 5
    labels = [
        model.headerData(i, Qt.Horizontal) for i in range(model.columnCount())
    ]
    assert labels == ["", "Application", "TorrentMac", "C411", "Action"]
    assert "Version installée" not in labels
    assert "Version officielle" not in labels
    assert list(model.provider_range()) == [2, 3]
    assert model.action_column == 4


def test_add_hits_builds_rows_without_path(model):
    assert model.add_hits([tm_hit(), c411_hit()], "alpha") == (2, 0)
    assert len(model.rows) == 2
    row = model.rows[0]
    assert "path" not in row
    assert row["installation_id"] == search_row_key("torrentmac", TM_PAGE)
    assert is_search_key(row["installation_id"])
    assert row["name"] == row["display_name"] == "Alpha 1.0"
    assert row["version"] == "1.0"
    assert row["queries"] == {"alpha"}
    assert row["providers_order"] == ["torrentmac"]
    assert row["by_provider"]["torrentmac"]["update_url"] == TM_PAGE


def test_duplicates_across_runs_merge_terms(model):
    assert model.add_hits([tm_hit()], "alpha") == (1, 0)
    assert model.add_hits([tm_hit()], "alp") == (0, 1)
    assert len(model.rows) == 1
    assert model.rows[0]["queries"] == {"alpha", "alp"}
    # Une seule requête à la fois : plus de « termes » répétés sous chaque
    # ligne ; ils ne restent que dans l'infobulle du nom.
    assert "alp" not in model.rows[0]["subtitle"]
    assert "alp" in model._name_tooltip(model.rows[0])
    assert model.add_hits([tm_hit(), tm_hit(title="Beta", page=TM_PAGE_2)],
                          "alpha") == (1, 1)


def test_duplicate_falls_back_to_normalised_title(model):
    hit = c411_hit(page_url="", torrent_url="", downloads=[])
    assert model.add_hits([hit], "a") == (1, 0)
    other = dict(hit, title="  gamma   3 ")
    assert model.add_hits([other], "b") == (0, 1)
    assert model.rows[0]["queries"] == {"a", "b"}
    # même titre mais autre provider : autre ligne.
    assert model.add_hits([dict(hit, provider="torrentmac")], "c") == (1, 0)


def test_url_normalisation_ignores_scheme_and_trailing_slash(model):
    assert model.add_hits([tm_hit()], "a") == (1, 0)
    same = tm_hit(page="http://TorrentMac.net/alpha-1-0")
    assert model.add_hits([same], "b") == (0, 1)


def test_same_row_found_by_two_terms_in_one_run_counts_once(model):
    run = set()
    first = model.add_hits([tm_hit()], "a", run)
    second = model.add_hits([tm_hit()], "b", run)
    assert first == (1, 0)
    assert second == (0, 0)  # déjà ajoutée par cette recherche : pas un doublon
    assert len(model.rows) == 1
    assert model.rows[0]["queries"] == {"a", "b"}
    # La recherche suivante (nouvel ensemble) la voit comme un doublon.
    assert model.add_hits([tm_hit()], "c", set()) == (0, 1)


def test_repeated_hit_in_one_batch_is_one_row(model):
    assert model.add_hits([tm_hit(), tm_hit()], "a") == (1, 0)
    assert len(model.rows) == 1


def test_invalid_hits_are_ignored(model):
    bad = [{}, {"provider": "c411"}, {"title": "x"}, "texte", None]
    assert model.add_hits(bad, "a") == (0, 0)
    assert model.rows == []


def test_remove_rows_multi_bottom_to_top_keeps_index(model):
    model.add_hits(
        [tm_hit(f"App {n}", f"https://torrentmac.net/app-{n}/") for n in range(5)],
        "a",
    )
    keys = [r["installation_id"] for r in model.rows]
    assert model.remove_rows([3, 0, 3, 99, -1]) == 2
    assert [r["name"] for r in model.rows] == ["App 1", "App 2", "App 4"]
    assert model.row_position(keys[1]) == 0
    assert model.row_position(keys[4]) == 2
    assert model.row_position(keys[0]) == -1
    # Une ligne supprimée peut être rajoutée (index cohérent).
    assert model.add_hits([tm_hit("App 0", "https://torrentmac.net/app-0/")],
                          "z") == (1, 0)
    assert model.row_position(keys[0]) == 3


def test_remove_rows_emits_one_signal_per_row(model):
    model.add_hits(
        [tm_hit(f"App {n}", f"https://torrentmac.net/app-{n}/") for n in range(4)],
        "a",
    )
    removed = []
    model.rowsRemoved.connect(lambda parent, first, last: removed.append(first))
    model.remove_rows([1, 2])
    assert removed == [2, 1]  # du bas vers le haut


def test_clear_resets_rows_and_dedupe(model):
    model.add_hits([tm_hit(), c411_hit()], "a")
    assert model.clear() == 2
    assert model.rows == []
    assert model.add_hits([tm_hit()], "a") == (1, 0)  # plus de doublon


def test_payload_kinds_match_delegate_expectations(model):
    model.add_hits([tm_hit(), c411_hit()], "a")
    tm_cell = model.data(model.index(0, column_of(model, "torrentmac")),
                         Qt.UserRole)
    assert tm_cell["kind"] == "provider_cell"
    assert tm_cell["state"] == "current"
    assert tm_cell["version"] == "1.0"
    assert tm_cell["update_url"] == TM_PAGE
    other = model.data(model.index(0, column_of(model, "c411")), Qt.UserRole)
    assert other["kind"] == "provider_cell" and other["state"] == "pending"
    action = model.data(model.index(0, model.action_column), Qt.UserRole)
    assert action["kind"] == "torrent_downloads"
    assert action["can_update"] is True
    assert action["links"]  # sans lien le délégué peindrait « n/a »
    assert action["installation_id"] == model.rows[0]["installation_id"]
    # Pas de payload "version installée" ni "officielle".
    assert model.data(model.index(0, 1), Qt.UserRole) is None
    assert model.data(model.index(0, 1), Qt.DisplayRole) == "Alpha 1.0"
    # Aucune icône de fichier : le délégué dessine une initiale.
    assert model.data(model.index(0, 0), Qt.DecorationRole) is None


def test_update_action_enabled_only_for_torrentmac(model):
    model.add_hits(
        [
            tm_hit(),
            tm_hit("Hors site", "https://example.com/x/"),
            c411_hit(),
            {"provider": "github", "title": "Repo 1", "page_url":
             "https://github.com/a/b", "torrent_url": "", "downloads": []},
        ],
        "a",
    )
    actions = {r["provider"] + ":" + r["name"]: r["update_action"]
               for r in model.rows}
    ok = actions["torrentmac:Alpha 1.0"]
    assert ok["enabled"] and ok["page_url"] == TM_PAGE and ok["version"] == "1.0"
    assert not actions["torrentmac:Hors site"]["enabled"]
    c411 = actions["c411:Gamma 3"]
    assert not c411["enabled"]
    assert c411["reason"] == "Torrent C411 absent ou invalide"
    github = actions["github:Repo 1"]
    assert not github["enabled"]
    modes = {r["provider"]: model.data(
        model.index(i, model.action_column), Qt.UserRole)["mode"]
        for i, r in enumerate(model.rows)}
    assert modes["c411"] == "install" and modes["github"] == "open"


def test_unknown_provider_adds_a_column_and_keeps_labels(model):
    model.add_hits([{"provider": "github", "title": "Repo 1",
                     "page_url": "https://github.com/a/b"}], "a")
    assert model.provider_columns == ["torrentmac", "c411", "github"]
    assert model.provider_label("c411") == "C411"
    assert model.provider_torrent["c411"] is True
    assert model.rows[0]["provider_cells"]["github"] == "Trouvé"
    assert model.rows[0]["is_torrent"] is False


def test_sync_providers_keeps_columns_of_existing_rows(model):
    model.add_hits([c411_hit()], "a")
    assert model.sync_providers([providers()[0]]) is False  # c411 : a des lignes
    assert model.provider_columns == ["torrentmac", "c411"]
    assert model.provider_label("c411") == "C411"
    model.clear()
    assert model.sync_providers([providers()[0]]) is True  # plus de ligne c411
    assert model.provider_columns == ["torrentmac"]
    assert model.sync_providers([providers()[0]]) is False


def test_mark_installed_updates_payload(model):
    model.add_hits([tm_hit()], "a")
    key = model.rows[0]["installation_id"]
    assert model.mark_installed(key) is True
    action = model.data(model.index(0, model.action_column), Qt.UserRole)
    assert action["installed"] is True
    assert model.mark_installed("search:x:y") is False
    assert model.row_position(key) == 0


def test_menu_entries_open_and_copy_without_secret_in_labels(model):
    model.add_hits([c411_hit()], "a")
    entries = model.source_menu_entries(model.rows[0])
    kinds = [e["kind"] for e in entries]
    assert kinds == ["open", "open", "separator", "copy", "copy"]
    assert all("SECRET123" not in e.get("label", "") for e in entries)
    assert any(e.get("url") == C411_TORRENT for e in entries)  # URL réelle
    torrent = [e for e in entries if e["kind"] == "open" and e["direct"]]
    assert torrent


def test_tooltips_never_reveal_the_apikey(model):
    model.add_hits([c411_hit(page_url="")], "a")
    for column in range(model.columnCount()):
        tip = model.data(model.index(0, column), Qt.ToolTipRole)
        assert "SECRET123" not in str(tip)
    name_tip = model.data(model.index(0, 1), Qt.ToolTipRole)
    assert "apikey=***" in name_tip


def test_mask_url_masks_sensitive_query_params():
    for name in ("apikey", "jackett_apikey", "token", "api_key", "passkey"):
        masked = mask_url(f"http://h/dl?x=1&{name}=SECRET&y=2")
        assert "SECRET" not in masked
        assert "x=1" in masked and "y=2" in masked
    assert mask_url("https://torrentmac.net/a/") == "https://torrentmac.net/a/"


# --- libellé d'action par ligne (TorrentMac) -----------------------------


def tm(title="Mole 2.0", version="2.0", local=None):
    hit = {
        "provider": "torrentmac", "title": title, "version": version,
        "page_url": TM_PAGE,
    }
    if local is not None:
        hit["local"] = local
    return hit


def local(version, key="path:/Applications/Mole.app"):
    return {
        "name": "Mole", "version": version, "key": key,
        "path": "/Applications/Mole.app",
    }


@pytest.mark.parametrize(
    "installed, label, enabled",
    [
        (None, "Installer", True),
        ("1.0", "Mettre à jour", True),
        ("2.0", "À jour", False),
        ("2.1", "À jour", False),
        ("", "À jour", False),  # version installée inconnue
    ],
)
def test_per_row_action_label(model, installed, label, enabled):
    model.add_hits(
        [tm(local=None if installed is None else local(installed))], "mole"
    )
    row = model.rows[0]
    assert row["action_label"] == label
    assert row["action_enabled"] is enabled
    assert row["update_action"]["enabled"] is enabled
    assert row["update_action"]["label"] == label
    payload = model.data(
        model.index(0, model.action_column), Qt.UserRole
    )
    assert payload["action_label"] == label
    assert payload["can_update"] is enabled
    if label == "À jour":
        assert row["action_reason"].startswith("Version installée")
        assert not row.get("install_key")
    if label == "Mettre à jour":
        assert row["install_key"] == "path:/Applications/Mole.app"


def test_disk_only_match_updates_through_the_search_key(model):
    model.add_hits([tm(local=local("1.0", key=""))], "mole")
    row = model.rows[0]
    assert row["action_label"] == "Mettre à jour"
    assert "install_key" not in row


def test_unknown_result_version_is_never_proposed_as_update(model):
    model.add_hits([tm(version="", local=local("1.0"))], "mole")
    row = model.rows[0]
    assert row["action_label"] == "À jour"
    assert "version du résultat inconnue" in row["action_reason"]


def test_other_providers_have_no_row_label(model):
    model.add_hits([{
        "provider": "github", "title": "Mole 2.0", "page_url": C411_PAGE,
        "torrent_url": C411_TORRENT, "is_torrent": True,
        "local": local("1.0"),
    }], "mole")
    row = model.rows[0]
    assert "action_label" not in row and "install_key" not in row
    assert row["update_action"]["reason"] == INSTALL_ONLY_REASON
    payload = model.data(model.index(0, model.action_column), Qt.UserRole)
    assert payload["action_label"] is None


def test_row_position_and_mark_installed_follow_the_inventory_key(model):
    model.add_hits([
        tm(local=local("1.0")),
        {"provider": "torrentmac", "title": "Mole 3.0", "version": "3.0",
         "page_url": TM_PAGE_2, "local": local("1.0")},
    ], "mole")
    key = "path:/Applications/Mole.app"
    assert model.row_position(key) == 0
    assert model.positions_for_install_key(key) == [0, 1]
    assert model.mark_installed(key) is True
    assert all(r["installed"] for r in model.rows)
    assert model.mark_installed("path:/nope") is False


def test_local_is_sanitised_to_text_fields(model):
    model.add_hits([tm(local={
        "name": "Mole", "version": 1, "key": None, "path": "/x",
        "icon": "ignoré",
    })], "mole")
    assert model.rows[0]["local"] == {
        "name": "Mole", "version": "1", "key": "", "path": "/x",
    }
