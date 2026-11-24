"""Petits widgets d'état : légende des pastilles et message d'état vide."""

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget

from app.ui import theme

LEGEND_ORDER = (
    "available",
    "current",
    "unconfirmed",
    "not_found",
    "error",
    "pending",
)


class StateLegend(QWidget):
    """Légende discrète des états, construite depuis `STATE_STYLES`."""

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACE_SM)

        title = QLabel("Légende")
        title.setObjectName("muted")
        layout.addWidget(title)

        self.labels = {}
        for state in LEGEND_ORDER:
            style = theme.STATE_STYLES[state]
            label = QLabel(f"{style['icon']} {style['label']}")
            label.setStyleSheet(
                f"color: {style['fg']}; background: {style['bg']};"
                f"border-radius: {theme.RADIUS_SM}px; "
                f"padding: 3px {theme.SPACE_MD}px;"
                f"font-size: {theme.FONT_HEADER_PX}px;"
            )
            self.labels[state] = label
            layout.addWidget(label)

        layout.addStretch()


class EmptyStateOverlay(QLabel):
    """Message centré, superposé à un viewport et transparent à la souris."""

    def __init__(self, text, host: QWidget):
        super().__init__(text, host)
        self.setObjectName("empty_state")
        self.setAlignment(Qt.AlignCenter)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        host.installEventFilter(self)
        self.setGeometry(host.rect())
        self.hide()

    def eventFilter(self, obj, event):
        if obj is self.parent() and event.type() == QEvent.Resize:
            self.setGeometry(obj.rect())
        return False
