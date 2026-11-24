"""is_torrent, meilleure source, grille compacte et clics sans lancement."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core.providers import DEFAULT_PROVIDERS
from app.core.providers.custom import CustomSiteProvider, validate_source_config
from app.core.scraper import MultiProviderScraper
from app.core.settings_manager import SettingsManager
from app.core.sources import build_providers, describe_sources
from app.ui import main_window as mw
from app.ui.compact_grid import compact_grid, compact_source_layout
from app.ui.table_model import ApplicationTableModel, best_update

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
        "homebrew": False, "github": False,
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


def test_compact_clicks(win, launches):
    win.set_view_mode("compact", persist=False)
    QApplication.processEvents()
    assert win.table.verticalHeader().defaultSectionSize() == 56
    row0 = win.model.rows[win.proxy.mapToSource(win.proxy.index(0, 1)).row()]
    assert row0["name"] == "Alpha"
    best = row0["best_update"]
    assert best["provider"] == "torrentmac"  # égalité : torrent d'abord
    assert [o["label"] for o in best["others"]] == ["Brew"]

    rect = cell_rect(win, 1, 0)
    grid = compact_grid(rect.translated(-rect.topLeft()), win.table.font())
    source = compact_source_layout(grid["source"], win.table.font(), best)
    assert source["tag"] is not None and source["more"] is not None

    click(win, 1, 0, source["pill"].center())
    launches.url.assert_called_once_with("https://tm.example/alpha")
    launches.url.reset_mock()
    click(win, 1, 0, grid["available"].center())
    launches.url.assert_called_once_with("https://tm.example/alpha")
    launches.url.reset_mock()

    # Zones neutres : installée, marqueurs, « +N », espace libre.
    for zone in (grid["installed"], source["tag"], source["more"]):
        click(win, 1, 0, zone.center())
    click(win, 1, 0, QPoint(grid["name"].right() + 2, 2))
    launches.url.assert_not_called()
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

    # Ignorer les mises à jour : masque la ligne.
    count = win.proxy.rowCount()
    click(win, 1, 0, grid["hide"].center())
    assert win.proxy.rowCount() == count - 1


def test_compact_source_without_url_is_not_clickable(win, launches):
    win.set_view_mode("compact", persist=False)
    QApplication.processEvents()
    assert win.proxy.index(1, 1).data() == "Beta"
    row = win.model.rows[1]
    assert row["best_update"]["url"] is None
    rect = cell_rect(win, 1, 1)
    grid = compact_grid(rect.translated(-rect.topLeft()), win.table.font())
    source = compact_source_layout(
        grid["source"], win.table.font(), row["best_update"]
    )
    click(win, 1, 1, source["pill"].center())
    click(win, 1, 1, grid["available"].center())
    launches.url.assert_not_called()
    assert_no_launch(launches)
    delegate = win.provider_delegate
    index = win.proxy.index(1, 1)
    assert delegate.hit_action(
        index, rect.translated(-rect.topLeft()), source["pill"].center(),
        win.table.font(),
    ) == (None, None)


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
