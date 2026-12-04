"""installer : détection, zip, dmg, sélection, remplacement (sans système)."""

import bz2
import gzip
import io
import logging
import lzma
import os
import plistlib
import shutil
import stat
import subprocess
import tarfile
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core import installer
from app.core.installer import InstallCancelled, InstallError


def make_app(path: Path, bid="com.example.app", marker="v1") -> Path:
    contents = path / "Contents"
    contents.mkdir(parents=True)
    with (contents / "Info.plist").open("wb") as handle:
        plistlib.dump({"CFBundleIdentifier": bid}, handle)
    (contents / "marker.txt").write_text(marker)
    return path


def done(returncode=0, stdout=b"", stderr=b""):
    return SimpleNamespace(
        returncode=returncode, stdout=stdout, stderr=stderr
    )


class FakeRun:
    """Émule ditto, hdiutil, pgrep et xattr ; enregistre chaque appel."""

    def __init__(self, tmp_path=None):
        self.calls = []
        self.kwargs = []
        self.mounts = {}  # dmg -> dossier de montage préparé
        self.attached = []
        self.detached = []
        self.fail = {}  # programme -> résultat imposé
        self.running = False
        self.tmp = tmp_path
        self.dmg_builder = None
        self.dmg_builders = []  # un constructeur par montage successif
        self.pkg_builder = None  # remplit le dossier « expanded » d'un pkg
        self.pkg_builders = []  # un constructeur par paquet successif
        self.pkg_signature = done()  # résultat (ou exception) de --check-signature
        self.pkg_expand = None  # résultat imposé de --expand-full
        self.on_signature = None  # rappel appelé lors de --check-signature

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        self.kwargs.append(kwargs)
        assert isinstance(cmd, list) and os.path.isabs(cmd[0])
        assert kwargs.get("shell", False) is False
        assert kwargs.get("timeout")
        program = Path(cmd[0]).name
        if program in self.fail:
            return self.fail[program]
        if program == "ditto":
            return self._ditto(cmd)
        if program == "hdiutil":
            return self._hdiutil(cmd)
        if program == "pgrep":
            return done(0 if self.running else 1)
        if program == "tar":
            return self._tar(cmd, kwargs)
        if program == "pkgutil":
            return self._pkgutil(cmd)
        return done()

    def _tar(self, cmd, kwargs):
        """Délègue à /usr/bin/tar (lecture/extraction dans tmp uniquement)."""
        return subprocess.run(cmd, capture_output=True, timeout=60)

    def _pkgutil(self, cmd):
        if cmd[1] == "--check-signature":
            if self.on_signature:
                self.on_signature()
            if isinstance(self.pkg_signature, BaseException):
                raise self.pkg_signature
            return self.pkg_signature
        assert cmd[1] == "--expand-full"
        dest = Path(cmd[3])
        if dest.exists():  # comme pkgutil : la destination ne doit pas exister
            return done(1, stderr=b"Could not unarchive: File exists")
        if self.pkg_expand is not None:
            return self.pkg_expand
        dest.mkdir()
        builder = (
            self.pkg_builders.pop(0) if self.pkg_builders else self.pkg_builder
        )
        if builder:
            builder(dest)
        return done()

    def _ditto(self, cmd):
        if cmd[1:3] == ["-x", "-k"]:
            source, dest = cmd[3], cmd[4]
            with zipfile.ZipFile(source) as archive:
                archive.extractall(dest)
            return done()
        source, dest = cmd[1], cmd[2]
        shutil.copytree(source, dest, symlinks=True)
        return done()

    def _hdiutil(self, cmd):
        if cmd[1] == "attach":
            parent = Path(cmd[cmd.index("-mountrandom") + 1])
            mount = parent / (
                "dmg.ABC123" if not self.attached
                else f"dmg.ABC123.{len(self.attached)}"
            )
            mount.mkdir()
            builder = (
                self.dmg_builders.pop(0) if self.dmg_builders
                else self.dmg_builder
            )
            if builder:
                builder(mount)
            self.attached.append(mount)
            plist = plistlib.dumps(
                {"system-entities": [
                    {"dev-entry": "/dev/disk9"},
                    {"mount-point": str(mount)},
                ]}
            )
            return done(0, b"Accept license? Y\n" + plist)
        self.detached.append(cmd[1:])
        return done()


@pytest.fixture
def run():
    return FakeRun()


# -- detect_kind -----------------------------------------------------------


def test_detect_kind(tmp_path):
    archive = tmp_path / "x.bin"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("a", "b")
    dmg = tmp_path / "x.dmg"
    dmg.write_bytes(b"\x00" * 16)
    app = make_app(tmp_path / "X.app")

    assert installer.detect_kind(archive) == "zip"
    assert installer.detect_kind(dmg) == "dmg"
    assert installer.detect_kind(app) == "app"


def test_detect_kind_pkg_is_supported_now(tmp_path):
    pkg = tmp_path / "Setup.pkg"
    pkg.write_bytes(b"xar!")

    assert installer.detect_kind(pkg) == "pkg"


def test_detect_kind_unknown_and_plain_dir(tmp_path):
    other = tmp_path / "notes.txt"
    other.write_text("x")
    folder = tmp_path / "folder"
    folder.mkdir()

    for path in (other, folder, tmp_path / "missing.dmg"):
        with pytest.raises(InstallError):
            installer.detect_kind(path)


# -- validate_zip / extract_zip -------------------------------------------


def write_zip(path, entries):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return path


def test_validate_zip_accepts_normal_archive(tmp_path):
    archive = write_zip(tmp_path / "a.zip", {"App.app/Contents/x": "1"})

    assert installer.validate_zip(archive) == 1


@pytest.mark.parametrize(
    "name", ["../evil", "a/../../evil", "/etc/passwd", "C:/x", "a\\..\\b"]
)
def test_validate_zip_rejects_dangerous_paths(tmp_path, name):
    archive = write_zip(tmp_path / "a.zip", {name: "x"})

    with pytest.raises(InstallError, match="dangereux"):
        installer.validate_zip(archive)


def test_validate_zip_rejects_too_many_entries(tmp_path):
    archive = write_zip(
        tmp_path / "a.zip", {f"f{i}": "x" for i in range(5)}
    )

    with pytest.raises(InstallError, match="entrées"):
        installer.validate_zip(archive, max_entries=4)


def test_validate_zip_rejects_bomb_ratio(tmp_path):
    archive = write_zip(tmp_path / "a.zip", {"zeros": "\0" * (12 * 2**20)})

    with pytest.raises(InstallError, match="compression"):
        installer.validate_zip(archive, max_ratio=10)


def test_validate_zip_rejects_total_size(tmp_path):
    archive = write_zip(tmp_path / "a.zip", {"a": "x" * 100, "b": "y" * 100})

    with pytest.raises(InstallError, match="taille"):
        installer.validate_zip(archive, max_bytes=150)


def test_validate_zip_rejects_corrupt_file(tmp_path):
    broken = tmp_path / "a.zip"
    broken.write_bytes(b"PK\x03\x04garbage")

    with pytest.raises(InstallError, match="illisible"):
        installer.validate_zip(broken)


def test_extract_zip_uses_ditto_with_absolute_args(tmp_path, run):
    archive = write_zip(tmp_path / "a.zip", {"App.app/Contents/x": "1"})
    dest = tmp_path / "out"

    installer.extract_zip(archive, dest, run=run)

    command = run.calls[0]
    assert command[:3] == ["/usr/bin/ditto", "-x", "-k"]
    assert command[3] == str(archive) and command[4] == str(dest)
    assert (dest / "App.app/Contents/x").read_text() == "1"


def test_extract_zip_never_runs_on_invalid_archive(tmp_path, run):
    archive = write_zip(tmp_path / "a.zip", {"../x": "1"})

    with pytest.raises(InstallError):
        installer.extract_zip(archive, tmp_path / "out", run=run)

    assert run.calls == []


def test_extract_zip_reports_ditto_failure(tmp_path, run):
    archive = write_zip(tmp_path / "a.zip", {"a": "1"})
    run.fail["ditto"] = done(1, stderr=b"boom")

    with pytest.raises(InstallError, match="boom"):
        installer.extract_zip(archive, tmp_path / "out", run=run)


def test_extract_zip_timeout_is_install_error(tmp_path):
    archive = write_zip(tmp_path / "a.zip", {"a": "1"})

    def slow(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 1)

    with pytest.raises(InstallError, match="délai"):
        installer.extract_zip(archive, tmp_path / "out", run=slow)


def test_audit_rejects_escaping_symlink(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    os.symlink("/etc", root / "etc")

    with pytest.raises(InstallError, match="lien symbolique"):
        installer.audit_symlinks(root)


def test_audit_rejects_relative_escape_and_accepts_internal(tmp_path):
    root = tmp_path / "root"
    (root / "sub").mkdir(parents=True)
    os.symlink("sub", root / "ok")
    installer.audit_symlinks(root)

    os.symlink("../../outside", root / "sub" / "bad")
    with pytest.raises(InstallError):
        installer.audit_symlinks(root)


@pytest.mark.skipif(
    not os.path.exists("/usr/bin/ditto"), reason="ditto absent"
)
def test_extract_zip_with_real_ditto(tmp_path):
    archive = write_zip(tmp_path / "a.zip", {"App.app/Contents/x": "1"})

    installer.extract_zip(archive, tmp_path / "out")

    assert (tmp_path / "out/App.app/Contents/x").read_text() == "1"


# -- dmg -------------------------------------------------------------------


def test_attach_dmg_command_input_and_plist(tmp_path, run):
    dmg = tmp_path / "x.dmg"
    dmg.write_bytes(b"d")
    mnt = tmp_path / "mnt"

    mounts = installer.attach_dmg(dmg, mnt, run=run)

    command = run.calls[0]
    assert command[:2] == ["/usr/bin/hdiutil", "attach"]
    for flag in ("-nobrowse", "-readonly", "-mountrandom"):
        assert flag in command
    assert command[-1] == str(dmg)
    assert run.kwargs[0]["input"] == b"Y\n"
    assert mounts == [mnt / "dmg.ABC123"]


def test_attach_dmg_without_mount_point(tmp_path):
    def run(cmd, **kwargs):
        return done(0, plistlib.dumps({"system-entities": []}))

    with pytest.raises(InstallError, match="point de montage"):
        installer.attach_dmg(tmp_path / "x.dmg", tmp_path / "m", run=run)


def test_attach_dmg_failure(tmp_path, run):
    run.fail["hdiutil"] = done(1, stderr=b"corrupt")

    with pytest.raises(InstallError, match="corrupt"):
        installer.attach_dmg(tmp_path / "x.dmg", tmp_path / "m", run=run)


def test_detach_falls_back_to_force(tmp_path):
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        return done(1 if "-force" not in cmd else 0)

    assert installer.detach_dmg(tmp_path / "mp", run=run) is True
    assert calls[0][1] == "detach" and "-force" not in calls[0]
    assert "-force" in calls[1]


def test_detach_never_raises(tmp_path):
    def run(cmd, **kwargs):
        raise OSError("gone")

    assert installer.detach_dmg(tmp_path / "mp", run=run) is False


# -- find_app_bundle -------------------------------------------------------


def test_find_single_app(tmp_path):
    app = make_app(tmp_path / "Dir" / "Foo.app")

    assert installer.find_app_bundle(
        tmp_path, {"name": "Foo", "bundle_id": "com.example.app"}
    ) == app


def test_find_chooses_by_name_among_several(tmp_path):
    make_app(tmp_path / "Uninstall Foo.app", bid="com.example.un")
    wanted = make_app(tmp_path / "Foo.app")
    row = {"name": "foo", "display_name": "Foo"}

    assert installer.find_app_bundle(tmp_path, row) == wanted


def test_find_refuses_ambiguous(tmp_path):
    make_app(tmp_path / "A.app", bid="a")
    make_app(tmp_path / "B.app", bid="b")

    with pytest.raises(InstallError, match="Plusieurs"):
        installer.find_app_bundle(tmp_path, {"name": "Other"})


def test_find_uses_bundle_id_to_disambiguate(tmp_path):
    make_app(tmp_path / "A.app", bid="a")
    right = make_app(tmp_path / "B.app", bid="b")

    assert installer.find_app_bundle(
        tmp_path, {"name": "Zzz", "bundle_id": "b"}
    ) == right


def test_find_rejects_bundle_id_mismatch(tmp_path):
    make_app(tmp_path / "Foo.app", bid="com.other")

    with pytest.raises(InstallError, match="ne correspond pas"):
        installer.find_app_bundle(
            tmp_path, {"name": "Foo", "bundle_id": "com.example.app"}
        )


def test_find_none_no_longer_says_pkg_is_unsupported(tmp_path):
    (tmp_path / "Setup.pkg").write_bytes(b"x")

    with pytest.raises(InstallError) as caught:
        installer.find_app_bundle(tmp_path, {"name": "Foo"})

    assert ".app" in caught.value.message
    assert "pkg" not in caught.value.message
    assert "pas pris en charge" not in caught.value.message


def test_find_ignores_symlinked_and_hidden_bundles(tmp_path):
    real = make_app(tmp_path / "elsewhere" / "Real.app")
    root = tmp_path / "root"
    root.mkdir()
    os.symlink(real, root / "Link.app")
    make_app(root / "__MACOSX" / "Meta.app")

    with pytest.raises(InstallError, match="Aucune application"):
        installer.find_app_bundle(root, {"name": "Real"})


# -- extract_payload -------------------------------------------------------


def test_extract_payload_from_zip(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    source = make_app(tmp_path / "src" / "Foo.app")
    with zipfile.ZipFile(content / "Foo.zip", "w") as z:
        for path in source.rglob("*"):
            z.write(path, Path("Foo.app") / path.relative_to(source))

    app = installer.extract_payload(
        content, {"name": "Foo", "bundle_id": "com.example.app"},
        tmp_path / "stage", tmp_path / "mnt", run=run,
    )

    assert app.name == "Foo.app" and (app / "Contents/Info.plist").exists()
    assert str(tmp_path / "stage") in str(app)


def test_extract_payload_from_dmg_detaches_on_success(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    (content / "Foo.dmg").write_bytes(b"dmgdata")
    run.dmg_builder = lambda mount: make_app(mount / "Foo.app")

    app = installer.extract_payload(
        content, {"name": "Foo", "bundle_id": "com.example.app"},
        tmp_path / "stage", tmp_path / "mnt", run=run,
    )

    assert app.parent == tmp_path / "stage" / "dmg"
    assert (app / "Contents/marker.txt").read_text() == "v1"
    assert len(run.detached) == 1


def test_extract_payload_detaches_even_when_no_app(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    (content / "Foo.dmg").write_bytes(b"dmgdata")
    run.dmg_builder = lambda mount: (mount / "readme.txt").write_text("x")

    with pytest.raises(InstallError, match="Aucune application"):
        installer.extract_payload(
            content, {"name": "Foo"}, tmp_path / "stage", tmp_path / "mnt",
            run=run,
        )

    assert len(run.detached) == 1


def test_extract_payload_from_plain_app_directory(tmp_path, run):
    content = tmp_path / "content"
    make_app(content / "Foo Folder" / "Foo.app")

    app = installer.extract_payload(
        content, {"name": "Foo", "bundle_id": "com.example.app"},
        tmp_path / "stage", tmp_path / "mnt", run=run,
    )

    assert app.parent == tmp_path / "stage" / "app"


def test_extract_payload_rejects_wrong_bundle_id(tmp_path, run):
    content = tmp_path / "content"
    make_app(content / "Foo.app", bid="com.evil")

    with pytest.raises(InstallError, match="ne correspond pas"):
        installer.extract_payload(
            content, {"name": "Foo", "bundle_id": "com.example.app"},
            tmp_path / "stage", tmp_path / "mnt", run=run,
        )


def test_extract_payload_pkg_only_without_app_is_a_clear_error(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    (content / "Setup.pkg").write_bytes(b"xar!")

    with pytest.raises(InstallError) as caught:
        installer.extract_payload(
            content, {"name": "Foo"}, tmp_path / "s", tmp_path / "m", run=run
        )

    assert caught.value.message == installer.PKG_NO_APP_MESSAGE
    assert "n'installe pas d'application" in caught.value.message


def test_extract_payload_empty(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()

    with pytest.raises(InstallError, match="Aucune application"):
        installer.extract_payload(
            content, {"name": "Foo"}, tmp_path / "s", tmp_path / "m", run=run
        )


# -- resolve_target / is_app_running --------------------------------------


def test_resolve_target_keeps_installed_path_for_same_bundle(tmp_path):
    installed = make_app(tmp_path / "custom" / "Foo.app", bid="b")
    staged = make_app(tmp_path / "stage" / "Foo 2.app", bid="b")
    row = {"path": str(installed), "bundle_id": "b"}

    assert installer.resolve_target(
        staged, row, tmp_path / "Applications"
    ) == installed


def test_resolve_target_defaults_to_applications_dir(tmp_path):
    installed = make_app(tmp_path / "custom" / "Foo.app", bid="old")
    staged = make_app(tmp_path / "stage" / "Foo.app", bid="new")
    apps_dir = tmp_path / "Applications"

    assert installer.resolve_target(
        staged, {"path": str(installed), "bundle_id": "old"}, apps_dir
    ) == apps_dir / "Foo.app"
    assert installer.resolve_target(staged, {}, apps_dir) == (
        apps_dir / "Foo.app"
    )


def test_is_app_running_escapes_pattern_and_uses_list(tmp_path):
    seen = []

    def run(cmd, **kwargs):
        seen.append(cmd)
        return done(0)

    weird = tmp_path / "My (App).app"

    assert installer.is_app_running(weird, run=run) is True
    command = seen[0]
    assert command[:2] == ["/usr/bin/pgrep", "-f"]
    assert "\\(App\\)" in command[2] and command[2].startswith("^")
    assert installer.is_app_running(
        weird, run=lambda c, **k: done(1)
    ) is False


# -- replace_app -----------------------------------------------------------


def residues(directory: Path):
    return [p.name for p in directory.iterdir() if ".mtu-" in p.name]


@pytest.fixture
def apps_dir(tmp_path):
    folder = tmp_path / "Applications"
    folder.mkdir()
    return folder


def test_replace_swaps_and_cleans_up(tmp_path, apps_dir, run):
    old = make_app(apps_dir / "Foo.app", marker="old")
    staged = make_app(tmp_path / "stage" / "Foo.app", marker="new")
    events = []

    warnings = installer.replace_app(
        staged, old, run=run, critical=events.append
    )

    assert (old / "Contents/marker.txt").read_text() == "new"
    assert residues(apps_dir) == []
    assert warnings == []
    assert events == [True, False]
    ditto = next(c for c in run.calls if c[0] == "/usr/bin/ditto")
    assert Path(ditto[2]).parent == apps_dir
    assert Path(ditto[2]).name.startswith(".Foo.app.mtu-new-")


def test_replace_fresh_install(tmp_path, apps_dir, run):
    staged = make_app(tmp_path / "stage" / "Foo.app", marker="new")

    installer.replace_app(staged, apps_dir / "Foo.app", run=run)

    assert (apps_dir / "Foo.app/Contents/marker.txt").read_text() == "new"
    assert residues(apps_dir) == []


def test_replace_warns_when_app_is_running(tmp_path, apps_dir, run):
    old = make_app(apps_dir / "Foo.app")
    staged = make_app(tmp_path / "stage" / "Foo.app", marker="new")
    run.running = True

    warnings = installer.replace_app(staged, old, run=run)

    assert any("ouverte" in w for w in warnings)
    assert (old / "Contents/marker.txt").read_text() == "new"


def test_replace_restores_old_app_when_second_rename_fails(
    tmp_path, apps_dir, run
):
    old = make_app(apps_dir / "Foo.app", marker="old")
    staged = make_app(tmp_path / "stage" / "Foo.app", marker="new")
    state = {"n": 0}

    def flaky_rename(src, dst):
        state["n"] += 1
        if state["n"] == 2:
            raise OSError(5, "Input/output error")
        os.rename(src, dst)

    events = []
    with pytest.raises(InstallError, match="Remplacement impossible"):
        installer.replace_app(
            staged, old, run=run, rename=flaky_rename,
            critical=events.append,
        )

    assert (old / "Contents/marker.txt").read_text() == "old"
    assert residues(apps_dir) == []
    assert events == [True, False]


def test_replace_ditto_failure_keeps_old_app(tmp_path, apps_dir, run):
    old = make_app(apps_dir / "Foo.app", marker="old")
    staged = make_app(tmp_path / "stage" / "Foo.app", marker="new")
    run.fail["ditto"] = done(1, stderr=b"No space left")

    with pytest.raises(InstallError, match="No space"):
        installer.replace_app(staged, old, run=run)

    assert (old / "Contents/marker.txt").read_text() == "old"
    assert residues(apps_dir) == []


def test_replace_permission_error_is_french_and_restores(
    tmp_path, apps_dir, run
):
    old = make_app(apps_dir / "Foo.app", marker="old")
    staged = make_app(tmp_path / "stage" / "Foo.app", marker="new")
    state = {"n": 0}

    def denied(src, dst):
        state["n"] += 1
        if state["n"] == 2:
            raise PermissionError(13, "Permission denied")
        os.rename(src, dst)

    with pytest.raises(InstallError, match="Droits insuffisants"):
        installer.replace_app(staged, old, run=run, rename=denied)

    assert (old / "Contents/marker.txt").read_text() == "old"
    assert residues(apps_dir) == []
    assert not any("sudo" in c[0] for c in run.calls)


def test_replace_ditto_permission_denied_message(tmp_path, apps_dir, run):
    staged = make_app(tmp_path / "stage" / "Foo.app")
    run.fail["ditto"] = done(1, stderr=b"ditto: Permission denied")

    with pytest.raises(InstallError, match="Droits insuffisants"):
        installer.replace_app(staged, apps_dir / "Foo.app", run=run)


def test_replace_unwritable_parent(tmp_path, run, monkeypatch):
    staged = make_app(tmp_path / "stage" / "Foo.app")
    monkeypatch.setattr(installer.os, "access", lambda p, m: False)

    with pytest.raises(InstallError, match="Droits insuffisants"):
        installer.replace_app(staged, tmp_path / "Foo.app", run=run)

    assert run.calls == []


def test_replace_removes_read_only_backup(tmp_path, apps_dir, run):
    old = make_app(apps_dir / "Foo.app", marker="old")
    locked = old / "Contents" / "Locked"
    locked.mkdir()
    (locked / "f").write_text("x")
    locked.chmod(0o555)
    staged = make_app(tmp_path / "stage" / "Foo.app", marker="new")

    try:
        installer.replace_app(staged, old, run=run)
    finally:
        for path in apps_dir.rglob("Locked"):
            path.chmod(stat.S_IRWXU)

    assert residues(apps_dir) == []


# -- remove_quarantine -----------------------------------------------------


def QUARANTINE_CMD(app):
    return [
        "/usr/bin/find", str(app), "-xattrname", "com.apple.quarantine",
        "-exec", "/usr/bin/xattr", "-s", "-d", "com.apple.quarantine",
        "{}", "+",
    ]


def test_remove_quarantine_command(tmp_path, run):
    app = tmp_path / "Foo.app"

    warnings = installer.remove_quarantine(app, run=run)

    assert run.calls[0] == QUARANTINE_CMD(app)
    assert warnings == []
    # diagnostic seul : strict, sans --deep (réparation = re-vérification)
    assert run.calls[1] == [
        "/usr/bin/codesign", "--verify", "--strict", str(app)
    ]


def test_remove_quarantine_is_non_fatal(tmp_path, run):
    run.fail["find"] = done(1, stderr=b"denied")

    warnings = installer.remove_quarantine(tmp_path / "Foo.app", run=run)

    assert warnings and "denied" in warnings[0]


def test_remove_quarantine_survives_missing_tools(tmp_path):
    def run(cmd, **kwargs):
        raise OSError("no such tool")

    warnings = installer.remove_quarantine(tmp_path / "Foo.app", run=run)

    assert len(warnings) == 1


def test_read_app_public_wrapper(tmp_path):
    from app.core.app_scanner import read_app

    app = make_app(tmp_path / "Foo.app", bid="com.example.app")

    row = read_app(app)

    assert row["bundle_id"] == "com.example.app"
    assert row["path"] == str(app)
    assert row["installation_id"] == f"path:{app}"


# -- audit des liens : relativement au bundle ---------------------------------


def zip_run_with_symlink(link_target):
    """ditto factice : produit Foo.app avec un lien Contents/x."""

    def run(cmd, **kwargs):
        assert cmd[1:3] == ["-x", "-k"], cmd
        dest = Path(cmd[4])
        app = make_app(dest / "Foo.app", bid="com.example.app")
        (dest / "other").mkdir()
        os.symlink(link_target, app / "Contents" / "x")
        return done()

    return run


def zip_content(tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    write_zip(content / "Foo.zip", {"Foo.app/Contents/Info.plist": "x"})
    return content


def test_zip_symlink_leaving_the_bundle_is_refused(tmp_path):
    # Reste dans stage/zip mais sort du bundle : « Foo.app/Contents/../../other »
    row = {"name": "Foo", "bundle_id": "com.example.app"}

    with pytest.raises(InstallError, match="lien symbolique"):
        installer.extract_payload(
            zip_content(tmp_path), row, tmp_path / "stage", tmp_path / "mnt",
            run=zip_run_with_symlink("../../other"),
        )


def test_zip_symlink_inside_the_bundle_is_accepted(tmp_path):
    row = {"name": "Foo", "bundle_id": "com.example.app"}

    app = installer.extract_payload(
        zip_content(tmp_path), row, tmp_path / "stage", tmp_path / "mnt",
        run=zip_run_with_symlink("../Info.plist"),
    )

    assert app.name == "Foo.app"
    assert os.path.islink(app / "Contents" / "x")


# -- _rmtree : pas de chmod à travers un lien ---------------------------------


def test_rmtree_never_chmods_through_symlinks(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    outside.chmod(0o400)
    tree = tmp_path / "tree"
    locked = tree / "locked"
    locked.mkdir(parents=True)
    os.symlink(outside, locked / "link")
    locked.chmod(0o555)

    try:
        installer._rmtree(tree)
    finally:
        if locked.exists():
            locked.chmod(0o700)

    assert not tree.exists()
    assert outside.exists()
    assert stat.S_IMODE(outside.stat().st_mode) == 0o400


def test_chmod_no_follow_skips_links_and_fixes_real_paths(tmp_path):
    target = tmp_path / "t"
    target.write_text("x")
    target.chmod(0o400)
    link = tmp_path / "l"
    link.symlink_to(target)
    folder = tmp_path / "d"
    folder.mkdir()
    folder.chmod(0o500)

    installer.chmod_no_follow(link)
    installer.chmod_no_follow(folder)

    assert stat.S_IMODE(target.stat().st_mode) == 0o400
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700


# -- identité de la cible de repli --------------------------------------------


def test_resolve_target_refuses_to_overwrite_other_app_without_bundle_id(
    tmp_path,
):
    apps_dir = tmp_path / "Applications"
    other = make_app(apps_dir / "Foo.app", bid="com.other.app")
    staged = make_app(tmp_path / "stage" / "Foo.app", bid="com.example.app")

    for row in ({}, {"bundle_id": None}, {"bundle_id": ""}):
        with pytest.raises(InstallError, match="identité"):
            installer.resolve_target(staged, row, apps_dir)

    assert (other / "Contents" / "marker.txt").read_text() == "v1"


def test_resolve_target_refuses_when_identity_is_unknown(tmp_path):
    apps_dir = tmp_path / "Applications"
    (apps_dir / "Foo.app" / "Contents").mkdir(parents=True)  # sans Info.plist
    staged = make_app(tmp_path / "stage" / "Foo.app", bid="com.example.app")

    with pytest.raises(InstallError, match="identité"):
        installer.resolve_target(staged, {}, apps_dir)


def test_resolve_target_fallback_allowed_when_free_or_same_identity(tmp_path):
    apps_dir = tmp_path / "Applications"
    staged = make_app(tmp_path / "stage" / "Foo.app", bid="com.example.app")

    assert installer.resolve_target(staged, {}, apps_dir) == (
        apps_dir / "Foo.app"
    )

    make_app(apps_dir / "Foo.app", bid="com.example.app")
    assert installer.resolve_target(staged, {}, apps_dir) == (
        apps_dir / "Foo.app"
    )


# -- restauration impossible --------------------------------------------------


def test_replace_restore_failure_mentions_backup_path(tmp_path, apps_dir, run):
    old = make_app(apps_dir / "Foo.app", marker="old")
    staged = make_app(tmp_path / "stage" / "Foo.app", marker="new")
    state = {"n": 0}

    def broken(src, dst):
        state["n"] += 1
        if state["n"] == 1:
            return os.rename(src, dst)  # target -> .mtu-old
        raise OSError(5, "Input/output error")  # nouvelle app, puis restauration

    with pytest.raises(InstallError) as caught:
        installer.replace_app(staged, old, run=run, rename=broken)

    backup = next(p for p in apps_dir.iterdir() if ".mtu-old-" in p.name)
    assert str(backup) in caught.value.message
    assert "restauration" in caught.value.message
    assert (backup / "Contents" / "marker.txt").read_text() == "old"


# -- attach_dmg : démontage au mieux ------------------------------------------


def test_attach_dmg_detaches_device_when_no_mount_point(tmp_path):
    calls = []

    def run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[1] == "attach":
            return done(0, plistlib.dumps(
                {"system-entities": [{"dev-entry": "/dev/disk9"}]}
            ))
        return done()

    with pytest.raises(InstallError, match="point de montage"):
        installer.attach_dmg(tmp_path / "x.dmg", tmp_path / "m", run=run)

    assert calls[-1][:2] == ["/usr/bin/hdiutil", "detach"]
    assert calls[-1][-1] == "/dev/disk9"


def test_attach_dmg_timeout_detaches_stray_mounts(tmp_path, monkeypatch):
    mount_parent = tmp_path / "m"
    stray = mount_parent / "dmg.STRAY"
    stray.mkdir(parents=True)
    monkeypatch.setattr(
        installer.os.path, "ismount", lambda p: str(p) == str(stray)
    )
    calls = []

    def run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[1] == "attach":
            raise subprocess.TimeoutExpired(cmd, 1)
        return done()

    with pytest.raises(InstallError, match="délai"):
        installer.attach_dmg(tmp_path / "x.dmg", mount_parent, run=run)

    assert calls[-1][:2] == ["/usr/bin/hdiutil", "detach"]
    assert calls[-1][-1] == str(stray)


# -- commandes externes annulables --------------------------------------------


def test_run_cancellable_terminates_the_process(tmp_path):
    flag = threading.Event()
    threading.Timer(0.4, flag.set).start()
    started = time.monotonic()

    with pytest.raises(InstallCancelled):
        installer._run(
            subprocess.run, ["/bin/sleep", "30"], stage="extract",
            timeout=60, is_cancelled=flag.is_set,
        )

    assert time.monotonic() - started < 5


def test_run_cancellable_returns_output_and_forwards_input():
    result = installer._run(
        subprocess.run, ["/bin/cat"], stage="extract", timeout=10,
        input=b"Y\n", is_cancelled=lambda: False,
    )

    assert result.returncode == 0 and result.stdout == b"Y\n"


def test_run_cancellable_reports_failure_and_timeout():
    with pytest.raises(InstallError, match="code 3"):
        installer._run(
            subprocess.run, ["/bin/sh", "-c", "exit 3"], stage="extract",
            timeout=10, is_cancelled=lambda: False,
        )
    with pytest.raises(InstallError, match="délai"):
        installer._run(
            subprocess.run, ["/bin/sleep", "30"], stage="extract",
            timeout=0.5, is_cancelled=lambda: False,
        )


def test_injected_run_is_not_called_once_cancelled(tmp_path, run):
    archive = write_zip(tmp_path / "a.zip", {"App.app/Contents/x": "1"})

    with pytest.raises(InstallCancelled):
        installer.extract_zip(
            archive, tmp_path / "out", run=run, is_cancelled=lambda: True
        )

    assert run.calls == []


def test_extract_payload_threads_cancel_to_copy(tmp_path, run):
    content = tmp_path / "content"
    make_app(content / "Foo.app", bid="com.example.app")

    with pytest.raises(InstallCancelled):
        installer.extract_payload(
            content, {"name": "Foo", "bundle_id": "com.example.app"},
            tmp_path / "stage", tmp_path / "mnt", run=run,
            is_cancelled=lambda: True,
        )

    assert run.calls == []


# -- archives imbriquées (re-décompressage) -----------------------------------

ROW = {"name": "Foo", "bundle_id": "com.example.app"}


def zip_of_app(path: Path, app_name="Foo.app") -> Path:
    """Zip contenant un vrai bundle Foo.app."""
    source = make_app(path.parent / f"_src_{path.stem}" / app_name)
    with zipfile.ZipFile(path, "w") as archive:
        for item in source.rglob("*"):
            archive.write(item, Path(app_name) / item.relative_to(source))
    return path


def wrap_in_zip(path: Path, inner: Path) -> Path:
    """Zip contenant `inner` (zip ou dmg) tel quel."""
    with zipfile.ZipFile(path, "w") as archive:
        archive.write(inner, inner.name)
    return path


def events_of(sink):
    return lambda key, fraction: sink.append((key, fraction))


def test_nested_zip_in_zip_is_reextracted(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    inner = zip_of_app(tmp_path / "Inner.zip")
    wrap_in_zip(content / "Outer.zip", inner)
    events = []

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
        on_progress=events_of(events),
    )

    assert app == tmp_path / "stage" / "zip" / "nested1" / "Foo.app"
    assert (app / "Contents" / "marker.txt").read_text() == "v1"
    keys = [k for k, _ in events]
    assert keys[0] == "extract" and "reextract" in keys
    assert keys.index("reextract") > keys.index("extract")
    assert events[-1] == ("reextract", 1.0)
    assert ("extract", 1.0) in events
    fractions = [f for k, f in events if k == "reextract"]
    assert fractions == sorted(fractions)
    ditto_extracts = [c for c in run.calls if c[1:3] == ["-x", "-k"]]
    assert len(ditto_extracts) == 2


def test_nested_zip_in_dmg_keeps_image_mounted_until_extracted(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    (content / "Foo.dmg").write_bytes(b"dmgdata")
    inner = zip_of_app(tmp_path / "Inner.zip")
    run.dmg_builder = lambda mount: shutil.copy(inner, mount / "Inner.zip")
    events = []

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
        on_progress=events_of(events),
    )

    assert app == tmp_path / "stage" / "dmg" / "nested1" / "Foo.app"
    assert len(run.attached) == 1 and len(run.detached) == 1
    programs = [(Path(c[0]).name, c[1]) for c in run.calls]
    assert programs.index(("ditto", "-x")) > programs.index(("hdiutil", "attach"))
    assert programs.index(("hdiutil", "detach")) > programs.index(("ditto", "-x"))
    assert [k for k, _ in events].count("reextract") >= 1


def test_nested_dmg_in_zip_is_mounted_and_detached(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    inner = tmp_path / "Inner.dmg"
    inner.write_bytes(b"dmgdata")
    wrap_in_zip(content / "Outer.zip", inner)
    run.dmg_builder = lambda mount: make_app(mount / "Foo.app")

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
    )

    assert app == tmp_path / "stage" / "zip" / "nested1" / "Foo.app"
    assert len(run.attached) == 1 and len(run.detached) == 1


def test_nested_dmg_in_dmg_detaches_inner_before_outer(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    (content / "Outer.dmg").write_bytes(b"dmgdata")
    run.dmg_builders = [
        lambda mount: (mount / "Inner.dmg").write_bytes(b"dmgdata"),
        lambda mount: make_app(mount / "Foo.app"),
    ]

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
    )

    assert app == tmp_path / "stage" / "dmg" / "nested1" / "Foo.app"
    assert [Path(m).name for m in run.attached] == [
        "dmg.ABC123", "dmg.ABC123.1"
    ]
    assert [d[-1] for d in run.detached] == [
        str(run.attached[1]), str(run.attached[0])
    ]


def test_three_nested_levels_are_accepted(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    level = zip_of_app(tmp_path / "L2.zip")
    level = wrap_in_zip(tmp_path / "L1.zip", level)
    wrap_in_zip(content / "L0.zip", level)

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
    )

    assert app == tmp_path / "stage" / "zip" / "nested2" / "Foo.app"


def test_nested_depth_limit_is_an_error(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    assert installer.MAX_NESTED == 2
    level = zip_of_app(tmp_path / "L3.zip")
    for name in ("L2", "L1"):
        level = wrap_in_zip(tmp_path / f"{name}.zip", level)
    level = wrap_in_zip(tmp_path / "L0b.zip", level)
    wrap_in_zip(content / "L0.zip", level)  # 4 archives : 3 niveaux imbriqués

    with pytest.raises(InstallError, match="imbriquées trop profondes"):
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
        )

    assert not (tmp_path / "stage" / "zip" / "nested3").exists()


def test_nested_depth_limit_detaches_images(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    (content / "Foo.dmg").write_bytes(b"dmgdata")
    # chaque image contient une autre image : jamais d'app
    run.dmg_builder = lambda mount: (mount / "In.dmg").write_bytes(b"dmgdata")

    with pytest.raises(InstallError, match="imbriquées trop profondes"):
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
        )

    assert len(run.attached) == 3 and len(run.detached) == 3


def test_no_nested_archive_reports_only_extract(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    zip_of_app(content / "Foo.zip")
    events = []

    installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
        on_progress=events_of(events),
    )

    assert {k for k, _ in events} == {"extract"}
    assert events[0] == ("extract", 0.0) and events[-1] == ("extract", 1.0)


def test_extract_progress_for_dmg_and_plain_app(tmp_path, run):
    content = tmp_path / "content"
    make_app(content / "Foo.app")
    events = []

    installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
        on_progress=events_of(events),
    )

    assert events == [("extract", 0.0), ("extract", 1.0)]


def test_on_progress_failure_never_breaks_extraction(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    zip_of_app(content / "Foo.zip")

    def boom(key, fraction):
        raise RuntimeError("ui cassée")

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
        on_progress=boom,
    )

    assert app.name == "Foo.app"


def test_extract_payload_positional_signature_is_unchanged(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    zip_of_app(content / "Foo.zip")

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
        stage="extract", is_cancelled=lambda: False,
    )

    assert app.name == "Foo.app"


def test_nested_zip_still_rejects_dangerous_paths(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    bad = write_zip(tmp_path / "Bad.zip", {"../evil": "x"})
    wrap_in_zip(content / "Outer.zip", bad)

    with pytest.raises(InstallError, match="chemin dangereux"):
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
        )

    assert not (tmp_path / "stage" / "evil").exists()
    assert not (tmp_path / "evil").exists()


def test_nested_zip_symlink_leaving_the_bundle_is_refused(tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    write_zip(tmp_path / "Inner.zip", {"Foo.app/Contents/Info.plist": "x"})
    wrap_in_zip(content / "Outer.zip", tmp_path / "Inner.zip")
    extractions = []

    def run(cmd, **kwargs):
        assert cmd[1:3] == ["-x", "-k"], cmd
        dest = Path(cmd[4])
        extractions.append(dest)
        if len(extractions) == 1:  # niveau 0 : l'archive intérieure
            with zipfile.ZipFile(cmd[3]) as archive:
                archive.extractall(dest)
        else:  # niveau imbriqué : bundle avec lien sortant
            app = make_app(dest / "Foo.app", bid="com.example.app")
            (dest / "other").mkdir()
            os.symlink("../../other", app / "Contents" / "x")
        return done()

    with pytest.raises(InstallError, match="lien symbolique"):
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
        )

    assert extractions[1] == tmp_path / "stage" / "zip" / "nested1"


def test_nested_zip_symlink_inside_the_bundle_is_accepted(tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    write_zip(tmp_path / "Inner.zip", {"x": "x"})
    wrap_in_zip(content / "Outer.zip", tmp_path / "Inner.zip")
    count = []

    def run(cmd, **kwargs):
        dest = Path(cmd[4])
        count.append(dest)
        if len(count) == 1:
            with zipfile.ZipFile(cmd[3]) as archive:
                archive.extractall(dest)
        else:
            app = make_app(dest / "Foo.app", bid="com.example.app")
            os.symlink("../Info.plist", app / "Contents" / "x")
        return done()

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
    )

    assert os.path.islink(app / "Contents" / "x")


def test_nested_extraction_refuses_unrelated_bundle_id(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    source = make_app(tmp_path / "_s" / "Foo.app", bid="com.evil")
    inner = tmp_path / "Inner.zip"
    with zipfile.ZipFile(inner, "w") as archive:
        for item in source.rglob("*"):
            archive.write(item, Path("Foo.app") / item.relative_to(source))
    wrap_in_zip(content / "Outer.zip", inner)

    with pytest.raises(InstallError, match="ne correspond pas"):
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
        )


def test_nested_cancel_is_threaded_and_image_detached(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    (content / "Foo.dmg").write_bytes(b"dmgdata")
    inner = zip_of_app(tmp_path / "Inner.zip")
    run.dmg_builder = lambda mount: shutil.copy(inner, mount / "Inner.zip")
    state = {"cancel": False}
    original_call = run.__call__

    def cancelling_run(cmd, **kwargs):
        result = original_call(cmd, **kwargs)
        if Path(cmd[0]).name == "hdiutil" and cmd[1] == "attach":
            state["cancel"] = True  # annulation juste après le montage
        return result

    with pytest.raises(InstallCancelled):
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt",
            run=cancelling_run, is_cancelled=lambda: state["cancel"],
        )

    assert len(run.detached) == 1
    assert not any(c[1:3] == ["-x", "-k"] for c in run.calls)


def test_nested_with_real_ditto(tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    inner = zip_of_app(tmp_path / "Inner.zip")
    wrap_in_zip(content / "Outer.zip", inner)

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt",
    )

    assert app.name == "Foo.app" and (app / "Contents/Info.plist").exists()
    assert app.parent == tmp_path / "stage" / "zip" / "nested1"


# -- repair_app --------------------------------------------------------------

ALLOWED_REPAIR_PROGRAMS = {
    "xattr", "codesign", "find", "osascript", "sh",
}


class RepairRun:
    """Émule xattr, codesign, find, osascript ; l'état de signature évolue."""

    def __init__(self, signed=True):
        self.calls = []
        self.signed = signed
        self.quarantined = False
        self.xattr_drs = done()
        self.xattr_cr = done()
        self.sign_results = []  # résultats successifs des `codesign --force`
        self.osascript = None  # callable(cmd) -> résultat, sinon succès
        self.verify_after_sign = True
        self.find_output = b""

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        assert isinstance(cmd, list) and os.path.isabs(cmd[0])
        assert kwargs.get("shell", False) is False
        assert kwargs.get("timeout")
        program = Path(cmd[0]).name
        assert program in ALLOWED_REPAIR_PROGRAMS, cmd
        if program == "xattr":
            return self.xattr_cr(cmd) if callable(self.xattr_cr) else self.xattr_cr
        if program == "find":
            if "-exec" in cmd:  # retrait de la quarantaine sans droits
                if callable(self.xattr_drs):
                    return self.xattr_drs(cmd)
                return self.xattr_drs
            return done(0, self.find_output)
        if program == "osascript":
            if self.osascript:
                return self.osascript(cmd)
            self.signed = True
            return done()
        if program == "codesign" and "--force" in cmd:
            result = self.sign_results.pop(0) if self.sign_results else done()
            if result.returncode == 0:
                self.signed = self.verify_after_sign
            return result
        if program == "codesign":  # --verify
            if self.signed:
                return done()
            return done(1, stderr=b"code object is not signed at all")
        return done()

    def programs(self):
        return [(Path(c[0]).name, c[1]) for c in self.calls]

    def named(self, program):
        return [c for c in self.calls if Path(c[0]).name == program]

    def forced(self):
        return [c for c in self.calls if "--force" in c]


@pytest.fixture
def app(tmp_path):
    return make_app(tmp_path / "Foo App.app")


@pytest.fixture
def privileges(monkeypatch):
    """Maîtrise propriétaire / droits d'écriture vus par repair_app."""
    state = {"owned": True, "writable": True}
    monkeypatch.setattr(
        installer, "_owned_by_current_user", lambda p: state["owned"]
    )
    monkeypatch.setattr(installer, "_is_writable", lambda p: state["writable"])
    return state


EPERM = done(1, stderr=b"xattr: [Errno 1] Operation not permitted: 'x'")
EACCES = done(1, stderr=b"xattr: [Errno 13] Permission denied: 'x'")


def test_repair_valid_signature_only_removes_quarantine(app):
    run = RepairRun(signed=True)

    warnings = installer.repair_app(app, run=run)

    assert warnings == []
    assert run.calls[0] == QUARANTINE_CMD(app)
    assert run.forced() == []
    assert run.named("osascript") == []
    assert ("xattr", "-csr") not in run.programs()
    # la réparation ne refait pas le diagnostic `codesign --verify` annexe
    assert all("--ignore-resources" in c for c in run.named("codesign"))


def test_repair_invalid_signature_cleans_then_signs_ad_hoc(app):
    run = RepairRun(signed=False)

    warnings = installer.repair_app(app, run=run)

    assert warnings == []
    path = str(app)
    sequence = list(run.calls)
    assert ["/usr/bin/xattr", "-csr", path] in sequence
    assert run.forced() == [[
        "/usr/bin/codesign", "--force", "--deep", "--sign", "-",
        "--preserve-metadata=entitlements,requirements,flags,runtime", path,
    ]]
    cleaned = run.calls.index(["/usr/bin/xattr", "-csr", path])
    signed = run.calls.index(run.forced()[0])
    assert cleaned < signed
    # vérification stricte, sans --deep, après la signature
    assert run.calls[-1] == ["/usr/bin/codesign", "--verify", "--strict", path]
    assert "--deep" not in run.calls[-1]
    assert run.named("osascript") == []


def test_repair_signature_precheck_is_strict_and_not_deep(app):
    run = RepairRun(signed=True)

    installer.repair_app(app, run=run)

    checks = [c for c in run.named("codesign") if "--deep" not in c]
    assert checks == [[
        "/usr/bin/codesign", "--verify", "--strict", "--ignore-resources",
        str(app),
    ]]


def test_repair_codesign_falls_back_without_preserve_metadata(app):
    run = RepairRun(signed=False)
    run.sign_results = [done(1, stderr=b"invalid entitlements"), done()]

    warnings = installer.repair_app(app, run=run)

    # repli sans --preserve-metadata : signalé (entitlements perdus)
    assert warnings == ["Signature refaite sans entitlements d'origine."]
    first, second = run.forced()
    assert any(a.startswith("--preserve-metadata") for a in first)
    assert second == [
        "/usr/bin/codesign", "--force", "--deep", "--sign", "-", str(app)
    ]


def test_repair_signing_failure_is_a_warning_without_admin(app):
    run = RepairRun(signed=False)
    run.sign_results = [
        done(1, stderr=b"boom 1"), done(1, stderr=b"a problem\nmore"),
    ]

    warnings = installer.repair_app(app, run=run)

    assert len(warnings) == 1
    assert warnings[0].startswith(installer.PARTIAL_PREFIX)
    assert "Signature échouée" in warnings[0] and "a problem" in warnings[0]
    assert run.named("osascript") == []


def test_repair_unsealed_root_does_not_retry(app):
    run = RepairRun(signed=False)
    run.sign_results = [done(1, stderr=(
        b"unsealed contents present in the bundle root"
    ))]

    warnings = installer.repair_app(app, run=run)

    assert len(run.forced()) == 1
    assert len(warnings) == 1 and "Contents" in warnings[0]


def test_repair_unverifiable_signature_after_signing_is_reported(app):
    run = RepairRun(signed=False)
    run.verify_after_sign = False

    warnings = installer.repair_app(app, run=run)

    assert len(warnings) == 1
    assert "n'est pas reconnue valide" in warnings[0]


def test_repair_eperm_not_owned_not_writable_uses_one_admin_batch(
    tmp_path, privileges
):
    privileges.update(owned=False, writable=False)
    app = make_app(tmp_path / "O'Neil \"X\".app")
    run = RepairRun(signed=False)
    run.xattr_drs = EPERM

    warnings = installer.repair_app(app, run=run)

    assert warnings == []
    (osa,) = run.named("osascript")
    assert osa[:2] == ["/usr/bin/osascript", "-e"] and len(osa) == 3
    script = osa[2]
    assert script.startswith('do shell script "')
    assert script.endswith('" with administrator privileges')
    # un seul lot : quarantaine + nettoyage + signature
    assert "/usr/bin/find" in script and "-xattrname" in script
    assert "/usr/bin/xattr -csr" in script
    assert "/usr/bin/codesign --force --deep --sign -" in script
    assert "exit $rc" in script and "|| rc=1" in script
    # chemin cité (shlex) puis échappé pour AppleScript
    import shlex
    quoted = shlex.quote(str(app)).replace("\\", "\\\\").replace('"', '\\"')
    assert quoted in script
    assert "'\"'\"'" not in script.replace('\\"', "")  # pas de guillemet brut
    # aucune signature non privilégiée tentée
    assert run.forced() == []


def test_repair_eacces_elevates_even_for_owner(app, privileges):
    privileges.update(owned=True, writable=True)
    run = RepairRun(signed=True)
    run.xattr_drs = EACCES

    warnings = installer.repair_app(app, run=run)

    assert warnings == []
    (osa,) = run.named("osascript")
    assert "-xattrname" in osa[2] and "codesign --force" not in osa[2]


def test_repair_admin_batch_is_single_even_for_quarantine_and_signature(
    app, privileges
):
    privileges.update(owned=False, writable=False)
    run = RepairRun(signed=False)
    run.xattr_drs = EPERM

    installer.repair_app(app, run=run)

    assert len(run.named("osascript")) == 1


def test_repair_admin_cancel_gives_clear_warning(app, privileges):
    privileges.update(owned=False, writable=False)
    run = RepairRun(signed=False)
    run.xattr_drs = EPERM
    run.osascript = lambda cmd: done(
        1, stderr=b"execution error: User canceled. (-128)"
    )

    warnings = installer.repair_app(app, run=run)

    assert warnings == [
        "Droits administrateur refusés : l'application a été installée "
        "mais n'a pas pu être réparée."
    ]
    assert len(run.named("osascript")) == 1


def test_repair_admin_failure_with_eperm_mentions_app_management(
    app, privileges
):
    privileges.update(owned=False, writable=False)
    run = RepairRun(signed=False)
    run.xattr_drs = EPERM
    run.osascript = lambda cmd: done(
        1, stderr=b"xattr: Operation not permitted: '/x'"
    )

    warnings = installer.repair_app(app, run=run)

    assert len(warnings) == 1 and "Gestion des apps" in warnings[0]


def test_repair_admin_generic_failure_is_a_warning(app, privileges):
    privileges.update(owned=False, writable=False)
    run = RepairRun(signed=False)
    run.xattr_drs = EPERM
    run.osascript = lambda cmd: done(1, stderr=b"weird failure")

    warnings = installer.repair_app(app, run=run)

    assert len(warnings) == 1
    assert "même avec les droits administrateur" in warnings[0]
    assert "weird failure" in warnings[0]


def test_repair_admin_verifies_quarantine_is_really_gone(app, privileges):
    privileges.update(owned=False, writable=False)
    run = RepairRun(signed=True)
    run.xattr_drs = EPERM
    run.find_output = (str(app) + "\n").encode()  # reste en quarantaine

    warnings = installer.repair_app(app, run=run)

    assert len(warnings) == 1 and "droits administrateur" in warnings[0]


def test_repair_owner_with_eperm_reports_app_management_without_prompt(
    app, privileges
):
    privileges.update(owned=True, writable=True)
    run = RepairRun(signed=False)
    run.xattr_drs = EPERM

    warnings = installer.repair_app(app, run=run)

    assert len(warnings) == 1 and "Gestion des apps" in warnings[0]
    assert run.named("osascript") == []
    assert run.forced() == []  # la suite n'est pas tentée


def test_repair_eperm_writable_but_not_owned_is_not_elevated(app, privileges):
    privileges.update(owned=False, writable=True)
    run = RepairRun(signed=True)
    run.xattr_drs = EPERM

    warnings = installer.repair_app(app, run=run)

    assert len(warnings) == 1 and "Gestion des apps" in warnings[0]
    assert run.named("osascript") == []


def test_repair_signing_eperm_owner_is_app_management(app, privileges):
    privileges.update(owned=True, writable=True)
    run = RepairRun(signed=False)
    run.xattr_cr = EPERM

    warnings = installer.repair_app(app, run=run)

    assert len(warnings) == 1
    assert warnings[0].startswith(installer.PARTIAL_PREFIX)
    assert "Gestion des apps" in warnings[0]
    assert run.named("osascript") == []


def test_repair_signing_eperm_elevates_only_the_signature(app, privileges):
    privileges.update(owned=False, writable=False)
    run = RepairRun(signed=False)
    run.xattr_cr = EPERM

    warnings = installer.repair_app(app, run=run)

    assert warnings == []
    (osa,) = run.named("osascript")
    assert "codesign --force" in osa[2] and "-xattrname" not in osa[2]


def test_repair_read_only_volume_never_elevates(app, privileges):
    run = RepairRun(signed=False)
    run.xattr_drs = done(1, stderr=b"Read-only file system")

    warnings = installer.repair_app(app, run=run)

    assert len(warnings) == 1 and "lecture seule" in warnings[0]
    assert run.named("osascript") == []


def test_repair_unclassified_quarantine_failure_still_checks_signature(app):
    run = RepairRun(signed=True)
    run.xattr_drs = done(1, stderr=b"weird")

    warnings = installer.repair_app(app, run=run)

    assert warnings and "Quarantaine non retirée" in warnings[0]
    assert run.named("osascript") == []


@pytest.mark.parametrize(
    "bad",
    ["Foo.app", "/nonexistent/Foo.app", "/tmp", "", None],
)
def test_repair_refuses_invalid_paths(bad):
    run = RepairRun()

    warnings = installer.repair_app(bad, run=run)

    assert len(warnings) == 1 and "chemin" in warnings[0]
    assert run.calls == []


def test_repair_refuses_symlink_and_non_app_names(tmp_path):
    real = make_app(tmp_path / "Real.app")
    link = tmp_path / "Link.app"
    link.symlink_to(real)
    plain = tmp_path / "folder"
    plain.mkdir()
    newline = tmp_path / "Foo\n.app"
    newline.mkdir()
    run = RepairRun()

    for path in (link, plain, newline):
        assert installer.repair_app(path, run=run) != []

    assert run.calls == []


def test_repair_never_raises_when_tools_are_missing(app):
    def run(cmd, **kwargs):
        raise OSError("no such tool")

    warnings = installer.repair_app(app, run=run)

    assert isinstance(warnings, list)


def test_repair_cancel_is_a_warning_not_an_exception(app):
    run = RepairRun(signed=False)

    warnings = installer.repair_app(app, run=run, is_cancelled=lambda: True)

    assert warnings and "interrompue" in warnings[-1]
    assert run.forced() == []


def test_repair_only_uses_the_documented_commands(app, privileges):
    privileges.update(owned=False, writable=False)
    run = RepairRun(signed=False)
    run.xattr_drs = EPERM

    installer.repair_app(app, run=run)

    for call in run.calls:
        assert Path(call[0]).name in ALLOWED_REPAIR_PROGRAMS
        assert not any(
            tool in " ".join(call) for tool in
            ("chmod", "lsregister", "spctl", "sudo")
        )
        # chown : uniquement dans le lot administrateur (osascript), jamais
        # en commande non privilégiée
        if Path(call[0]).name != "osascript":
            assert "chown" not in " ".join(call)


def test_admin_applescript_quotes_and_escapes_the_path():
    path = '/Applications/A "b" \'c\' \\d.app'

    script = installer._admin_applescript(
        [installer._quarantine_admin_command(path)]
    )

    import shlex
    expected = shlex.quote(path).replace("\\", "\\\\").replace('"', '\\"')
    assert expected in script
    body = script[len('do shell script "'):-len('" with administrator privileges')]
    # aucun guillemet non échappé ne peut sortir de la chaîne AppleScript
    assert '"' not in body.replace('\\"', "").replace("\\\\", "")
    assert body.startswith("rc=0; /usr/bin/find ")
    assert body.endswith(" || rc=1; exit $rc")
    assert " + || rc=1" in body


def test_remove_quarantine_keeps_its_contract_after_refactor(tmp_path, run):
    run.fail["find"] = done(1, stderr=b"denied")

    warnings = installer.remove_quarantine(tmp_path / "Foo.app", run=run)

    assert len(warnings) == 1 and "code 1" in warnings[0]
    assert run.calls[0] == QUARANTINE_CMD(tmp_path / "Foo.app")


# -- élévation : droits u+w avant l'invite, lot administrateur durci ---------


def locked_bundle(tmp_path, name="Foo.app"):
    """Bundle de l'utilisateur avec un fichier 0444 et un dossier 0555."""
    app = make_app(tmp_path / name)
    locked = app / "Contents" / "locked.txt"
    locked.write_text("x")
    locked.chmod(0o444)
    folder = app / "Contents" / "Res"
    folder.mkdir()
    (folder / "inner.txt").write_text("y")
    folder.chmod(0o555)
    return app, locked, folder


def fails_while_locked(locked, kind=EACCES):
    """Réponse d'outil : EACCES tant que le fichier n'est pas modifiable."""
    return lambda cmd: kind if not os.access(locked, os.W_OK) else done()


@pytest.fixture
def unlock_after(request):
    paths = []
    yield paths
    for path in paths:
        try:
            Path(path).chmod(0o755)
        except OSError:
            pass


def test_repair_eacces_in_owned_bundle_fixes_permissions_without_prompt(
    tmp_path, unlock_after
):
    app, locked, folder = locked_bundle(tmp_path)
    unlock_after.append(folder)
    outside = tmp_path / "outside.txt"
    outside.write_text("o")
    outside.chmod(0o444)
    (app / "Contents" / "link").symlink_to(outside)
    run = RepairRun(signed=True)
    run.xattr_drs = fails_while_locked(locked)

    warnings = installer.repair_app(app, run=run)

    assert warnings == []
    assert run.named("osascript") == []
    quarantine_calls = [c for c in run.named("find") if "-exec" in c]
    assert len(quarantine_calls) == 2  # échec EACCES puis nouvel essai
    assert os.access(locked, os.W_OK) and os.access(folder, os.W_OK)
    # aucun chmod à travers un lien symbolique
    assert stat.S_IMODE(outside.stat().st_mode) == 0o444


def test_repair_eacces_still_failing_after_chmod_then_elevates(
    tmp_path, unlock_after
):
    app, locked, folder = locked_bundle(tmp_path)
    unlock_after.append(folder)
    run = RepairRun(signed=True)
    run.xattr_drs = EACCES  # p. ex. fichier appartenant à root

    installer.repair_app(app, run=run)

    assert len([c for c in run.named("find") if "-exec" in c]) == 2
    assert len(run.named("osascript")) == 1


def test_repair_eacces_without_ownership_skips_chmod_and_elevates(
    app, privileges, monkeypatch
):
    privileges.update(owned=False, writable=False)
    calls = []
    monkeypatch.setattr(
        installer, "_make_user_writable", lambda p: calls.append(p) or True
    )
    run = RepairRun(signed=True)
    run.xattr_drs = EACCES

    installer.repair_app(app, run=run)

    assert calls == []
    assert len(run.named("osascript")) == 1


@pytest.mark.parametrize(
    "stderr", [b"xattr: Operation not permitted", b"Read-only file system"]
)
def test_repair_eperm_and_erofs_never_try_chmod(
    app, privileges, monkeypatch, stderr
):
    calls = []
    monkeypatch.setattr(
        installer, "_make_user_writable", lambda p: calls.append(p) or True
    )
    run = RepairRun(signed=True)
    run.xattr_drs = done(1, stderr=stderr)

    installer.repair_app(app, run=run)

    assert calls == [] and run.named("osascript") == []


def test_repair_signing_eacces_in_owned_bundle_retries_after_chmod(
    tmp_path, unlock_after
):
    app, locked, folder = locked_bundle(tmp_path)
    unlock_after.append(folder)
    run = RepairRun(signed=False)
    run.xattr_cr = fails_while_locked(locked)
    # la quarantaine passe : seul le nettoyage `xattr -csr` bute sur le 0444
    run.xattr_drs = done()

    warnings = installer.repair_app(app, run=run)

    assert warnings == []
    assert run.named("osascript") == []
    assert len(run.forced()) == 1


def test_make_user_writable_never_follows_symlinks(tmp_path, unlock_after):
    app, locked, folder = locked_bundle(tmp_path)
    unlock_after.append(folder)
    target_dir = tmp_path / "elsewhere"
    target_dir.mkdir()
    target_dir.chmod(0o555)
    unlock_after.append(target_dir)
    (app / "Contents" / "dirlink").symlink_to(target_dir)

    assert installer._make_user_writable(str(app)) is True

    assert os.access(locked, os.W_OK) and os.access(folder, os.W_OK)
    assert stat.S_IMODE(target_dir.stat().st_mode) == 0o555
    assert installer._make_user_writable(str(app)) is False  # idempotent


def test_quarantine_removal_uses_the_find_filter_everywhere(app):
    run = RepairRun(signed=True)

    installer.repair_app(app, run=run)

    assert run.calls[0] == QUARANTINE_CMD(app)
    assert not any(
        c[0] == "/usr/bin/xattr" and "-drs" in c for c in run.calls
    )


def test_no_xattr_clear_without_symlink_flag(app):
    run = RepairRun(signed=False)

    installer.repair_app(app, run=run)

    clears = [c for c in run.named("xattr")]
    assert clears == [["/usr/bin/xattr", "-csr", str(app)]]


# -- lot administrateur : revalidation en root -------------------------------


def sh_of(script):
    """Chaîne shell qu'AppleScript `do shell script` donnerait à /bin/sh."""
    import re
    body = script[len('do shell script "'):-len('" with administrator privileges')]
    return re.sub(r'\\(["\\])', r"\1", body)


def run_batch(cmd, cwd):
    return subprocess.run(
        cmd, capture_output=True, text=True, cwd=cwd, timeout=60
    )


def quarantined_app(path):
    app = make_app(path)
    target = app / "Contents" / "marker.txt"
    subprocess.run(
        ["/usr/bin/xattr", "-w", "com.apple.quarantine", "0081;0;x;", str(target)],
        check=True,
    )
    return app, target


def has_quarantine(target):
    out = subprocess.run(
        ["/usr/bin/xattr", "-l", str(target)], capture_output=True, text=True
    ).stdout
    return "com.apple.quarantine" in out


def test_admin_batch_is_one_validating_shell_with_integer_ids():
    cmd = installer._admin_batch_command(
        "/Applications/Foo.app", quarantine=True, sign=True, uid=501, gid=20
    )

    assert cmd[:3] == ["/bin/sh", "-c", cmd[2]] and cmd[3] == "sh"
    assert cmd[4] == "/Applications/Foo.app"
    assert cmd[5] == os.path.realpath("/Applications")
    script = cmd[2]
    guard = script.index("-L")
    assert guard < script.index("/usr/bin/find") < script.index("-csr")
    assert '[ "$o" = "501" ]' in script
    assert script.index("codesign --force") < script.index(
        "/usr/bin/chown -hR 501:20"
    )
    assert script.endswith("exit $rc")
    # le chemin n'est jamais interpolé dans le script
    assert "Foo.app" not in script


@pytest.mark.parametrize("bad", ["501; rm -rf /", "$(id)", "5 0"])
def test_admin_batch_ids_must_be_integers(bad):
    with pytest.raises(ValueError):
        installer._admin_batch_command(
            "/Applications/Foo.app", quarantine=True, sign=True, uid=bad, gid=20
        )


def test_admin_batch_quarantine_only_has_no_signature_or_chown():
    script = installer._admin_batch_command(
        "/Applications/Foo.app", quarantine=True, sign=False
    )[2]

    assert "-xattrname" in script
    assert "codesign" not in script and "chown" not in script
    sign_only = installer._admin_batch_command(
        "/Applications/Foo.app", quarantine=False, sign=True
    )[2]
    assert "-xattrname" not in sign_only and "codesign --force" in sign_only


def test_admin_batch_really_removes_quarantine(tmp_path):
    app, target = quarantined_app(tmp_path / "Foo.app")
    assert has_quarantine(target)

    result = run_batch(
        installer._admin_batch_command(str(app), quarantine=True, sign=False),
        tmp_path,
    )

    assert result.returncode == 0, result.stderr
    assert not has_quarantine(target)


def test_admin_batch_refuses_symlink_target(tmp_path):
    app, target = quarantined_app(tmp_path / "Real.app")
    link = tmp_path / "Link.app"
    link.symlink_to(app)

    result = run_batch(
        installer._admin_batch_command(str(link), quarantine=True, sign=False),
        tmp_path,
    )

    assert result.returncode != 0
    assert "mtu: lien symbolique" in result.stderr
    assert has_quarantine(target)  # rien n'a été touché


def test_admin_batch_refuses_foreign_owner(tmp_path):
    if os.getuid() == 0:
        pytest.skip("root possède tout")
    app, target = quarantined_app(tmp_path / "Foo.app")

    result = run_batch(
        installer._admin_batch_command(
            str(app), quarantine=True, sign=False, uid=os.getuid() + 1
        ),
        tmp_path,
    )

    assert result.returncode != 0
    assert "mtu: proprietaire inattendu" in result.stderr
    assert has_quarantine(target)


def test_admin_batch_refuses_unexpected_parent_and_non_app(tmp_path):
    app, target = quarantined_app(tmp_path / "Foo.app")
    other = tmp_path / "other"
    other.mkdir()
    cmd = installer._admin_batch_command(str(app), quarantine=True, sign=False)
    cmd[5] = str(other)  # le parent attendu n'est plus celui du chemin
    plain = tmp_path / "Folder"
    plain.mkdir()

    moved = run_batch(cmd, tmp_path)
    not_app = run_batch(
        installer._admin_batch_command(str(plain), quarantine=True, sign=False),
        tmp_path,
    )

    assert moved.returncode != 0 and "dossier parent" in moved.stderr
    assert not_app.returncode != 0 and "chemin refuse" in not_app.stderr
    assert has_quarantine(target)


HOSTILE_NAMES = [
    "O'Neil \"X\".app",
    "back\\slash.app",
    "$(touch PWNED).app",
    "`touch PWNED`.app",
    "a  b $HOME.app",
    ";touch PWNED;.app",
    "x' ; touch PWNED ; '.app",
    '" & do shell script "touch PWNED" & ".app',
]


@pytest.mark.parametrize("name", HOSTILE_NAMES)
def test_admin_batch_hostile_names_do_not_break_out(tmp_path, name):
    work = tmp_path / "cwd"
    work.mkdir()
    app, target = quarantined_app(tmp_path / name)
    commands = [installer._admin_batch_command(
        str(app), quarantine=True, sign=False
    )]

    script = installer._admin_applescript(commands)
    body = script[len('do shell script "'):-len('" with administrator privileges')]
    # aucun guillemet non échappé ne peut sortir de la chaîne AppleScript
    assert '"' not in body.replace('\\"', "").replace("\\\\", "")
    result = run_batch(["/bin/sh", "-c", sh_of(script)], work)

    assert result.returncode == 0, result.stderr
    assert not has_quarantine(target)
    assert not (work / "PWNED").exists() and not (tmp_path / "PWNED").exists()
    assert list(work.iterdir()) == []


@pytest.mark.parametrize("name", HOSTILE_NAMES[:5])
def test_admin_batch_sign_script_keeps_hostile_names_as_arguments(name):
    path = f"/Applications/{name}"

    script = installer._admin_batch_command(
        path, quarantine=True, sign=True, uid=501, gid=20
    )

    assert script[4] == path and name not in script[2]
    applescript = installer._admin_applescript([script])
    assert shlex_quote(path) in sh_of(applescript)


def shlex_quote(text):
    import shlex
    return shlex.quote(text)


@pytest.mark.parametrize("bad", ["a\nb", "a\rb", "a\x00b"])
def test_admin_applescript_refuses_control_characters(bad):
    with pytest.raises(ValueError):
        installer._admin_applescript([["/bin/echo", bad]])


def test_repair_refuses_control_characters_in_the_path(tmp_path):
    run = RepairRun()
    for name in ("Foo\x7f.app", "Foo\t.app", "Foo\n.app"):
        bundle = tmp_path / name
        bundle.mkdir()
        assert installer.repair_app(bundle, run=run) != []

    assert run.calls == []


def test_repair_admin_refusal_by_guard_is_a_clear_warning(app, privileges):
    privileges.update(owned=False, writable=False)
    run = RepairRun(signed=False)
    run.xattr_drs = EPERM
    run.osascript = lambda cmd: done(
        1, stderr=b"execution error: mtu: lien symbolique refuse (1)"
    )

    warnings = installer.repair_app(app, run=run)

    assert len(warnings) == 1
    assert "Réparation administrateur refusée" in warnings[0]
    assert "lien symbolique refuse" in warnings[0]


def test_repair_admin_resign_without_metadata_is_reported(app, privileges):
    privileges.update(owned=False, writable=False)
    run = RepairRun(signed=False)
    run.xattr_drs = EPERM

    def after(cmd):
        run.signed = True
        return done(0, stdout=b"mtu-resigned-without-metadata\n")

    run.osascript = after

    warnings = installer.repair_app(app, run=run)

    assert warnings == ["Signature refaite sans entitlements d'origine."]


# -- codesign : repli signalé, verdict « invalid » journalisé ----------------


def test_repair_fallback_signature_is_logged_as_warning(app, caplog):
    run = RepairRun(signed=False)
    run.sign_results = [done(1, stderr=b"invalid entitlements"), done()]

    with caplog.at_level("WARNING"):
        warnings = installer.repair_app(app, run=run)

    assert warnings == [installer.RESIGN_WARNING]
    assert "sans conserver les entitlements" in caplog.text


def test_repair_does_not_resign_when_verify_passes(app):
    run = RepairRun(signed=True)

    assert installer.repair_app(app, run=run) == []
    assert run.forced() == []


def test_repair_logs_verify_stderr_when_signature_is_invalid(app, caplog):
    run = RepairRun(signed=False)

    with caplog.at_level("INFO"):
        installer.repair_app(app, run=run)

    assert "not signed at all" in caplog.text


# -- resolve_target : caractères de contrôle ---------------------------------


@pytest.mark.parametrize("name", ["Foo\n.app", "Foo\x7f.app", "F\too.app"])
def test_resolve_target_refuses_control_characters(tmp_path, name):
    staged = make_app(tmp_path / "stage" / name)

    with pytest.raises(InstallError) as caught:
        installer.resolve_target(staged, {}, tmp_path / "Applications")

    assert "caractères de contrôle" in caught.value.message
    assert caught.value.stage == "install"


def test_resolve_target_refuses_installed_path_with_control_characters(
    tmp_path,
):
    installed = make_app(tmp_path / "Apps" / "Foo\n.app")
    staged = make_app(tmp_path / "stage" / "Foo.app")

    with pytest.raises(InstallError):
        installer.resolve_target(
            staged, {"path": str(installed)}, tmp_path / "Applications"
        )


# -- extraction imbriquée : budget cumulé, espace disque ---------------------


def nested_content(tmp_path, depth=1):
    content = tmp_path / "content"
    content.mkdir()
    archive = zip_of_app(tmp_path / "Inner.zip")
    for level in range(depth - 1):
        archive = wrap_in_zip(tmp_path / f"Mid{level}.zip", archive)
    wrap_in_zip(content / "Outer.zip", archive)
    return content


def count_extracts(run):
    return len([c for c in run.calls if c[1:3] == ["-x", "-k"]])


def test_nested_entries_budget_is_cumulative(tmp_path, run, monkeypatch):
    content = nested_content(tmp_path)
    inner_entries = installer.validate_zip(tmp_path / "Inner.zip")
    # chaque archive passe seule, pas leur somme
    monkeypatch.setattr(installer, "MAX_ZIP_ENTRIES", inner_entries)

    with pytest.raises(InstallError) as caught:
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
        )

    assert "au total" in caught.value.message
    assert count_extracts(run) == 1  # refusé avant le second ditto


def test_nested_bytes_budget_is_cumulative(tmp_path, run, monkeypatch):
    content = nested_content(tmp_path)
    outer = next(content.iterdir())
    outer_size = sum(i.file_size for i in zipfile.ZipFile(outer).infolist())
    monkeypatch.setattr(installer, "MAX_ZIP_BYTES", outer_size + 1)

    with pytest.raises(InstallError) as caught:
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
        )

    assert "cumulée" in caught.value.message
    assert count_extracts(run) == 1


def test_nested_within_budget_still_works(tmp_path, run):
    content = nested_content(tmp_path)

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
    )

    assert app.name == "Foo.app"


def test_free_space_is_checked_before_each_extraction(tmp_path, run):
    content = nested_content(tmp_path)
    asked = []

    def disk_usage(path):
        asked.append(Path(path))
        # place suffisante au premier niveau, plus rien au second
        return SimpleNamespace(free=10**12 if len(asked) == 1 else 0)

    with pytest.raises(InstallError) as caught:
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
            disk_usage=disk_usage,
        )

    assert caught.value.message.startswith("Espace disque insuffisant")
    assert "Mo" in caught.value.message
    assert count_extracts(run) == 1
    assert len(asked) == 2 and all(p.exists() for p in asked)


def test_free_space_precheck_applies_to_dmg_copy(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    (content / "Foo.dmg").write_bytes(b"dmgdata")
    run.dmg_builder = lambda mount: make_app(mount / "Foo.app")

    with pytest.raises(InstallError) as caught:
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
            disk_usage=lambda p: SimpleNamespace(free=0),
        )

    assert "Espace disque insuffisant" in caught.value.message
    assert len(run.detached) == len(run.attached) == 1
    assert not any(c[0] == "/usr/bin/ditto" and "-x" not in c for c in run.calls)


def test_free_space_precheck_applies_to_plain_app(tmp_path, run):
    content = tmp_path / "content"
    make_app(content / "Foo.app")

    with pytest.raises(InstallError) as caught:
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
            disk_usage=lambda p: SimpleNamespace(free=0),
        )

    assert "Espace disque insuffisant" in caught.value.message
    assert run.calls == []


def test_intermediate_zip_levels_are_deleted_after_next_extraction(
    tmp_path, run
):
    content = nested_content(tmp_path, depth=2)

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
    )

    top = tmp_path / "stage" / "zip"
    assert app == top / "nested2" / "Foo.app"
    assert [p.name for p in top.iterdir()] == ["nested2"]
    assert (app / "Contents" / "marker.txt").exists()
    assert (content / "Outer.zip").exists()  # le téléchargement reste intact


def test_nested_dmg_in_zip_is_still_detached_before_cleanup(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    inner = tmp_path / "Inner.dmg"
    inner.write_bytes(b"dmgdata")
    wrap_in_zip(content / "Outer.zip", inner)
    run.dmg_builder = lambda mount: make_app(mount / "Foo.app")

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
    )

    assert app.exists() and len(run.detached) == len(run.attached) == 1


# ==========================================================================
# Archives tar et paquets .pkg
# ==========================================================================

TAR_BIN = "/usr/bin/tar"
PKGBUILD_BIN = "/usr/bin/pkgbuild"
PKGUTIL_BIN = "/usr/sbin/pkgutil"

needs_tar = pytest.mark.skipif(
    not os.path.exists(TAR_BIN), reason="bsdtar absent"
)
needs_pkgtools = pytest.mark.skipif(
    not (os.path.exists(PKGBUILD_BIN) and os.path.exists(PKGUTIL_BIN)),
    reason="pkgbuild/pkgutil absents",
)

TAR_FLAGS = {
    ".tar": "", ".tar.gz": "z", ".tgz": "z", ".tar.bz2": "j",
    ".tbz2": "j", ".tar.xz": "J", ".txz": "J",
}
TAR_NAMES = list(TAR_FLAGS)


def tar_flag(path: Path) -> str:
    name = path.name.lower()
    return next(f for suffix, f in TAR_FLAGS.items() if name.endswith(suffix))


def tar_of_app(path: Path, app_name="Foo.app", bid="com.example.app") -> Path:
    """Archive fabriquée par /usr/bin/tar elle-même autour d'un vrai bundle."""
    source = make_app(
        path.parent / f".{path.name}.src" / app_name, bid=bid
    )
    subprocess.run(
        [TAR_BIN, f"-c{tar_flag(path)}f", str(path), "-C",
         str(source.parent), app_name],
        check=True, capture_output=True,
    )
    return path


def tar_wrapping(path: Path, inner: Path) -> Path:
    """Archive tar contenant `inner` (zip, tar, dmg…) tel quel."""
    subprocess.run(
        [TAR_BIN, f"-c{tar_flag(path)}f", str(path), "-C",
         str(inner.parent), inner.name],
        check=True, capture_output=True,
    )
    return path


def add_member(archive, name, kind=tarfile.REGTYPE, data=b"", linkname=""):
    info = tarfile.TarInfo(name)
    info.type = kind
    info.mode = 0o644
    info.linkname = linkname
    if kind == tarfile.REGTYPE:
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    else:
        archive.addfile(info)


def hostile_tar(path: Path, *members, mode="w:gz") -> Path:
    with tarfile.open(path, mode) as archive:
        for member in members:
            add_member(archive, *member)
    return path


def tar_content(tmp_path, name="Foo.tar.gz") -> Path:
    content = tmp_path / "content"
    content.mkdir(exist_ok=True)
    tar_of_app(content / name)
    return content


def extract_real(content, tmp_path, run=None, **kwargs):
    return installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt",
        run=subprocess.run if run is None else run, **kwargs,
    )


def plain_tar_bytes() -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        add_member(archive, "a", data=b"x")
    return buffer.getvalue()


def zip_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("a", "b")
    return buffer.getvalue()


# -- detect_kind : tar / pkg ----------------------------------------------

PLAIN = plain_tar_bytes()


@pytest.mark.parametrize(
    "name, content, expected",
    [
        ("a.tar", PLAIN, "tar"),
        ("a.tar.gz", gzip.compress(PLAIN), "tar"),
        ("a.tgz", gzip.compress(PLAIN), "tar"),
        ("a.tar.bz2", bz2.compress(PLAIN), "tar"),
        ("a.tbz2", bz2.compress(PLAIN), "tar"),
        ("a.tar.xz", lzma.compress(PLAIN), "tar"),
        ("a.txz", lzma.compress(PLAIN), "tar"),
        # les octets magiques priment sur un suffixe trompeur
        ("a.zip", gzip.compress(PLAIN), "tar"),
        ("a.bin", bz2.compress(PLAIN), "tar"),
        ("a.dat", lzma.compress(PLAIN), "tar"),
        ("a.noext", PLAIN, "tar"),
        ("a.pkg", gzip.compress(PLAIN), "tar"),
        ("a.tar.gz", zip_bytes(), "zip"),
        ("a.tar", zip_bytes(), "zip"),
        # tar ancien sans « ustar » : le suffixe composé décide
        ("a.tar", b"vieux format sans magie" * 30, "tar"),
        ("a.tar.gz", b"pas de magie", "tar"),
        ("a.txz", b"pas de magie", "tar"),
        # pkg
        ("a.pkg", b"xar!" + b"\0" * 32, "pkg"),
        ("a.bin", b"xar!" + b"\0" * 32, "pkg"),
        ("a.mpkg", b"xar!", "pkg"),
        ("a.pkg", b"contenu illisible", "pkg"),
        # une image UDBZ commence par « BZh » : le suffixe .dmg gagne
        ("a.dmg", b"BZh9" + b"\0" * 40, "dmg"),
        ("a.dmg", b"\x00" * 16, "dmg"),
    ],
)
def test_detect_kind_tar_and_pkg(tmp_path, name, content, expected):
    path = tmp_path / name
    path.write_bytes(content)

    assert installer.detect_kind(path) == expected


def test_detect_kind_bundle_style_pkg_directory(tmp_path):
    folder = tmp_path / "Old.pkg"
    (folder / "Contents").mkdir(parents=True)

    assert installer.detect_kind(folder) == "pkg"
    link = tmp_path / "Link.pkg"
    link.symlink_to(folder)
    with pytest.raises(InstallError):
        installer.detect_kind(link)  # un lien n'est jamais suivi


@pytest.mark.parametrize(
    "name, content",
    [
        ("a.tar.zst", b"\x28\xb5\x2f\xfd" + b"\0" * 20),
        ("a.bin", b"\x28\xb5\x2f\xfd" + b"\0" * 20),
        ("a.tzst", b"pas de magie"),
        ("a.zst", b"pas de magie"),
    ],
)
def test_detect_kind_zstd_is_a_clear_unsupported_error(tmp_path, name, content):
    path = tmp_path / name
    path.write_bytes(content)

    with pytest.raises(InstallError) as caught:
        installer.detect_kind(path)

    assert caught.value.message.startswith("Archives .zst non prises en charge : ")
    assert name in caught.value.message


def test_detect_kind_lz4_is_unsupported(tmp_path):
    path = tmp_path / "a.tar.lz4"
    path.write_bytes(b"\x04\x22\x4d\x18" + b"\0" * 20)

    with pytest.raises(InstallError, match="non prises en charge"):
        installer.detect_kind(path)


@pytest.mark.parametrize("name", ["a.txt", "a.gz.txt", "a.tarx", "notes"])
def test_detect_kind_still_rejects_unknown_formats(tmp_path, name):
    path = tmp_path / name
    path.write_bytes(b"juste du texte")

    with pytest.raises(InstallError, match="non reconnu"):
        installer.detect_kind(path)


def test_detect_kind_error_hides_control_characters(tmp_path):
    path = tmp_path / "bad\x1b[1mname.txt"
    path.write_bytes(b"x")

    with pytest.raises(InstallError) as caught:
        installer.detect_kind(path)

    assert "\x1b" not in caught.value.message


def test_tool_constants():
    assert installer.TAR == "/usr/bin/tar"
    assert installer.PKGUTIL == "/usr/sbin/pkgutil"
    assert os.path.exists(installer.PKGUTIL)


# -- _list_payloads / _pick : suffixes composés ------------------------------


def test_list_payloads_classifies_compound_suffixes(tmp_path):
    names = [
        "a.tar", "b.tar.gz", "c.TGZ", "d.tar.bz2", "e.tbz2", "f.tar.xz",
        "g.txz", "h.zip", "i.dmg", "j.pkg", "k.mpkg", "l.tar.zst",
    ]
    for name in names:
        (tmp_path / name).write_bytes(b"x")
    (tmp_path / "Old.pkg2").mkdir()  # pas un paquet
    (tmp_path / "Dir.pkg").mkdir()  # paquet en dossier
    (tmp_path / ".hidden.tar.gz").write_bytes(b"x")
    (tmp_path / "m.gz").write_bytes(b"x")

    payloads = installer._list_payloads(tmp_path)

    assert [p.name for p in payloads["tar"]] == [
        "a.tar", "b.tar.gz", "c.TGZ", "d.tar.bz2", "e.tbz2", "f.tar.xz",
        "g.txz", "l.tar.zst",
    ]
    assert [p.name for p in payloads["pkg"]] == ["Dir.pkg", "j.pkg", "k.mpkg"]
    assert [p.name for p in payloads["zip"]] == ["h.zip"]
    assert [p.name for p in payloads["dmg"]] == ["i.dmg"]


def test_pick_uses_stem_without_compound_suffix(tmp_path):
    paths = [tmp_path / "Foo.tar.gz", tmp_path / "Bar.tar.gz"]

    assert installer._pick(paths, {"name": "Foo"}, "archives", "x") == paths[0]
    assert installer._archive_stem(tmp_path / "Foo.tar.gz") == "Foo"
    assert installer._archive_stem(tmp_path / "Foo.TBZ2") == "Foo"
    assert installer._archive_stem(tmp_path / "Foo.v2.zip") == "Foo.v2"
    with pytest.raises(InstallError, match="Plusieurs"):
        installer._pick(paths, {"name": "Other"}, "archives", "x")


# -- validate_tar : archives saines ---------------------------------------


@needs_tar
@pytest.mark.parametrize("name", TAR_NAMES)
def test_validate_tar_accepts_every_compression(tmp_path, name):
    archive = tar_of_app(tmp_path / f"Foo{name}")
    stats = {}

    count = installer.validate_tar(archive, stats=stats)

    assert count == stats["entries"] >= 3
    plist = len((tmp_path / f".Foo{name}.src/Foo.app/Contents/Info.plist")
                .read_bytes())
    # les entrées AppleDouble « ._x » (xattr) sont désormais comptées aussi
    assert stats["bytes"] >= plist + len("v1")


@needs_tar
@pytest.mark.parametrize("locale", ["C", "en_US.UTF-8", "fr_FR.UTF-8"])
def test_validate_tar_is_locale_independent(tmp_path, monkeypatch, locale):
    # bsdtar localise la date et échappe les octets non ASCII en locale C
    monkeypatch.setenv("LC_ALL", locale)
    source = make_app(tmp_path / "src" / "Foo.app")
    (source / "Contents" / "Résumé é.txt").write_text("x")
    archive = tmp_path / "a.tar.gz"
    subprocess.run(
        [TAR_BIN, "-czf", str(archive), "-C", str(tmp_path / "src"), "Foo.app"],
        check=True, capture_output=True,
    )

    assert installer.validate_tar(archive) >= 4


@needs_tar
def test_validate_tar_accepts_relative_symlink_and_internal_hardlink(tmp_path):
    source = make_app(tmp_path / "src" / "Foo.app")
    os.symlink("marker.txt", source / "Contents" / "ln")
    os.link(source / "Contents" / "marker.txt", source / "Contents" / "hard")
    archive = tmp_path / "a.tar"
    subprocess.run(
        [TAR_BIN, "-cf", str(archive), "-C", str(tmp_path / "src"), "Foo.app"],
        check=True, capture_output=True,
    )

    assert installer.validate_tar(archive) >= 5


def test_validate_tar_accepts_empty_archive(tmp_path):
    archive = tmp_path / "empty.tar"
    with tarfile.open(archive, "w"):
        pass
    stats = {}

    assert installer.validate_tar(archive, stats=stats) == 0
    assert stats == {"entries": 0, "bytes": 0}


# -- validate_tar : archives hostiles ------------------------------------------

HOSTILE = {
    "absolute-path": (
        [("/tmp/mtu-never-written", tarfile.REGTYPE, b"x")], "chemin absolu"),
    "dotdot": (
        [("Foo.app/../../escape-canary", tarfile.REGTYPE, b"x")], "dangereux"),
    "dotdot-leading": (
        [("../escape-canary", tarfile.REGTYPE, b"x")], "dangereux"),
    "absolute-symlink": (
        [("Foo.app/l", tarfile.SYMTYPE, b"", "/etc")], "absolu"),
    "char-device": (
        [("Foo.app/dev", tarfile.CHRTYPE)], "spéciale"),
    "block-device": (
        [("Foo.app/dev", tarfile.BLKTYPE)], "spéciale"),
    "fifo": (
        [("Foo.app/pipe", tarfile.FIFOTYPE)], "spéciale"),
    "hardlink-absolute": (
        [("Foo.app/h", tarfile.LNKTYPE, b"", "/etc/hosts")], "absolu"),
    "hardlink-dotdot": (
        [("Foo.app/h", tarfile.LNKTYPE, b"", "../outside")], "extérieur"),
    "newline-in-name": (
        [("Foo.app/a\nb", tarfile.REGTYPE, b"x")], "contrôle"),
    "tab-in-name": (
        [("Foo.app/a\tb", tarfile.REGTYPE, b"x")], "contrôle"),
    "escape-in-name": (
        [("Foo.app/\x1b[2Jx", tarfile.REGTYPE, b"x")], "contrôle"),
    "fake-listing-line-in-name": (
        [("x\n-rw-r--r--  0 u g 5 Dec  1 10:00 y", tarfile.REGTYPE, b"x")],
        "contrôle"),
    "write-through-symlink": (
        [("Foo.app/l", tarfile.SYMTYPE, b"", "sub"),
         ("Foo.app/l/x", tarfile.REGTYPE, b"x")], "à travers un lien"),
    "write-through-symlink-case-insensitive": (
        [("Foo.app/L", tarfile.SYMTYPE, b"", "sub"),
         ("Foo.app/l/x", tarfile.REGTYPE, b"x")], "à travers un lien"),
    "hardlink-through-symlink": (
        [("Foo.app/l", tarfile.SYMTYPE, b"", "sub"),
         ("Foo.app/h", tarfile.LNKTYPE, b"", "Foo.app/l/f")], "à travers"),
}


@needs_tar
@pytest.mark.parametrize("case", list(HOSTILE))
def test_validate_tar_refuses_hostile_archives(tmp_path, case):
    members, pattern = HOSTILE[case]
    archive = hostile_tar(tmp_path / "evil.tar.gz", *members)

    with pytest.raises(InstallError, match=pattern) as caught:
        installer.validate_tar(archive)

    assert "\n" not in caught.value.message
    assert "\x1b" not in caught.value.message


@needs_tar
@pytest.mark.parametrize("case", list(HOSTILE))
def test_hostile_tar_is_refused_before_anything_is_written(tmp_path, case):
    members, _ = HOSTILE[case]
    content = tmp_path / "content"
    content.mkdir()
    hostile_tar(content / "Evil.tar.gz", *members)
    recorder = FakeRun()

    with pytest.raises(InstallError):
        extract_real(content, tmp_path, run=recorder)

    assert not any("-x" in c for c in recorder.calls)  # jamais d'extraction
    assert not (tmp_path / "stage" / "tar").exists()
    assert not (tmp_path / "stage" / "escape-canary").exists()
    assert not (tmp_path / "escape-canary").exists()
    assert not os.path.exists("/tmp/mtu-never-written")


@needs_tar
def test_relative_symlink_leaving_the_archive_is_refused_and_removed(tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    hostile_tar(
        content / "Evil.tar.gz",
        ("Foo.app/Contents/Info.plist", tarfile.REGTYPE, b"x"),
        ("Foo.app/Contents/out", tarfile.SYMTYPE, b"", "../../../../etc"),
    )

    with pytest.raises(InstallError, match="lien symbolique"):
        extract_real(content, tmp_path)

    assert not (tmp_path / "stage" / "tar").exists()  # contenu refusé supprimé


@needs_tar
def test_validate_tar_rejects_too_many_entries(tmp_path):
    archive = hostile_tar(
        tmp_path / "many.tar.gz",
        *[(f"f{i}", tarfile.REGTYPE, b"x") for i in range(5)],
    )

    with pytest.raises(InstallError, match="entrées"):
        installer.validate_tar(archive, max_entries=4)


@needs_tar
def test_validate_tar_aborts_huge_listings_early(tmp_path):
    archive = hostile_tar(
        tmp_path / "bomb.tar.xz",
        *[(f"d/f{i}", tarfile.REGTYPE, b"") for i in range(20000)],
        mode="w:xz",
    )
    started = time.monotonic()

    with pytest.raises(InstallError, match="plus de 100 entrées"):
        installer.validate_tar(archive, max_entries=100)

    assert time.monotonic() - started < 30


@needs_tar
def test_validate_tar_rejects_total_size(tmp_path):
    archive = hostile_tar(
        tmp_path / "big.tar",
        ("a", tarfile.REGTYPE, b"x" * 100),
        ("b", tarfile.REGTYPE, b"y" * 100),
        mode="w",
    )

    with pytest.raises(InstallError, match="taille"):
        installer.validate_tar(archive, max_bytes=150)
    assert installer.validate_tar(archive, max_bytes=200) == 2


@needs_tar
def test_validate_tar_rejects_compression_bomb_ratio(tmp_path):
    archive = hostile_tar(
        tmp_path / "zeros.tar.xz",
        ("zeros", tarfile.REGTYPE, b"\0" * (12 * 2**20)),
        mode="w:xz",
    )

    with pytest.raises(InstallError, match="compression"):
        installer.validate_tar(archive, max_ratio=10)
    # le plafond par défaut (1000) refuse aussi ce xz (> 1000:1)
    with pytest.raises(InstallError, match="compression"):
        installer.validate_tar(archive)


def test_validate_tar_reports_unreadable_archive(tmp_path):
    archive = tmp_path / "junk.tar.gz"
    archive.write_bytes(gzip.compress(b"ceci n'est pas un tar" * 100))
    if not os.path.exists(TAR_BIN):
        pytest.skip("bsdtar absent")

    with pytest.raises(InstallError, match="illisible"):
        installer.validate_tar(archive)


# -- validate_tar : listings fabriqués (fail closed) --------------------------

LONG_OK = "-rw-r--r--  0 0  0       5 Dec  1 20:24 {}"


def listing_run(long_lines, name_lines, code=0, stderr=b""):
    def fake(cmd, **kwargs):
        lines = long_lines if cmd[1] == "-tvf" else name_lines
        return done(code, ("\n".join(lines) + "\n").encode(), stderr)
    return fake


def test_validate_tar_accepts_a_wellformed_fake_listing(tmp_path):
    archive = tmp_path / "a.tar"
    archive.write_bytes(b"x" * 100)
    stats = {}

    count = installer.validate_tar(
        archive, stats=stats,
        run=listing_run([LONG_OK.format("Foo.app/a")], ["Foo.app/a"]),
    )

    assert count == 1 and stats == {"entries": 1, "bytes": 5}


@pytest.mark.parametrize(
    "long_lines, name_lines, pattern",
    [
        # nombre de lignes différent entre les deux listings
        ([LONG_OK.format("a")], ["a", "b"], "incohérents"),
        # type inconnu / périphérique
        (["crw-rw-rw-  0 root  wheel   1,   3 Dec  1 20:24 dev"], ["dev"],
         "spéciale"),
        (["Zrw-r--r--  0 0  0       5 Dec  1 20:24 a"], ["a"], "spéciale"),
        # ligne longue qui ne finit pas par le nom du -tf
        ([LONG_OK.format("autre")], ["a"], "incohérent"),
        # ligne illisible
        (["-rw-r--r-- n'importe quoi a"], ["a"], "illisible"),
        (["-rw-r--r--  0 0  0  abc Dec  1 20:24 a"], ["a"], "illisible"),
        # échappement inconnu
        ([LONG_OK.format("a\\qb")], ["a\\qb"], "illisible"),
        # symlink dont la cible ne se retrouve pas
        (["lrwxr-xr-x  0 0  0       0 Dec  1 20:24 l"], ["l"], "incohérent"),
        # entrée vide
        ([LONG_OK.format("")], [""], "sans nom"),
    ],
)
def test_validate_tar_fails_closed_on_ambiguous_listings(
    tmp_path, long_lines, name_lines, pattern
):
    archive = tmp_path / "a.tar"
    archive.write_bytes(b"x")

    with pytest.raises(InstallError, match=pattern):
        installer.validate_tar(
            archive, run=listing_run(long_lines, name_lines)
        )


def test_validate_tar_reports_tar_failure(tmp_path):
    archive = tmp_path / "a.tar"
    archive.write_bytes(b"x")

    with pytest.raises(InstallError, match="boom"):
        installer.validate_tar(
            archive, run=listing_run([], [], code=1, stderr=b"boom")
        )


def test_validate_tar_only_lists_with_both_commands(tmp_path):
    archive = tmp_path / "a.tar"
    archive.write_bytes(b"x")
    run = FakeRun()
    run._tar = lambda cmd, kwargs: done(0, b"")

    installer.validate_tar(archive, run=run)

    assert [c[1] for c in run.calls] == ["-tvf", "-tf"]
    assert all(c[0] == "/usr/bin/tar" and c[2] == str(archive) for c in run.calls)


# -- streaming réel : plafonds, délai, annulation -----------------------------


def fake_tar_script(tmp_path, body: str) -> str:
    script = tmp_path / "faketar.sh"
    script.write_text("#!/bin/sh\n" + body + "\n")
    script.chmod(0o755)
    return str(script)


def test_listing_is_killed_when_output_exceeds_the_byte_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(
        installer, "TAR", fake_tar_script(tmp_path, "exec /usr/bin/head -c 50000000 /dev/zero")
    )
    monkeypatch.setattr(installer, "TAR_LIST_MAX_BYTES", 100_000)

    with pytest.raises(InstallError, match="trop volumineux"):
        installer.validate_tar(tmp_path / "a.tar")


def test_listing_timeout_is_an_install_error(tmp_path, monkeypatch):
    monkeypatch.setattr(installer, "TAR", fake_tar_script(tmp_path, "exec /bin/sleep 30"))
    monkeypatch.setattr(installer, "TAR_TIMEOUT", 0.5)

    with pytest.raises(InstallError, match="délai"):
        installer.validate_tar(tmp_path / "a.tar")


def test_listing_is_cancellable_and_the_process_is_killed(tmp_path, monkeypatch):
    pidfile = tmp_path / "pid"
    monkeypatch.setattr(
        installer, "TAR",
        fake_tar_script(tmp_path, f"echo $$ > '{pidfile}'\nexec /bin/sleep 30"),
    )
    cancelled = threading.Event()
    threading.Timer(0.6, cancelled.set).start()
    started = time.monotonic()

    with pytest.raises(InstallCancelled):
        installer.validate_tar(tmp_path / "a.tar", is_cancelled=cancelled.is_set)

    assert time.monotonic() - started < 10
    pid = int(pidfile.read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail("le processus tar est toujours vivant")


@needs_tar
def test_extraction_is_cancellable(tmp_path, monkeypatch):
    archive = tar_of_app(tmp_path / "Foo.tar.gz")
    monkeypatch.setattr(
        installer, "TAR",
        fake_tar_script(
            tmp_path,
            'case "$1" in -x) exec /bin/sleep 30;; esac\nexec /usr/bin/tar "$@"',
        ),
    )
    cancelled = threading.Event()
    threading.Timer(1.5, cancelled.set).start()
    started = time.monotonic()

    with pytest.raises(InstallCancelled):
        installer.extract_tar(
            archive, tmp_path / "out", is_cancelled=cancelled.is_set
        )

    assert time.monotonic() - started < 15


# -- extract_tar / extract_payload : tar réel ---------------------------------


@needs_tar
@pytest.mark.parametrize("name", TAR_NAMES)
def test_extract_payload_from_every_tar_flavour(tmp_path, name):
    content = tar_content(tmp_path, f"Foo{name}")
    events = []

    app = extract_real(content, tmp_path, on_progress=events_of(events))

    assert app == tmp_path / "stage" / "tar" / "Foo.app"
    assert (app / "Contents" / "marker.txt").read_text() == "v1"
    assert events[0] == ("extract", 0.0) and ("extract", 1.0) in events
    assert "reextract" not in [k for k, _ in events]
    assert (content / f"Foo{name}").exists()  # le téléchargement reste intact


@needs_tar
def test_extract_tar_command_is_hardened(tmp_path):
    archive = tar_of_app(tmp_path / "Foo.tar.gz")
    run = FakeRun()
    dest = tmp_path / "out"

    installer.extract_tar(archive, dest, run=run)

    extract = [c for c in run.calls if "-x" in c]
    assert extract == [[
        "/usr/bin/tar", "-x", "--no-same-owner", "--no-acls", "--no-fflags",
        "--no-mac-metadata", "--options", "!mac-ext", "-k",
        "-f", str(archive), "-C", str(dest),
    ]]
    for forbidden in ("-P", "--absolute-paths", "-p", "--insecure", "-U",
                      "--unlink-first"):
        assert forbidden not in extract[0]
    assert stat.S_IMODE(os.stat(dest).st_mode) == 0o700
    assert (dest / "Foo.app" / "Contents" / "marker.txt").exists()
    # listings d'abord, extraction ensuite
    assert [c[1] for c in run.calls if c[0] == "/usr/bin/tar"][:2] == [
        "-tvf", "-tf"
    ]


@needs_tar
def test_extract_tar_drops_extended_attributes_and_apple_double(tmp_path):
    """Les xattr voyagent dans des « ._x » : ils sont écartés (voir docstring)."""
    source = make_app(tmp_path / "src" / "Foo.app")
    marked = source / "Contents" / "marker.txt"
    written = subprocess.run(
        ["/usr/bin/xattr", "-w", "com.example.keep", "oui", str(marked)],
        capture_output=True,
    )
    if written.returncode != 0:
        pytest.skip("xattr indisponible sur ce volume")
    archive = tmp_path / "a.tar.gz"
    subprocess.run(
        [TAR_BIN, "-czf", str(archive), "-C", str(tmp_path / "src"), "Foo.app"],
        check=True, capture_output=True,
    )

    out = installer.extract_tar(archive, tmp_path / "out")

    extracted = out / "Foo.app" / "Contents" / "marker.txt"
    assert extracted.read_text() == "v1"
    read = subprocess.run(
        ["/usr/bin/xattr", "-p", "com.example.keep", str(extracted)],
        capture_output=True, text=True,
    )
    assert read.returncode != 0  # attribut non restauré
    leftovers = [
        p for _, _, names in os.walk(out) for p in names if p.startswith("._")
    ]
    assert leftovers == []


@needs_tar
def test_extract_tar_refuses_a_non_empty_destination(tmp_path):
    archive = tar_of_app(tmp_path / "Foo.tar")
    dest = tmp_path / "out"
    dest.mkdir()
    (dest / "precious").write_text("x")
    run = FakeRun()

    with pytest.raises(InstallError, match="déjà utilisé"):
        installer.extract_tar(archive, dest, run=run)

    assert (dest / "precious").read_text() == "x"
    assert not any("-x" in c for c in run.calls)
    assert not (dest / "Foo.app").exists()


@needs_tar
def test_extract_tar_accepts_an_existing_empty_destination(tmp_path):
    archive = tar_of_app(tmp_path / "Foo.tar")
    dest = tmp_path / "out"
    dest.mkdir()

    installer.extract_tar(archive, dest)

    assert (dest / "Foo.app").is_dir()


@needs_tar
def test_extract_tar_reports_tar_failure(tmp_path):
    archive = tar_of_app(tmp_path / "Foo.tar")
    run = FakeRun()
    original = run._tar
    run._tar = lambda cmd, kw: (
        done(1, stderr=b"disque plein") if "-x" in cmd else original(cmd, kw)
    )

    with pytest.raises(InstallError, match="disque plein"):
        installer.extract_tar(archive, tmp_path / "out", run=run)


@needs_tar
def test_extract_tar_keeps_internal_symlink_and_hardlink(tmp_path):
    source = make_app(tmp_path / "src" / "Foo.app")
    os.symlink("marker.txt", source / "Contents" / "ln")
    os.link(source / "Contents" / "marker.txt", source / "Contents" / "hard")
    archive = tmp_path / "a.tar"
    subprocess.run(
        [TAR_BIN, "-cf", str(archive), "-C", str(tmp_path / "src"), "Foo.app"],
        check=True, capture_output=True,
    )
    content = tmp_path / "content"
    content.mkdir()
    shutil.copy(archive, content / "Foo.tar")

    app = extract_real(content, tmp_path)

    assert os.readlink(app / "Contents" / "ln") == "marker.txt"
    assert (app / "Contents" / "hard").read_text() == "v1"


@needs_tar
def test_extract_payload_tar_rejects_unrelated_bundle_id(tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    tar_of_app(content / "Foo.tar.gz", bid="com.other.thing")

    with pytest.raises(InstallError, match="ne correspond pas"):
        extract_real(content, tmp_path)


@needs_tar
def test_extract_payload_tar_without_app_is_the_generic_message(tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    hostile_tar(content / "Docs.tar.gz", ("readme.txt", tarfile.REGTYPE, b"x"))

    with pytest.raises(InstallError) as caught:
        extract_real(content, tmp_path)

    assert caught.value.message == installer.NO_APP_MESSAGE


@needs_tar
def test_extract_payload_unreadable_tar(tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    (content / "Foo.tar.gz").write_bytes(gzip.compress(b"pas un tar" * 200))

    with pytest.raises(InstallError, match="illisible"):
        extract_real(content, tmp_path)

    assert not (tmp_path / "stage" / "tar").exists()


def test_extract_payload_zstd_is_unsupported_and_runs_nothing(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    (content / "Foo.tar.zst").write_bytes(b"\x28\xb5\x2f\xfd" + b"\0" * 64)

    with pytest.raises(InstallError) as caught:
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run
        )

    assert caught.value.message.startswith("Archives .zst non prises en charge")
    assert run.calls == []


def test_extract_payload_threads_cancel_to_tar_listing(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    (content / "Foo.tar.gz").write_bytes(gzip.compress(PLAIN))

    with pytest.raises(InstallCancelled):
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
            is_cancelled=lambda: True,
        )

    assert run.calls == []


# -- audit_tree ----------------------------------------------------------------


def test_audit_tree_counts_and_accepts_normal_content(tmp_path):
    make_app(tmp_path / "root" / "Foo.app")
    os.symlink("Foo.app", tmp_path / "root" / "ln")

    entries, size = installer.audit_tree(tmp_path / "root")

    assert entries == 5 and size == len("v1") + len(
        (tmp_path / "root/Foo.app/Contents/Info.plist").read_bytes()
    )


def test_audit_tree_refuses_fifo(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    os.mkfifo(root / "pipe")

    with pytest.raises(InstallError, match="spéciale"):
        installer.audit_tree(root)


def test_audit_tree_refuses_hardlink_to_outside_but_not_internal(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    root = tmp_path / "root"
    root.mkdir()
    os.link(outside, root / "sneaky")

    with pytest.raises(InstallError, match="lien physique"):
        installer.audit_tree(root)
    installer.audit_tree(root, hardlinks=False)  # (bundle d'un .pkg)

    internal = tmp_path / "internal"
    internal.mkdir()
    (internal / "a").write_text("data")
    os.link(internal / "a", internal / "b")
    assert installer.audit_tree(internal) == (2, 4)  # un inode compté une fois


def test_audit_tree_refuses_unreadable_directory(tmp_path):
    root = tmp_path / "root"
    (root / "locked").mkdir(parents=True)
    (root / "locked" / "hidden").write_text("x")
    (root / "locked").chmod(0)
    try:
        with pytest.raises(InstallError, match="illisible"):
            installer.audit_tree(root)
    finally:
        (root / "locked").chmod(0o700)


# -- priorités et imbrications (tar, zip, dmg, pkg) -------------------------


def pkg_payload_builder(app_name="Foo.app", bid="com.example.app", where="Payload"):
    return lambda dest: make_app(dest / where / app_name, bid=bid)


def pkg_file(directory: Path, name="Foo.pkg") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_bytes(b"xar!" + b"\0" * 96)
    return path


def programs(run):
    return [Path(c[0]).name for c in run.calls]


@needs_tar
def test_priority_dmg_then_pkg_then_zip_then_tar(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    shutil.copy(tar_of_app(tmp_path / "Foo.tar.gz"), content / "Foo.tar.gz")
    shutil.copy(zip_of_app(tmp_path / "Foo.zip"), content / "Foo.zip")
    pkg_file(content)
    (content / "Foo.dmg").write_bytes(b"dmgdata")
    run.dmg_builder = lambda mount: make_app(mount / "Foo.app")
    run.pkg_builder = pkg_payload_builder()

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run
    )
    assert app == tmp_path / "stage" / "dmg" / "Foo.app"
    assert "pkgutil" not in programs(run)

    (content / "Foo.dmg").unlink()
    run2 = FakeRun()
    run2.pkg_builder = pkg_payload_builder()
    app = installer.extract_payload(
        content, ROW, tmp_path / "stage2", tmp_path / "mnt", run=run2
    )
    assert app == tmp_path / "stage2" / "pkg" / "Foo.app"
    assert "tar" not in programs(run2) and "hdiutil" not in programs(run2)

    (content / "Foo.pkg").unlink()
    run3 = FakeRun()
    app = installer.extract_payload(
        content, ROW, tmp_path / "stage3", tmp_path / "mnt", run=run3
    )
    assert app == tmp_path / "stage3" / "zip" / "Foo.app"
    assert "tar" not in programs(run3)

    (content / "Foo.zip").unlink()
    app = extract_real(content, tmp_path)
    assert app == tmp_path / "stage" / "tar" / "Foo.app"


@needs_tar
def test_app_directory_beats_every_archive(tmp_path, run):
    content = tar_content(tmp_path)
    make_app(content / "Foo.app")

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run
    )

    assert app == tmp_path / "stage" / "app" / "Foo.app"
    assert "tar" not in programs(run)


@needs_tar
def test_nested_tar_gz_in_zip(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    wrap_in_zip(content / "Outer.zip", tar_of_app(tmp_path / "Inner.tar.gz"))
    events = []

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
        on_progress=events_of(events),
    )

    assert app == tmp_path / "stage" / "zip" / "nested1" / "Foo.app"
    assert (app / "Contents" / "marker.txt").read_text() == "v1"
    assert events[-1] == ("reextract", 1.0) and ("extract", 1.0) in events


@needs_tar
def test_nested_zip_in_tar_gz(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    inner = zip_of_app(tmp_path / "Inner.zip")
    tar_wrapping(content / "Outer.tar.gz", inner)

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run
    )

    assert app == tmp_path / "stage" / "tar" / "nested1" / "Foo.app"
    assert (app / "Contents" / "marker.txt").read_text() == "v1"


@needs_tar
def test_nested_tar_in_tar(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    inner = tar_of_app(tmp_path / "Inner.tar.xz")
    tar_wrapping(content / "Outer.tar", inner)

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run
    )

    assert app == tmp_path / "stage" / "tar" / "nested1" / "Foo.app"
    # le niveau intermédiaire est supprimé, seul « nested1 » reste
    assert [p.name for p in (tmp_path / "stage" / "tar").iterdir()] == ["nested1"]


@needs_tar
def test_nested_tar_depth_limit(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    level = tar_of_app(tmp_path / "L3.tar")
    for name in ("L2", "L1", "L0b"):
        level = tar_wrapping(tmp_path / f"{name}.tar", level)
    tar_wrapping(content / "L0.tar", level)  # 4 archives : 3 niveaux imbriqués

    with pytest.raises(InstallError, match="imbriquées trop profondes"):
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run
        )

    assert not (tmp_path / "stage" / "tar" / "nested3").exists()


@needs_tar
def test_three_nested_tar_levels_are_accepted(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    level = tar_of_app(tmp_path / "L2.tgz")
    level = tar_wrapping(tmp_path / "L1.tbz2", level)
    tar_wrapping(content / "L0.txz", level)

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run
    )

    assert app == tmp_path / "stage" / "tar" / "nested2" / "Foo.app"


@needs_tar
def test_nested_tar_still_audits_hostile_content(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    evil = hostile_tar(
        tmp_path / "Inner.tar.gz", ("Foo.app/../../x", tarfile.REGTYPE, b"x")
    )
    wrap_in_zip(content / "Outer.zip", evil)

    with pytest.raises(InstallError, match="dangereux"):
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run
        )

    assert not any("-x" in c for c in run.calls if Path(c[0]).name == "tar")


def test_nested_pkg_in_dmg_keeps_image_mounted_until_expanded(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    (content / "Foo.dmg").write_bytes(b"dmgdata")
    run.dmg_builder = lambda mount: pkg_file(mount)
    run.pkg_builder = pkg_payload_builder()
    events = []

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
        on_progress=events_of(events),
    )

    assert app == tmp_path / "stage" / "dmg" / "nested1" / "Foo.app"
    assert len(run.attached) == 1 and len(run.detached) == 1
    order = [(Path(c[0]).name, c[1]) for c in run.calls]
    assert order.index(("hdiutil", "attach")) < order.index(
        ("pkgutil", "--expand-full")
    )
    assert order.index(("pkgutil", "--expand-full")) < order.index(
        ("hdiutil", "detach")
    )
    assert events[-1] == ("reextract", 1.0)
    # l'application copiée existe encore après le démontage ; expanded est parti
    assert (app / "Contents" / "marker.txt").exists()
    assert not (tmp_path / "stage" / "dmg" / "nested1" / "expanded").exists()


def test_nested_pkg_in_zip(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    wrap_in_zip(content / "Outer.zip", pkg_file(tmp_path))
    run.pkg_builder = pkg_payload_builder()

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run
    )

    assert app == tmp_path / "stage" / "zip" / "nested1" / "Foo.app"
    assert [p.name for p in (tmp_path / "stage" / "zip").iterdir()] == ["nested1"]


@needs_tar
def test_nested_pkg_in_tar_gz(tmp_path, run):
    content = tmp_path / "content"
    content.mkdir()
    tar_wrapping(content / "Outer.tar.gz", pkg_file(tmp_path))
    run.pkg_builder = pkg_payload_builder()

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run
    )

    assert app == tmp_path / "stage" / "tar" / "nested1" / "Foo.app"


def test_pkg_with_nested_zip_payload_is_reextracted(tmp_path, run):
    content = pkg_file(tmp_path / "content")
    inner = zip_of_app(tmp_path / "Inner.zip")
    run.pkg_builder = lambda dest: (
        (dest / "Payload").mkdir(), shutil.copy(inner, dest / "Payload" / "Inner.zip")
    )
    events = []

    app = installer.extract_payload(
        content.parent, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
        on_progress=events_of(events),
    )

    assert app == tmp_path / "stage" / "pkg" / "nested1" / "Foo.app"
    assert not (tmp_path / "stage" / "pkg" / "expanded").exists()
    assert events[-1] == ("reextract", 1.0)


def test_pkg_with_useless_nested_archive_still_gives_the_pkg_message(tmp_path, run):
    content = pkg_file(tmp_path / "content")
    junk = write_zip(tmp_path / "data.zip", {"readme.txt": "x"})
    run.pkg_builder = lambda dest: (
        (dest / "Payload").mkdir(), shutil.copy(junk, dest / "Payload" / "data.zip")
    )

    with pytest.raises(InstallError) as caught:
        installer.extract_payload(
            content.parent, ROW, tmp_path / "stage", tmp_path / "mnt", run=run
        )

    assert caught.value.message == installer.PKG_NO_APP_MESSAGE


# -- budget cumulé et espace disque : tar et pkg ------------------------------


@needs_tar
def test_nested_tar_entries_budget_is_cumulative(tmp_path, monkeypatch):
    run = FakeRun()
    content = tmp_path / "content"
    content.mkdir()
    inner = tar_of_app(tmp_path / "Inner.tar.gz")
    inner_entries = installer.validate_tar(inner)
    wrap_in_zip(content / "Outer.zip", inner)
    monkeypatch.setattr(installer, "MAX_ZIP_ENTRIES", inner_entries)

    with pytest.raises(InstallError) as caught:
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run
        )

    assert "au total" in caught.value.message
    assert not any(
        c[0] == "/usr/bin/tar" and "-x" in c for c in run.calls
    )  # refusé avant l'extraction


@needs_tar
def test_nested_tar_bytes_budget_is_cumulative(tmp_path, monkeypatch):
    run = FakeRun()
    content = tmp_path / "content"
    content.mkdir()
    inner = tar_of_app(tmp_path / "Inner.tar.gz")
    declared = {}
    installer.validate_tar(inner, stats=declared)
    wrap_in_zip(content / "Outer.zip", inner)
    monkeypatch.setattr(
        installer, "MAX_ZIP_BYTES", inner.stat().st_size + declared["bytes"] - 1
    )

    with pytest.raises(InstallError) as caught:
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run
        )

    assert "cumulée" in caught.value.message
    assert not any(c[0] == "/usr/bin/tar" and "-x" in c for c in run.calls)


@needs_tar
def test_free_space_is_checked_before_tar_extraction(tmp_path, run):
    content = tar_content(tmp_path)

    with pytest.raises(InstallError) as caught:
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
            disk_usage=lambda p: SimpleNamespace(free=0),
        )

    assert caught.value.message.startswith("Espace disque insuffisant")
    assert not any("-x" in c for c in run.calls)


def test_pkg_requires_three_times_its_size_in_free_space(tmp_path, run):
    content = tmp_path / "content"
    pkg_file(content)  # 100 octets
    run.pkg_builder = pkg_payload_builder()

    with pytest.raises(InstallError) as caught:
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
            disk_usage=lambda p: SimpleNamespace(free=299),
        )

    assert caught.value.message.startswith("Espace disque insuffisant")
    assert "--expand-full" not in [c[1] for c in run.calls if len(c) > 1]

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
        disk_usage=lambda p: SimpleNamespace(free=10**12),
    )
    assert app.name == "Foo.app"


def test_pkg_estimate_is_reserved_in_the_cumulative_budget(tmp_path, monkeypatch, run):
    content = tmp_path / "content"
    content.mkdir()
    pkg = pkg_file(tmp_path)
    wrap_in_zip(content / "Outer.zip", pkg)
    size = pkg.stat().st_size
    # zip (size octets) + estimation du pkg (3 × size) : un octet de trop
    monkeypatch.setattr(installer, "MAX_ZIP_BYTES", size + 3 * size - 1)
    run.pkg_builder = pkg_payload_builder()

    with pytest.raises(InstallError) as caught:
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run
        )

    assert "cumulée" in caught.value.message
    assert not any(c[1:2] == ["--expand-full"] for c in run.calls)


def test_pkg_expanded_tree_is_measured_and_removed_on_excess(tmp_path, monkeypatch, run):
    content = tmp_path / "content"
    pkg = pkg_file(content)
    monkeypatch.setattr(installer, "MAX_ZIP_BYTES", 3 * pkg.stat().st_size + 50)

    def builder(dest):
        make_app(dest / "Payload" / "Foo.app")
        (dest / "Payload" / "big.bin").write_bytes(b"\0" * 5000)

    run.pkg_builder = builder

    with pytest.raises(InstallError, match="excessive"):
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run
        )

    assert not (tmp_path / "stage" / "pkg" / "expanded").exists()
    assert not (tmp_path / "stage" / "pkg" / "Foo.app").exists()


def test_expand_pkg_without_budget_still_caps_the_expanded_size(tmp_path, monkeypatch):
    pkg = pkg_file(tmp_path)
    monkeypatch.setattr(installer, "MAX_ZIP_BYTES", 10)
    run = FakeRun()
    run.pkg_builder = lambda dest: (dest / "Payload").mkdir() or (
        (dest / "Payload" / "big").write_bytes(b"\0" * 100)
    )

    with pytest.raises(InstallError, match="excessif"):
        installer.expand_pkg(pkg, tmp_path / "work", run=run)

    assert not (tmp_path / "work" / "expanded").exists()


# -- .pkg : extraction sans exécuter quoi que ce soit ---------------------------


def pkg_row_content(tmp_path, name="Foo.pkg"):
    content = tmp_path / "content"
    pkg_file(content, name)
    return content


def extract_pkg(tmp_path, run, row=ROW, warnings=None, **kwargs):
    return installer.extract_payload(
        tmp_path / "content", row, tmp_path / "stage", tmp_path / "mnt",
        run=run, warnings=warnings, **kwargs,
    )


def test_pkg_one_app(tmp_path, run):
    pkg_row_content(tmp_path)
    run.pkg_builder = pkg_payload_builder()
    events = []
    warnings = []

    app = extract_pkg(tmp_path, run, warnings=warnings, on_progress=events_of(events))

    assert app == tmp_path / "stage" / "pkg" / "Foo.app"
    assert (app / "Contents" / "marker.txt").read_text() == "v1"
    assert installer.bundle_id(app) == "com.example.app"
    assert not (tmp_path / "stage" / "pkg" / "expanded").exists()
    assert warnings == []
    assert ("extract", 1.0) in events and "reextract" not in [k for k, _ in events]
    expand = [c for c in run.calls if c[:2] == [installer.PKGUTIL, "--expand-full"]]
    assert expand == [[
        installer.PKGUTIL, "--expand-full",
        str(tmp_path / "content" / "Foo.pkg"),
        str(tmp_path / "stage" / "pkg" / "expanded"),
    ]]


def test_pkg_never_runs_installer_or_anything_from_the_package(tmp_path, run):
    pkg_row_content(tmp_path)

    def builder(dest):
        make_app(dest / "Payload" / "Foo.app")
        (dest / "Scripts").mkdir()
        (dest / "Scripts" / "postinstall").write_text("#!/bin/sh\nexit 1\n")
        (dest / "Scripts" / "postinstall").chmod(0o755)

    run.pkg_builder = builder

    extract_pkg(tmp_path, run)

    assert set(programs(run)) <= {"pkgutil", "ditto"}
    for call in run.calls:
        assert all("postinstall" not in part for part in call)
        assert "installer" not in call[0] and "sudo" not in call[0]
        assert "-pkg" not in call


@pytest.mark.parametrize(
    "where", ["Payload", "Payload/Applications", "Comp.pkg/Payload",
              "Contents/Packages/Comp.pkg/Payload/Applications"],
)
def test_pkg_finds_the_app_in_every_payload_layout(tmp_path, run, where):
    pkg_row_content(tmp_path)
    run.pkg_builder = pkg_payload_builder(where=where)

    app = extract_pkg(tmp_path, run)

    assert app == tmp_path / "stage" / "pkg" / "Foo.app"


def test_pkg_app_depth_is_bounded(tmp_path, run):
    pkg_row_content(tmp_path)
    deep = "Payload/" + "/".join(f"d{i}" for i in range(8))
    run.pkg_builder = pkg_payload_builder(where=deep)

    with pytest.raises(InstallError) as caught:
        extract_pkg(tmp_path, run)

    assert caught.value.message == installer.PKG_NO_APP_MESSAGE


def test_pkg_with_several_apps_selects_by_bundle_id_and_warns(tmp_path, run):
    pkg_row_content(tmp_path)

    def builder(dest):
        make_app(dest / "Payload" / "Helper.app", bid="com.example.helper")
        make_app(dest / "Payload" / "Foo.app", bid="com.example.app")

    run.pkg_builder = builder
    warnings = []

    app = extract_pkg(tmp_path, run, warnings=warnings)

    assert app.name == "Foo.app" and installer.bundle_id(app) == "com.example.app"
    assert warnings == [
        "Plusieurs applications dans le paquet : « Foo.app » a été retenue."
    ]


def test_pkg_with_several_apps_across_components_selects_by_name(tmp_path, run):
    pkg_row_content(tmp_path)

    def builder(dest):
        make_app(dest / "A.pkg" / "Payload" / "Helper.app", bid="x.helper")
        make_app(dest / "B.pkg" / "Payload" / "Foo.app", bid="x.foo")

    run.pkg_builder = builder
    warnings = []

    app = extract_pkg(
        tmp_path, run, row={"name": "Foo"}, warnings=warnings
    )

    assert app.name == "Foo.app"
    assert any("« Foo.app » a été retenue" in w for w in warnings)


def test_pkg_with_ambiguous_apps_is_refused(tmp_path, run):
    pkg_row_content(tmp_path)

    def builder(dest):
        make_app(dest / "Payload" / "One.app", bid="x.one")
        make_app(dest / "Payload" / "Two.app", bid="x.two")

    run.pkg_builder = builder

    with pytest.raises(InstallError, match="Plusieurs applications"):
        extract_pkg(tmp_path, run, row={"name": "Foo"})

    # le contenu développé est libéré même en cas de refus
    assert not (tmp_path / "stage" / "pkg" / "expanded").exists()


def test_pkg_with_other_bundle_id_is_refused(tmp_path, run):
    pkg_row_content(tmp_path)
    run.pkg_builder = pkg_payload_builder(bid="com.other.thing")

    with pytest.raises(InstallError, match="ne correspond pas"):
        extract_pkg(tmp_path, run)


def test_pkg_without_app_gives_the_clear_message(tmp_path, run):
    pkg_row_content(tmp_path)

    def builder(dest):
        (dest / "Payload" / "usr" / "local" / "bin").mkdir(parents=True)
        (dest / "Payload" / "usr" / "local" / "bin" / "tool").write_text("x")

    run.pkg_builder = builder

    with pytest.raises(InstallError) as caught:
        extract_pkg(tmp_path, run)

    assert caught.value.message == (
        "Ce paquet .pkg n'installe pas d'application (.app) : les outils en "
        "ligne de commande, pilotes et extensions système ne sont pas pris en "
        "charge automatiquement. Ouvre le paquet manuellement."
    )
    assert caught.value.stage == "extract"


def test_pkg_scripts_present_adds_a_warning(tmp_path, run):
    pkg_row_content(tmp_path)

    def builder(dest):
        make_app(dest / "Payload" / "Foo.app")
        (dest / "Scripts").mkdir()
        (dest / "Scripts" / "preinstall").write_text("x")

    run.pkg_builder = builder
    warnings = []

    extract_pkg(tmp_path, run, warnings=warnings)

    assert warnings == [
        "Les scripts d'installation du paquet n'ont pas été exécutés "
        "(extraction sans privilèges)."
    ]


def test_pkg_empty_scripts_directory_is_not_a_warning(tmp_path, run):
    pkg_row_content(tmp_path)

    def builder(dest):
        make_app(dest / "C.pkg" / "Payload" / "Foo.app")
        (dest / "C.pkg" / "Scripts").mkdir()

    run.pkg_builder = builder
    warnings = []

    extract_pkg(tmp_path, run, warnings=warnings)

    assert warnings == []


def test_pkg_warnings_are_optional_and_deduplicated(tmp_path, run):
    pkg_row_content(tmp_path)

    def builder(dest):
        make_app(dest / "A.pkg" / "Payload" / "Foo.app")
        for comp in ("A.pkg", "B.pkg"):
            (dest / comp / "Scripts").mkdir(parents=True, exist_ok=True)
            (dest / comp / "Scripts" / "postinstall").write_text("x")

    run.pkg_builder = builder
    app = extract_pkg(tmp_path, run)  # warnings=None : aucun effet de bord
    assert app.name == "Foo.app"

    run2 = FakeRun()
    run2.pkg_builder = builder
    warnings = ["déjà là"]
    installer.extract_payload(
        tmp_path / "content", ROW, tmp_path / "stage2", tmp_path / "mnt",
        run=run2, warnings=warnings,
    )
    assert warnings == ["déjà là", installer.PKG_SCRIPTS_WARNING]


@pytest.mark.parametrize(
    "signature, warned",
    [
        (done(1, b'Package "Foo.pkg":\n   Status: no signature\n'), True),
        (done(0, b"Package:\n   Status: signed by a certificate that is not trusted\n"), True),
        (done(1, b"", b"boom"), True),
        (done(0, b"Package:\n   Status: signed by a developer certificate\n"), False),
        (done(0, b""), False),
    ],
)
def test_pkg_signature_warning_only_when_untrusted(tmp_path, run, signature, warned):
    pkg_row_content(tmp_path)
    run.pkg_builder = pkg_payload_builder()
    run.pkg_signature = signature
    warnings = []

    app = extract_pkg(tmp_path, run, warnings=warnings)

    assert app.name == "Foo.app"  # jamais bloquant
    assert (installer.PKG_SIGNATURE_WARNING in warnings) is warned


@pytest.mark.parametrize(
    "failure",
    [OSError("pkgutil introuvable"), subprocess.TimeoutExpired("pkgutil", 60)],
)
def test_pkg_signature_check_failure_is_not_fatal(tmp_path, run, failure, caplog):
    pkg_row_content(tmp_path)
    run.pkg_builder = pkg_payload_builder()
    run.pkg_signature = failure
    warnings = []

    with caplog.at_level(logging.INFO):
        app = extract_pkg(tmp_path, run, warnings=warnings)

    assert app.name == "Foo.app" and warnings == []
    assert "non vérifiable" in caplog.text


def test_pkg_expand_failure_message(tmp_path, run):
    pkg_row_content(tmp_path)
    run.pkg_expand = done(1, stderr=b"Could not unarchive Foo.pkg")

    with pytest.raises(InstallError) as caught:
        extract_pkg(tmp_path, run)

    assert caught.value.message.startswith("Décompression du paquet .pkg a échoué")
    assert "Could not unarchive" in caught.value.message
    assert not (tmp_path / "stage" / "pkg" / "expanded").exists()


def test_pkg_expand_timeout_message(tmp_path):
    pkg_row_content(tmp_path)

    def slow(cmd, **kwargs):
        if cmd[1] == "--check-signature":
            return done()
        raise subprocess.TimeoutExpired(cmd, 1)

    with pytest.raises(InstallError, match="délai"):
        extract_pkg(tmp_path, slow)


def test_expand_pkg_refuses_an_existing_destination(tmp_path, run):
    pkg = pkg_file(tmp_path)
    (tmp_path / "work" / "expanded").mkdir(parents=True)

    with pytest.raises(InstallError, match="déjà utilisé"):
        installer.expand_pkg(pkg, tmp_path / "work", run=run)

    assert run.calls == []


def test_expand_pkg_returns_the_expanded_directory(tmp_path, run):
    pkg = pkg_file(tmp_path)
    run.pkg_builder = pkg_payload_builder()

    expanded = installer.expand_pkg(pkg, tmp_path / "work", run=run)

    assert expanded == tmp_path / "work" / "expanded"
    assert (expanded / "Payload" / "Foo.app").is_dir()


def test_pkg_cancel_before_any_command(tmp_path, run):
    pkg_row_content(tmp_path)

    with pytest.raises(InstallCancelled):
        extract_pkg(tmp_path, run, is_cancelled=lambda: True)

    assert run.calls == []


def test_pkg_cancel_is_threaded_to_expand_and_copy(tmp_path, run):
    pkg_row_content(tmp_path)
    run.pkg_builder = pkg_payload_builder()
    flag = {"cancel": False}
    run.on_signature = lambda: flag.update(cancel=True)  # après la signature

    with pytest.raises(InstallCancelled):
        extract_pkg(tmp_path, run, is_cancelled=lambda: flag["cancel"])

    assert [c[1] for c in run.calls] == ["--check-signature"]


def test_pkg_cancel_during_copy_is_threaded(tmp_path, run):
    pkg_row_content(tmp_path)
    run.pkg_builder = pkg_payload_builder()
    state = {"calls": 0}

    def cancelled():
        state["calls"] += 1
        return len([c for c in run.calls if c[1:2] == ["--expand-full"]]) == 1

    with pytest.raises(InstallCancelled):
        extract_pkg(tmp_path, run, is_cancelled=cancelled)

    assert "ditto" not in programs(run)  # la copie n'a pas démarré


def test_pkg_symlink_leaving_the_bundle_is_refused(tmp_path, run):
    pkg_row_content(tmp_path)

    def builder(dest):
        app = make_app(dest / "Payload" / "Foo.app")
        os.symlink("/etc/passwd", app / "Contents" / "evil")

    run.pkg_builder = builder

    with pytest.raises(InstallError, match="lien symbolique"):
        extract_pkg(tmp_path, run)

    assert "ditto" not in programs(run)


def test_pkg_special_file_in_the_bundle_is_refused(tmp_path, run):
    pkg_row_content(tmp_path)

    def builder(dest):
        app = make_app(dest / "Payload" / "Foo.app")
        os.mkfifo(app / "Contents" / "pipe")

    run.pkg_builder = builder

    with pytest.raises(InstallError, match="spéciale"):
        extract_pkg(tmp_path, run)


def test_pkg_internal_symlink_in_the_bundle_is_accepted(tmp_path, run):
    pkg_row_content(tmp_path)

    def builder(dest):
        app = make_app(dest / "Payload" / "Foo.app")
        os.symlink("marker.txt", app / "Contents" / "ok")

    run.pkg_builder = builder

    app = extract_pkg(tmp_path, run)

    assert os.readlink(app / "Contents" / "ok") == "marker.txt"


# -- .pkg en dossier (ancien format) ------------------------------------------


def test_bundle_style_pkg_with_an_app_inside(tmp_path, run):
    content = tmp_path / "content"
    make_app(content / "Old.pkg" / "Contents" / "Resources" / "Foo.app")

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run
    )

    assert app == tmp_path / "stage" / "pkg" / "Foo.app"
    assert "pkgutil" not in programs(run)  # rien à développer


def test_bundle_style_pkg_scripts_are_reported_not_run(tmp_path, run):
    content = tmp_path / "content"
    make_app(content / "Old.pkg" / "Contents" / "Resources" / "Foo.app")
    (content / "Old.pkg" / "Contents" / "Resources" / "postflight").write_text("x")
    warnings = []

    installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run,
        warnings=warnings,
    )

    assert warnings == [installer.PKG_SCRIPTS_WARNING]
    assert not any("postflight" in part for c in run.calls for part in c)


def test_bundle_style_pkg_without_app_is_the_clear_error(tmp_path, run):
    content = tmp_path / "content"
    (content / "Old.pkg" / "Contents").mkdir(parents=True)
    (content / "Old.pkg" / "Contents" / "Archive.pax.gz").write_bytes(b"x")

    with pytest.raises(InstallError) as caught:
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run
        )

    assert caught.value.message == installer.PKG_NO_APP_MESSAGE


# -- journal riche ------------------------------------------------------------


@needs_tar
def test_tar_extraction_is_logged_without_leaking_paths(tmp_path, caplog):
    content = tar_content(tmp_path)

    with caplog.at_level(logging.DEBUG):
        extract_real(content, tmp_path)

    text = caplog.text
    for expected in ("Archive tar", "validée", "entrées", "Extraction tar",
                     "Bundle retenu", "com.example.app", "Niveau 0", " s"):
        assert expected in text
    assert "Foo.tar.gz" in text
    assert str(tmp_path) not in text  # seulement des noms de base


def test_pkg_extraction_is_logged(tmp_path, run, caplog):
    pkg_row_content(tmp_path)

    def builder(dest):
        make_app(dest / "Payload" / "Foo.app")
        (dest / "Scripts").mkdir()
        (dest / "Scripts" / "postinstall").write_text("x")

    run.pkg_builder = builder
    run.pkg_signature = done(1, b"Package:\n   Status: no signature\n")

    with caplog.at_level(logging.INFO):
        extract_pkg(tmp_path, run)

    text = caplog.text
    for expected in ("pkgutil --expand-full Foo.pkg", "Paquet développé",
                     "1 application(s)", "Bundle retenu", "com.example.app",
                     "Signature du paquet Foo.pkg", "n'ont pas été exécutés"):
        assert expected in text
    levels = {r.levelname for r in caplog.records
              if "n'ont pas été exécutés" in r.getMessage()}
    assert levels == {"WARNING"}


def test_zip_and_dmg_branches_are_logged_too(tmp_path, run, caplog):
    content = tmp_path / "content"
    content.mkdir()
    shutil.copy(zip_of_app(tmp_path / "Foo.zip"), content / "Foo.zip")

    with caplog.at_level(logging.INFO):
        installer.extract_payload(
            content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run
        )

    assert "Extraction zip" in caplog.text and "Foo.zip" in caplog.text
    assert "Bundle retenu" in caplog.text


# -- vrais outils : pkgbuild / pkgutil ---------------------------------------


def real_pkg(path: Path, apps=("Foo.app",), location="/Applications",
             scripts=False, bid="com.example.app", payload_file=None) -> Path:
    root = path.parent / f".{path.stem}-root"
    for name in apps:
        make_app(root / name, bid=bid if name == "Foo.app" else f"x.{name}")
    if payload_file:
        (root / payload_file).parent.mkdir(parents=True, exist_ok=True)
        (root / payload_file).write_text("x")
    command = [
        PKGBUILD_BIN, "--root", str(root), "--identifier", "com.example.pkg",
        "--version", "1", "--install-location", location,
    ]
    if scripts:
        folder = path.parent / f".{path.stem}-scripts"
        folder.mkdir()
        (folder / "postinstall").write_text("#!/bin/sh\nexit 0\n")
        (folder / "postinstall").chmod(0o755)
        command += ["--scripts", str(folder)]
    subprocess.run(command + [str(path)], check=True, capture_output=True)
    return path


@needs_pkgtools
def test_real_pkg_with_one_app(tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    real_pkg(content / "Foo.pkg")
    warnings = []

    app = extract_real(content, tmp_path, warnings=warnings)

    assert app == tmp_path / "stage" / "pkg" / "Foo.app"
    assert (app / "Contents" / "marker.txt").read_text() == "v1"
    assert installer.bundle_id(app) == "com.example.app"
    assert not (tmp_path / "stage" / "pkg" / "expanded").exists()
    # non signé : avertissement, mais jamais bloquant
    assert installer.PKG_SIGNATURE_WARNING in warnings
    assert installer.PKG_SCRIPTS_WARNING not in warnings


@needs_pkgtools
def test_real_pkg_with_scripts_warns_and_runs_nothing(tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    real_pkg(content / "Foo.pkg", scripts=True)
    warnings = []

    app = extract_real(content, tmp_path, warnings=warnings)

    assert app.name == "Foo.app"
    assert installer.PKG_SCRIPTS_WARNING in warnings


@needs_pkgtools
def test_real_pkg_install_location_root_nests_the_app(tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    root = tmp_path / "proot"
    make_app(root / "Applications" / "Foo.app")
    subprocess.run(
        [PKGBUILD_BIN, "--root", str(root), "--identifier", "x.y",
         "--version", "1", "--install-location", "/", str(content / "Foo.pkg")],
        check=True, capture_output=True,
    )

    app = extract_real(content, tmp_path)

    assert app == tmp_path / "stage" / "pkg" / "Foo.app"


@needs_pkgtools
def test_real_pkg_without_app_is_the_clear_error(tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    real_pkg(content / "Tool.pkg", apps=(), payload_file="usr/local/bin/tool",
             location="/")

    with pytest.raises(InstallError) as caught:
        extract_real(content, tmp_path)

    assert caught.value.message == installer.PKG_NO_APP_MESSAGE
    assert not (tmp_path / "stage" / "pkg" / "expanded").exists()


@needs_pkgtools
def test_real_pkg_with_several_apps_uses_the_bundle_id(tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    real_pkg(content / "Foo.pkg", apps=("Foo.app", "Helper.app"))
    warnings = []

    app = extract_real(content, tmp_path, warnings=warnings)

    assert app.name == "Foo.app"
    assert "Plusieurs applications dans le paquet : « Foo.app » a été retenue." in warnings


@needs_pkgtools
def test_real_pkg_garbage_is_a_french_error(tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    (content / "Foo.pkg").write_bytes(b"xar!" + b"\0" * 64)

    with pytest.raises(InstallError, match="Décompression du paquet .pkg a échoué"):
        extract_real(content, tmp_path)

    assert not (tmp_path / "stage" / "pkg" / "expanded").exists()


@needs_pkgtools
def test_real_distribution_pkg_with_productbuild(tmp_path):
    if not os.path.exists("/usr/bin/productbuild"):
        pytest.skip("productbuild absent")
    content = tmp_path / "content"
    content.mkdir()
    component = real_pkg(tmp_path / "Comp.pkg")
    subprocess.run(
        ["/usr/bin/productbuild", "--package", str(component),
         str(content / "Foo.pkg")],
        check=True, capture_output=True,
    )

    app = extract_real(content, tmp_path)

    assert app == tmp_path / "stage" / "pkg" / "Foo.app"


@needs_pkgtools
@needs_tar
def test_real_pkg_inside_a_tar_gz(tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    pkg = real_pkg(tmp_path / "Foo.pkg")
    tar_wrapping(content / "Foo.tar.gz", pkg)

    app = extract_real(content, tmp_path)

    assert app == tmp_path / "stage" / "tar" / "nested1" / "Foo.app"


# ==========================================================================
# Corrections de la revue QA : tar (ACL, AppleDouble, listing), rmtree, pkg
# ==========================================================================


def has_acl(path) -> bool:
    out = subprocess.run(
        ["/bin/ls", "-led", str(path)], capture_output=True, text=True
    ).stdout
    return any(
        line.lstrip()[:1].isdigit() and ":" in line.split(None, 1)[0]
        for line in out.splitlines()[1:]
    )


def acl_tar(tmp_path):
    """tar -czf d'un bundle dont un fichier porte une ACL « allow write »."""
    source = make_app(tmp_path / "src" / "Foo.app")
    marked = source / "Contents" / "marker.txt"
    added = subprocess.run(
        ["/bin/chmod", "+a", "everyone allow write,delete", str(marked)],
        capture_output=True,
    )
    if added.returncode != 0 or not has_acl(marked):
        pytest.skip("ACL indisponibles sur ce volume")
    archive = tmp_path / "acl.tar.gz"
    subprocess.run(
        [TAR_BIN, "-czf", str(archive), "-C", str(tmp_path / "src"), "Foo.app"],
        check=True, capture_output=True,
    )
    return archive


@needs_tar
def test_extract_tar_never_restores_acls_from_apple_double(tmp_path):
    archive = acl_tar(tmp_path)
    # témoin : sans nos options, bsdtar rétablit bien l'ACL via « ._ »
    control = tmp_path / "control"
    control.mkdir()
    subprocess.run(
        [TAR_BIN, "-x", "--no-acls", "-f", str(archive), "-C", str(control)],
        check=True, capture_output=True,
    )
    assert has_acl(control / "Foo.app" / "Contents" / "marker.txt")

    out = installer.extract_tar(archive, tmp_path / "out")

    for path in out.rglob("*"):
        assert not has_acl(path), path
    assert not [p for p in out.rglob("._*")]
    installer.remove_tree(out)  # supprimable sans PermissionError
    assert not out.exists()
    shutil.rmtree(control, ignore_errors=True)


def signed_app(tmp_path) -> Path | None:
    app = make_app(tmp_path / "src" / "Sig.app", bid="com.example.sig")
    macos = app / "Contents" / "MacOS"
    macos.mkdir()
    shutil.copy("/usr/bin/true", macos / "Sig")
    plist = app / "Contents" / "Info.plist"
    with plist.open("wb") as handle:
        plistlib.dump(
            {"CFBundleIdentifier": "com.example.sig",
             "CFBundleExecutable": "Sig", "CFBundlePackageType": "APPL"},
            handle,
        )
    (app / "Contents" / "marker.txt").unlink()
    signed = subprocess.run(
        ["/usr/bin/codesign", "-s", "-", "--force", str(app)],
        capture_output=True,
    )
    return app if signed.returncode == 0 else None


@needs_tar
def test_extract_tar_keeps_a_real_signature_valid(tmp_path):
    if not os.path.exists("/usr/bin/codesign"):
        pytest.skip("codesign absent")
    app = signed_app(tmp_path)
    if app is None:
        pytest.skip("signature ad hoc impossible")
    subprocess.run(  # xattr + ACL après signature : vont dans des « ._ »
        ["/usr/bin/xattr", "-w", "com.example.note", "x",
         str(app / "Contents" / "Info.plist")], capture_output=True,
    )
    subprocess.run(
        ["/bin/chmod", "+a", "everyone allow write",
         str(app / "Contents" / "Info.plist")], capture_output=True,
    )
    archive = tmp_path / "sig.tar.gz"
    subprocess.run(
        [TAR_BIN, "-czf", str(archive), "-C", str(app.parent), app.name],
        check=True, capture_output=True,
    )
    verify = ["/usr/bin/codesign", "--verify", "--strict", "--deep"]
    source = subprocess.run(verify + [str(app)], capture_output=True)

    out = installer.extract_tar(archive, tmp_path / "out")

    extracted = subprocess.run(
        verify + [str(out / "Sig.app")], capture_output=True
    )
    assert source.returncode == 0
    assert extracted.returncode == source.returncode
    assert not has_acl(out / "Sig.app" / "Contents" / "Info.plist")


def test_tar_listings_do_not_merge_apple_double(tmp_path):
    archive = tmp_path / "a.tar"
    archive.write_bytes(b"x")
    run = FakeRun()
    run._tar = lambda cmd, kwargs: done(0, b"")

    installer.validate_tar(archive, run=run)

    for call in run.calls:
        assert call[-2:] == ["--options", "!mac-ext"]
    assert "--numeric-owner" in run.calls[0]


def apple_double_tar(path: Path, size: int) -> Path:
    with tarfile.open(path, "w:gz", format=tarfile.PAX_FORMAT) as archive:
        add_member(archive, "._f", data=b"\0" * size)
        add_member(archive, "f", data=b"x")
    return path


@needs_tar
def test_validate_tar_counts_apple_double_entries(tmp_path):
    archive = apple_double_tar(tmp_path / "a.tar.gz", 5000)
    stats = {}

    count = installer.validate_tar(archive, stats=stats)

    # bsdtar fusionnait « ._f » dans « f » : 1 entrée de 1 octet seulement
    assert count == 2 and stats == {"entries": 2, "bytes": 5001}


@needs_tar
def test_validate_tar_budget_sees_a_huge_apple_double_entry(tmp_path):
    archive = apple_double_tar(tmp_path / "big.tar.gz", 20 * 2**20)

    with pytest.raises(InstallError, match="taille décompressée excessive"):
        installer.validate_tar(archive, max_bytes=10 * 2**20)
    with pytest.raises(InstallError, match="compression"):
        installer.validate_tar(archive, max_ratio=10)


@needs_tar
def test_extract_tar_drops_the_apple_double_entry(tmp_path):
    archive = apple_double_tar(tmp_path / "a.tar.gz", 5000)

    out = installer.extract_tar(archive, tmp_path / "out")

    assert sorted(p.name for p in out.iterdir()) == ["f"]


@needs_tar
def test_extract_tar_budget_counts_apple_double_bytes(tmp_path):
    archive = apple_double_tar(tmp_path / "a.tar.gz", 5000)
    budget = installer._ExtractBudget(max_bytes=4000)

    with pytest.raises(InstallError, match="cumulée"):
        installer.extract_tar(archive, tmp_path / "out", budget=budget)

    assert not (tmp_path / "out").exists()


# -- validate_tar : noms pathologiques, annulation, uname piégé ---------------


@needs_tar
def test_validate_tar_rejects_a_giant_name_instantly(tmp_path):
    name = "/".join(["a"] * 30_000)  # ~60 Ko, 30 000 composantes
    archive = hostile_tar(tmp_path / "deep.tar.gz", (name,))
    started = time.monotonic()

    with pytest.raises(InstallError, match="trop long"):
        installer.validate_tar(archive)

    assert time.monotonic() - started < 2


@needs_tar
def test_validate_tar_rejects_too_deep_paths(tmp_path):
    name = "/".join(["d"] * (installer.TAR_MAX_DEPTH + 5))
    assert len(name) < installer.TAR_MAX_NAME_BYTES
    archive = hostile_tar(tmp_path / "deep.tar.gz", (name,))

    with pytest.raises(InstallError, match="trop profond"):
        installer.validate_tar(archive)


def test_validate_tar_rejects_too_long_link_targets(tmp_path):
    archive = tmp_path / "a.tar"
    archive.write_bytes(b"x")
    target = "t" * 2000
    long_lines = [
        "lrwxr-xr-x  0 0  0       0 Dec  1 20:24 l -> " + target
    ]

    with pytest.raises(InstallError, match="trop long"):
        installer.validate_tar(
            archive, run=listing_run(long_lines, ["l"])
        )


def test_validate_tar_is_cancellable_mid_parse(tmp_path):
    archive = tmp_path / "a.tar"
    archive.write_bytes(b"x")
    count = 3 * installer.TAR_CANCEL_EVERY
    names = [f"d/f{i}" for i in range(count)]
    longs = [LONG_OK.format(n) for n in names]
    longs[installer.TAR_CANCEL_EVERY + 5] = "ligne invalide"  # jamais atteinte
    calls = [0]

    def cancel():
        calls[0] += 1
        return calls[0] > 3  # 2 listings, puis la 1re ligne, puis la 501e

    with pytest.raises(InstallCancelled):
        installer.validate_tar(
            archive, run=listing_run(longs, names), is_cancelled=cancel
        )


def test_validate_tar_prefix_walk_is_linear(tmp_path):
    archive = tmp_path / "a.tar"
    archive.write_bytes(b"x")
    names = ["/".join(["a"] * 60) + f"/f{i}" for i in range(2000)]
    longs = [LONG_OK.format(n) for n in names]
    started = time.monotonic()

    assert installer.validate_tar(
        archive, run=listing_run(longs, names)
    ) == 2000

    assert time.monotonic() - started < 5


@pytest.mark.parametrize(
    "line, name",
    [
        # propriétaire numérique : un uname piégé ne peut plus apparaître
        ("lrwxr-xr-x  0 0  0       0 Dec  1 20:24 l -> /etc/passwd", "l"),
        ("lrwxr-xr-x  0 0  0       0 Dec  1 20:24 a -> b -> /etc/passwd", "a -> b"),
    ],
)
def test_validate_tar_link_split_is_exact(tmp_path, line, name):
    archive = tmp_path / "a.tar"
    archive.write_bytes(b"x")

    with pytest.raises(InstallError, match="absolu"):
        installer.validate_tar(archive, run=listing_run([line], [name]))


def test_validate_tar_refuses_a_forged_owner_column(tmp_path):
    """« uname » contenant « f -> y » : la colonne n'est plus numérique."""
    archive = tmp_path / "a.tar"
    archive.write_bytes(b"x")
    line = "lrwxr-xr-x  0 evil l -> x  0       0 Dec  1 20:24 l -> /etc/passwd"

    with pytest.raises(InstallError, match="illisible"):
        installer.validate_tar(archive, run=listing_run([line], ["l"]))


@needs_tar
def test_validate_tar_real_forged_uname_cannot_hide_an_absolute_link(tmp_path):
    path = tmp_path / "a.tar"
    with tarfile.open(path, "w", format=tarfile.GNU_FORMAT) as archive:
        info = tarfile.TarInfo("f")
        info.size = 1
        info.uname = " f -> y"
        archive.addfile(info, io.BytesIO(b"x"))
        link = tarfile.TarInfo("l")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        link.uname = "zz l -> "
        archive.addfile(link)

    with pytest.raises(InstallError, match="absolu"):
        installer.validate_tar(path)


# -- suppression d'arbres de mode 000 (Python 3.12) --------------------------


def locked_tree(root: Path) -> Path:
    deep = root / "A.app" / "sub" / "inner"
    deep.mkdir(parents=True)
    (deep / "f").write_text("x")
    (root / "A.app" / "ro").mkdir()
    for folder in (deep, deep.parent, root / "A.app" / "ro"):
        folder.chmod(0o000)
    return root


def test_rmtree_removes_mode_000_directories(tmp_path):
    tree = locked_tree(tmp_path / "tree")

    installer._rmtree(tree)

    assert not tree.exists()


def test_rmtree_raises_oserror_not_typeerror_for_missing_path(tmp_path):
    with pytest.raises(OSError):
        installer.remove_tree(tmp_path / "absent")


@needs_tar
def test_extract_tar_mode_000_directory_is_an_install_error(tmp_path):
    archive = tmp_path / "a.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        top = tarfile.TarInfo("A.app")
        top.type = tarfile.DIRTYPE
        top.mode = 0o755
        tar.addfile(top)
        sub = tarfile.TarInfo("A.app/sub")
        sub.type = tarfile.DIRTYPE
        sub.mode = 0o000
        tar.addfile(sub)
        add_member(tar, "A.app/sub/f", data=b"x")

    with pytest.raises(InstallError, match="illisible"):
        installer.extract_tar(archive, tmp_path / "out")

    assert not (tmp_path / "out").exists()  # nettoyé malgré le mode 000


def test_replace_app_removes_an_old_app_holding_a_000_directory(
    tmp_path, apps_dir, run
):
    old = make_app(apps_dir / "Foo.app", marker="old")
    (old / "Contents" / "locked" / "in").mkdir(parents=True)
    (old / "Contents" / "locked" / "in").chmod(0o000)
    (old / "Contents" / "locked").chmod(0o000)
    staged = make_app(tmp_path / "stage" / "Foo.app", marker="new")

    warnings = installer.replace_app(staged, old, run=run)

    assert warnings == []
    assert (old / "Contents" / "marker.txt").read_text() == "new"
    assert residues(apps_dir) == []


def test_replace_app_cleanup_failure_never_turns_into_an_error(
    tmp_path, apps_dir, run, monkeypatch
):
    old = make_app(apps_dir / "Foo.app", marker="old")
    staged = make_app(tmp_path / "stage" / "Foo.app", marker="new")

    def boom(path):
        raise TypeError("onerror")

    monkeypatch.setattr(installer, "_rmtree", boom)

    warnings = installer.replace_app(staged, old, run=run)

    assert (old / "Contents" / "marker.txt").read_text() == "new"
    assert len(warnings) == 1 and "sauvegarde conservée" in warnings[0]
    assert len(residues(apps_dir)) == 1  # l'ancienne version reste récupérable


# -- pkg : plafonds pendant l'expansion, budget compté une fois --------------


def fake_pkgutil(tmp_path, body: str, monkeypatch) -> None:
    script = tmp_path / "fakepkgutil.sh"
    script.write_text("#!/bin/sh\n" + body + "\n")
    script.chmod(0o755)
    monkeypatch.setattr(installer, "PKGUTIL", str(script))
    monkeypatch.setattr(installer, "PKG_WATCH_INTERVAL", 0)


GROWING_BODY = (
    'mkdir "$3"; i=0\n'
    'while [ $i -lt 60 ]; do\n'
    '  /usr/bin/head -c 1000000 /dev/zero > "$3/f$i"; i=$((i+1)); sleep 0.1\n'
    'done'
)


def test_expand_pkg_aborts_a_runaway_expansion_by_ratio(tmp_path, monkeypatch):
    fake_pkgutil(tmp_path, GROWING_BODY, monkeypatch)
    pkg = pkg_file(tmp_path / "in")  # ~100 octets : ratio absurde dès 10 Mo
    started = time.monotonic()

    with pytest.raises(InstallError, match="compression"):
        installer.expand_pkg(pkg, tmp_path / "work")

    assert time.monotonic() - started < 5  # pkgutil arrêté bien avant 6 s
    assert not (tmp_path / "work" / "expanded").exists()


def test_expand_pkg_aborts_when_the_byte_cap_is_crossed(tmp_path, monkeypatch):
    fake_pkgutil(tmp_path, GROWING_BODY, monkeypatch)
    pkg = tmp_path / "Big.pkg"
    pkg.write_bytes(b"xar!" + b"\0" * (30 * 2**20))  # ratio tolérable
    budget = installer._ExtractBudget(max_bytes=3_000_000)  # 3 Mo avant refus
    monkeypatch.setattr(installer, "PKG_ESTIMATE_FACTOR", 0)
    started = time.monotonic()

    with pytest.raises(InstallError, match="excessif"):
        installer.expand_pkg(pkg, tmp_path / "work", budget=budget)

    assert time.monotonic() - started < 5
    assert not (tmp_path / "work" / "expanded").exists()


def test_expand_pkg_aborts_when_free_disk_drops_under_margin(
    tmp_path, monkeypatch
):
    fake_pkgutil(tmp_path, GROWING_BODY, monkeypatch)
    pkg = tmp_path / "Big.pkg"
    pkg.write_bytes(b"xar!" + b"\0" * (30 * 2**20))
    budget = installer._ExtractBudget(
        disk_usage=lambda _p: SimpleNamespace(free=2**20)
    )
    monkeypatch.setattr(installer, "PKG_ESTIMATE_FACTOR", 0)

    with pytest.raises(InstallError, match="Espace disque insuffisant"):
        installer.expand_pkg(pkg, tmp_path / "work", budget=budget)

    assert not (tmp_path / "work" / "expanded").exists()


def test_expand_pkg_is_cancellable_while_running(tmp_path, monkeypatch):
    fake_pkgutil(tmp_path, GROWING_BODY, monkeypatch)
    pkg = tmp_path / "Big.pkg"
    pkg.write_bytes(b"xar!" + b"\0" * (30 * 2**20))
    started = time.monotonic()

    def cancelled():
        return time.monotonic() - started > 0.4

    with pytest.raises(InstallCancelled):
        installer.expand_pkg(pkg, tmp_path / "work", is_cancelled=cancelled)

    assert not (tmp_path / "work" / "expanded").exists()


def test_expand_pkg_accepts_a_reasonable_expansion(tmp_path, monkeypatch):
    fake_pkgutil(
        tmp_path,
        'mkdir "$3"; /usr/bin/head -c 200000 /dev/zero > "$3/f"',
        monkeypatch,
    )
    pkg = tmp_path / "Ok.pkg"
    pkg.write_bytes(b"xar!" + b"\0" * 100_000)

    expanded = installer.expand_pkg(pkg, tmp_path / "work")

    assert (expanded / "f").stat().st_size == 200_000


def test_pkg_budget_is_not_counted_twice(tmp_path, monkeypatch):
    run = FakeRun()
    run.pkg_builder = lambda dest: (
        make_app(dest / "Payload" / "Foo.app", marker="x" * 5000)
    )
    content = tmp_path / "content"
    pkg_file(content)
    size = 5000 + len(
        (make_app(tmp_path / "ref" / "Foo.app") / "Contents" / "Info.plist")
        .read_bytes()
    )
    # plafond : un peu plus qu'UNE copie du bundle, moins que deux
    monkeypatch.setattr(installer, "MAX_ZIP_BYTES", size + 500)

    app = installer.extract_payload(
        content, ROW, tmp_path / "stage", tmp_path / "mnt", run=run
    )

    assert app == tmp_path / "stage" / "pkg" / "Foo.app"


def test_budget_release_tree_is_idempotent(tmp_path):
    budget = installer._ExtractBudget()
    budget.charge_tree(tmp_path / "e", 4, 100)
    budget.entries, budget.bytes = 4, 100

    budget.release_tree(tmp_path / "e")
    budget.release_tree(tmp_path / "e")

    assert (budget.entries, budget.bytes) == (0, 0)
