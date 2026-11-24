"""Fenêtre principale avec démarrage sur cache et recherches explicites."""

import logging
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import QPoint, QSize, QTimer, Qt, QUrl
from PySide6.QtGui import (
    QAction,
    QDesktopServices,
    QFont,
    QIcon,
)
from PySide6.QtWidgets import (
    QHeaderView,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QToolButton,
)

from app.core.installation_identity import index_cache, installation_id
from app.core.settings_manager import SettingsManager
from app.core.sources import build_providers, builtin_names
from app.ui.main_window_parts.about_handler import AboutHandler
from app.ui.main_window_parts.exclusions import ExclusionsController
from app.ui.main_window_parts.table_handlers import TableController
from app.ui.main_window_parts.view_factory import build_main_window_ui
from app.ui.sources_dialog import SourcesDialog
from app.ui.provider_cell_delegate import ProviderCellDelegate
from app.ui import icons, theme
from app.ui.table_model import safe_link
from app.ui.workers import LinkResolveWorker, ScanWorker, UpdateWorker


from app.ui.torrent_download_worker import TorrentDownloadWorker

class MainWindow(QMainWindow):
    def __init__(self, scanner, scraper, cache_manager):
        super().__init__()
        self.scanner = scanner
        self.scraper = scraper
        self.cache = cache_manager
        self.settings = SettingsManager("data/settings.json")
        self.scraper.providers = build_providers(
            self.settings.get_sources_config()
        )
        self._active_worker = None
        self._view_mode = "standard"
        self._previous_update_only = None
        self._pending_opens = 0
        self._status_before_open = ""
        self._show_legend = self.settings.get_ui_option("show_legend")

        build_main_window_ui(self)

        self.about_handler = AboutHandler(self.log_panel)
        self.exclusions_controller = ExclusionsController(self)
        self.table_controller = TableController(self)

        self.provider_delegate = ProviderCellDelegate(self.table)
        self.table.setItemDelegate(self.provider_delegate)
        self.provider_delegate.application_clicked.connect(
            self._open_application
        )
        self.provider_delegate.hide_requested.connect(self._hide_index)
        self.provider_delegate.torrent_clicked.connect(
            self._on_delegate_torrent_clicked
        )
        self.provider_delegate.link_requested.connect(self.open_external)

        self._configure_view()
        self._connect_actions()
        self.sync_visibility()
        self._apply_ui_options()
        self.set_view_mode(self.settings.get_view_mode(), persist=False)
        QTimer.singleShot(0, self.init_load)

    @staticmethod
    def _containing_layout(layout, widget):
        for position in range(layout.count()):
            item = layout.itemAt(position)
            if item.widget() is widget:
                return layout

            child = item.layout()
            if child is not None:
                found = MainWindow._containing_layout(child, widget)
                if found is not None:
                    return found
        return None

    def _configure_view(self):
        self.resize(1440, 850)
        self.table.setIconSize(QSize(theme.APP_ICON_SIZE, theme.APP_ICON_SIZE))
        self.table.verticalHeader().setDefaultSectionSize(theme.ROW_HEIGHT)
        self.table.setShowGrid(False)
        self.table.setMouseTracking(True)
        self.table.viewport().setMouseTracking(True)
        self.table.viewport().installEventFilter(self.provider_delegate)
        header_font = self.table.horizontalHeader().font()
        header_font.setCapitalization(QFont.SmallCaps)
        self.table.horizontalHeader().setFont(header_font)
        for signal in (
            self.proxy.rowsInserted,
            self.proxy.rowsRemoved,
            self.proxy.modelReset,
            self.proxy.layoutChanged,
        ):
            signal.connect(self._update_empty_state)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_row_menu)
        self.model.modelReset.connect(self.adjust_column_widths)

        self.actions_btn.setMenu(None)
        self.actions_btn.setPopupMode(QToolButton.DelayedPopup)
        self.actions_btn.setStyleSheet(
            "QToolButton::menu-indicator { image: none; width: 0px; }"
        )

        layout = self._containing_layout(
            self.centralWidget().layout(), self.actions_btn
        )
        if layout is not None and hasattr(layout, "insertWidget"):
            layout.removeWidget(self.actions_btn)
            layout.insertWidget(0, self.actions_btn)

        self.scan_match_btn = QPushButton("Vérifier les versions", self)
        self.scan_match_btn.setToolTip(
            "Rechercher les versions sur les sources configurées, "
            "sans rescanner le dossier Applications"
        )
        self.scan_match_btn.setAccessibleName(
            "Rechercher les versions disponibles"
        )

        self.cancel_btn = QPushButton("Annuler", self)
        self.cancel_btn.setToolTip(
            "Interrompre la vérification en cours ; "
            "les applications déjà traitées sont conservées"
        )
        self.cancel_btn.setAccessibleName("Annuler la vérification")
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(self._cancel_worker)

        search_layout = self._containing_layout(
            self.centralWidget().layout(), self.search
        )
        if search_layout is not None:
            search_layout.addWidget(self.scan_match_btn)
            search_layout.addWidget(self.cancel_btn)
        else:
            self.centralWidget().layout().addWidget(
                self.scan_match_btn
            )
            self.centralWidget().layout().addWidget(self.cancel_btn)

        self.action_refresh.setText(
            "Rescanner les applications et rechercher les versions…"
        )
        self.action_check_updates.setText("Vérifier les versions")
        self.action_show_excluded.setText(
            "Applications masquées et exclues…"
        )

        self.stack.currentChanged.connect(self._navigation_changed)
        self.log_dock.visibilityChanged.connect(self._sync_log_button)
        self.log_dock.topLevelChanged.connect(self.log_title_bar.set_floating)
        self.log_title_bar.clear_btn.clicked.connect(self.log_panel.clear)
        self.log_title_bar.detach_btn.clicked.connect(self._toggle_log_floating)
        self.log_dock.hide()
        self._sync_log_button(False)
        self._sync_navigation()

        status = getattr(self, "source_status", None)
        if status is not None:
            button = status.retry_button
            source_layout = status.layout()
            source_layout.removeWidget(button)
            source_layout.insertWidget(
                max(0, source_layout.count() - 1), button
            )
            button.setText("")
            icons.style_icon_button(
                button, icons.refresh_icon(), "Retester les sites"
            )

    def _navigation_changed(self, index):
        QTimer.singleShot(0, self._sync_navigation)

    def _sync_navigation(self):
        excluded = self.stack.currentWidget() is self.excluded_page
        self.scan_match_btn.setVisible(not excluded)
        self.segmented.setVisible(not excluded)

        side = theme.ICON_BUTTON_SIZE
        if excluded:
            self.actions_btn.setProperty("iconButton", False)
            self.actions_btn.setIcon(QIcon())
            self.actions_btn.setText("← Retour à l’inventaire")
            self.actions_btn.setToolButtonStyle(Qt.ToolButtonTextOnly)
            self.actions_btn.setToolTip("Retour à l’inventaire")
            self.actions_btn.setMinimumSize(0, side)
            self.actions_btn.setMaximumSize(260, side)
        else:
            self.actions_btn.setProperty("iconButton", True)
            self.actions_btn.setText("")
            self.actions_btn.setIcon(icons.menu_icon())
            self.actions_btn.setToolButtonStyle(Qt.ToolButtonIconOnly)
            self.actions_btn.setToolTip("Options")
            self.actions_btn.setFixedSize(side, side)
        self.actions_btn.style().unpolish(self.actions_btn)
        self.actions_btn.style().polish(self.actions_btn)

        self.actions_btn.setAccessibleName(
            self.actions_btn.toolTip()
        )

    def _sync_log_button(self, visible):
        self._log_icon_state = "close" if visible else "open"
        self.log_toggle_btn.setIcon(
            icons.sidepanel_close_icon()
            if visible
            else icons.sidepanel_open_icon()
        )
        text = "Masquer le journal" if visible else "Afficher le journal"
        self.log_toggle_btn.setToolTip(text)
        self.log_toggle_btn.setAccessibleName(text)

    def _connect_actions(self):
        self.search.textChanged.connect(self.proxy.setFilterFixedString)
        self.log_toggle_btn.clicked.connect(self.toggle_log)
        self.actions_btn.clicked.connect(self._options_clicked)
        self.scan_match_btn.clicked.connect(self.refresh_updates_only)

        self.action_refresh.triggered.connect(
            lambda: self.refresh(force=True)
        )
        self.action_check_updates.triggered.connect(
            self.refresh_updates_only
        )
        self.action_toggle_update_only.triggered.connect(
            self._toggle_update_only_from_menu
        )
        self.view_standard_btn.clicked.connect(
            lambda: self.set_view_mode("standard")
        )
        self.view_compact_btn.clicked.connect(
            lambda: self.set_view_mode("compact")
        )
        self.action_compact_view.triggered.connect(
            lambda checked: self.set_view_mode(
                "compact" if checked else "standard"
            )
        )
        self.action_show_excluded.triggered.connect(
            self.exclusions_controller.show_excluded_view
        )
        self.action_clear_cache.triggered.connect(self.clear_cache)
        self.action_manage_sources.triggered.connect(self.manage_sources)
        self.add_source_btn.clicked.connect(self.manage_sources)
        header = self.table.horizontalHeader()
        header.setContextMenuPolicy(Qt.CustomContextMenu)
        header.customContextMenuRequested.connect(self._show_header_menu)
        self.excluded_done_btn.clicked.connect(
            self.exclusions_controller.show_main_view
        )
        self.excluded_table.clicked.connect(
            self.exclusions_controller.on_excluded_table_clicked
        )

    UI_OPTION_ACTIONS = (
        ("show_legend", "action_show_legend"),
        ("show_source_status", "action_show_source_status"),
        ("open_links_at_download", "action_open_links_at_download"),
        (
            "launch_app_on_title_click",
            "action_launch_app_on_title_click",
        ),
    )

    def _apply_ui_options(self):
        """Coche les actions d'après les réglages et applique leur effet."""
        for key, attribute in self.UI_OPTION_ACTIONS:
            action = getattr(self, attribute)
            blocked = action.blockSignals(True)
            action.setChecked(bool(self.settings.get_ui_option(key)))
            action.blockSignals(blocked)
            action.toggled.connect(
                lambda checked, option=key: self._on_ui_option_toggled(
                    option, checked
                )
            )
        self._show_legend = self.settings.get_ui_option("show_legend")
        self.provider_delegate.launch_on_title = bool(
            self.settings.get_ui_option("launch_app_on_title_click")
        )
        self._sync_legend()
        self._sync_source_status()

    def _on_ui_option_toggled(self, key, checked):
        try:
            self.settings.set_ui_option(key, bool(checked))
        except (OSError, ValueError) as exc:
            logging.error("Option %s non enregistrée : %s", key, exc)
            self.log_panel.append(
                f"[AFFICHAGE] Préférence non enregistrée : {exc}"
            )
        if key == "show_legend":
            self._show_legend = bool(checked)
            self._sync_legend()
        elif key == "show_source_status":
            self._sync_source_status()
        elif key == "launch_app_on_title_click":
            self.provider_delegate.launch_on_title = bool(checked)
            self.table.viewport().update()

    def _sync_legend(self):
        self.state_legend.setVisible(
            self._show_legend and not self.is_compact()
        )

    def _sync_source_status(self):
        show = self.action_show_source_status.isChecked()
        self.source_status.setVisible(show)
        self.source_status.set_checks_enabled(show)

    def _options_clicked(self):
        if self.stack.currentWidget() is self.excluded_page:
            self.exclusions_controller.show_main_view()
            self._sync_navigation()
            return

        self.actions_menu.popup(
            self.actions_btn.mapToGlobal(
                QPoint(0, self.actions_btn.height())
            )
        )

    def sync_visibility(self):
        self.proxy.set_excluded_apps(self.settings.get_exclusions())
        self.proxy.set_hidden_installations(
            self.settings.get_hidden_installations()
        )
        self._update_update_only_action_text()

    def _ensure_provider_columns(self):
        providers = []
        names = []
        for provider in getattr(self.scraper, "providers", []):
            name = getattr(provider, "name", None)
            if name and name not in names:
                names.append(name)
                providers.append(provider)

        labels = {
            p.name: p.label for p in providers
            if isinstance(getattr(p, "label", None), str)
        }
        torrent = {
            p.name: p.is_torrent for p in providers
            if isinstance(getattr(p, "is_torrent", None), bool)
        }
        if (
            names != self.model.provider_columns
            or any(
                self.model.provider_labels.get(n) != l
                for n, l in labels.items()
            )
            or torrent != self.model.provider_torrent
        ):
            self.model.set_provider_columns(providers)
        self.adjust_column_widths()

    def _sources_locked(self):
        """Refuse toute modification des sources pendant une vérification."""
        if self._active_worker is None:
            return False
        QMessageBox.information(
            self,
            "Sources",
            "Termine ou annule la vérification en cours "
            "avant de modifier les sources.",
        )
        return True

    def manage_sources(self):
        if self._sources_locked():
            return
        dialog = SourcesDialog(self.settings, self)
        dialog.sources_changed.connect(self.apply_sources)
        dialog.exec()

    def _show_header_menu(self, point):
        column = self.table.horizontalHeader().logicalIndexAt(point)
        menu = QMenu(self)
        providers = list(self.model.provider_range())

        if column in providers:
            name = self.model.provider_columns[
                column - len(self.model.BASE_HEADERS)
            ]
            label = self.model.provider_labels.get(name) or name
            builtin = name in builtin_names()
            text = (
                f"Masquer la source « {label} »"
                if builtin
                else f"Supprimer la colonne « {label} »"
            )
            menu.addAction(text).triggered.connect(
                lambda: self._remove_source_column(name, label, builtin)
            )
            menu.addSeparator()

        menu.addAction("Gérer les sources…").triggered.connect(
            self.manage_sources
        )
        menu.exec(self.table.horizontalHeader().mapToGlobal(point))

    def _remove_source_column(self, name, label, builtin):
        if self._sources_locked():
            return
        if not builtin:
            answer = QMessageBox.question(
                self,
                "Supprimer la source",
                f"Supprimer la source « {label} » ?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        try:
            self.settings.remove_source(name)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(
                self, "Sources", f"Modification impossible : {exc}"
            )
            return
        self.apply_sources()

    def apply_sources(self):
        """Applique la configuration des sources aux colonnes et au scraper."""
        if self._sources_locked():
            return
        self.scraper.providers = build_providers(
            self.settings.get_sources_config()
        )
        self._ensure_provider_columns()
        self.source_status.set_providers(self.scraper.providers)
        self.load_cache_only()
        message = (
            "Sources mises à jour. Lance « Vérifier les versions » "
            "pour remplir une nouvelle colonne."
        )
        self.status_line.setText(message)
        self.log_panel.append(f"[SOURCES] {message}")

    def init_load(self):
        """Charge le cache, sans scanner ni rechercher de versions."""
        self._ensure_provider_columns()
        self.load_cache_only()

    def load_cache_only(self):
        """Réindexe le cache en mémoire sans le réécrire."""
        cached = index_cache(self.cache.load())
        rows = [
            row for row in cached.values()
            if isinstance(row, dict) and row.get("path")
        ]

        self.table.setSortingEnabled(False)
        self.model.reset()
        self.model.add_rows(rows)
        self.table.setSortingEnabled(True)

        self.progress.hide()
        self.status_line.show()

        if rows:
            self.status_line.setText(
                f"{len(rows)} installations chargées depuis le cache. "
                "Aucune version revérifiée à ce lancement."
            )
        else:
            self.status_line.setText(
                "Aucun inventaire en cache. "
                "Options → Rescanner les applications pour commencer."
            )

        self.log_panel.append(
            f"[CACHE] {len(rows)} installations chargées ; "
            "aucun scan automatique."
        )
        self._update_update_only_action_text()
        self.adjust_column_widths()

    def toggle_log(self):
        """Ouvre le journal (toujours ré-attaché à droite) ou le masque."""
        dock = self.log_dock
        if dock.isHidden():
            if dock.isFloating():
                dock.setFloating(False)
            if self.dockWidgetArea(dock) == Qt.DockWidgetArea.NoDockWidgetArea:
                self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
            dock.show()
            self.resizeDocks(
                [dock], [self._log_panel_width()], Qt.Orientation.Horizontal
            )
        else:
            self._remember_log_width()
            dock.hide()
        self._sync_log_button(not dock.isHidden())

    def _toggle_log_floating(self):
        self.log_dock.setFloating(not self.log_dock.isFloating())

    def _log_panel_width(self):
        return self.settings.get_ui_option("log_panel_width")

    def _remember_log_width(self):
        """Persiste la largeur du journal rattaché (borné par les réglages)."""
        dock = self.log_dock
        width = dock.width()
        if dock.isFloating() or width < theme.LOG_PANEL_MIN_WIDTH:
            return
        if width == self._log_panel_width():
            return
        try:
            self.settings.set_ui_option("log_panel_width", int(width))
        except (OSError, ValueError) as exc:
            logging.error("Largeur du journal non enregistrée : %s", exc)

    def _count_updates(self):
        return sum(
            bool(row.get("has_update"))
            for row in self.model.rows
            if not self.proxy.is_hidden_row(row)
        )

    def _update_update_only_action_text(self):
        state = "activé" if self.proxy.is_update_only() else "désactivé"
        count = self._count_updates()
        self.action_toggle_update_only.setText(
            f"Mises à jour uniquement : {state} ({count})"
        )
        compact_count = sum(
            bool(row.get("has_update"))
            and row.get("best_update") is not None
            for row in self.model.rows
            if not self.proxy.is_hidden_row(row)
        )
        self.view_compact_btn.setText(f"Vue compacte ({compact_count})")
        self.view_compact_btn.setAccessibleName(
            f"Vue compacte : {compact_count} mises à jour"
        )

    def is_compact(self):
        return self._view_mode == "compact"

    def set_view_mode(self, mode: str, *, persist=True):
        """Bascule entre vue standard et vue compacte (MAJ uniquement)."""
        if mode not in ("standard", "compact"):
            raise ValueError(f"Mode d'affichage inconnu : {mode!r}")

        compact = mode == "compact"
        was_compact = self.is_compact()

        if compact and not was_compact:
            self._previous_update_only = self.proxy.is_update_only()
            self.proxy.set_update_only(True)
        elif not compact and was_compact:
            if self._previous_update_only is not None:
                self.proxy.set_update_only(self._previous_update_only)
            self._previous_update_only = None

        self._view_mode = mode
        self.provider_delegate.compact = compact
        self.proxy.set_require_best(compact)
        self.table.horizontalHeader().compact = compact
        self.table.horizontalHeader().viewport().update()
        self.action_toggle_update_only.setEnabled(not compact)
        self._sync_legend()
        self.table.verticalHeader().setDefaultSectionSize(
            theme.COMPACT_ROW_HEIGHT if compact else theme.ROW_HEIGHT
        )

        for control, checked in (
            (self.view_standard_btn, not compact),
            (self.view_compact_btn, compact),
            (self.action_compact_view, compact),
        ):
            blocked = control.blockSignals(True)
            control.setChecked(checked)
            control.blockSignals(blocked)

        self.adjust_column_widths()
        self._update_update_only_action_text()
        self._update_empty_state()
        self.table.viewport().update()

        if persist:
            try:
                self.settings.set_view_mode(mode)
            except (OSError, ValueError) as exc:
                logging.error("Mode d'affichage non enregistré : %s", exc)
                self.log_panel.append(
                    f"[AFFICHAGE] Préférence non enregistrée : {exc}"
                )

    def _update_empty_state(self, *args):
        self.empty_overlay.setVisible(
            self.is_compact() and self.proxy.rowCount() == 0
        )

    def _toggle_update_only_from_menu(self):
        self.proxy.set_update_only(not self.proxy.is_update_only())
        self._update_update_only_action_text()

    def _busy(self):
        if self._active_worker is not None:
            self.log_panel.append(
                "[TRAITEMENT] Une vérification est déjà en cours."
            )
            return True
        return False

    def _cancel_worker(self):
        """Demande l'arrêt ; le lot en cours se termine avant de s'arrêter."""
        worker = self._active_worker
        if worker is None or not hasattr(worker, "cancel"):
            return

        worker.cancel()
        self.cancel_btn.setEnabled(False)
        self.status_line.setText(
            "Annulation demandée : fin de l'application en cours…"
        )
        self.log_panel.append("[TRAITEMENT] Annulation demandée.")

    def _start_worker(self, worker):
        self._active_worker = worker
        self.scan_match_btn.setEnabled(False)
        self.cancel_btn.setEnabled(hasattr(worker, "cancel"))
        self.cancel_btn.setVisible(True)

        for action in (
            self.action_refresh,
            self.action_check_updates,
            self.action_clear_cache,
            self.action_manage_sources,
        ):
            action.setEnabled(False)

        self.progress.setValue(0)
        self.progress.show()
        self.status_line.show()
        worker.progress.connect(self.on_progress)
        worker.finished.connect(self._worker_finished)
        worker.start()

    def _worker_finished(self):
        worker = self._active_worker
        self._active_worker = None
        self.scan_match_btn.setEnabled(True)
        self.cancel_btn.setVisible(False)

        for action in (
            self.action_refresh,
            self.action_check_updates,
            self.action_clear_cache,
            self.action_manage_sources,
        ):
            action.setEnabled(True)

        was_cancelled = bool(getattr(worker, "cancelled", False))
        self.progress.hide()
        self.status_line.show()
        self.status_line.setText(
            "Traitement annulé. Les applications déjà vérifiées "
            "sont conservées dans le cache."
            if was_cancelled
            else "Traitement terminé. Consulter le journal "
            "pour les éventuelles erreurs."
        )
        self.table.setSortingEnabled(True)
        self._update_update_only_action_text()
        self.adjust_column_widths()

        if worker is not None:
            worker.deleteLater()

    def refresh(self, force=False):
        """Rescan local demandé explicitement par l'utilisateur."""
        if self._busy():
            return

        self._ensure_provider_columns()
        self.model.reset()
        self.table.setSortingEnabled(False)

        worker = ScanWorker(
            self.scanner, self.scraper, self.cache, force=force
        )
        worker.item_done.connect(self.on_item_done)
        worker.done.connect(self.on_done)
        self._start_worker(worker)

    def refresh_updates_only(self):
        """Recherche distante sur l'inventaire, sans scan du dossier."""
        if self._busy():
            return

        if not self.model.rows:
            QMessageBox.information(
                self,
                "Inventaire vide",
                "Lance d'abord un inventaire depuis "
                "Options → Rescanner les applications.",
            )
            return

        worker = UpdateWorker(
            self.scraper, self.cache, self.model.rows
        )
        worker.row_update.connect(self.on_row_update)
        worker.done.connect(self.on_updates_done)
        self._start_worker(worker)

    def _update_single_row(self, source_row):
        if self._busy() or not 0 <= source_row < len(self.model.rows):
            return

        worker = UpdateWorker(
            self.scraper,
            self.cache,
            [self.model.rows[source_row]],
        )
        worker.row_update.connect(self.on_row_update)
        worker.done.connect(self.on_updates_done)
        self._start_worker(worker)

    def on_item_done(self, app):
        self.model.add_rows([app])
        self._update_update_only_action_text()

    def on_done(self, data):
        self.log_panel.append(
            f"[SCAN] Fin : {len(self.model.rows)} installations"
        )

    def on_updates_done(self):
        self.log_panel.append("[VÉRIFICATION] Traitement terminé")

    def on_row_update(self, row_index, updated):
        try:
            key = installation_id(updated)
        except ValueError:
            logging.error("Résultat sans identité d'installation")
            return

        for position, row in enumerate(self.model.rows):
            try:
                if installation_id(row) == key:
                    self.model.update_row(position, updated)
                    self._update_update_only_action_text()
                    return
            except ValueError:
                continue

    def on_progress(self, message, value, current, total):
        self.progress.setValue(value)
        self.status_line.setText(f"{message} — {current}/{total}")
        self.log_panel.append(message)

    def clear_cache(self):
        if self._busy():
            return

        answer = QMessageBox.question(
            self,
            "Vider le cache",
            "Supprimer le cache de recherche ?\n"
            "Aucun scan ne sera lancé automatiquement.\n"
            "Les masquages et réglages seront conservés.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return

        try:
            self.cache.clear()
        except OSError as exc:
            QMessageBox.warning(self, "Cache non supprimé", str(exc))
            return

        self.load_cache_only()

    def exclude_row(self, source_row):
        if not 0 <= source_row < len(self.model.rows):
            return

        try:
            self.settings.hide_installation(
                self.model.rows[source_row]
            )
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Masquage impossible", str(exc))
            return

        self.sync_visibility()

    def _hide_index(self, index):
        self.exclude_row(self.proxy.mapToSource(index).row())

    def _open_application(self, index):
        row = self.model.rows[self.proxy.mapToSource(index).row()]
        self.about_handler.fallback_open_app(
            str(row.get("name") or ""),
            str(row.get("path") or ""),
        )

    def open_external(self, url):
        """Ouvre une page source, sur sa zone de téléchargement si activé."""
        validated = safe_link(url, allow_magnet=True)
        if not validated:
            return
        try:
            web = urlsplit(validated).scheme in {"http", "https"}
        except ValueError:
            web = False
        if web and self.settings.get_ui_option("open_links_at_download"):
            self._resolve_then_open(validated)
        else:
            self._open_url(validated)

    def _resolve_then_open(self, url):
        if self._pending_opens == 0:
            self._status_before_open = self.status_line.text()
        self._pending_opens += 1
        self.status_line.setText("Ouverture…")
        worker = LinkResolveWorker(url)
        worker.resolved.connect(self._link_resolved)
        worker.start_detached()

    def _link_resolved(self, origin, target):
        self._pending_opens = max(0, self._pending_opens - 1)
        if self._pending_opens == 0 and self.status_line.text() == "Ouverture…":
            self.status_line.setText(self._status_before_open)
        self._open_url(target, fallback=origin)

    @staticmethod
    def _open_url(url, fallback=None):
        """Ouvre l'URL telle quelle (octets préservés, jamais re-sérialisée)."""
        qurl = QUrl.fromEncoded(url.encode("utf-8"))
        if not qurl.isValid():
            base = fallback or url
            qurl = QUrl.fromEncoded(base.encode("utf-8"))
            if not qurl.isValid():
                qurl = QUrl(base)
        QDesktopServices.openUrl(qurl)

    def _open_link(self, url):
        self.open_external(url)

    def _on_delegate_torrent_clicked(self, index):
        if self._busy() or not index.isValid():
            return

        source = self.proxy.mapToSource(index)
        if not 0 <= source.row() < len(self.model.rows):
            return

        row = self.model.rows[source.row()]
        provider = (row.get("by_provider") or {}).get("torrentmac") or {}
        page_url = provider.get("update_url")

        if not page_url:
            QMessageBox.information(
                self,
                "TorrentMac",
                "Aucune page TorrentMac associée à cette installation. "
                "Lance Vérifier les versions.",
            )
            return

        destination = (
            Path(__file__).resolve().parents[2]
            / "data" / "downloads" / "torrents"
        )
        self.log_panel.append(
            "[TORRENT] Lecture de la page TorrentMac sélectionnée : "
            + str(row.get("display_name") or row.get("name") or "")
        )
        worker = TorrentDownloadWorker(page_url, destination)
        worker.downloaded.connect(self._torrent_download_ready)
        worker.failed.connect(self._torrent_download_failed)
        self._start_worker(worker)

    def _show_row_menu(self, point):
        index = self.table.indexAt(point)
        if not index.isValid():
            return

        source_row = self.proxy.mapToSource(index).row()
        row = self.model.rows[source_row]
        menu = QMenu(self)

        verify = QAction("Revérifier cette installation", menu)
        verify.setEnabled(self._active_worker is None)
        verify.triggered.connect(
            lambda: self._update_single_row(source_row)
        )
        menu.addAction(verify)

        hide = menu.addAction("Ignorer les mises à jour")
        hide.triggered.connect(lambda: self.exclude_row(source_row))

        show = menu.addAction("Ouvrir le dossier parent")
        path = str(row.get("path") or "")
        show.setEnabled(bool(path))
        show.triggered.connect(
            lambda: QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(Path(path).parent))
            )
        )
        menu.exec(self.table.viewport().mapToGlobal(point))

    APP_COLUMN_MIN = 380

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if getattr(self, "model", None) is not None:
            self.adjust_column_widths()

    def adjust_column_widths(self):
        if self.model.columnCount() < 3:
            return

        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)

        if self.is_compact():
            for column in range(self.model.columnCount()):
                self.table.setColumnHidden(column, column != 1)
            header.setSectionResizeMode(1, QHeaderView.Stretch)
            return

        # L'icône est dessinée dans la colonne Application : colonne 0 masquée.
        self.table.setColumnHidden(0, True)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setColumnHidden(2, True)
        self.table.setColumnHidden(self.model.official_column, True)

        # La colonne Application garde une largeur lisible : les sources
        # se partagent le reste, entre 120 et 175 px chacune.
        providers = list(self.model.provider_range())
        if providers:
            available = self.table.viewport().width() - 125
            share = (available - self.APP_COLUMN_MIN) // len(providers)
            provider_width = max(120, min(175, share))
        for column in providers:
            self.table.setColumnHidden(column, False)
            header.setSectionResizeMode(column, QHeaderView.Fixed)
            self.table.setColumnWidth(column, provider_width)

        column = self.model.torrent_column
        self.table.setColumnHidden(column, False)
        header.setSectionResizeMode(column, QHeaderView.Fixed)
        self.table.setColumnWidth(column, 125)

    def closeEvent(self, event):
        if not self.log_dock.isHidden():
            self._remember_log_width()
        worker = self._active_worker
        if worker is not None:
            if not hasattr(worker, "cancel"):
                QMessageBox.information(
                    self,
                    "Téléchargement en cours",
                    "Attends la fin du téléchargement avant de fermer.",
                )
                event.ignore()
                return

            answer = QMessageBox.question(
                self,
                "Vérification en cours",
                "Annuler la vérification et fermer ?\n"
                "Les applications déjà vérifiées sont conservées.",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                event.ignore()
                return

            # L'application en cours se termine : au plus quelques secondes.
            self.setEnabled(False)
            worker.cancel()
            worker.wait()

        super().closeEvent(event)

    def _torrent_download_ready(self, filename):
        path = Path(filename)
        self.log_panel.append(f"[TORRENT] Fichier enregistré : {path.name}")
        opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        if not opened:
            QMessageBox.warning(
                self,
                "Ouverture impossible",
                "Le torrent a été téléchargé, mais macOS n'a pas accepté "
                "son ouverture. Vérifie l'application associée aux .torrent.\n\n"
                + str(path),
            )

    def _torrent_download_failed(self, message):
        self.log_panel.append("[TORRENT] Échec : " + message)
        QMessageBox.warning(self, "Téléchargement TorrentMac", message)
