"""Tests du provider Homebrew Cask, sans accès au réseau."""

import json
import time

import pytest

from app.core.providers.homebrew import (
    HomebrewCaskProvider,
    clean_version,
    compact_index,
)


def cask(token, version, app, names=()):
    return {
        "token": token,
        "version": version,
        "name": list(names),
        "artifacts": [{"app": [app]}, {"zap": [{"trash": ["~/x"]}]}],
        "deprecated": False,
        "disabled": False,
    }


PAYLOAD = [
    cask("notion", "7.41.1", "Notion.app", ["Notion"]),
    cask("firefox", "150.0", "Firefox.app", ["Mozilla Firefox"]),
    cask("firefox@esr", "140.2.0", "Firefox.app"),
    cask("twin-a", "1.0", "Twin.app"),
    cask("twin-b", "2.0", "Twin.app"),
    cask("figma", "latest", "Figma.app"),
    cask("nightly", "161.0a1,2026-11-01", "Nightly.app"),
    cask("with-build", "3.2.1,456", "Build.app"),
    {**cask("old", "1.0", "Old.app"), "deprecated": True},
]


@pytest.fixture
def provider(tmp_path):
    instance = HomebrewCaskProvider(index_path=str(tmp_path / "index.json"))
    instance._download_index = lambda: compact_index(PAYLOAD)
    yield instance
    instance.session.close()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("7.41.1", "7.41.1"),
        ("3.2.1,456", "3.2.1"),
        ("latest", None),
        ("161.0a1,2026-11-01", None),
        (None, None),
    ],
)
def test_clean_version(value, expected):
    assert clean_version(value) == expected


def test_unusable_casks_are_dropped():
    casks = compact_index(PAYLOAD)
    assert "figma" not in casks
    assert "nightly" not in casks
    assert "old" not in casks
    assert casks["with-build"]["version"] == "3.2.1"


def test_exact_match_returns_version_and_page(provider):
    result = provider.search("Notion")
    assert result["provider"] == "homebrew"
    assert result["latest_version"] == "7.41.1"
    assert result["update_url"] == "https://formulae.brew.sh/cask/notion"
    assert result["torrent_url"] is None and result["downloads"] == []


def test_display_name_also_matches(provider):
    assert provider.search("Mozilla Firefox")["latest_version"] == "150.0"


def test_token_breaks_tie_between_variants(provider):
    assert provider.search("Firefox")["update_url"].endswith("/cask/firefox")


def test_ambiguous_match_is_refused(provider):
    assert provider.search("Twin")["latest_version"] is None


@pytest.mark.parametrize("name", ["Unknown App", "Figma", "", "   "])
def test_no_result_for_unknown_or_unusable(provider, name):
    result = provider.search(name)
    assert result["latest_version"] is None
    assert result["update_url"] is None


def test_index_is_written_then_reused_from_disk(tmp_path):
    path = str(tmp_path / "index.json")
    calls = []

    first = HomebrewCaskProvider(index_path=path)
    first._download_index = lambda: calls.append(1) or compact_index(PAYLOAD)
    assert first.search("Notion")["latest_version"] == "7.41.1"

    second = HomebrewCaskProvider(index_path=path)
    second._download_index = lambda: pytest.fail("index must come from disk")
    assert second.search("Notion")["latest_version"] == "7.41.1"
    assert calls == [1]
    first.session.close()
    second.session.close()


def test_stale_disk_index_is_refreshed(tmp_path):
    path = tmp_path / "index.json"
    path.write_text(json.dumps({
        "fetched_at": time.time() - 48 * 3600,
        "casks": {"notion": {"version": "1.0", "keys": ["notion"]}},
    }))
    provider = HomebrewCaskProvider(index_path=str(path))
    provider._download_index = lambda: compact_index(PAYLOAD)
    try:
        assert provider.search("Notion")["latest_version"] == "7.41.1"
    finally:
        provider.session.close()


def test_failure_returns_empty_and_is_not_retried_immediately(tmp_path):
    provider = HomebrewCaskProvider(index_path=str(tmp_path / "index.json"))
    calls = []

    def broken():
        calls.append(1)
        raise ValueError("réseau")

    provider._download_index = broken
    try:
        assert provider.search("Notion")["latest_version"] is None
        assert provider.search("Notion")["latest_version"] is None
    finally:
        provider.session.close()
    assert calls == [1]


def test_warm_up_loads_the_index_once_before_searches(tmp_path):
    instance = HomebrewCaskProvider(index_path=str(tmp_path / "index.json"))
    calls = []
    instance._download_index = lambda: calls.append(1) or compact_index(PAYLOAD)

    assert instance.warm_up() is True
    assert instance.search("Notion")["latest_version"] == "7.41.1"
    assert instance.warm_up() is True
    assert calls == [1]
    instance.close_sessions()


def test_warm_up_reports_failure_without_raising(tmp_path):
    instance = HomebrewCaskProvider(index_path=str(tmp_path / "index.json"))

    def failing():
        raise ValueError("hors ligne")

    instance._download_index = failing
    assert instance.warm_up() is False
    instance.close_sessions()
