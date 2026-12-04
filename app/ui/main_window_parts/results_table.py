"""Tableau de résultats partagé (inventaire des mises à jour, recherche)."""

from PySide6.QtCore import Qt, QSize
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableView

from app.ui import theme
from app.ui.compact_grid import CompactGridHeader


def build_results_table(parent, model, proxy, delegate=None):
    """QTableView configuré comme le tableau principal.

    `proxy` doit déjà avoir `model` pour modèle source (le lien n'est pas
    posé ici) ; `delegate` est optionnel. Le tableau est créé sans parent Qt
    (comme historiquement : le layout le parentera) ; `parent` et `model`
    sont acceptés pour symétrie d'API et ne sont pas utilisés.
    """
    table = QTableView()
    table.setHorizontalHeader(
        CompactGridHeader(Qt.Orientation.Horizontal, table)
    )
    table.setModel(proxy)
    if delegate is not None:
        table.setItemDelegate(delegate)

    table.setSortingEnabled(True)
    table.setAlternatingRowColors(False)
    table.setShowGrid(False)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setIconSize(QSize(theme.APP_ICON_SIZE, theme.APP_ICON_SIZE))
    table.setWordWrap(False)
    table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    table.horizontalHeader().setStretchLastSection(True)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
    table.verticalHeader().setDefaultSectionSize(theme.ROW_HEIGHT)
    return table
