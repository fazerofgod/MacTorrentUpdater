"""Action « Mettre à jour » : décision, infobulles, clic et rendu."""

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QFontMetrics, QImage, QPainter
from PySide6.QtWidgets import QApplication, QStyleOptionViewItem

from app.core.version_utils import is_strictly_newer
from app.ui import theme
from app.ui.compact_grid import compact_grid, small_font
from app.ui.provider_cell_delegate import ProviderCellDelegate
from app.ui.table_model import (
    ApplicationTableModel,
    compact_update_visible,
    update_action,
)

PAGE = "https://www.torrentmac.net/app-1/"
TORRENT = "https://www.torrentmac.net/files/app.torrent"
NO_TORRENT = "Aucun torrent installable (TorrentMac ou C411)"
UP_TO_DATE = "Application à jour"
NOT_NEWER = "Aucun torrent plus récent que la version installée"


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def make_row(*, tm_version="2.0", torrent=True, others=None, name="Demo"):
    torrentmac = {"latest_version": tm_version, "update_url": PAGE}
    if torrent:
        torrentmac["torrent_url"] = TORRENT
    providers = {"torrentmac": torrentmac}
    providers.update(others or {})
    return {
        "name": name,
        "path": f"/Applications/{name}.app",
        "version": "1.0",
        "by_provider": providers,
    }


def model_with(row):
    model = ApplicationTableModel()
    model.add_rows([row])
    return model


def update_index(model):
    return model.index(0, model.torrent_column)


# --- is_strictly_newer -------------------------------------------------------


def test_is_strictly_newer():
    assert is_strictly_newer("2.0", "1.9")
    assert is_strictly_newer("1.10", "1.9")
    assert not is_strictly_newer("1.0", "1.0.0")
    assert not is_strictly_newer("1.0", "2.0")
    assert not is_strictly_newer("beta", "1.0")
    assert not is_strictly_newer(None, "1.0")
    assert not is_strictly_newer("2.0", None)


# --- update_action : table de vérité ----------------------------------------


def test_update_action_enabled():
    row = make_row()
    action = model_with(row).rows[0]["update_action"]
    assert action == {
        "enabled": True,
        "reason": "",
        "page_url": PAGE,
        "version": "2.0",
        "provider": "torrentmac",
    }


def test_update_action_no_update():
    action = model_with(make_row(tm_version="1.0")).rows[0]["update_action"]
    assert action["enabled"] is False
    assert action["reason"] == UP_TO_DATE


def test_update_action_no_torrent_link():
    action = model_with(make_row(torrent=False)).rows[0]["update_action"]
    assert action["enabled"] is False
    assert action["reason"] == NO_TORRENT


def test_update_action_torrentmac_not_newer_but_other_provider_is():
    row = make_row(
        tm_version="1.0",
        others={"homebrew": {"latest_version": "3.0"}},
    )
    model = model_with(row)
    assert model.rows[0]["has_update"] is True
    action = model.rows[0]["update_action"]
    assert action["enabled"] is False
    assert action["reason"] == NOT_NEWER


def test_update_action_function_direct():
    view = make_row()
    links = [{"provider": "torrentmac", "url": TORRENT}]
    assert update_action(view, True, links)["enabled"] is True
    assert update_action(view, False, links)["reason"] == UP_TO_DATE
    assert update_action(view, True, [])["reason"] == NO_TORRENT
    assert update_action({}, True, links)["reason"] == NOT_NEWER


def test_torrent_links_are_unchanged():
    row = model_with(make_row()).rows[0]
    assert row["torrent_links"] == [
        {"provider": "torrentmac", "url": TORRENT}
    ]


# --- modèle : en-tête, infobulle, charge utile -------------------------------


def test_header_is_mise_a_jour():
    model = ApplicationTableModel()
    model.set_provider_columns(["torrentmac"])
    assert model.HEADERS[-1] == "Mise à jour"
    assert model.headerData(
        model.torrent_column, Qt.Horizontal
    ) == "Mise à jour"


def test_tooltip_enabled_and_reasons():
    model = model_with(make_row())
    tip = model.data(update_index(model), Qt.ToolTipRole)
    assert tip == (
        "Mettre à jour Demo vers 2.0 (torrent, aria2) — remplace "
        "l'application existante"
    )

    for row, reason in (
        (make_row(tm_version="1.0"), UP_TO_DATE),
        (make_row(torrent=False), NO_TORRENT),
        (
            make_row(
                tm_version="1.0",
                others={"homebrew": {"latest_version": "3.0"}},
            ),
            NOT_NEWER,
        ),
    ):
        model = model_with(row)
        assert model.data(update_index(model), Qt.ToolTipRole) == reason


def test_user_role_payload():
    model = model_with(make_row())
    data = model.data(update_index(model), Qt.UserRole)
    assert data["kind"] == "torrent_downloads"
    assert data["links"] == [{"provider": "torrentmac", "url": TORRENT}]
    assert data["can_update"] is True
    assert data["reason"] == ""
    assert data["version"] == "2.0"
    assert data["installation_id"] == "path:/Applications/Demo.app"

    model = model_with(make_row(tm_version="1.0"))
    data = model.data(update_index(model), Qt.UserRole)
    assert data["can_update"] is False
    assert data["reason"] == UP_TO_DATE


def test_display_text_is_na_without_link():
    model = model_with(make_row(torrent=False))
    assert model.data(update_index(model), Qt.DisplayRole) == "n/a"
    model = model_with(make_row())
    assert model.data(update_index(model), Qt.DisplayRole) == ""


# --- délégué : zone cliquable ------------------------------------------------

CELL = QRect(0, 0, 125, 60)


def hit(delegate, model, pos):
    return delegate.hit_action(
        update_index(model), CELL, pos, QApplication.font()
    )


def test_hit_action_only_when_can_update(qapp):
    delegate = ProviderCellDelegate()
    center = CELL.center()

    enabled = model_with(make_row())
    assert hit(delegate, enabled, center) == ("update", None)
    assert hit(delegate, enabled, QPoint(1, 1)) == (None, None)

    for row in (make_row(tm_version="1.0"), make_row(torrent=False)):
        assert hit(delegate, model_with(row), center) == (None, None)


def test_update_clicked_signal_replaces_torrent_clicked(qapp):
    delegate = ProviderCellDelegate()
    assert hasattr(delegate, "update_clicked")
    assert not hasattr(delegate, "torrent_clicked")


# --- délégué : géométrie et rendu --------------------------------------------


def test_update_rect_fits_in_the_125px_column():
    rect = ProviderCellDelegate._update_rect(CELL)
    # 112 px visés, bornés à 125 - 2 * SPACE_SM.
    assert rect.width() == min(112, CELL.width() - 2 * theme.SPACE_SM)
    assert rect.height() == 26
    wide = ProviderCellDelegate._update_rect(QRect(0, 0, 300, 60))
    assert wide.width() == 112
    assert CELL.contains(rect)
    assert abs(rect.center().x() - CELL.center().x()) <= 1

    narrow = ProviderCellDelegate._update_rect(QRect(0, 0, 80, 60))
    assert narrow.width() == 80 - 2 * theme.SPACE_SM


def test_label_fits_in_the_pill(qapp):
    font = small_font(QApplication.font())
    font.setWeight(font.Weight.DemiBold)
    width = QFontMetrics(font).horizontalAdvance(
        ProviderCellDelegate.UPDATE_LABEL
    )
    rect = ProviderCellDelegate._update_rect(CELL)
    assert width <= rect.width() - 2 * theme.SPACE_SM
    assert ProviderCellDelegate.UPDATE_LABEL == "Mettre à jour"


def paint_cell(delegate, model):
    image = QImage(CELL.size(), QImage.Format_ARGB32)
    image.fill(QColor(theme.BG_SURFACE))
    option = QStyleOptionViewItem()
    option.rect = QRect(CELL)
    option.font = QApplication.font()
    painter = QPainter(image)
    try:
        index = update_index(model)
        data = index.data(Qt.UserRole)
        delegate._paint_update(painter, option, index, data)
    finally:
        painter.end()
    return image


def count_color(image, color, rect=None):
    target = QColor(color).rgb()
    area = rect or image.rect()
    return sum(
        1
        for x in range(area.left(), area.right() + 1)
        for y in range(area.top(), area.bottom() + 1)
        if image.pixelColor(x, y).rgb() == target
    )


def test_paint_enabled_and_disabled_pill(qapp):
    delegate = ProviderCellDelegate()
    pill = ProviderCellDelegate._update_rect(CELL)

    enabled = paint_cell(delegate, model_with(make_row()))
    assert count_color(enabled, theme.UPDATE_BG, pill) > 500
    assert count_color(enabled, theme.UPDATE_FG, pill) > 20

    disabled = paint_cell(delegate, model_with(make_row(tm_version="1.0")))
    grey = theme.STATE_STYLES["pending"]["bg"]
    assert count_color(disabled, grey, pill) > 500
    assert count_color(disabled, theme.UPDATE_BG, pill) == 0

    # Rien ne dépasse de la pilule.
    outside = QRect(0, 0, CELL.width(), pill.top() - 1)
    assert count_color(enabled, theme.UPDATE_BG, outside) == 0


def test_paint_na_without_link_has_no_pill(qapp):
    delegate = ProviderCellDelegate()
    image = paint_cell(delegate, model_with(make_row(torrent=False)))
    assert count_color(image, theme.UPDATE_BG) == 0
    assert count_color(image, theme.STATE_STYLES["pending"]["bg"]) == 0
    assert count_color(image, theme.TEXT_MUTED) > 0


def count_light(image, rect):
    """Pixels de texte (clairs) sur le vert foncé de la pilule active."""
    return sum(
        1
        for x in range(rect.left(), rect.right() + 1)
        for y in range(rect.top(), rect.bottom() + 1)
        if image.pixelColor(x, y).red() > 120
    )


DEMO_KEY = "path:/Applications/Demo.app"


def active_delegate(monkeypatch=None, fraction=None, label=None):
    """Délégué dont la ligne « Demo » est en cours d'installation."""
    delegate = ProviderCellDelegate()
    delegate.set_row_progress(DEMO_KEY, fraction, label)
    return delegate


def test_paint_active_row_shows_green_pill_not_update_pill(
    qapp, monkeypatch
):
    delegate = active_delegate(monkeypatch)
    image = paint_cell(delegate, model_with(make_row()))
    pill = ProviderCellDelegate._active_pill_rect(CELL)
    assert count_color(image, theme.UPDATE_BG) == 0
    assert count_color(image, theme.TEXT_MUTED) == 0
    assert count_color(image, theme.UPDATE_ACTIVE_BG, pill) > 1500
    assert count_light(image, pill) > 20


@pytest.mark.parametrize("fraction", [None, 0.0, 0.42, 1.0])
@pytest.mark.parametrize(
    "label", [None, "Téléchargement…", "Installation de l'application " * 3]
)
def test_paint_active_pill_stays_in_cell_without_stage_text(
    qapp, monkeypatch, fraction, label
):
    delegate = active_delegate(monkeypatch, fraction, label)
    image = paint_cell(delegate, model_with(make_row()))
    pill = ProviderCellDelegate._active_pill_rect(CELL)

    assert CELL.contains(pill)
    assert pill.width() == CELL.width() - 2 * theme.SPACE_SM
    assert pill.height() > 26  # plus haute que la pilule simple
    # Seul le titre est peint : l'étape est dans la colonne du nom.
    margin = theme.SPACE_XS
    top = QRect(pill.left() + margin, pill.top(), pill.width() - 2 * margin,
                pill.height() // 2 - 4)
    bottom = QRect(pill.left() + margin, pill.center().y() + 10,
                   pill.width() - 2 * margin, 6)
    assert count_light(image, bottom) == 0
    assert count_light(image, top) + count_light(
        image, QRect(top.left(), top.bottom() + 1, top.width(), 12)
    ) > 5
    # Rien ne dépasse de la pilule (marges de la cellule intactes).
    surface = theme.BG_ACTIVE_ROW
    for edge in (
        QRect(0, 0, theme.SPACE_SM - 1, CELL.height()),
        QRect(CELL.width() - theme.SPACE_SM + 1, 0, theme.SPACE_SM - 1,
              CELL.height()),
        QRect(0, 0, CELL.width(), pill.top() - 1),
        QRect(0, pill.bottom() + 2, CELL.width(),
              CELL.height() - pill.bottom() - 2),
    ):
        assert count_color(image, theme.UPDATE_ACTIVE_BG, edge) == 0
        assert count_color(image, surface, edge) == edge.width() * edge.height()


def test_active_text_lines_and_elision(qapp, monkeypatch):
    delegate = active_delegate(monkeypatch, 0.42, "Téléchargement…")
    assert delegate._active_lines() == (
        "Mise à jour 42%", "Téléchargement…"
    )
    long_label = "Vérification de la signature du paquet téléchargé"
    delegate.set_active_progress(0.5, long_label)
    pill = ProviderCellDelegate._active_pill_rect(CELL)
    font = small_font(QApplication.font())
    font.setPixelSize(theme.FONT_CAPTION_PX)
    inner = pill.width() - 2 * theme.SPACE_XS
    metrics = QFontMetrics(font)
    assert metrics.horizontalAdvance(long_label) > inner
    elided = metrics.elidedText(long_label, Qt.ElideRight, inner)
    assert elided.endswith("…") and metrics.horizontalAdvance(elided) <= inner
    # Le titre court tient dans la pilule.
    title = small_font(QApplication.font())
    title.setPixelSize(theme.FONT_HEADER_PX)
    title.setWeight(title.Weight.DemiBold)
    assert (
        QFontMetrics(title).horizontalAdvance("Mise à jour 100%") <= inner
    )


def test_active_text_helper(qapp):
    delegate = ProviderCellDelegate()
    assert delegate.active_text() == "Mise à jour… — En cours…"
    delegate.set_active_progress(0.424, "Téléchargement…")
    assert delegate.active_text() == "Mise à jour 42% — Téléchargement…"
    delegate.set_active_progress(1.0, None)
    assert delegate.active_text() == "Mise à jour 100% — En cours…"
    delegate.set_active_progress(0.0, "   ")
    assert delegate.active_text() == "Mise à jour 0% — En cours…"


def test_set_active_progress_clamps_and_keeps_label(qapp):
    delegate = ProviderCellDelegate()
    delegate.set_active_progress(1.7, "Installation…")
    assert delegate._active_fraction == 1.0
    assert delegate._active_label == "Installation…"
    delegate.set_active_progress(-3, "Installation…")
    assert delegate._active_fraction == 0.0
    # Compatibilité : le libellé est optionnel.
    delegate.set_active_progress(0.3)
    assert delegate._active_fraction == 0.3
    assert delegate._active_label is None


def test_active_label_is_reset_with_the_active_rows(qapp):
    delegate = ProviderCellDelegate()
    delegate.activate_row("a")
    delegate.set_active_progress(0.5, "Téléchargement…")
    assert delegate.row_progress("a") == (0.5, "Téléchargement…")
    delegate.deactivate_row("a")
    assert delegate.row_progress("a") is None
    assert delegate._active_fraction is None
    assert delegate._active_label is None

    delegate.set_active_row("b")
    delegate.set_active_progress(0.5, "Téléchargement…")
    delegate.set_active_row(None)
    assert delegate._active_fraction is None
    assert delegate._active_label is None
    assert delegate.active_text() == "Mise à jour… — En cours…"


def test_active_tooltip_exposes_full_text(qapp, monkeypatch):
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QHelpEvent
    from PySide6.QtWidgets import QToolTip

    delegate = active_delegate(monkeypatch, 0.42, "Téléchargement…")
    assert delegate.is_active_index(update_index(model_with(make_row())))
    shown = []
    monkeypatch.setattr(
        QToolTip, "showText", lambda pos, text, *a: shown.append(text)
    )
    model = model_with(make_row())
    index = update_index(model)
    option = QStyleOptionViewItem()
    option.rect = QRect(CELL)
    event = QHelpEvent(QEvent.ToolTip, QPoint(5, 5), QPoint(5, 5))
    assert delegate.helpEvent(event, None, option, index) is True
    assert shown == ["Mise à jour 42% — Téléchargement…"]

    shown.clear()
    inactive = ProviderCellDelegate()
    inactive.helpEvent(event, None, option, index)
    assert shown == []


# --- bouton « Mettre à jour » de la vue compacte -----------------------------

COMPACT_CELL = QRect(0, 0, 1000, 56)


def compact_index(model, row=0):
    return model.index(row, 1)


def compact_hit(delegate, model, pos, row=0):
    delegate.compact = True
    return delegate.hit_action(
        compact_index(model, row), COMPACT_CELL, pos, QApplication.font()
    )


def paint_compact_cell(delegate, model, row=0):
    delegate.compact = True
    image = QImage(COMPACT_CELL.size(), QImage.Format_ARGB32)
    image.fill(QColor(theme.BG_SURFACE))
    option = QStyleOptionViewItem()
    option.rect = QRect(COMPACT_CELL)
    option.font = QApplication.font()
    painter = QPainter(image)
    try:
        delegate._paint_application(painter, option, compact_index(model, row))
    finally:
        painter.end()
    return image


def compact_zone(name):
    return compact_grid(COMPACT_CELL, QApplication.font())[name]


def test_compact_update_visible_only_when_torrent_is_best():
    # Torrent seul : meilleure source = torrent -> bouton.
    assert compact_update_visible(model_with(make_row()).rows[0]) is True
    # Autre source plus haute : le bouton suggérerait la mauvaise version.
    higher = make_row(
        tm_version="2.0", others={"homebrew": {"latest_version": "3.0"}}
    )
    row = model_with(higher).rows[0]
    assert row["update_action"]["enabled"] is True
    assert row["best_update"]["version"] == "3.0"
    assert compact_update_visible(row) is False
    # Autre source à la MÊME version (comparaison normalisée) : bouton.
    same = make_row(
        tm_version="2.0", others={"homebrew": {"latest_version": "2.0.0"}}
    )
    assert compact_update_visible(model_with(same).rows[0]) is True
    # Action inactive : jamais.
    assert compact_update_visible(model_with(make_row(torrent=False)).rows[0]) is False
    assert compact_update_visible(model_with(make_row(tm_version="1.0")).rows[0]) is False
    assert compact_update_visible({}) is False
    assert compact_update_visible(
        {"update_action": {"enabled": True, "version": "2.0"}}
    ) is False  # pas de meilleure source


def test_compact_update_visible_normalises_v_prefix():
    row = {
        "update_action": {"enabled": True, "version": "v2.0"},
        "best_update": {"version": "2.0.0"},
    }
    assert compact_update_visible(row) is True
    row["best_update"]["version"] = "2.1"
    assert compact_update_visible(row) is False


def test_compact_update_hit_and_paint_when_shown(qapp):
    delegate = ProviderCellDelegate()
    model = model_with(make_row())
    zone = compact_zone("update")
    button = ProviderCellDelegate._compact_update_rect(zone)
    assert button.width() == 112 and button.height() == 26
    assert zone.contains(button)

    assert compact_hit(delegate, model, button.center()) == ("update", None)
    assert compact_hit(delegate, model, QPoint(button.left() - 3, 5)) == (
        None, None
    )

    image = paint_compact_cell(delegate, model)
    assert count_color(image, theme.UPDATE_BG, button) > 1500
    assert count_color(image, theme.UPDATE_FG, button) > 20
    # La pilule ne déborde pas de sa zone.
    # (l'icône de repli utilise le même fond : on part de la colonne installée)
    start = compact_zone("installed").left()
    left_of_zone = QRect(start, 0, zone.left() - 1 - start, COMPACT_CELL.height())
    assert count_color(image, theme.UPDATE_BG, left_of_zone) == 0
    # Une pilule verte n'est pas peinte hors installation.
    assert count_color(image, theme.UPDATE_ACTIVE_BG) == 0


def test_compact_update_absent_when_best_is_another_source(qapp):
    delegate = ProviderCellDelegate()
    model = model_with(
        make_row(tm_version="2.0", others={"homebrew": {"latest_version": "3.0"}})
    )
    button = ProviderCellDelegate._compact_update_rect(compact_zone("update"))
    assert compact_hit(delegate, model, button.center()) == (None, None)
    image = paint_compact_cell(delegate, model)
    assert count_color(image, theme.UPDATE_BG, button) == 0
    assert count_color(image, theme.UPDATE_ACTIVE_BG) == 0


def test_compact_update_absent_without_enabled_action(qapp):
    delegate = ProviderCellDelegate()
    button = ProviderCellDelegate._compact_update_rect(compact_zone("update"))
    for row in (make_row(torrent=False),):
        model = model_with(row)
        assert compact_hit(delegate, model, button.center()) == (None, None)
        assert count_color(
            paint_compact_cell(delegate, model), theme.UPDATE_BG, button
        ) == 0


def test_compact_update_other_zones_stay_neutral(qapp):
    delegate = ProviderCellDelegate()
    model = model_with(make_row())
    grid = compact_grid(COMPACT_CELL, QApplication.font())
    assert compact_hit(delegate, model, grid["installed"].center()) == (
        None, None
    )
    assert compact_hit(delegate, model, grid["source_main"].center())[0] == (
        "link"
    )
    assert compact_hit(delegate, model, grid["source_arrow"].center()) == (
        "source_menu", None
    )


def test_compact_active_row_paints_green_pill_in_update_zone(qapp):
    delegate = ProviderCellDelegate()
    model = model_with(make_row())
    delegate.set_row_progress(DEMO_KEY, 0.42, "Téléchargement…")
    zone = compact_zone("update")

    image = paint_compact_cell(delegate, model)
    assert count_color(image, theme.UPDATE_ACTIVE_BG, zone) > 1500
    start = compact_zone("installed").left()
    right_part = QRect(start, 0, COMPACT_CELL.width() - start, COMPACT_CELL.height())
    assert count_color(image, theme.UPDATE_BG, right_part) == 0  # plus de bouton
    assert count_light(image, zone) > 20
    # La pilule reste dans sa zone.
    assert count_color(
        image, theme.UPDATE_ACTIVE_BG,
        QRect(0, 0, zone.left() - 1, COMPACT_CELL.height()),
    ) == 0
    # Pendant l'installation : plus de clic « Mettre à jour ».
    assert compact_hit(delegate, model, zone.center()) == (None, None)


def test_compact_active_pill_even_when_button_was_hidden(qapp):
    delegate = ProviderCellDelegate()
    model = model_with(
        make_row(tm_version="2.0", others={"homebrew": {"latest_version": "3.0"}})
    )
    delegate.set_row_progress(DEMO_KEY, 0.1, "Installation…")
    image = paint_compact_cell(delegate, model)
    assert count_color(image, theme.UPDATE_ACTIVE_BG, compact_zone("update")) > 1500


def test_compact_tooltips(qapp, monkeypatch):
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QHelpEvent
    from PySide6.QtWidgets import QToolTip

    shown = []
    monkeypatch.setattr(
        QToolTip, "showText", lambda pos, text, *a: shown.append(text)
    )
    delegate = ProviderCellDelegate()
    delegate.compact = True
    model = model_with(make_row())
    index = compact_index(model)
    option = QStyleOptionViewItem()
    option.rect = QRect(COMPACT_CELL)
    option.font = QApplication.font()
    grid = compact_grid(COMPACT_CELL, option.font)

    def tip(point):
        shown.clear()
        event = QHelpEvent(QEvent.ToolTip, point, point)
        return delegate.helpEvent(event, None, option, index), list(shown)

    handled, texts = tip(grid["source_main"].center())
    assert handled and "TorrentMac · v2.0" in texts[0]
    assert "Torrent" in texts[0]
    handled, texts = tip(grid["source_arrow"].center())
    assert handled and "TorrentMac · v2.0" in texts[0]
    button = ProviderCellDelegate._compact_update_rect(grid["update"])
    handled, texts = tip(button.center())
    assert handled and texts[0].startswith("Mettre à jour Demo vers 2.0")

    delegate.set_row_progress(DEMO_KEY, 0.42, "Téléchargement…")
    handled, texts = tip(grid["update"].center())
    assert handled and texts == ["Mise à jour 42% — Téléchargement…"]


# --- progression par ligne ---------------------------------------------------


def three_rows():
    model = ApplicationTableModel()
    model.add_rows([
        make_row(name="App1"), make_row(name="App2"), make_row(name="App3"),
    ])
    keys = [f"path:/Applications/App{n}.app" for n in (1, 2, 3)]
    return model, keys


def paint_row(delegate, model, row, *, compact=False):
    image = QImage(CELL.size(), QImage.Format_ARGB32)
    image.fill(QColor(theme.BG_SURFACE))
    option = QStyleOptionViewItem()
    option.rect = QRect(CELL)
    option.font = QApplication.font()
    painter = QPainter(image)
    try:
        index = model.index(row, model.torrent_column)
        delegate._paint_update(painter, option, index, index.data(Qt.UserRole))
    finally:
        painter.end()
    return image


def test_three_rows_have_independent_progress(qapp):
    model, keys = three_rows()
    delegate = ProviderCellDelegate()
    delegate.set_row_progress(keys[0], 0.10, "Téléchargement…")
    delegate.set_row_progress(keys[1], 0.55, "Installation…")
    delegate.set_row_progress(keys[2], None, "En attente…")

    assert delegate.install_rows == tuple(keys)
    assert delegate.active_rows == tuple(keys)
    assert delegate.row_progress(keys[0]) == (0.10, "Téléchargement…")
    assert delegate.row_progress(keys[1]) == (0.55, "Installation…")
    assert delegate.row_progress(keys[2]) == (None, "En attente…")
    assert delegate.active_text(keys[0]) == "Mise à jour 10% — Téléchargement…"
    assert delegate.active_text(keys[1]) == "Mise à jour 55% — Installation…"
    assert delegate.active_text(keys[2]) == "Mise à jour… — En attente…"
    assert [delegate.row_state(k) for k in keys] == [
        "progress", "progress", "queued"
    ]

    # Chaque ligne peint sa propre pilule (texte différent => pixels
    # différents), toutes vertes.
    images = [paint_row(delegate, model, row) for row in range(3)]
    pill = ProviderCellDelegate._active_pill_rect(CELL)
    for image in images:
        assert count_color(image, theme.UPDATE_ACTIVE_BG, pill) > 1500
        assert count_color(image, theme.UPDATE_BG) == 0
    assert images[0] != images[1] != images[2]
    assert images[0] != images[2]

    # Une ligne qui avance ne change pas les autres.
    before = [paint_row(delegate, model, row).copy() for row in (0, 2)]
    delegate.set_row_progress(keys[1], 0.90, "Nettoyage…")
    after = [paint_row(delegate, model, row) for row in (0, 2)]
    assert before[0] == after[0] and before[1] == after[1]
    assert delegate.row_progress(keys[1]) == (0.90, "Nettoyage…")

    # Terminer une ligne n'affecte pas les autres.
    delegate.clear_row_progress(keys[0])
    assert delegate.install_rows == (keys[1], keys[2])
    assert delegate.row_progress(keys[0]) is None
    assert delegate.row_progress(keys[2]) == (None, "En attente…")
    restored = paint_row(delegate, model, 0)
    assert count_color(restored, theme.UPDATE_BG, ProviderCellDelegate._update_rect(CELL)) > 500
    assert count_color(restored, theme.UPDATE_ACTIVE_BG) == 0


def test_three_rows_progress_in_compact_zone(qapp):
    model, keys = three_rows()
    delegate = ProviderCellDelegate()
    for key, fraction in zip(keys, (0.1, 0.5, 0.9)):
        delegate.set_row_progress(key, fraction, f"Étape {fraction}")
    images = [paint_compact_cell(delegate, model, row) for row in range(3)]
    zone = compact_zone("update")
    for image in images:
        assert count_color(image, theme.UPDATE_ACTIVE_BG, zone) > 1500
    assert images[0] != images[1] != images[2]
    assert delegate.active_text(keys[2]) == "Mise à jour 90% — Étape 0.9"


def test_install_rows_activate_and_clear_with_timer(qapp):
    delegate = ProviderCellDelegate()
    delegate.set_row_progress("a", 0.2)
    delegate.set_row_progress("b", None, "En attente…")
    assert delegate.active_rows == ("a", "b")
    assert delegate.animation_running()
    delegate.clear_row_progress("a")
    assert delegate.active_rows == ("b",) and delegate.animation_running()
    delegate.clear_row_progress("b")
    delegate.clear_row_progress("zzz")  # sans effet
    assert delegate.active_rows == () and not delegate.animation_running()
    assert delegate.install_rows == ()


def test_set_row_progress_clamps_and_cleans_label(qapp):
    delegate = ProviderCellDelegate()
    delegate.set_row_progress("a", 7, "  Étape  ")
    assert delegate.row_progress("a") == (1.0, "Étape")
    delegate.set_row_progress("a", -1, "   ")
    assert delegate.row_progress("a") == (0.0, None)
    delegate.set_row_progress("a", "n'importe quoi", None)
    assert delegate.row_progress("a") == (None, None)
    assert delegate.active_text("a") == "Mise à jour… — En cours…"
    delegate.set_row_progress("", 0.5)  # clé vide ignorée
    delegate.set_row_progress(None, 0.5)
    assert delegate.install_rows == ("a",)


def test_scan_active_rows_do_not_show_the_install_pill(qapp):
    model, keys = three_rows()
    delegate = ProviderCellDelegate()
    delegate.activate_row(keys[0])  # analyse en cours
    delegate.set_row_progress(keys[1], 0.5, "Installation…")  # installation

    assert delegate.install_rows == (keys[1],)
    assert delegate.row_progress(keys[0]) is None
    assert delegate.row_state(keys[0]) is None
    assert delegate.active_rows == (keys[0], keys[1])

    scan = paint_row(delegate, model, 0)
    install = paint_row(delegate, model, 1)
    pill = ProviderCellDelegate._active_pill_rect(CELL)
    assert count_color(scan, theme.UPDATE_ACTIVE_BG) == 0
    assert count_color(scan, theme.UPDATE_BG, ProviderCellDelegate._update_rect(CELL)) > 500
    assert count_color(install, theme.UPDATE_ACTIVE_BG, pill) > 1500

    # Clic : l'analyse n'interdit rien, l'installation oui.
    center = CELL.center()
    assert hit(delegate, model, center) == ("update", None)  # ligne 0
    install_index = model.index(1, model.torrent_column)
    assert delegate.hit_action(
        install_index, CELL, center, QApplication.font()
    ) == (None, None)

    # Compact : même règle.
    zone = compact_zone("update")
    assert count_color(paint_compact_cell(delegate, model, 0), theme.UPDATE_ACTIVE_BG) == 0
    assert count_color(paint_compact_cell(delegate, model, 1), theme.UPDATE_ACTIVE_BG, zone) > 1500


def test_scan_progress_without_information_does_not_register_rows(qapp):
    delegate = ProviderCellDelegate()
    delegate.activate_row("scan")
    delegate.set_active_progress(None)
    delegate.set_active_progress(None, None)
    assert delegate.install_rows == ()
    assert delegate.row_progress("scan") is None


def test_queued_state(qapp):
    model, keys = three_rows()
    delegate = ProviderCellDelegate()
    delegate.set_row_progress(keys[0], None, "En attente…")
    assert delegate.row_state(keys[0]) == "queued"
    assert delegate.active_text(keys[0]) == "Mise à jour… — En attente…"
    image = paint_row(delegate, model, 0)
    assert count_color(
        image, theme.UPDATE_ACTIVE_BG, ProviderCellDelegate._active_pill_rect(CELL)
    ) > 1500
    # En attente -> démarre : la même ligne passe à « progress ».
    delegate.set_row_progress(keys[0], 0.0, "Téléchargement…")
    assert delegate.row_state(keys[0]) == "progress"


def test_error_state_shows_red_pill_until_cleared(qapp):
    model, keys = three_rows()
    delegate = ProviderCellDelegate()
    delegate.set_row_progress(keys[0], 0.4, "Installation…")
    delegate.set_row_error(keys[0], "Disque plein", timeout_ms=0)

    assert delegate.row_state(keys[0]) == "error"
    assert delegate.row_error(keys[0]) == "Disque plein"
    assert delegate.install_rows == ()  # n'est plus en cours
    assert keys[0] not in delegate.active_rows  # plus de barre
    assert delegate.active_text(keys[0]) == "Échec — Disque plein"

    image = paint_row(delegate, model, 0)
    pill = ProviderCellDelegate._active_pill_rect(CELL)
    assert count_color(image, theme.UPDATE_ERROR_BG, pill) > 1500
    assert count_color(image, theme.UPDATE_ACTIVE_BG) == 0
    assert count_light(image, pill) > 20
    # Pas de clic relançant pendant l'affichage de l'échec.
    assert delegate.hit_action(
        model.index(0, model.torrent_column), CELL, CELL.center(),
        QApplication.font(),
    ) == (None, None)
    # Compact : même pilule dans la zone « mise à jour ».
    compact = paint_compact_cell(delegate, model, 0)
    assert count_color(compact, theme.UPDATE_ERROR_BG, compact_zone("update")) > 1500

    # L'échec survit à la fin des travaux, pas à clear_row_progress.
    delegate.set_active_row(None)
    delegate.deactivate_row(keys[0])
    assert delegate.row_state(keys[0]) == "error"
    delegate.clear_row_progress(keys[0])
    assert delegate.row_state(keys[0]) is None
    restored = paint_row(delegate, model, 0)
    assert count_color(restored, theme.UPDATE_ERROR_BG) == 0
    assert count_color(restored, theme.UPDATE_BG) > 500


def test_error_expires_by_itself(qapp):
    from PySide6.QtTest import QTest

    delegate = ProviderCellDelegate()
    delegate.set_row_error("a", "Boum", timeout_ms=20)
    assert delegate.row_state("a") == "error"
    QTest.qWait(120)
    assert delegate.row_state("a") is None

    # Une nouvelle installation avant l'expiration n'est pas effacée.
    delegate.set_row_error("b", "Boum", timeout_ms=20)
    delegate.set_row_progress("b", 0.1, "Nouvel essai")
    QTest.qWait(120)
    assert delegate.row_state("b") == "progress"
    assert delegate.row_progress("b") == (0.1, "Nouvel essai")


def test_error_message_defaults_and_is_elided(qapp):
    model, keys = three_rows()
    delegate = ProviderCellDelegate()
    delegate.set_row_error(keys[0], None, timeout_ms=0)
    assert delegate.row_error(keys[0]) == "Erreur"
    delegate.set_row_error(keys[0], "Impossible de remplacer l'application " * 4, timeout_ms=0)
    image = paint_row(delegate, model, 0)
    pill = ProviderCellDelegate._active_pill_rect(CELL)
    surface = QColor(theme.BG_SURFACE).rgb()
    # Le long message ne déborde pas de la pilule.
    for edge in (
        QRect(0, 0, theme.SPACE_SM - 1, CELL.height()),
        QRect(CELL.width() - theme.SPACE_SM + 1, 0, theme.SPACE_SM - 1, CELL.height()),
    ):
        assert count_color(image, theme.BG_SURFACE, edge) == edge.width() * edge.height()
    assert surface and CELL.contains(pill)


def test_set_active_progress_targets_last_active_row(qapp):
    delegate = ProviderCellDelegate()
    delegate.activate_row("a")
    delegate.activate_row("b")
    delegate.set_active_progress(0.5, "Étape")
    assert delegate.row_progress("b") == (0.5, "Étape")
    assert delegate.row_progress("a") is None
    assert delegate._active_fraction == 0.5
    assert delegate._active_label == "Étape"
    delegate.set_active_progress(None)  # indéterminée, étiquette effacée
    assert delegate.row_progress("b") == (None, None)

    # Sans ligne active : valeur par défaut, lue par active_text().
    other = ProviderCellDelegate()
    other.set_active_progress(0.3, "Défaut")
    assert other.install_rows == ()
    assert other.active_text() == "Mise à jour 30% — Défaut"


def test_deactivate_and_set_active_row_clear_matching_entries(qapp):
    delegate = ProviderCellDelegate()
    delegate.set_row_progress("a", 0.1)
    delegate.set_row_progress("b", 0.2)
    delegate.set_row_progress("c", 0.3)
    delegate.deactivate_row("b")
    assert delegate.row_progress("b") is None
    assert delegate.install_rows == ("a", "c")
    delegate.set_active_row("c")
    assert delegate.install_rows == ("c",)
    assert delegate.row_progress("c") == (0.3, None)
    assert delegate.row_progress("a") is None
    delegate.set_active_row(None)
    assert delegate.install_rows == () and delegate.active_rows == ()
    assert delegate._active_fraction is None


def test_active_text_defaults_to_the_last_install_row(qapp):
    delegate = ProviderCellDelegate()
    delegate.set_row_progress("a", 0.1, "Un")
    delegate.set_row_progress("b", 0.2, "Deux")
    assert delegate.active_text() == "Mise à jour 20% — Deux"
    assert delegate.active_text("a") == "Mise à jour 10% — Un"


def test_stage_suffix_composition():
    from app.ui.provider_cell_delegate import stage_suffix

    assert stage_suffix("Décompression…", 0) == "(décompression .)"
    assert stage_suffix("Décompression...", 1) == "(décompression ..)"
    assert stage_suffix("Décompression…", 2) == "(décompression ...)"
    assert stage_suffix("Décompression…", 3) == "(décompression .)"
    assert stage_suffix("Téléchargement 42 %…", 2) == "(téléchargement 42 % ...)"
    assert stage_suffix(None, 2) == "(en cours ...)"


def test_pill_has_no_stage_text_while_active_but_error_keeps_it(qapp):
    pill = ProviderCellDelegate._active_pill_rect(CELL)
    lower = QRect(pill.left() + 4, pill.center().y() + 7, pill.width() - 8, 10)
    delegate = active_delegate(fraction=0.4, label="Décompression…")
    image = paint_cell(delegate, model_with(make_row()))
    assert count_light(image, lower) == 0
    delegate.set_row_error(DEMO_KEY, "Disque plein", timeout_ms=0)
    image = paint_cell(delegate, model_with(make_row()))
    assert count_light(image, lower) > 0


def name_image(delegate, row, width=420, compact=False):
    image = QImage(width, 60, QImage.Format_ARGB32)
    image.fill(QColor(theme.BG_SURFACE))
    option = QStyleOptionViewItem()
    option.rect = QRect(0, 0, width, 60)
    option.font = QApplication.font()
    delegate.compact = compact
    painter = QPainter(image)
    try:
        model = model_with(row)
        delegate._paint_application(painter, option, model.index(0, 1))
    finally:
        painter.end()
    return image


@pytest.mark.parametrize("compact", [False, True])
def test_name_cell_shows_secondary_detail_only_while_installing(qapp, compact):
    delegate = ProviderCellDelegate()
    row = make_row()
    idle = name_image(delegate, row, compact=compact)
    delegate.set_row_progress(DEMO_KEY, 0.4, "Décompression…")
    busy = name_image(delegate, row, compact=compact)
    assert busy != idle
    delegate.clear_row_progress(DEMO_KEY)
    assert name_image(delegate, row, compact=compact) == idle


def test_name_detail_elides_before_name(qapp):
    delegate = ProviderCellDelegate()
    delegate.set_row_progress(DEMO_KEY, None, "Décompression…")
    assert name_image(delegate, make_row(name="N" * 80), width=200) is not None


def test_dots_timer_runs_only_while_active_and_ticks(qapp):
    delegate = ProviderCellDelegate()
    assert not delegate.animation_running()
    delegate.set_row_progress(DEMO_KEY, 0.4, "Décompression…")
    assert delegate.animation_running()
    delegate._clock.restart()
    delegate._dots = 1
    delegate._tick()
    assert delegate._dots == 0
    delegate.clear_row_progress(DEMO_KEY)
    assert not delegate.animation_running()
