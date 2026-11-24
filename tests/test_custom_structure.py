"""Structures par site, détection, anti-robot et aide {query} (sans réseau)."""

import json

import pytest
import requests

from app.core.providers.base import match_title
from app.core.providers.custom import (
    CustomSiteProvider,
    analyze_source,
    detect_block,
    detect_structures,
    validate_source_config,
)
from app.core.providers.custom_structure import (
    evaluate_structure,
    extract_blocks,
    select_from_structure,
)
from app.core.query_template import auto_query, insert_query, replace_sample
from app.core.settings_manager import SettingsManager

CMACKED = b"""<html><head><title>CleanMyMac</title></head><body>
<header><a href="/">Cmacked</a></header>
<section class="search-results"><div class="app-grid-archive">
<div class="app-card-small glass-card"><a href="https://cmacked.com/app/cleanmymac/" class="app-card-link"><div class="app-icon-small"></div><div class="app-info-small"><h3 class="app-name">CleanMyMac</h3><div class="app-meta"><span class="app-version">v5.7.4</span><span class="meta-separator">&bull;</span><span class="app-date">Nov 21, 2026</span></div></div><button class="btn-view">View</button></a></div>
<div class="app-card-small glass-card"><a href="https://cmacked.com/app/cleanmymac/v5-7-2/" class="app-card-link"><div class="app-info-small"><h3 class="app-name">CleanMyMac v5.7.2</h3><div class="app-meta"><span class="app-version">v5.7.2</span></div></div></a></div>
<div class="app-card-small glass-card"><a href="https://cmacked.com/app/cleanmymac-x/" class="app-card-link"><div class="app-info-small"><h3 class="app-name">CleanMyMac X</h3><div class="app-meta"><span class="app-version">v4.15.14</span></div></div></a></div>
<div class="app-card-small glass-card"><a href="https://evil.example.org/app/cleanmymac/" class="app-card-link"><div class="app-info-small"><h3 class="app-name">CleanMyMac</h3><div class="app-meta"><span class="app-version">v9.9.9</span></div></div></a></div>
</div></section></body></html>"""

INSMAC = b"""<html><head><title>Site search</title></head><body>
<section class="feed feed--search">
<article class="search-row"><div class="search-row__body"><h2 class="search-row__title"><a class="search-row__link" href="https://insmac.org/5620-cleanmymac-5.html">CleanMyMac 5.6.1</a></h2><p>desc</p></div></article>
<article class="search-row"><div class="search-row__body"><h2 class="search-row__title"><a class="search-row__link" href="https://insmac.org/4290-cleanmymac-x.html">CleanMyMac X 4.15.14</a></h2></div></article>
<article class="search-row"><div class="search-row__body"><h2 class="search-row__title"><a class="search-row__link" href="https://insmac.org/1-cleanmymac-3.html">CleanMyMac 3.9.9 - clean and tidy on your Mac</a></h2></div></article>
</section></body></html>"""

MACBED = b"""<html><head><title>Search</title></head><body>
<ul class="index">
<li class="row" data-app=""><a class="row-logo" href="/cleanmymac-5-6-1/"><span class="logo"><span class="logo-letter">C</span></span></a><div class="row-copy"><div class="row-head"><a class="row-name" href="/cleanmymac-5-6-1/"><span class="row-name-text">CleanMyMac</span> <span class="row-ver-tag">5.6.1</span></a></div><p class="row-sum">CleanMyMac is all-in-one</p><div class="row-footer"><a class="row-cat-link" href="/apps/utilities/">Utilities</a><time class="row-meta">September 25, 2026</time></div></div></li>
<li class="row" data-app=""><a class="row-logo" href="/cleanmymac-5-6-0/"><span class="logo-letter">C</span></a><div class="row-copy"><div class="row-head"><a class="row-name" href="/cleanmymac-5-6-0/"><span class="row-name-text">CleanMyMac</span> <span class="row-ver-tag">5.6.0</span></a></div><p class="row-sum">x</p><div class="row-footer"><a class="row-cat-link" href="/apps/utilities/">Utilities</a></div></div></li>
<li class="row" data-app=""><a class="row-logo" href="/cleanmymac-5-1-0/"><span class="logo-letter">C</span></a><div class="row-copy"><div class="row-head"><a class="row-name" href="/cleanmymac-5-1-0/"><span class="row-name-text">CleanMyMac</span> <span class="row-ver-tag">5.1.0</span></a></div><p class="row-sum">x</p></div></li>
</ul></body></html>"""

BOT = (
    b"<html><head><title>Bot Detection</title>"
    b'<meta content="30" http-equiv="refresh"></head>'
    b"<body><p>Please wait while we check if you are a Human</p></body></html>"
)

PAGES = {
    "cmacked": ("https://cmacked.com/?s={query}", CMACKED, "5.7.4",
                "https://cmacked.com/app/cleanmymac/"),
    "insmac": ("https://insmac.org/?story={query}", INSMAC, "5.6.1",
               "https://insmac.org/5620-cleanmymac-5.html"),
    "macbed": ("https://www.macbed.com/search/?q={query}", MACBED, "5.6.1",
               "https://www.macbed.com/cleanmymac-5-6-1/"),
}


def make_provider(template, **structure):
    return CustomSiteProvider(
        {"label": "Site", "search_url": template, **structure}
    )


def detected(site):
    template, content, _, _ = PAGES[site]
    provider = make_provider(template)
    final = provider.search_url("CleanMyMac")
    found = detect_structures(
        content, final, "CleanMyMac", provider._validate_page_url
    )
    return provider, final, found


def stub_page(monkeypatch, provider, content, final_url=None):
    monkeypatch.setattr(
        provider,
        "_get_page_final",
        lambda url: (content, final_url or url),
    )


# --- détection ------------------------------------------------------------


@pytest.mark.parametrize("site", sorted(PAGES))
def test_detect_structures_best_version(site):
    _, _, version, url = PAGES[site]
    _, _, found = detected(site)
    assert found
    assert found[0]["best"] == {"version": version, "url": url}
    assert found[0]["matched"] >= 1
    assert len(found) <= 5 and len(found[0]["samples"]) <= 8


def test_detect_structures_separate_version_element():
    _, _, found = detected("cmacked")
    top = found[0]
    assert "app-version" in top["version_xpath"]
    assert top["version_xpath"].startswith(".//")
    assert top["name_xpath"].startswith(".//")
    assert top["matched"] == 2 and top["count"] == 3


def test_detect_structures_title_mode():
    _, _, found = detected("insmac")
    top = found[0]
    assert top["version_xpath"] == ""
    assert top["matched"] == 1 and top["count"] == 3


def test_detect_returns_empty_without_candidates():
    provider = make_provider(PAGES["macbed"][0])
    assert detect_structures(
        MACBED, "https://www.macbed.com/", "Photoshop",
        provider._validate_page_url,
    ) == []


# --- extraction et sélection ---------------------------------------------


@pytest.mark.parametrize("site", sorted(PAGES))
def test_search_with_detected_config(monkeypatch, site):
    template, content, version, url = PAGES[site]
    _, _, found = detected(site)
    structure = {k: found[0][k] for k in (
        "item_xpath", "name_xpath", "version_xpath", "link_xpath")}
    provider = make_provider(template, **structure)
    stub_page(monkeypatch, provider, content)
    result = provider.search("CleanMyMac")
    assert result["status"] == "found"
    assert result["latest_version"] == version
    assert result["update_url"] == url


def test_old_versions_ignored_and_x_edition_refused(monkeypatch):
    _, _, found = detected("cmacked")
    provider = make_provider(PAGES["cmacked"][0], **{
        k: found[0][k] for k in (
            "item_xpath", "name_xpath", "version_xpath", "link_xpath")})
    stub_page(monkeypatch, provider, CMACKED)
    assert provider.search("CleanMyMac")["latest_version"] == "5.7.4"
    assert provider.search("CleanMyMac X")["latest_version"] == "4.15.14"
    # Le résultat hors domaine (9.9.9) n'est jamais retenu.
    rows = extract_blocks(
        __import__("lxml.html", fromlist=["html"]).fromstring(CMACKED),
        provider.structure,
        "https://cmacked.com/?s=x",
        provider._validate_page_url,
    )
    assert all("evil" not in row["url"] for row in rows)
    assert {row["version"] for row in rows} == {"5.7.4", "5.7.2", "4.15.14"}


def test_v_prefix_in_title_mode(monkeypatch):
    content = (
        b'<article><h2><a href="https://exemple.com/b/">Bartender v6.1</a>'
        b"</h2></article>"
    )
    provider = make_provider("https://exemple.com/?s={query}")
    stub_page(monkeypatch, provider, content)
    assert provider.search("Bartender")["latest_version"] == "6.1"


def test_match_title_default_unchanged_for_v_prefix():
    assert match_title("Bartender v6.1", "Bartender") is None
    assert match_title("Bartender v6.1", "Bartender", True) == "6.1"
    assert match_title("Bartender 6.1", "Bartender") == "6.1"


def test_same_version_two_urls_keeps_first(monkeypatch):
    # Règle « premier résultat » : plus de refus pour ambiguïté (avant :
    # not_found) ; le premier bloc du document est retenu.
    content = (
        b'<div class="r"><a href="/a/"><i class="n">Foo</i>'
        b'<b class="v">1.2.0</b></a></div>'
        b'<div class="r"><a href="/b/"><i class="n">Foo</i>'
        b'<b class="v">1.2.0</b></a></div>'
    )
    provider = make_provider(
        "https://exemple.com/?s={query}",
        item_xpath="//div[@class='r']",
        name_xpath=".//i",
        version_xpath=".//b",
    )
    stub_page(monkeypatch, provider, content)
    result = provider.search("Foo")
    assert result["status"] == "found"
    assert result["update_url"] == "https://exemple.com/a/"


def test_link_fallback_is_ancestor_anchor():
    from lxml import html

    tree = html.fromstring(
        '<a href="/p/"><span class="n">Foo</span><em>1.0</em></a>'
    )
    structure = {
        "item_xpath": "//span[@class='n']",
        "version_xpath": "../em",
    }
    # Le XPath de version relatif sans « . » est refusé à la validation ;
    # ici on contrôle seulement le repli de lien via l'ancêtre.
    rows = extract_blocks(
        tree, {**structure, "version_xpath": "./../em"},
        "https://exemple.com/", lambda url: url,
    )
    assert [row["url"] for row in rows] == ["https://exemple.com/p/"]
    assert rows[0]["version"] == "1.0"


def test_evaluate_structure_none_when_unusable():
    from lxml import html

    tree = html.fromstring("<html><body><p>rien</p></body></html>")
    assert evaluate_structure(
        tree, {"item_xpath": "//li"}, "Foo", "https://a.com/", lambda u: u
    ) is None
    assert select_from_structure(
        tree, {"item_xpath": "//li"}, "Foo", "https://a.com/", lambda u: u
    ) is None


# --- rétro-compatibilité et validation -----------------------------------


def test_legacy_result_xpath_only(monkeypatch):
    provider = make_provider(
        "https://exemple.com/?s={query}", result_xpath="//a[@href]"
    )
    assert provider.structure == {}
    stub_page(
        monkeypatch,
        provider,
        b'<a href="/v/">VLC 3.0.21</a><a href="/w/">VLC 3.0.20</a>',
    )
    result = provider.search("VLC")
    assert result["latest_version"] == "3.0.21"
    assert result["update_url"] == "https://exemple.com/v/"


def test_structure_keys_kept_only_when_set():
    base = {"label": "Site", "search_url": "https://exemple.com/?s={query}"}
    assert "item_xpath" not in validate_source_config(base)
    full = validate_source_config({
        **base, "item_xpath": "//li", "name_xpath": ".//b",
        "version_xpath": "self::*", "link_xpath": "descendant::a",
    })
    assert full["item_xpath"] == "//li" and full["link_xpath"] == "descendant::a"


@pytest.mark.parametrize(
    "extra",
    [
        {"item_xpath": "//li[["},
        {"item_xpath": "//li", "name_xpath": "//b"},
        {"item_xpath": "//li", "version_xpath": "b"},
        {"item_xpath": "//li", "link_xpath": ".//a[["},
        {"item_xpath": "//" + "a" * 500},
        {"item_xpath": "string(//li)"},
        {"name_xpath": ".//b"},
    ],
)
def test_invalid_structure_configs(extra):
    with pytest.raises(ValueError):
        validate_source_config({
            "label": "Site",
            "search_url": "https://exemple.com/?s={query}",
            **extra,
        })


# --- anti-robot -----------------------------------------------------------


def test_detect_block_on_bot_page_and_not_on_normal_pages():
    assert detect_block(BOT, "https://filecr.com/search/") is not None
    for page in (CMACKED, INSMAC, MACBED):
        assert detect_block(page, "https://x.com/?s=a") is None
    assert detect_block(b"<html><body>ok</body></html>",
                        "https://filecr.com/pw-verify?next=%2Fsearch%2F")
    assert detect_block(b"<title>Just a moment...</title>", "https://a.com/")
    assert detect_block(b"<html><body>ok</body></html>", "https://a.com/") is None
    # Même URL que demandée : « verify » vient de la recherche.
    url = "https://a.com/?s=verify"
    assert detect_block(b"<html><body>ok</body></html>", url, url) is None


def test_long_page_mentioning_captcha_is_not_blocked():
    body = b"<p>" + b"mot " * 800 + b"captcha</p>"
    assert detect_block(b"<html><body>" + body + b"</body></html>",
                        "https://a.com/") is None


def test_search_on_bot_page_reports_blocked(monkeypatch):
    provider = make_provider("https://filecr.com/search/?q={query}")
    stub_page(
        monkeypatch, provider, BOT,
        "https://filecr.com/pw-verify?next=%2Fsearch%2F",
    )
    result = provider.search("CleanMyMac")
    assert result["status"] == "error" and result["error"] == "blocked"
    assert "anti-robot" in result["reason"]


def test_http_403_is_blocked(monkeypatch):
    provider = make_provider("https://exemple.com/?s={query}")
    response = requests.Response()
    response.status_code = 403

    def refuse(url):
        raise requests.HTTPError("403", response=response)

    monkeypatch.setattr(provider, "_get_page_final", refuse)
    result = provider.search("VLC")
    assert result["error"] == "blocked" and result["reason"]


def test_analyze_source(monkeypatch):
    def fake(self, url):
        return MACBED, url

    monkeypatch.setattr(CustomSiteProvider, "_get_page_final", fake)
    result = analyze_source(
        {"label": "Macbed", "search_url": PAGES["macbed"][0]}, "CleanMyMac"
    )
    assert result["blocked"] is None
    assert result["structures"][0]["best"]["version"] == "5.6.1"

    monkeypatch.setattr(
        CustomSiteProvider, "_get_page_final", lambda self, url: (BOT, url)
    )
    blocked = analyze_source(
        {"label": "Macbed", "search_url": PAGES["macbed"][0]}, "CleanMyMac"
    )
    assert blocked["blocked"] and blocked["structures"] == []


def test_scraper_passes_reason():
    from app.core.scraper import MultiProviderScraper as Scraper

    class Blocked:
        name = "bloque"

        def search(self, app_name):
            return {"status": "error", "error": "blocked", "reason": "Raison"}

    entry = Scraper([Blocked()]).search("X")["by_provider"]["bloque"]
    assert entry["reason"] == "Raison" and entry["error"] == "blocked"


# --- aide {query} ---------------------------------------------------------


def test_auto_query():
    assert auto_query("https://cmacked.com/?s=") == "https://cmacked.com/?s={query}"
    assert auto_query("https://a.com/?s={query}") == "https://a.com/?s={query}"
    assert auto_query("https://a.com/?s") == "https://a.com/?s"


def test_insert_query():
    assert insert_query("https://a.com/s/", 16) == "https://a.com/s/{query}"
    assert insert_query("ab", 1) == "a{query}b"
    assert insert_query("ab{query}", 0) == "ab{query}"
    assert insert_query("ab", 99) == "ab{query}"


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://a.com/?s=CleanMyMac", "https://a.com/?s={query}"),
        ("https://a.com/?s=cleanmymac&x=1", "https://a.com/?s={query}&x=1"),
        ("https://a.com/search/CleanMyMac/", "https://a.com/search/{query}/"),
        ("https://a.com/?s=Clean+My+Mac", None),
        ("https://cleanmymac.com/?s=zzz", None),
        ("https://a.com/?s={query}", None),
    ],
)
def test_replace_sample(url, expected):
    assert replace_sample(url, "CleanMyMac") == expected


def test_replace_sample_encoded_forms():
    assert replace_sample("https://a.com/?s=Clean+My+Mac", "Clean My Mac") == (
        "https://a.com/?s={query}"
    )
    assert replace_sample("https://a.com/s/Clean%20My%20Mac", "Clean My Mac") == (
        "https://a.com/s/{query}"
    )


# --- réglages -------------------------------------------------------------


def test_update_custom_source_replaces_only_that_entry(tmp_path):
    path = tmp_path / "s.json"
    junk = {"label": "", "search_url": "http://bad"}
    path.write_text(json.dumps({"custom_sources": [junk]}))
    settings = SettingsManager(str(path))
    url = "https://exemple.com/?s={query}"
    settings.add_custom_source({"label": "Un", "search_url": url})
    settings.add_custom_source({"label": "Deux", "search_url": url})

    updated = settings.update_custom_source(
        "un",
        {"label": "Un bis", "search_url": url, "item_xpath": "//li",
         "name": "ignore"},
    )
    assert updated["name"] == "un" and updated["label"] == "Un bis"
    raw = json.loads(path.read_text())["custom_sources"]
    assert raw[0] == junk
    assert [e["name"] for e in raw[1:]] == ["un", "deux"]
    assert raw[1]["item_xpath"] == "//li" and raw[2]["label"] == "Deux"

    with pytest.raises(ValueError):
        settings.update_custom_source("absent", {"label": "x", "search_url": url})
    with pytest.raises(ValueError):
        settings.update_custom_source(
            "un", {"label": "Un", "search_url": "http://bad"}
        )
