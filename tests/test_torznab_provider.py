"""Provider Torznab : analyse, validation d'hôte, secrets, configuration."""

import json
import logging
import os
import stat
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from lxml import etree

from app.core.providers.torznab import (
    TorznabError,
    TorznabProvider,
    check_endpoint,
    parse_feed,
    version_from_title,
)
from app.core.scraper import MultiProviderScraper, SearchCancelled
from app.core.settings_manager import SettingsManager
from app.core.sources import build_providers, describe_sources
from app.ui.log_events import redact

KEY = "S3cr3tKeyValue"
BASE = "http://localhost:9696/api"

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom"
     xmlns:torznab="http://torznab.com/schemas/2015/feed">
  <channel>
    <title>Indexeur</title>
    <item>
      <title>Final Cut Pro 10.8.1 [TNT] [macOS]</title>
      <guid>https://tracker.example/details/1</guid>
      <comments>https://tracker.example/details/1#comments</comments>
      <pubDate>Mon, 01 Dec 2025 10:00:00 +0000</pubDate>
      <size>2048</size>
      <link>https://tracker.example/dl/1.torrent</link>
      <enclosure url="https://tracker.example/dl/1.torrent" length="2048"
                 type="application/x-bittorrent"/>
      <torznab:attr name="seeders" value="12"/>
      <torznab:attr name="peers" value="15"/>
      <torznab:attr name="magneturl" value="magnet:?xt=urn:btih:ABC123"/>
    </item>
    <item>
      <title>Final Cut Pro 10.8.1 macOS</title>
      <guid>abc-guid-not-a-url</guid>
      <link>https://tracker.example/dl/2.torrent</link>
      <torznab:attr name="seeders" value="40"/>
      <torznab:attr name="size" value="4096"/>
    </item>
    <item>
      <title>Final Cut Pro 10.7 [MacOS]</title>
      <link>https://tracker.example/dl/3.torrent</link>
      <torznab:attr name="seeders" value="99"/>
    </item>
    <item><title>   </title><link>https://tracker.example/dl/4.torrent</link></item>
    <item>
      <title>Autre App 1.0</title>
      <link>javascript:alert(1)</link>
    </item>
  </channel>
</rss>
""".encode()

CAPS = b"""<?xml version="1.0"?>
<caps><server title="x"/><categories>
<category id="4000" name="PC"><subcat id="4030" name="PC/Mac"/></category>
<category id="2000" name="Movies"/></categories></caps>"""

ERROR_DOC = b'<error code="100" description="Incorrect user credentials"/>'


class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None):
        self.status_code = status
        self.body = body
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            # Comme requests : le message cite l'URL complète.
            error = requests.HTTPError(
                f"{self.status_code} Error for url: {self.url}"
            )
            error.response = self
            raise error

    def iter_content(self, chunk_size=1):
        yield self.body


class FakeSession:
    """Répond par une file de FakeResponse/exceptions ; garde les appels."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        item.url = url
        return item


def make(*responses, base=BASE, key=KEY):
    provider = TorznabProvider(base, key)
    provider.session = FakeSession(*responses)
    return provider


def ok(body=RSS):
    return FakeResponse(200, body)


# --- analyse ------------------------------------------------------------


def test_parse_feed_items():
    hits = parse_feed(RSS, "c411", 20)
    assert [h["title"] for h in hits] == [
        "Final Cut Pro 10.8.1 [TNT] [macOS]",
        "Final Cut Pro 10.8.1 macOS",
        "Final Cut Pro 10.7 [MacOS]",
        "Autre App 1.0",
    ]
    first = hits[0]
    assert first["provider"] == "c411"
    assert first["version"] == "10.8.1"
    assert first["page_url"] == "https://tracker.example/details/1#comments"
    assert first["torrent_url"] == "https://tracker.example/dl/1.torrent"
    assert first["downloads"] == [
        {"label": "torrent", "url": "https://tracker.example/dl/1.torrent",
         "kind": "torrent"},
        {"label": "magnet", "url": "magnet:?xt=urn:btih:ABC123",
         "kind": "torrent"},
    ]
    assert first["size"] == 2048 and first["seeders"] == 12
    assert hits[1]["size"] == 4096 and hits[1]["page_url"] == ""
    # Lien non web : ignoré.
    assert hits[3]["torrent_url"] is None and hits[3]["downloads"] == []


def test_parse_feed_limit_and_empty_channel():
    assert len(parse_feed(RSS, "c411", 2)) == 2
    empty = b'<rss version="2.0"><channel><title>x</title></channel></rss>'
    assert parse_feed(empty, "c411", 20) == []


def test_parse_feed_rejects_invalid_documents():
    with pytest.raises(TorznabError, match="URL de l'API"):
        parse_feed(b"<rss><channel><item>", "c411", 20)
    # Page d'accueil HTML (URL du site au lieu de l'API) : raison explicite.
    with pytest.raises(TorznabError, match="URL de l'API"):
        parse_feed(b"<!DOCTYPE html><html><head><meta></head></html>", "c411", 20)
    with pytest.raises(TorznabError):
        parse_feed(b"<html><body/></html>", "c411", 20)
    with pytest.raises(TorznabError, match="100"):
        parse_feed(ERROR_DOC, "c411", 20)


def test_xml_entities_are_not_resolved():
    bomb = (
        b'<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY x SYSTEM '
        b'"file:///etc/passwd">]><rss><channel><item><title>&x;</title>'
        b"<link>https://a.example/x.torrent</link></item></channel></rss>"
    )
    hits = parse_feed(bomb, "c411", 5)
    assert all("root:" not in h["title"] for h in hits)


@pytest.mark.parametrize(
    "title, version",
    [
        ("Final Cut Pro 10.8.1 [TNT] [macOS]", "10.8.1"),
        ("App.v1.2.3.macOS-GRP", "1.2.3"),
        ("App 2025", ""),
        ("", ""),
    ],
)
def test_version_from_title(title, version):
    assert version_from_title(title) == version


# --- requêtes -----------------------------------------------------------


def test_search_results_builds_standard_request():
    provider = make(ok())
    hits = provider.search_results("Final Cut", limit=7)
    assert len(hits) == 3  # « Autre App 1.0 » (sans macOS) écarté
    url, kwargs = provider.session.calls[0]
    parts = urlsplit(url)
    assert (parts.scheme, parts.netloc, parts.path) == (
        "http", "localhost:9696", "/api",
    )
    assert parse_qs(parts.query) == {
        "t": ["search"], "q": ["Final Cut"], "limit": ["7"],
        "cat": ["4030"], "apikey": [KEY],
    }
    assert "xml" in kwargs["headers"]["Accept"]


def test_existing_query_string_is_preserved():
    provider = make(ok(), base="https://prowlarr.example/1/api?cat=4030&t=x")
    provider.search_results("a b&c")
    query = parse_qs(urlsplit(provider.session.calls[0][0]).query)
    assert query["cat"] == ["4030"]
    assert query["t"] == ["search"]  # le « t » de la base est remplacé
    assert query["q"] == ["a b&c"]


def test_search_results_keep_only_mac_titles():
    # « Autre App 1.0 » (sans macOS) est écarté, comme les films de C411.
    titles = [h["title"] for h in make(ok()).search_results("x")]
    assert titles == [
        "Final Cut Pro 10.8.1 [TNT] [macOS]",
        "Final Cut Pro 10.8.1 macOS",
        "Final Cut Pro 10.7 [MacOS]",
    ]


@pytest.mark.parametrize("title, query, version", [
    ("Little.Snitch.v6.4.1-MELKIO [macOS Multi KEYGEN]", "Little Snitch", "6.4.1"),
    ("Ableton.Live.12.Suite.v12.3.5–HCiSO.[macOS.Multi]", "Ableton Live 12 Suite", "12.3.5"),
    ("Microsoft-Office 16.80 [macOS]", "Office", None),  # égalité stricte du produit
])
def test_dotted_release_titles_match(title, query, version):
    from app.core.providers.base import match_title

    clean = TorznabProvider._title_for_match(title)
    assert match_title(clean, query, allow_v_prefix=True) == version


def test_requests_are_spaced_across_threads(monkeypatch):
    now = [100.0]
    waits = []

    def sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(TorznabProvider, "MIN_INTERVAL", 3.5)
    monkeypatch.setattr(TorznabProvider, "_next_slot", 0.0)
    monkeypatch.setattr(TorznabProvider, "_clock", staticmethod(lambda: now[0]))
    monkeypatch.setattr(TorznabProvider, "_sleep", staticmethod(sleep))
    # Deux instances : la limite est celle du compte, pas de l'objet.
    make(ok()).search_results("a")
    make(ok()).search_results("b")
    make(ok()).search_results("c")
    assert waits == [3.5, 7.0]


def test_unconfigured_makes_no_request():
    for provider in (
        TorznabProvider(), TorznabProvider(BASE, ""), TorznabProvider("", KEY),
        TorznabProvider("ftp://x/api", KEY),
    ):
        provider.session = FakeSession()
        assert provider.is_configured is False
        assert provider.search_results("x") == []
        assert provider.search("x")["status"] == "not_found"
        assert provider.test_connection()["ok"] is False
        assert provider.session.calls == []


def test_empty_query_makes_no_request():
    provider = make()
    assert provider.search_results("   ") == []
    assert provider.search("")["status"] == "not_found"
    assert provider.session.calls == []


def test_search_results_empty_feed():
    provider = make(ok(b'<rss><channel/></rss>'))
    assert provider.search_results("x") == []


# --- erreurs et secret --------------------------------------------------


@pytest.mark.parametrize(
    "response",
    [
        requests.Timeout(f"timeout on {BASE}?apikey={KEY}"),
        requests.ConnectionError(f"refused {BASE}?apikey={KEY}"),
        FakeResponse(500, b""),
        FakeResponse(401, b""),
        ok(b"<rss><channel><item>"),
        ok(b"<html/>"),
        ok(ERROR_DOC),
    ],
)
def test_errors_never_expose_api_key(response, caplog):
    provider = make(response)
    caplog.set_level(logging.DEBUG)
    with pytest.raises(TorznabError) as raised:
        provider.search_results("final cut")
    exc = raised.value
    assert KEY not in str(exc) and KEY not in repr(exc) and KEY not in exc.reason
    assert exc.__cause__ is None and exc.__context__ is None

    provider = make(response)
    result = provider.search("final cut")
    assert result["status"] == "error"
    assert KEY not in json.dumps(result)
    assert KEY not in caplog.text


def test_error_reason_contents():
    provider = make(FakeResponse(401, b""))
    with pytest.raises(TorznabError) as raised:
        provider.search_results("x")
    assert raised.value.reason == "HTTPError (401)"
    provider = make(ok(ERROR_DOC))
    with pytest.raises(TorznabError, match="Erreur Torznab 100"):
        provider.search_results("x")


def test_provider_repr_hides_key():
    assert KEY not in repr(make())


def test_redaction_masks_apikey_in_urls():
    text = f"GET {BASE}?t=search&q=a&apikey={KEY}&limit=5 -> 500"
    assert KEY not in redact(text)
    assert "apikey=***&limit=5" in redact(text)


# --- validation d'hôte --------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:9696/api",
        "http://127.0.0.1:9117/api/v2.0/indexers/all/results/torznab/",
        "http://192.168.1.20:9696/1/api",
        "http://10.0.0.5/api",
        "http://[::1]:9696/api",
        "http://prowlarr:9696/api",
        "http://nas.local/api",
        "https://indexer.example.org/api",
    ],
)
def test_check_endpoint_accepts(url):
    assert check_endpoint(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/api",
        "http://8.8.8.8/api",
        "ftp://localhost/api",
        "https://user:pw@indexer.example.org/api",
        "http://user@localhost/api",
        "https:///api",
        "https://indexer.example.org:abc/api",
        "https://indexer.example.org/a b",
        "",
    ],
)
def test_check_endpoint_rejects(url):
    with pytest.raises(ValueError):
        check_endpoint(url)


def test_http_public_host_is_not_configured_and_not_queried():
    provider = make(ok(), base="http://example.com/api")
    assert provider.is_configured is False
    assert provider.search_results("x") == []
    assert provider.session.calls == []


def test_redirect_to_other_host_is_rejected():
    redirect = FakeResponse(
        302, b"", {"Location": f"https://evil.example/api?apikey={KEY}"}
    )
    provider = make(redirect, base="https://indexer.example.org/api")
    with pytest.raises(TorznabError) as raised:
        provider.search_results("x")
    assert KEY not in raised.value.reason
    assert len(provider.session.calls) == 1  # aucune requête vers evil


def test_redirect_downgrade_to_public_http_is_rejected():
    redirect = FakeResponse(
        302, b"", {"Location": "http://indexer.example.org/api"}
    )
    provider = make(redirect, base="https://indexer.example.org/api")
    with pytest.raises(TorznabError):
        provider.search_results("x")
    assert len(provider.session.calls) == 1


def test_redirect_on_same_host_is_followed():
    redirect = FakeResponse(302, b"", {"Location": "/other/api?t=search"})
    provider = make(redirect, ok(), base="http://localhost:9696/api")
    assert len(provider.search_results("x")) == 3
    assert len(provider.session.calls) == 2


# --- test de connexion --------------------------------------------------


def test_connection_ok_lists_categories():
    provider = make(ok(CAPS))
    result = provider.test_connection()
    assert result["ok"] is True and result["error"] is None
    assert {"id": "2000", "name": "Movies"} in result["categories"]
    query = parse_qs(urlsplit(provider.session.calls[0][0]).query)
    assert query["t"] == ["caps"] and query["apikey"] == [KEY]


def test_connection_with_unsaved_values():
    provider = TorznabProvider()
    provider.session = FakeSession(ok(CAPS))
    result = provider.test_connection("http://localhost:9117/api", "k")
    assert result["ok"] is True
    assert provider.session.calls[0][0].startswith("http://localhost:9117/api?")


def test_connection_failures_are_safe():
    for response in (FakeResponse(403, b""), ok(ERROR_DOC), ok(b"<rss/>"),
                     requests.ConnectionError(f"x apikey={KEY}")):
        result = make(response).test_connection()
        assert result["ok"] is False
        assert KEY not in json.dumps(result)
    bad = TorznabProvider().test_connection("http://example.com/api", KEY)
    assert bad["ok"] is False and KEY not in json.dumps(bad)


# --- mode Updates -------------------------------------------------------


def test_search_adapts_to_legacy_contract():
    provider = make(ok())
    result = provider.search("Final Cut Pro")
    assert result["status"] == "found"
    assert result["provider"] == "c411"
    # 10.8.1 > 10.7 malgré les seeders ; à version égale, le plus de seeders.
    assert result["latest_version"] == "10.8.1"
    assert result["torrent_url"] == "https://tracker.example/dl/2.torrent"
    assert result["update_url"] == "https://tracker.example/dl/2.torrent"
    assert result["downloads"] == [
        {"label": "torrent", "url": "https://tracker.example/dl/2.torrent",
         "kind": "torrent"}
    ]


def test_search_prefers_page_url_and_first_on_tie():
    body = RSS.replace(b'value="40"', b'value="12"')
    result = make(ok(body)).search("Final Cut Pro")
    assert result["torrent_url"] == "https://tracker.example/dl/1.torrent"
    assert result["update_url"].startswith("https://tracker.example/details/1")


def test_search_not_found_when_titles_do_not_match():
    assert make(ok()).search("Logic Pro")["status"] == "not_found"
    assert make(ok(b"<rss><channel/></rss>")).search("x y")["status"] == (
        "not_found"
    )


def test_search_error_contract():
    result = make(requests.Timeout(KEY)).search("Final Cut Pro")
    assert result["status"] == "error" and result["error"] == "Timeout"
    assert result["latest_version"] is None and result["downloads"] == []


# --- search_free (scraper) ----------------------------------------------


class FreeProvider:
    supports_free_search = True
    is_torrent = True

    def __init__(self, name, hits=None, error=None, delay=0.0):
        self.name = name
        self._hits = hits or []
        self._error = error
        self._delay = delay

    def search(self, app_name):  # pragma: no cover - non utilisé ici
        raise AssertionError("search() ne doit pas être appelé")

    def search_results(self, query, limit=20):
        if self._delay:
            time.sleep(self._delay)
        if self._error:
            raise self._error
        return [dict(hit, provider=self.name) for hit in self._hits]


class PlainProvider:
    def __init__(self, name):
        self.name = name

    def search(self, app_name):  # pragma: no cover
        raise AssertionError("ne doit pas être appelé")


def test_search_free_hits_errors_skipped():
    scraper = MultiProviderScraper([
        PlainProvider("html"),
        FreeProvider(
            "a", [{"title": "Final Cut A1"}, {"title": "Final Cut A2"}]
        ),
        FreeProvider("b", error=RuntimeError(f"boom apikey={KEY}")),
        FreeProvider("c", [{"title": "Final Cut C1"}]),
        FreeProvider("d", error=TorznabError("Erreur Torznab 100")),
    ])
    result = scraper.search_free("  final   cut ")
    assert [h["title"] for h in result["hits"]] == [
        "Final Cut A1", "Final Cut A2", "Final Cut C1",
    ]
    assert [h["provider"] for h in result["hits"]] == ["a", "a", "c"]
    assert result["errors"] == {
        "b": "RuntimeError", "d": "Erreur Torznab 100",
    }
    assert result["skipped"] == ["html"]


def test_search_free_no_capable_provider_or_empty_query():
    scraper = MultiProviderScraper([PlainProvider("html")])
    assert scraper.search_free("x") == {
        "hits": [], "errors": {}, "skipped": ["html"],
    }
    free = FreeProvider("a", [{"title": "A1"}])
    assert MultiProviderScraper([free]).search_free("  ")["hits"] == []


def test_search_free_timeout_is_reported_per_provider():
    slow = FreeProvider("slow", delay=3)
    fast = FreeProvider("fast", [{"title": "X"}])
    scraper = MultiProviderScraper([slow, fast], timeout=0.2)
    started = time.monotonic()
    result = scraper.search_free("x")
    assert time.monotonic() - started < 2.5
    assert [h["title"] for h in result["hits"]] == ["X"]
    assert "slow" in result["errors"] and "fast" not in result["errors"]


def test_search_free_circuit_breaker_opens():
    slow = FreeProvider("slow", delay=1)
    scraper = MultiProviderScraper([slow], timeout=0.1)
    for _ in range(3):
        scraper.search_free("x")
    started = time.monotonic()
    result = scraper.search_free("x")
    assert time.monotonic() - started < 0.5
    assert "ignorée" in result["errors"]["slow"]


def test_search_free_cancel():
    cancel = threading.Event()
    scraper = MultiProviderScraper([FreeProvider("slow", delay=2)])
    threading.Timer(0.3, cancel.set).start()
    started = time.monotonic()
    with pytest.raises(SearchCancelled):
        scraper.search_free("x", cancel=cancel)
    assert time.monotonic() - started < 1.5

    cancel.set()
    with pytest.raises(SearchCancelled):
        scraper.search_free("x", cancel=cancel)


def test_search_free_with_real_torznab_provider():
    provider = make(ok())
    result = MultiProviderScraper([provider]).search_free("Final Cut Pro")
    # « Autre App 1.0 » n'a rien à voir avec la requête : écarté (pertinence).
    assert len(result["hits"]) == 3 and result["errors"] == {}
    assert all("Final Cut Pro" in h["title"] for h in result["hits"])
    failing = make(requests.ConnectionError(f"apikey={KEY}"))
    result = MultiProviderScraper([failing]).search_free("x")
    assert result["errors"] == {"c411": "ConnectionError"}


# --- configuration ------------------------------------------------------


def new_settings(tmp_path):
    return SettingsManager(str(tmp_path / "settings.json"))


def test_override_whitelist_and_validation(tmp_path):
    settings = new_settings(tmp_path)
    kept = settings.update_builtin_source("c411", {
        "base_url": BASE, "api_key": KEY, "label": "C411 perso",
        "search_url": "https://x.example/{query}", "item_xpath": "//a",
        "is_torrent": False,
    })
    assert kept == {"base_url": BASE, "api_key": KEY, "label": "C411 perso"}

    for bad in (
        {"base_url": "http://example.com/api", "api_key": KEY},
        {"base_url": "https://u:p@h.example/api", "api_key": KEY},
        {"base_url": BASE, "api_key": "a b"},
        {"base_url": BASE, "api_key": "x" * 300},
    ):
        with pytest.raises(ValueError):
            settings.update_builtin_source("c411", bad)

    # base_url/api_key ne s'appliquent pas aux sources HTML.
    assert settings.update_builtin_source(
        "torrentmac", {"base_url": BASE, "api_key": KEY}
    ) == {}


def test_hand_edited_invalid_values_are_ignored(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"builtin_overrides": {"c411": {
        "base_url": "http://example.com/api", "api_key": KEY,
    }}}))
    config = SettingsManager(str(path)).get_sources_config()
    assert config["builtin_overrides"] == {"c411": {"api_key": KEY}}
    assert "c411" not in [p.name for p in build_providers(config)]


def test_empty_api_key_keeps_the_stored_one(tmp_path):
    settings = new_settings(tmp_path)
    settings.update_builtin_source("c411", {"base_url": BASE, "api_key": KEY})
    kept = settings.update_builtin_source(
        "c411", {"base_url": "http://localhost:9117/api"}
    )
    assert kept == {"base_url": "http://localhost:9117/api", "api_key": KEY}
    settings.reset_builtin_source("c411")
    assert settings.get_builtin_override("c411") == {}


@pytest.mark.skipif(os.name != "posix", reason="permissions POSIX")
def test_settings_file_is_0600_with_api_key(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{}")
    path.chmod(0o644)
    settings = SettingsManager(str(path))
    settings.update_builtin_source("c411", {"base_url": BASE, "api_key": KEY})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text())["builtin_overrides"]["c411"][
        "api_key"
    ] == KEY
    assert list(tmp_path.glob(".settings.json.*.tmp")) == []


def test_build_providers_includes_c411_only_when_configured(tmp_path):
    settings = new_settings(tmp_path)
    assert "c411" not in [p.name for p in build_providers(
        settings.get_sources_config())]
    settings.update_builtin_source("c411", {"base_url": BASE})
    assert "c411" not in [p.name for p in build_providers(
        settings.get_sources_config())]  # clé manquante
    settings.update_builtin_source("c411", {"base_url": BASE, "api_key": KEY})
    config = settings.get_sources_config()
    providers = {p.name: p for p in build_providers(config)}
    assert providers["c411"].is_configured
    assert providers["c411"].base_url == BASE
    assert providers["c411"].api_key == KEY
    # Le provider partagé n'est jamais muté.
    from app.core.providers import DEFAULT_PROVIDERS
    shared = next(p for p in DEFAULT_PROVIDERS if p.name == "c411")
    assert shared.base_url == "" and shared.api_key == ""
    # Désactivée ou cachée : omise même configurée.
    settings.remove_source("c411")
    assert "c411" not in [p.name for p in build_providers(
        settings.get_sources_config())]


def test_describe_sources_never_exposes_api_key(tmp_path):
    settings = new_settings(tmp_path)
    rows = {r["name"]: r for r in describe_sources(
        settings.get_sources_config())}
    assert rows["c411"]["configured"] is False
    assert rows["c411"]["config"]["has_api_key"] is False
    assert rows["c411"]["editable_fields"] == [
        "api_key", "base_url", "categories", "label",
    ]
    assert "base_url" not in rows["torrentmac"]["config"]

    settings.update_builtin_source("c411", {"base_url": BASE, "api_key": KEY})
    rows = {r["name"]: r for r in describe_sources(
        settings.get_sources_config())}
    row = rows["c411"]
    assert row["configured"] is True and row["overridden"] is True
    assert row["config"]["base_url"] == BASE
    assert row["config"]["has_api_key"] is True
    assert row["config"]["api_key"] == ""
    assert KEY not in json.dumps(rows)


# --- clé d'API dans une réponse <error> (régression M2) -----------------

_PADDED = ("x" * 74) + f" {KEY}"  # la coupe à 80 caractères laisserait un préfixe

ECHOING_ERRORS = [
    f'<error code="100" description="Key {KEY} is unknown"/>'.encode(),
    f'<error code="100" description="{_PADDED}"/>'.encode(),
    f'<error code="{KEY}" description="x"/>'.encode(),
    f'<error code="100">Key {KEY} is unknown</error>'.encode(),
    b'<error code="100" description="bad apikey=Autre123 &amp; token=Tok456"/>',
]


@pytest.mark.parametrize("body", ECHOING_ERRORS)
def test_error_document_never_exposes_api_key(body, caplog):
    caplog.set_level(logging.DEBUG)
    provider = make(ok(body))
    with pytest.raises(TorznabError) as raised:
        provider.search_results("final cut")
    reason = raised.value.reason
    assert reason.startswith("Erreur Torznab")
    for secret in (KEY, KEY[:6], "Autre123", "Tok456"):
        assert secret not in reason

    result = make(ok(body)).search("final cut")
    assert result["status"] == "error"
    assert KEY not in json.dumps(result)
    assert KEY[:6] not in json.dumps(result)
    assert KEY not in caplog.text and KEY[:6] not in caplog.text

    test = make(ok(body)).test_connection()
    assert test["ok"] is False
    assert KEY not in test["error"] and KEY[:6] not in test["error"]


def test_error_reason_stays_useful_when_key_is_masked():
    provider = make(
        ok(f'<error code="100" description="Key {KEY} is unknown"/>'.encode())
    )
    with pytest.raises(TorznabError) as raised:
        provider.search_results("x")
    assert raised.value.reason == "Erreur Torznab 100 : Key *** is unknown"


def test_parse_feed_masks_explicit_api_key():
    body = f'<error code="1" description="{KEY} refused"/>'.encode()
    with pytest.raises(TorznabError) as raised:
        parse_feed(body, "c411", 5, KEY)
    assert KEY not in raised.value.reason


# --- clé collée dans l'URL (m2) ------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["apikey", "api_key", "jackett_apikey", "token", "passkey", "key", "ApiKey"],
)
def test_check_endpoint_rejects_secret_in_query(name):
    url = f"https://indexer.example.org/api?cat=1&{name}=abc"
    with pytest.raises(ValueError) as raised:
        check_endpoint(url)
    assert "Ne collez pas la clé API dans l'URL" in str(raised.value)
    assert "abc" not in str(raised.value)
    assert make(base=url).is_configured is False


def test_check_endpoint_accepts_harmless_query():
    url = "https://indexer.example.org/api?cat=4030"
    assert check_endpoint(url) == url


def test_requests_still_pass_validator_with_apikey_param():
    provider = make(ok())
    assert provider.search_results("final cut")
    assert "apikey=" in provider.session.calls[0][0]


def test_test_connection_reports_key_in_url():
    provider = make(base="https://indexer.example.org/api?apikey=zzz")
    result = provider.test_connection()
    assert result["ok"] is False
    assert "Ne collez pas la clé API dans l'URL" in result["error"]
    assert provider.session.calls == []
