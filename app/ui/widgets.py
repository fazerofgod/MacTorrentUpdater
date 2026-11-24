# app/ui/widgets.py
"""Journal des opérations : zone de texte et barre de titre du dock."""

from PySide6.QtGui import QFont, QTextBlockFormat, QTextCursor
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QTextEdit,
    QToolButton,
    QWidget,
)
from PySide6.QtCore import Qt

from app.ui import icons, theme

LOG_LINE_HEIGHT_PERCENT = 150


class LogPanel(QTextEdit):
    def __init__(self):
        super().__init__()
        self.setReadOnly(True)
        font = QFont()
        font.setFamilies(list(theme.FONT_MONO_FAMILIES))
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPixelSize(theme.FONT_LOG_PX)
        self.setFont(font)
        self.setMinimumWidth(theme.LOG_PANEL_MIN_WIDTH)
        self.setStyleSheet(f"""
            QTextEdit {{
                background-color: {theme.BG_SURFACE};
                color: {theme.TEXT_PRIMARY};
                border: none;
                border-left: 1px solid {theme.BORDER};
                border-radius: 0;
                padding: {theme.SPACE_MD}px;
                selection-background-color: {theme.ACCENT_TINT};
                selection-color: {theme.TEXT_PRIMARY};
            }}
        """)

    def append(self, text):
        """Ajoute une ligne avec un interligne aéré (API QTextEdit inchangée)."""
        super().append(text)
        cursor = QTextCursor(self.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        block = QTextBlockFormat()
        block.setLineHeight(
            LOG_LINE_HEIGHT_PERCENT,
            QTextBlockFormat.LineHeightTypes.ProportionalHeight.value,
        )
        cursor.mergeBlockFormat(block)


class LogDockTitleBar(QWidget):
    """Barre de titre du journal : titre à gauche, Effacer et Détacher."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("log_titlebar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(
            theme.SPACE_MD, theme.SPACE_XS, theme.SPACE_SM, theme.SPACE_XS
        )
        layout.setSpacing(theme.SPACE_XS)

        self.title_label = QLabel("Journal")
        self.title_label.setObjectName("log_title")
        layout.addWidget(self.title_label)
        layout.addStretch()

        self.clear_btn = QToolButton()
        self.detach_btn = QToolButton()
        icons.style_icon_button(
            self.clear_btn,
            icons.clear_icon(),
            "Effacer le journal",
            theme.ICON_BUTTON_SIZE_DOCK,
        )
        self.set_floating(False)
        layout.addWidget(self.clear_btn)
        layout.addWidget(self.detach_btn)

    def set_floating(self, floating: bool) -> None:
        """Adapte le bouton Détacher/Rattacher à l'état du dock."""
        icons.style_icon_button(
            self.detach_btn,
            icons.detach_icon(),
            "Rattacher le journal" if floating else "Détacher le journal",
            theme.ICON_BUTTON_SIZE_DOCK,
        )
