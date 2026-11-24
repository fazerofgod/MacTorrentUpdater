"""Sources intégrées modifiables, suppression/restauration, options UI."""

import json

import pytest

from app.core.providers import DEFAULT_PROVIDERS
from app.core.settings_manager import SettingsManager
from app.core.sources import (
    BUILTIN_SOURCES,
    build_providers,
    builtin_names,
    describe_sources,
)

NEW_URL = "https://autre-site.example/find?q={query}"


def new_settings(tmp_path):
    return SettingsManager(str(tmp_path / "settings.json"))


def snapshot():
    return [
        (p, p.label, p.base_url, p.search_template, dict(p.structure),
         set(p._allowed_hosts), p.search_xpath)
        for p in DEFAULT_PROVIDERS
    ]


def by_name(providers):
    return {p.name: p for p in providers}


def test_override_persistence_and_reset(tmp_path):
    settings = new_settings(tmp_path)
    kept = settings.update_builtin_source("torrentmac", {
        "label": "TM perso", "search_url": NEW_URL,
        "item_xpath": "//li", "name_xpath": ".//b", "name": "ignoré",
        "version_xpath": "",
    })
    assert kept == {
        "label": "TM perso", "search_url": NEW_URL,
        "item_xpath": "//li", "name_xpath": ".//b",
    }
    reloaded = new_settings(tmp_path)
    assert reloaded.get_builtin_override("torrentmac") == kept
    assert json.loads((tmp_path / "settings.json").read_text())[
        "builtin_overrides"]["torrentmac"] == kept
    assert reloaded.get_builtin_override("github") == {}

    reloaded.reset_builtin_source("torrentmac")
    assert reloaded.get_builtin_override("torrentmac") == {}
    assert new_settings(tmp_path).get_sources_config()["builtin_overrides"] == {}


def test_override_default_values_are_not_stored(tmp_path):
    settings = new_settings(tmp_path)
    assert settings.update_builtin_source(
        "macappdownload", {"label": "MacAppDownload"}) == {}
    assert settings.get_sources_config()["builtin_overrides"] == {}


@pytest.mark.parametrize(
    "name, config",
    [
        ("torrentmac", {"label": "x" * 41}),
        ("torrentmac", {"search_url": "http://a.example/?s={query}"}),
        ("torrentmac", {"search_url": "https://a.example/"}),
        ("torrentmac", {"item_xpath": "//li[["}),
        ("torrentmac", {"item_xpath": "count(//li)"}),
        ("torrentmac", {"item_xpath": "//li", "name_xpath": "//b"}),
        ("torrentmac", {"name_xpath": ".//b"}),  # pas d'item par défaut
        ("absent", {"label": "x"}),
    ],
)
def test_invalid_overrides_raise_and_leave_settings(tmp_path, name, config):
    settings = new_settings(tmp_path)
    with pytest.raises(ValueError):
        settings.update_builtin_source(name, config)
    assert settings.get_sources_config()["builtin_overrides"] == {}


def test_macappdownload_partial_structure_uses_defaults(tmp_path):
    settings = new_settings(tmp_path)
    # Item par défaut existe : un nom seul est accepté.
    assert settings.update_builtin_source(
        "macappdownload", {"name_xpath": ".//b"}) == {"name_xpath": ".//b"}


def test_homebrew_and_github_accept_label_only(tmp_path):
    settings = new_settings(tmp_path)
    kept = settings.update_builtin_source("homebrew", {
        "label": "Brew", "search_url": NEW_URL, "item_xpath": "//li"})
    assert kept == {"label": "Brew"}
    assert by_name(BUILTIN_SOURCES)["homebrew"].editable_fields == {"label", "is_torrent"}
    assert by_name(BUILTIN_SOURCES)["github"].editable_fields == {"label", "is_torrent"}
    assert "search_url" in by_name(BUILTIN_SOURCES)["torrentmac"].editable_fields


def test_invalid_stored_override_is_ignored(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"builtin_overrides": {
        "torrentmac": {"label": "Bon", "search_url": "http://mauvais/{query}"},
        "github": "pas un objet",
        "inconnu": {"label": "x"},
    }}))
    settings = SettingsManager(str(path))
    assert settings.get_sources_config()["builtin_overrides"] == {
        "torrentmac": {"label": "Bon"}}
    path.write_text(json.dumps({"builtin_overrides": [1]}))
    assert SettingsManager(str(path)).get_sources_config()[
        "builtin_overrides"] == {}


def test_build_providers_does_not_mutate_defaults(tmp_path):
    before = snapshot()
    settings = new_settings(tmp_path)
    settings.update_builtin_source("torrentmac", {
        "label": "TM perso", "search_url": NEW_URL, "item_xpath": "//li"})
    settings.update_builtin_source("macappdownload", {"label": "MAD bis"})
    settings.update_builtin_source("homebrew", {"label": "Brew"})
    built = by_name(build_providers(settings.get_sources_config()))

    tm = built["torrentmac"]
    assert tm.label == "TM perso"
    assert tm.search_url("Foo Bar") == "https://autre-site.example/find?q=Foo+Bar"
    assert tm.base_url == "https://autre-site.example"
    assert "autre-site.example" in tm._allowed_hosts
    assert "www.torrentmac.net" in tm._allowed_hosts  # ancien hôte conservé
    assert tm._validate_page_url("https://autre-site.example/app/")
    assert tm.structure == {"item_xpath": "//li"}
    assert built["macappdownload"].label == "MAD bis"
    assert built["macappdownload"].search_url("x") == (
        "https://macappdownload.com/search/?q=x")
    assert built["homebrew"].label == "Brew"

    # Partage homebrew -> github conservé, sur les copies.
    assert built["github"]._homebrew is built["homebrew"]
    assert built["github"] is not by_name(DEFAULT_PROVIDERS)["github"]

    after = snapshot()
    assert after == before
    assert by_name(DEFAULT_PROVIDERS)["github"]._homebrew is by_name(
        DEFAULT_PROVIDERS)["homebrew"]


def test_build_providers_without_override_shares_defaults():
    built = build_providers({})
    assert all(a is b for a, b in zip(built, DEFAULT_PROVIDERS))


def test_same_host_override_keeps_hosts(tmp_path):
    settings = new_settings(tmp_path)
    settings.update_builtin_source("torrentmac", {
        "search_url": "https://www.torrentmac.net/search/{query}"})
    tm = by_name(build_providers(settings.get_sources_config()))["torrentmac"]
    assert tm.search_url("a b") == "https://www.torrentmac.net/search/a+b"
    assert tm._allowed_hosts == {"torrentmac.net", "www.torrentmac.net"}


def test_delete_and_restore(tmp_path):
    settings = new_settings(tmp_path)
    settings.add_custom_source({"label": "Mon Site", "search_url": NEW_URL})
    settings.delete_source("mon-site")
    assert settings.get_sources_config()["custom_sources"] == []

    settings.delete_source("homebrew")
    settings.delete_source("homebrew")
    settings.remove_source("github")  # simple désactivation, non cachée
    config = new_settings(tmp_path).get_sources_config()
    assert config["hidden_builtin_sources"] == ["homebrew"]
    assert config["disabled_sources"] == ["homebrew", "github"]
    names = [p.name for p in build_providers(config)]
    assert "homebrew" not in names and "github" not in names

    rows = {r["name"]: r for r in describe_sources(config)}
    assert rows["homebrew"]["hidden"] and not rows["homebrew"]["enabled"]
    assert not rows["github"]["hidden"] and not rows["github"]["enabled"]

    settings.restore_builtin_sources()
    config = settings.get_sources_config()
    assert config["hidden_builtin_sources"] == []
    assert config["disabled_sources"] == ["github"]
    assert "homebrew" in [p.name for p in build_providers(config)]


def test_describe_sources_fields(tmp_path):
    settings = new_settings(tmp_path)
    settings.add_custom_source({"label": "Mon Site", "search_url": NEW_URL})
    settings.update_builtin_source("macappdownload", {"label": "MAD bis"})
    rows = {r["name"]: r for r in describe_sources(settings.get_sources_config())}

    mad = rows["macappdownload"]
    assert mad["builtin"] and mad["enabled"] and not mad["hidden"]
    assert mad["overridden"] is True and mad["label"] == "MAD bis"
    assert mad["search_url"] == "https://macappdownload.com/search/?q={query}"
    assert mad["host"] == "macappdownload.com"
    assert "search_url" in mad["editable_fields"]
    assert mad["config"]["item_xpath"].startswith("//ul[")
    assert mad["config"]["label"] == "MAD bis"

    assert rows["torrentmac"]["overridden"] is False
    assert rows["homebrew"]["editable_fields"] == ["is_torrent", "label"]
    assert rows["homebrew"]["search_url"] is None
    assert rows["homebrew"]["host"] == "formulae.brew.sh"

    custom = rows["mon-site"]
    assert custom["builtin"] is False and custom["host"] == "autre-site.example"
    assert custom["search_url"] == NEW_URL and custom["hidden"] is False
    assert custom["config"]["label"] == "Mon Site"
    assert set(rows) == set(builtin_names()) | {"mon-site"}


def test_unknown_keys_preserved_with_overrides(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"future": 1}))
    settings = SettingsManager(str(path))
    settings.update_builtin_source("torrentmac", {"label": "x"})
    settings.delete_source("github")
    settings.set_ui_option("show_legend", False)
    assert json.loads(path.read_text())["future"] == 1


# --- options d'affichage --------------------------------------------------


def test_ui_option_defaults_and_persistence(tmp_path):
    settings = new_settings(tmp_path)
    assert settings.get_ui_option("show_legend") is True
    assert settings.get_ui_option("show_source_status") is True
    assert settings.get_ui_option("open_links_at_download") is True
    assert settings.get_ui_option("test_app_name") == "adobe"

    assert settings.set_ui_option("show_legend", False) is True
    assert settings.set_ui_option("test_app_name", "  Clean   My Mac ") is True
    reloaded = new_settings(tmp_path)
    assert reloaded.get_ui_option("show_legend") is False
    assert reloaded.get_ui_option("test_app_name") == "Clean My Mac"


def test_ui_option_invalid_values_ignored(tmp_path):
    settings = new_settings(tmp_path)
    assert settings.set_ui_option("show_legend", "oui") is False
    assert settings.set_ui_option("test_app_name", "   ") is False
    assert settings.set_ui_option("test_app_name", 3) is False
    assert settings.set_ui_option("test_app_name", "x" * 200) is False
    assert settings.get_ui_option("show_legend") is True
    assert settings.get_ui_option("test_app_name") == "adobe"
    with pytest.raises(KeyError):
        settings.get_ui_option("inconnue")
    with pytest.raises(KeyError):
        settings.set_ui_option("inconnue", True)

    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"ui_options": {
        "show_legend": "x", "test_app_name": 5, "show_source_status": False}}))
    bad = SettingsManager(str(path))
    assert bad.get_ui_option("show_legend") is True
    assert bad.get_ui_option("test_app_name") == "adobe"
    assert bad.get_ui_option("show_source_status") is False
    path.write_text(json.dumps({"ui_options": []}))
    assert SettingsManager(str(path)).get_ui_option("show_legend") is True
