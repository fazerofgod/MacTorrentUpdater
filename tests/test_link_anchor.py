"""Ancre de téléchargement : détection, fragment, résolution (sans réseau)."""

import pytest
import requests

from app.core import link_anchor
from app.core.link_anchor import (
    find_download_fragment,
    resolve_download_url,
    validate_public_url,
    with_fragment,
)

URL = "https://exemple.com/app/"


def frag(body: str) -> str | None:
    return find_download_fragment(
        f"<html><body>{body}</body></html>".encode(), URL
    )


@pytest.fixture(autouse=True)
def fresh_cache():
    link_anchor.clear_cache()
    yield
    link_anchor.clear_cache()


# --- P1 : id / name -------------------------------------------------------


def test_p1_id_download():
    assert frag('<p>x</p><div id="download"><a href="/f.dmg">Get</a></div>') == (
        "#download")


def test_p1_dl_box_and_variants():
    assert frag('<div id="dl-box">x</div>') == "#dl-box"
    assert frag('<div id="telechargement">x</div>') == "#telechargement"
    assert frag('<div id="téléchargements">x</div>') == "#t%C3%A9l%C3%A9chargements"
    assert frag('<div id="my_dl_zone">x</div>') == "#my_dl_zone"
    assert frag('<div id="mydownloadzone">x</div>') == "#mydownloadzone"


def test_p1_name_only_on_anchor():
    assert frag('<a name="download"></a><p>x</p>') == "#download"
    assert frag('<div name="download">x</div><p>y</p>') is None


def test_p1_prefers_element_containing_download_link():
    body = (
        '<nav id="downloads-menu"><a href="/about">About</a></nav>'
        '<section id="download-area"><a href="/f.dmg">Mac</a></section>'
    )
    assert frag(body) == "#download-area"
    # Sans lien de téléchargement : premier du document.
    assert frag('<div id="dl">a</div><div id="download">b</div>') == "#dl"


def test_p1_ignores_unrelated_ids_and_scripts():
    assert frag('<div id="header">x</div><script id="download-js"></script>') is None


def test_p1_priority_over_p2():
    assert frag('<a href="/x">Download</a><div id="dl">x</div>') == "#dl"


# --- P2 : texte exact -----------------------------------------------------


def test_p2_exact_texts():
    assert frag('<a href="/x">Download</a>') == "#:~:text=Download"
    assert frag('<button>  télécharger </button>') == "#:~:text=t%C3%A9l%C3%A9charger"
    assert frag('<p>x</p><input type="submit" value="Télécharger">') == (
        "#:~:text=T%C3%A9l%C3%A9charger")
    assert frag('<a href="/x">DOWNLOAD</a>') == "#:~:text=DOWNLOAD"
    assert frag('<a href="/x">Free   Download</a><a href="/y">Download</a>') == (
        "#:~:text=Download")


@pytest.mark.parametrize(
    "body",
    [
        '<a href="/x">Download now</a>',
        '<a href="/x">Downloads</a>',
        '<input type="text" value="Download">',
        '<p>Download</p>',
        "",
    ],
)
def test_p2_not_exact_gives_none(body):
    assert frag(body) is None


def test_garbage_content_gives_none():
    assert find_download_fragment(b"", URL) is None


# --- with_fragment --------------------------------------------------------


def test_with_fragment_preserves_url_bytes():
    url = "https://a.com/p%C3%A0th/?a=1&b=%20x&c=%2f#"
    assert with_fragment("https://a.com/p%C3%A0th/?a=1&b=%20x", "#dl") == (
        "https://a.com/p%C3%A0th/?a=1&b=%20x#dl")
    assert with_fragment("https://a.com/?a=1&b=%20x", "#:~:text=Download") == (
        "https://a.com/?a=1&b=%20x#:~:text=Download")
    assert with_fragment(url, "#dl") == url  # fragment déjà présent
    assert with_fragment("https://a.com/x#top", "#dl") == "https://a.com/x#top"
    assert with_fragment("https://a.com/x", None) == "https://a.com/x"
    assert with_fragment("https://a.com/x", "") == "https://a.com/x"


# --- resolve_download_url -------------------------------------------------


class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None):
        self.status_code = status
        self.headers = headers or {"Content-Type": "text/html; charset=utf-8"}
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code), response=self)

    def iter_content(self, chunk_size):
        yield self._body


class FakeSession:
    def __init__(self, *responses, error=None):
        self.responses = list(responses)
        self.error = error
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.error is not None:
            raise self.error
        return self.responses.pop(0)


PAGE = b'<html><body><div id="download"><a href="/f.dmg">Mac</a></div></body></html>'


def test_resolve_success_and_cache():
    url = "https://exemple.com/app/?a=1&b=%20x"
    session = FakeSession(FakeResponse(body=PAGE))
    assert resolve_download_url(url, session=session) == url + "#download"
    # Cache : aucune nouvelle requête.
    assert resolve_download_url(url, session=session) == url + "#download"
    assert len(session.calls) == 1
    assert session.calls[0][1]["timeout"] == (6, 6)


def test_resolve_follows_redirect_and_returns_origin_url():
    session = FakeSession(
        FakeResponse(301, headers={"Location": "https://cdn.exemple.org/z"}),
        FakeResponse(body=PAGE),
    )
    url = "https://exemple.com/go"
    assert resolve_download_url(url, session=session) == url + "#download"
    assert session.calls[1][0] == "https://cdn.exemple.org/z"


def test_resolve_redirect_to_localhost_refused():
    for target in ("http://localhost/x", "http://127.0.0.1/", "http://10.0.0.5/a",
                   "https://user:pw@exemple.org/", "file:///etc/passwd"):
        session = FakeSession(FakeResponse(302, headers={"Location": target}))
        url = "https://exemple.com/go"
        assert resolve_download_url(url, session=session) == url
        assert len(session.calls) == 1


def test_resolve_errors_return_origin_url():
    url = "https://exemple.com/err"
    for session in (
        FakeSession(FakeResponse(500)),
        FakeSession(error=requests.ConnectTimeout("t")),
        FakeSession(error=requests.ConnectionError("c")),
        FakeSession(FakeResponse(body=b"x" * (4 * 1024 * 1024))),
    ):
        assert resolve_download_url(url, session=session) == url


def test_resolve_deadline_exceeded(monkeypatch):
    ticks = iter([0, 0, 100, 100, 100])
    monkeypatch.setattr("app.core.http_utils.time.monotonic", lambda: next(ticks))
    session = FakeSession(FakeResponse(body=PAGE))
    url = "https://exemple.com/slow"
    assert resolve_download_url(url, session=session, timeout_s=6) == url


def test_resolve_non_html_and_non_http():
    session = FakeSession(FakeResponse(
        body=PAGE, headers={"Content-Type": "application/octet-stream"}))
    url = "https://exemple.com/file.dmg"
    assert resolve_download_url(url, session=session) == url
    for other in ("ftp://exemple.com/x", "magnet:?xt=1", "javascript:alert(1)", ""):
        session = FakeSession()
        assert resolve_download_url(other, session=session) == other
        assert session.calls == []


def test_resolve_localhost_origin_never_requested():
    session = FakeSession(FakeResponse(body=PAGE))
    url = "http://127.0.0.1:8000/x"
    assert resolve_download_url(url, session=session) == url
    assert session.calls == []


def test_cache_is_bounded():
    for index in range(link_anchor.CACHE_SIZE + 10):
        link_anchor._cache_put(f"https://a.com/{index}", "x")
    assert len(link_anchor._cache) == link_anchor.CACHE_SIZE
    assert link_anchor._cache_get("https://a.com/0") is None


@pytest.mark.parametrize(
    "url",
    ["http://localhost/", "https://a.localhost/", "https://[::1]/",
     "https://192.168.1.1/", "https://a.com:8443/", "ftp://a.com/",
     "https://u:p@a.com/", "https:///x"],
)
def test_validate_public_url_refuses(url):
    with pytest.raises(ValueError):
        validate_public_url(url)


def test_validate_public_url_accepts_public_hosts():
    assert validate_public_url("http://cdn.exemple.org/x") == "http://cdn.exemple.org/x"
    assert validate_public_url("https://exemple.org:443/") == "https://exemple.org:443/"
