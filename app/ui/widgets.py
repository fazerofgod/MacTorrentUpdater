# app/ui/widgets.py
"""Journal des opérations : zone de texte et barre de titre du dock."""

import time
from typing import Iterable

from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QGuiApplication,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QTextEdit,
    QToolButton,
    QWidget,
)
from PySide6.QtCore import QPointF, QRectF, Qt, Signal

from app.ui import icons, theme
from app.ui.log_events import LogEvent
from app.ui.i18n import t

LOG_LINE_HEIGHT_PERCENT = 150
LOG_MAX_BLOCKS = 5000
_LINE_SEPARATOR = "\u2028"  # saut de ligne interne à un bloc


_KNOWN_LEVELS = ("DEBUG", "INFO", "WARN", "ERROR")


# Séparateurs de ligne ou de paragraphe que Qt (ou str.splitlines) traite
# comme une coupure de bloc : tous deviennent le saut interne _LINE_SEPARATOR.
_BLOCK_BREAKS = str.maketrans(
    {c: _LINE_SEPARATOR for c in "\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2029"}
)


def _one_block(text: str) -> str:
    """Garde une entrée dans un seul bloc (sauts de ligne internes)."""
    return text.replace("\r\n", "\n").translate(_BLOCK_BREAKS)


def _theme_color(name: str) -> QColor:
    """Couleur du thème (repli sur le texte principal si le nom est absent)."""
    return QColor(getattr(theme, name, theme.TEXT_PRIMARY))


def _copy_icon(color: str = theme.TEXT_SECONDARY) -> QIcon:
    """Deux feuilles superposées (copier) ; local car icons.py n'en a pas."""

    def paint(p):
        p.drawRoundedRect(QRectF(7.5, 7.5, 9, 9), 2, 2)
        p.drawPolyline(
            [QPointF(5.5, 12.5), QPointF(4.5, 12.5), QPointF(3.5, 11.5),
             QPointF(3.5, 4.5), QPointF(4.5, 3.5), QPointF(11.5, 3.5),
             QPointF(12.5, 4.5), QPointF(12.5, 5.5)]
        )

    return icons._draw(paint, color)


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
        self.document().setMaximumBlockCount(LOG_MAX_BLOCKS)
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

    # --- formats -----------------------------------------------------------

    @staticmethod
    def _char_format(color: QColor, bold: bool = False) -> QTextCharFormat:
        fmt = QTextCharFormat()
        fmt.setForeground(color)
        if bold:
            fmt.setFontWeight(QFont.Weight.DemiBold)
        return fmt

    def _block_format(self) -> QTextBlockFormat:
        block = QTextBlockFormat()
        block.setLineHeight(
            LOG_LINE_HEIGHT_PERCENT,
            QTextBlockFormat.LineHeightTypes.ProportionalHeight.value,
        )
        return block

    def _level_formats(self) -> dict:
        """Formats lus à chaque lot : le thème reste la seule source."""
        primary = _theme_color("TEXT_PRIMARY")
        return {
            "time": self._char_format(_theme_color("LOG_TIME")),
            "stage": self._char_format(_theme_color("LOG_STAGE")),
            "app": self._char_format(primary, bold=True),
            "plain": self._char_format(primary),
            "DEBUG": self._char_format(_theme_color("LOG_DEBUG")),
            "INFO": self._char_format(_theme_color("LOG_INFO")),
            "WARN": self._char_format(_theme_color("LOG_WARN")),
            "ERROR": self._char_format(_theme_color("LOG_ERROR")),
        }

    # --- insertion ---------------------------------------------------------

    def _insert_blocks(self, lines: Iterable[list]) -> None:
        """Insère des lignes `[(texte, format), ...]` en une seule édition.

        Toujours du texte brut (jamais interprété comme HTML) ; défile en
        bas seulement si la vue y était déjà.
        """
        lines = list(lines)
        if not lines:
            return
        bar = self.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 2

        block = self._block_format()
        document = self.document()
        cursor = QTextCursor(document)
        self.setUpdatesEnabled(False)
        try:
            cursor.beginEditBlock()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            for fragments in lines:
                if document.isEmpty():
                    cursor.setBlockFormat(block)
                else:
                    cursor.insertBlock(block)
                for text, fmt in fragments:
                    cursor.insertText(text, fmt)
            cursor.endEditBlock()
        finally:
            self.setUpdatesEnabled(True)
        if at_bottom:
            bar.setValue(bar.maximum())

    def append_events(self, events: list[LogEvent]) -> None:
        """Ajoute un lot d'événements structurés (un bloc par événement)."""
        formats = self._level_formats()
        lines = []
        for event in events:
            level = event.level if event.level in _KNOWN_LEVELS else "INFO"
            stamp = time.strftime("%H:%M:%S", time.localtime(event.ts))
            fragments = [(stamp, formats["time"]), ("  ", formats["plain"])]
            parts = (
                (f"[{event.app}]" if event.app else "", "app"),
                (f"[{event.stage}]" if event.stage else "", "stage"),
                (str(event.message or ""), level),
            )
            first = True
            for text, role in parts:
                if not text:
                    continue
                if not first:
                    fragments.append((" ", formats["plain"]))
                fragments.append((_one_block(text), formats[role]))
                first = False
            lines.append(fragments)
        self._insert_blocks(lines)

    def append(self, text):
        """Ajoute une ligne en texte brut (HTML échappé, API historique)."""
        plain = self._level_formats()["plain"]
        self._insert_blocks([[(_one_block(str(text)), plain)]])

    # --- export ------------------------------------------------------------

    def export_text(self) -> str:
        """Contenu du journal en texte brut, une ligne par entrée."""
        return self.document().toPlainText().replace(_LINE_SEPARATOR, "\n")

    def copy_all(self) -> None:
        """Copie tout le journal dans le presse-papiers."""
        QGuiApplication.clipboard().setText(self.export_text())


class LogDockTitleBar(QWidget):
    """Barre de titre du journal : titre à gauche, Copier, Effacer, Détacher."""

    copy_requested = Signal()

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

        self.copy_btn = QToolButton()
        self.clear_btn = QToolButton()
        self.detach_btn = QToolButton()
        icons.style_icon_button(
            self.copy_btn,
            _copy_icon(),
            "Copier le journal",
            theme.ICON_BUTTON_SIZE_DOCK,
        )
        self.copy_btn.clicked.connect(self.copy_requested)
        icons.style_icon_button(
            self.clear_btn,
            icons.clear_icon(),
            "Effacer le journal",
            theme.ICON_BUTTON_SIZE_DOCK,
        )
        self.set_floating(False)
        layout.addWidget(self.copy_btn)
        layout.addWidget(self.clear_btn)
        layout.addWidget(self.detach_btn)

    def set_floating(self, floating: bool) -> None:
        """Adapte le bouton Détacher/Rattacher à l'état du dock."""
        icons.style_icon_button(
            self.detach_btn,
            icons.detach_icon(),
            t("Rattacher le journal" if floating else "Détacher le journal"),
            theme.ICON_BUTTON_SIZE_DOCK,
        )
