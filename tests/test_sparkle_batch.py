"""Tests de mutualisation des flux, sans réseau."""

import requests

from app.core import sparkle


def feed():
    return (
        f'<rss xmlns:sparkle="{sparkle.SPARKLE_NS}">'
        "<channel><item>"
        "<sparkle:version>200</sparkle:version>"
        "<sparkle:shortVersionString>2.0</sparkle:shortVersionString>"
        "</item></channel></rss>"
    ).encode()


def app(build):
    return {
        "sparkle_feed_url": "https://example.org/appcast.xml",
        "build_version": build,
    }


def test_shared_feed_keeps_individual_verdicts(monkeypatch):
    calls = []

    def download(url):
        calls.append(url)
        return feed()

    monkeypatch.setattr(sparkle, "_download_feed", download)
    monkeypatch.setattr(sparkle.platform, "mac_ver", lambda: ("15.0", (), ""))
    monkeypatch.setattr(sparkle.platform, "machine", lambda: "arm64")
    cache = {}

    first = sparkle.check_sparkle(app("100"), feed_cache=cache)
    second = sparkle.check_sparkle(app("200"), feed_cache=cache)

    assert first["status"] == "available"
    assert second["status"] == "current"
    assert len(calls) == 1


def test_network_failure_is_shared_only_inside_batch(monkeypatch):
    calls = []

    def download(url):
        calls.append(url)
        raise requests.Timeout()

    monkeypatch.setattr(sparkle, "_download_feed", download)
    cache = {}

    assert sparkle.check_sparkle(app("100"), feed_cache=cache)["status"] == "error"
    assert sparkle.check_sparkle(app("200"), feed_cache=cache)["status"] == "error"
    assert len(calls) == 1

    sparkle.check_sparkle(app("100"), feed_cache={})
    assert len(calls) == 2
