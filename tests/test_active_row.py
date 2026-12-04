"""Ligne en cours d'analyse : signaux des workers, rendu et cycle de vie."""

from copy import deepcopy
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

from app.core.cache_manager import CacheManager
from app.core.installation_identity import installation_id
from app.core.settings_manager import SettingsManager
from app.ui import main_window as mw
from app.ui import theme, workers
from app.ui.workers import ScanWorker, UpdateWorker


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def apps(count):
    return [
        {
            "name": f"App{index:02d}",
            "path": f"/Applications/App{index:02d}.app",
            "version": "1.0",
            "build_version": "1",
        }
        for index in range(count)
    ]


class Scanner:
    def __init__(self, rows):
        self.rows = rows

    def scan_apps(self):
        return {installation_id(r): deepcopy(r) for r in self.rows}


def official(row):
    return {"source": "sparkle", "status": "unknown", "reason": ""}


class Scraper:
    """Scraper factice ; `on_search(n)` est appelé avant chaque réponse."""

    providers = []

    def __init__(self, on_search=None):
        self.calls = []
        self.on_search = on_search

    def search(self, name):
        self.calls.append(name)
        if self.on_search is not None:
            self.on_search(len(self.calls))
        return {"latest_version": "2.0", "by_provider": {}}


# --- workers ---------------------------------------------------------------


def record(worker, done_signal):
    events = []
    worker.row_started.connect(
        lambda row: events.append(("started", row["installation_id"]))
    )
    done_signal.connect(
        lambda *args: events.append(
            ("done", installation_id(args[-1]))
        )
    )
    return events


def test_scan_worker_emits_row_started_before_each_item_done(tmp_path):
    rows = apps(3)
    scraper = Scraper()
    worker = ScanWorker(
        Scanner(rows), scraper,
        CacheManager(str(tmp_path / "cache.json")),
        official_checker=official, max_parallel=1,
    )
    events = record(worker, worker.item_done)
    started_rows = []
    worker.row_started.connect(started_rows.append)

    worker.run()

    keys = [installation_id(r) for r in rows]
    expected = []
    for key in keys:
        expected += [("started", key), ("done", key)]
    assert events == expected
    # La ligne de base n'a pas encore de résultat distant.
    assert started_rows[0]["name"] == "App00"
    assert "latest_version" not in started_rows[0]


def test_row_started_is_emitted_before_the_search(tmp_path):
    rows = apps(2)
    events = []
    scraper = Scraper(on_search=lambda n: events.append(("search", n)))
    worker = ScanWorker(
        Scanner(rows), scraper,
        CacheManager(str(tmp_path / "cache.json")),
        official_checker=official, max_parallel=1,
    )
    worker.row_started.connect(lambda row: events.append(("started", row["name"])))

    worker.run()

    assert events == [
        ("started", "App00"), ("search", 1),
        ("started", "App01"), ("search", 2),
    ]


def test_update_worker_emits_row_started_before_each_row_update(tmp_path):
    rows = apps(3)
    worker = UpdateWorker(
        Scraper(), CacheManager(str(tmp_path / "cache.json")), rows,
        official_checker=official, max_parallel=1,
    )
    events = record(worker, worker.row_update)

    worker.run()

    keys = [installation_id(r) for r in rows]
    expected = []
    for key in keys:
        expected += [("started", key), ("done", key)]
    assert events == expected


def test_no_row_started_for_rows_skipped_by_cancellation(tmp_path):
    box = {}
    scraper = Scraper(on_search=lambda n: box["w"].cancel() if n == 2 else None)
    worker = UpdateWorker(
        scraper, CacheManager(str(tmp_path / "cache.json")), apps(5),
        official_checker=official, max_parallel=1,
    )
    box["w"] = worker
    started = []
    worker.row_started.connect(started.append)

    worker.run()

    assert [r["name"] for r in started] == ["App00", "App01"]


# --- thème -----------------------------------------------------------------


def test_active_colors_are_defined_and_distinct():
    colors = {
        theme.BG_ACTIVE_ROW, theme.BG_SELECTION, theme.BG_HOVER,
        theme.BG_SURFACE,
    }
    assert len(colors) == 4
    assert theme.ACTIVE_BAR != theme.ACTIVE_BAR_TRACK
    assert theme.SEPARATOR not in (theme.ACTIVE_BAR, theme.ACTIVE_BAR_TRACK)


# --- fenêtre et rendu ------------------------------------------------------


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    path = str(tmp_path / "settings.json")
    monkeypatch.setattr(
        mw, "SettingsManager", lambda _path: SettingsManager(path)
    )
    provider = SimpleNamespace(
        name="torrentmac", label="TorrentMac", base_url=""
    )
    monkeypatch.setattr(mw, "build_providers", lambda _cfg: [provider])
    monkeypatch.setattr(
        mw, "ScanWorker",
        lambda *a, **k: ScanWorker(
            *a, official_checker=official, **{**k, "max_parallel": 1}
        ),
    )
    monkeypatch.setattr(
        mw, "UpdateWorker",
        lambda *a, **k: UpdateWorker(
            *a, official_checker=official, **{**k, "max_parallel": 1}
        ),
    )
    cache = Mock()
    cache.load.return_value = {}
    win = mw.MainWindow(
        Mock(), SimpleNamespace(providers=[provider]), cache
    )
    win.show()
    # Laisse passer `init_load` (cache vide) avant d'ajouter les lignes.
    for _ in range(3):
        QApplication.processEvents()
    win._ensure_provider_columns()
    win.model.add_rows([
        {
            "name": name, "path": f"/Applications/{name}.app",
            "version": "1.0",
            "by_provider": {"torrentmac": {"latest_version": "1.0"}},
        }
        for name in ("Alpha", "Beta", "Gamma")
    ])
    for _ in range(3):
        QApplication.processEvents()
    yield win
    win.provider_delegate.set_active_row(None)
    win.close()


KEY_BETA = "path:/Applications/Beta.app"


def render(win):
    image = win.table.viewport().grab().toImage()
    assert image.devicePixelRatio() == 1
    return image


def cell(win, name_row, column):
    return win.table.visualRect(win.proxy.index(name_row, column))


def pixel(image, x, y):
    return image.pixelColor(x, y).name().upper()


def freeze(win, key, phase):
    delegate = win.provider_delegate
    delegate.set_active_row(key)
    delegate._timer.stop()
    delegate.phase = phase


def show_native_columns(win):
    """Affiche les colonnes peintes par le style natif (masquées par défaut)."""
    for column in (0, 2, win.model.official_column):
        win.table.setColumnHidden(column, False)
    QApplication.processEvents()


def test_active_row_background_on_every_column(window):
    show_native_columns(window)
    freeze(window, KEY_BETA, 0.0)
    image = render(window)

    columns = range(window.model.columnCount())
    # Colonnes 0, 2 et « officielle » passent par le style natif.
    assert not window.table.isColumnHidden(0)
    for column in columns:
        rect = cell(window, 1, column)
        assert pixel(image, rect.left() + 2, rect.top() + 2) == (
            theme.BG_ACTIVE_ROW
        ), column
        other = cell(window, 0, column)
        assert pixel(image, other.left() + 2, other.top() + 2) != (
            theme.BG_ACTIVE_ROW
        ), column


def test_active_background_wins_over_selection(window):
    show_native_columns(window)
    window.table.selectRow(1)
    QApplication.processEvents()
    freeze(window, KEY_BETA, 0.0)
    image = render(window)

    for column in range(window.model.columnCount()):
        rect = cell(window, 1, column)
        assert pixel(image, rect.left() + 2, rect.top() + 2) == (
            theme.BG_ACTIVE_ROW
        ), column


def test_other_selected_row_keeps_selection_background(window):
    window.table.selectRow(0)
    QApplication.processEvents()
    freeze(window, KEY_BETA, 0.0)
    image = render(window)

    rect = cell(window, 0, 1)
    assert pixel(image, rect.left() + 2, rect.top() + 2) == theme.BG_SELECTION
    # Sans sélection ni activité : fond de surface et séparateur.
    other = cell(window, 2, 1)
    assert pixel(image, other.left() + 2, other.top() + 2) == theme.BG_SURFACE
    assert pixel(image, other.center().x(), other.bottom()) == theme.SEPARATOR


def test_bottom_edge_shows_bar_not_separator(window):
    freeze(window, KEY_BETA, 0.0)
    image = render(window)
    rect = cell(window, 1, 1)

    # Phase 0 : le segment n'est pas encore entré, seule la piste est vue.
    for offset in (0, 1, 2):
        assert pixel(
            image, rect.center().x(), rect.bottom() - offset
        ) == theme.ACTIVE_BAR_TRACK
    # Au-dessus de la barre : fond de ligne, pas de piste.
    assert pixel(
        image, rect.center().x(), rect.bottom() - 3
    ) != theme.ACTIVE_BAR_TRACK
    assert pixel(image, rect.center().x(), rect.bottom()) != theme.SEPARATOR

    # Les autres lignes gardent leur séparateur.
    other = cell(window, 0, 1)
    assert pixel(image, other.center().x(), other.bottom()) == theme.SEPARATOR


def test_segment_slides_across_the_whole_row(window):
    table = window.table
    delegate = window.provider_delegate
    left, width = delegate._row_span(table)
    y = cell(window, 1, 1).bottom()
    accent = QColor(theme.ACTIVE_BAR)

    def bar_x_positions(phase):
        freeze(window, KEY_BETA, phase)
        image = render(window)
        limit = min(left + width, image.width())
        return [
            x for x in range(max(0, left), limit)
            if QColor(image.pixelColor(x, y)).red() < 0x80
        ]

    early = bar_x_positions(0.25)
    middle = bar_x_positions(0.5)
    late = bar_x_positions(0.75)
    assert early and middle and late
    assert max(early) < min(late)
    # Au milieu de la ligne, le coeur du segment est la couleur d'accent.
    freeze(window, KEY_BETA, 0.5)
    image = render(window)
    center = left + width // 2
    assert center < image.width()
    got = image.pixelColor(center, y)
    assert abs(got.red() - accent.red()) <= 6
    assert abs(got.green() - accent.green()) <= 6
    assert abs(got.blue() - accent.blue()) <= 6
    # Continuité : segment centré sur la frontière entre deux cellules.
    boundary = cell(window, 1, 1).right() + 1
    segment = min(
        width,
        max(
            delegate.SEGMENT_MIN,
            min(delegate.SEGMENT_MAX, width * delegate.SEGMENT_RATIO),
        ),
    )
    phase = (boundary - segment / 2 - left + segment) / (width + segment)
    straddling = bar_x_positions(phase)
    before = [x for x in straddling if x < boundary]
    after = [x for x in straddling if x >= boundary]
    assert before and after
    assert max(before) == boundary - 1 and min(after) == boundary


def test_render_unchanged_without_active_row(window):
    before = render(window)
    freeze(window, KEY_BETA, 0.3)
    assert render(window) != before
    window.provider_delegate.set_active_row(None)
    assert render(window) == before


def test_set_active_row_none_stops_the_timer(window):
    delegate = window.provider_delegate
    assert not delegate.animation_running()

    delegate.set_active_row(KEY_BETA)
    assert delegate.animation_running()
    assert delegate.active_row == KEY_BETA

    delegate.set_active_row(None)
    assert not delegate.animation_running()
    assert delegate.active_row is None


def test_active_row_follows_proxy_sort_by_installation_id(window):
    delegate = window.provider_delegate
    delegate.set_active_row(KEY_BETA)

    for order in (Qt.AscendingOrder, Qt.DescendingOrder):
        window.proxy.sort(1, order)
        flags = [
            delegate.is_active_index(window.proxy.index(row, column))
            for row in range(3)
            for column in (0, 1)
        ]
        titles = [
            window.proxy.index(row, 1).data() for row in range(3)
        ]
        active_rows = {
            row for row in range(3)
            if delegate.is_active_index(window.proxy.index(row, 1))
        }
        assert sum(flags) == 2
        assert [titles[r] for r in active_rows] == ["Beta"]


def test_tick_invalidates_only_the_active_row_rect(window, monkeypatch):
    delegate = window.provider_delegate
    viewport = window.table.viewport()
    calls = []
    monkeypatch.setattr(
        viewport.__class__, "update",
        lambda self, *args: calls.append(args), raising=False,
    )
    freeze(window, KEY_BETA, 0.0)
    calls.clear()

    delegate._tick()

    assert len(calls) == 1
    (rect,) = calls[0]
    expected = cell(window, 1, 1)
    assert isinstance(rect, QRect)
    assert rect.top() == expected.top()
    assert rect.height() == expected.height()
    assert rect.width() >= expected.width()


# --- cycle de vie avec un vrai worker ---------------------------------------


def wait_until(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "délai dépassé"
        QApplication.processEvents()
        time.sleep(0.005)


def start_scan(win, tmp_path, scraper, count):
    win.scanner = Scanner(apps(count))
    win.scraper = scraper
    win.cache = CacheManager(str(tmp_path / "cache.json"))
    win.refresh()


def test_scan_shows_placeholder_then_clears_everything(window, tmp_path):
    gate = threading.Event()
    reached = threading.Event()

    def on_search(position):
        if position == 2:
            reached.set()
            assert gate.wait(10)

    start_scan(window, tmp_path, Scraper(on_search), 3)
    wait_until(
        lambda: reached.is_set()
        and window.provider_delegate.active_row == "path:/Applications/App01.app"
    )

    # Ligne 2 : placeholder visible, ligne 1 déjà complétée.
    assert [r["name"] for r in window.model.rows] == ["App00", "App01"]
    assert window.model.rows[0]["official_update"]["status"] == "unknown"
    assert "official_update" not in window.model.rows[1]
    assert window.provider_delegate.animation_running()

    gate.set()
    wait_until(lambda: window._active_worker is None)

    assert [r["name"] for r in window.model.rows] == [
        "App00", "App01", "App02",
    ]
    assert all("official_update" in r for r in window.model.rows)
    assert window.provider_delegate.active_row is None
    assert not window.provider_delegate.animation_running()
    assert window._scan_placeholders is None


def test_cancelled_scan_leaves_no_active_row_nor_placeholder(
    window, tmp_path
):
    holder = {}

    def on_search(position):
        if position == 2:
            holder["worker"].cancel()

    start_scan(window, tmp_path, Scraper(on_search), 5)
    holder["worker"] = window._active_worker
    wait_until(lambda: window._active_worker is None)

    names = [r["name"] for r in window.model.rows]
    assert names == ["App00", "App01"]
    assert all("official_update" in r for r in window.model.rows)
    assert window.provider_delegate.active_row is None
    assert not window.provider_delegate.animation_running()
    assert window._scan_placeholders is None


def test_uncompleted_placeholder_is_removed_when_worker_ends(window):
    window.model.reset()
    window._scan_placeholders = set()
    base = apps(1)[0]
    base["installation_id"] = installation_id(base)

    window.on_row_started(base)
    assert len(window.model.rows) == 1
    assert window.provider_delegate.active_row == base["installation_id"]

    window._worker_finished()

    assert window.model.rows == []
    assert window.provider_delegate.active_row is None
    assert not window.provider_delegate.animation_running()


def test_update_worker_marks_existing_row_without_adding_any(
    window, tmp_path
):
    existing = len(window.model.rows)
    window.cache = CacheManager(str(tmp_path / "cache.json"))
    window.scraper = Scraper()
    window._update_single_row(1)
    assert window._active_worker is not None
    wait_until(lambda: window._active_worker is None)

    assert len(window.model.rows) == existing
    assert window._scan_placeholders is None
    assert window.provider_delegate.active_row is None
    assert not window.provider_delegate.animation_running()


# --- lignes actives multiples et barre déterminée ---------------------------

KEY_ALPHA = "path:/Applications/Alpha.app"
KEY_GAMMA = "path:/Applications/Gamma.app"


def test_activate_and_deactivate_rows_keep_timer_until_empty(window):
    delegate = window.provider_delegate
    delegate.activate_row(KEY_ALPHA)
    delegate.activate_row(KEY_BETA)
    assert delegate.animation_running()
    assert delegate.active_rows == (KEY_ALPHA, KEY_BETA)
    assert delegate.active_row == KEY_BETA

    delegate.deactivate_row(KEY_BETA)
    assert delegate.animation_running()
    assert delegate.active_row == KEY_ALPHA

    delegate.deactivate_row(KEY_BETA)  # sans effet
    delegate.deactivate_row(KEY_ALPHA)
    assert not delegate.animation_running()
    assert delegate.active_row is None


def test_is_active_index_tests_membership(window):
    delegate = window.provider_delegate
    delegate.activate_row(KEY_ALPHA)
    delegate.activate_row(KEY_GAMMA)
    active = {
        window.proxy.index(row, 1).data(Qt.DisplayRole)
        for row in range(window.proxy.rowCount())
        if delegate.is_active_index(window.proxy.index(row, 1))
    }
    assert active == {"Alpha", "Gamma"}


def test_set_active_row_replaces_the_whole_set(window):
    delegate = window.provider_delegate
    delegate.activate_row(KEY_ALPHA)
    delegate.activate_row(KEY_GAMMA)
    delegate.set_active_row(KEY_BETA)
    assert delegate.active_rows == (KEY_BETA,)
    delegate.set_active_row(None)
    assert delegate.active_rows == ()
    assert not delegate.animation_running()


def test_tick_invalidates_every_active_row(window, monkeypatch):
    delegate = window.provider_delegate
    viewport = window.table.viewport()
    delegate.activate_row(KEY_ALPHA)
    delegate.activate_row(KEY_GAMMA)
    delegate._timer.stop()
    calls = []
    monkeypatch.setattr(
        viewport.__class__, "update",
        lambda self, *args: calls.append(args), raising=False,
    )

    delegate._tick()

    tops = {args[0].top() for args in calls}
    assert tops == {
        cell(window, 0, 1).top(), cell(window, 2, 1).top(),
    }


def test_determinate_bar_paints_fraction_and_resets(window):
    delegate = window.provider_delegate
    freeze(window, KEY_BETA, 0.0)
    delegate.set_active_progress(0.5)
    image = render(window)
    left, width = delegate._row_span(window.table)
    y = cell(window, 1, 1).bottom()

    filled = image.pixelColor(left + width // 4, y).name().upper()
    empty = image.pixelColor(left + 3 * width // 4, y).name().upper()
    assert filled == theme.ACTIVE_BAR
    assert empty == theme.ACTIVE_BAR_TRACK

    delegate.set_active_progress(2.0)
    assert delegate._active_fraction == 1.0
    delegate.set_active_progress(None)
    assert delegate._active_fraction is None

    delegate.set_active_progress(0.3)
    delegate.set_active_row(None)
    assert delegate._active_fraction is None


def test_install_rows_use_their_own_fraction_scan_rows_stay_indeterminate(
    window,
):
    delegate = window.provider_delegate
    delegate.set_row_progress(KEY_BETA, 0.5, "Téléchargement…")  # installation
    delegate.activate_row(KEY_ALPHA)  # analyse
    delegate._timer.stop()
    delegate.phase = 0.0  # segment indéterminé hors de la ligne
    image = render(window)
    left, width = delegate._row_span(window.table)

    beta_y = cell(window, 1, 1).bottom()
    alpha_y = cell(window, 0, 1).bottom()
    # Installation : barre déterminée (moitié remplie, moitié piste).
    assert pixel(image, left + width // 4, beta_y) == theme.ACTIVE_BAR
    assert pixel(image, left + 3 * width // 4, beta_y) == theme.ACTIVE_BAR_TRACK
    # Analyse : indéterminée (à la phase 0 : piste seule).
    assert pixel(image, left + width // 4, alpha_y) == theme.ACTIVE_BAR_TRACK
    assert pixel(image, left + 3 * width // 4, alpha_y) == theme.ACTIVE_BAR_TRACK

    # Deux installations : chacune sa fraction.
    delegate.set_row_progress(KEY_GAMMA, 0.9)
    delegate.set_row_progress(KEY_BETA, 0.1)
    image = render(window)
    gamma_y = cell(window, 2, 1).bottom()
    assert pixel(image, left + width // 2, gamma_y) == theme.ACTIVE_BAR
    assert pixel(image, left + width // 2, beta_y) == theme.ACTIVE_BAR_TRACK
    delegate.clear_row_progress(KEY_BETA)
    delegate.clear_row_progress(KEY_GAMMA)
    delegate.deactivate_row(KEY_ALPHA)


def test_active_row_background_for_install_rows_but_not_for_errors(window):
    delegate = window.provider_delegate
    delegate.set_row_progress(KEY_BETA, 0.3)
    delegate._timer.stop()
    image = render(window)
    rect = cell(window, 1, 1)
    assert pixel(image, rect.left() + 2, rect.top() + 2) == theme.BG_ACTIVE_ROW

    delegate.set_row_error(KEY_BETA, "Échec test", timeout_ms=0)
    image = render(window)
    assert pixel(image, rect.left() + 2, rect.top() + 2) != theme.BG_ACTIVE_ROW
    assert not delegate.animation_running()
    delegate.clear_row_progress(KEY_BETA)


def test_tick_drops_active_key_missing_from_model(window):
    delegate = window.provider_delegate
    delegate.activate_row("path:/nonexistent/Ghost.app")
    assert delegate.animation_running()
    delegate._tick()
    assert not delegate.active_rows and not delegate.animation_running()
