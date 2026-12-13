"""Câblage du mode Search dans la fenêtre principale.

Toute la logique propre à Search est ici (et dans `search_page`,
`search_model`, `search_worker`) ; `MainWindow` ne reçoit que des appels
ciblés : démarrage/fin de worker, routage des signaux d'installation par clé
(`is_search_key`) et enregistrement de la vue dans `_result_views`.
"""

from PySide6.QtCore import QModelIndex, QPersistentModelIndex, Qt
from PySide6.QtWidgets import QMenu

from pathlib import Path

from app.core.installed_match import (
    DEFAULT_APPLICATIONS_DIR,
    snapshot_inventory,
)
from app.ui.search_worker import SearchWorker
from app.ui.i18n import t

BUSY_MESSAGE = (
    "Un traitement est déjà en cours : attends sa fin ou annule-le "
    "avant de lancer une recherche."
)


class SearchController:
    def __init__(self, window):
        self.window = window
        self.page = window.search_page
        self.page.label_of = self.page.model.provider_label
        # Le gestionnaire d'installations est créé après ce contrôleur.
        self.page.is_protected = lambda key: window.install_manager.is_active(
            key
        )
        self.last_summary = None
        self._cancelled = False

        # Même tableau, mêmes actions que l'inventaire : la vue est simplement
        # enregistrée (voir `MainWindow._resolve_view_row` / `_on_row_action`).
        window._result_views[self.page.table] = (
            self.page.proxy,
            self.page.model,
        )
        delegate = self.page.delegate
        table = self.page.table
        delegate.update_clicked.connect(
            lambda index: window._on_row_action(table, index)
        )
        delegate.link_requested.connect(window.open_external)
        delegate.source_menu_requested.connect(
            lambda index, pos: window._show_source_menu(index, pos, table)
        )
        table.setContextMenuPolicy(Qt.CustomContextMenu)
        table.customContextMenuRequested.connect(self.show_row_menu)
        self.page.search_requested.connect(self.start_search)
        self.page.cancel_requested.connect(self.cancel_search)

    # ---- colonnes sources -------------------------------------------------

    def providers(self) -> list:
        """Sources offrant la recherche libre (les autres sont signalées
        « sans recherche libre » dans la ligne d'état)."""
        return [
            p for p in getattr(self.window.scraper, "providers", []) or []
            if getattr(p, "supports_free_search", False) is True
        ]

    def sync_columns(self) -> None:
        self.page.model.sync_providers(self.providers())
        self.page.adjust_columns()

    # ---- exécution --------------------------------------------------------

    def start_search(self, query) -> None:
        """Lance la recherche de `query` (une requête) dans un worker.

        Le tableau est vidé ici (`begin_run`), hors lignes en cours
        d'installation. La barre, le bouton Annuler et la ligne d'état sont
        ceux de la page : le worker (`own_ui`) n'affiche rien côté fenêtre.
        """
        window = self.window
        if window._busy():
            self.page.set_status(BUSY_MESSAGE)
            return
        self.sync_columns()
        self._cancelled = False
        worker = SearchWorker(
            window.scraper,
            query,
            inventory=snapshot_inventory(window.model.rows),
            applications_dir=self.applications_dir(),
            label_of=self.page.model.provider_label,
        )
        worker.search_done.connect(self.on_search_done)
        worker.done.connect(self.on_done)
        worker.log.connect(window._on_worker_log)
        self.page.begin_run(worker.query)
        window._start_worker(worker, progress_slot=self.on_progress)

    def applications_dir(self) -> Path:
        """Dossier des applications du scanner (repli : /Applications)."""
        directory = getattr(self.window.scanner, "applications_dir", None)
        if isinstance(directory, (str, Path)):
            return Path(directory)
        return DEFAULT_APPLICATIONS_DIR

    def on_progress(self, message, value, current, total) -> None:
        self.page.set_progress(message, current, total)

    def cancel_search(self) -> None:
        self.window._cancel_worker()

    def on_search_done(self, query, hits, errors, skipped) -> None:
        self.page.apply_result(query, hits, errors, skipped)

    def on_done(self) -> None:
        worker = self.window._active_worker
        self._cancelled = bool(getattr(worker, "cancelled", False))
        self.last_summary = self.page.finish_run(self._cancelled)

    def sync_busy(self) -> None:
        self.page.set_busy(self.window._active_worker is not None)

    def worker_finished(self, worker) -> None:
        """Fin d'un worker quelconque (appelé par `_worker_finished`)."""
        if isinstance(worker, SearchWorker) and self.page._run is not None:
            # `done` jamais reçu.
            self.last_summary = self.page.finish_run(
                bool(getattr(worker, "cancelled", False))
            )
        self.sync_busy()

    def notify(self, text) -> None:
        """Message de la fenêtre (ex. échec d'installation) : en mode Search
        la ligne d'état de la fenêtre est masquée, il va dans celle de la
        page, sauf pendant une recherche (qui la possède)."""
        if self.window.mode_controller.in_search and self.page._run is None:
            self.page.set_status(str(text))

    # ---- lignes -----------------------------------------------------------

    def find_row(self, key) -> int:
        return self.page.model.row_position(key)

    def row_name(self, key) -> str:
        position = self.find_row(key)
        if position >= 0:
            row = self.page.model.rows[position]
            return str(row.get("display_name") or row.get("name") or "")
        return ""

    def mark_installed(self, key) -> None:
        self.page.model.mark_installed(key)

    def run_action(self, key) -> None:
        """Rejoue l'action de la ligne `key` (le tri a pu la déplacer)."""
        position = self.find_row(key)
        if position < 0:
            return
        model, proxy = self.page.model, self.page.proxy
        index = proxy.mapFromSource(model.index(position, model.action_column))
        if index.isValid():
            self.window._on_row_action(self.page.table, index)

    def run_index(self, persistent) -> None:
        """Rejoue l'action de la ligne désignée par un index persistant."""
        if persistent.isValid():
            self.window._on_row_action(
                self.page.table, QModelIndex(persistent)
            )

    def show_row_menu(self, point) -> None:
        window = self.window
        table = self.page.table
        resolved = window._resolve_view_row(table, table.indexAt(point))
        if resolved is None:
            return
        model, position, row = resolved
        # Index persistant (le tri a pu déplacer la ligne) : plusieurs lignes
        # peuvent partager une clé d'inventaire, la position fait foi.
        action_index = QPersistentModelIndex(
            self.page.proxy.mapFromSource(
                model.index(position, model.action_column)
            )
        )
        key = window._row_key(row)
        installing = bool(key) and window.install_manager.is_active(key)
        action = row.get("update_action") or {}
        menu = QMenu(window)

        install = menu.addAction(
            t(str(row.get("action_label") or self.page.delegate.action_label))
        )
        usable = (
            bool(action.get("enabled"))
            and not installing
            and not row.get("installed")
        )
        install.setEnabled(usable)
        if not action.get("enabled"):
            install.setToolTip(t(str(action.get("reason") or "")))
        install.triggered.connect(lambda: self.run_index(action_index))

        if installing:
            critical = key in window.install_manager.critical_keys()
            cancel = menu.addAction(t("Annuler l'installation"))
            cancel.setEnabled(not critical)
            cancel.triggered.connect(lambda: window._cancel_installs(key))

        entries = model.source_menu_entries(row)
        if entries:
            menu.addSeparator()
            window._populate_source_menu(menu, entries)
        menu.addSeparator()
        remove = menu.addAction(t("Supprimer de la liste"))
        remove.setEnabled(not installing)
        remove.triggered.connect(lambda: self.remove_key(key))
        window._exec_menu(menu, table.viewport().mapToGlobal(point))

    def remove_key(self, key) -> None:
        position = self.find_row(key)
        if position >= 0:
            self.page.model.remove_rows([position])
