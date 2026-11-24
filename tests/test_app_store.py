"""Tests App Store sans accès au réseau."""

from copy import deepcopy

from app.core.app_store import AppStoreLookup, inspect_catalog, store_page
from app.ui.workers import OfficialBatch


def application():
    return {
        "name": "Example",
        "bundle_id": "org.example.desktop",
        "path": "/Applications/Example.app",
        "version": "1.0",
        "build_version": "100",
    }


def catalog(version="2.0", bundle_id="org.example.desktop"):
    return {
        "results": [{
            "bundleId": bundle_id,
            "kind": "mac-software",
            "version": version,
            "trackViewUrl": "https://apps.apple.com/us/app/example/id123",
            "minimumOsVersion": "12.0",
        }]
    }


def inspect(payload, app=None, *, from_store=True):
    return inspect_catalog(
        payload,
        app or application(),
        installed_from_store=from_store,
        system_version="15.0",
    )


def test_exact_mac_identity_can_report_update():
    result = inspect(catalog())
    assert result["status"] == "available"
    assert result["latest_version"] == "2.0"


def test_wrong_bundle_is_rejected():
    result = inspect(catalog(bundle_id="org.other.desktop"))
    assert result["catalog_found"] is False
    assert result["status"] == "unknown"


def test_ios_result_is_not_used_for_mac():
    payload = catalog()
    payload["results"][0]["kind"] = "software"
    assert inspect(payload)["catalog_found"] is False


def test_non_store_install_is_not_marked_current():
    result = inspect(catalog("1.0"), from_store=False)
    assert result["catalog_found"] is True
    assert result["status"] == "unknown"
    assert result["distribution_verified"] is False


def test_current_store_version_is_recognized():
    assert inspect(catalog("1.0"))["status"] == "current"


def test_higher_macos_requirement_is_reported():
    payload = catalog()
    payload["results"][0]["minimumOsVersion"] = "99.0"
    assert inspect(payload)["status"] == "incompatible"


def test_inspection_does_not_mutate_payload():
    payload = catalog()
    before = deepcopy(payload)
    inspect(payload)
    assert payload == before


def test_non_apple_page_is_rejected():
    assert store_page("https://example.org/download") is None
    assert store_page("https://apps.apple.com.evil.example/app") is None


def test_lookup_is_shared_between_installations(monkeypatch):
    lookup = AppStoreLookup("US", minimum_interval=0)
    calls = []

    def fake_lookup(bundle_id):
        calls.append(bundle_id)
        return catalog()

    monkeypatch.setattr(lookup, "_lookup", fake_lookup)
    first = application()
    second = {**first, "path": "/Applications/Second.app"}

    lookup.check(first)
    lookup.check(second)

    assert calls == ["org.example.desktop"]


def test_appstore_fallback_is_used_without_provider_result(monkeypatch):
    monkeypatch.setattr(
        "app.ui.workers.check_sparkle",
        lambda app, **kwargs: {
            "source": "sparkle",
            "status": "unknown",
            "reason": "Aucun flux déclaré",
        },
    )
    batch = OfficialBatch()
    monkeypatch.setattr(
        batch.app_store,
        "check",
        lambda app: {
            "source": "appstore",
            "status": "available",
            "catalog_found": True,
            "latest_version": "2.0",
        },
    )

    assert batch(application())["source"] == "appstore"


def test_decisive_sparkle_result_does_not_call_apple(monkeypatch):
    monkeypatch.setattr(
        "app.ui.workers.check_sparkle",
        lambda app, **kwargs: {
            "source": "sparkle",
            "status": "available",
            "latest_version": "2.0",
        },
    )
    batch = OfficialBatch()

    def forbidden(app):
        raise AssertionError("Apple ne doit pas être consulté")

    monkeypatch.setattr(batch.app_store, "check", forbidden)

    assert batch(application())["source"] == "sparkle"
