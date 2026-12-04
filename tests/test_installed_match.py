"""Rapprochement résultat de recherche / application installée."""

from app.core.installed_match import (
    InstalledIndex,
    product_name,
    snapshot_inventory,
    title_version,
)


def make_apps(tmp_path, *names):
    root = tmp_path / "Applications"
    root.mkdir()
    for name in names:
        (root / f"{name}.app").mkdir()
    return root


def test_product_name_strips_version_tags_and_platform():
    assert product_name("Mole 1.22.0 for Mac") == "Mole"
    assert product_name("Foo [TNT] 2.0") == "Foo"
    assert product_name("Adobe Photoshop 2025 v26.1.0 macOS") == (
        "Adobe Photoshop 2025"
    )
    assert product_name("Final Mac Cut 2.0") == "Final Mac Cut"
    assert product_name("Bar - Mac OS X") == "Bar"


def test_title_version_prefers_the_hit_version():
    assert title_version("Mole 1.22.0 for Mac", "1.23") == "1.23"
    assert title_version("Mole 1.22.0 for Mac") == "1.22.0"
    assert title_version("Mole for Mac") == ""


def test_inventory_match_returns_key_and_version(tmp_path):
    inventory = snapshot_inventory([
        {"installation_id": "path:/Applications/Mole.app", "name": "Mole",
         "display_name": "Mole", "path": "/Applications/Mole.app",
         "version": "1.20.0", "icon": "ignored"},
        {"name": "sans chemin"},
    ])
    assert len(inventory) == 1 and "icon" not in inventory[0]
    index = InstalledIndex(inventory, tmp_path / "absent")
    local = index.lookup("Mole 1.22.0 for Mac")
    assert local == {
        "name": "Mole", "version": "1.20.0",
        "path": "/Applications/Mole.app",
        "key": "path:/Applications/Mole.app",
    }
    assert index.lookup("SnapGene 8.2.3") is None


def test_inventory_unknown_version_is_blank(tmp_path):
    index = InstalledIndex([{
        "installation_id": "path:/A/Mole.app", "name": "Mole",
        "path": "/A/Mole.app", "version": "Unknown",
    }], tmp_path)
    assert index.lookup("Mole 1.0")["version"] == ""


def test_disk_fallback_when_inventory_is_empty_or_has_no_match(tmp_path):
    root = make_apps(tmp_path, "Mole", "Other App", ".Hidden")
    reads = []

    def reader(path):
        reads.append(path.name)
        return {"version": "1.20.0"}

    for inventory in ([], [{
        "installation_id": "path:/A/Zed.app", "name": "Zed",
        "path": "/A/Zed.app", "version": "1",
    }]):
        index = InstalledIndex(inventory, root, reader=reader)
        local = index.lookup("mole 1.22.0 for Mac")
        assert local["key"] is None and local["version"] == "1.20.0"
        assert local["path"] == str(root / "Mole.app")
        assert index.lookup("Hidden 1.0") is None
        assert index.lookup("Nothing 1.0") is None
    # Seule l'application rapprochée est lue, une fois par index.
    index = InstalledIndex([], root, reader=reader)
    index.lookup("Mole 1.0")
    index.lookup("Mole 2.0")
    assert reads.count("Mole.app") == 3 and "Other App.app" not in reads


def test_inventory_wins_over_disk_and_unreadable_bundle_is_unknown(tmp_path):
    root = make_apps(tmp_path, "Mole")

    def broken(path):
        raise OSError("illisible")

    index = InstalledIndex([], root, reader=broken)
    assert index.lookup("Mole 1.0")["version"] == ""
    inventory = [{
        "installation_id": "path:/Elsewhere/Mole.app", "name": "Mole",
        "path": "/Elsewhere/Mole.app", "version": "2.0",
    }]
    local = InstalledIndex(inventory, root, reader=broken).lookup("Mole 3.0")
    assert local["key"] == "path:/Elsewhere/Mole.app"
