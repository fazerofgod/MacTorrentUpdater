"""AppInstallWorker : étapes, progression, erreurs, annulation (sans réseau)."""

import logging
import os
import stat
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from app.core.aria2_client import Aria2Cancelled, Aria2Error
from app.core.installer import InstallCancelled, InstallError
from app.ui import install_worker
from app.ui.install_worker import AppInstallWorker, InstallSteps


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


ROW = {
    "name": "Foo",
    "path": "/Applications/Foo.app",
    "bundle_id": "com.example.foo",
    "installation_id": "path:/Applications/Foo.app",
    "version": "1.0",
}
PAGE = "https://torrentmac.net/foo/"


class Recorder:
    """Faux steps enregistrant leurs appels et l'état de la zone de travail."""

    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.calls = []
        self.areas = {}
        self.worker = None
        self.fail_at = {}
        self.download_ticks = [(0, 100, 0), (50, 100, 10), (100, 100, 0)]
        self.in_replace = []
        self.cancel_in = None
        self.repair_warnings = []
        self.unquarantine_warnings = []
        self.with_repair = True
        self.extract_events = None  # [(clé, fraction)] -> extract avec on_progress

    def _maybe(self, name):
        if name == self.cancel_in:
            self.worker.cancel()
        if name in self.fail_at:
            raise self.fail_at[name]

    def fetch_torrent(self, page_url, torrents_dir):
        self.calls.append("fetch_torrent")
        assert page_url == PAGE
        self._maybe("fetch_torrent")
        path = Path(torrents_dir) / "foo.torrent"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"t")
        return path

    def find_aria2c(self):
        self.calls.append("find_aria2c")
        return Path("/opt/homebrew/bin/aria2c")

    def download(self, torrent, content, control, *, aria2c, on_progress,
                 is_cancelled):
        self.calls.append("download")
        self.areas.update(content=content, control=control)
        self.download_modes = {
            p: stat.S_IMODE(p.stat().st_mode) for p in (content, control)
        }
        for tick in self.download_ticks:
            on_progress(*tick)
        self._maybe("download")
        (content / "Foo.zip").write_bytes(b"PK")
        return [content / "Foo.zip"]

    def extract(self, content, row, stage, mnt, *, is_cancelled=None):
        self.calls.append("extract")
        self.extract_is_cancelled = is_cancelled
        self.areas.update(stage=stage, mnt=mnt)
        assert (content / "Foo.zip").exists()
        self._maybe("extract")
        app = stage / "Foo.app"
        (app / "Contents").mkdir(parents=True)
        return app

    def replace(self, staged, target, *, critical):
        self.calls.append("replace")
        self.replace_target = target
        critical(True)
        self.in_replace.append(self.worker.critical)
        try:
            self._maybe("replace")
        finally:
            critical(False)
        return ["ancienne version non supprimée"]

    def unquarantine(self, target):
        self.calls.append("unquarantine")
        self._maybe("unquarantine")
        return list(self.unquarantine_warnings)

    def repair(self, target):
        self.calls.append("repair")
        self._maybe("repair")
        return self.repair_warnings

    def steps(self):
        return InstallSteps(
            fetch_torrent=self.fetch_torrent,
            download=self.download,
            extract=self.extract,
            replace=self.replace,
            unquarantine=self.unquarantine,
            repair=self.repair if self.with_repair else None,
            find_aria2c=self.find_aria2c,
        )


class Harness:
    def __init__(self, tmp_path):
        self.rec = Recorder(tmp_path)
        self.tmp = tmp_path
        self.work_root = tmp_path / "work"
        self.progress = []
        self.stages = []
        self.installed = []
        self.failed = []
        self.row = dict(ROW)
        self.worker = None

    def build(self):
        self.worker = AppInstallWorker(
            self.row,
            PAGE,
            torrents_dir=self.tmp / "torrents",
            work_root=self.work_root,
            applications_dir=self.tmp / "Applications",
            steps=self.rec.steps(),
        )
        self.rec.worker = self.worker
        self.worker.progress.connect(
            lambda *args: self.progress.append(args)
        )
        self.worker.stage_changed.connect(
            lambda *args: self.stages.append(args)
        )
        self.worker.installed.connect(self.installed.append)
        self.worker.failed.connect(lambda *a: self.failed.append(a))
        return self.worker

    def run(self):
        self.build().run()
        return self


@pytest.fixture
def harness(qapp, tmp_path):
    return Harness(tmp_path)


def work_leftovers(harness):
    root = harness.work_root
    return list(root.iterdir()) if root.exists() else []


# -- succès -----------------------------------------------------------------


def test_full_chain_emits_five_stages_and_result(harness):
    harness.run()

    assert harness.rec.calls == [
        "fetch_torrent", "find_aria2c", "download", "extract", "replace",
        "repair",
    ]
    assert [s[0] for s in harness.stages] == [
        "torrent", "download", "extract", "install", "quarantine"
    ]
    assert harness.stages[1][1] == "Étape 2/5 : Téléchargement"
    assert harness.failed == []
    (result,) = harness.installed
    assert result["path"] == str(harness.tmp / "Applications" / "Foo.app")
    assert result["installation_id"] == ROW["installation_id"]
    assert result["warnings"] == ["ancienne version non supprimée"]


def test_stage_percent_ranges_and_monotonic_progress(harness):
    harness.run()

    firsts = {}
    for message, percent, stage, total in harness.progress:
        assert total == 5 and 1 <= stage <= 5
        firsts.setdefault(stage, percent)
    assert firsts == {1: 0, 2: 3, 3: 70, 4: 88, 5: 95}
    percents = [p[1] for p in harness.progress]
    assert percents == sorted(percents)
    assert percents[-1] == 100
    downloads = [p for p in harness.progress if p[2] == 2]
    assert all(3 <= p[1] <= 70 for p in downloads)
    assert any(p[1] == 36 or p[1] == 37 for p in downloads)  # 50 % de 3..70
    assert any("50 %" in p[0] for p in downloads)


def test_work_area_is_new_private_and_removed(harness):
    harness.run()
    rec = harness.rec

    bases = {p.parent for p in rec.areas.values()}
    assert len(bases) == 1
    base = bases.pop()
    assert base.parent == harness.work_root
    assert set(rec.areas) == {"content", "control", "stage", "mnt"}
    assert all(m == 0o700 for m in rec.download_modes.values())
    assert not base.exists()


def test_two_runs_use_different_work_areas(harness, tmp_path):
    harness.run()
    first = harness.rec.areas["content"]
    harness.rec.areas.clear()
    harness.build().run()

    assert harness.rec.areas["content"] != first


def test_row_is_not_mutated(harness):
    snapshot = dict(harness.row)

    harness.run()

    assert harness.row == snapshot


def test_unquarantine_failure_is_not_fatal(harness):
    harness.rec.with_repair = False  # repli : seulement sans `repair`
    harness.rec.fail_at["unquarantine"] = OSError("xattr cassé")

    harness.run()

    assert harness.failed == []
    (result,) = harness.installed
    assert any("Quarantaine" in w for w in result["warnings"])


def test_repair_failure_is_not_fatal(harness):
    harness.rec.fail_at["repair"] = OSError("codesign cassé")

    harness.run()

    assert harness.failed == []
    (result,) = harness.installed
    assert any("Réparation" in w for w in result["warnings"])
    assert harness.progress[-1][:2] == ("Mise à jour terminée", 100)


def test_repair_warnings_are_reported_without_duplicates(harness):
    harness.rec.repair_warnings = [
        "ancienne version non supprimée", "autre", "autre",
    ]

    harness.run()

    (result,) = harness.installed
    assert result["warnings"] == ["ancienne version non supprimée", "autre"]


def test_repair_replaces_unquarantine_when_available(harness):
    # repair retire déjà la quarantaine : pas de second passage, donc pas
    # d'avertissement périmé quand la réparation (élévation) a réussi
    harness.rec.unquarantine_warnings = ["Quarantaine non retirée (code 1)."]
    harness.rec.repair_warnings = []

    harness.run()

    assert "unquarantine" not in harness.rec.calls
    assert harness.rec.calls[-1] == "repair"
    (result,) = harness.installed
    assert result["warnings"] == ["ancienne version non supprimée"]
    assert not any("Quarantaine" in w for w in result["warnings"])


def test_unquarantine_is_the_fallback_when_repair_is_missing(harness):
    harness.rec.with_repair = False
    harness.rec.unquarantine_warnings = ["Quarantaine non retirée (code 1)."]

    harness.run()

    assert harness.rec.calls[-1] == "unquarantine"
    assert "repair" not in harness.rec.calls
    (result,) = harness.installed
    assert "Quarantaine non retirée (code 1)." in result["warnings"]


def test_quarantine_stage_key_and_label_are_unchanged(harness):
    harness.run()

    assert harness.stages[-1] == (
        "quarantine", "Étape 5/5 : Vérification des droits"
    )


def test_progress_is_throttled(harness):
    harness.rec.download_ticks = [(i, 10**6, 1) for i in range(1, 200)]
    worker = harness.build()
    worker.clock = lambda: 0.0  # horloge figée : seuls les pourcentages comptent

    worker.run()

    downloads = [p for p in harness.progress if p[2] == 2]
    percents = [p[1] for p in downloads]
    assert len(downloads) < 10
    assert len(percents) == len(set(percents)) or percents[-1] == 70


def test_throttle_lets_time_through(harness):
    harness.rec.download_ticks = [(1, 10**9, 1)] * 6
    worker = harness.build()
    clock = {"now": 0.0}

    def tick():
        clock["now"] += 0.5
        return clock["now"]

    worker.clock = tick
    worker.run()

    downloads = [p for p in harness.progress if p[2] == 2]
    assert len(downloads) >= 6


# -- échecs -----------------------------------------------------------------


@pytest.mark.parametrize(
    "name,exc,number,label,text",
    [
        ("fetch_torrent", ValueError("Aucun fichier .torrent trouvé"),
         1, "Récupération du torrent", "Aucun fichier .torrent trouvé"),
        ("download", Aria2Error("Téléchargement bloqué"),
         2, "Téléchargement", "Téléchargement bloqué"),
        ("extract", InstallError("extract", "Archive refusée"),
         3, "Décompressage", "Archive refusée"),
        ("replace", InstallError("install", "Droits insuffisants"),
         4, "Installation", "Droits insuffisants"),
    ],
)
def test_failure_names_the_stage(harness, name, exc, number, label, text):
    harness.rec.fail_at[name] = exc

    harness.run()

    assert harness.installed == []
    ((key, message),) = harness.failed
    assert message == (
        f"Échec à l'étape {number}/5 « {label} » : {text}"
    )
    assert work_leftovers(harness) == []
    assert not harness.worker.critical


def test_missing_aria2_fails_at_download_stage(harness):
    steps = harness.rec.steps()
    steps.find_aria2c = lambda: None
    harness.build()
    harness.worker.steps = steps

    harness.worker.run()

    ((_, message),) = harness.failed
    assert "2/5" in message and "brew install aria2" in message
    assert "download" not in harness.rec.calls


def test_unexpected_error_never_leaks_internals(harness, caplog):
    harness.rec.fail_at["extract"] = RuntimeError(
        "Traceback (most recent call last): /secret/path"
    )

    with caplog.at_level(logging.ERROR):
        harness.run()

    ((_, message),) = harness.failed
    assert "Traceback" not in message and "/secret/path" not in message
    assert message.startswith("Échec à l'étape 3/5 « Décompressage » : ")
    assert "RuntimeError" in caplog.text  # détails dans le journal


def test_install_failure_does_not_run_quarantine(harness):
    harness.rec.fail_at["replace"] = InstallError("install", "x")

    harness.run()

    assert "unquarantine" not in harness.rec.calls


# -- annulation -------------------------------------------------------------


def test_aria2_cancelled_ends_silently(harness):
    harness.rec.fail_at["download"] = Aria2Cancelled()

    harness.run()

    assert harness.failed == [] and harness.installed == []
    assert harness.progress[-1][0] == "Mise à jour annulée"
    assert "extract" not in harness.rec.calls
    assert work_leftovers(harness) == []


def test_cancel_before_start(harness):
    worker = harness.build()
    worker.cancel()

    worker.run()

    assert harness.rec.calls == []
    assert harness.progress[-1][0] == "Mise à jour annulée"
    assert harness.failed == []


def test_cancel_between_stages_skips_install(harness):
    harness.rec.cancel_in = "extract"

    harness.run()

    assert "replace" not in harness.rec.calls
    assert harness.failed == [] and harness.installed == []
    assert harness.progress[-1][0] == "Mise à jour annulée"
    assert work_leftovers(harness) == []


def test_critical_during_swap_and_cancel_is_deferred(harness):
    harness.rec.cancel_in = "replace"

    harness.run()

    assert harness.rec.in_replace == [True]
    assert not harness.worker.critical
    # l'échange n'est pas interrompu : installation et quarantaine terminées
    assert harness.rec.calls[-2:] == ["replace", "repair"]
    assert len(harness.installed) == 1 and harness.failed == []


def test_critical_cleared_after_replace_failure(harness):
    harness.rec.fail_at["replace"] = InstallError("install", "boom")

    harness.run()

    assert harness.rec.in_replace == [True]
    assert harness.worker.critical is False


# -- nettoyage --------------------------------------------------------------


def test_cleanup_keeps_area_if_image_still_mounted(harness, monkeypatch):
    real = os.path.ismount
    monkeypatch.setattr(
        install_worker.os.path, "ismount",
        lambda p: True if "mnt" in str(p) and str(p) != str(harness.tmp)
        else real(p),
    )
    original_extract = harness.rec.extract

    def extract(content, row, stage, mnt, **kwargs):
        (mnt / "dmg.XYZ").mkdir()
        return original_extract(content, row, stage, mnt, **kwargs)

    harness.rec.extract = extract

    harness.run()

    leftovers = work_leftovers(harness)
    assert len(leftovers) == 1  # conservé : jamais de rmtree sur un montage


def test_cleanup_removes_read_only_content(harness):
    original = harness.rec.download

    def download(torrent, content, control, **kwargs):
        folder = content / "ro"
        folder.mkdir()
        (folder / "f").write_text("x")
        folder.chmod(0o555)
        return original(torrent, content, control, **kwargs)

    harness.rec.download = download

    harness.run()

    assert work_leftovers(harness) == []


# -- annulation des commandes externes ---------------------------------------


def test_extract_receives_live_cancel_probe(harness):
    harness.run()

    probe = harness.rec.extract_is_cancelled
    assert callable(probe)
    assert probe() is False
    harness.worker.cancel()
    assert probe() is True


def test_install_cancelled_from_extract_ends_silently(harness):
    harness.rec.fail_at["extract"] = InstallCancelled()

    harness.run()

    assert harness.failed == [] and harness.installed == []
    assert harness.progress[-1][0] == "Mise à jour annulée"
    assert "replace" not in harness.rec.calls
    assert work_leftovers(harness) == []


# -- suppression sans suivre les liens, y compris mode 000 -------------------


def test_purge_never_follows_symlinks_when_unlocking(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret"
    secret.write_text("x")
    secret.chmod(0o400)
    outside.chmod(0o500)
    work = tmp_path / "work"
    area = work / ("a" * 32)
    locked = area / "locked"
    locked.mkdir(parents=True)
    (locked / "link").symlink_to(secret)
    (locked / "dirlink").symlink_to(outside)
    locked.chmod(0o555)

    try:
        removed = install_worker.purge_stale_work(work, tmp_path / "none")
        file_mode = stat.S_IMODE(secret.stat().st_mode)
        dir_mode = stat.S_IMODE(outside.stat().st_mode)
    finally:
        outside.chmod(0o700)

    assert removed == [area] and not area.exists()
    assert file_mode == 0o400  # cible des liens : intacte
    assert dir_mode == 0o500


def test_purge_removes_a_tree_with_mode_000_directories(tmp_path):
    """Python 3.12 : le gestionnaire recevait os.open/os.scandir (TypeError)."""
    work = tmp_path / "work"
    area = work / ("b" * 32)
    deep = area / "stage" / "A.app" / "sub" / "inner"
    deep.mkdir(parents=True)
    (deep / "f").write_text("x")
    for folder in (deep, deep.parent, deep.parent.parent):
        folder.chmod(0o000)

    removed = install_worker.purge_stale_work(work, tmp_path / "none")

    assert removed == [area] and not area.exists()


def test_worker_cleanup_removes_mode_000_directories(tmp_path):
    base = tmp_path / "base"
    mnt = base / "mnt"
    mnt.mkdir(parents=True)
    locked = base / "stage" / "locked"
    locked.mkdir(parents=True)
    (locked / "f").write_text("x")
    locked.chmod(0o000)

    AppInstallWorker._cleanup({"base": base, "mnt": mnt})

    assert not base.exists()


# -- purge au démarrage ------------------------------------------------------


def test_purge_stale_work_removes_areas_and_hidden_leftovers(tmp_path):
    work = tmp_path / "work"
    area = work / ("a" * 32)
    (area / "content").mkdir(parents=True)
    (area / "content" / "f").write_text("x")
    (area / "content").chmod(0o555)
    new = work / ".Foo.app.mtu-new-1a2b3c4d"
    (new / "Contents").mkdir(parents=True)
    old = work / ".Foo.app.mtu-old-1a2b3c4d"
    old.mkdir()
    keep = work / "notes.txt"
    keep.write_text("garde")
    apps = tmp_path / "Applications"
    apps.mkdir()

    removed = install_worker.purge_stale_work(work, apps)

    assert sorted(removed) == sorted([area, new, old])
    assert [p.name for p in work.iterdir()] == ["notes.txt"]


def test_purge_stale_work_skips_mounted_area(tmp_path, monkeypatch):
    work = tmp_path / "work"
    area = work / ("b" * 32)
    (area / "mnt" / "dmg.XYZ").mkdir(parents=True)
    real = os.path.ismount
    monkeypatch.setattr(
        install_worker.os.path, "ismount",
        lambda p: str(p).endswith("dmg.XYZ") or real(p),
    )

    removed = install_worker.purge_stale_work(work, tmp_path / "none")

    assert removed == [] and area.exists()


def test_purge_stale_work_never_touches_applications(tmp_path, caplog):
    work = tmp_path / "work"
    work.mkdir()
    apps = tmp_path / "Applications"
    backup = apps / ".Foo.app.mtu-old-1a2b3c4d"
    (backup / "Contents").mkdir(parents=True)
    leftover = apps / ".Foo.app.mtu-new-1a2b3c4d"
    leftover.mkdir()

    with caplog.at_level(logging.WARNING):
        install_worker.purge_stale_work(work, apps)

    assert backup.exists() and leftover.exists()
    assert ".Foo.app.mtu-old-1a2b3c4d" in caplog.text


def test_purge_stale_work_does_not_follow_symlinks(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("x")
    work = tmp_path / "work"
    work.mkdir()
    (work / ".Foo.app.mtu-new-1a2b3c4d").symlink_to(outside)
    (work / ("c" * 32)).symlink_to(outside)

    install_worker.purge_stale_work(work, tmp_path / "none")

    assert (outside / "keep").exists()
    assert not (work / ".Foo.app.mtu-new-1a2b3c4d").exists()
    assert (work / ("c" * 32)).is_symlink()


def test_purge_stale_work_missing_root_is_harmless(tmp_path):
    assert install_worker.purge_stale_work(
        tmp_path / "absent", tmp_path / "none"
    ) == []


# -- pondération, libellés, ré-extraction --------------------------------------


def test_stage_ranges_are_contiguous_and_end_at_100():
    stages = install_worker.STAGES
    assert [s[0] for s in stages] == [
        "torrent", "download", "extract", "install", "quarantine"
    ]
    assert [(s[2], s[3]) for s in stages] == [
        (0, 3), (3, 70), (70, 88), (88, 95), (95, 100)
    ]
    assert all(a[3] == b[2] for a, b in zip(stages, stages[1:]))
    assert install_worker.TOTAL_STAGES == 5


def test_progress_labels_cover_every_stage_key():
    labels = install_worker.PROGRESS_LABELS
    assert {s[0] for s in install_worker.STAGES} <= set(labels)
    assert labels["reextract"] == "Re-décompressage"
    assert labels["extract"] == "Décompressage"
    assert labels["quarantine"] == "Vérification des droits"
    assert labels["install"] == "Installation"
    assert labels["torrent"] == labels["download"] == "Téléchargement"


def test_extract_stage_jumps_to_88_without_nested_archive(harness):
    harness.run()

    extract = [p for p in harness.progress if p[2] == 3]
    assert extract[0][1] == 70
    assert extract[-1][:2] == ("Application extraite", 88)
    assert [s[0] for s in harness.stages if s[0] == "reextract"] == []
    percents = [p[1] for p in harness.progress]
    assert percents == sorted(percents)


def with_extract_events(harness, events):
    """extract accepte on_progress et le rejoue (comme installer)."""
    original = harness.rec.extract
    seen = {}

    def extract(content, row, stage, mnt, *, is_cancelled=None,
                on_progress=None):
        seen["on_progress"] = on_progress
        for key, fraction in events:
            on_progress(key, fraction)
        return original(content, row, stage, mnt, is_cancelled=is_cancelled)

    harness.rec.extract = extract
    return seen


def test_reextract_emits_stage_event_and_uses_82_88(harness):
    with_extract_events(harness, [
        ("extract", 0.0), ("extract", 1.0),
        ("reextract", 0.0), ("reextract", 0.5), ("reextract", 1.0),
    ])

    harness.run()

    keys = [s[0] for s in harness.stages]
    assert keys == [
        "torrent", "download", "extract", "reextract", "install",
        "quarantine",
    ]
    assert harness.stages[3] == ("reextract", "Étape 3/5 : Re-décompressage")
    extract = [p for p in harness.progress if p[2] == 3]
    assert all(t == 5 and st == 3 for _, _, st, t in extract)
    percents = [p[1] for p in extract]
    assert 82 in percents and 85 in percents and percents[-1] == 88
    assert max(p for p in percents[:-1]) <= 88
    allp = [p[1] for p in harness.progress]
    assert allp == sorted(allp)
    assert any("Re-décompressage" in p[0] for p in extract)


def test_reextract_stage_event_is_emitted_once(harness):
    with_extract_events(harness, [
        ("reextract", 0.0), ("reextract", 0.5), ("reextract", 1.0),
    ])

    harness.run()

    assert [s[0] for s in harness.stages].count("reextract") == 1


def test_first_extraction_maps_to_70_82(harness):
    with_extract_events(harness, [("extract", 0.0), ("extract", 0.5),
                                  ("extract", 1.0)])

    harness.run()

    extract = [p[1] for p in harness.progress if p[2] == 3]
    assert extract[:1] == [70] and 76 in extract and 82 in extract


def test_on_progress_only_passed_when_accepted(harness):
    seen = with_extract_events(harness, [])
    harness.run()
    assert callable(seen["on_progress"])

    # fausse étape sans on_progress (signature historique) : jamais transmis
    other = Harness(harness.tmp / "legacy")
    other.tmp.mkdir()
    other.run()
    assert len(other.installed) == 1 and other.failed == []


def test_on_progress_passed_to_kwargs_extract(harness):
    original = harness.rec.extract
    got = {}

    def extract(content, row, stage, mnt, **kwargs):
        got.update(kwargs)
        kwargs.pop("on_progress", None)
        return original(content, row, stage, mnt, **kwargs)

    harness.rec.extract = extract
    harness.run()

    assert "on_progress" in got and "is_cancelled" in got


def test_default_steps_use_installer_functions():
    from app.core import installer

    steps = InstallSteps()
    assert steps.repair is installer.repair_app
    assert steps.unquarantine is installer.remove_quarantine
    assert install_worker._accepts_on_progress(steps.extract)


def test_failure_in_final_stage_names_the_repair_stage(harness):
    worker = harness.build()
    worker._stage = 5

    worker._fail(InstallError("quarantine", "boom"))

    ((key, message),) = harness.failed
    assert key == "quarantine"
    assert message == (
        "Échec à l'étape 5/5 « Vérification des droits » : boom"
    )


def test_failure_during_reextract_stops_progress_cleanly(harness):
    def extract(content, row, stage, mnt, *, is_cancelled=None,
                on_progress=None):
        on_progress("extract", 1.0)
        on_progress("reextract", 0.0)
        raise InstallError("extract", "Archives imbriquées trop profondes")

    harness.rec.extract = extract

    harness.run()

    assert harness.installed == []
    ((key, message),) = harness.failed
    assert key == "extract"
    assert message.startswith("Échec à l'étape 3/5 « Décompressage » : ")
    assert "replace" not in harness.rec.calls
    assert harness.progress[-1][1] <= 88
    assert work_leftovers(harness) == []


# -- journal riche : signal `event` --------------------------------------------


def collect_events(worker):
    events = []
    worker.event.connect(lambda *a: events.append(a))
    return events


def test_identity_properties(harness):
    worker = harness.build()
    assert worker.installation_id == ROW["installation_id"]
    assert worker.app_name == "Foo"
    harness.row["display_name"] = "Foo Pro"
    assert harness.build().app_name == "Foo Pro"


def test_events_cover_every_stage_with_elapsed_seconds(harness):
    worker = harness.build()
    events = collect_events(worker)
    ticks = iter(range(0, 1000, 2))
    worker.clock = lambda: float(next(ticks))

    worker.run()

    assert all(level in ("INFO", "WARN", "ERROR") for level, _, _ in events)
    keys = [stage for _, stage, _ in events]
    for stage in ("torrent", "download", "extract", "install", "quarantine"):
        assert stage in keys
    messages = [m for _, _, m in events]
    for label in (
        "Récupération du torrent", "Téléchargement", "Décompressage",
        "Installation", "Vérification des droits",
    ):
        assert any(f"Début de l'étape" in m and label in m for m in messages)
        assert any(f"« {label} » terminée en" in m and " s" in m for m in messages)
    assert any(m.startswith("Mise à jour terminée en") for m in messages)


def test_event_details_torrent_download_extract_install(harness):
    harness.rec.download_ticks = [(0, 1000, 0), (1000, 1000, 100)]
    worker = harness.build()
    events = collect_events(worker)
    worker.run()
    messages = [m for _, _, m in events]

    assert any("Torrent récupéré : foo.torrent" in m and "1 o" in m for m in messages)
    assert any("Téléchargement terminé : " in m and "en " in m for m in messages)
    assert any(m.startswith("Extraction : ") for m in messages)
    assert any(
        m.startswith("Extraction terminée : pas d'archive imbriquée (niveau 1)")
        and "élément(s)" in m
        for m in messages
    )
    assert any("nouvelle installation" in m and "Foo.app" in m for m in messages)
    assert any(
        level == "WARN" and m == "ancienne version non supprimée"
        for level, _, m in events
    )


def test_install_event_mentions_replaced_versions(harness, tmp_path):
    import plistlib

    target = harness.tmp / "Applications" / "Foo.app"
    (target / "Contents").mkdir(parents=True)
    (target / "Contents" / "Info.plist").write_bytes(
        plistlib.dumps(
            {"CFBundleIdentifier": "com.example.foo",
             "CFBundleShortVersionString": "1.0"}
        )
    )
    harness.row["path"] = str(harness.tmp / "elsewhere")  # repli sur applications_dir

    def extract(content, row, stage, mnt, *, is_cancelled=None):
        app = stage / "Foo.app"
        (app / "Contents").mkdir(parents=True)
        (app / "Contents" / "Info.plist").write_bytes(
            plistlib.dumps(
                {"CFBundleIdentifier": "com.example.foo",
                 "CFBundleShortVersionString": "2.0"}
            )
        )
        return app

    worker = harness.build()
    worker.steps.extract = extract
    events = collect_events(worker)
    worker.run()
    assert any(
        "remplacement de l'application existante (version 1.0 -> 2.0)" in m
        for _, _, m in events
    )


def test_reextract_is_reported_as_nested_level(harness):
    harness.rec.extract_events = [("extract", 0.5), ("reextract", 0.5)]

    def extract(content, row, stage, mnt, *, is_cancelled=None, on_progress=None):
        for event in harness.rec.extract_events:
            on_progress(*event)
        app = stage / "Foo.app"
        (app / "Contents").mkdir(parents=True)
        return app

    worker = harness.build()
    worker.steps.extract = extract
    events = collect_events(worker)
    worker.run()
    assert any("archive imbriquée détectée (niveau 2)" in m for _, _, m in events)


def test_download_info_events_expose_ports_but_not_secrets(harness):
    def download(torrent, content, control, *, aria2c, on_progress,
                 is_cancelled, on_info=None):
        on_info({"binary": "aria2c", "rpc_port": 6800, "listen_port": 6881,
                 "dht_port": 6882})
        on_info({"total": 5 * 2**20, "connections": 3})
        on_info({"total": 5 * 2**20, "connections": 9})
        on_info({"total": 5 * 2**20, "connections": 4})
        on_progress(5 * 2**20, 5 * 2**20, 0)
        (content / "Foo.zip").write_bytes(b"PK")

    worker = harness.build()
    worker.steps.download = download
    events = collect_events(worker)
    worker.run()
    messages = [m for _, _, m in events]

    assert any(
        m == "aria2 lancé : aria2c (RPC 127.0.0.1:6800, BitTorrent port 6881, "
        "DHT port 6882)"
        for m in messages
    )
    assert messages.count("Taille à télécharger : 5.0 Mo") == 1  # dédupliqué
    assert any("jusqu'à 9 connexion(s)" in m and "vitesse moyenne" in m
               for m in messages)
    assert not any("secret" in m.lower() or "token" in m.lower() for m in messages)


def test_download_without_on_info_support_still_works(harness):
    harness.run()  # le faux download de Recorder n'accepte pas on_info
    assert harness.installed


def test_repair_event_reports_actions_from_the_log(harness, caplog):
    def repair(target, *, is_cancelled=None):
        harness.rec.calls.append("repair")
        harness.rec.repair_is_cancelled = is_cancelled
        logging.getLogger().info("Signature ad-hoc appliquée : %s", target)
        logging.getLogger().info("Réparation de %s : élévation administrateur", target)
        return []

    worker = harness.build()
    worker.steps.repair = repair
    events = collect_events(worker)
    with caplog.at_level(logging.INFO):
        worker.run()
    repair_events = [e for e in events if e[2].startswith("Réparation :")]
    assert len(repair_events) == 1
    level, stage, message = repair_events[0]
    assert (level, stage) == ("INFO", "quarantine")
    assert "signature ad-hoc appliquée" in message
    assert "élévation administrateur : oui" in message
    assert "résultat : réussie" in message
    assert callable(harness.rec.repair_is_cancelled)  # transmis car accepté
    assert harness.rec.repair_is_cancelled() is False


def test_repair_event_without_elevation_and_with_warnings(harness):
    harness.rec.repair_warnings = ["Réparation impossible"]
    worker = harness.build()
    events = collect_events(worker)
    worker.run()
    level, _, message = next(e for e in events if e[2].startswith("Réparation :"))
    assert level == "WARN"
    assert "élévation administrateur : non détectée" in message
    assert "1 avertissement(s)" in message


def test_repair_tap_is_removed_even_if_repair_crashes(harness):
    harness.rec.fail_at["repair"] = RuntimeError("boom")
    before = list(logging.getLogger().handlers)
    harness.run()
    assert logging.getLogger().handlers == before
    assert harness.installed  # non fatal


def test_failure_emits_error_event_and_interrupted_stage(harness):
    harness.rec.fail_at["download"] = Aria2Error("pas de source")
    worker = harness.build()
    events = collect_events(worker)
    worker.run()
    errors = [e for e in events if e[0] == "ERROR"]
    assert len(errors) == 1
    assert errors[0][1] == "download"
    assert "pas de source" in errors[0][2]
    assert any(
        level == "WARN" and "« Téléchargement » interrompue en" in m
        for level, _, m in events
    )


def test_cancel_emits_warn_event(harness):
    harness.rec.cancel_in = "download"
    worker = harness.build()
    events = collect_events(worker)
    worker.run()
    assert ("WARN", "download", "Mise à jour annulée par l'utilisateur") in events or any(
        m == "Mise à jour annulée par l'utilisateur" for _, _, m in events
    )


def test_replace_receives_is_cancelled_only_when_accepted(harness):
    seen = {}

    def replace(staged, target, *, critical, is_cancelled=None):
        seen["probe"] = is_cancelled
        return []

    worker = harness.build()
    worker.steps.replace = replace
    worker.run()
    assert callable(seen["probe"]) and seen["probe"]() is False
    assert harness.installed  # et le faux de Recorder (sans is_cancelled) marche


def test_accepted_kwargs_filters_by_signature():
    def narrow(a, *, x):
        pass

    def wide(a, **kw):
        pass

    candidates = {"x": 1, "y": 2}
    assert install_worker.accepted_kwargs(narrow, candidates) == {"x": 1}
    assert install_worker.accepted_kwargs(wide, candidates) == candidates
    assert install_worker.accepted_kwargs(print, candidates) in ({}, candidates)


# -- description du contenu (même priorité que l'installateur) ----------------


@pytest.mark.parametrize(
    "files, expected",
    [
        (["Foo.tar.gz"], "archive tar"),
        (["Foo.tar.gz", "Foo.zip"], "archive zip"),
        (["Foo.tar.gz", "Foo.zip", "Foo.pkg"], "paquet (.pkg)"),
        (["Foo.tar.gz", "Foo.zip", "Foo.pkg", "Foo.dmg"], "image disque (.dmg)"),
        (["Foo.pkg", "Foo.zip"], "paquet (.pkg)"),
        ([], "inconnu"),
    ],
)
def test_describe_payload_mirrors_installer_priority(tmp_path, files, expected):
    for name in files:
        (tmp_path / name).write_bytes(b"x")

    assert AppInstallWorker._describe_payload(tmp_path) == expected


def test_describe_payload_prefers_a_direct_app(tmp_path):
    (tmp_path / "Foo.app").mkdir()
    (tmp_path / "Foo.dmg").write_bytes(b"x")

    assert AppInstallWorker._describe_payload(tmp_path) == (
        "application (.app) directe"
    )


def test_describe_payload_order_is_the_installer_order():
    from app.core import installer

    kinds = [k for k, _ in installer._NESTED_KINDS]

    assert kinds == ["dmg", "pkg", "zip", "tar"]
    assert set(install_worker._PAYLOAD_LABELS) == set(kinds)


# -- un seul événement journal par échec / annulation -------------------------


class _Tap:
    def __init__(self):
        self.events = []

    def emit(self, event, *args):
        self.events.append(event)


def journal_lines(harness, setup):
    from app.ui.log_events import QtLogHandler

    tap = _Tap()
    handler = QtLogHandler(tap, logging.INFO)
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        setup()
        worker = harness.build()
        events = collect_events(worker)
        worker.run()
    finally:
        root.removeHandler(handler)
    lines = [(e.level, e.message) for e in tap.events]
    lines += [(level, message) for level, _key, message in events]
    return lines


def test_failure_yields_a_single_error_line_in_the_journal(harness):
    lines = journal_lines(
        harness, lambda: harness.rec.fail_at.update(
            download=Aria2Error("pas de source")
        ),
    )

    errors = [m for level, m in lines if level == "ERROR"]
    assert len(errors) == 1 and "pas de source" in errors[0]


@pytest.mark.parametrize(
    "exc",
    [ValueError("bad"), PermissionError("nope"), RuntimeError("boom")],
)
def test_unexpected_failure_yields_a_single_error_line(harness, exc):
    lines = journal_lines(
        harness, lambda: harness.rec.fail_at.update(download=exc)
    )

    assert len([1 for level, _ in lines if level == "ERROR"]) == 1


def test_cancel_yields_a_single_cancel_line_in_the_journal(harness):
    lines = journal_lines(
        harness, lambda: setattr(harness.rec, "cancel_in", "download")
    )

    cancels = [m for _, m in lines if "annulée par l'utilisateur" in m]
    assert len(cancels) == 1
