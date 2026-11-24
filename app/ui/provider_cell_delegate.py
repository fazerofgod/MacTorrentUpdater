"""Rendu des applications, pastilles d'état par source et téléchargements."""

from PySide6.QtCore import QEvent, QRect, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolTip,
)

from app.core.version_utils import evaluate_version_state
from app.ui import theme
from app.ui.compact_grid import (
    TORRENT_TAG,
    compact_grid,
    compact_source_layout,
    others_tooltip,
    small_font,
    title_font,
)
from app.ui.icons import initial_pixmap, rounded_pixmap
from app.ui.table_model import active_view


def version_presentation(row):
    """Produit le sous-titre à partir de l'état commun."""
    installed = str(row.get("version") or "Version inconnue")
    state = evaluate_version_state(row)
    status = state["status"]

    if status == "current":
        return f"{installed} · À jour ✓", theme.STATE_STYLES["current"]["fg"]

    if status == "available":
        official = state["official"]
        latest = official.get("latest_version")
        if not latest:
            latest = f"build {official.get('latest_build') or '?'}"
        return f"{installed}  →  {latest}", theme.ACCENT

    if status == "conflict":
        return f"{installed} · sources contradictoires", theme.WARNING
    if status == "unconfirmed":
        return f"{installed} · mise à jour à confirmer", theme.WARNING
    if status == "stale":
        return f"{installed} · à revérifier", theme.TEXT_SECONDARY

    return installed, theme.TEXT_SECONDARY


def provider_badge_text(data: dict) -> str:
    """Texte de la pastille d'une cellule provider selon son état."""
    state = data.get("state")
    version = data.get("version")
    if state == "available":
        return f"{theme.STATE_STYLES['available']['icon']} {version}"
    if state == "current":
        return f"{version} {theme.STATE_STYLES['current']['icon']}"
    if state == "not_found":
        return "Introuvable"
    if state == "error":
        return "Erreur"
    return "—"


_small_font = small_font
_title_font = title_font


class ProviderCellDelegate(QStyledItemDelegate):
    torrent_clicked = Signal(object)
    application_clicked = Signal(object)
    hide_requested = Signal(object)
    link_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pressed = None
        self.compact = False
        # Option « Lancer l'application au clic sur son nom » (défaut : non).
        self.launch_on_title = False
        self._hover_row = -1
        self._icon_cache: dict = {}

    # ---- données -------------------------------------------------------

    @staticmethod
    def _source_row(index):
        model = index.model()
        if hasattr(model, "mapToSource"):
            index = model.mapToSource(index)
            model = model.sourceModel()
        if hasattr(model, "rows") and 0 <= index.row() < len(model.rows):
            return model.rows[index.row()]
        return {}

    @staticmethod
    def _source_model(index):
        model = index.model()
        return model.sourceModel() if hasattr(model, "sourceModel") else model

    def _icon_for(self, index, row):
        """Icône arrondie de l'application, ou pastille à initiale."""
        size = theme.APP_ICON_SIZE
        radius = theme.RADIUS_MD
        provider = getattr(self._source_model(index), "icon_pixmap", None)
        source = provider(row) if callable(provider) else None
        if isinstance(source, QPixmap) and not source.isNull():
            key = ("icon", source.cacheKey())
            builder = lambda: rounded_pixmap(source, size, radius)
        else:
            letter = self._title_text(row).strip()[:1].upper()
            key = ("initial", letter)
            builder = lambda: initial_pixmap(letter, size, radius)
        if key not in self._icon_cache:
            if len(self._icon_cache) > 512:
                self._icon_cache.clear()
            self._icon_cache[key] = builder()
        return self._icon_cache[key]

    @staticmethod
    def icon_rect(rect, compact=False):
        """Zone de l'icône, à gauche du nom (alignée sur le titre)."""
        size = theme.APP_ICON_SIZE
        top = (
            rect.top() + theme.SPACE_MD
            if compact
            else rect.center().y() - size // 2
        )
        return QRect(rect.left() + theme.SPACE_MD, top, size, size)

    @staticmethod
    def text_left(rect):
        """Abscisse du texte, décalée de la largeur de l'icône."""
        return (
            rect.left()
            + theme.SPACE_MD
            + theme.APP_ICON_SIZE
            + theme.SPACE_MD
        )

    # ---- géométrie (partagée par paint, editorEvent et le curseur) ------

    @staticmethod
    def _hide_rect(rect):
        return QRect(rect.right() - 178, rect.center().y() - 14, 170, 28)

    @staticmethod
    def _download_rect(rect):
        return QRect(rect.center().x() - 22, rect.center().y() - 17, 44, 34)

    @staticmethod
    def _badge_rect(rect):
        """Même géométrie de pastille pour tous les états."""
        width = min(
            max(0, rect.width() - 2 * theme.SPACE_SM), 124
        )
        return QRect(
            rect.center().x() - width // 2,
            rect.center().y() - theme.BADGE_HEIGHT // 2,
            width,
            theme.BADGE_HEIGHT,
        )

    @classmethod
    def standard_layout(cls, rect):
        """Rects de la cellule Application en vue standard."""
        left = cls.text_left(rect)
        hide = cls._hide_rect(rect)
        width = max(0, hide.left() - left - theme.SPACE_LG)
        center = rect.center().y()
        return {
            "icon": cls.icon_rect(rect),
            "title": QRect(left, center - 23, width, 22),
            "subtitle": QRect(left, center + 2, width, 20),
            "hide": hide,
        }

    def _title_action(self):
        return ("application", None) if self.launch_on_title else (None, None)

    def hit_action(self, index, rect, pos, font):
        """Action déclenchée à `pos` : (nom, charge utile) ou (None, None).

        Aucune zone par défaut : seules les zones explicites agissent.
        """
        data = index.data(Qt.UserRole)
        kind = data.get("kind") if isinstance(data, dict) else None

        if index.column() == 1:
            row = self._source_row(index)
            if self.compact:
                grid = compact_grid(rect, font)
                best = row.get("best_update")
                if grid["hide"].contains(pos):
                    return "hide", None
                if best and best.get("url"):
                    source = compact_source_layout(
                        grid["source"], font, best
                    )
                    if grid["available"].contains(pos) or (
                        source["pill"] and source["pill"].contains(pos)
                    ):
                        return "link", best["url"]
                if grid["icon"].contains(pos) or grid["name"].contains(pos):
                    return self._title_action()
                return None, None

            layout = self.standard_layout(rect)
            if layout["hide"].contains(pos):
                return "hide", None
            if row.get("official_url") and layout["subtitle"].contains(pos):
                return "link", row["official_url"]
            if layout["icon"].contains(pos) or layout["title"].contains(pos):
                return self._title_action()
            return None, None

        if kind == "provider_cell":
            url = data.get("update_url")
            if (
                url
                and data.get("state") in {"available", "current"}
                and self._badge_rect(rect).contains(pos)
            ):
                return "link", url
        elif kind == "torrent_downloads" and data.get("links"):
            if self._download_rect(rect).contains(pos):
                return "torrent", None

        return None, None

    # ---- peinture ------------------------------------------------------

    def _background(self, painter, option, index):
        """Fond plat : sélection et survol discrets, sans style natif."""
        if option.state & QStyle.StateFlag.State_Selected:
            color = theme.BG_SELECTION
        elif index.row() == self._hover_row:
            color = theme.BG_HOVER
        else:
            color = theme.BG_SURFACE
        painter.fillRect(option.rect, QColor(color))

    @staticmethod
    def _separator(painter, option):
        """Bordure fine sous chaque cellule (séparation des lignes)."""
        painter.save()
        painter.setPen(QPen(QColor(theme.SEPARATOR), 1))
        painter.drawLine(
            option.rect.left(),
            option.rect.bottom(),
            option.rect.right(),
            option.rect.bottom(),
        )
        painter.restore()

    def paint(self, painter, option, index):
        data = index.data(Qt.UserRole)
        kind = data.get("kind") if isinstance(data, dict) else None

        if index.column() == 1:
            self._paint_application(painter, option, index)
        elif kind == "provider_cell":
            self._paint_provider(painter, option, index, data)
        elif kind == "torrent_downloads":
            self._paint_download(painter, option, index, data)
        else:
            super().paint(painter, option, index)

        self._separator(painter, option)

    @staticmethod
    def _title_text(row):
        return str(row.get("display_name") or row.get("name") or "")

    def _paint_application(self, painter, option, index):
        self._background(painter, option, index)
        row = self._source_row(index)
        painter.save()
        painter.setClipRect(option.rect)

        if self.compact:
            self._paint_compact(painter, option, index, row)
        else:
            self._paint_standard(painter, option, index, row)
        painter.restore()

    def _paint_hide_zone(self, painter, option, hide_rect):
        font = _small_font(option.font)
        painter.setFont(font)
        painter.setPen(QColor(theme.TEXT_MUTED))
        text = QFontMetrics(font).elidedText(
            "Ignorer les mises à jour", Qt.ElideRight, hide_rect.width()
        )
        painter.drawText(hide_rect, Qt.AlignCenter, text)

    def _paint_standard(self, painter, option, index, row):
        layout = self.standard_layout(option.rect)
        painter.drawPixmap(layout["icon"], self._icon_for(index, row))

        font = _title_font(option.font)
        painter.setFont(font)
        painter.setPen(QColor(theme.TEXT_PRIMARY))
        title = layout["title"]
        painter.drawText(
            title,
            Qt.AlignLeft | Qt.AlignVCenter,
            QFontMetrics(font).elidedText(
                self._title_text(row), Qt.ElideRight, title.width()
            ),
        )

        subtitle, color = version_presentation(active_view(row))
        small = _small_font(option.font)
        painter.setFont(small)
        painter.setPen(QColor(color))
        zone = layout["subtitle"]
        painter.drawText(
            zone,
            Qt.AlignLeft | Qt.AlignVCenter,
            QFontMetrics(small).elidedText(
                subtitle, Qt.ElideRight, zone.width()
            ),
        )

        self._paint_hide_zone(painter, option, layout["hide"])

    def _paint_compact(self, painter, option, index, row):
        grid = compact_grid(option.rect, option.font)
        best = row.get("best_update")
        painter.setRenderHint(QPainter.Antialiasing)
        painter.drawPixmap(grid["icon"], self._icon_for(index, row))

        title = _title_font(option.font)
        painter.setFont(title)
        painter.setPen(QColor(theme.TEXT_PRIMARY))
        painter.drawText(
            grid["name"],
            Qt.AlignLeft | Qt.AlignVCenter,
            QFontMetrics(title).elidedText(
                self._title_text(row), Qt.ElideRight, grid["name"].width()
            ),
        )

        small = _small_font(option.font)
        metrics = QFontMetrics(small)
        painter.setFont(small)

        installed = str(row.get("version") or "inconnue")
        painter.setPen(QColor(theme.TEXT_SECONDARY))
        painter.drawText(
            grid["installed"],
            Qt.AlignLeft | Qt.AlignVCenter,
            metrics.elidedText(
                installed, Qt.ElideRight, grid["installed"].width()
            ),
        )

        if best:
            self._paint_best(painter, grid, best, small)

        self._paint_hide_zone(painter, option, grid["hide"])

    def _paint_best(self, painter, grid, best, small):
        """Version disponible et source retenue (pastille, torrent, +N)."""
        clickable = bool(best.get("url"))
        zone = grid["available"]

        font = QFont(small)
        font.setWeight(QFont.Weight.DemiBold)
        font.setUnderline(clickable)
        painter.setFont(font)
        painter.setPen(QColor(theme.ACCENT))
        painter.drawText(
            zone,
            Qt.AlignLeft | Qt.AlignVCenter,
            QFontMetrics(font).elidedText(
                str(best["version"]), Qt.ElideRight, zone.width()
            ),
        )

        source = compact_source_layout(grid["source"], small, best)
        # Pastille cliquable (accent) seulement si la page a une URL.
        self._paint_badge(
            painter,
            source["pill"],
            small,
            "available" if clickable else "pending",
            str(best["label"]),
        )
        if source["tag"] is not None:
            self._paint_badge(
                painter, source["tag"], small, "pending", TORRENT_TAG
            )
        if source["more"] is not None:
            painter.setFont(small)
            painter.setPen(QColor(theme.TEXT_SECONDARY))
            painter.drawText(
                source["more"], Qt.AlignCenter, source["more_text"]
            )
        painter.setFont(small)

    @staticmethod
    def _paint_badge(painter, rect, font, state, text):
        style = theme.STATE_STYLES[state]
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(style["bg"]))
        painter.drawRoundedRect(rect, theme.RADIUS_SM, theme.RADIUS_SM)
        painter.setPen(QColor(style["fg"]))
        painter.setFont(font)
        painter.drawText(
            rect,
            Qt.AlignCenter,
            QFontMetrics(font).elidedText(
                text, Qt.ElideRight, max(0, rect.width() - 2 * theme.SPACE_SM)
            ),
        )
        painter.restore()

    def _paint_provider(self, painter, option, index, data):
        self._background(painter, option, index)
        painter.save()
        painter.setClipRect(option.rect)
        state = data.get("state") or "pending"
        if state not in theme.STATE_STYLES:
            state = "pending"
        self._paint_badge(
            painter,
            self._badge_rect(option.rect),
            _small_font(option.font),
            state,
            provider_badge_text(data),
        )
        painter.restore()

    def _paint_download(self, painter, option, index, data):
        self._background(painter, option, index)
        painter.save()

        if not data.get("links"):
            painter.setPen(QColor(theme.TEXT_MUTED))
            painter.drawText(option.rect, Qt.AlignCenter, "n/a")
            painter.restore()
            return

        rect = self._download_rect(option.rect)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(theme.DOWNLOAD_BG))
        painter.drawRoundedRect(rect, theme.RADIUS_MD, theme.RADIUS_MD)

        painter.setPen(QPen(QColor(theme.DOWNLOAD_FG), 1.8))
        x = rect.center().x()
        y = rect.center().y()
        painter.drawLine(x, y - 8, x, y + 3)
        painter.drawLine(x - 4, y - 1, x, y + 3)
        painter.drawLine(x + 4, y - 1, x, y + 3)
        painter.drawLine(x - 7, y + 6, x + 7, y + 6)
        painter.drawLine(x - 7, y + 3, x - 7, y + 6)
        painter.drawLine(x + 7, y + 3, x + 7, y + 6)
        painter.restore()

    # ---- interactions --------------------------------------------------

    def eventFilter(self, obj, event):
        """Curseur main uniquement au-dessus d'une zone cliquable.

        À installer sur le viewport de la vue (parent du délégué).
        """
        table = self.parent()
        if event.type() == QEvent.Leave:
            obj.unsetCursor()
            self._set_hover_row(obj, -1)
        elif event.type() == QEvent.MouseMove and hasattr(table, "indexAt"):
            pos = event.position().toPoint()
            index = table.indexAt(pos)
            self._set_hover_row(obj, index.row() if index.isValid() else -1)
            action = None
            if index.isValid():
                action, _ = self.hit_action(
                    index, table.visualRect(index), pos, table.font()
                )
            if action:
                obj.setCursor(QCursor(Qt.PointingHandCursor))
            else:
                obj.unsetCursor()
        return False

    def _set_hover_row(self, viewport, row):
        if row != self._hover_row:
            self._hover_row = row
            viewport.update()

    def editorEvent(self, event, model, option, index):
        if not isinstance(event, QMouseEvent):
            return super().editorEvent(event, model, option, index)
        if event.button() != Qt.LeftButton:
            return False

        action, payload = self.hit_action(
            index, option.rect, event.position().toPoint(), option.font
        )

        key = (index.row(), index.column(), action, payload)
        if event.type() == QEvent.MouseButtonPress:
            self._pressed = key
            return action is not None

        if event.type() == QEvent.MouseButtonRelease:
            pressed = self._pressed
            self._pressed = None
            if action is None or pressed != key:
                return False

            if action == "application":
                self.application_clicked.emit(index)
            elif action == "hide":
                self.hide_requested.emit(index)
            elif action == "link":
                self.link_requested.emit(payload)
            elif action == "torrent":
                self.torrent_clicked.emit(index)
            return True

        return False

    def helpEvent(self, event, view, option, index):
        """Infobulle de « +N » en vue compacte (liste des autres sources)."""
        if (
            self.compact
            and index.isValid()
            and index.column() == 1
            and event.type() == QEvent.ToolTip
        ):
            best = self._source_row(index).get("best_update")
            if best and best.get("others"):
                grid = compact_grid(option.rect, option.font)
                more = compact_source_layout(
                    grid["source"], option.font, best
                )["more"]
                if more is not None and more.contains(event.pos()):
                    QToolTip.showText(
                        event.globalPos(), others_tooltip(best), view
                    )
                    return True
        return super().helpEvent(event, view, option, index)

    def sizeHint(self, option, index):
        base = super().sizeHint(option, index)
        height = theme.COMPACT_ROW_HEIGHT if self.compact else theme.ROW_HEIGHT
        return QSize(base.width(), max(height, base.height()))
