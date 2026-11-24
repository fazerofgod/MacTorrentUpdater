"""Propagation du statut par provider dans MultiProviderScraper."""

from app.core.scraper import MultiProviderScraper


class Fake:
    def __init__(self, name, result=None, exc=None):
        self.name = name
        self._result = result
        self._exc = exc

    def search(self, app_name):
        if self._exc:
            raise self._exc
        return self._result


def test_status_error_and_default():
    scraper = MultiProviderScraper([
        Fake("a", {"latest_version": "1.0"}),
        Fake("b", {"latest_version": None}),
        Fake("c", {"status": "error", "error": "Timeout"}),
        Fake("d", exc=RuntimeError("x")),
        Fake("e", {"latest_version": "2.0", "status": "found"}),
    ])
    by = scraper.search("App")["by_provider"]
    assert by["a"]["status"] == "found"
    assert by["b"]["status"] == "not_found"
    assert by["c"]["status"] == "error" and by["c"]["error"] == "Timeout"
    assert by["d"]["status"] == "error" and by["d"]["error"] == "RuntimeError"
    assert by["e"]["status"] == "found"
    assert "error" not in by["a"]
