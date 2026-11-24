"""Tests Sparkle déterministes, sans réseau ni applications réelles."""

import pytest

from app.core.sparkle import (
    MAX_FEED_BYTES,
    SPARKLE_NS,
    inspect_appcast,
    numeric_version,
)


def feed(items: str) -> bytes:
    return (
        f'<rss xmlns:sparkle="{SPARKLE_NS}">'
        f"<channel>{items}</channel></rss>"
    ).encode("utf-8")


def item(build: str, version: str = "2.0", extra: str = "") -> str:
    return (
        "<item>"
        f"<sparkle:version>{build}</sparkle:version>"
        f"<sparkle:shortVersionString>{version}</sparkle:shortVersionString>"
        f"{extra}</item>"
    )


def inspect(content: bytes, build: str = "100") -> dict:
    return inspect_appcast(
        content,
        {"build_version": build, "version": "1.0"},
        system_version="15.0",
        architecture="arm64",
    )


@pytest.mark.parametrize("version", ["1beta2", "", "Unknown", "1-2"])
def test_ambiguous_numeric_versions_are_rejected(version: str) -> None:
    with pytest.raises(ValueError):
        numeric_version(version)


def test_trailing_zeros_are_equivalent() -> None:
    assert numeric_version("1.0.0") == numeric_version("1")


def test_comparison_uses_build_not_display_version() -> None:
    result = inspect(feed(item("200", "1.1")))

    assert result["status"] == "available"
    assert result["latest_version"] == "1.1"
    assert result["latest_build"] == "200"


@pytest.mark.parametrize(
    ("installed", "expected"),
    [("200", "current"), ("300", "ahead"), ("", "unknown")],
)
def test_installed_build_states(installed: str, expected: str) -> None:
    assert inspect(feed(item("200")), installed)["status"] == expected


def test_feed_order_does_not_determine_latest() -> None:
    result = inspect(feed(item("300", "3.0") + item("200", "2.0")))
    assert result["latest_build"] == "300"


def test_legacy_enclosure_attributes() -> None:
    content = feed(
        '<item><enclosure sparkle:version="200" '
        'sparkle:shortVersionString="2.1" /></item>'
    )

    assert inspect(content)["latest_version"] == "2.1"


def test_named_channel_is_excluded() -> None:
    beta = item("900", extra="<sparkle:channel>beta</sparkle:channel>")
    result = inspect(feed(beta + item("200")))

    assert result["latest_build"] == "200"


def test_incompatible_release_does_not_mask_compatible_one() -> None:
    future = item(
        "900",
        extra="<sparkle:minimumSystemVersion>99.0</sparkle:minimumSystemVersion>",
    )
    result = inspect(feed(future + item("200")))

    assert result["latest_build"] == "200"


def test_no_compatible_release_is_not_reported_current() -> None:
    future = item(
        "900",
        extra="<sparkle:minimumSystemVersion>99.0</sparkle:minimumSystemVersion>",
    )

    assert inspect(feed(future))["status"] == "unknown"


def test_unknown_hardware_constraint_is_not_ignored() -> None:
    content = feed(
        item(
            "200",
            extra="<sparkle:hardwareRequirements>other</sparkle:hardwareRequirements>",
        )
    )

    assert inspect(content)["status"] == "unknown"


def test_dtd_is_rejected() -> None:
    content = b'<!DOCTYPE rss [<!ENTITY x "test">]><rss><channel /></rss>'
    result = inspect(content)

    assert result["status"] == "unknown"
    assert "DTD" in result["reason"]


def test_invalid_xml_is_not_reported_current() -> None:
    assert inspect(b"<rss>")["status"] == "unknown"


def test_oversized_feed_is_rejected() -> None:
    assert inspect(b"x" * (MAX_FEED_BYTES + 1))["status"] == "unknown"
