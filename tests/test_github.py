"""Tests du provider GitHub Releases, sans accès au réseau."""

import pytest

from app.core.providers.github import GitHubReleasesProvider, parse_releases
from app.core.providers.homebrew import (
    HomebrewCaskProvider,
    compact_index,
    github_repo_of,
)


def feed(*tags, repo="owner/app"):
    entries = "".join(
        f'<entry><link rel="alternate" type="text/html" '
        f'href="https://github.com/{repo}/releases/tag/{tag}"/></entry>'
        for tag in tags
    )
    return (
        f'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">'
        f"{entries}</feed>"
    ).encode()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://github.com/owner/app", "owner/app"),
        ("https://github.com/owner/app/", "owner/app"),
        ("https://github.com/owner/app/releases/download/v1/app.dmg", "owner/app"),
        ("https://github.com/owner", None),
        ("https://example.com/owner/app", None),
        ("http://github.com/owner/app", None),
        (None, None),
    ],
)
def test_repo_is_derived_from_cask_urls(value, expected):
    assert github_repo_of(value) == expected


def test_highest_stable_version_wins_whatever_the_feed_order():
    result = parse_releases(feed("v1.9.0", "v1.10.0", "v1.2.0"), "owner/app")
    assert result[0] == "1.10.0"
    assert result[1].endswith("/releases/tag/v1.10.0")


@pytest.mark.parametrize("tag", ["v2.0.0-beta.1", "nightly", "2.0.0rc1", "build-5"])
def test_non_numeric_tags_are_ignored(tag):
    assert parse_releases(feed(tag, "v1.0.0"), "owner/app")[0] == "1.0.0"


def test_only_prereleases_gives_no_result():
    assert parse_releases(feed("v2.0.0-beta.1"), "owner/app") is None


def test_links_to_other_repositories_are_ignored():
    content = feed("v9.0.0", repo="evil/other")
    assert parse_releases(content, "owner/app") is None


def test_doctype_and_wrong_root_are_rejected():
    with pytest.raises(ValueError):
        parse_releases(b'<!DOCTYPE feed [<!ENTITY x "y">]><feed xmlns="http://www.w3.org/2005/Atom"/>', "o/a")
    with pytest.raises(ValueError):
        parse_releases(b"<rss/>", "o/a")


def cask(token, version, app, url, homepage):
    return {
        "token": token,
        "version": version,
        "name": [],
        "artifacts": [{"app": [app]}],
        "url": url,
        "homepage": homepage,
    }


@pytest.fixture
def provider(tmp_path):
    homebrew = HomebrewCaskProvider(index_path=str(tmp_path / "i.json"))
    homebrew._download_index = lambda: compact_index([
        cask("withrepo", "1.0", "WithRepo.app",
             "https://github.com/owner/app/releases/download/v1/x.dmg",
             "https://example.com"),
        cask("homepage", "1.0", "Homepage.app",
             "https://cdn.example.com/x.dmg",
             "https://github.com/owner/home"),
        cask("norepo", "1.0", "NoRepo.app",
             "https://cdn.example.com/x.dmg", "https://example.com"),
    ])
    instance = GitHubReleasesProvider(homebrew)
    yield instance
    instance.session.close()
    homebrew.session.close()


def test_search_uses_repo_from_download_url(provider, monkeypatch):
    asked = []

    def fake(url):
        asked.append(url)
        return feed("v3.1.0", repo="owner/app")

    monkeypatch.setattr(provider, "_get_page", fake)
    result = provider.search("WithRepo")
    assert asked == ["https://github.com/owner/app/releases.atom"]
    assert result["provider"] == "github"
    assert result["latest_version"] == "3.1.0"


def test_search_falls_back_to_homepage(provider, monkeypatch):
    asked = []
    monkeypatch.setattr(
        provider, "_get_page",
        lambda url: asked.append(url) or feed("v2.0.0", repo="owner/home"),
    )
    assert provider.search("Homepage")["latest_version"] == "2.0.0"
    assert asked == ["https://github.com/owner/home/releases.atom"]


def test_no_repo_means_no_request(provider, monkeypatch):
    monkeypatch.setattr(
        provider, "_get_page", lambda url: pytest.fail("no request expected")
    )
    assert provider.search("NoRepo")["latest_version"] is None
    assert provider.search("Unknown")["latest_version"] is None


def test_network_failure_returns_empty(provider, monkeypatch):
    def broken(url):
        raise ValueError("réseau")

    monkeypatch.setattr(provider, "_get_page", broken)
    assert provider.search("WithRepo")["latest_version"] is None
