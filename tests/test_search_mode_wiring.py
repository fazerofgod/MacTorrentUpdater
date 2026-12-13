"""Mode Search : bascule, recherche, actions de ligne, cycle d'installation."""

import threading
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QItemSelectionModel, QRect, QPoint, Qt
from PySide6.QtWidgets import QApplication, QLineEdit

from app.core.scraper import SearchCancelled
from app.ui import main_window as mw
from app.ui.row_key import is_search_key
from app.ui.search_model import INSTALL_ONLY_REASON
from app.ui.search_page import EMPTY_HINT, INSTRUCTION, LOADING
from app.ui.search_worker import SearchWorker
from install_fakes import (
    FakeBatchWorker,
    FakeFactory,
    add_rows,
    drain_and_close,
    fake_aria2,
    make_window,
    pump,
    wait_until,
)

TM_PAGE = "https://torrentmac.net/alpha-1-0/"
TM_PAGE_B = "https://torrentmac.net/beta-2-0/"
C411_PAGE = "http://localhost:9696/details/42"
C411_TORRENT = "http://localhost:9696/dl/42.torrent?apikey=SECRET123"


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def providers():
    return [
        SimpleNamespace(
            name="torrentmac", label="TorrentMac", is_torrent=True,
            supports_free_search=True,
        ),
        SimpleNamespace(
            name="c411", label="C411", is_torrent=True,
            supports_free_search=True,
        ),
        SimpleNamespace(
            name="homebrew", label="Homebrew", is_torrent=False,
            supports_free_search=False,
        ),
    ]


NO_C411_TORRENT = "Torrent C411 absent ou invalide"
INFOHASH = "9b3b" + "0" * 36


def tm_hit(title="Alpha 1.0", page=TM_PAGE, version="1.0"):
    return {
        "provider": "torrentmac", "title": title, "version": version,
        "page_url": page, "torrent_url": "", "downloads": [],
        "size": None, "seeders": None, "published": "", "guid": page,
    }


def c411_hit(title="Gamma 3"):
    return {
        "provider": "c411", "title": title, "version": "",
        "page_url": C411_PAGE, "torrent_url": C411_TORRENT,
        "downloads": [
            {"label": "Torrent", "url": C411_TORRENT, "kind": "torrent"}
        ],
        "size": 1_000_000, "seeders": 5, "published": "", "guid": "g",
    }


def found(hits, errors=None, skipped=("homebrew",)):
    return {
        "hits": list(hits),
        "errors": dict(errors or {}),
        "skipped": list(skipped),
    }


class FakeScraper:
    supports_cancel = True

    def __init__(self, results=None, gate=None):
        self.providers = providers()
        self.results = results or {}
        self.gate = gate
        self.calls = []

    def search_free(self, query, cancel=None):
        self.calls.append(query)
        if self.gate is not None:
            while not self.gate.wait(0.01):
                if cancel is not None and cancel.is_set():
                    raise SearchCancelled()
        return self.results.get(query, found([]))


@pytest.fixture
def factory():
    return FakeFactory()


def build_window(tmp_path, monkeypatch, factory, scraper=None):
    window = make_window(tmp_path, monkeypatch, factory)
    window.scraper = scraper or FakeScraper()
    window._ensure_provider_columns()
    return window


@pytest.fixture
def scraper():
    return FakeScraper({
        "alpha": found([tm_hit(), c411_hit()]),
        "beta": found(
            [tm_hit(), tm_hit("Beta 2.0", TM_PAGE_B, "2.0")],
            errors={"c411": "Délai dépassé"},
        ),
    })


@pytest.fixture
def win(qapp, tmp_path, monkeypatch, factory, scraper):
    window = build_window(tmp_path, monkeypatch, factory, scraper)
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


def to_search(win):
    win.mode_buttons["search"].click()
    pump()


def run_search(win, text):
    page = win.search_page
    page.input.setText(text)
    page.search_btn.click()
    assert wait_until(lambda: win._active_worker is None, 10)
    pump()


def search_index(win, source_row, column=None):
    page = win.search_page
    model = page.model
    column = model.action_column if column is None else column
    return page.proxy.mapFromSource(model.index(source_row, column))


def row_position(win, provider):
    return next(
        i for i, r in enumerate(win.search_page.model.rows)
        if r["provider"] == provider
    )


def spy_submit(win, monkeypatch):
    calls = []
    monkeypatch.setattr(
        win.install_manager, "submit",
        lambda *a, **k: calls.append((a, k)) or True,
    )
    return calls


def log_text(win):
    win.log_buffer.flush()
    return win.log_panel.toPlainText()


# --- bascule des modes ----------------------------------------------------


def test_toggle_labels_and_default_mode(win):
    assert [b.text() for b in win.mode_buttons.values()] == [
        "Updates", "Search"
    ]
    assert win.mode_buttons["updates"].isChecked()
    assert win.stack.currentWidget() is win.main_page
    assert win.settings.get_ui_option("app_mode") == "updates"


def test_app_mode_option_rejects_unknown_values(win):
    assert win.settings.set_ui_option("app_mode", "search") is True
    assert win.settings.set_ui_option("app_mode", "bogus") is False
    assert win.settings.get_ui_option("app_mode") == "search"


def test_header_with_toggle_keeps_the_window_minimum_narrow(win):
    # Un en-tête trop large rognerait le panneau de journal (520 px par défaut
    # sur une fenêtre de 1440 px).
    assert win.centralWidget().minimumSizeHint().width() <= 1440 - 560


def test_toggle_switches_pages_and_hides_inventory_controls(win):
    to_search(win)
    assert win.stack.currentWidget() is win.search_page
    assert win.mode_buttons["search"].isChecked()
    for widget in (win.scan_match_btn, win.segmented, win.state_legend,
                   win.search):
        assert widget.isHidden()
    assert not win.mode_segmented.isHidden()

    win.mode_buttons["updates"].click()
    pump()
    assert win.stack.currentWidget() is win.main_page
    for widget in (win.scan_match_btn, win.segmented, win.search):
        assert not widget.isHidden()
    assert not win.state_legend.isHidden()


def test_toggle_preserves_each_views_state(win):
    add_rows(win, ["Alpha", "Beta", "Gamma"])
    win.search.setText("Bet")
    page = win.search_page
    win.search_controller.sync_columns()  # colonnes posées à la 1re entrée
    page.model.add_hits(
        [tm_hit(), tm_hit("Beta 2.0", TM_PAGE_B, "2.0"), c411_hit()], "x"
    )
    page.input.setText("un deux")
    page.table.selectRow(1)
    win.table.selectRow(0)
    win.table.verticalScrollBar().setValue(0)
    updates_rows = [dict(r) for r in win.model.rows]

    to_search(win)
    win.mode_buttons["updates"].click()
    to_search(win)
    win.mode_buttons["updates"].click()
    pump()

    assert win.search.text() == "Bet"
    assert win.model.rows == updates_rows
    assert win.table.selectionModel().selectedRows()[0].row() >= 0
    assert page.input.text() == "un deux"
    assert len(page.model.rows) == 3
    assert [i.row() for i in page.table.selectionModel().selectedRows()] == [1]


def test_mode_is_persisted_and_restored(qapp, tmp_path, monkeypatch, factory):
    first = build_window(tmp_path, monkeypatch, factory)
    second = None
    try:
        to_search(first)
        assert first.settings.get_ui_option("app_mode") == "search"
        second = build_window(tmp_path, monkeypatch, FakeFactory())
        assert second.mode_controller.mode == "search"
        assert second.stack.currentWidget() is second.search_page
        assert second.mode_buttons["search"].isChecked()
        assert second.scan_match_btn.isHidden()
        second.mode_buttons["updates"].click()
        assert second.settings.get_ui_option("app_mode") == "updates"
    finally:
        if second is not None:
            drain_and_close(second)
        drain_and_close(first, factory)


def test_excluded_page_hides_toggle_and_returns_to_current_mode(win):
    to_search(win)
    win.exclusions_controller.show_excluded_view()
    pump()
    assert win.stack.currentWidget() is win.excluded_page
    assert win.mode_segmented.isHidden()
    assert "Retour" in win.actions_btn.text()

    win._options_clicked()  # « ← Retour » : revient à la page du mode
    pump()
    assert win.stack.currentWidget() is win.search_page
    assert not win.mode_segmented.isHidden()
    assert "Retour" not in win.actions_btn.text()

    win.mode_buttons["updates"].click()
    win.exclusions_controller.show_excluded_view()
    win.exclusions_controller.show_main_view()
    pump()
    assert win.stack.currentWidget() is win.main_page


def test_entering_search_focuses_input(win):
    win.show()
    try:
        win.activateWindow()
        pump()
        to_search(win)
        assert win.search_page.input.hasFocus() or not win.isActiveWindow()
        # Sans fenêtre active (hors écran) Qt ne donne pas le focus : on
        # vérifie au moins que la page l'a demandé à son champ de saisie.
        assert win.search_page.focusWidget() in (win.search_page.input, None)
    finally:
        win.hide()


# --- recherche de bout en bout --------------------------------------------


def test_search_end_to_end_replaces_previous_results(win, scraper):
    to_search(win)
    run_search(win, "alpha")
    page = win.search_page
    assert scraper.calls == ["alpha"]
    names = sorted(r["name"] for r in page.model.rows)
    assert names == ["Alpha 1.0", "Gamma 3"]
    assert all(is_search_key(r["installation_id"]) for r in page.model.rows)
    assert page.status_label.text() == "2 résultats"

    # Nouvelle recherche : les résultats précédents sont REMPLACÉS.
    run_search(win, "beta")
    assert scraper.calls == ["alpha", "beta"]
    assert sorted(r["name"] for r in page.model.rows) == [
        "Alpha 1.0", "Beta 2.0"
    ]
    status = page.status_label.text()
    assert status.startswith("2 résultats")
    assert "1 source en erreur" in status and "C411" in status
    assert "doublon" not in status
    # « sans recherche libre » : infobulle seulement, jamais la ligne visible.
    assert "sans recherche libre" not in status
    assert "Homebrew" in page.status_label.toolTip()
    assert "Délai dépassé" in page.status_label.toolTip()
    # Chaque ligne ne porte que la dernière requête.
    assert page.model.rows[0]["queries"] == {"beta"}


def test_commas_are_not_separators(win, scraper):
    to_search(win)
    run_search(win, "  alpha,   beta ")
    assert scraper.calls == ["alpha, beta"]  # une requête, espaces réduits


def test_search_logs_through_the_window_journal(win):
    to_search(win)
    run_search(win, "alpha")
    text = log_text(win)
    assert "« alpha » : 2 résultat(s)" in text
    assert "Bilan" in text
    assert "SECRET123" not in text


def test_search_model_has_only_free_search_provider_columns(win):
    to_search(win)
    assert win.search_page.model.provider_columns == ["torrentmac", "c411"]


def test_empty_states(win):
    to_search(win)
    page = win.search_page
    assert not page.overlay.isHidden()
    assert page.overlay.text() == INSTRUCTION
    run_search(win, "introuvable")
    assert page.model.rows == []
    assert not page.overlay.isHidden()
    assert page.overlay.text() == "Aucun résultat pour « introuvable »"
    assert page.status_label.text().startswith("Aucun résultat")
    run_search(win, "alpha")
    assert page.overlay.isHidden()
    page.clear_all()
    assert not page.overlay.isHidden()
    assert page.overlay.text() == INSTRUCTION


def test_empty_input_is_a_noop_that_keeps_rows_and_focus(win, scraper):
    to_search(win)
    run_search(win, "alpha")
    page = win.search_page
    before = [dict(r) for r in page.model.rows]
    status = page.status_label.text()
    assert before
    for text in ("", "   ", "\t "):
        page.input.setText(text)
        page.search_btn.click()
        pump()
        page.input.returnPressed.emit()
        pump()
        assert win._active_worker is None
        assert scraper.calls == ["alpha"]  # aucun worker
        assert page.model.rows == before  # rien n'est vidé
        assert page.status_label.text() == EMPTY_HINT != status
    assert page.focusWidget() in (page.input, None)


def test_enter_in_the_field_launches_the_search(win, scraper):
    to_search(win)
    page = win.search_page
    page.input.setText("alpha")
    page.input.returnPressed.emit()
    assert wait_until(lambda: win._active_worker is None, 10)
    pump()
    assert scraper.calls == ["alpha"]
    assert len(page.model.rows) == 2


def test_search_field_looks_like_the_updates_filter(win):
    page = win.search_page
    assert isinstance(page.input, QLineEdit)
    assert page.input.objectName() == win.search.objectName() == "search"
    assert (
        page.input.isClearButtonEnabled() and win.search.isClearButtonEnabled()
    )
    assert page.input.placeholderText() == win.search.placeholderText()


def test_new_search_clears_the_table_at_start_and_shows_loading(
    qapp, tmp_path, monkeypatch, factory
):
    gate = threading.Event()
    scraper = FakeScraper({"alpha": found([tm_hit()])}, gate=gate)
    win = build_window(tmp_path, monkeypatch, factory, scraper)
    try:
        to_search(win)
        page = win.search_page
        page.model.add_hits([c411_hit()], "old")
        pump()
        assert len(page.model.rows) == 1
        page.input.setText("alpha")
        page.search_btn.click()
        assert wait_until(lambda: scraper.calls == ["alpha"])
        # Vidé dès le lancement ; l'incitation « Recherche en cours… » le
        # remplace (pas d'écran blanc ni de résultats périmés).
        assert page.model.rows == []
        assert not page.overlay.isHidden()
        assert page.overlay.text() == LOADING
        gate.set()
        assert wait_until(lambda: win._active_worker is None, 10)
        pump()
        assert [r["name"] for r in page.model.rows] == ["Alpha 1.0"]
    finally:
        gate.set()
        drain_and_close(win, factory)


def test_new_search_keeps_rows_with_an_active_install(
    win, factory, tmp_path
):
    to_search(win)
    page = win.search_page
    run_search(win, "alpha")
    key, worker = key_and_worker(win, factory, tmp_path)
    keep = page.model.rows[page.model.row_position(key)]["name"]
    assert win.install_manager.is_active(key)
    run_search(win, "beta")
    names = sorted(r["name"] for r in page.model.rows)
    # La ligne protégée (et sa pastille) survit ; l'autre ancienne ligne est
    # remplacée. Le résultat identique du nouveau lot n'est pas dupliqué.
    assert keep in names
    assert names.count(keep) == 1
    assert "Gamma 3" not in names and "Beta 2.0" in names
    assert page.model.row_position(key) >= 0
    assert win.search_page.delegate.row_state(key) is not None


def test_busy_exclusion_while_search_runs(qapp, tmp_path, monkeypatch, factory):
    gate = threading.Event()
    scraper = FakeScraper({"alpha": found([tm_hit()])}, gate=gate)
    win = build_window(tmp_path, monkeypatch, factory, scraper)
    try:
        to_search(win)
        page = win.search_page
        page.input.setText("alpha")
        page.search_btn.click()
        assert wait_until(lambda: scraper.calls == ["alpha"])
        worker = win._active_worker
        assert isinstance(worker, SearchWorker)
        assert not page.search_btn.isEnabled()
        # La barre et le bouton Annuler sont ceux de la page ; ceux de la
        # fenêtre ne bougent pas.
        assert page.progress_row.isVisibleTo(page)
        assert page.cancel_btn.isVisibleTo(page)
        assert win.cancel_btn.isHidden()
        assert win.progress.isHidden()
        assert page.overlay.text() == LOADING

        # Un scan / une vérification / une 2e recherche sont refusés.
        win.refresh_updates_only()
        win.refresh()
        page.request_search()
        win.search_controller.start_search("beta")
        assert win._active_worker is worker
        assert scraper.calls == ["alpha"]
        assert "déjà en cours" in page.status_label.text()
        # Le toggle reste utilisable pendant le traitement.
        win.mode_buttons["updates"].click()
        assert win.stack.currentWidget() is win.main_page
        assert win._active_worker is worker

        gate.set()
        assert wait_until(lambda: win._active_worker is None, 10)
        pump()
        assert page.search_btn.isEnabled()
        assert len(page.model.rows) == 1
    finally:
        gate.set()
        drain_and_close(win, factory)


def test_busy_by_another_worker_disables_search(win, scraper):
    to_search(win)
    other = FakeBatchWorker()
    win._start_worker(other)
    assert not win.search_page.search_btn.isEnabled()
    win.search_page.input.setText("alpha")
    win.search_page.request_search()
    assert "déjà en cours" in win.search_page.status_label.text()
    win.search_controller.start_search("alpha")
    assert scraper.calls == []
    assert "déjà en cours" in win.search_page.status_label.text()
    other.finish()
    assert win.search_page.search_btn.isEnabled()


def test_cancel_stops_search_and_leaves_the_table_empty(
    qapp, tmp_path, monkeypatch, factory
):
    gate = threading.Event()
    scraper = FakeScraper({"alpha": found([tm_hit()])}, gate=gate)
    win = build_window(tmp_path, monkeypatch, factory, scraper)
    try:
        to_search(win)
        win.search_page.input.setText("alpha")
        win.search_page.search_btn.click()
        assert wait_until(lambda: scraper.calls == ["alpha"])
        win.search_page.cancel_btn.click()
        assert not win.search_page.cancel_btn.isEnabled()
        assert wait_until(lambda: win._active_worker is None, 10)
        pump()
        assert win.search_page.model.rows == []
        assert win.search_page.status_label.text() == "Recherche annulée"
        assert win.search_page.progress_row.isHidden()
        assert win.search_page.search_btn.isEnabled()
    finally:
        gate.set()
        drain_and_close(win, factory)


# --- suppression, vidage ----------------------------------------------------


def fill(win, count=3):
    hits = [
        tm_hit(f"App {n}", f"https://torrentmac.net/app-{n}/", f"{n}.0")
        for n in range(count)
    ]
    win.search_page.model.add_hits(hits, "x")
    pump()


def test_delete_selection_removes_all_selected_rows(win):
    to_search(win)
    page = win.search_page
    fill(win, 5)
    assert not page.delete_btn.isEnabled()
    assert page.clear_btn.isEnabled()
    selection = page.table.selectionModel()
    for row in (0, 2, 3):
        selection.select(
            page.proxy.index(row, 1),
            QItemSelectionModel.Select | QItemSelectionModel.Rows,
        )
    assert page.delete_btn.isEnabled()
    page.delete_btn.click()
    assert [r["name"] for r in page.model.rows] == ["App 1", "App 4"]
    assert not page.delete_btn.isEnabled()
    assert "3 lignes supprimées" in page.status_label.text()


def test_delete_shortcuts_are_wired(win):
    to_search(win)
    page = win.search_page
    fill(win, 2)
    page.table.selectRow(0)
    on_table = [s for s in page.shortcuts if s.parent() is page.table]
    assert {s.key().toString() for s in on_table} == {"Del", "Backspace"}
    assert all(s.context() == Qt.WidgetShortcut for s in on_table)
    on_table[0].activated.emit()
    assert len(page.model.rows) == 1
    # Plus de raccourci ⌘↩ : Entrée dans le champ (returnPressed) lance la
    # recherche, comme le bouton « Rechercher ».
    assert [s for s in page.shortcuts if s.parent() is page] == []
    page.input.setText("alpha")
    heard = []
    page.search_requested.connect(heard.append)
    page.input.returnPressed.emit()
    assert heard == ["alpha"]
    assert wait_until(lambda: win._active_worker is None, 10)
    pump()
    page.search_btn.click()
    assert heard == ["alpha", "alpha"]


def test_clear_confirms_only_above_threshold(win):
    to_search(win)
    page = win.search_page
    asked = []
    page.confirm = lambda count: asked.append(count) or False
    fill(win, 3)
    assert page.clear_btn.isEnabled()
    page.clear_btn.click()
    assert page.model.rows == [] and asked == []  # peu de lignes : sans confirmation

    fill(win, 15)
    page.clear_btn.click()
    assert asked == [15]
    assert len(page.model.rows) == 15  # refusé
    page.confirm = lambda count: True
    page.clear_btn.click()
    assert page.model.rows == []
    assert not page.clear_btn.isEnabled()


# --- actions de ligne -------------------------------------------------------


def test_installer_on_torrentmac_row_submits_with_key_and_page_url(
    win, tmp_path, monkeypatch, boxes
):
    to_search(win)
    run_search(win, "alpha")
    fake_aria2(win, tmp_path)
    submitted = spy_submit(win, monkeypatch)
    position = row_position(win, "torrentmac")
    row = win.search_page.model.rows[position]
    win._on_row_action(win.search_page.table, search_index(win, position))
    (args, kwargs), = submitted
    key, sent_row, page_url = args
    assert key == row["installation_id"] and is_search_key(key)
    assert page_url == TM_PAGE
    assert sent_row == row and sent_row is not row  # copie profonde
    assert kwargs["torrents_dir"].name == "torrents"
    assert kwargs["work_root"].name == "work"
    assert boxes == []
    assert "installation depuis la recherche" in log_text(win)


def test_installer_without_aria2_defers_and_replays_on_the_search_view(
    win, tmp_path, monkeypatch, boxes
):
    to_search(win)
    run_search(win, "alpha")
    submitted = spy_submit(win, monkeypatch)
    callbacks = []
    monkeypatch.setattr(win, "_probe_aria2", callbacks.append)
    win._set_aria2(None)
    win._aria2_checked = False
    position = row_position(win, "torrentmac")
    win._on_row_action(win.search_page.table, search_index(win, position))
    assert submitted == []
    view, persistent = win._deferred_update
    assert view is win.search_page.table
    fake_aria2(win, tmp_path)
    win._on_update_aria2_probe(win._aria2_path)
    assert len(submitted) == 1
    assert submitted[0][0][2] == TM_PAGE


def test_c411_row_never_calls_install_manager(
    win, tmp_path, monkeypatch, boxes
):
    to_search(win)
    run_search(win, "alpha")
    fake_aria2(win, tmp_path)
    submitted = spy_submit(win, monkeypatch)
    position = row_position(win, "c411")
    win._on_row_action(win.search_page.table, search_index(win, position))
    assert submitted == []
    assert boxes and boxes[-1][2] == NO_C411_TORRENT


def test_c411_row_with_torrent_id_installs_through_install_manager(
    win, tmp_path, monkeypatch, boxes
):
    to_search(win)
    run_search(win, "alpha")
    fake_aria2(win, tmp_path)
    submitted = spy_submit(win, monkeypatch)
    position = row_position(win, "c411")
    win.search_page.model.rows[position]["by_provider"]["c411"][
        "torrent_id"
    ] = INFOHASH
    win.search_page.model.rows[position]["update_action"] = (
        win.search_page.model.action_for(win.search_page.model.rows[position])
    )
    win._on_row_action(win.search_page.table, search_index(win, position))
    assert boxes == []
    (args, kwargs), = submitted
    assert args[2] == C411_PAGE
    assert (kwargs["provider"], kwargs["torrent_id"]) == ("c411", INFOHASH)


def test_delegate_split_button_hit_zones_and_tooltips(win):
    to_search(win)
    run_search(win, "alpha")
    page = win.search_page
    delegate = page.delegate
    assert delegate.action_label == "Installer"
    assert win.provider_delegate.action_label == "Mettre à jour"
    cell = QRect(0, 0, 170, 60)
    full, main, arrow = delegate._split_rects(cell)
    font = page.table.font()

    tm = search_index(win, row_position(win, "torrentmac"))
    assert delegate.hit_action(tm, cell, main.center(), font) == ("update", None)
    assert delegate.hit_action(tm, cell, arrow.center(), font) == (
        "source_menu", None
    )
    assert delegate.hit_action(tm, cell, QPoint(1, 1), font) == (None, None)

    c411 = search_index(win, row_position(win, "c411"))
    assert delegate.hit_action(c411, cell, main.center(), font) == (None, None)
    assert delegate.hit_action(c411, cell, arrow.center(), font) == (
        "source_menu", None
    )
    data = c411.data(Qt.UserRole)
    assert delegate.split_tooltip(data, "Gamma 3", cell, main.center()) == (
        NO_C411_TORRENT
    )
    assert "Installer" in delegate.split_tooltip(
        tm.data(Qt.UserRole), "Alpha", cell, main.center()
    )
    # Pas de zone « Ignorer les mises à jour » sur la colonne Application.
    app_cell = QRect(0, 0, 600, 60)
    app_index = search_index(win, 0, 1)
    hit = delegate.hit_action(
        app_index, app_cell, QPoint(app_cell.right() - 20, 30), font
    )
    assert hit[0] != "hide"


def test_non_torrent_row_offers_open_link_and_menu(win):
    to_search(win)
    page = win.search_page
    page.model.add_hits([{
        "provider": "homebrew", "title": "Wget", "version": "1.2",
        "page_url": "https://formulae.brew.sh/wget",
    }], "wget")
    cell = QRect(0, 0, 170, 60)
    _full, main, arrow = page.delegate._split_rects(cell)
    index = search_index(win, 0)
    font = page.table.font()
    assert page.delegate.hit_action(index, cell, main.center(), font) == (
        "link", "https://formulae.brew.sh/wget"
    )
    assert page.delegate.hit_action(index, cell, arrow.center(), font) == (
        "source_menu", None
    )
    assert page.model.rows[0]["update_action"]["enabled"] is False


def test_source_menu_builds_open_and_copy_entries(win, monkeypatch):
    to_search(win)
    run_search(win, "alpha")
    page = win.search_page
    shown = []

    def fake_exec(menu, pos):
        shown.append([
            (a.text(), a) for a in menu.actions() if not a.isSeparator()
        ])
        for _text, action in shown[-1]:
            if action.text().startswith("Copier le lien torrent"):
                action.trigger()

    monkeypatch.setattr(win, "_exec_menu", fake_exec)
    index = search_index(win, row_position(win, "c411"))
    win._show_source_menu(index, QPoint(0, 0), page.table)
    texts = [t for t, _ in shown[0]]
    assert any(t.startswith("Ouvrir la page") for t in texts)
    assert any(t.startswith("Ouvrir le lien torrent") for t in texts)
    assert all("SECRET123" not in t for t in texts)
    assert QApplication.clipboard().text() == C411_TORRENT  # URL réelle copiée


def test_context_menu_for_search_rows(win, monkeypatch):
    to_search(win)
    run_search(win, "alpha")
    page = win.search_page
    shown = []
    monkeypatch.setattr(
        win, "_exec_menu",
        lambda menu, pos: shown.append(
            {a.text(): a for a in menu.actions() if not a.isSeparator()}
        ),
    )
    position = row_position(win, "c411")
    proxy_row = page.proxy.mapFromSource(page.model.index(position, 1)).row()
    page.table.selectRow(proxy_row)
    point = page.table.visualRect(page.proxy.index(proxy_row, 1)).center()
    win.search_controller.show_row_menu(point)
    entries = shown[0]
    assert not entries["Installer"].isEnabled()  # c411 : pas d'installation
    assert "Supprimer de la liste" in entries
    entries["Supprimer de la liste"].trigger()
    assert all(r["provider"] != "c411" for r in page.model.rows)


# --- cycle d'installation ---------------------------------------------------


def key_and_worker(win, factory, tmp_path):
    fake_aria2(win, tmp_path)
    position = row_position(win, "torrentmac")
    row = win.search_page.model.rows[position]
    win._on_row_action(win.search_page.table, search_index(win, position))
    pump()
    return row["installation_id"], factory.workers[-1]


def test_install_lifecycle_routes_to_search_delegate_and_leaves_updates_alone(
    win, factory, tmp_path, monkeypatch
):
    add_rows(win, ["Existing"])
    updates_before = [dict(r) for r in win.model.rows]
    win.cache.save.reset_mock()
    monkeypatch.setattr(
        win, "_recheck_installed",
        lambda *a, **k: pytest.fail("_recheck_installed ne doit pas courir"),
    )
    monkeypatch.setattr(
        win, "_store_local_in_cache",
        lambda *a, **k: pytest.fail("aucun cache pour une ligne de Search"),
    )
    to_search(win)
    run_search(win, "alpha")
    key, worker = key_and_worker(win, factory, tmp_path)
    assert is_search_key(key)
    assert win.install_manager.is_active(key)
    assert win.search_page.delegate.row_state(key) in ("progress", "queued")
    assert win.provider_delegate.row_state(key) is None
    assert key not in win._protected_ids()
    assert win._row_name(key) == "Alpha 1.0"

    worker.stage("download", "Téléchargement")
    worker.advance(40, "40 %")
    assert win.search_page.delegate.row_progress(key)[0] == pytest.approx(0.4)
    assert win.provider_delegate.row_progress(key) is None

    worker.succeed(path="/Applications/Alpha.app")
    worker.end()
    pump()

    page = win.search_page
    position = page.model.row_position(key)
    assert page.model.rows[position]["installed"] is True
    payload = page.model.data(
        page.model.index(position, page.model.action_column), Qt.UserRole
    )
    assert payload["installed"] is True
    assert page.delegate.row_state(key) is None
    assert win._recent_installs == set()
    assert win.model.rows == updates_before
    assert win.cache.save.call_count == 0
    assert "1 installée" in win.status_line.text()
    assert "installée : /Applications/Alpha.app" in log_text(win)
    # La ligne installée n'est plus relançable.
    cell = QRect(0, 0, 170, 60)
    main = page.delegate._split_rects(cell)[1]
    action = search_index(win, position)
    assert page.delegate.hit_action(
        action, cell, main.center(), page.table.font()
    ) == (None, None)


def test_install_failure_shows_error_pill_on_search_delegate(
    win, factory, tmp_path
):
    to_search(win)
    run_search(win, "alpha")
    key, worker = key_and_worker(win, factory, tmp_path)
    worker.fail("download", "Échec du téléchargement : réseau")
    worker.end()
    pump()
    assert win.search_page.delegate.row_state(key) == "error"
    assert win.provider_delegate.row_state(key) is None
    assert "Installation de Alpha 1.0 impossible" in win.status_line.text()
    row = win.search_page.model.rows[win.search_page.model.row_position(key)]
    assert not row.get("installed")


def test_double_click_on_installer_is_ignored(win, factory, tmp_path):
    to_search(win)
    run_search(win, "alpha")
    key, worker = key_and_worker(win, factory, tmp_path)
    position = win.search_page.model.row_position(key)
    win._on_row_action(win.search_page.table, search_index(win, position))
    pump()
    assert len(factory.workers) == 1


def test_find_row_does_not_resolve_search_keys(win):
    to_search(win)
    run_search(win, "alpha")
    key = win.search_page.model.rows[0]["installation_id"]
    assert win._find_row(key) == -1
    assert win.search_controller.find_row(key) == 0


# --- jamais d'apikey dans les journaux ni les infobulles ----------------------


def test_worker_log_never_contains_apikeys(qapp):
    secret_error = (
        "Délai dépassé sur http://localhost:9696/api?t=search&apikey=SECRET123"
    )
    scraper = FakeScraper({
        "alpha": found([c411_hit()], errors={"c411": secret_error}),
    })

    def raising(query, cancel=None):
        if query == "boom":
            raise RuntimeError("http://x/api?apikey=SECRET123")
        return FakeScraper.search_free(scraper, query, cancel)

    scraper.search_free = raising
    events, results = [], []
    for query in ("alpha", "boom"):
        worker = SearchWorker(scraper, query)
        worker.log.connect(events.append)
        worker.search_done.connect(lambda *a: results.append(a))
        worker.run()  # synchrone : même code que dans le thread
    assert len(results) == 2
    assert events
    for event in events:
        assert "SECRET123" not in str(event.message)
    for _query, hits, errors, _skipped in results:
        assert all("SECRET123" not in str(reason) for reason in errors.values())
    assert any("apikey=***" in str(e.message) for e in events)
    # L'échec global n'expose que le nom de l'exception.
    assert results[1][2] == {"recherche": "RuntimeError"}


def test_status_tooltip_and_menus_never_contain_apikeys(win, monkeypatch):
    win.scraper.results["alpha"] = found(
        [c411_hit()],
        errors={"c411": "échec http://h/api?apikey=SECRET123&t=caps"},
    )
    to_search(win)
    run_search(win, "alpha")
    page = win.search_page
    assert "SECRET123" not in page.status_label.text()
    assert "SECRET123" not in page.status_label.toolTip()
    assert "SECRET123" not in win.status_line.text()
    assert "SECRET123" not in log_text(win)
    model = page.model
    for column in range(model.columnCount()):
        assert "SECRET123" not in str(
            model.data(model.index(0, column), Qt.ToolTipRole)
        )
    cell = QRect(0, 0, 170, 60)
    pos = page.delegate._split_rects(cell)[2].center()
    tip = page.delegate.split_tooltip(
        model.data(model.index(0, model.action_column), Qt.UserRole),
        "Gamma", cell, pos,
    )
    assert "SECRET123" not in str(tip)
    labels = [e.get("label", "") for e in model.source_menu_entries(model.rows[0])]
    assert all("SECRET123" not in label for label in labels)


# --- QA : suppression protégée pendant une installation (M3) ---------------


def select_rows(page, positions):
    selection = page.table.selectionModel()
    for row in positions:
        selection.select(
            page.proxy.index(row, 1),
            QItemSelectionModel.Select | QItemSelectionModel.Rows,
        )


def test_delete_selection_keeps_row_with_active_install(
    win, factory, tmp_path
):
    to_search(win)
    run_search(win, "alpha")
    key, worker = key_and_worker(win, factory, tmp_path)
    page = win.search_page
    assert win.install_manager.is_active(key)
    select_rows(page, range(len(page.model.rows)))

    removed = page.delete_selection()

    assert removed == 1  # seule la ligne C411 est supprimée
    assert [r["provider"] for r in page.model.rows] == ["torrentmac"]
    assert page.model.row_position(key) == 0
    assert page.delegate.row_state(key) in ("progress", "queued")
    assert "1 ligne supprimée" in page.status_label.text()
    assert "en cours d'installation conservée" in page.status_label.text()


def test_delete_selection_of_only_active_row_explains_why(
    win, factory, tmp_path
):
    to_search(win)
    run_search(win, "alpha")
    key, worker = key_and_worker(win, factory, tmp_path)
    page = win.search_page
    select_rows(page, [page.model.row_position(key)])

    assert page.delete_selection() == 0

    assert len(page.model.rows) == 2
    assert page.delegate.row_state(key) in ("progress", "queued")
    text = page.status_label.text()
    assert "Rien supprimé" in text and "en cours d'installation" in text


def test_clear_all_keeps_active_install_rows(win, factory, tmp_path):
    to_search(win)
    run_search(win, "alpha")
    key, worker = key_and_worker(win, factory, tmp_path)
    page = win.search_page

    assert page.clear_all() is True

    assert [r["installation_id"] for r in page.model.rows] == [key]
    assert page.delegate.row_state(key) in ("progress", "queued")
    assert page.clear_btn.isEnabled()
    assert "1 ligne retirée" in page.status_label.text()
    assert "1 ligne en cours d'installation conservée" in (
        page.status_label.text()
    )
    # Tout est protégé : rien à retirer, message explicite.
    assert page.clear_all() is False
    assert len(page.model.rows) == 1
    assert "Rien retiré" in page.status_label.text()

    worker.succeed(path="/Applications/Alpha.app")
    worker.end()
    pump()
    assert page.clear_all() is True  # plus d'installation : on peut vider
    assert page.model.rows == []


def test_row_name_never_shows_a_raw_search_key(win, factory, tmp_path):
    to_search(win)
    run_search(win, "alpha")
    key, worker = key_and_worker(win, factory, tmp_path)
    # Ligne retirée de force pendant l'installation (autre chemin que l'UI).
    win.search_page.model.remove_rows([win.search_page.model.row_position(key)])
    assert win._row_name(key) == "Alpha 1.0"  # nom mémorisé par l'installation

    worker.fail("download", "Échec du téléchargement : réseau")
    worker.end()
    pump()
    assert "Installation de Alpha 1.0 impossible" in win.status_line.text()
    assert "search:" not in win.status_line.text()
    # Sans ligne ni installation connue : libellé neutre.
    assert win._row_name("search:torrentmac:" + "a" * 40) == "application"


# --- Search : jamais de rétrogradation (vrai worker, étapes factices) -------

class RealWorkerFactory:
    """`worker_factory` : vrai AppInstallWorker, étapes factices en mémoire."""

    workers = ()  # rien à terminer à la main pour `drain_and_close`

    def __init__(self, tmp_path, *, installed_version, staged_version):
        self.tmp = tmp_path
        self.installed_version = installed_version
        self.staged_version = staged_version
        self.calls = []

    @staticmethod
    def _bundle(app, version):
        import plistlib

        (app / "Contents").mkdir(parents=True, exist_ok=True)
        (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({
            "CFBundleIdentifier": "com.example.alpha",
            "CFBundleShortVersionString": version,
        }))

    def __call__(self, row, page_url, **_kwargs):
        from app.ui.install_worker import AppInstallWorker, InstallSteps

        apps = self.tmp / "Applications"
        self._bundle(apps / "Alpha.app", self.installed_version)

        def fetch_torrent(url, torrents_dir):
            path = self.tmp / "a.torrent"
            path.write_bytes(b"t")
            return path

        def download(torrent, content, control, **_kw):
            return []

        def extract(content, _row, stage, mnt, **_kw):
            app = stage / "Alpha.app"
            self._bundle(app, self.staged_version)
            return app

        def replace(staged, target, *, critical, **_kw):
            self.calls.append("replace")
            return []

        steps = InstallSteps(
            fetch_torrent=fetch_torrent,
            download=download,
            extract=extract,
            replace=replace,
            unquarantine=None,
            repair=None,
            find_aria2c=lambda: self.tmp / "aria2c",
        )
        return AppInstallWorker(
            row, page_url, steps=steps,
            torrents_dir=self.tmp / "torrents",
            work_root=self.tmp / "work",
            applications_dir=apps,
        )


@pytest.mark.parametrize(
    "installed,staged,refused",
    [("3.0", "1.0", True), ("1.0", "1.0", True), ("0.9", "1.0", False)],
)
def test_search_install_never_downgrades_end_to_end(
    qapp, tmp_path, monkeypatch, installed, staged, refused
):
    factory = RealWorkerFactory(
        tmp_path, installed_version=installed, staged_version=staged
    )
    win = build_window(
        tmp_path, monkeypatch, factory,
        FakeScraper({"alpha": found([tm_hit()])}),
    )
    try:
        to_search(win)
        run_search(win, "alpha")
        fake_aria2(win, tmp_path)
        position = row_position(win, "torrentmac")
        key = win.search_page.model.rows[position]["installation_id"]
        win._on_row_action(win.search_page.table, search_index(win, position))
        assert wait_until(lambda: not win.install_manager.is_active(key), 10)
        pump(5)
        if refused:
            assert factory.calls == []
            assert win.search_page.delegate.row_state(key) == "error"
            text = win.status_line.text()
            assert "Installation de Alpha 1.0 impossible" in text
            assert "search:" not in text
            assert "search:" not in log_text(win).replace(key, "")
            assert "installation annulée pour ne pas" in log_text(win)
            row = win.search_page.model.rows[
                win.search_page.model.row_position(key)
            ]
            assert not row.get("installed")
        else:
            assert factory.calls == ["replace"]
            assert win.search_page.delegate.row_state(key) is None
    finally:
        drain_and_close(win, factory)


# --- QA : écran vide distinct (m10) et termes ignorés (m11) ----------------


def test_overlay_when_every_source_errored(win, scraper):
    scraper.results["rien"] = found(
        [], errors={"torrentmac": "Délai dépassé", "c411": "HTTPError (500)"}
    )
    to_search(win)
    run_search(win, "rien")
    page = win.search_page
    assert page.model.rows == []
    assert page.overlay.text() == "Recherche impossible : sources en erreur"
    assert "Aucun résultat" not in page.overlay.text()


def test_overlay_global_failure_counts_as_error(win, scraper):
    scraper.results["rien"] = found([], errors={"recherche": "RuntimeError"})
    to_search(win)
    run_search(win, "rien")
    assert win.search_page.overlay.text().startswith("Recherche impossible")


def test_overlay_partial_error_without_result_stays_no_result(win, scraper):
    scraper.results["rien"] = found([], errors={"c411": "Délai dépassé"})
    to_search(win)
    run_search(win, "rien")
    assert win.search_page.overlay.text().startswith("Aucun résultat pour")


def test_overlay_when_no_source_supports_free_search(win, scraper):
    scraper.providers = [providers()[2]]  # Homebrew seul
    to_search(win)
    run_search(win, "rien")
    page = win.search_page
    assert page.model.rows == []
    assert page.overlay.text() == (
        "Aucune source disponible pour la recherche libre"
    )


def test_overlay_returns_to_instruction_after_clear(win, scraper):
    scraper.results["rien"] = found([], errors={"recherche": "RuntimeError"})
    to_search(win)
    run_search(win, "rien")
    win.search_page.model.add_hits([tm_hit()], "x")
    pump()
    win.search_page.clear_all()
    assert win.search_page.overlay.text() == INSTRUCTION


def test_long_comma_list_is_one_query_without_any_cap_note(win, scraper):
    to_search(win)
    text = ", ".join(f"t{n}" for n in range(55))
    run_search(win, text)
    page = win.search_page
    assert scraper.calls == [text]  # une requête, aucun plafond de termes
    assert "premiers termes" not in page.status_label.text()
    assert "ignoré" not in page.status_label.text()


# --- QA : préchauffage limité à la recherche libre (M4) --------------------


class _WarmProvider:
    def __init__(self, name, free, calls):
        self.name = name
        self.supports_free_search = free
        self._calls = calls

    def warm_up(self):
        self._calls.append(self.name)

    def search_results(self, query, limit=20):
        return []


def _warm_scraper(calls):
    from app.core.scraper import MultiProviderScraper

    return MultiProviderScraper([
        _WarmProvider("homebrew", False, calls),
        _WarmProvider("c411", True, calls),
        _WarmProvider("torrentmac", True, calls),
    ])


def test_search_worker_warms_only_free_search_providers(qapp):
    calls = []
    scraper = _warm_scraper(calls)
    scraper._breakers["c411"] = [3, 1.0]
    worker = SearchWorker(scraper, "alpha")
    worker.run()
    assert sorted(calls) == ["c411", "torrentmac"]
    assert scraper._breakers == {}  # reset_breakers conservé


def test_updates_warm_up_still_warms_every_provider():
    calls = []
    _warm_scraper(calls).warm_up()
    assert sorted(calls) == ["c411", "homebrew", "torrentmac"]


def test_free_search_warm_up_isolates_provider_errors():
    calls = []
    scraper = _warm_scraper(calls)

    def boom():
        raise RuntimeError("boom")

    scraper.providers[1].warm_up = boom
    scraper.warm_up_free_search()
    assert calls == ["torrentmac"]


# --- en-tête, ligne d'état de la fenêtre, barre de la fenêtre ---------------


def header_items(win):
    """Éléments (dans l'ordre) de la rangée d'en-tête de la fenêtre."""
    layout = win._containing_layout(
        win.centralWidget().layout(), win.mode_segmented
    )
    items = []
    for position in range(layout.count()):
        item = layout.itemAt(position)
        if item.widget() is not None:
            items.append(item.widget())
        elif item.layout() is not None:
            items.append("heading")
        else:
            items.append("stretch")
    return items


def test_mode_toggle_is_in_the_left_cluster_before_the_stretch(win):
    items = header_items(win)
    toggle = items.index(win.mode_segmented)
    stretch = items.index("stretch")
    assert items.index("heading") < toggle < stretch
    assert toggle == items.index("heading") + 1  # juste après le titre
    # Les autres commandes restent à droite du ressort.
    for widget in (win.add_source_btn, win.segmented, win.log_toggle_btn):
        assert items.index(widget) > stretch
    assert items.index(win.add_source_btn) < items.index(win.segmented) < (
        items.index(win.log_toggle_btn)
    )


def test_window_status_line_is_hidden_in_search_and_restored(win):
    win.status_line.show()
    win.status_line.setText("63 installations chargées depuis le cache.")
    to_search(win)
    assert win.status_line.isHidden()
    win.status_line.show()  # un appel tardif (cache, sources…) ne l'affiche pas
    win.status_line.setText("63 installations chargées depuis le cache.")
    win.load_cache_only()
    assert win.status_line.isHidden()
    assert not win.search_page.status_label.text().startswith("Aucun inventaire")

    win.mode_buttons["updates"].click()
    pump()
    assert not win.status_line.isHidden()
    assert win.status_line.text().startswith("Aucun inventaire en cache")


def test_a_search_never_touches_the_window_status_line(win):
    win.status_line.setText("texte d'inventaire")
    to_search(win)
    run_search(win, "alpha")
    assert win.status_line.text() == "texte d'inventaire"
    assert win.status_line.isHidden()
    assert win.search_page.status_label.text() == "2 résultats"
    win.mode_buttons["updates"].click()
    pump()
    assert win.status_line.text() == "texte d'inventaire"


def test_window_progress_hidden_in_search_and_back_for_a_running_scan(win):
    scan = FakeBatchWorker()
    win._start_worker(scan)
    assert win.progress.isVisibleTo(win)
    to_search(win)
    assert win.progress.isHidden()
    scan.progress.emit("Analyse", 40, 2, 5)
    pump()
    assert win.progress.isHidden() and win.progress.value() == 40
    win.mode_buttons["updates"].click()
    pump()
    assert win.progress.isVisibleTo(win)  # le scan retrouve sa barre
    assert win.progress.value() == 40
    scan.finish()
    assert win.progress.isHidden()


def test_updates_scan_progress_still_drives_the_window_bar(win):
    scan = FakeBatchWorker()
    win._start_worker(scan)
    scan.progress.emit("Analyse", 60, 3, 5)
    pump()
    assert win.progress.value() == 60
    assert "3/5" in win.status_line.text()
    scan.finish()


def test_window_cancel_button_is_not_used_by_a_search(
    qapp, tmp_path, monkeypatch, factory
):
    gate = threading.Event()
    scraper = FakeScraper({"alpha": found([tm_hit()])}, gate=gate)
    win = build_window(tmp_path, monkeypatch, factory, scraper)
    try:
        to_search(win)
        win.search_page.input.setText("alpha")
        win.search_page.search_btn.click()
        assert wait_until(lambda: scraper.calls == ["alpha"])
        assert win.cancel_btn.isHidden()
        assert win.search_page.cancel_btn.isVisibleTo(win.search_page)
        gate.set()
        assert wait_until(lambda: win._active_worker is None, 10)
        pump()
        assert win.search_page.progress_row.isHidden()
        assert win.cancel_btn.isHidden()
    finally:
        gate.set()
        drain_and_close(win, factory)


def test_search_progress_signals_reach_the_page_bar(
    qapp, tmp_path, monkeypatch, factory
):
    gate = threading.Event()
    scraper = FakeScraper({"alpha": found([tm_hit()])}, gate=gate)
    win = build_window(tmp_path, monkeypatch, factory, scraper)
    try:
        to_search(win)
        page = win.search_page
        page.input.setText("alpha")
        page.search_btn.click()
        assert wait_until(lambda: scraper.calls == ["alpha"])
        worker = win._active_worker
        assert page.progress_row.isVisibleTo(page)
        worker.progress.emit("TorrentMac ✓ · C411… (1/2)", 50, 1, 2)
        pump()
        assert (page.progress.maximum(), page.progress.value()) == (2, 1)
        assert page.status_label.text() == "TorrentMac ✓ · C411… (1/2)"
        assert win.progress.isHidden()
        gate.set()
        assert wait_until(lambda: win._active_worker is None, 10)
        pump()
        assert page.progress_row.isHidden()
    finally:
        gate.set()
        drain_and_close(win, factory)


def test_install_failure_message_goes_to_the_page_line_in_search(
    win, factory, tmp_path
):
    to_search(win)
    run_search(win, "alpha")
    key, worker = key_and_worker(win, factory, tmp_path)
    worker.stage("download", "Téléchargement")
    worker.fail("download", "Échec du téléchargement : réseau")
    assert "impossible" in win.search_page.status_label.text()
    assert win.status_line.isHidden()
    worker.end()


# --- libellé d'action par ligne TorrentMac ---------------------------------

MOLE_PAGE = "https://torrentmac.net/mole-2-0/"


def mole_window(win, scraper, hits, installed_version="1.0"):
    scraper.results["mole"] = found(hits)
    rows = add_rows(win, ["Mole"])
    win.model.rows[0]["version"] = installed_version
    return rows


def label_of_row(win, position):
    return win.search_page.model.rows[position].get("action_label")


def payload_of(win, position):
    return search_index(win, position).data(Qt.UserRole)


def test_row_label_installed_and_newer_is_mettre_a_jour(
    win, scraper, tmp_path, monkeypatch, boxes
):
    mole_window(win, scraper, [tm_hit("Mole 2.0 for Mac", MOLE_PAGE, "2.0")])
    to_search(win)
    run_search(win, "mole")
    page = win.search_page
    row = page.model.rows[0]
    assert row["action_label"] == "Mettre à jour"
    assert row["action_enabled"] is True
    assert row["install_key"] == "path:/Applications/Mole.app"
    assert row["installation_id"].startswith("search:")  # identité de la ligne
    payload = payload_of(win, 0)
    assert payload["action_label"] == "Mettre à jour" and payload["can_update"]
    tip = page.delegate.split_tooltip(
        payload, "Mole", QRect(0, 0, 170, 60), _main_center(page)
    )
    assert tip.startswith("Mettre à jour Mole")

    # Clic : chemin d'Updates (clé de l'inventaire, ligne d'inventaire),
    # page du résultat de recherche.
    fake_aria2(win, tmp_path)
    submitted = spy_submit(win, monkeypatch)
    win._on_row_action(page.table, search_index(win, 0))
    (args, kwargs), = submitted
    key, sent_row, page_url = args
    assert key == "path:/Applications/Mole.app" and not is_search_key(key)
    assert sent_row["path"] == "/Applications/Mole.app"
    assert sent_row["installation_id"] == key
    assert page_url == MOLE_PAGE
    assert boxes == []
    assert "l'application existante sera remplacée" in log_text(win)


def _main_center(page):
    return page.delegate._split_rects(QRect(0, 0, 170, 60))[1].center()


def test_row_label_installed_not_newer_is_a_disabled_a_jour(
    win, scraper, tmp_path, monkeypatch, boxes
):
    mole_window(win, scraper, [tm_hit("Mole 1.0 for Mac", MOLE_PAGE, "1.0")])
    to_search(win)
    run_search(win, "mole")
    page = win.search_page
    row = page.model.rows[0]
    assert row["action_label"] == "À jour"
    assert row["action_enabled"] is False
    assert "install_key" not in row
    assert row["action_reason"] == "Version installée : 1.0"
    payload = payload_of(win, 0)
    assert payload["can_update"] is False
    cell = QRect(0, 0, 170, 60)
    assert page.delegate.split_tooltip(
        payload, "Mole", cell, _main_center(page)
    ) == "Version installée : 1.0"
    assert page.delegate.hit_action(
        search_index(win, 0), cell, _main_center(page), page.table.font()
    ) == (None, None)
    fake_aria2(win, tmp_path)
    submitted = spy_submit(win, monkeypatch)
    win._on_row_action(page.table, search_index(win, 0))
    assert submitted == []  # jamais d'installation d'un résultat « À jour »


def test_row_label_not_installed_is_installer_with_search_key(
    win, scraper, tmp_path, monkeypatch
):
    mole_window(win, scraper, [tm_hit("Zebra 1.0", MOLE_PAGE, "1.0")])
    to_search(win)
    run_search(win, "mole")
    page = win.search_page
    row = page.model.rows[0]
    assert row["action_label"] == "Installer" and row["action_enabled"]
    assert "install_key" not in row
    fake_aria2(win, tmp_path)
    submitted = spy_submit(win, monkeypatch)
    win._on_row_action(page.table, search_index(win, 0))
    (args, _kwargs), = submitted
    assert args[0] == row["installation_id"] and is_search_key(args[0])
    assert args[2] == MOLE_PAGE


def test_disk_fallback_when_inventory_has_no_match(
    win, scraper, tmp_path, monkeypatch
):
    from app.core import installed_match

    (tmp_path / "Applications" / "Zebra.app").mkdir(parents=True)
    monkeypatch.setattr(
        installed_match, "read_app", lambda p: {"version": "1.0"}
    )
    scraper.results["zebra"] = found([
        tm_hit("Zebra 2.0 for Mac", MOLE_PAGE, "2.0"),
        tm_hit("Zebra Pro 1.0", TM_PAGE_B, "1.0"),
    ])
    to_search(win)
    run_search(win, "zebra")
    rows = {r["name"]: r for r in win.search_page.model.rows}
    newer = rows["Zebra 2.0 for Mac"]
    assert newer["action_label"] == "Mettre à jour"
    assert "install_key" not in newer  # pas de ligne d'inventaire : search:
    assert rows["Zebra Pro 1.0"]["action_label"] == "Installer"
    fake_aria2(win, tmp_path)
    submitted = spy_submit(win, monkeypatch)
    position = win.search_page.model.row_position(newer["installation_id"])
    win._on_row_action(win.search_page.table, search_index(win, position))
    assert is_search_key(submitted[0][0][0])


def test_non_torrentmac_rows_keep_their_current_behaviour(win, scraper):
    to_search(win)
    run_search(win, "alpha")
    c411 = win.search_page.model.rows[row_position(win, "c411")]
    # Sans infohash (ancien résultat) : « Installer » grisé, jamais actif.
    assert c411["action_label"] == "Installer"
    assert c411["action_enabled"] is False
    payload = payload_of(win, row_position(win, "c411"))
    assert payload["reason"] == NO_C411_TORRENT


def test_inventory_update_from_search_shows_pill_on_both_views(
    win, scraper, factory, tmp_path
):
    mole_window(win, scraper, [tm_hit("Mole 2.0 for Mac", MOLE_PAGE, "2.0")])
    to_search(win)
    run_search(win, "mole")
    fake_aria2(win, tmp_path)
    page = win.search_page
    win._on_row_action(page.table, search_index(win, 0))
    pump()
    key = "path:/Applications/Mole.app"
    worker = factory.workers[-1]
    assert win.install_manager.is_active(key)
    assert win.provider_delegate.row_state(key) in ("progress", "queued")
    assert page.delegate.row_state(key) in ("progress", "queued")
    # La ligne de recherche est protégée tant que l'installation court.
    assert page._row_protected(0)
    # Double clic : ignoré (même clé).
    win._on_row_action(page.table, search_index(win, 0))
    assert len(factory.workers) == 1

    worker.stage("download", "Téléchargement")
    worker.advance(40, "40 %")
    assert win.provider_delegate.row_progress(key)[0] == pytest.approx(0.4)
    assert page.delegate.row_progress(key)[0] == pytest.approx(0.4)

    worker.succeed(path="/Applications/Mole.app")
    worker.end()
    pump()
    assert key in win._recent_installs  # relecture + protection d'Updates
    assert win.provider_delegate.row_state(key) is None
    assert page.delegate.row_state(key) is None
    assert page.model.rows[0]["installed"] is True
