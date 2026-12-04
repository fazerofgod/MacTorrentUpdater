"""Désinstallation : appariement, refus, corbeille. Tout dans tmp_path."""

import os
import plistlib

import pytest

from app.core import uninstaller as u

BID = "com.foo.App"


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    lib, sysl, rec = home / "Library", tmp_path / "syslib", tmp_path / "receipts"
    for d in ("Preferences/ByHost", "Caches", "Application Support", "Containers",
              "Group Containers", "Saved Application State", "Logs/DiagnosticReports",
              "LaunchAgents", "PrivilegedHelperTools"):
        (lib / d).mkdir(parents=True)
    (sysl / "LaunchDaemons").mkdir(parents=True)
    rec.mkdir()
    app = home / "Applications" / "My App.app"
    (app / "Contents" / "MacOS").mkdir(parents=True)
    with (app / "Contents" / "Info.plist").open("wb") as fh:
        plistlib.dump({"CFBundleIdentifier": BID, "CFBundleName": "My App",
                       "CFBundleExecutable": "myapp"}, fh)
    kw = dict(home=home, system_library=sysl, receipts_dir=rec,
              app_groups=["group.foo.shared"], running=lambda p: False)
    return home, lib, sysl, rec, app, kw


def touch(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")
    return path


def found(env):
    _h, _l, _s, _r, app, kw = env
    return {t.path for t in u.find_traces(app, **kw)}


def test_positive_matches(env):
    home, lib, sysl, rec, app, kw = env
    want = [
        touch(lib / "Preferences" / f"{BID}.plist"),
        touch(lib / "Preferences" / f"{BID}.helper.plist"),
        touch(lib / "Preferences" / "ByHost" / f"{BID}.{'A' * 8}-{'1' * 4}-{'2' * 4}-{'3' * 4}-{'4' * 12}.plist"),
        touch(lib / "Caches" / BID / "f").parent,
        touch(lib / "Caches" / "my app" / "f").parent,
        touch(lib / "Application Support" / "My App" / "f").parent,
        touch(lib / "Containers" / BID / "f").parent,
        touch(lib / "Group Containers" / "group.foo.shared" / "f").parent,
        touch(lib / "Group Containers" / f"ABCDE.{BID}" / "f").parent,
        touch(lib / "Saved Application State" / f"{BID}.savedState" / "f").parent,
        touch(lib / "Logs" / "DiagnosticReports" / "myapp_2024.crash"),
        touch(lib / "LaunchAgents" / f"{BID}.agent.plist"),
        touch(lib / "PrivilegedHelperTools" / f"{BID}.helper"),
        touch(sysl / "LaunchDaemons" / f"{BID}.daemon.plist"),
        touch(rec / f"{BID}.pkg.bom"),
    ]
    got = found(env)
    assert app in got and set(want) <= got
    assert u.find_traces(app, **kw)[0].path == app


def test_negative_matches(env):
    home, lib, sysl, rec, app, kw = env
    for p in [
        lib / "Preferences" / "com.foo.Application.plist",   # préfixe sans point
        lib / "Preferences" / "com.foo.Ap.plist",
        lib / "Application Support" / "Google" / "f",
        lib / "Caches" / "myapp2" / "f",
        lib / "Preferences" / "ByHost" / f"{BID}.notauuid.plist",
        lib / "Logs" / "DiagnosticReports" / "myapplication_1.crash",
        lib / "Containers" / "x" / f"{BID}",                  # profondeur 2
        lib / "Group Containers" / "group.other" / "f",
        lib / "LaunchAgents" / f"{BID}.agent.txt",
        rec / "com.foo.Application.bom",
    ]:
        touch(p)
    assert found(env) == {app}


def test_vendor_denylist_only_by_name(tmp_path):
    home = tmp_path / "h"
    app = home / "Applications" / "Google.app"
    (app / "Contents").mkdir(parents=True)
    with (app / "Contents" / "Info.plist").open("wb") as fh:
        plistlib.dump({"CFBundleIdentifier": "com.google.Chrome", "CFBundleName": "Google"}, fh)
    (home / "Library" / "Application Support" / "Google").mkdir(parents=True)
    (home / "Library" / "Application Support" / "com.google.Chrome").mkdir()
    got = {t.path.name for t in u.find_traces(
        app, home=home, system_library=tmp_path / "s", receipts_dir=tmp_path / "r",
        app_groups=[], running=lambda p: False)}
    assert got == {"Google.app", "com.google.Chrome"}


def test_symlink_not_followed(env, tmp_path):
    home, lib, *_ = env
    target = tmp_path / "precious"
    touch(target / "f")
    os.symlink(target, lib / "Caches" / BID)
    traces = [t for t in u.find_traces(env[4], **env[5]) if t.path.name == BID]
    assert traces and traces[0].size_bytes < 1000
    res = u.move_to_trash(traces, home=home, system_library=env[2], receipts_dir=env[3],
                          trash_dir=tmp_path / "trash")
    assert res.trashed and (target / "f").exists()
    assert (tmp_path / "trash" / BID).is_symlink()


@pytest.mark.parametrize("bid", ["com.apple.Safari", ])
def test_refuse_apple(env, bid):
    home, *_r, app, kw = env
    with (app / "Contents" / "Info.plist").open("wb") as fh:
        plistlib.dump({"CFBundleIdentifier": bid}, fh)
    with pytest.raises(u.UninstallError):
        u.find_traces(app, **kw)


def test_refuse_outside_roots_system_not_app_running(env, tmp_path):
    home, _l, _s, _r, app, kw = env
    elsewhere = tmp_path / "x" / "Y.app"
    elsewhere.mkdir(parents=True)
    for bad in (elsewhere, tmp_path / "home" / "Applications" / "notapp"):
        with pytest.raises(u.UninstallError):
            u.find_traces(bad, **kw)
    with pytest.raises(u.UninstallError):
        u.check_removable("/System/Applications/Calculator.app", home=home)
    kw["running"] = lambda p: True
    with pytest.raises(u.UninstallError, match="Quittez My App avant"):
        u.find_traces(app, **kw)


def test_refuse_self(env, monkeypatch):
    home, *_r, app, kw = env
    monkeypatch.setattr(u.sys, "executable", str(app / "Contents" / "MacOS" / "python"))
    with pytest.raises(u.UninstallError):
        u.find_traces(app, **kw)


def test_collision_naming_and_trash(env, tmp_path):
    home, lib, sysl, rec, app, kw = env
    trash = tmp_path / "trash"
    touch(trash / "My App.app" / "old")
    touch(trash / "f.txt")
    traces = [u.Trace(app, "Application")]
    res = u.move_to_trash(traces, home=home, system_library=sysl, receipts_dir=rec, trash_dir=trash)
    assert res.trashed == [app] and not app.exists()
    assert (trash / "My App 2.app").exists()
    assert u._unique_destination(trash, "f.txt", set()).name == "f 2.txt"
    assert u._unique_destination(trash, "f.txt", {trash / "f 2.txt"}).name == "f 3.txt"


def test_revalidation_refuses_unsafe_paths(env, tmp_path):
    home, lib, sysl, rec, app, kw = env
    victims = [tmp_path / "home", lib, lib / "Caches", tmp_path / "other" / "f",
               lib / "Caches" / "a" / "b", lib / "Caches" / ".." / "Preferences"]
    res = u.move_to_trash([u.Trace(v, "x") for v in victims], home=home, system_library=sysl,
                          receipts_dir=rec, trash_dir=tmp_path / "t")
    assert not res.trashed and len(res.failed) == len(victims)


def test_admin_quoting_is_injection_proof():
    cmd = 'mv -f -- \'a"b\\c\' \'d\''
    out = u.applescript_admin_command(cmd)
    assert out == 'do shell script "mv -f -- \'a\\"b\\\\c\' \'d\'" with administrator privileges'


def test_admin_items_one_call_and_cancel(env, tmp_path):
    home, lib, sysl, rec, app, kw = env
    a = touch(sysl / "LaunchDaemons" / f"{BID}.a.plist")
    b = touch(rec / f"{BID}.bom")
    calls = []

    def cancel(cmd):
        calls.append(cmd)
        return 1, "User canceled."

    traces = [u.Trace(a, "x", needs_admin=True), u.Trace(b, "x", needs_admin=True),
              u.Trace(app, "Application")]
    res = u.move_to_trash(traces, home=home, system_library=sysl, receipts_dir=rec,
                          trash_dir=tmp_path / "t", admin_runner=cancel)
    assert len(calls) == 1 and calls[0].count("mv -f") == 2
    assert calls[0].count(f"chown -hR {os.getuid()}:{os.getgid()} ") == 2
    assert res.trashed == [app]
    assert {why for _p, why in res.failed} == {"Autorisation refusée"}

    def ok(cmd):
        for stmt in cmd.split("; "):
            if stmt.startswith("mv"):
                _, _, _, s, d = __import__("shlex").split(stmt)
                os.rename(s, d)
        return 0, ""

    res = u.move_to_trash(traces[:2], home=home, system_library=sysl, receipts_dir=rec,
                          trash_dir=tmp_path / "t", admin_runner=ok)
    assert set(res.trashed) == {a, b}


def test_other_app_with_extended_bundle_id_is_spared(env):
    home, lib, sysl, rec, app, kw = env
    own = [
        touch(lib / "Preferences" / f"{BID}.plist"),
        touch(lib / "PrivilegedHelperTools" / f"{BID}.helper"),
    ]
    pro = [
        touch(lib / "Preferences" / f"{BID}.Pro.plist"),
        touch(lib / "Containers" / f"{BID}.Pro" / "f").parent,
        touch(lib / "Containers" / f"{BID}.Pro.helper" / "f").parent,
    ]
    got = {t.path for t in u.find_traces(app, other_bundle_ids=[f"{BID}.Pro"], **kw)}
    assert set(own) <= got and not set(pro) & got
    # Sans autre application connue, le comportement historique est inchangé.
    assert set(pro) <= {t.path for t in u.find_traces(app, **kw)}


def test_installed_bundle_ids_reads_app_roots(env):
    home, *_ = env
    other = home / "Applications" / "Pro.app"
    (other / "Contents").mkdir(parents=True)
    with (other / "Contents" / "Info.plist").open("wb") as fh:
        plistlib.dump({"CFBundleIdentifier": f"{BID}.Pro"}, fh)
    assert f"{BID}.pro".lower() in u.installed_bundle_ids(home)


def _trash(env, traces, tmp_path, **kw):
    home, lib, sysl, rec, app, _kw = env
    return u.move_to_trash(traces, home=home, system_library=sysl, receipts_dir=rec,
                           trash_dir=tmp_path / "t", **kw)


def test_nested_app_is_found_and_trashed(env, tmp_path):
    home, lib, sysl, rec, app, kw = env
    nested = home / "Applications" / "Sub" / "Foo.app"
    (nested / "Contents").mkdir(parents=True)
    with (nested / "Contents" / "Info.plist").open("wb") as fh:
        plistlib.dump({"CFBundleIdentifier": "com.foo.Nested"}, fh)
    traces = u.find_traces(nested, **kw)
    res = _trash(env, traces, tmp_path)
    assert nested in res.trashed and not nested.exists() and not res.failed


def test_app_failure_aborts_everything_else(env, tmp_path):
    home, lib, sysl, rec, app, kw = env
    pref = touch(lib / "Preferences" / f"{BID}.plist")
    app_trace = u.Trace(app, "Application", needs_admin=True)
    res = _trash(env, [app_trace, u.Trace(pref, "Préférences")], tmp_path,
                 admin_runner=lambda c: (1, "boom"))
    assert app.exists() and pref.exists() and not res.trashed
    assert any("rien d'autre" in why for p, why in res.failed if p == pref)


def test_shared_group_flagged(env):
    home, lib, sysl, rec, app, kw = env
    touch(lib / "Group Containers" / "UBF8.Office" / "f")
    touch(lib / "Group Containers" / "group.foo.shared" / "f")
    kw = dict(kw, app_groups=["UBF8.Office", "group.foo.shared"])
    by = {t.path.name: t for t in u.find_traces(app, other_groups=["ubf8.office"], **kw)}
    assert by["UBF8.Office"].shared and not by["group.foo.shared"].shared
    by = {t.path.name: t for t in u.find_traces(app, **kw)}
    assert not by["UBF8.Office"].shared


def test_installed_groups_excludes_self(env):
    home, *_r, app, _kw = env
    other = home / "Applications" / "Other.app"
    other.mkdir(parents=True)
    groups = {str(app): ["G.me"], str(other): ["G.Other"]}
    got = u.installed_groups(home, exclude=app, reader=lambda p: groups.get(str(p), []))
    assert got == {"g.other"}


def test_search_dirs_and_apple_names_refused(env, tmp_path):
    home, lib, sysl, rec, app, kw = env
    apple = touch(lib / "Caches" / "com.apple.Safari")
    victims = [lib / "Preferences" / "ByHost", lib / "Logs" / "DiagnosticReports", apple]
    res = _trash(env, [u.Trace(v, "x") for v in victims], tmp_path)
    assert not res.trashed and len(res.failed) == 3
    with (app / "Contents" / "Info.plist").open("wb") as fh:
        plistlib.dump({"CFBundleIdentifier": "com.apple.Foo"}, fh)
    res = _trash(env, [u.Trace(app, "Application")], tmp_path)
    assert app.exists() and not res.trashed


def test_name_rules(env):
    home, lib, sysl, rec, app, kw = env
    with (app / "Contents" / "Info.plist").open("wb") as fh:
        plistlib.dump({"CFBundleIdentifier": BID, "CFBundleName": "Foo Bar",
                       "CFBundleExecutable": "Electron"}, fh)
    for p in (lib / "Application Support" / "FooBar" / "f",
              lib / "Application Support" / "Electron" / "f",
              lib / "Application Support" / "Main" / "f"):
        touch(p)
    touch(lib / "Application Support" / "foo  bar" / "f")
    got = {t.path.name for t in u.find_traces(app, **kw)}
    assert "foo  bar" in got and not {"FooBar", "Electron", "Main"} & got


def test_diag_rule_requires_digit(env):
    home, lib, sysl, rec, app, kw = env
    d = lib / "Logs" / "DiagnosticReports"
    ok = [touch(d / "myapp-2024-01-01.ips"), touch(d / "myapp_2024.crash")]
    touch(d / "myapp-bar_2024.ips")
    got = found(env)
    assert set(ok) <= got and d / "myapp-bar_2024.ips" not in got


@pytest.mark.parametrize("err", ["execution error: User canceled. (-128)",
                                 "execution error: Annulé par l'utilisateur. (-128)"])
def test_admin_cancel_localised(env, tmp_path, err):
    home, lib, sysl, rec, app, kw = env
    a = touch(rec / f"{BID}.bom")
    res = _trash(env, [u.Trace(a, "x", needs_admin=True)], tmp_path,
                 admin_runner=lambda c: (1, err))
    assert res.failed == [(a, "Autorisation refusée")]
