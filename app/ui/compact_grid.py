"""Géométrie de la grille de la vue compacte et son en-tête.

`compact_grid` est la source unique des colonnes : le délégué (peinture et
clics) et l'en-tête s'y réfèrent pour rester alignés.
"""

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QPen
from PySide6.QtWidgets import QHeaderView

from app.ui import theme
from app.ui.i18n import t
from app.ui.table_model import format_version

TORRENT_TAG = "Torrent"
HEADER_LABELS = (
    ("name", "Application"),
    ("installed", "Installée"),
    ("source", "Source disponible"),
    ("update", "Action"),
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


def compact_grid(rect: QRect, font: QFont | None = None) -> dict:
    """Rects des zones d'une ligne compacte, de gauche à droite.

    Zones ordonnées : icon, name, installed, source, update. `source` est le
    bouton scindé complet ; `source_main` (zone cliquable ouvrant la page) et
    `source_arrow` (chevron ouvrant le menu) le partagent sans recouvrement.
    `update` est la zone du bouton « Mettre à jour » / de la pilule de
    progression (toujours réservée, même sans bouton, pour garder les
    colonnes alignées). Fonction pure : ne dépend que du rectangle de la
    cellule (`font` est conservé pour compatibilité d'appel).

    Le nom rétrécit en premier, puis les colonnes jusqu'à leur minimum ;
    en dessous, elles sont réduites proportionnellement pour rester dans la
    cellule (le nom disparaît).
    """
    gap = theme.SPACE_MD
    cell = theme.BADGE_HEIGHT
    center = rect.top() + rect.height() // 2
    top = center - cell // 2

    # Largeurs souhaitées puis minimales : installée, source, mise à jour.
    wanted = [
        theme.COMPACT_COL_INSTALLED,
        theme.COMPACT_COL_SOURCE,
        theme.COMPACT_COL_UPDATE,
    ]
    floors = [
        theme.COMPACT_MIN_INSTALLED,
        theme.COMPACT_MIN_SOURCE,
        theme.COMPACT_MIN_UPDATE,
    ]
    # 6 gouttières : bord, icône, nom, 2 intervalles de colonnes, bord droit.
    columns_area = max(0, rect.width() - 6 * gap - theme.APP_ICON_SIZE)
    budget = columns_area - theme.COMPACT_NAME_MIN
    deficit = sum(wanted) - budget
    if deficit <= 0:
        widths = wanted
    elif budget >= sum(floors):
        # Réduction proportionnelle à la marge de chaque colonne.
        slack = [w - f for w, f in zip(wanted, floors)]
        total_slack = sum(slack)
        widths = [
            max(f, w - -(-deficit * s // total_slack))
            for w, f, s in zip(wanted, floors, slack)
        ]
    else:
        widths = [f * columns_area // sum(floors) for f in floors]
        widths[1] += columns_area - sum(widths)  # reste d'arrondi : source
    w_installed, w_source, w_update = widths

    edge = rect.right() + 1 - gap
    zone_height = min(theme.COMPACT_UPDATE_ZONE_HEIGHT, rect.height())
    update = QRect(
        edge - w_update, center - zone_height // 2, w_update, zone_height
    )
    source = QRect(update.left() - gap - w_source, top, w_source, cell)
    installed = QRect(source.left() - gap - w_installed, top, w_installed, cell)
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

    arrow_width = min(theme.COMPACT_SOURCE_ARROW_WIDTH, w_source // 2)
    source_main = QRect(source.left(), top, w_source - arrow_width, cell)
    source_arrow = QRect(source_main.right() + 1, top, arrow_width, cell)
    return {
        "icon": icon,
        "name": name,
        "installed": installed,
        "source": source,
        "update": update,
        "source_main": source_main,
        "source_arrow": source_arrow,
    }


def source_tooltip(best: dict) -> str:
    """Infobulle du bouton source : site, version, torrent et autres sources."""
    lines = [f"{best['label']} · {format_version(best['version'])}"]
    if best.get("is_torrent"):
        lines.append(t("Source {tag}", tag=TORRENT_TAG))
    lines.append(
        t("Cliquer pour ouvrir la page")
        if best.get("url")
        else t("Pas de page de téléchargement connue")
    )
    if best.get("others"):
        lines.append("")
        lines.append(others_tooltip(best))
    return "\n".join(lines)


def others_tooltip(best: dict) -> str:
    """Infobulle listant les autres sources proposant une mise à jour."""
    lines = [t("Aussi disponible sur :")]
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
                t(text),
            )
        painter.restore()
