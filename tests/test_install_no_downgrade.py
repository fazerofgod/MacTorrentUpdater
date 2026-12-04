"""Mode Search : l'installation ne rétrograde ni ne réinstalle jamais."""

import plistlib

import pytest

from test_install_worker import Harness, work_leftovers  # noqa: F401

SEARCH_KEY = "search:torrentmac:" + "ab" * 8
BUNDLE_ID = "com.example.foo"


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture
def harness(qapp, tmp_path):
    h = Harness(tmp_path)
    h.row = {
        "name": "Foo 2.0",
        "display_name": "Foo 2.0",
        "installation_id": SEARCH_KEY,
        "provider": "torrentmac",
        "version": "2.0",
    }
    return h


def write_bundle(app, short=None, build=None, bundle_id=BUNDLE_ID):
    info = {"CFBundleIdentifier": bundle_id}
    if short is not None:
        info["CFBundleShortVersionString"] = short
    if build is not None:
        info["CFBundleVersion"] = build
    (app / "Contents").mkdir(parents=True, exist_ok=True)
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps(info))
    (app / "Contents" / "marker").write_text("intact")


def installed_app(harness, name="Foo.app", **versions):
    app = harness.tmp / "Applications" / name
    write_bundle(app, **versions)
    return app


def staged_with(harness, **versions):
    def extract(content, row, stage, mnt, *, is_cancelled=None):
        harness.rec.calls.append("extract")
        app = stage / "Foo.app"
        write_bundle(app, **versions)
        return app

    worker = harness.build()
    worker.steps.extract = extract
    return worker


def assert_refused(harness, target, *fragments):
    assert len(harness.failed) == 1 and not harness.installed
    key, message = harness.failed[0]
    assert key == "install"
    assert message.startswith("Échec à l'étape 4/5 « Installation » : ")
    for fragment in fragments:
        assert fragment in message
    assert "search:" not in message
    assert "replace" not in harness.rec.calls
    assert "repair" not in harness.rec.calls
    assert (target / "Contents" / "marker").read_text() == "intact"
    assert work_leftovers(harness) == []


def test_higher_installed_version_is_refused(harness):
    target = installed_app(harness, short="3.0")
    staged_with(harness, short="2.0").run()
    assert_refused(
        harness, target,
        "Version installée (3.0) supérieure à celle à installer (2.0)",
        "ne pas rétrograder",
    )


def test_equal_version_is_refused_as_already_installed(harness):
    target = installed_app(harness, short="2.0")
    staged_with(harness, short="2.0.0").run()  # zéros finaux ignorés
    assert_refused(harness, target, "déjà installée à la version 2.0")


def test_lower_installed_version_proceeds(harness):
    installed_app(harness, short="1.9")
    staged_with(harness, short="2.0").run()
    assert harness.failed == []
    assert len(harness.installed) == 1
    assert "replace" in harness.rec.calls


def test_version_comparison_is_numeric_not_lexical(harness):
    installed_app(harness, short="9.0")
    staged_with(harness, short="10.0").run()
    assert harness.failed == [] and "replace" in harness.rec.calls


def test_build_number_is_used_when_short_version_is_missing(harness):
    target = installed_app(harness, build="120")
    staged_with(harness, build="100").run()
    assert_refused(harness, target, "(120)", "(100)")


@pytest.mark.parametrize(
    "installed,incoming",
    [
        (dict(short="1.0"), dict(short="2.0 beta")),
        (dict(short="1.0-rc1"), dict(short="2.0")),
        (dict(short="1.0"), dict()),
        (dict(), dict(short="2.0")),
        (dict(), dict()),
    ],
)
def test_unparseable_or_missing_version_is_refused(
    harness, installed, incoming
):
    target = installed_app(harness, **installed)
    staged_with(harness, **incoming).run()
    assert_refused(
        harness, target,
        "Impossible de comparer les versions (installée : ",
        "installation annulée par sécurité.",
    )


def test_unparseable_message_shows_the_versions(harness):
    target = installed_app(harness, short="1.0")
    staged_with(harness, short="2.0 beta").run()
    assert_refused(
        harness, target, "installée : 1.0, à installer : 2.0 beta"
    )


def test_new_install_without_target_proceeds(harness):
    staged_with(harness, short="1.0").run()
    assert harness.failed == []
    assert len(harness.installed) == 1
    assert "replace" in harness.rec.calls


def test_target_resolved_by_bundle_id_is_guarded(harness):
    # La ligne pointe vers une app de même bundle id mais de nom différent :
    # c'est elle qui serait remplacée, donc c'est elle qui est comparée.
    old = installed_app(harness, name="Foo Legacy.app", short="5.0")
    harness.row["path"] = str(old)
    staged_with(harness, short="2.0").run()
    assert_refused(harness, old, "(5.0)", "(2.0)")


def test_target_with_other_bundle_id_still_refused_by_identity(harness):
    target = installed_app(harness, short="1.0", bundle_id="com.other.app")
    staged_with(harness, short="2.0").run()
    assert len(harness.failed) == 1 and "replace" not in harness.rec.calls
    assert (target / "Contents" / "marker").read_text() == "intact"


# -- régression : les installations d'Updates ne sont pas concernées ---------

@pytest.mark.parametrize("installed_short", ["3.0", "2.0", "1.0 beta", None])
def test_updates_row_is_not_guarded(harness, installed_short):
    harness.row = {
        "name": "Foo",
        "path": str(harness.tmp / "Applications" / "Foo.app"),
        "bundle_id": BUNDLE_ID,
        "installation_id": "path:/Applications/Foo.app",
        "version": "3.0",
    }
    installed_app(harness, short=installed_short)
    staged_with(harness, short="2.0").run()
    assert harness.failed == []
    assert len(harness.installed) == 1
    assert "replace" in harness.rec.calls


def test_row_without_installation_id_is_not_guarded(harness):
    harness.row.pop("installation_id")
    installed_app(harness, short="3.0")
    staged_with(harness, short="2.0").run()
    assert harness.failed == []
    assert "replace" in harness.rec.calls
