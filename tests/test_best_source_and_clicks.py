"""is_torrent, meilleure source, grille compacte et clics sans lancement."""

import warnings
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QStyleOptionViewItem

from app.core.providers import DEFAULT_PROVIDERS
from app.core.providers.custom import CustomSiteProvider, validate_source_config
from app.core.scraper import MultiProviderScraper
from app.core.settings_manager import SettingsManager
from app.core.sources import build_providers, describe_sources
from app.ui import main_window as mw
from app.ui import theme
from app.ui.compact_grid import compact_grid, source_tooltip
from app.ui.provider_cell_delegate import ProviderCellDelegate
from app.ui.table_model import (
    ApplicationTableModel,
    best_update,
    format_version,
    same_version,
    source_button_text,
    source_menu_entries,
)

URL = "https://exemple.com/?s={query}"


# --- is_torrent ----------------------------------------------------------


def test_custom_is_torrent_persisted_and_default_false():
    assert validate_source_config(
        {"label": "A", "search_url": URL}
    )["is_torrent"] is False
    config = validate_source_config(
        {"label": "A", "search_url": URL, "is_torrent": True}
    )
    assert config["is_torrent"] is True
    assert CustomSiteProvider(config).is_torrent is True
    # Ancienne configuration sans clé.
    assert CustomSiteProvider({"label": "A", "search_url": URL}).is_torrent is False
    # Le garde de structure ne dépend plus du nombre de clés.
    with pytest.raises(ValueError):
        validate_source_config(
            {"label": "A", "search_url": URL, "name_xpath": ".//b"}
        )


def test_builtin_defaults_and_override_reset(tmp_path):
    flags = {p.name: p.is_torrent for p in DEFAULT_PROVIDERS}
    assert flags == {
        "torrentmac": True, "macappdownload": False,
        "homebrew": False, "github": False, "c411": True,
    }
    settings = SettingsManager(str(tmp_path / "s.json"))
    assert settings.update_builtin_source(
        "torrentmac", {"is_torrent": False}
    ) == {"is_torrent": False}
    settings.update_builtin_source("homebrew", {"is_torrent": True})
    providers = {
        p.name: p for p in build_providers(settings.get_sources_config())
    }
    assert providers["torrentmac"].is_torrent is False
    assert providers["homebrew"].is_torrent is True
    assert DEFAULT_PROVIDERS[0].is_torrent is True  # défaut jamais muté

    rows = {r["name"]: r for r in describe_sources(settings.get_sources_config())}
    assert rows["torrentmac"]["is_torrent"] is False
    assert rows["torrentmac"]["config"]["is_torrent"] is False
    assert rows["torrentmac"]["overridden"] is True
    assert rows["homebrew"]["config"]["is_torrent"] is True

    # Valeur égale au défaut de la classe : pas de surcharge conservée.
    assert settings.update_builtin_source(
        "torrentmac", {"is_torrent": True}
    ) == {}
    settings.update_builtin_source("homebrew", {"is_torrent": True})
    settings.reset_builtin_source("homebrew")
    providers = {
        p.name: p for p in build_providers(settings.get_sources_config())
    }
    assert providers["homebrew"].is_torrent is False


def test_describe_sources_custom_and_old_config():
    rows = describe_sources({"custom_sources": [
        {"label": "Un", "search_url": URL, "is_torrent": True},
        {"label": "Deux", "search_url": "https://deux.example/?s={query}"},
    ]})
    custom = {r["name"]: r for r in rows if not r["builtin"]}
    assert custom["un"]["is_torrent"] is True
    assert custom["un"]["config"]["is_torrent"] is True
    assert custom["deux"]["is_torrent"] is False


def test_scraper_propagates_is_torrent():
    class Fake:
        def __init__(self, name, flag):
            self.name, self.is_torrent = name, flag

        def search(self, _app):
            return {"latest_version": "2.0", "update_url": "https://x.org/"}

    result = MultiProviderScraper([Fake("a", True), Fake("b", False)]).search("X")
    assert result["by_provider"]["a"]["is_torrent"] is True
    assert result["by_provider"]["b"]["is_torrent"] is False


# --- best_update ---------------------------------------------------------


def row(installed="1.0", **providers):
    return {
        "name": "Example", "path": "/Applications/Example.app",
        "version": installed,
        "by_provider": {
            name: {"latest_version": version,
                   "update_url": f"https://{name}.example/page"}
            for name, version in providers.items()
        },
    }


LABELS = {"a": "A", "b": "B", "c": "C"}


def test_highest_version_wins_even_if_not_torrent():
    best = best_update(
        row(a="2.0", b="3.0"), LABELS, {"a": True, "b": False}
    )
    assert (best["label"], best["version"]) == ("B", "3.0")
    assert best["is_torrent"] is False
    assert [o["label"] for o in best["others"]] == ["A"]
    assert best["others"][0]["is_torrent"] is True
    assert best["url"] == "https://b.example/page"
    assert best["provider"] == "b"


def test_tie_prefers_torrent_then_column_order():
    best = best_update(row(a="2.0", b="2.0"), LABELS, {"a": False, "b": True})
    assert best["label"] == "B"
    best = best_update(row(b="2.0", a="2.0"), LABELS, {})
    assert best["label"] == "A"  # ordre des colonnes, pas celui du cache
    assert [o["label"] for o in best["others"]] == ["B"]


def test_equal_lower_and_non_numeric_excluded():
    assert best_update(row(a="1.0", b="0.9", c="beta"), LABELS, {}) is None
    best = best_update(row(a="2.0", b="beta", c="1.0"), LABELS, {})
    assert best["others"] == []


def test_official_candidate_and_ordering():
    r = row(a="2.0")
    r["build_version"] = "100"
    r["official_update"] = {
        "status": "available", "installed_version": "1.0",
        "installed_build": "100", "latest_version": "2.0",
        "latest_build": "200", "url": "https://off.example/x",
    }
    best = best_update(r, LABELS, {})
    assert best["label"] == "A"  # égalité : l'officiel passe en dernier
    assert best["others"][0]["label"] == "Officiel"
    r["official_update"]["latest_version"] = "5.0"
    best = best_update(r, LABELS, {})
    assert (best["label"], best["provider"]) == ("Officiel", "official")
    assert best["url"] == "https://off.example/x"


def test_model_prefers_current_flag_over_cache(qapp):
    model = ApplicationTableModel()
    r = row(a="2.0")
    r["by_provider"]["a"]["is_torrent"] = True  # valeur mémorisée
    r["by_provider"]["b"] = {
        "latest_version": "2.0", "update_url": "https://b.example/p",
        "is_torrent": False,
    }
    model.add_rows([r])
    assert model.rows[0]["best_update"]["provider"] == "a"  # cache seul
    model.set_provider_columns([
        SimpleNamespace(name="a", label="A", is_torrent=False),
        SimpleNamespace(name="b", label="B", is_torrent=True),
    ])
    assert model.rows[0]["best_update"]["provider"] == "b"  # source actuelle


# --- clics et vue compacte -----------------------------------------------


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(qapp, tmp_path, monkeypatch):
    path = str(tmp_path / "settings.json")
    monkeypatch.setattr(mw, "SettingsManager", lambda _p: SettingsManager(path))
    providers = [
        SimpleNamespace(name="torrentmac", label="TorrentMac",
                        base_url="", is_torrent=True),
        SimpleNamespace(name="brew", label="Brew", base_url="",
                        is_torrent=False),
    ]
    monkeypatch.setattr(mw, "build_providers", lambda _c: providers)
    cache = Mock()
    cache.load.return_value = {}
    window = mw.MainWindow(Mock(), SimpleNamespace(providers=providers), cache)
    window.settings.set_ui_option("open_links_at_download", False)
    QApplication.processEvents()  # init_load différé : avant d'ajouter les lignes
    window._ensure_provider_columns()
    window.model.add_rows([
        {"name": "Alpha", "path": "/nope/Alpha.app", "version": "1.0",
         "by_provider": {
             "torrentmac": {"latest_version": "2.0",
                            "update_url": "https://tm.example/alpha"},
             "brew": {"latest_version": "2.0",
                      "update_url": "https://brew.example/alpha"}}},
        {"name": "Beta", "path": "/nope/Beta.app", "version": "1.0",
         "by_provider": {"brew": {"latest_version": "2.0"}}},
    ])
    window.resize(1300, 600)
    window.show()
    QApplication.processEvents()
    yield window
    window.close()


@pytest.fixture
def launches(win, monkeypatch):
    """Remplace tout ce qui pourrait lancer l'application ou un processus."""
    spies = SimpleNamespace(
        url=Mock(), app=Mock(), about=Mock(), run=Mock()
    )
    monkeypatch.setattr(win, "_open_url", spies.url)
    monkeypatch.setattr(win.about_handler, "fallback_open_app", spies.app)
    monkeypatch.setattr(win.about_handler, "try_open_about_only", spies.about)
    monkeypatch.setattr(
        "app.ui.main_window_parts.about_handler.subprocess.run", spies.run
    )
    return spies


def click(win, column, row_pos, point):
    index = win.proxy.index(row_pos, column)
    rect = win.table.visualRect(index)
    QTest.mouseClick(
        win.table.viewport(), Qt.LeftButton, pos=QPoint(
            rect.left() + point.x(), rect.top() + point.y()
        ),
    )
    QApplication.processEvents()


def cell_rect(win, column, row_pos=0):
    return win.table.visualRect(win.proxy.index(row_pos, column))


def local(zone, rect):
    return zone.center() - rect.topLeft()


def assert_no_launch(spies):
    spies.app.assert_not_called()
    spies.about.assert_not_called()
    spies.run.assert_not_called()


def test_standard_provider_badge_opens_link_only(win, launches):
    win.set_view_mode("standard", persist=False)
    column = win.model.provider_range()[0]
    rect = cell_rect(win, column)
    badge = win.provider_delegate._badge_rect(rect.translated(-rect.topLeft()))
    click(win, column, 0, badge.center())
    launches.url.assert_called_once_with("https://tm.example/alpha")
    assert_no_launch(launches)


def test_standard_badge_without_url_does_nothing(win, launches):
    win.set_view_mode("standard", persist=False)
    column = win.model.provider_range()[1]  # Beta / brew : sans URL
    rect = cell_rect(win, column, 1)
    badge = win.provider_delegate._badge_rect(rect.translated(-rect.topLeft()))
    click(win, column, 1, badge.center())
    launches.url.assert_not_called()
    assert_no_launch(launches)


def test_standard_title_and_blank_zones(win, launches):
    win.set_view_mode("standard", persist=False)
    rect = cell_rect(win, 1)
    layout = win.provider_delegate.standard_layout(rect.translated(-rect.topLeft()))
    # Option désactivée : ni titre, ni icône, ni espace libre ne lancent.
    for zone in ("title", "icon"):
        click(win, 1, 0, layout[zone].center())
    click(win, 1, 0, QPoint(rect.width() // 2 + 40, rect.height() - 3))
    assert_no_launch(launches)
    # Option activée : le titre lance l'application, pas le reste.
    win.action_launch_app_on_title_click.setChecked(True)
    assert win.settings.get_ui_option("launch_app_on_title_click") is True
    click(win, 1, 0, layout["title"].center())
    launches.app.assert_called_once()
    launches.app.reset_mock()
    click(win, 1, 0, QPoint(rect.width() // 2 + 40, rect.height() - 3))
    launches.app.assert_not_called()


def test_hide_click_hides_row(win, launches):
    win.set_view_mode("standard", persist=False)
    rect = cell_rect(win, 1)
    hide = win.provider_delegate._hide_rect(rect.translated(-rect.topLeft()))
    count = win.proxy.rowCount()
    click(win, 1, 0, hide.center())
    assert win.proxy.rowCount() == count - 1
    assert_no_launch(launches)


def test_compact_grid_view_only_rows_with_best_update(win, launches):
    win.model.add_rows([
        {"name": "Gamma", "path": "/nope/Gamma.app", "version": "1.0",
         "build_version": "5",
         "by_provider": {},
         "official_update": {"status": "available", "installed_version": "1.0",
                            "installed_build": "5", "latest_build": "9"}},
    ])
    assert win.model.rows[2]["has_update"] is True
    assert win.model.rows[2]["best_update"] is None
    win.set_view_mode("compact", persist=False)
    QApplication.processEvents()
    names = [
        win.proxy.index(r, 1).data() for r in range(win.proxy.rowCount())
    ]
    assert names == ["Alpha", "Beta"]
    assert win.view_compact_btn.text() == "Vue compacte (2)"


def spy(signal):
    """Remplace tous les récepteurs d'un signal par un espion."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            signal.disconnect()
        except (RuntimeError, TypeError):
            pass
    mock = Mock()
    signal.connect(mock)
    return mock


TORRENT_PAGE = "https://www.torrentmac.net/delta/"
TORRENT_FILE = "https://www.torrentmac.net/files/delta.torrent"


def add_update_rows(win):
    """Delta : torrent = meilleure version (bouton) ; Echo : brew plus haut."""
    win.model.add_rows([
        {"name": "Delta", "path": "/nope/Delta.app", "version": "1.0",
         "by_provider": {"torrentmac": {
             "latest_version": "3.0", "update_url": TORRENT_PAGE,
             "torrent_url": TORRENT_FILE}}},
        {"name": "Echo", "path": "/nope/Echo.app", "version": "1.0",
         "by_provider": {
             "torrentmac": {
                 "latest_version": "3.0", "update_url": TORRENT_PAGE + "e/",
                 "torrent_url": TORRENT_FILE},
             "brew": {"latest_version": "4.0",
                      "update_url": "https://brew.example/echo"}}},
    ])
    QApplication.processEvents()


def proxy_row(win, name):
    return [
        win.proxy.index(r, 1).data() for r in range(win.proxy.rowCount())
    ].index(name)


def test_compact_clicks(win, launches):
    win.set_view_mode("compact", persist=False)
    QApplication.processEvents()
    assert win.table.verticalHeader().defaultSectionSize() == 56
    row0 = win.model.rows[win.proxy.mapToSource(win.proxy.index(0, 1)).row()]
    assert row0["name"] == "Alpha"
    best = row0["best_update"]
    assert best["provider"] == "torrentmac"  # égalité : torrent d'abord
    assert [o["label"] for o in best["others"]] == ["Brew"]
    menu = spy(win.provider_delegate.source_menu_requested)
    update = spy(win.provider_delegate.update_clicked)

    rect = cell_rect(win, 1, 0)
    grid = compact_grid(rect.translated(-rect.topLeft()), win.table.font())

    # Zone principale du bouton : ouvre la page de la meilleure source.
    click(win, 1, 0, grid["source_main"].center())
    launches.url.assert_called_once_with("https://tm.example/alpha")
    launches.url.reset_mock()
    menu.assert_not_called()

    # Chevron : demande le menu (indice de la ligne, position globale),
    # sans ouvrir de page.
    click(win, 1, 0, grid["source_arrow"].center())
    launches.url.assert_not_called()
    menu.assert_called_once()
    index, point = menu.call_args.args
    assert (index.row(), index.column()) == (0, 1)
    assert isinstance(point, QPoint)
    anchor = grid["source"].bottomLeft() + QPoint(0, 1) + rect.topLeft()
    assert point == win.table.viewport().mapToGlobal(anchor)

    # Zones neutres : installée, zone « mise à jour » (aucun torrent ici),
    # espace libre.
    for zone in (grid["installed"], grid["update"]):
        click(win, 1, 0, zone.center())
    click(win, 1, 0, QPoint(grid["name"].right() + 2, 2))
    launches.url.assert_not_called()
    update.assert_not_called()
    menu.assert_called_once()
    assert_no_launch(launches)

    # Titre et icône : seulement avec l'option.
    click(win, 1, 0, grid["name"].center())
    click(win, 1, 0, grid["icon"].center())
    assert_no_launch(launches)
    win.action_launch_app_on_title_click.setChecked(True)
    click(win, 1, 0, grid["name"].center())
    launches.app.assert_called_once()
    launches.app.reset_mock()
    click(win, 1, 0, grid["installed"].center())
    launches.app.assert_not_called()


def test_compact_has_no_hide_hit_area(win, launches):
    win.set_view_mode("compact", persist=False)
    QApplication.processEvents()
    delegate = win.provider_delegate
    index = win.proxy.index(0, 1)
    rect = cell_rect(win, 1, 0)
    local = rect.translated(-rect.topLeft())
    actions = {
        delegate.hit_action(
            index, local, QPoint(x, local.center().y()), win.table.font()
        )[0]
        for x in range(local.left(), local.right() + 1, 3)
    }
    assert "hide" not in actions
    assert actions <= {None, "link", "source_menu", "update", "application"}
    # Cliquer au bord droit n'ignore rien : le masquage passe par le menu.
    count = win.proxy.rowCount()
    click(win, 1, 0, QPoint(local.right() - 20, local.center().y()))
    assert win.proxy.rowCount() == count
    # L'API reste utilisable : le signal masque bien la ligne.
    delegate.hide_requested.emit(index)
    assert win.proxy.rowCount() == count - 1


def test_compact_source_without_url_main_is_not_clickable(win, launches):
    win.set_view_mode("compact", persist=False)
    QApplication.processEvents()
    assert win.proxy.index(1, 1).data() == "Beta"
    row = win.model.rows[1]
    assert row["best_update"]["url"] is None
    menu = spy(win.provider_delegate.source_menu_requested)
    rect = cell_rect(win, 1, 1)
    grid = compact_grid(rect.translated(-rect.topLeft()), win.table.font())
    click(win, 1, 1, grid["source_main"].center())
    launches.url.assert_not_called()
    assert_no_launch(launches)
    menu.assert_not_called()
    delegate = win.provider_delegate
    index = win.proxy.index(1, 1)
    local = rect.translated(-rect.topLeft())
    assert delegate.hit_action(
        index, local, grid["source_main"].center(), win.table.font()
    ) == (None, None)
    # Le chevron reste actif : le menu contient au moins « Ignorer ».
    assert delegate.hit_action(
        index, local, grid["source_arrow"].center(), win.table.font()
    ) == ("source_menu", None)
    click(win, 1, 1, grid["source_arrow"].center())
    menu.assert_called_once()
    assert menu.call_args.args[0].row() == 1


def test_compact_update_button_click_only_when_shown(win, launches):
    add_update_rows(win)
    win.set_view_mode("compact", persist=False)
    QApplication.processEvents()
    delegate = win.provider_delegate
    update = spy(delegate.update_clicked)
    menu = spy(delegate.source_menu_requested)
    font = win.table.font()

    # Delta : le torrent porte la meilleure version -> bouton cliquable.
    delta = win.model.rows[
        win.proxy.mapToSource(win.proxy.index(proxy_row(win, "Delta"), 1)).row()
    ]
    assert delta["update_action"]["enabled"] is True
    pos = proxy_row(win, "Delta")
    rect = cell_rect(win, 1, pos)
    local = rect.translated(-rect.topLeft())
    grid = compact_grid(local, font)
    button = ProviderCellDelegate._compact_update_rect(grid["update"])
    index = win.proxy.index(pos, 1)
    assert delegate.hit_action(index, local, button.center(), font) == (
        "update", None
    )
    click(win, 1, pos, button.center())
    update.assert_called_once()
    assert update.call_args.args[0].row() == pos
    assert update.call_args.args[0].column() == 1
    launches.url.assert_not_called()
    menu.assert_not_called()
    update.reset_mock()
    # Autour du bouton : rien.
    click(win, 1, pos, grid["installed"].center())
    click(win, 1, pos, QPoint(grid["update"].right() + 6, local.center().y()))
    update.assert_not_called()

    # Echo : brew 4.0 > torrent 3.0 -> pas de bouton, donc pas de clic.
    pos = proxy_row(win, "Echo")
    echo = win.model.rows[
        win.proxy.mapToSource(win.proxy.index(pos, 1)).row()
    ]
    assert echo["update_action"]["enabled"] is True
    assert echo["best_update"]["version"] == "4.0"
    rect = cell_rect(win, 1, pos)
    local = rect.translated(-rect.topLeft())
    grid = compact_grid(local, font)
    button = ProviderCellDelegate._compact_update_rect(grid["update"])
    assert delegate.hit_action(
        win.proxy.index(pos, 1), local, button.center(), font
    ) == (None, None)
    click(win, 1, pos, button.center())
    update.assert_not_called()


def test_compact_cell_paints_with_source_button_and_update(win):
    add_update_rows(win)
    win.set_view_mode("compact", persist=False)
    QApplication.processEvents()
    win.table.viewport().grab()  # peinture réelle sans erreur
    assert not win.table.grab().isNull()


# --- bouton source : libellé, menu, infobulle (données pures) --------------


def test_format_version_and_button_text():
    assert format_version("2.0") == "v2.0"
    assert format_version("v2.0") == "v2.0"
    assert format_version("V2.0") == "v2.0"
    assert format_version("build 200") == "build 200"
    assert format_version(None) == "" and format_version("  ") == ""
    best = {"label": "TorrentMac", "version": "2.1.3"}
    assert source_button_text(best) == "TorrentMac · v2.1.3"
    assert source_button_text({"label": "Brew", "version": "v9"}) == (
        "Brew · v9"
    )
    assert source_button_text({"label": "Officiel", "version": "build 7"}) == (
        "Officiel · build 7"
    )


def test_same_version_is_normalised():
    assert same_version("2.0", "v2.0.0")
    assert same_version("V1.10", "1.10")
    assert not same_version("1.9", "1.10")
    assert same_version("build 7", "BUILD 7")
    assert not same_version(None, "1.0") and not same_version("", "")


def menu_row(**providers):
    model = ApplicationTableModel()
    model.add_rows([row(**providers)])
    return model.rows[0]


def test_source_menu_entries_order_and_content():
    r = menu_row(a="2.0", b="3.0", c="1.5")
    r["best_update"]["label"] = "B"
    entries = source_menu_entries(r)
    kinds = [e["kind"] for e in entries]
    assert kinds == ["open", "open", "open", "separator", "hide"]
    best_label = source_button_text(r["best_update"])
    assert entries[0] == {
        "kind": "open",
        "label": f"Ouvrir la page de {best_label}",
        "url": r["best_update"]["url"],
        "is_torrent": r["best_update"]["is_torrent"],
    }
    others = r["best_update"]["others"]
    assert [e["label"] for e in entries[1:3]] == [
        source_button_text(o) for o in others
    ]
    assert [e["url"] for e in entries[1:3]] == [o["url"] for o in others]
    assert entries[-1] == {
        "kind": "hide", "label": "Ignorer les mises à jour"
    }


def test_source_menu_entries_skip_entries_without_url_and_without_best():
    r = {"best_update": {
        "label": "A", "version": "2.0", "url": None, "is_torrent": False,
        "others": [
            {"label": "B", "version": "1.5", "url": None, "is_torrent": False},
            {"label": "C", "version": "1.2", "url": "https://c.example/",
             "is_torrent": True},
        ],
    }}
    entries = source_menu_entries(r)
    assert [e["kind"] for e in entries] == ["open", "separator", "hide"]
    assert entries[0]["label"] == "C · v1.2"
    assert entries[0]["is_torrent"] is True
    # Sans meilleure source : seulement « Ignorer », sans séparateur.
    assert source_menu_entries({"best_update": None}) == [
        {"kind": "hide", "label": "Ignorer les mises à jour"}
    ]
    assert source_menu_entries({}) == source_menu_entries({"best_update": None})


def test_source_menu_entries_apply_safe_link():
    r = {"best_update": {
        "label": "A", "version": "2.0", "url": "javascript:alert(1)",
        "is_torrent": False,
        "others": [
            {"label": "B", "version": "1.5", "url": "javascript:alert(2)"},
            {"label": "C", "version": "1.2", "url": "https://c.example/p"},
            {"label": "D", "version": "1.1", "url": "https://x.com/\x00a"},
            {"label": "E", "version": "1.0", "url": "file:///etc/passwd"},
        ],
    }}

    entries = source_menu_entries(r)

    assert [e["kind"] for e in entries] == ["open", "separator", "hide"]
    assert entries[0]["url"] == "https://c.example/p"
    assert not any("javascript" in str(e.get("url")) for e in entries)


def test_source_menu_entries_unsafe_best_url_is_dropped():
    r = {"best_update": {
        "label": "A", "version": "2.0", "url": "javascript:alert(1)",
        "others": [],
    }}

    assert source_menu_entries(r) == [
        {"kind": "hide", "label": "Ignorer les mises à jour"}
    ]


@pytest.mark.parametrize(
    "others",
    [[None], [None, "x", 3, ["https://a.example/"]], "pas une liste", 5,
     [{"label": "B", "url": "https://b.example/"}, None]],
)
def test_source_menu_entries_tolerate_malformed_others(others):
    r = {"best_update": {
        "label": "A", "version": "2.0", "url": "https://a.example/",
        "others": others,
    }}

    entries = source_menu_entries(r)

    assert entries[0]["url"] == "https://a.example/"
    assert entries[-1]["kind"] == "hide"
    assert all(e["kind"] != "open" or e["url"].startswith("https://")
               for e in entries)


@pytest.mark.parametrize(
    "value",
    ["https://x.com/\x00a", "https://x.com/\x7fa", "https://x.com/\x1ba",
     "https://x.com/a b", "https://x.com/\n"],
)
def test_safe_link_rejects_control_characters(value):
    from app.ui.table_model import safe_link

    assert safe_link(value) is None
    assert safe_link(value, allow_magnet=True) is None


def test_source_tooltip_lists_site_version_torrent_and_others():
    best = {
        "label": "TorrentMac", "version": "2.0", "url": "https://x.example/",
        "is_torrent": True,
        "others": [{"label": "Brew", "version": "2.0", "url": None,
                    "is_torrent": False}],
    }
    tip = source_tooltip(best)
    assert tip.splitlines()[0] == "TorrentMac · v2.0"
    assert "Torrent" in tip
    assert "Aussi disponible sur :" in tip and "Brew 2.0" in tip
    plain = source_tooltip({
        "label": "Brew", "version": "1", "url": None, "is_torrent": False,
        "others": [],
    })
    assert "Aussi disponible" not in plain and "Torrent" not in plain


# --- peinture du bouton scindé ---------------------------------------------

CELL = QRect(0, 0, 900, 56)


def paint_compact(model, *, best_row=0):
    delegate = ProviderCellDelegate()
    delegate.compact = True
    image = QImage(CELL.size(), QImage.Format_ARGB32)
    image.fill(QColor(theme.BG_SURFACE))
    option = QStyleOptionViewItem()
    option.rect = QRect(CELL)
    option.font = QApplication.font()
    painter = QPainter(image)
    try:
        delegate._paint_application(painter, option, model.index(best_row, 1))
    finally:
        painter.end()
    return image, compact_grid(CELL, QApplication.font())


def count(image, color, rect):
    target = QColor(color).rgb()
    return sum(
        1
        for x in range(rect.left(), rect.right() + 1)
        for y in range(rect.top(), rect.bottom() + 1)
        if image.pixelColor(x, y).rgb() == target
    )


def test_split_button_paints_main_arrow_and_chevron(qapp):
    model = ApplicationTableModel()
    model.add_rows([row(a="2.0")])
    image, grid = paint_compact(model)
    assert count(image, theme.SOURCE_BUTTON_BG, grid["source_main"]) > 1500
    assert count(image, theme.SOURCE_BUTTON_BG, grid["source_arrow"]) > 300
    assert count(image, theme.SOURCE_BUTTON_DIVIDER, grid["source_arrow"]) > 10
    # Texte (main) et chevron (arrow) dans la couleur du bouton.
    assert count(image, theme.SOURCE_BUTTON_FG, grid["source_main"]) > 20
    # Chevron antialiasé : pixels qui ne sont ni le fond ni le séparateur.
    inner = grid["source_arrow"].adjusted(5, 5, -5, -5)  # hors coins arrondis
    ink = sum(
        1
        for x in range(inner.left(), inner.right() + 1)
        for y in range(inner.top(), inner.bottom() + 1)
        if image.pixelColor(x, y).rgb() != QColor(theme.SOURCE_BUTTON_BG).rgb()
    )
    assert ink >= 6
    # Ni ancienne zone « Disponible », ni « Ignorer » : rien d'accent hors
    # du bouton source (plus de zone texte accent ni de pastille torrent).
    outside = QRect(
        grid["installed"].right() + 1, 0,
        grid["source"].left() - grid["installed"].right() - 2, 56,
    )
    assert count(image, theme.ACCENT, outside) == 0
    assert count(image, theme.TEXT_MUTED, QRect(
        grid["update"].left(), 0, grid["update"].width(), 56
    )) == 0


def test_split_button_main_is_disabled_without_url(qapp):
    model = ApplicationTableModel()
    r = row(a="2.0")
    r["by_provider"]["a"]["update_url"] = None
    model.add_rows([r])
    assert model.rows[0]["best_update"]["url"] is None
    image, grid = paint_compact(model)
    assert count(
        image, theme.SOURCE_BUTTON_DISABLED_BG, grid["source_main"]
    ) > 1500
    assert count(image, theme.SOURCE_BUTTON_BG, grid["source_main"]) == 0
    # Le chevron, lui, reste actif.
    assert count(image, theme.SOURCE_BUTTON_BG, grid["source_arrow"]) > 300


def test_split_button_label_is_elided_inside_main_zone(qapp):
    model = ApplicationTableModel()
    r = row(a="2.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.1")
    model.add_rows([r])
    image, grid = paint_compact(model)
    # Rien ne déborde du bouton vers les zones voisines.
    gap_right = QRect(
        grid["source"].right() + 1, 0, 8, 56
    )
    assert count(image, theme.SOURCE_BUTTON_FG, gap_right) == 0


def test_option_persisted_and_applied_at_startup(win, tmp_path):
    assert win.provider_delegate.launch_on_title is False
    win.action_launch_app_on_title_click.setChecked(True)
    assert win.provider_delegate.launch_on_title is True
    reloaded = SettingsManager(str(tmp_path / "settings.json"))
    assert reloaded.get_ui_option("launch_app_on_title_click") is True
    assert SettingsManager(str(tmp_path / "other.json")).get_ui_option(
        "launch_app_on_title_click"
    ) is False


# --- formulaire de source ------------------------------------------------


def test_source_form_torrent_checkbox_persistence(qapp, tmp_path):
    from app.ui.sources_dialog import SourceCard, SourceForm

    settings = SettingsManager(str(tmp_path / "s.json"))
    form = SourceForm(settings)
    # Nouvelle source : case visible, décochée, sauvegardée dans la config.
    assert not form.torrent_check.isHidden() or form.isHidden()
    assert form.torrent_check.text() == "Est-ce un site torrent ?"
    assert form.torrent_check.isChecked() is False
    form.name_edit.setText("Mon Site")
    form.url_edit.setText(URL)
    form.torrent_check.setChecked(True)
    assert form.save() is True
    assert settings.get_sources_config()["custom_sources"][0]["is_torrent"] is True

    rows = {r["name"]: r for r in describe_sources(settings.get_sources_config())}
    form.load(rows["mon-site"])
    assert form.torrent_check.isChecked() is True
    assert SourceCard(rows["mon-site"]).torrent_label.isHidden() is False
    assert SourceCard(rows["macappdownload"]).torrent_label.isHidden() is True

    # Source intégrée : valeur par défaut chargée, surcharge enregistrée.
    form.load(rows["torrentmac"])
    assert form.torrent_check.isChecked() is True
    form.torrent_check.setChecked(False)
    assert form.save() is True
    assert settings.get_builtin_override("torrentmac") == {"is_torrent": False}
    form.load(rows["homebrew"])
    assert form.torrent_check.isChecked() is False
    form.torrent_check.setChecked(True)
    assert form.save() is True
    assert settings.get_builtin_override("homebrew") == {"is_torrent": True}
