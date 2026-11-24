"""Tests des réglages et du registre de sources, sans réseau."""

import json

import pytest

from app.core.settings_manager import SettingsManager
from app.core.sources import builtin_names, build_providers, describe_sources

URL = "https://exemple.com/?s={query}"


def new_settings(tmp_path):
    return SettingsManager(str(tmp_path / "settings.json"))


def test_add_remove_custom_source(tmp_path):
    settings = new_settings(tmp_path)
    added = settings.add_custom_source({"label": "Mon Site", "search_url": URL})
    assert added["name"] == "mon-site"
    assert settings.get_sources_config()["custom_sources"] == [added]

    settings.remove_source("mon-site")
    assert settings.get_sources_config()["custom_sources"] == []
    assert settings.get_sources_config()["disabled_sources"] == []


def test_duplicate_and_reserved_names_refused(tmp_path):
    settings = new_settings(tmp_path)
    settings.add_custom_source({"label": "Mon Site", "search_url": URL})
    with pytest.raises(ValueError):
        settings.add_custom_source({"label": "mon site", "search_url": URL})
    with pytest.raises(ValueError):
        settings.add_custom_source({"label": "GitHub", "search_url": URL})


def test_builtin_disable_and_restore(tmp_path):
    settings = new_settings(tmp_path)
    settings.remove_source("homebrew")
    settings.remove_source("homebrew")
    assert settings.get_sources_config()["disabled_sources"] == ["homebrew"]
    settings.restore_source("homebrew")
    assert settings.get_sources_config()["disabled_sources"] == []


def test_persistence_across_instances(tmp_path):
    settings = new_settings(tmp_path)
    settings.add_custom_source({"label": "Mon Site", "search_url": URL})
    settings.remove_source("github")
    settings.set_view_mode("compact")

    reloaded = new_settings(tmp_path)
    config = reloaded.get_sources_config()
    assert [s["name"] for s in config["custom_sources"]] == ["mon-site"]
    assert config["disabled_sources"] == ["github"]
    assert reloaded.get_view_mode() == "compact"


def test_getters_return_copies(tmp_path):
    settings = new_settings(tmp_path)
    settings.add_custom_source({"label": "Mon Site", "search_url": URL})
    settings.get_sources_config()["custom_sources"].clear()
    assert len(settings.get_sources_config()["custom_sources"]) == 1


def test_invalid_values_are_ignored(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({
        "custom_sources": [
            {"label": "Bon", "search_url": URL},
            {"label": "Mauvais", "search_url": "http://x.com/{query}"},
            "pas un objet",
        ],
        "disabled_sources": ["homebrew", 3, "homebrew"],
        "view_mode": "bizarre",
    }))
    settings = SettingsManager(str(path))
    config = settings.get_sources_config()
    assert [s["name"] for s in config["custom_sources"]] == ["bon"]
    assert config["disabled_sources"] == ["homebrew"]
    assert settings.get_view_mode() == "standard"

    # Types globalement invalides : défauts, fichier non verrouillé.
    path.write_text(json.dumps({
        "custom_sources": "x", "disabled_sources": {}, "view_mode": 4,
    }))
    settings = SettingsManager(str(path))
    assert settings.get_sources_config() == {
        "custom_sources": [], "disabled_sources": [],
        "builtin_overrides": {}, "hidden_builtin_sources": [],
    }
    settings.set_view_mode("compact")
    assert settings.get_view_mode() == "compact"


def test_view_mode(tmp_path):
    settings = new_settings(tmp_path)
    assert settings.get_view_mode() == "standard"
    settings.set_view_mode("compact")
    assert settings.get_view_mode() == "compact"
    with pytest.raises(ValueError):
        settings.set_view_mode("autre")
    assert settings.get_view_mode() == "compact"


def test_unknown_keys_preserved(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"future_option": {"enabled": True}}))
    settings = SettingsManager(str(path))
    settings.add_custom_source({"label": "Mon Site", "search_url": URL})
    settings.remove_source("github")
    settings.set_view_mode("compact")
    assert json.loads(path.read_text())["future_option"] == {"enabled": True}


def test_build_providers_and_describe(tmp_path):
    settings = new_settings(tmp_path)
    settings.add_custom_source({"label": "Mon Site", "search_url": URL})
    settings.remove_source("homebrew")
    config = settings.get_sources_config()

    names = [p.name for p in build_providers(config)]
    expected = [n for n in builtin_names() if n != "homebrew"]
    assert names == expected + ["mon-site"]
    assert [p.name for p in build_providers({})] == builtin_names()

    rows = {row["name"]: row for row in describe_sources(config)}
    assert rows["homebrew"]["builtin"] and not rows["homebrew"]["enabled"]
    assert rows["torrentmac"]["enabled"]
    assert rows["mon-site"]["builtin"] is False
    assert rows["mon-site"]["search_url"] == URL
    assert rows["github"]["label"] == "GitHub"


def test_build_providers_ignores_invalid_custom():
    config = {"custom_sources": [{"label": "x", "search_url": "http://a/{query}"}]}
    assert [p.name for p in build_providers(config)] == builtin_names()
