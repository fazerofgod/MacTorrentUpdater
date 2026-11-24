"""Options persistées, liens avec ancre, icônes asynchrones, popin depuis la fenêtre."""

import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QRect, QUrl
from PySide6.QtGui import QFont, QImage
from PySide6.QtWidgets import QApplication, QLabel

from app.core.settings_manager import SettingsManager
from app.ui import icon_loader as il
from app.ui import main_window as mw
from app.ui import workers
from app.ui.compact_grid import compact_grid, compact_source_layout
from app.ui.provider_cell_delegate import ProviderCellDelegate
from app.ui.table_model import ApplicationTableModel


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def make_window(qapp, tmp_path, monkeypatch):
    path = str(tmp_path / "settings.json")
    monkeypatch.setattr(
        mw, "SettingsManager", lambda _path: SettingsManager(path)
    )
    provider = SimpleNamespace(name="torrentmac", label="TorrentMac", base_url="")
    monkeypatch.setattr(mw, "build_providers", lambda _cfg: [provider])
    windows = []

    def build():
        cache = Mock()
        cache.load.return_value = {}
        win = mw.MainWindow(
            Mock(), SimpleNamespace(providers=[provider]), cache
        )
        win._ensure_provider_columns()
        windows.append(win)
        return win

    build.path = path
    yield build
    for win in windows:
        win.close()


def drain_links():
    for worker in list(workers._link_orphans):
        worker.wait(5000)
    for _ in range(5):
        QApplication.processEvents()


def png(path, color=0xFFF97316):
    image = QImage(128, 128, QImage.Format_ARGB32)
    image.fill(color)
    assert image.save(str(path))
    return str(path)


# --- Options ---------------------------------------------------------------


def test_options_default_checked_and_applied(make_window):
    win = make_window()
    for action in (
        win.action_show_legend,
        win.action_show_source_status,
        win.action_open_links_at_download,
    ):
        assert action.isCheckable() and action.isChecked()
    assert not win.state_legend.isHidden()
    assert not win.source_status.isHidden()


def test_legend_and_status_options_persist_and_apply_on_restart(make_window):
    win = make_window()
    win.action_show_legend.setChecked(False)
    win.action_show_source_status.setChecked(False)
    win.action_open_links_at_download.setChecked(False)
    assert win.state_legend.isHidden()
    assert win.source_status.isHidden()

    settings = SettingsManager(make_window.path)
    assert settings.get_ui_option("show_legend") is False
    assert settings.get_ui_option("show_source_status") is False
    assert settings.get_ui_option("open_links_at_download") is False

    other = make_window()
    assert not other.action_show_legend.isChecked()
    assert not other.action_show_source_status.isChecked()
    assert not other.action_open_links_at_download.isChecked()
    assert other.state_legend.isHidden()
    assert other.source_status.isHidden()
    # Masqué : aucune requête de test réseau n'est lancée.
    assert other.source_status._checks_enabled is False
    other.source_status.refresh()
    assert other.source_status._pending == set()

    other.action_show_legend.setChecked(True)
    assert not other.state_legend.isHidden()
    other.set_view_mode("compact", persist=False)
    assert other.state_legend.isHidden()  # la vue compacte masque la légende


def test_status_checks_resume_when_shown_again(make_window, monkeypatch):
    win = make_window()
    win.action_show_source_status.setChecked(False)
    calls = []
    monkeypatch.setattr(
        type(win.source_status), "_start_request",
        lambda self, *a, **k: calls.append(a),
    )
    win.source_status._sources = {"x": "https://exemple.com"}
    win.source_status.refresh()
    assert calls == []
    win.action_show_source_status.setChecked(True)
    assert len(calls) == 1


# --- Liens externes -----------------------------------------------------------


@pytest.fixture
def opened(monkeypatch):
    urls = []
    monkeypatch.setattr(
        mw, "QDesktopServices",
        SimpleNamespace(openUrl=lambda url: urls.append(url) or True),
    )
    return urls


def test_open_external_uses_resolved_url(make_window, opened, monkeypatch):
    thread_names = []

    def fake_resolve(url, **_kw):
        thread_names.append(threading.current_thread() is threading.main_thread())
        return url + "#download"

    monkeypatch.setattr(workers, "resolve_download_url", fake_resolve)
    win = make_window()
    QApplication.processEvents()  # laisse passer init_load (QTimer 0)
    win.status_line.setText("avant")
    win.open_external("https://exemple.com/app")
    assert win.status_line.text() == "Ouverture…"
    drain_links()
    assert [u.toEncoded().data() for u in opened] == [
        b"https://exemple.com/app#download"
    ]
    assert thread_names == [False]  # hors du thread UI
    assert win.status_line.text() == "avant"


def test_open_external_disabled_opens_original_without_worker(
    make_window, opened, monkeypatch
):
    monkeypatch.setattr(
        workers, "resolve_download_url",
        lambda *a, **k: pytest.fail("ne doit pas résoudre"),
    )
    win = make_window()
    win.action_open_links_at_download.setChecked(False)
    before = list(workers._link_orphans)
    url = "https://exemple.com/p?a=1&b=%20x"
    win.open_external(url)
    assert workers._link_orphans == before
    assert len(opened) == 1
    assert opened[0].toEncoded().data() == url.encode()
    assert win.status_line.text() != "Ouverture…"


def test_open_external_preserves_query_bytes_when_resolved(
    make_window, opened, monkeypatch
):
    url = "https://exemple.com/p?a=1&b=%20x"
    monkeypatch.setattr(workers, "resolve_download_url", lambda u, **k: u)
    win = make_window()
    win.open_external(url)
    drain_links()
    assert opened[0].toEncoded().data() == url.encode()


def test_open_external_resolution_error_falls_back_to_original(
    make_window, opened, monkeypatch
):
    def boom(url, **_kw):
        raise RuntimeError("réseau")

    monkeypatch.setattr(workers, "resolve_download_url", boom)
    win = make_window()
    win.open_external("https://exemple.com/app")
    drain_links()
    assert [u.toEncoded().data() for u in opened] == [b"https://exemple.com/app"]


def test_open_external_rapid_clicks_one_worker_each(
    make_window, opened, monkeypatch
):
    monkeypatch.setattr(workers, "resolve_download_url", lambda u, **k: u + "#a")
    win = make_window()
    for number in range(3):
        win.open_external(f"https://exemple.com/{number}")
    assert win._pending_opens == 3
    drain_links()
    assert win._pending_opens == 0
    assert sorted(u.toEncoded().data() for u in opened) == [
        b"https://exemple.com/0#a",
        b"https://exemple.com/1#a",
        b"https://exemple.com/2#a",
    ]
    assert workers._link_orphans == []


def test_open_external_rejects_unsafe_and_skips_magnet_resolution(
    make_window, opened, monkeypatch
):
    monkeypatch.setattr(
        workers, "resolve_download_url",
        lambda *a, **k: pytest.fail("pas de résolution"),
    )
    win = make_window()
    win.open_external("javascript:alert(1)")
    win.open_external("file:///etc/passwd")
    assert opened == []
    magnet = "magnet:?xt=urn:btih:abcdef"
    win.open_external(magnet)
    assert len(opened) == 1


def test_open_url_invalid_encoded_falls_back(make_window, opened):
    mw.MainWindow._open_url("https://exemple.com/%zz", fallback="https://exemple.com/")
    assert opened and isinstance(opened[0], QUrl)


# --- Icônes ----------------------------------------------------------------------


def test_icon_loader_loads_png_off_ui_thread(qapp, tmp_path, monkeypatch):
    path = png(tmp_path / "icon.png")
    threads = []
    real = il.read_icon_image

    def spy(p):
        threads.append(threading.current_thread() is threading.main_thread())
        return real(p)

    monkeypatch.setattr(il, "read_icon_image", spy)
    loader = il.IconLoader()
    ready = []
    loader.icon_ready.connect(ready.append)
    loader.request(path)
    loader.request(path)  # déjà en cours : ignoré
    assert loader.wait_for_done(5000)
    for _ in range(5):
        QApplication.processEvents()
    assert ready == [path]
    pixmap = loader.pixmap(path)
    assert pixmap is not None and not pixmap.isNull()
    assert max(pixmap.width(), pixmap.height()) <= il.LOAD_SIZE
    loader.request(path)  # en cache : aucune relecture
    loader.wait_for_done(1000)
    assert threads == [False]


def test_icon_loader_unreadable_file_is_reported_once(qapp, tmp_path):
    loader = il.IconLoader()
    ready = []
    loader.icon_ready.connect(ready.append)
    missing = str(tmp_path / "absent.png")
    loader.request(missing)
    loader.wait_for_done(5000)
    for _ in range(5):
        QApplication.processEvents()
    assert loader.has_failed(missing) and loader.pixmap(missing) is None
    loader.request(missing)
    loader.wait_for_done(1000)
    assert ready == [missing]


def test_model_emits_data_changed_when_icon_arrives(qapp, tmp_path):
    path = png(tmp_path / "a.png")
    model = ApplicationTableModel()
    model.add_rows([
        {"name": "Alpha", "path": "/nope/Alpha.app", "version": "1",
         "icon_path": path},
        {"name": "Beta", "path": "/nope/Beta.app", "version": "1"},
    ])
    changes = []
    model.dataChanged.connect(lambda a, b, roles: changes.append((a.row(), a.column(), b.column())))

    assert model.icon_pixmap(model.rows[0]) is None  # placeholder, chargement lancé
    assert model.icon_loader.wait_for_done(5000)
    for _ in range(5):
        QApplication.processEvents()
    assert (0, 0, 1) in changes
    assert all(row == 0 for row, _a, _b in changes)
    pixmap = model.icon_pixmap(model.rows[0])
    assert pixmap is not None and not pixmap.isNull()


def test_no_icon_path_gives_placeholder(qapp):
    model = ApplicationTableModel()
    model.add_rows([{"name": "Zed", "path": "/nope/Zed.app", "version": "1"}])
    assert model.icon_pixmap(model.rows[0]) is None
    delegate = ProviderCellDelegate()
    index = model.index(0, 1)
    icon = delegate._icon_for(index, model.rows[0])
    assert not icon.isNull()  # pastille à initiale


# --- Délégué : géométrie décalée par l'icône -----------------------------------------


def test_compact_grid_is_shifted_by_icon():
    rect = QRect(0, 0, 900, 56)
    grid = compact_grid(rect, QFont())
    left = ProviderCellDelegate.text_left(rect)
    assert grid["icon"].right() < left
    assert grid["name"].left() == left
    assert rect.contains(grid["icon"])


def test_hit_testing_with_icon_offset(make_window):
    win = make_window()
    win.model.add_rows([{
        "name": "Alpha", "path": "/nope/Alpha.app", "version": "1.0",
        "by_provider": {"torrentmac": {
            "latest_version": "2.0", "update_url": "https://exemple.org/a",
        }},
        "official_update": {
            "status": "available", "installed_version": "1.0",
            "latest_version": "3.0", "url": "https://exemple.org/off",
        },
    }])
    index = win.proxy.index(0, 1)
    delegate = win.provider_delegate
    font = win.table.font()
    rect = QRect(0, 0, 500, 72)
    layout = delegate.standard_layout(rect)

    # Aucune zone par défaut : le titre n'agit que si l'option est active.
    assert delegate.hit_action(index, rect, layout["icon"].center(), font)[0] is None
    assert delegate.hit_action(index, rect, layout["title"].center(), font)[0] is None
    assert delegate.hit_action(index, rect, QRect(rect.left() + 2, 2, 1, 1).center(), font)[0] is None
    delegate.launch_on_title = True
    assert delegate.hit_action(index, rect, layout["icon"].center(), font)[0] == "application"
    assert delegate.hit_action(index, rect, layout["title"].center(), font)[0] == "application"
    delegate.launch_on_title = False

    assert delegate.hit_action(
        index, rect, delegate._hide_rect(rect).center(), font
    )[0] == "hide"
    assert delegate.hit_action(
        index, rect, layout["subtitle"].center(), font
    ) == ("link", "https://exemple.org/off")

    delegate.compact = True
    crect = QRect(0, 0, 1000, 56)
    grid = compact_grid(crect, font)
    best = win.model.rows[0]["best_update"]
    pill = compact_source_layout(grid["source"], font, best)["pill"]
    assert delegate.hit_action(index, crect, pill.center(), font) == (
        "link", best["url"]
    )
    assert delegate.hit_action(
        index, crect, grid["available"].center(), font
    ) == ("link", best["url"])
    assert delegate.hit_action(
        index, crect, grid["installed"].center(), font
    )[0] is None
    assert delegate.hit_action(
        index, crect, grid["icon"].center(), font
    )[0] is None
    delegate.compact = False


def test_icon_column_hidden_but_present(make_window):
    win = make_window()
    win.set_view_mode("standard", persist=False)
    assert win.model.columnCount() >= 4
    assert win.table.isColumnHidden(0)
    assert not win.table.isColumnHidden(1)


# --- Fenêtre : bouton d'ajout, libellé de tri supprimé -----------------------------------


def test_sort_hint_removed(make_window):
    win = make_window()
    texts = [label.text() for label in win.findChildren(QLabel)]
    assert not any("trier" in text.lower() for text in texts)


def test_add_source_button_opens_same_sources_dialog(make_window, monkeypatch):
    created = []

    class FakeDialog:
        def __init__(self, settings, parent=None):
            created.append((settings, parent))
            self.sources_changed = SimpleNamespace(connect=lambda f: None)

        def exec(self):
            created.append("exec")

    monkeypatch.setattr(mw, "SourcesDialog", FakeDialog)
    win = make_window()
    assert not win.add_source_btn.isHidden()
    assert win.add_source_btn.text() == "+ Ajouter une source"
    win.add_source_btn.click()
    win.action_manage_sources.trigger()
    assert created.count("exec") == 2
    assert all(c[1] is win for c in created if c != "exec")
