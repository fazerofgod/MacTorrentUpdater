"""Icônes dessinées (vectoriel) : boutons icônes et pastilles à initiale.

Chaque fonction `*_icon` est pure et renvoie une QIcon dessinée sur une
grille de ICON_SIZE px logiques, rendue en haute résolution (x2).
"""

import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QAbstractButton

from app.ui import theme


def rounded_pixmap(source: QPixmap, size: int, radius: float) -> QPixmap:
    """Pixmap carré `size` px (HiDPI x2), coins arrondis, contenu centré."""
    scale = 2
    side = size * scale
    scaled = source.scaled(
        side,
        side,
        Qt.KeepAspectRatio,
        Qt.SmoothTransformation,
    )
    result = QPixmap(side, side)
    result.fill(Qt.transparent)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setRenderHint(QPainter.SmoothPixmapTransform)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0, 0, side, side), radius * scale, radius * scale)
    painter.setClipPath(clip)
    painter.drawPixmap(
        (side - scaled.width()) // 2, (side - scaled.height()) // 2, scaled
    )
    painter.end()
    result.setDevicePixelRatio(scale)
    return result


def initial_pixmap(text: str, size: int, radius: float) -> QPixmap:
    """Pastille neutre portant l'initiale de `text`."""
    scale = 2
    side = size * scale
    pixmap = QPixmap(side, side)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(theme.PLACEHOLDER_BG))
    painter.drawRoundedRect(
        QRectF(0, 0, side, side), radius * scale, radius * scale
    )
    font = QFont()
    font.setPixelSize(int(side * 0.46))
    font.setWeight(QFont.Weight.DemiBold)
    painter.setFont(font)
    painter.setPen(QColor(theme.PLACEHOLDER_FG))
    letter = (text.strip()[:1] or "?").upper()
    painter.drawText(QRectF(0, 0, side, side), Qt.AlignCenter, letter)
    painter.end()
    pixmap.setDevicePixelRatio(scale)
    return pixmap


ICON_STROKE = 1.7


def _draw(paint, color: str) -> QIcon:
    """Icône ICON_SIZE px logiques (pixmap x2) ; `paint(painter)` dessine."""
    scale = 2
    side = theme.ICON_SIZE * scale
    pixmap = QPixmap(side, side)
    pixmap.fill(Qt.transparent)
    pixmap.setDevicePixelRatio(scale)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(color), ICON_STROKE)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    paint(painter)
    painter.end()
    return QIcon(pixmap)


def _polyline(painter, *points) -> None:
    path = QPainterPath(QPointF(*points[0]))
    for point in points[1:]:
        path.lineTo(QPointF(*point))
    painter.drawPath(path)


def menu_icon(color: str = theme.TEXT_SECONDARY) -> QIcon:
    """Trois traits horizontaux."""

    def paint(p):
        for y in (5.5, 10, 14.5):
            p.drawLine(QPointF(3.5, y), QPointF(16.5, y))

    return _draw(paint, color)


def _sidepanel(color: str, filled: bool, chevron_right: bool) -> QIcon:
    frame = QRectF(2.5, 3.5, 15, 13)
    divider = 12.0

    def paint(p):
        if filled:
            p.save()
            p.setClipRect(QRectF(divider, 0, 20 - divider, 20))
            fill = QColor(theme.ACCENT)
            fill.setAlpha(90)
            p.setPen(Qt.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(frame, 2.5, 2.5)
            p.restore()
        p.drawRoundedRect(frame, 2.5, 2.5)
        p.drawLine(QPointF(divider, 3.5), QPointF(divider, 16.5))
        if chevron_right:
            _polyline(p, (6.3, 7.5), (8.8, 10), (6.3, 12.5))
        else:
            _polyline(p, (8.8, 7.5), (6.3, 10), (8.8, 12.5))

    return _draw(paint, color)


def sidepanel_open_icon(color: str = theme.TEXT_SECONDARY) -> QIcon:
    """Panneau droit vide, chevron « ‹ » : ouvrir le panneau."""
    return _sidepanel(color, filled=False, chevron_right=False)


def sidepanel_close_icon(color: str = theme.TEXT_SECONDARY) -> QIcon:
    """Panneau droit teinté accent, chevron « › » : refermer le panneau."""
    return _sidepanel(color, filled=True, chevron_right=True)


def refresh_icon(color: str = theme.TEXT_SECONDARY) -> QIcon:
    """Flèche circulaire (relancer)."""
    centre, radius = QPointF(10, 10), 6.2
    start, span = 50, 285

    def paint(p):
        box = QRectF(
            centre.x() - radius, centre.y() - radius, 2 * radius, 2 * radius
        )
        p.drawArc(box, start * 16, span * 16)
        end = math.radians(start + span)
        tip = QPointF(
            centre.x() + radius * math.cos(end),
            centre.y() - radius * math.sin(end),
        )
        # Sens de parcours (anti-horaire à l'écran) au point d'arrivée.
        heading = math.atan2(-math.cos(end), -math.sin(end))
        for delta in (math.radians(145), math.radians(-145)):
            angle = heading + delta
            p.drawLine(
                tip,
                QPointF(
                    tip.x() + 3.6 * math.cos(angle),
                    tip.y() + 3.6 * math.sin(angle),
                ),
            )

    return _draw(paint, color)


def clear_icon(color: str = theme.TEXT_SECONDARY) -> QIcon:
    """Corbeille fine (effacer)."""

    def paint(p):
        p.drawLine(QPointF(3.5, 5.5), QPointF(16.5, 5.5))
        _polyline(p, (7.8, 5.5), (7.8, 3.5), (12.2, 3.5), (12.2, 5.5))
        body = QPainterPath(QPointF(5, 5.5))
        body.lineTo(5.8, 15)
        body.quadTo(5.9, 16.5, 7.4, 16.5)
        body.lineTo(12.6, 16.5)
        body.quadTo(14.1, 16.5, 14.2, 15)
        body.lineTo(15, 5.5)
        p.drawPath(body)
        p.drawLine(QPointF(8.4, 8.5), QPointF(8.6, 13.5))
        p.drawLine(QPointF(11.6, 8.5), QPointF(11.4, 13.5))

    return _draw(paint, color)


def detach_icon(color: str = theme.TEXT_SECONDARY) -> QIcon:
    """Fenêtre avec flèche sortante (détacher)."""

    def paint(p):
        window = QPainterPath(QPointF(9.5, 5.5))
        window.lineTo(5, 5.5)
        window.quadTo(2.5, 5.5, 2.5, 8)
        window.lineTo(2.5, 14)
        window.quadTo(2.5, 16.5, 5, 16.5)
        window.lineTo(11, 16.5)
        window.quadTo(13.5, 16.5, 13.5, 14)
        window.lineTo(13.5, 10.5)
        p.drawPath(window)
        p.drawLine(QPointF(9, 11), QPointF(17, 3))
        _polyline(p, (12, 3), (17, 3), (17, 8))

    return _draw(paint, color)


def sliders_icon(color: str = theme.TEXT_SECONDARY) -> QIcon:
    """Deux curseurs (réglages)."""

    def paint(p):
        p.drawLine(QPointF(3.5, 6.5), QPointF(16.5, 6.5))
        p.drawLine(QPointF(3.5, 13.5), QPointF(16.5, 13.5))
        p.setBrush(QColor(theme.BG_SURFACE))
        p.drawEllipse(QPointF(7, 6.5), 2.4, 2.4)
        p.drawEllipse(QPointF(13, 13.5), 2.4, 2.4)

    return _draw(paint, color)


def style_icon_button(
    button: QAbstractButton,
    icon: QIcon,
    tooltip: str,
    size: int = theme.ICON_BUTTON_SIZE,
) -> None:
    """Applique à `button` le style commun des boutons icônes (carré)."""
    button.setProperty("iconButton", True)
    button.setIcon(icon)
    button.setIconSize(QSize(theme.ICON_SIZE, theme.ICON_SIZE))
    button.setFixedSize(size, size)
    button.setToolTip(tooltip)
    button.setAccessibleName(tooltip)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
