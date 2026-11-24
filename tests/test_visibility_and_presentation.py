"""Tests du masquage persistant et de la présentation des versions."""

import json

from app.core.installation_identity import installation_id
from app.core.settings_manager import SettingsManager
from app.ui import theme
from app.ui.provider_cell_delegate import version_presentation


def app(path, version="1.0", build="100"):
    return {
        "name": "Firefox Nightly",
        "display_name": "Firefox Nightly",
        "path": str(path),
        "version": version,
        "build_version": build,
    }


def test_hiding_one_installation_preserves_the_other(tmp_path):
    settings = SettingsManager(str(tmp_path / "settings.json"))
    first = app(tmp_path / "First.app")
    second = app(tmp_path / "Second.app")

    settings.hide_installation(first)
    hidden = settings.get_hidden_installations()

    assert installation_id(first) in hidden
    assert installation_id(second) not in hidden


def test_hidden_installation_survives_reload(tmp_path):
    path = str(tmp_path / "settings.json")
    row = app(tmp_path / "Example.app")
    settings = SettingsManager(path)
    settings.hide_installation(row)

    reloaded = SettingsManager(path)

    assert installation_id(row) in reloaded.get_hidden_installations()


def test_hidden_installation_can_be_restored(tmp_path):
    settings = SettingsManager(str(tmp_path / "settings.json"))
    row = app(tmp_path / "Example.app")
    settings.hide_installation(row)

    assert settings.restore_installation(installation_id(row))
    assert settings.get_hidden_installations() == {}


def test_unknown_settings_are_preserved(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({
            "excluded_apps": ["Spotify"],
            "future_option": {"enabled": True},
        }),
        encoding="utf-8",
    )
    settings = SettingsManager(str(path))
    settings.hide_installation(app(tmp_path / "Example.app"))

    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload["future_option"] == {"enabled": True}
    assert payload["excluded_apps"] == ["Spotify"]


def test_corrupted_settings_are_not_overwritten(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{broken", encoding="utf-8")

    SettingsManager(str(path))

    assert path.read_text(encoding="utf-8") == "{broken"


def test_green_check_requires_current_official_result(tmp_path):
    row = app(tmp_path / "Example.app")
    row["official_update"] = {
        "status": "current",
        "installed_version": "1.0",
        "installed_build": "100",
    }

    text, color = version_presentation(row)

    assert "✓" in text
    assert color == theme.STATE_STYLES["current"]["fg"]


def test_provider_result_does_not_produce_green_check(tmp_path):
    row = app(tmp_path / "Example.app")
    row["latest_version"] = "1.0"

    text, color = version_presentation(row)

    assert "✓" not in text


def test_old_official_result_does_not_produce_green_check(tmp_path):
    row = app(tmp_path / "Example.app")
    row["official_update"] = {
        "status": "current",
        "installed_version": "1.0",
        "installed_build": "99",
    }

    text, color = version_presentation(row)

    assert "✓" not in text
    assert "revérifier" in text


def test_available_version_is_shown_under_name(tmp_path):
    row = app(tmp_path / "Example.app")
    row["official_update"] = {
        "status": "available",
        "installed_version": "1.0",
        "installed_build": "100",
        "latest_version": "2.0",
        "latest_build": "200",
    }

    text, color = version_presentation(row)

    assert text == "1.0  →  2.0"
    assert "✓" not in text
