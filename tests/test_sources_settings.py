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
    # c411 (Torznab) est omise tant qu'elle n'est pas configurée.
    expected = [
        n for n in builtin_names() if n not in {"homebrew", "c411"}
    ]
    assert names == expected + ["mon-site"]
    unconfigured_free = [n for n in builtin_names() if n != "c411"]
    assert [p.name for p in build_providers({})] == unconfigured_free

    rows = {row["name"]: row for row in describe_sources(config)}
    assert rows["homebrew"]["builtin"] and not rows["homebrew"]["enabled"]
    assert rows["torrentmac"]["enabled"]
    assert rows["mon-site"]["builtin"] is False
    assert rows["mon-site"]["search_url"] == URL
    assert rows["github"]["label"] == "GitHub"


def test_build_providers_ignores_invalid_custom():
    config = {"custom_sources": [{"label": "x", "search_url": "http://a/{query}"}]}
    assert [p.name for p in build_providers(config)] == [
        n for n in builtin_names() if n != "c411"
    ]


# --- C411 : clé d'API et cycle de vie (m3, m4) --------------------------

C411_URL = "https://prowlarr.example.org/1/api"
C411_KEY = "k3y-SECRET-0123456789abcdef"


def _configure_c411(settings, url=C411_URL, key=C411_KEY):
    settings.update_builtin_source(
        "c411", {"label": "C411", "base_url": url, "api_key": key}
    )


def test_delete_c411_clears_url_and_key_so_restore_does_not_resurrect(
    tmp_path,
):
    settings = new_settings(tmp_path)
    _configure_c411(settings)
    settings.delete_source("c411")
    assert "api_key" not in settings.get_builtin_override("c411")
    assert "base_url" not in settings.get_builtin_override("c411")
    assert C411_KEY not in (tmp_path / "settings.json").read_text()

    settings.restore_builtin_sources()
    override = settings.get_builtin_override("c411")
    assert "api_key" not in override and "base_url" not in override
    row = next(
        r for r in describe_sources(settings.get_sources_config())
        if r["name"] == "c411"
    )
    assert row["configured"] is False


def test_delete_c411_keeps_label_override(tmp_path):
    settings = new_settings(tmp_path)
    settings.update_builtin_source(
        "c411",
        {"label": "Mon C411", "base_url": C411_URL, "api_key": C411_KEY},
    )
    settings.delete_source("c411")
    assert settings.get_builtin_override("c411") == {"label": "Mon C411"}


def test_same_host_empty_key_keeps_stored_key(tmp_path):
    settings = new_settings(tmp_path)
    _configure_c411(settings)
    settings.update_builtin_source(
        "c411",
        {
            "label": "Autre nom",
            "base_url": "https://PROWLARR.example.org/2/api",
            "api_key": "",
        },
    )
    override = settings.get_builtin_override("c411")
    assert override["api_key"] == C411_KEY
    assert override["label"] == "Autre nom"


def test_host_change_without_new_key_is_refused(tmp_path):
    settings = new_settings(tmp_path)
    _configure_c411(settings)
    with pytest.raises(ValueError, match="nouvel hôte"):
        settings.update_builtin_source(
            "c411",
            {"base_url": "https://autre.example.org/api", "api_key": ""},
        )
    override = settings.get_builtin_override("c411")
    assert override["base_url"] == C411_URL
    assert override["api_key"] == C411_KEY


def test_host_change_with_new_key_is_accepted(tmp_path):
    settings = new_settings(tmp_path)
    _configure_c411(settings)
    settings.update_builtin_source(
        "c411",
        {"base_url": "https://autre.example.org/api", "api_key": "newKey123"},
    )
    override = settings.get_builtin_override("c411")
    assert override["base_url"] == "https://autre.example.org/api"
    assert override["api_key"] == "newKey123"


@pytest.mark.parametrize("config", [{"base_url": ""}, {"label": "C411"}])
def test_cleared_or_absent_url_drops_orphan_key(tmp_path, config):
    settings = new_settings(tmp_path)
    _configure_c411(settings)
    settings.update_builtin_source("c411", {**config, "api_key": ""})
    assert "api_key" not in settings.get_builtin_override("c411")
    assert C411_KEY not in (tmp_path / "settings.json").read_text()
