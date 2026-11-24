"""Champ d'URL de recherche avec aide à la saisie de {query}."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLineEdit, QMenu

from app.core.query_template import PLACEHOLDER, auto_query, insert_query

INSERT_LABEL = f"Insérer {PLACEHOLDER} ici"


class QueryUrlEdit(QLineEdit):
    """QLineEdit qui complète et propose {query} sans jamais le dupliquer."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._previous = ""
        self._menu = None
        self.textEdited.connect(self._on_edited)
        self.editingFinished.connect(self.normalize)

    def normalize(self) -> None:
        """Ajoute {query} si l'URL se termine par « = » (Entrée, focus)."""
        fixed = auto_query(self.text())
        if fixed != self.text():
            self.setText(fixed)
            self.setCursorPosition(len(fixed))
        self._previous = self.text()

    def _on_edited(self, text: str) -> None:
        # Plus d'un caractère d'un coup : collage ou glisser-déposer.
        if len(text) - len(self._previous) > 1:
            self.normalize()
        self._previous = self.text()

    def insert_query_at(self, position: int) -> None:
        fixed = insert_query(self.text(), position)
        if fixed == self.text():
            return
        position = max(0, min(position, len(self.text())))
        self.setText(fixed)
        self.setCursorPosition(position + len(PLACEHOLDER))
        self._previous = fixed

    def _insert_action(self, menu: QMenu, position: int) -> None:
        action = menu.addAction(INSERT_LABEL)
        action.triggered.connect(lambda: self.insert_query_at(position))

    def mousePressEvent(self, event) -> None:
        super().mousePressEvent(event)
        if (
            event.button() != Qt.MouseButton.LeftButton
            or not self.text()
            or PLACEHOLDER in self.text()
        ):
            return
        position = self.cursorPositionAt(event.position().toPoint())
        menu = QMenu(self)
        self._insert_action(menu, position)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(event.globalPosition().toPoint())

    def contextMenuEvent(self, event) -> None:
        menu = self.createStandardContextMenu()
        if PLACEHOLDER not in self.text():
            menu.addSeparator()
            position = self.cursorPositionAt(event.pos())
            self._insert_action(menu, position)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(event.globalPos())
