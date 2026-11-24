"""Tests des sources personnalisées, sans accès au réseau."""

import pytest
import requests

from app.core.providers.custom import (
    DEFAULT_RESULT_XPATH,
    CustomSiteProvider,
    validate_source_config,
)

URL = "https://exemple.com/?s={query}"


def config(**overrides):
    base = {"label": "Mon Site", "search_url": URL}
    base.update(overrides)
    return base


def page(*items):
    body = "".join(
        f'<article><h2><a href="{href}">{title}</a></h2></article>'
        for title, href in items
    )
    return f"<html><body>{body}</body></html>".encode()


def provider_with(monkeypatch, content=None, error=None):
    provider = CustomSiteProvider(config())

    def fake_get(url):
        if error is not None:
            raise error
        return content

    monkeypatch.setattr(
        provider,
        "_get_page_final",
        lambda url: (fake_get(url), url),
    )
    return provider


def test_valid_config_is_normalized():
    result = validate_source_config(config())
    assert result == {
        "name": "mon-site",
        "label": "Mon Site",
        "search_url": URL,
        "result_xpath": DEFAULT_RESULT_XPATH,
        "is_torrent": False,
    }


def test_slug_strips_accents():
    assert validate_source_config(config(label="Écran Été!"))["name"] == (
        "ecran-ete"
    )


def test_explicit_xpath_is_kept():
    result = validate_source_config(config(result_xpath="//a[@href]"))
    assert result["result_xpath"] == "//a[@href]"


@pytest.mark.parametrize(
    "overrides",
    [
        {"label": ""},
        {"label": "x" * 41},
        {"label": "!!!"},
        {"search_url": "http://exemple.com/?s={query}"},
        {"search_url": "https://exemple.com/?s="},
        {"search_url": "https://exemple.com/?s={query}&t={query}"},
        {"search_url": "https://{query}.exemple.com/"},
        {"search_url": "https://user:pw@exemple.com/?s={query}"},
        {"search_url": "https://exemple.com:8443/?s={query}"},
        {"search_url": "https:///?s={query}"},
        {"result_xpath": "//a[["},
    ],
)
def test_invalid_configs_raise(overrides):
    with pytest.raises(ValueError):
        validate_source_config(config(**overrides))


def test_reserved_name_is_refused():
    with pytest.raises(ValueError):
        validate_source_config(
            config(label="GitHub"), reserved_names={"github"}
        )


def test_provider_attributes_and_search_url():
    provider = CustomSiteProvider(config())
    assert provider.custom is True
    assert provider.name == "mon-site"
    assert provider.label == "Mon Site"
    assert provider.base_url == "https://exemple.com"
    assert provider.search_url("Foo Bar") == "https://exemple.com/?s=Foo+Bar"


def test_search_keeps_first_matching_result(monkeypatch):
    # Règle « premier résultat » : l'ordre de pertinence du site prime sur
    # la plus haute version (avant : la version 3.0.21 était préférée).
    content = page(
        ("VLC 3.0.20 Mac", "https://exemple.com/vlc-3020/"),
        ("VLC 3.0.21", "https://exemple.com/vlc-3021/"),
    )
    result = provider_with(monkeypatch, content).search("VLC")
    assert result["status"] == "found"
    assert result["latest_version"] == "3.0.20"
    assert result["update_url"] == "https://exemple.com/vlc-3020/"
    assert result["torrent_url"] is None
    assert result["downloads"] == []


def test_search_not_found(monkeypatch):
    content = page(("Autre 1.0", "https://exemple.com/autre/"))
    result = provider_with(monkeypatch, content).search("VLC")
    assert result["status"] == "not_found"
    assert result["latest_version"] is None


def test_beta_suffix_is_refused(monkeypatch):
    content = page(("VLC 4.0 Beta", "https://exemple.com/vlc-beta/"))
    assert provider_with(monkeypatch, content).search("VLC")["status"] == (
        "not_found"
    )


def test_foreign_link_is_refused(monkeypatch):
    content = page(("VLC 3.0.21", "https://evil.example.org/vlc/"))
    assert provider_with(monkeypatch, content).search("VLC")["status"] == (
        "not_found"
    )


def test_network_error_gives_error_status(monkeypatch):
    provider = provider_with(
        monkeypatch, error=requests.ConnectionError("boom")
    )
    result = provider.search("VLC")
    assert result["status"] == "error"
    assert result["error"] == "ConnectionError"
    assert result["latest_version"] is None
