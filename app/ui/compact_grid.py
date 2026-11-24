"""Géométrie de la grille de la vue compacte et son en-tête.

`compact_grid` est la source unique des colonnes : le délégué (peinture et
clics) et l'en-tête s'y réfèrent pour rester alignés.
"""

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPen
from PySide6.QtWidgets import QHeaderView

from app.ui import theme

HIDE_TEXT = "Ignorer les mises à jour"
TORRENT_TAG = "Torrent"
HEADER_LABELS = (
    ("name", "Application"),
    ("installed", "Installée"),
    ("available", "Disponible"),
    ("source", "Source"),
)


def small_font(base: QFont) -> QFont:
    font = QFont(base)
    font.setPixelSize(theme.FONT_SECONDARY_PX)
    return font


def title_font(base: QFont) -> QFont:
    font = QFont(base)
    font.setPixelSize(theme.FONT_TITLE_PX)
    font.setWeight(QFont.Weight.DemiBold)
    return font


def compact_grid(rect: QRect, font: QFont) -> dict:
    """Rects des colonnes d'une ligne compacte, de gauche à droite.

    Clés : icon, name, installed, available, source, hide. Fonction pure :
    ne dépend que du rectangle de la cellule et de la police.
    """
    gap = theme.SPACE_MD
    cell = theme.BADGE_HEIGHT
    center = rect.top() + rect.height() // 2
    top = center - cell // 2

    hide_full = (
        QFontMetrics(small_font(font)).horizontalAdvance(HIDE_TEXT)
        + 2 * theme.SPACE_SM
    )
    # Largeurs souhaitées puis minimales : installée, disponible, source, hide.
    wanted = [
        theme.COMPACT_COL_INSTALLED,
        theme.COMPACT_COL_AVAILABLE,
        theme.COMPACT_COL_SOURCE,
        hide_full,
    ]
    floors = [
        theme.COMPACT_MIN_INSTALLED,
        theme.COMPACT_MIN_AVAILABLE,
        theme.COMPACT_MIN_SOURCE,
        min(hide_full, theme.COMPACT_MIN_HIDE),
    ]
    # 7 gouttières : bord, icône, nom, 3 intervalles de colonnes, bord droit.
    budget = (
        rect.width() - 7 * gap - theme.APP_ICON_SIZE - theme.COMPACT_NAME_MIN
    )
    deficit = sum(wanted) - budget
    if deficit > 0:
        slack = [w - f for w, f in zip(wanted, floors)]
        total_slack = sum(slack)
        if deficit >= total_slack:
            widths = list(floors)
        else:
            # Réduction proportionnelle à la marge de chaque colonne.
            widths = [
                max(f, w - -(-deficit * s // total_slack))
                for w, f, s in zip(wanted, floors, slack)
            ]
    else:
        widths = wanted
    w_installed, w_available, w_source, w_hide = widths

    edge = rect.right() + 1 - gap
    hide = QRect(edge - w_hide, top, w_hide, cell)
    source = QRect(hide.left() - gap - w_source, top, w_source, cell)
    available = QRect(source.left() - gap - w_available, top, w_available, cell)
    installed = QRect(available.left() - gap - w_installed, top, w_installed, cell)
    icon = QRect(
        rect.left() + gap,
        center - theme.APP_ICON_SIZE // 2,
        theme.APP_ICON_SIZE,
        theme.APP_ICON_SIZE,
    )
    name_left = icon.right() + 1 + gap
    name = QRect(
        name_left, top, max(0, installed.left() - gap - name_left), cell
    )
    return {
        "icon": icon,
        "name": name,
        "installed": installed,
        "available": available,
        "source": source,
        "hide": hide,
    }


def compact_source_layout(source: QRect, font: QFont, best: dict | None):
    """Pastille de la source retenue, marqueur torrent et « +N ».

    Retourne `pill`, `tag` et `more` (ces deux derniers peuvent être None
    s'ils ne s'appliquent pas ou ne tiennent pas dans la colonne).
    """
    layout = {"pill": None, "tag": None, "more": None, "more_text": ""}
    if not best:
        return layout

    metrics = QFontMetrics(small_font(font))
    height = theme.BADGE_HEIGHT
    top = source.center().y() - height // 2
    limit = source.right() + 1

    width = min(
        metrics.horizontalAdvance(str(best["label"])) + 2 * theme.SPACE_MD,
        source.width(),
    )
    pill = QRect(source.left(), top, width, height)
    layout["pill"] = pill
    x = pill.right() + 1 + theme.SPACE_SM

    if best.get("is_torrent"):
        tag_width = (
            metrics.horizontalAdvance(TORRENT_TAG) + 2 * theme.SPACE_SM
        )
        if x + tag_width <= limit:
            layout["tag"] = QRect(x, top, tag_width, height)
            x += tag_width + theme.SPACE_SM

    others = best.get("others") or []
    if others:
        text = f"+{len(others)}"
        more_width = metrics.horizontalAdvance(text) + 2 * theme.SPACE_SM
        if x + more_width <= limit:
            layout["more"] = QRect(x, top, more_width, height)
            layout["more_text"] = text
    return layout


def others_tooltip(best: dict) -> str:
    """Infobulle listant les autres sources proposant une mise à jour."""
    lines = ["Aussi disponible sur :"]
    for other in best.get("others") or []:
        torrent = " (torrent)" if other.get("is_torrent") else ""
        lines.append(f"{other['label']} {other['version']}{torrent}")
    return "\n".join(lines)


class CompactGridHeader(QHeaderView):
    """En-tête horizontal ; en vue compacte, libellés alignés sur la grille."""

    def __init__(self, orientation, parent=None):
        super().__init__(orientation, parent)
        self.compact = False

    def paintSection(self, painter, rect, logicalIndex):
        if not self.compact or logicalIndex != 1:
            super().paintSection(painter, rect, logicalIndex)
            return

        table_font = self.parent().font() if self.parent() else self.font()
        grid = compact_grid(rect, table_font)
        painter.save()
        painter.setClipRect(rect)
        painter.fillRect(rect, QColor(theme.BG_SURFACE))
        painter.setPen(QPen(QColor(theme.BORDER), 1))
        painter.drawLine(rect.left(), rect.bottom(), rect.right(), rect.bottom())

        font = QFont(self.font())
        font.setPixelSize(theme.FONT_HEADER_PX)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor(theme.TEXT_SECONDARY))
        for key, text in HEADER_LABELS:
            zone = grid[key]
            painter.drawText(
                QRect(zone.left(), rect.top(), zone.width(), rect.height()),
                Qt.AlignLeft | Qt.AlignVCenter,
                text,
            )
        painter.restore()
