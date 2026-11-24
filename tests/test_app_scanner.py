"""Tests du scanner et de la conservation des installations."""

import plistlib
from pathlib import Path

from app.core.app_scanner import AppScanner
from app.core.cache_manager import CacheManager


def make_app(root: Path, filename: str, info: dict) -> Path:
    app = root / filename
    contents = app / "Contents"
    contents.mkdir(parents=True)
    with (contents / "Info.plist").open("wb") as handle:
        plistlib.dump(info, handle)
    return app


def make_scanner(root: Path) -> AppScanner:
    return AppScanner(
        CacheManager(str(root / "cache.json")),
        applications_dir=root,
    )


def only_app(root: Path) -> dict:
    apps = make_scanner(root).scan_apps()
    assert len(apps) == 1
    return next(iter(apps.values()))


def test_versions_identity_and_display_name(tmp_path: Path) -> None:
    path = make_app(
        tmp_path,
        "Example.app",
        {
            "CFBundleName": "InternalName",
            "CFBundleDisplayName": "Example",
            "CFBundleIdentifier": "org.example.desktop",
            "CFBundleShortVersionString": "2.3",
            "CFBundleVersion": "20317",
            "SUFeedURL": "https://example.org/appcast.xml",
        },
    )
    app = only_app(tmp_path)

    assert app["name"] == "InternalName"
    assert app["display_name"] == "Example"
    assert app["bundle_id"] == "org.example.desktop"
    assert app["app_id"] == "bundle:org.example.desktop"
    assert app["installation_id"] == f"path:{path}"
    assert app["version"] == "2.3"
    assert app["build_version"] == "20317"
    assert app["sparkle_feed_url"] == "https://example.org/appcast.xml"
    assert app["source_hint"] == "sparkle"
    assert app["latest_version"] is None


def test_missing_version_does_not_use_build(tmp_path: Path) -> None:
    path = make_app(tmp_path, "Example.app", {"CFBundleVersion": "900"})
    app = only_app(tmp_path)

    assert app["version"] == "Unknown"
    assert app["build_version"] == "900"
    assert app["app_id"] == f"path:{path}"
    assert app["source_hint"] == "unknown"


def test_local_file_is_not_an_update_feed(tmp_path: Path) -> None:
    make_app(tmp_path, "Example.app", {"SUFeedURL": "file:///etc/passwd"})
    assert only_app(tmp_path)["sparkle_feed_url"] is None


def test_malformed_plist_does_not_stop_scan(tmp_path: Path) -> None:
    broken = tmp_path / "Broken.app" / "Contents"
    broken.mkdir(parents=True)
    (broken / "Info.plist").write_bytes(b"not a plist")
    make_app(tmp_path, "Valid.app", {"CFBundleName": "Valid"})

    assert only_app(tmp_path)["name"] == "Valid"


def test_missing_directory_returns_empty(tmp_path: Path) -> None:
    assert make_scanner(tmp_path / "missing").scan_apps() == {}


def test_icon_cannot_escape_resources(tmp_path: Path) -> None:
    make_app(
        tmp_path,
        "Example.app",
        {"CFBundleIconFile": "../../../outside"},
    )
    assert only_app(tmp_path)["icon_path"] is None


def test_existing_icon_is_resolved(tmp_path: Path) -> None:
    path = make_app(
        tmp_path,
        "Example.app",
        {"CFBundleIconFile": "Example"},
    )
    resources = path / "Contents" / "Resources"
    resources.mkdir()
    icon = resources / "Example.icns"
    icon.write_bytes(b"fixture")

    assert only_app(tmp_path)["icon_path"] == str(icon)


def test_scanner_does_not_write_cache(tmp_path: Path) -> None:
    make_app(tmp_path, "Example.app", {})
    make_scanner(tmp_path).scan_apps()

    assert not (tmp_path / "cache.json").exists()


def test_identical_names_and_bundle_ids_are_kept(tmp_path: Path) -> None:
    info = {
        "CFBundleName": "Firefox Nightly",
        "CFBundleIdentifier": "org.mozilla.nightly",
    }
    first = make_app(tmp_path, "Nightly A.app", info)
    second = make_app(tmp_path, "Nightly B.app", info)

    apps = make_scanner(tmp_path).scan_apps()

    assert len(apps) == 2
    assert set(apps) == {f"path:{first}", f"path:{second}"}


def test_similar_names_are_kept(tmp_path: Path) -> None:
    make_app(tmp_path, "Firefox.app", {"CFBundleName": "Firefox"})
    make_app(
        tmp_path,
        "Firefox Nightly.app",
        {"CFBundleName": "Firefox Nightly"},
    )

    apps = make_scanner(tmp_path).scan_apps()

    assert len(apps) == 2
    assert {app["name"] for app in apps.values()} == {
        "Firefox",
        "Firefox Nightly",
    }
