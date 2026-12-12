import subprocess

from app.core import app_version as module
from app.core.app_version import app_version


def fake_git(log, count, calls):
    def run(root, *args):
        calls.append(args)
        return log if args[0] == "log" else count
    return run


def test_patch_counts_commits_since_version_changed(tmp_path, monkeypatch):
    (tmp_path / "VERSION").write_text("1.2\n")
    calls = []
    monkeypatch.setattr(module, "_git", fake_git("abc", "3", calls))
    assert app_version(tmp_path) == "1.2.3"
    assert calls == [("log", "-1", "--format=%H", "--", "VERSION"),
                     ("rev-list", "--count", "abc..HEAD")]


def test_version_never_committed_counts_all_commits(tmp_path, monkeypatch):
    (tmp_path / "VERSION").write_text("1.2")
    calls = []
    monkeypatch.setattr(module, "_git", fake_git("", "7", calls))
    assert app_version(tmp_path) == "1.2.7"
    assert calls[-1] == ("rev-list", "--count", "HEAD")


def test_without_git_or_with_full_version(tmp_path, monkeypatch):
    def broken(*_):
        raise subprocess.CalledProcessError(128, "git")
    monkeypatch.setattr(module, "_git", broken)
    (tmp_path / "VERSION").write_text("2.0")
    assert app_version(tmp_path) == "2.0.0"
    (tmp_path / "VERSION").write_text("2.0.5")
    assert app_version(tmp_path) == "2.0.5"
    assert app_version(tmp_path / "absent") == "0.0.0"
