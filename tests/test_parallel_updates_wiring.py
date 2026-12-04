"""Câblage des mises à jour parallèles, de la protection des lignes en cours,
de l'ordre d'affichage, du journal riche et des menus de la fenêtre."""

import logging
import plistlib
import threading
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt, QThread, Signal
from PySide6.QtGui import QCloseEvent, QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox

from app.core.app_scanner import AppScanner
from app.ui import main_window as mw
from app.ui.log_events import LogEvent, QtLogHandler
from install_fakes import (
    PAGE,
    FakeBatchWorker,
    FakeFactory,
    add_rows,
    click,
    demo_row,
    drain_and_close,
    fake_aria2,
    key_of,
    make_window,
    proxy_index,
    pump,
    wait_until,
)


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def factory():
    return FakeFactory()


@pytest.fixture
def win(qapp, tmp_path, monkeypatch, factory):
    window = make_window(tmp_path, monkeypatch, factory)
    fake_aria2(window, tmp_path)
    FakeBatchWorker.instances.clear()
    yield window
    drain_and_close(window, factory)


@pytest.fixture
def boxes(monkeypatch):
    calls = []
    for kind in ("warning", "information"):
        monkeypatch.setattr(
            mw.QMessageBox, kind,
            staticmethod(
                lambda parent, title, text, _k=kind: calls.append(
                    (_k, title, text)
                )
            ),
        )
    return calls


@pytest.fixture
def fake_workers(monkeypatch):
    """Remplace ScanWorker/UpdateWorker par des doublures sans thread."""
    monkeypatch.setattr(mw, "ScanWorker", FakeBatchWorker)
    monkeypatch.setattr(mw, "UpdateWorker", FakeBatchWorker)
    return FakeBatchWorker.instances


def set_parallel(win, count):
    assert win.settings.set_ui_option("max_parallel_updates", count)


def log_text(win):
    win.log_buffer.flush()
    return win.log_panel.toPlainText()


def delegate(win):
    return win.provider_delegate


# --- plusieurs mises à jour simultanées ---------------------------------------


def test_three_rows_update_concurrently_with_independent_progress(
    win, factory
):
    set_parallel(win, 3)
    add_rows(win, ["Alpha", "Beta", "Gamma"])

    for name in ("Alpha", "Beta", "Gamma"):
        click(win, name)

    assert len(factory.workers) == 3
    assert all(worker.started for worker in factory.workers)
    factory.by_name("Alpha").stage("download")
    factory.by_name("Alpha").advance(30)
    factory.by_name("Beta").stage("extract")
    factory.by_name("Beta").advance(75)

    d = delegate(win)
    assert d.row_progress(key_of("Alpha")) == (pytest.approx(0.30), "Téléchargement")
    assert d.row_progress(key_of("Beta")) == (pytest.approx(0.75), "Décompressage")
    assert d.row_state(key_of("Gamma")) == "progress"
    assert d.row_progress(key_of("Gamma"))[0] == pytest.approx(0.0)
    assert set(d.install_rows) == {
        key_of("Alpha"), key_of("Beta"), key_of("Gamma")
    }


def test_queue_beyond_the_cap_shows_waiting_then_starts(win, factory):
    add_rows(win, ["Alpha", "Beta", "Gamma"])  # plafond par défaut : 2

    for name in ("Alpha", "Beta", "Gamma"):
        click(win, name)

    assert len(factory.workers) == 2
    d = delegate(win)
    assert d.row_state(key_of("Gamma")) == "queued"
    assert d.row_progress(key_of("Gamma")) == (None, "En attente…")

    alpha = factory.by_name("Alpha")
    alpha.succeed()
    alpha.end()

    assert len(factory.workers) == 3
    assert d.row_state(key_of("Gamma")) == "progress"
    assert d.row_state(key_of("Alpha")) is None


def test_duplicate_click_is_ignored_without_modal(win, factory, boxes):
    add_rows(win, ["Alpha"])

    click(win, "Alpha")
    click(win, "Alpha")

    assert len(factory.workers) == 1
    assert boxes == []
    assert "clic ignoré" in log_text(win)
    assert "déjà en cours" in win.status_line.text()


def test_duplicate_click_on_queued_row_is_ignored(win, factory):
    set_parallel(win, 1)
    add_rows(win, ["Alpha", "Beta"])
    click(win, "Alpha")
    click(win, "Beta")

    click(win, "Beta")

    assert len(factory.workers) == 1
    assert win.install_manager.queued_keys() == [key_of("Beta")]


# --- installations et scan/vérification en parallèle ----------------------------


def test_install_does_not_block_a_check_and_vice_versa(
    win, factory, fake_workers
):
    add_rows(win, ["Alpha", "Beta"])
    click(win, "Alpha")

    win.refresh_updates_only()  # une installation tourne : aucun blocage

    (check,) = fake_workers
    assert check.started and win._active_worker is check
    assert win._busy() is True  # le worker, lui, occupe `_busy`

    click(win, "Beta")  # et inversement : installer pendant la vérification
    assert len(factory.workers) == 2
    assert win.install_manager.is_active(key_of("Beta"))


def test_busy_ignores_installs(win, factory):
    add_rows(win, ["Alpha"])
    click(win, "Alpha")

    assert win._active_worker is None
    assert win._busy() is False


def test_install_actions_lock_sources_and_cache_only(win, factory, boxes):
    add_rows(win, ["Alpha"])
    click(win, "Alpha")

    assert not win.action_clear_cache.isEnabled()
    assert not win.action_manage_sources.isEnabled()
    assert win.action_refresh.isEnabled()
    assert win.action_check_updates.isEnabled()
    assert win._sources_locked() is True
    assert "mises à jour en cours" in boxes[-1][2]

    alpha = factory.by_name("Alpha")
    alpha.succeed()
    alpha.end()

    assert win.action_clear_cache.isEnabled()
    assert win.action_manage_sources.isEnabled()
    assert win._sources_locked() is False


# --- agrégat barre / ligne d'état -----------------------------------------------


def test_aggregate_status_and_progress_bar(win, factory):
    set_parallel(win, 2)
    add_rows(win, ["Alpha", "Beta", "Gamma"])
    for name in ("Alpha", "Beta", "Gamma"):
        click(win, name)
    factory.by_name("Alpha").advance(40)
    factory.by_name("Beta").advance(60)

    assert win.progress.value() == 50
    assert not win.progress.isHidden()
    assert win.status_line.text() == (
        "Mises à jour : 2 en cours, 1 en attente — 50%"
    )


def test_scan_worker_owns_the_bar_installs_only_touch_pills(
    win, factory, fake_workers
):
    add_rows(win, ["Alpha", "Beta"])
    click(win, "Alpha")
    win.refresh_updates_only()
    (check,) = fake_workers
    check.progress.emit("Analyse", 40, 2, 5)
    before = win.status_line.text()

    factory.by_name("Alpha").advance(90)

    assert win.status_line.text() == before == "Analyse — 2/5"
    assert win.progress.value() == 40
    assert delegate(win).row_progress(key_of("Alpha"))[0] == pytest.approx(0.9)

    # Le worker se termine : la barre revient à l'agrégat des installations.
    check.finish()
    assert win.status_line.text().startswith("Mises à jour : 1 en cours")
    assert win.progress.value() == 90
    assert not win.progress.isHidden()
    assert not win.cancel_btn.isHidden()


def test_progress_bar_hidden_and_summary_when_all_done(win, factory):
    add_rows(win, ["Alpha", "Beta"])
    click(win, "Alpha")
    click(win, "Beta")
    for name in ("Alpha", "Beta"):
        worker = factory.by_name(name)
        worker.succeed()
        worker.end()

    assert win.progress.isHidden()
    assert win.status_line.text() == "Mises à jour terminées : 2 installées."
    assert win.cancel_btn.isHidden()
    assert "Mises à jour terminées : 2 installées." in log_text(win)


# --- annulation ----------------------------------------------------------------


def test_cancel_button_cancels_running_and_queued_installs(win, factory):
    set_parallel(win, 1)
    add_rows(win, ["Alpha", "Beta"])
    click(win, "Alpha")
    click(win, "Beta")
    assert not win.cancel_btn.isHidden()

    win.cancel_btn.click()
    pump()

    alpha = factory.by_name("Alpha")
    assert alpha.cancel_calls == 1
    assert delegate(win).row_state(key_of("Beta")) is None  # file vidée
    alpha.end()
    assert delegate(win).row_state(key_of("Alpha")) is None
    assert win.install_manager.active_keys() == []
    assert win.cancel_btn.isHidden()
    assert "annulée" in win.status_line.text()


def test_cancel_button_cancels_the_check_not_the_installs(
    win, factory, fake_workers
):
    add_rows(win, ["Alpha"])
    click(win, "Alpha")
    win.refresh_updates_only()
    (check,) = fake_workers

    win.cancel_btn.click()

    assert check.cancel_calls == 1
    assert factory.by_name("Alpha").cancel_calls == 0
    check.finish()
    assert not win.cancel_btn.isHidden()  # il reste des installations
    win.cancel_btn.click()
    assert factory.by_name("Alpha").cancel_calls == 1


def test_row_menu_offers_cancel_for_installing_and_queued_rows(
    win, factory, monkeypatch
):
    set_parallel(win, 1)
    add_rows(win, ["Alpha", "Beta", "Gamma"])
    click(win, "Alpha")
    click(win, "Beta")
    menus = []
    monkeypatch.setattr(win, "_exec_menu", lambda m, pos: menus.append(m))

    def open_menu(name):
        index = proxy_index(win, win._find_row(key_of(name)))
        monkeypatch.setattr(win.table, "indexAt", lambda point: index)
        win._show_row_menu(QPoint(1, 1))
        return {a.text(): a for a in menus[-1].actions()}

    gamma = open_menu("Gamma")
    assert "Annuler la mise à jour" not in gamma
    assert gamma["Revérifier cette installation"].isEnabled()

    beta = open_menu("Beta")  # en attente
    assert beta["Annuler la mise à jour"].isEnabled()
    assert not beta["Revérifier cette installation"].isEnabled()
    beta["Annuler la mise à jour"].trigger()
    pump()
    assert not win.install_manager.is_active(key_of("Beta"))
    assert win.install_manager.is_active(key_of("Alpha"))  # inchangée

    alpha = open_menu("Alpha")  # en cours
    alpha["Annuler la mise à jour"].trigger()
    assert factory.by_name("Alpha").cancel_calls == 1


def test_row_menu_cancel_disabled_during_critical_replacement(
    win, factory, monkeypatch
):
    add_rows(win, ["Alpha"])
    click(win, "Alpha")
    factory.by_name("Alpha").critical = True
    menus = []
    monkeypatch.setattr(win, "_exec_menu", lambda m, pos: menus.append(m))
    index = proxy_index(win, 0)
    monkeypatch.setattr(win.table, "indexAt", lambda point: index)

    win._show_row_menu(QPoint(1, 1))

    actions = {a.text(): a for a in menus[0].actions()}
    assert not actions["Annuler la mise à jour"].isEnabled()


# --- échec ---------------------------------------------------------------------


def test_failure_shows_row_error_log_and_no_modal(win, factory, boxes):
    add_rows(win, ["Alpha", "Beta"])
    click(win, "Alpha")
    click(win, "Beta")
    alpha = factory.by_name("Alpha")
    message = "Échec à l'étape 2/5 « Téléchargement » : aria2 a échoué"

    alpha.event.emit("ERROR", "download", message)  # événement du worker
    alpha.fail("download", message)
    alpha.end()

    assert boxes == []
    d = delegate(win)
    assert d.row_state(key_of("Alpha")) == "error"
    assert d.row_error(key_of("Alpha")) == "aria2 a échoué"
    text = log_text(win)
    assert text.count(message) == 1  # événement + signal : une seule ligne
    assert "[Alpha]" in text
    # Beta tourne encore : la ligne d'état indique l'échec dans l'agrégat.
    assert "1 en cours" in win.status_line.text()
    assert "1 échec" in win.status_line.text()
    # Un échec n'empêche pas les autres.
    assert win.install_manager.is_active(key_of("Beta"))


def test_single_failure_keeps_a_descriptive_status(win, factory):
    add_rows(win, ["Alpha"])
    click(win, "Alpha")
    alpha = factory.by_name("Alpha")

    alpha.fail("install", "Échec à l'étape 4/5 « Installation » : disque plein")
    alpha.end()

    assert win.status_line.text() == (
        "Mise à jour de Alpha impossible : disque plein"
    )
    assert win.progress.isHidden()
    assert delegate(win).row_state(key_of("Alpha")) == "error"


def test_failure_without_worker_event_is_logged_as_error(win, factory):
    add_rows(win, ["Alpha"])
    click(win, "Alpha")

    factory.by_name("Alpha").fail("torrent", "Échec à l'étape 1/5 : réseau")

    assert "Échec à l'étape 1/5 : réseau" in log_text(win)


# --- recheck après installation ----------------------------------------------


def fresh_app(version, path=None):
    def read(p):
        target = path or str(p)
        return {
            "name": "Alpha", "display_name": "Alpha", "path": target,
            "version": version, "bundle_id": "com.example.alpha",
            "build_version": "2", "installation_id": f"path:{target}",
            "latest_version": None, "update_url": None,
        }

    return read


def test_recheck_after_install_without_busy_with_concurrent_check(
    win, factory, fake_workers, monkeypatch
):
    win.cache.load.return_value = {
        key_of("Alpha"): {"name": "Alpha", "version": "1.0",
                          "path": "/Applications/Alpha.app",
                          "latest_version": "2.0"},
        key_of("Beta"): {"name": "Beta", "path": "/Applications/Beta.app"},
    }
    add_rows(win, ["Alpha", "Beta"])
    monkeypatch.setattr(mw, "read_app", fresh_app("2.0"))
    click(win, "Alpha")
    win.refresh_updates_only()
    (check,) = fake_workers
    assert win._active_worker is check  # `_busy()` est vrai pour le worker

    factory.by_name("Alpha").succeed()  # recheck pendant la vérification

    row = win.model.rows[win._find_row(key_of("Alpha"))]
    assert row["version"] == "2.0"
    assert row["build_version"] == "2"
    assert row["by_provider"]["torrentmac"]["latest_version"] == "2.0"
    assert not row["has_update"]
    assert key_of("Alpha") in win._recent_installs
    # Cache : lecture-modification-écriture d'une seule entrée (locale).
    saved = win.cache.save.call_args.args[0]
    assert saved[key_of("Alpha")]["version"] == "2.0"
    assert saved[key_of("Alpha")]["latest_version"] == "2.0"
    assert key_of("Beta") in saved

    # La vérification concurrente n'écrase rien : skip_ids + fusion distante.
    assert key_of("Alpha") in win._skip_ids()
    win.on_row_update(
        0,
        {"installation_id": key_of("Alpha"), "path": "/Applications/Alpha.app",
         "latest_version": "3.0",
         "by_provider": {"torrentmac": {"latest_version": "3.0"}},
         "official_update": {"status": "available", "installed_version": "1.0",
                             "latest_version": "3.0"}},
    )
    row = win.model.rows[win._find_row(key_of("Alpha"))]
    assert row["version"] == "2.0"
    assert row["by_provider"]["torrentmac"]["latest_version"] == "3.0"
    assert row.get("official_update") != {
        "status": "available", "installed_version": "1.0",
        "latest_version": "3.0",
    }

    # Fin de l'installation puis de la vérification : cache réaffirmé et
    # protection récente levée.
    factory.by_name("Alpha").end()
    win.cache.save.reset_mock()
    win.on_updates_done()
    assert win.cache.save.called
    assert win._recent_installs == set()
    assert key_of("Alpha") not in win._skip_ids()


def test_recheck_rekeys_the_row_when_the_path_changes(win, factory, monkeypatch):
    win.cache.load.return_value = {
        key_of("Alpha"): {"name": "Alpha", "path": "/Applications/Alpha.app"}
    }
    add_rows(win, ["Alpha"])
    new_path = "/Applications/Alpha Pro.app"
    monkeypatch.setattr(mw, "read_app", fresh_app("2.0", path=new_path))
    click(win, "Alpha")

    factory.by_name("Alpha").succeed(path=new_path)

    row = win.model.rows[0]
    new_key = f"path:{new_path}"
    assert row["installation_id"] == new_key
    assert row["path"] == new_path
    saved = win.cache.save.call_args.args[0]
    assert new_key in saved and key_of("Alpha") not in saved
    assert {key_of("Alpha"), new_key} <= win._recent_installs


def test_recheck_when_row_missing_logs_a_warning(win, monkeypatch):
    monkeypatch.setattr(mw, "read_app", fresh_app("2.0"))

    win._recheck_installed(
        {"installation_id": key_of("Ghost"), "path": "/Applications/Ghost.app",
         "name": "Ghost"}
    )

    assert "Ligne introuvable" in log_text(win)


# --- protection des lignes en cours lors d'un scan complet -------------------------


class ScanFake:
    def scan_apps(self):
        return {}


def test_full_scan_keeps_inflight_rows_and_their_pill(
    win, factory, fake_workers
):
    add_rows(win, ["Alpha", "Beta", "Gamma"])
    click(win, "Alpha")
    factory.by_name("Alpha").stage("download")
    factory.by_name("Alpha").advance(55)

    win.refresh(force=True)
    (scan,) = fake_workers

    # Remise à zéro : seule la ligne en cours survit, avec sa pilule intacte.
    assert [r["name"] for r in win.model.rows] == ["Alpha"]
    assert delegate(win).row_progress(key_of("Alpha")) == (
        pytest.approx(0.55), "Téléchargement"
    )
    assert scan.kwargs["order"] is win.display_order

    # Résultats du scan : la ligne protégée garde ses champs locaux.
    alpha_scan = demo_row("Alpha", version="0.9")
    alpha_scan["latest_version"] = "5.0"
    alpha_scan["by_provider"] = {"torrentmac": {"latest_version": "5.0"}}
    alpha_scan["official_update"] = {"status": "available"}
    win.on_row_started(alpha_scan)
    assert delegate(win).row_state(key_of("Alpha")) == "progress"
    win.on_item_done(alpha_scan)
    win.on_item_done(demo_row("Beta"))
    win.on_item_done(demo_row("Gamma"))

    names = sorted(r["name"] for r in win.model.rows)
    assert names == ["Alpha", "Beta", "Gamma"]
    alpha = win.model.rows[win._find_row(key_of("Alpha"))]
    assert alpha["version"] == "1.0"  # local intact
    assert alpha["by_provider"]["torrentmac"]["latest_version"] == "5.0"
    assert "official_update" not in alpha
    assert delegate(win).row_state(key_of("Alpha")) == "progress"  # pilule
    assert win._scan_placeholders == set()  # aucune ligne provisoire de Alpha


def test_full_scan_reinserts_protected_row_missing_from_results(
    win, factory, fake_workers
):
    add_rows(win, ["Alpha"])
    click(win, "Alpha")
    win.refresh(force=True)
    # L'app est brièvement absente pendant l'échange : retirée du modèle.
    win.model.remove_row(0)
    assert win.model.rows == []

    win.on_done([])

    assert [r["name"] for r in win.model.rows] == ["Alpha"]
    assert win._scan_protected is None


def test_full_scan_protects_recent_installs_too(
    win, factory, fake_workers, monkeypatch
):
    add_rows(win, ["Alpha", "Beta"])
    monkeypatch.setattr(mw, "read_app", fresh_app("2.0"))
    click(win, "Alpha")
    factory.by_name("Alpha").succeed()
    factory.by_name("Alpha").end()
    assert win.install_manager.active_keys() == []

    win.refresh()

    (row,) = win.model.rows
    assert row["name"] == "Alpha" and row["version"] == "2.0"


def test_scan_row_started_activates_normal_rows_only(win, fake_workers):
    add_rows(win, ["Alpha"])
    win.refresh()
    win.on_row_started(demo_row("Beta"))

    assert key_of("Beta") in delegate(win).active_rows
    assert delegate(win).row_state(key_of("Beta")) is None  # pas de pilule
    win.on_item_done(demo_row("Beta"))
    assert key_of("Beta") not in delegate(win).active_rows


def test_worker_finished_keeps_install_pills(win, factory, fake_workers):
    add_rows(win, ["Alpha", "Beta"])
    click(win, "Alpha")
    win.refresh_updates_only()
    win.on_row_started(demo_row("Beta"))

    win._worker_finished()

    assert delegate(win).row_state(key_of("Alpha")) == "progress"
    assert key_of("Beta") not in delegate(win).active_rows


def make_app(root, name, version="1.0"):
    contents = root / name / "Contents"
    contents.mkdir(parents=True)
    with (contents / "Info.plist").open("wb") as handle:
        plistlib.dump(
            {"CFBundleName": name.removesuffix(".app").lstrip("."),
             "CFBundleShortVersionString": version,
             "CFBundleIdentifier": "com.example." + name.strip(".")},
            handle,
        )


def test_scanner_skips_hidden_temporary_bundles(tmp_path):
    for name in (
        "Real.app",
        ".Real.app.mtu-new-0a1b2c",
        ".Real.app.mtu-old-0a1b2c",
        ".Ghost.app",
    ):
        make_app(tmp_path, name)

    apps = AppScanner(None, tmp_path).scan_apps()

    assert [a["name"] for a in apps.values()] == ["Real"]
    assert list(apps) == [f"path:{tmp_path / 'Real.app'}"]


# --- ordre d'affichage -------------------------------------------------------------


def test_display_order_is_published_debounced(win, monkeypatch):
    published = []
    real = win.display_order.publish
    monkeypatch.setattr(
        win.display_order, "publish",
        lambda ids: published.append(list(ids)) or real(ids),
    )

    add_rows(win, ["Alpha", "Beta", "Gamma"])  # une insertion structurelle
    for _ in range(25):
        win._schedule_order_publish()
    assert published == []  # rien de synchrone : regroupé

    assert wait_until(lambda: published)
    wait_until(lambda: False, timeout=0.2)
    assert len(published) == 1
    assert win.display_order.snapshot() == [
        key_of("Alpha"), key_of("Beta"), key_of("Gamma")
    ]


def test_display_order_follows_sort_and_filter(win):
    add_rows(win, ["Alpha", "Beta", "Gamma"])
    win.table.sortByColumn(1, Qt.AscendingOrder)
    assert wait_until(
        lambda: win.display_order.snapshot()
        == [key_of("Alpha"), key_of("Beta"), key_of("Gamma")]
    )

    win.table.sortByColumn(1, Qt.DescendingOrder)
    assert wait_until(
        lambda: win.display_order.snapshot()
        == [key_of("Gamma"), key_of("Beta"), key_of("Alpha")]
    )

    win.search.setText("bet")
    assert wait_until(lambda: win.display_order.snapshot() == [key_of("Beta")])

    win.search.setText("")
    win.proxy.set_update_only(True)  # aucune MAJ réelle : tout est filtré
    win._toggle_update_only_from_menu()  # rebascule : visible de nouveau
    assert wait_until(lambda: len(win.display_order.snapshot()) == 3)


def test_display_order_republished_on_view_mode_change(win):
    add_rows(win, ["Alpha"])
    assert wait_until(lambda: win.display_order.snapshot() == [key_of("Alpha")])
    win.model.rows[0]["best_update"] = None

    win.set_view_mode("compact", persist=False)  # filtre MAJ + meilleure source

    assert wait_until(lambda: win.display_order.snapshot() == [])


def test_workers_receive_order_and_skip_ids(win, factory, fake_workers):
    add_rows(win, ["Alpha", "Beta"])
    click(win, "Alpha")
    win._recent_installs.add(key_of("Beta"))
    win._update_protected_snapshot()

    win.refresh_updates_only()

    (check,) = fake_workers
    assert check.kwargs["order"] is win.display_order
    assert check.kwargs["max_parallel"] == win.settings.get_ui_option(
        "max_parallel_apps"
    )
    assert check.kwargs["skip_ids"]() == {key_of("Alpha"), key_of("Beta")}
    # publié juste avant le démarrage, sans attendre la minuterie
    assert win.display_order.snapshot() == [key_of("Alpha"), key_of("Beta")]
    check.finish()

    win.refresh()
    scan = fake_workers[-1]
    assert scan.kwargs["order"] is win.display_order
    assert scan.kwargs["max_parallel"] == 6


def test_explicit_single_row_recheck_lifts_recent_protection(
    win, factory, fake_workers
):
    """« Revérifier » sur une installation récente ne doit pas être ignoré."""
    add_rows(win, ["Alpha", "Beta"])
    win._recent_installs.update({key_of("Alpha"), key_of("Beta")})
    win._update_protected_snapshot()

    win._update_single_row(win._find_row(key_of("Alpha")))

    (check,) = fake_workers
    assert check.kwargs["skip_ids"]() == {key_of("Beta")}  # Alpha vérifiée
    assert key_of("Alpha") not in win._recent_installs
    assert key_of("Beta") in win._recent_installs  # les autres restent protégées
    assert "vient d'être mise à jour" in log_text(win)
    assert "revérification demandée" in log_text(win)


def test_single_row_recheck_keeps_protection_of_an_active_install(
    win, factory, fake_workers
):
    add_rows(win, ["Alpha"])
    click(win, "Alpha")  # installation en cours
    win._recent_installs.add(key_of("Alpha"))
    win._update_protected_snapshot()

    win._update_single_row(win._find_row(key_of("Alpha")))

    assert key_of("Alpha") in win._recent_installs
    assert key_of("Alpha") in fake_workers[-1].kwargs["skip_ids"]()


def test_full_check_still_skips_recent_installs(win, fake_workers):
    add_rows(win, ["Alpha"])
    win._recent_installs.add(key_of("Alpha"))
    win._update_protected_snapshot()

    win.refresh_updates_only()

    assert fake_workers[-1].kwargs["skip_ids"]() == {key_of("Alpha")}


def test_exec_menu_deletes_the_menu_after_use(win, monkeypatch):
    from PySide6.QtWidgets import QMenu

    deleted = []
    menu = QMenu(win)
    monkeypatch.setattr(menu, "exec", lambda pos: "chosen")
    monkeypatch.setattr(menu, "deleteLater", lambda: deleted.append(True))

    assert win._exec_menu(menu, QPoint(0, 0)) == "chosen"

    assert deleted == [True]


def test_exec_menu_deletes_the_menu_even_when_exec_raises(win, monkeypatch):
    from PySide6.QtWidgets import QMenu

    deleted = []
    menu = QMenu(win)

    def boom(pos):
        raise RuntimeError("x")

    monkeypatch.setattr(menu, "exec", boom)
    monkeypatch.setattr(menu, "deleteLater", lambda: deleted.append(True))

    with pytest.raises(RuntimeError):
        win._exec_menu(menu, QPoint(0, 0))

    assert deleted == [True]


def real_exec_menu(win):
    """_exec_menu réel, avec exec() neutralisé (aucune boucle modale)."""
    from PySide6.QtWidgets import QMenu

    original = type(win)._exec_menu

    def run(menu, pos):
        menu.exec = lambda p=None: None
        return original(win, menu, pos)

    return run


def test_row_menus_do_not_accumulate(win, monkeypatch):
    from PySide6.QtWidgets import QMenu

    add_rows(win, ["Alpha"])
    index = proxy_index(win, 0)
    monkeypatch.setattr(win.table, "indexAt", lambda point: index)
    monkeypatch.setattr(win, "_exec_menu", real_exec_menu(win))
    before = len(win.findChildren(QMenu))  # menus permanents (barre de menus)

    for _ in range(5):
        win._show_row_menu(QPoint(1, 1))
    assert len(win.findChildren(QMenu)) == before + 5
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    assert len(win.findChildren(QMenu)) == before


def test_skip_ids_is_a_thread_safe_snapshot(win, factory):
    add_rows(win, ["Alpha"])
    click(win, "Alpha")
    seen = []
    thread = threading.Thread(target=lambda: seen.append(win._skip_ids()))
    thread.start()
    thread.join()

    assert seen == [{key_of("Alpha")}]


# --- journal riche ------------------------------------------------------------


def test_log_events_flow_through_the_buffer_into_the_panel(win):
    win._log("WARN", "attention", app="Alpha", stage="téléchargement")

    text = win.log_panel.toPlainText()
    assert "[Alpha] [téléchargement] attention" in text


def test_log_from_a_worker_thread_reaches_the_panel_via_the_signal(win):
    class Emitter(QThread):
        log = Signal(object)

        def run(self):
            self.log.emit(LogEvent(1.0, "INFO", "Alpha", "vérification", "ok"))

    thread = Emitter()
    thread.log.connect(win._on_worker_log)
    thread.start()
    thread.wait(2000)
    wait_until(lambda: False, timeout=0.1)
    win.log_buffer.flush()

    assert "[Alpha] [vérification] ok" in win.log_panel.toPlainText()


def test_batch_worker_log_signal_is_connected(win, fake_workers):
    add_rows(win, ["Alpha"])
    win.refresh_updates_only()
    (check,) = fake_workers

    check.log.emit(LogEvent(2.0, "ERROR", "Alpha", "vérification", "échec x"))
    win.log_buffer.flush()

    assert "[Alpha] [vérification] échec x" in win.log_panel.toPlainText()


def test_manager_events_are_logged_with_app_and_stage(win, factory):
    add_rows(win, ["Alpha"])
    click(win, "Alpha")

    factory.by_name("Alpha").event.emit("WARN", "install", "scripts non exécutés")
    pump()

    assert "[Alpha] [installation] scripts non exécutés" in log_text(win)


def test_logging_records_reach_the_panel(win):
    logging.warning("Problème du module installer")
    win.log_buffer.flush()

    assert "Problème du module installer" in win.log_panel.toPlainText()


def qt_handlers():
    return [
        h for h in logging.getLogger().handlers if isinstance(h, QtLogHandler)
    ]


def test_log_handler_is_not_stacked_and_removed_on_close(
    win, qapp, tmp_path, monkeypatch
):
    assert len(qt_handlers()) == 1
    other = make_window(tmp_path, monkeypatch)
    try:
        assert len(qt_handlers()) == 1  # l'ancien a été remplacé
        assert qt_handlers()[0]._buffer is other.log_buffer
    finally:
        other.close()
    assert qt_handlers() == []


def test_copy_button_copies_the_whole_log(win):
    win._log("INFO", "ligne à copier", app="Alpha")
    QGuiApplication.clipboard().clear()

    win.log_title_bar.copy_requested.emit()

    assert "ligne à copier" in QGuiApplication.clipboard().text()


def test_legacy_panel_append_still_works(win):
    win.log_panel.append("[TEST] ligne")
    assert "ligne" in win.log_panel.toPlainText()


# --- menu du bouton source (vue compacte) et zone de mise à jour ---------------


def source_row(win):
    add_rows(win, ["Alpha"])
    win.model.rows[0]["best_update"] = {
        "label": "TorrentMac", "version": "2.0",
        "url": "https://example.com/alpha", "is_torrent": True,
        "others": [
            {"label": "Autre", "version": "1.9",
             "url": "https://example.com/other", "is_torrent": False},
        ],
    }
    return proxy_index(win, 0)


def test_source_menu_is_built_from_entries_and_shown_via_exec_menu(
    win, monkeypatch
):
    index = source_row(win)
    shown = []
    monkeypatch.setattr(
        win, "_exec_menu", lambda menu, pos: shown.append((menu, pos))
    )
    opened = []
    monkeypatch.setattr(win, "open_external", opened.append)
    hidden = []
    monkeypatch.setattr(win, "exclude_row", hidden.append)

    win.provider_delegate.source_menu_requested.emit(index, QPoint(10, 20))

    (menu, pos), = shown
    assert pos == QPoint(10, 20)
    actions = menu.actions()
    assert [a.isSeparator() for a in actions] == [False, False, True, False]
    assert actions[0].text().startswith("Ouvrir la page de")
    assert actions[3].text() == "Ignorer les mises à jour"
    actions[0].trigger()
    actions[1].trigger()
    actions[3].trigger()
    assert opened == [
        "https://example.com/alpha", "https://example.com/other"
    ]
    assert hidden == [0]


def test_source_menu_without_links_only_offers_hide(win, monkeypatch):
    add_rows(win, ["Alpha"])
    win.model.rows[0]["best_update"] = None
    shown = []
    monkeypatch.setattr(win, "_exec_menu", lambda m, p: shown.append(m))

    win._show_source_menu(proxy_index(win, 0), QPoint(0, 0))

    (menu,) = shown
    assert [a.text() for a in menu.actions()] == ["Ignorer les mises à jour"]


def test_source_menu_hide_really_hides_the_installation(win, monkeypatch):
    index = source_row(win)
    shown = []
    monkeypatch.setattr(win, "_exec_menu", lambda m, p: shown.append(m))

    win._show_source_menu(index, QPoint(0, 0))
    shown[0].actions()[-1].trigger()

    assert key_of("Alpha") in win.settings.get_hidden_installations()


def test_hide_requested_signal_still_hides(win):
    add_rows(win, ["Alpha"])

    win.provider_delegate.hide_requested.emit(proxy_index(win, 0))

    assert key_of("Alpha") in win.settings.get_hidden_installations()


def test_update_clicked_from_column_one_maps_through_the_proxy(win, factory):
    add_rows(win, ["Alpha", "Beta"])
    win.table.sortByColumn(1, Qt.DescendingOrder)  # proxy 0 = Beta (source 1)
    pump()

    win.provider_delegate.update_clicked.emit(win.proxy.index(0, 1))
    pump()

    assert win.install_manager.active_keys() == [key_of("Beta")]
    assert [w.row["name"] for w in factory.workers] == ["Beta"]


# --- menus de parallélisme -----------------------------------------------------


def test_parallel_updates_menu_persists_and_pumps(win, factory, monkeypatch):
    set_parallel(win, 1)
    add_rows(win, ["Alpha", "Beta"])
    click(win, "Alpha")
    click(win, "Beta")
    assert len(factory.workers) == 1
    pumped = []
    real_pump = win.install_manager.pump
    monkeypatch.setattr(
        win.install_manager, "pump", lambda: pumped.append(1) or real_pump()
    )

    assert sorted(win.parallel_updates_actions) == [1, 2, 3, 4]
    win.parallel_updates_actions[2].trigger()
    pump()

    assert pumped == [1]
    assert win.settings.get_ui_option("max_parallel_updates") == 2
    assert len(factory.workers) == 2  # la file avance sans attendre
    assert win.parallel_updates_actions[2].isChecked()


def test_parallel_menus_reflect_saved_settings(win, qapp, tmp_path, monkeypatch):
    assert win.parallel_updates_actions[2].isChecked()  # défaut
    assert win.parallel_checks_actions[6].isChecked()  # défaut
    assert sorted(win.parallel_checks_actions) == [1, 2, 4, 6, 8, 12]

    win.parallel_checks_actions[8].trigger()
    win.parallel_updates_actions[4].trigger()

    assert win.settings.get_ui_option("max_parallel_apps") == 8
    assert win.settings.get_ui_option("max_parallel_updates") == 4
    assert win._max_parallel() == 8
    assert not win.parallel_checks_actions[6].isChecked()  # exclusif
    other = make_window(tmp_path, monkeypatch)
    try:
        assert other.parallel_checks_actions[8].isChecked()
        assert other.parallel_updates_actions[4].isChecked()
    finally:
        other.close()


def test_parallel_menus_are_in_the_options_menu(win):
    titles = [
        a.menu().title() for a in win.actions_menu.actions() if a.menu()
    ]
    assert "Mises à jour simultanées" in titles
    assert "Vérifications simultanées" in titles


# --- fermeture -----------------------------------------------------------------


def yes(monkeypatch, asked=None):
    monkeypatch.setattr(
        mw.QMessageBox, "question",
        staticmethod(
            lambda parent, title, text, *a: (
                asked.append(text) if asked is not None else None
            ) or QMessageBox.Yes
        ),
    )


def test_close_with_a_critical_install_is_blocked(win, factory, boxes):
    add_rows(win, ["Alpha", "Beta"])
    click(win, "Alpha")
    click(win, "Beta")
    factory.by_name("Beta").critical = True
    event = Mock()

    win.closeEvent(event)

    event.ignore.assert_called_once()
    assert all(w.cancel_calls == 0 for w in factory.workers)
    assert boxes == [
        ("information", "Mise à jour en cours",
         "Remplacement en cours : attends la fin avant de fermer.")
    ]


def test_close_asks_once_then_cancels_and_closes(win, factory, monkeypatch):
    asked = []
    yes(monkeypatch, asked)
    add_rows(win, ["Alpha", "Beta", "Gamma"])
    for name in ("Alpha", "Beta", "Gamma"):
        click(win, name)  # 2 en cours + 1 en attente
    event = QCloseEvent()

    win.closeEvent(event)

    assert asked == ["Annuler 3 mises à jour et fermer ?"]
    assert event.isAccepted()
    assert len(factory.workers) == 2
    assert all(w.cancel_calls >= 1 for w in factory.workers)
    assert win.install_manager._closed
    assert win.install_manager.queued_keys() == []
    assert qt_handlers() == []
    win.setEnabled(True)


def test_close_declined_leaves_everything_running(win, factory, monkeypatch):
    monkeypatch.setattr(
        mw.QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.No)
    )
    add_rows(win, ["Alpha"])
    click(win, "Alpha")
    event = Mock()

    win.closeEvent(event)

    event.ignore.assert_called_once()
    assert factory.by_name("Alpha").cancel_calls == 0
    assert win.install_manager.is_active(key_of("Alpha"))


def test_close_singular_question(win, factory, monkeypatch):
    asked = []
    yes(monkeypatch, asked)
    add_rows(win, ["Alpha"])
    click(win, "Alpha")

    win.closeEvent(QCloseEvent())

    assert asked == ["Annuler 1 mise à jour et fermer ?"]
    win.setEnabled(True)


def test_close_waits_with_one_global_deadline(win, factory, monkeypatch):
    yes(monkeypatch)
    monkeypatch.setattr(mw, "CLOSE_WAIT_MS", 1000)
    add_rows(win, ["Alpha", "Beta"])
    click(win, "Alpha")
    click(win, "Beta")
    scan = FakeBatchWorker()
    scan.wait_delay = 0.3  # le worker consomme une partie de l'échéance
    win._active_worker = scan
    for worker in factory.workers:
        worker.wait_result = True
    event = QCloseEvent()

    win.closeEvent(event)

    assert scan.wait_calls == [1000]
    waits = [w.wait_calls for w in factory.workers]
    assert all(len(calls) >= 1 for calls in waits)
    # budget restant < budget initial : pas 1000 ms par worker
    assert all(calls[0] < 1000 - 250 for calls in waits)
    assert event.isAccepted()
    win.setEnabled(True)
    win._active_worker = None


def test_close_is_ignored_while_installs_are_still_stopping(
    win, factory, monkeypatch
):
    yes(monkeypatch)
    add_rows(win, ["Alpha"])
    click(win, "Alpha")
    factory.by_name("Alpha").wait_result = False
    event = Mock()

    win.closeEvent(event)

    event.ignore.assert_called_once()
    assert win.status_line.text() == (
        "Annulation en cours : réessaie dans un instant."
    )
    assert not win.install_manager._closed  # la fenêtre reste utilisable
    assert win.isEnabled()
    assert len(qt_handlers()) == 1  # journal toujours actif


def test_close_with_scan_worker_and_installs_asks_one_question(
    win, factory, monkeypatch, fake_workers
):
    asked = []
    yes(monkeypatch, asked)
    add_rows(win, ["Alpha"])
    click(win, "Alpha")
    win.refresh_updates_only()
    (check,) = fake_workers

    win.closeEvent(QCloseEvent())

    assert asked == ["Annuler 1 mise à jour et fermer ?"]
    assert check.cancel_calls == 1
    win.setEnabled(True)
    win._active_worker = None


def test_no_dialog_when_closing_an_idle_window(win, monkeypatch):
    monkeypatch.setattr(
        mw.QMessageBox, "question",
        staticmethod(lambda *a, **k: pytest.fail("aucune question")),
    )
    event = QCloseEvent()

    win.closeEvent(event)

    assert event.isAccepted()


# --- intégration : vrai AppInstallWorker, étapes factices ------------------------


def test_real_worker_logs_with_app_and_stage_and_merges_extract_warnings(
    qapp, tmp_path, monkeypatch
):
    from app.ui.install_worker import AppInstallWorker, InstallSteps

    def fetch(page_url, torrents_dir):
        path = tmp_path / "t.torrent"
        path.write_bytes(b"t")
        return path

    def download(torrent, content, control, *, on_progress, **kwargs):
        logging.warning("message du téléchargeur")
        on_progress(5, 10, 1)
        return []

    def extract(content, row, stage, mnt, *, is_cancelled=None,
                on_progress=None, warnings=None):
        logging.warning("message de l'extracteur")
        warnings.append("scripts non exécutés")
        app = stage / "Alpha.app"
        (app / "Contents").mkdir(parents=True)
        return app

    def replace(staged, target, *, critical, is_cancelled=None):
        return ["remplacement avec réserve"]

    steps = InstallSteps(
        fetch_torrent=fetch,
        find_aria2c=lambda: tmp_path / "aria2c",
        download=download,
        extract=extract,
        replace=replace,
        repair=None,
        unquarantine=None,
    )
    window = make_window(tmp_path, monkeypatch)
    window.install_manager._worker_factory = AppInstallWorker
    window.install_manager._steps_factory = lambda: steps
    apps_dir = tmp_path / "apps"
    apps_dir.mkdir()
    add_rows(window, ["Alpha"])
    try:
        accepted = window.install_manager.submit(
            key_of("Alpha"),
            window.model.rows[0],
            PAGE,
            torrents_dir=tmp_path / "torrents",
            work_root=tmp_path / "work",
            applications_dir=apps_dir,
        )
        assert accepted
        assert wait_until(
            lambda: not window.install_manager.active_keys(), timeout=15
        )
        wait_until(lambda: False, timeout=0.2)
        window.log_buffer.flush()
        text = window.log_panel.toPlainText()

        # logging.* des étapes : attribué à l'application et à l'étape
        assert "[Alpha] [téléchargement] message du téléchargeur" in text
        assert "[Alpha] [décompressage] message de l'extracteur" in text
        # avertissements : extraction + remplacement, journalisés en WARN
        assert "scripts non exécutés" in text
        assert "remplacement avec réserve" in text
        assert text.count("scripts non exécutés") == 1  # sans doublon
        assert "Mises à jour terminées : 1 installée." in text
        assert key_of("Alpha") in window._recent_installs
        # le contexte du thread de l'interface n'est pas pollué
        logging.warning("après installation")
        window.log_buffer.flush()
        assert "[Alpha] [installation] après installation" not in (
            window.log_panel.toPlainText()
        )
    finally:
        window.close()


def test_worker_context_is_cleared_after_run(tmp_path):
    from app.ui.install_worker import AppInstallWorker, InstallSteps
    from app.ui.log_events import LOG_APP, LOG_STAGE

    seen = {}

    def fetch(page_url, torrents_dir):
        seen["during"] = (LOG_APP.get(), LOG_STAGE.get())
        raise RuntimeError("stop")

    worker = AppInstallWorker(
        demo_row("Alpha"), PAGE, torrents_dir=tmp_path / "t",
        work_root=tmp_path / "w", steps=InstallSteps(fetch_torrent=fetch),
    )
    worker.run()  # synchrone : même thread, contexte observable

    assert seen["during"] == ("Alpha", "téléchargement")
    assert (LOG_APP.get(), LOG_STAGE.get()) == (None, None)


def test_extract_without_warnings_support_still_works(tmp_path):
    from app.ui.install_worker import AppInstallWorker, InstallSteps

    def fetch(page_url, torrents_dir):
        path = tmp_path / "t.torrent"
        path.write_bytes(b"t")
        return path

    def extract(content, row, stage, mnt, *, is_cancelled=None):  # ancien
        app = stage / "Alpha.app"
        (app / "Contents").mkdir(parents=True)
        return app

    steps = InstallSteps(
        fetch_torrent=fetch,
        find_aria2c=lambda: tmp_path / "aria2c",
        download=lambda *a, **k: [],
        extract=extract,
        replace=lambda staged, target, *, critical, **k: [],
        repair=None,
        unquarantine=None,
    )
    apps = tmp_path / "apps"
    apps.mkdir()
    worker = AppInstallWorker(
        demo_row("Alpha"), PAGE, torrents_dir=tmp_path / "t",
        work_root=tmp_path / "w", applications_dir=apps, steps=steps,
    )
    done = []
    worker.installed.connect(done.append)

    worker.run()

    assert done and done[0]["warnings"] == []
