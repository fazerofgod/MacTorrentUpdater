"""MacAppDownload (gabarit Appked), premier résultat, first_value, test_source.

Fixtures minimales inline, sans réseau.
"""

import pytest
import requests
from lxml import html

from app.core.providers.custom import CustomSiteProvider, test_source
from app.core.providers.custom_structure import (
    check_xpath,
    first_value,
)
from app.core.providers.macappdownload import MacAppDownloadProvider

ROW = (
    '<li class="row" data-app=""><a class="row-logo" href="{href}" '
    'tabindex="-1"><span class="logo"><span class="logo-letter">A</span>'
    '</span></a><div class="row-copy"><div class="row-head">'
    '<a class="row-name" href="{href}"> <span class="row-name-text">{name}'
    '</span> <span class="row-ver-tag">{ver}</span> </a></div></div></li>'
)


def appked(*rows):
    body = "".join(ROW.format(name=n, ver=v, href=h) for n, v, h in rows)
    return (
        '<html><head><meta charset="utf-8"><title>Search</title></head>'
        f'<body><ul class="index">{body}</ul></body></html>'
    ).encode()


ADOBE = appked(
    ("Adobe Audition 2026", "v26.3.0", "/adobe-audition-2026/"),
    ("Adobe Photoshop 2026", "v27.6.0", "/adobe-photoshop-2026-v27/"),
    ("Adobe Premiere Pro 2026 v26.0.0 ARM", "26.0.0", "/premiere-pro-2026/"),
)
DETAIL = b"""<html><head><meta charset="utf-8"></head><body>
<h1 class="app-hero-title">Adobe Photoshop 2026 <span class="app-hero-ver">v27.6.0</span></h1>
<div class="article-downloads">
<a href="https://nitroflare.com/view/AAA/Photoshop_27.6.0.zip" class="dl-btn dl-nf">Download &middot; Nitroflare</a>
<a href="https://rapidgator.net/file/bbb/Photoshop_27.6.0.zip.html" class="dl-btn dl-rg">Download &middot; Rapidgator</a></div>
<a class="history-dl-link" href="https://rapidgator.net/file/old/Photoshop_26.8.0.zip.html">Rapidgator</a>
</body></html>"""
BASE = "https://macappdownload.com"


def stub(monkeypatch, provider, search, detail=DETAIL):
    def final(url):
        assert "/search/?q=" in url
        return search, url

    monkeypatch.setattr(provider, "_get_page_final", final)
    monkeypatch.setattr(provider, "_get_page", lambda url: detail)


def test_macappdownload_search_url_and_photoshop_version(monkeypatch):
    provider = MacAppDownloadProvider()
    assert provider.search_url("Adobe Photoshop 2026") == (
        f"{BASE}/search/?q=Adobe+Photoshop+2026"
    )
    stub(monkeypatch, provider, ADOBE)
    result = provider.search("Adobe Photoshop 2026")
    assert result["status"] == "found"
    assert result["latest_version"] == "27.6.0"
    assert result["update_url"] == f"{BASE}/adobe-photoshop-2026-v27/"
    # Seuls les boutons de la version courante, pas l'historique.
    assert [d["label"] for d in result["downloads"]] == [
        "nitroflare", "rapidgator",
    ]
    assert all("26.8.0" not in d["url"] for d in result["downloads"])


def test_macappdownload_generic_query_not_found(monkeypatch):
    provider = MacAppDownloadProvider()
    stub(monkeypatch, provider, ADOBE)
    assert provider.search("adobe")["status"] == "not_found"


def test_macappdownload_detail_other_format_is_not_a_failure(monkeypatch):
    provider = MacAppDownloadProvider()
    stub(monkeypatch, provider, ADOBE, b"<html><body><h1>Bienvenue</h1></body></html>")
    assert provider.search("Adobe Photoshop 2026")["latest_version"] == "27.6.0"
    stub(monkeypatch, provider, ADOBE, b"<html><body>rien</body></html>")
    assert provider.search("Adobe Photoshop 2026")["status"] == "found"


def test_macappdownload_incoherent_detail_is_refused(monkeypatch):
    provider = MacAppDownloadProvider()
    wrong_version = DETAIL.replace(b"v27.6.0", b"v1.0.0")
    stub(monkeypatch, provider, ADOBE, wrong_version)
    assert provider.search("Adobe Photoshop 2026")["status"] == "not_found"
    other_product = b'<h1 class="app-hero-title">Tidy Up v27.6.0</h1>'
    stub(monkeypatch, provider, ADOBE, other_product)
    assert provider.search("Adobe Photoshop 2026")["status"] == "not_found"


# --- premier résultat -----------------------------------------------------


def custom(**structure):
    return CustomSiteProvider({
        "label": "Appked", "search_url": f"{BASE}/search/?q={{query}}",
        **structure,
    })


STRUCT = dict(
    item_xpath="//li[@class='row']",
    name_xpath=".//span[@class='row-name-text']",
    version_xpath=".//span[@class='row-ver-tag']",
    link_xpath=".//a[@class='row-name']",
)


def stub_custom(monkeypatch, provider, content, final=None):
    monkeypatch.setattr(
        provider, "_get_page_final", lambda url: (content, final or url)
    )


def test_first_matching_block_wins_even_if_higher_version_below(monkeypatch):
    """Choix documenté : l'ordre de pertinence du site prime sur la version."""
    page = appked(
        ("Foo", "1.0.0", "/foo-1/"),
        ("Foo", "9.0.0", "/foo-9/"),
    )
    provider = custom(**STRUCT)
    stub_custom(monkeypatch, provider, page)
    result = provider.search("Foo")
    assert result["latest_version"] == "1.0.0"
    assert result["update_url"] == f"{BASE}/foo-1/"


def test_non_matching_first_block_is_skipped(monkeypatch):
    provider = custom(**STRUCT)
    stub_custom(monkeypatch, provider, ADOBE)
    assert provider.search("Adobe Photoshop 2026")["latest_version"] == "27.6.0"


def test_relative_links_use_final_url(monkeypatch):
    provider = custom(**STRUCT)
    stub_custom(monkeypatch, provider, ADOBE, f"{BASE}/search/?q=x")
    result = provider.search("Adobe Audition 2026")
    assert result["update_url"] == f"{BASE}/adobe-audition-2026/"


# --- first_value ----------------------------------------------------------


TREE = html.fromstring(
    '<div><p>  Un   <b>texte</b> </p><a href=" /x ">lien</a>'
    '<span><a href="/in/">dans</a></span><i></i></div>'
)


def test_first_value_text_cases():
    assert first_value(TREE, "//p") == "Un texte"
    assert first_value(TREE, "//p/text()") == "Un"
    assert first_value(TREE, "//a/@href") == "/x"
    assert first_value(TREE, "//i | //b") == "texte"  # i vide ignoré
    assert first_value(TREE, "count(//a)") == "2"
    assert first_value(TREE, "boolean(//a)") == "true"
    assert first_value(TREE, "//absent") is None
    assert first_value(TREE, "") is None
    assert first_value(None, "//a") is None


def test_first_value_link_cases():
    assert first_value(TREE, "//a", want="link") == "/x"
    assert first_value(TREE, "//a/@href", want="link") == "/x"
    assert first_value(TREE, "//span", want="link") == "/in/"
    assert first_value(TREE, "//b", want="link") is None
    assert first_value(TREE, "count(//a)", want="link") is None
    assert first_value(TREE, "boolean(//a)", want="link") is None
    assert first_value(TREE, "//a/text()", want="link") == "lien"


def test_first_value_link_ancestor():
    tree = html.fromstring('<a href="/p/"><span id="n">Foo</span></a>')
    assert first_value(tree.xpath("//span")[0], ".", want="link") == "/p/"


def test_check_xpath():
    assert check_xpath("//li", False) is None
    assert check_xpath(".//b", True) is None
    assert check_xpath("//b", True).startswith("Le XPath doit être relatif")
    assert check_xpath("//a[[", False).startswith("XPath invalide : ")
    assert "trop long" in check_xpath("//" + "a" * 600, False)


# --- test_source ----------------------------------------------------------


def run(monkeypatch, content, app="Adobe Photoshop 2026", final=None, **extra):
    monkeypatch.setattr(
        CustomSiteProvider,
        "_get_page_final",
        lambda self, url: (content, final or url),
    )
    config = {"label": "Appked", "search_url": f"{BASE}/search/?q={{query}}"}
    config.update(STRUCT)
    config.update(extra)
    return test_source(config, app)


def test_source_found(monkeypatch):
    out = run(monkeypatch, ADOBE)
    assert out["status"] == "found"
    assert out["result"]["latest_version"] == "27.6.0"
    assert out["first_result"]["match"] is False  # Audition est le 1er
    assert out["first_result"]["name"] == "Adobe Audition 2026"
    assert out["first_result"]["version"] == "26.3.0"


def test_source_generic_query_gives_first_result(monkeypatch):
    out = run(monkeypatch, ADOBE, app="adobe")
    assert out["status"] == "not_found" and out["result"] is None
    first = out["first_result"]
    assert first == {
        "name": "Adobe Audition 2026", "version": "26.3.0",
        "url": f"{BASE}/adobe-audition-2026/", "match": False,
    }
    assert "ne correspond pas exactement à « adobe »" in out["message"]
    assert "Adobe Audition 2026 26.3.0" in out["message"]


@pytest.mark.parametrize(
    "item, fragment, status",
    [
        ("//a[[", "XPath invalide", "error"),
        ("//table", "ne sélectionne aucun élément", "not_found"),
        ("//a/@href", "texte ou des attributs", "error"),
        ("count(//a)", "doit sélectionner des éléments", "error"),
    ],
)
def test_source_xpath_messages(monkeypatch, item, fragment, status):
    out = run(monkeypatch, ADOBE, item_xpath=item)
    assert out["status"] == status
    assert fragment in out["message"]
    assert out["result"] is None


def test_source_attribute_item_message_when_config_unvalidated(monkeypatch):
    # item_xpath attribut : accepté par la validation, signalé à l'exécution.
    out = run(monkeypatch, ADOBE, item_xpath="//li/@class")
    assert out["status"] == "error"
    assert "attributs" in out["message"]


@pytest.mark.parametrize(
    "error, fragment",
    [
        (requests.ConnectTimeout("x"), "Délai dépassé"),
        (ValueError("Durée de consultation dépassée"), "Délai dépassé"),
        (requests.ConnectionError("x"), "Connexion impossible"),
        (ValueError("Page trop volumineuse"), "Page trop volumineuse"),
    ],
)
def test_source_network_errors(monkeypatch, error, fragment):
    def boom(self, url):
        raise error

    monkeypatch.setattr(CustomSiteProvider, "_get_page_final", boom)
    out = test_source(
        {"label": "A", "search_url": f"{BASE}/search/?q={{query}}"}, "x"
    )
    assert out["status"] == "error" and fragment in out["message"]


def test_source_http_code_and_block(monkeypatch):
    for code, status, fragment in ((404, "error", "HTTP 404"),
                                   (403, "blocked", "anti-robot")):
        response = requests.Response()
        response.status_code = code

        def boom(self, url, response=response):
            raise requests.HTTPError("x", response=response)

        monkeypatch.setattr(CustomSiteProvider, "_get_page_final", boom)
        out = test_source(
            {"label": "A", "search_url": f"{BASE}/s/{{query}}"}, "x"
        )
        assert out["status"] == status and fragment in out["message"]


def test_source_unreadable_html_and_unexpected_error(monkeypatch):
    out = run(monkeypatch, b"")
    assert out["status"] == "error" and "illisible" in out["message"]

    def explode(self, url):
        raise RuntimeError("bug")

    monkeypatch.setattr(CustomSiteProvider, "_get_page_final", explode)
    out = test_source({"label": "A", "search_url": f"{BASE}/s/{{query}}"}, "x")
    assert out["status"] == "error" and "inattendue" in out["message"]


def test_source_invalid_config_and_empty_app():
    out = test_source({"label": "A", "search_url": "http://x/{query}"}, "x")
    assert out["status"] == "error" and "HTTPS" in out["message"]
    assert test_source({"label": "A", "search_url": f"{BASE}/{{query}}"}, "  ")[
        "status"] == "error"


def test_source_blocked_page(monkeypatch):
    bot = b"<html><head><title>Just a moment...</title></head></html>"
    out = run(monkeypatch, bot)
    assert out["status"] == "blocked"


def test_analyze_source_first_result(monkeypatch):
    from app.core.providers.custom import analyze_source

    monkeypatch.setattr(
        CustomSiteProvider, "_get_page_final", lambda self, url: (ADOBE, url)
    )
    result = analyze_source(
        {"label": "A", "search_url": f"{BASE}/search/?q={{query}}"}, "adobe"
    )
    first = result["first_result"]
    assert first["name"] == "Adobe Audition 2026" and first["match"] is False
    assert result["structures"][0]["first_result"] == first
