"""Champ de recherche commun aux pages Updates (filtre) et Search (saisie)."""

from PySide6.QtWidgets import QLineEdit

PLACEHOLDER = "Rechercher une application…"


def build_search_field(placeholder: str = PLACEHOLDER) -> QLineEdit:
    """Champ d'une ligne au style `QLineEdit#search` (styles.py) : même
    objet, mêmes marges, même bouton d'effacement pour les deux pages."""
    field = QLineEdit()
    field.setPlaceholderText(placeholder)
    field.setClearButtonEnabled(True)
    field.setObjectName("search")
    return field
