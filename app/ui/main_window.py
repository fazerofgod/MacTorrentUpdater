"""Fenêtre principale avec démarrage sur cache et recherches explicites."""

import copy
import logging
import os
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit

from PySide6.QtCore import (
    QPersistentModelIndex,
    QPoint,
    QSize,
    QThread,
    QTimer,
    Qt,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QDesktopServices,
    QFont,
    QGuiApplication,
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

from app.core.app_scanner import read_app
from app.core.aria2_client import find_aria2c, invalidate_aria2_cache
from app.core.installation_identity import index_cache, installation_id
from app.core.settings_manager import SettingsManager
from app.core.sources import build_providers, builtin_names
from app.ui.main_window_parts.about_handler import AboutHandler
from app.ui.main_window_parts.exclusions import ExclusionsController
from app.ui.main_window_parts.mirrored import MirroredDelegates
from app.ui.main_window_parts.mode_controller import ModeController
from app.ui.main_window_parts.search_controller import SearchController
from app.ui.main_window_parts.table_handlers import TableController
from app.ui.main_window_parts.uninstall_controller import UninstallController
from app.ui.main_window_parts.language import apply_language
from app.ui.i18n import t
from app.ui.main_window_parts.view_factory import build_main_window_ui
from app.ui import install_worker as install_worker_module
from app.ui.aria2_install_worker import Aria2InstallWorker
from app.ui.display_order import DisplayOrder, visible_installation_ids
from app.ui.install_manager import InstallManager
from app.ui.install_worker import log_stage_name, purge_stale_work
from app.ui.log_events import LogBuffer, LogEvent, QtLogHandler
from app.ui.notify import notify_async
from app.ui.sources_dialog import SourcesDialog
from app.ui.provider_cell_delegate import ProviderCellDelegate
from app.ui.row_key import is_search_key
from app.ui import icons, theme
from app.ui.table_model import safe_link, source_menu_entries
from app.ui.workers import (
    REMOTE_FIELDS,
    LinkResolveWorker,
    ScanWorker,
    UpdateWorker,
)


# Type réel du worker d'installation d'aria2 (le nom du module peut être
# remplacé par une fabrique en test : isinstance exige un type).
_ARIA2_WORKER_TYPE = Aria2InstallWorker

# Attente maximale de l'arrêt des workers à la fermeture (ms), échéance
# GLOBALE partagée par le worker de vérification et les installations.
CLOSE_WAIT_MS = 5000

# Délai de regroupement de la publication de l'ordre d'affichage (ms).
ORDER_PUBLISH_DELAY_MS = 50

# Durée d'affichage de l'échec d'une installation sur sa ligne (ms).
INSTALL_ERROR_MS = 8000
# Longueur maximale du message court d'échec affiché sur la ligne.
SHORT_ERROR_MAX = 48

# Champs LOCAUX relus d'une application après installation. `latest_version`
# et `update_url` (remis à None par `read_app`) sont des champs distants :
# jamais écrasés ici.
LOCAL_FIELDS = (
    "name",
    "display_name",
    "bundle_id",
    "version",
    "build_version",
    "sparkle_feed_url",
    "source_hint",
    "icon",
    "icon_path",
    "path",
    "installation_id",
    "app_id",
)


class MainWindow(QMainWindow):
    # Résultat d'une sonde aria2c faite hors thread UI : (rappel, chemin).
    _aria2_probed = Signal(object, object)

    def __init__(self, scanner, scraper, cache_manager):
        super().__init__()
        self.scanner = scanner
        self.scraper = scraper
        self.cache = cache_manager
        self.uninstaller = UninstallController(self)
        self.settings = SettingsManager("data/settings.json")
        self.scraper.providers = build_providers(
            self.settings.get_sources_config()
        )
        # Worker de scan, de vérification ou d'installation d'aria2 (un seul
        # à la fois). Les mises à jour d'applications n'y passent JAMAIS :
        # elles sont gérées en parallèle par `self.install_manager`.
        self._active_worker = None
        # Installations réussies de cette session, jusqu'à la fin du
        # prochain scan/vérification : leurs champs locaux font foi.
        self._recent_installs = set()
        # Copie immuable (lisible depuis les threads de travail) des
        # installations protégées : en cours, en file ou récentes.
        self._protected_snapshot = frozenset()
        # Lignes protégées recopiées avant la remise à zéro d'un scan complet.
        self._scan_protected = None
        # Messages déjà journalisés par les événements d'une installation
        # (évite les doublons avec les signaux installed/failed/cancelled).
        self._install_seen = {}
        # Bilan du lot d'installations en cours.
        self._install_batch = {"installed": 0, "failed": 0, "cancelled": 0}
        self._log_handler = None
        self._last_install_failure = None
        # aria2 : dernier chemin connu, sonde déjà faite, question déjà
        # posée au démarrage, sonde du menu en cours, plage de la barre.
        self._aria2_path = None
        self._aria2_checked = False
        self._aria2_prompted = False
        self._aria2_probe_pending = False
        # Clic « Mettre à jour » reçu avant la réponse de la sonde de
        # démarrage : rejoué quand elle répond (jamais de sonde synchrone).
        self._deferred_update = None
        self._update_probe_pending = False
        # Question de démarrage non posée car un traitement était en cours :
        # la vérification est relancée à la fin du traitement.
        self._aria2_prompt_skipped = False
        self._progress_range = (0, 100)
        # Clés des lignes provisoires ajoutées pendant un scan complet
        # (None hors scan).
        self._scan_placeholders = None
        self._view_mode = "standard"
        self._previous_update_only = None
        self._pending_opens = 0
        self._status_before_open = ""
        self._show_legend = self.settings.get_ui_option("show_legend")

        build_main_window_ui(self)

        self._setup_logging()
        self.about_handler = AboutHandler(self.log_panel, log=self._log)
        self.exclusions_controller = ExclusionsController(self)
        self.table_controller = TableController(self)

        # Vues de résultats : {QTableView: (proxy, modèle source)}.
        self._result_views = {self.table: (self.proxy, self.model)}
        # Mode Search : page, vue enregistrée ci-dessus, bascule Updates/Search.
        self.search_controller = SearchController(self)
        self.mode_controller = ModeController(self)

        self.provider_delegate = ProviderCellDelegate(self.table)
        self.table.setItemDelegate(self.provider_delegate)
        self.provider_delegate.application_clicked.connect(
            self._open_application
        )
        self.provider_delegate.hide_requested.connect(self._hide_index)
        self.provider_delegate.update_clicked.connect(
            self._on_delegate_update_clicked
        )
        self.provider_delegate.link_requested.connect(self.open_external)
        self.provider_delegate.source_menu_requested.connect(
            self._show_source_menu
        )

        self._configure_view()
        self._connect_actions()
        self._setup_install_manager()
        self._setup_display_order()
        self.sync_visibility()
        self._apply_ui_options()
        self._apply_parallel_choices()
        self.set_view_mode(self.settings.get_view_mode(), persist=False)
        self.mode_controller.restore()
        apply_language(self, self.settings.get_ui_option("language"), save=False)
        QTimer.singleShot(0, self.init_load)
        self._purge_stale_downloads()
        self._aria2_probed.connect(self._on_aria2_probed)
        self._schedule_aria2_check()

    @staticmethod
    def _downloads_dir() -> Path:
        # Absolu (aria2, installeur) ; dossier courant fixé par app.core.paths.
        return Path.cwd() / "data" / "downloads"

    def _purge_stale_downloads(self):
        """Purge hors thread UI les restes d'installations interrompues."""
        work_root = self._downloads_dir() / "work"

        def task():
            try:
                purge_stale_work(work_root)
            except Exception:  # noqa: BLE001 - nettoyage au mieux
                logging.exception("Purge des téléchargements obsolètes")

        threading.Thread(
            target=task, name="purge-stale-work", daemon=True
        ).start()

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
            "Interrompre la vérification en cours (les applications déjà "
            "traitées sont conservées) ou, sinon, les mises à jour en cours"
        )
        self.cancel_btn.setAccessibleName("Annuler le traitement en cours")
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(self._cancel_worker)

        search_layout = self._containing_layout(
            self.centralWidget().layout(), self.search
        )
        if search_layout is not None:
            search_layout.addWidget(self.scan_match_btn)
            search_layout.addWidget(self.cancel_btn)
            # Mode Search : seul « Annuler » reste dans cette barre.
            search_layout.setAlignment(self.cancel_btn, Qt.AlignRight)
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
        searching = self.mode_controller.in_search
        # Contrôles d'inventaire : masqués en Search ; bascule de mode et
        # contrôles de vue masqués sur la page des exclusions.
        self.scan_match_btn.setVisible(not excluded and not searching)
        self.segmented.setVisible(not excluded and not searching)
        self.mode_segmented.setVisible(not excluded)
        self.search.setVisible(not searching)
        # Mode Search : ni message d'inventaire/cache ni barre de la fenêtre
        # (la page a les siens) ; rétablis à l'identique en revenant.
        self.status_line.set_suppressed(searching)
        self.progress.set_suppressed(searching)
        self._sync_legend()

        side = theme.ICON_BUTTON_SIZE
        if excluded:
            self.actions_btn.setProperty("iconButton", False)
            self.actions_btn.setIcon(QIcon())
            self.actions_btn.setText(t("← Retour à l’inventaire"))
            self.actions_btn.setToolButtonStyle(Qt.ToolButtonTextOnly)
            self.actions_btn.setToolTip(t("Retour à l’inventaire"))
            self.actions_btn.setMinimumSize(0, side)
            self.actions_btn.setMaximumSize(260, side)
        else:
            self.actions_btn.setProperty("iconButton", True)
            self.actions_btn.setText("")
            self.actions_btn.setIcon(icons.menu_icon())
            self.actions_btn.setToolButtonStyle(Qt.ToolButtonIconOnly)
            self.actions_btn.setToolTip(t("Options"))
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
        text = t("Masquer le journal" if visible else "Afficher le journal")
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
        self.action_install_aria2.triggered.connect(
            self.install_aria2_from_menu
        )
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
            self._log(
                "WARN",
                f"Préférence non enregistrée : {exc}",
                stage="affichage",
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
            self._show_legend
            and not self.is_compact()
            and not self.mode_controller.in_search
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
        self._schedule_order_publish()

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
        """Refuse toute modification des sources pendant une vérification
        ou une mise à jour."""
        if self._active_worker is not None:
            QMessageBox.information(
                self,
                t("Sources"),
                t("Termine ou annule la vérification en cours "
                "avant de modifier les sources."),
            )
            return True
        if self.install_manager.active_keys():
            QMessageBox.information(
                self,
                t("Sources"),
                t("Termine ou annule les mises à jour en cours "
                "avant de modifier les sources."),
            )
            return True
        return False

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
                t("Masquer la source « {label} »", label=label)
                if builtin
                else t("Supprimer la colonne « {label} »", label=label)
            )
            menu.addAction(text).triggered.connect(
                lambda: self._remove_source_column(name, label, builtin)
            )
            menu.addSeparator()

        menu.addAction(t("Gérer les sources…")).triggered.connect(
            self.manage_sources
        )
        self._exec_menu(menu, self.table.horizontalHeader().mapToGlobal(point))

    def _remove_source_column(self, name, label, builtin):
        if self._sources_locked():
            return
        if not builtin:
            answer = QMessageBox.question(
                self,
                t("Supprimer la source"),
                t("Supprimer la source « {label} » ?", label=label),
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        try:
            self.settings.remove_source(name)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(
                self, t("Sources"),
                t("Modification impossible : {exc}", exc=exc),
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
        self._log("INFO", message, stage="sources")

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
                t("{n} installations chargées depuis le cache. "
                  "Aucune version revérifiée à ce lancement.", n=len(rows))
            )
        else:
            self.status_line.setText(
                t("Aucun inventaire en cache. "
                  "Options → Rescanner les applications pour commencer.")
            )

        self._log(
            "INFO",
            f"{len(rows)} installations chargées ; aucun scan automatique.",
            stage="cache",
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
        state = t("activé" if self.proxy.is_update_only() else "désactivé")
        count = self._count_updates()
        self.action_toggle_update_only.setText(
            t("Mises à jour uniquement : {state} ({count})",
              state=state, count=count)
        )
        compact_count = sum(
            bool(row.get("has_update"))
            and row.get("best_update") is not None
            for row in self.model.rows
            if not self.proxy.is_hidden_row(row)
        )
        self.view_compact_btn.setText(
            t("Vue compacte ({n})", n=compact_count)
        )
        self.view_compact_btn.setAccessibleName(
            t("Vue compacte : {n} mises à jour", n=compact_count)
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
        self._schedule_order_publish()

        if persist:
            try:
                self.settings.set_view_mode(mode)
            except (OSError, ValueError) as exc:
                logging.error("Mode d'affichage non enregistré : %s", exc)
                self._log(
                    "WARN",
                    f"Préférence non enregistrée : {exc}",
                    stage="affichage",
                )

    def _update_empty_state(self, *args):
        self.empty_overlay.setVisible(
            self.is_compact() and self.proxy.rowCount() == 0
        )

    def _toggle_update_only_from_menu(self):
        self.proxy.set_update_only(not self.proxy.is_update_only())
        self._update_update_only_action_text()
        self._schedule_order_publish()

    def _busy(self):
        """Vrai si un worker de scan, de vérification ou d'aria2 tourne.

        Les installations d'applications (`install_manager`) n'en font pas
        partie : elles s'exécutent en parallèle d'un scan ou d'une vérification.
        """
        if self._active_worker is not None:
            self._log(
                "WARN",
                "Une vérification est déjà en cours.",
                stage="traitement",
            )
            return True
        return False

    def _cancel_worker(self):
        """Bouton « Annuler » : le worker de scan/vérification s'il tourne,
        sinon toutes les mises à jour en cours ou en attente.

        Le lot en cours d'un worker se termine avant son arrêt.
        """
        worker = self._active_worker
        if worker is not None and hasattr(worker, "cancel"):
            worker.cancel()
            self.cancel_btn.setEnabled(False)
            self.status_line.setText(t("Annulation demandée…"))
            self._log("INFO", "Annulation demandée.", stage="traitement")
            return
        if worker is None and self.install_manager.active_keys():
            self._cancel_installs()

    def _set_worker_actions_enabled(self, enabled):
        """Actions du menu interdites pendant qu'un worker de scan/vérification
        tourne ; sources et cache le sont aussi tant qu'une installation est
        en cours ou en attente (les modifier en cours de route est dangereux).
        """
        installs = bool(self.install_manager.active_keys())
        for action in (
            self.action_refresh,
            self.action_check_updates,
            self.action_install_aria2,
        ):
            action.setEnabled(enabled)
        for action in (self.action_clear_cache, self.action_manage_sources):
            action.setEnabled(enabled and not installs)

    def _start_worker(
        self, worker, progress_slot=None, *, indeterminate=False
    ):
        """Démarre `worker`. Un worker `own_ui` (recherche) affiche sa
        propre barre et son propre bouton Annuler : la barre, la ligne d'état
        et le bouton Annuler de la fenêtre restent inchangés."""
        own_ui = bool(getattr(worker, "own_ui", False))
        self._active_worker = worker
        self.scan_match_btn.setEnabled(False)
        self.cancel_btn.setEnabled(hasattr(worker, "cancel"))
        if not own_ui:
            self.cancel_btn.setVisible(True)

        self._set_worker_actions_enabled(False)

        if not own_ui:
            if indeterminate:
                self._progress_range = (
                    self.progress.minimum(),
                    self.progress.maximum(),
                )
                self.progress.setRange(0, 0)
            else:
                self.progress.setRange(0, 100)
                self.progress.setValue(0)
            self.progress.show()
            self.status_line.show()
        worker.progress.connect(progress_slot or self.on_progress)
        worker.finished.connect(self._worker_finished)
        self.search_controller.sync_busy()
        worker.start()

    def _worker_finished(self):
        worker = self._active_worker
        self._active_worker = None
        self.scan_match_btn.setEnabled(True)
        self.cancel_btn.setVisible(False)

        self._set_worker_actions_enabled(True)
        if self.progress.minimum() == 0 and self.progress.maximum() == 0:
            self.progress.setRange(*self._progress_range)

        # Plus de ligne d'analyse ; une ligne provisoire jamais complétée
        # (scan interrompu) disparaît. Les pilules des installations en
        # cours (parallèles) ne sont jamais touchées.
        delegate = self.provider_delegate
        for key in delegate.active_rows:
            if delegate.row_state(key) is None:
                delegate.deactivate_row(key)
        self._drop_placeholders()

        was_cancelled = bool(getattr(worker, "cancelled", False))
        if not getattr(worker, "own_ui", False):
            self.progress.hide()
            self.status_line.show()
            self.status_line.setText(
                self._cancelled_message(worker)
                if was_cancelled
                else t("Traitement terminé. Consulter le journal "
                       "pour les éventuelles erreurs.")
            )
        self.table.setSortingEnabled(True)
        self._update_update_only_action_text()
        self.adjust_column_widths()
        # Mode Search : bilan de la recherche, bouton « Rechercher » rendu.
        self.search_controller.worker_finished(worker)

        if worker is not None:
            worker.deleteLater()

        # Des installations tournent encore : la barre et le bouton Annuler
        # leur reviennent (agrégat), la ligne d'état du traitement est
        # remplacée.
        self._sync_cancel_button()
        self._refresh_install_summary()

        # La question d'aria2 du démarrage avait été sautée (traitement en
        # cours) : on la reprend, sauf après l'installation d'aria2 elle-même
        # (déjà traitée). `_aria2_prompted` empêche toute double question.
        if self._aria2_prompt_skipped and not isinstance(
            worker, _ARIA2_WORKER_TYPE
        ):
            self._aria2_prompt_skipped = False
            QTimer.singleShot(0, self._startup_aria2_check)

    @staticmethod
    def _cancelled_message(worker):
        """Message d'annulation adapté au type de worker interrompu."""
        if isinstance(worker, _ARIA2_WORKER_TYPE):
            return "Installation d'aria2 annulée."
        return (
            "Traitement annulé. Les applications déjà vérifiées "
            "sont conservées dans le cache."
        )

    def refresh(self, force=False):
        """Rescan local demandé explicitement par l'utilisateur."""
        if self._busy():
            return

        self._ensure_provider_columns()
        # Les installations en cours ou récentes font foi : leurs lignes
        # survivent à la remise à zéro (voir `_protected_rows`).
        protected = self._protected_rows()
        self.model.reset()
        if protected:
            self.model.add_rows(protected)
            self._log(
                "INFO",
                f"{len(protected)} ligne(s) en cours de mise à jour "
                "conservée(s) pendant le scan.",
                stage="scan",
            )
        self._scan_protected = {
            self._row_key(row): copy.deepcopy(row) for row in protected
        }
        self._scan_placeholders = set()
        self.table.setSortingEnabled(False)

        self._publish_display_order()
        worker = ScanWorker(
            self.scanner,
            self.scraper,
            self.cache,
            force=force,
            max_parallel=self._max_parallel(),
            order=self.display_order,
        )
        worker.row_started.connect(self.on_row_started)
        worker.item_done.connect(self.on_item_done)
        worker.done.connect(self.on_done)
        worker.log.connect(self._on_worker_log)
        self._start_worker(worker)

    def refresh_updates_only(self):
        """Recherche distante sur l'inventaire, sans scan du dossier."""
        if self._busy():
            return

        if not self.model.rows:
            QMessageBox.information(
                self,
                t("Inventaire vide"),
                t("Lance d'abord un inventaire depuis "
                "Options → Rescanner les applications."),
            )
            return

        self._publish_display_order()
        worker = UpdateWorker(
            self.scraper,
            self.cache,
            self.model.rows,
            max_parallel=self._max_parallel(),
            order=self.display_order,
            skip_ids=self._skip_ids,
        )
        worker.row_started.connect(self.on_row_started)
        worker.row_update.connect(self.on_row_update)
        worker.done.connect(self.on_updates_done)
        worker.log.connect(self._on_worker_log)
        self._start_worker(worker)

    def _max_parallel(self):
        return self.settings.get_ui_option("max_parallel_apps")

    def _lift_recent_protection(self, row):
        """Revérification explicite d'une installation récente : lève sa
        protection pour que le worker ne l'ignore pas silencieusement.

        Sans risque pour les champs locaux : la ligne a déjà été relue après
        l'installation (`_recheck_installed`) et le worker part de cette
        copie. Une installation encore active reste protégée.
        """
        key = self._row_key(row)
        if not key or key not in self._recent_installs:
            return
        if key in set(self.install_manager.active_keys()):
            return
        self._recent_installs.discard(key)
        self._update_protected_snapshot()
        self._log(
            "INFO",
            f"« {row.get('name') or '?'} » vient d'être mise à jour : "
            "revérification demandée, protection récente levée.",
            app=row.get("name"),
            stage="vérification",
            key=key,
        )

    def _update_single_row(self, source_row):
        if self._busy() or not 0 <= source_row < len(self.model.rows):
            return

        self._lift_recent_protection(self.model.rows[source_row])
        self._publish_display_order()
        worker = UpdateWorker(
            self.scraper,
            self.cache,
            [self.model.rows[source_row]],
            max_parallel=self._max_parallel(),
            order=self.display_order,
            skip_ids=self._skip_ids,
        )
        worker.row_started.connect(self.on_row_started)
        worker.row_update.connect(self.on_row_update)
        worker.done.connect(self.on_updates_done)
        worker.log.connect(self._on_worker_log)
        self._start_worker(worker)

    def _find_row(self, key):
        """Position source de l'installation `key` de l'inventaire, ou -1
        (une clé `search:` appartient à `search_controller.find_row`)."""
        if is_search_key(key):
            return -1
        for position, row in enumerate(self.model.rows):
            try:
                if installation_id(row) == key:
                    return position
            except ValueError:
                continue
        return -1

    def _drop_placeholders(self):
        """Retire les lignes provisoires jamais complétées par le scan."""
        keys = self._scan_placeholders
        self._scan_placeholders = None
        if not keys:
            return
        for position in range(len(self.model.rows) - 1, -1, -1):
            try:
                key = installation_id(self.model.rows[position])
            except ValueError:
                continue
            if key in keys:
                self.model.remove_row(position)
        self._update_update_only_action_text()

    def on_row_started(self, row):
        """Marque la ligne en cours ; en scan complet, l'affiche d'abord."""
        try:
            key = installation_id(row)
        except ValueError:
            return

        if key in self._protected_ids():
            # Mise à jour en cours ou récente : sa pilule d'installation reste
            # affichée, le scan ne la remplace pas par une ligne d'analyse.
            return

        if self._scan_placeholders is not None and self._find_row(key) < 0:
            self.model.add_rows([row])
            self._scan_placeholders.add(key)
        self.provider_delegate.activate_row(key)

    @staticmethod
    def _remote_fields(row):
        """Champs distants seuls (jamais version, chemin, identité ni
        `official_update`, calculé pour l'ancienne version locale)."""
        return {
            field: copy.deepcopy(row[field])
            for field in REMOTE_FIELDS
            if field in row
        }

    def on_item_done(self, app):
        try:
            key = installation_id(app)
        except ValueError:
            key = None

        position = self._find_row(key) if key is not None else -1

        if key is not None and key in self._protected_ids():
            # Ligne protégée : seuls les champs distants du scan sont
            # fusionnés ; ses champs locaux (installation) font foi. Une ligne
            # absente est rétablie en fin de scan (`_restore_protected_rows`).
            if position >= 0:
                self.model.update_row(position, self._remote_fields(app))
            self._update_update_only_action_text()
            return

        self.provider_delegate.deactivate_row(key)
        if position >= 0:
            self.model.update_row(position, app)
            if self._scan_placeholders is not None:
                self._scan_placeholders.discard(key)
        else:
            self.model.add_rows([app])
        self._update_update_only_action_text()

    def _restore_protected_rows(self):
        """Fin de scan : réinsère les lignes protégées que le scan n'a pas
        renvoyées (l'app est brièvement absente pendant l'échange)."""
        snapshot, self._scan_protected = self._scan_protected, None
        if not snapshot:
            return
        protected = self._protected_ids()
        missing = [
            row
            for key, row in snapshot.items()
            if key in protected and self._find_row(key) < 0
        ]
        if missing:
            self.model.add_rows(missing)
            self._update_update_only_action_text()

    def on_done(self, data):
        self._restore_protected_rows()
        self._reconcile_recent_installs()
        self._log(
            "INFO",
            f"Fin : {len(self.model.rows)} installations",
            stage="scan",
        )

    def on_updates_done(self):
        self._reconcile_recent_installs()
        self._log("INFO", "Traitement terminé", stage="vérification")

    def on_row_update(self, row_index, updated):
        try:
            key = installation_id(updated)
        except ValueError:
            logging.error("Résultat sans identité d'installation")
            return

        protected = key in self._protected_ids()
        if not protected:
            self.provider_delegate.deactivate_row(key)
        payload = self._remote_fields(updated) if protected else updated

        for position, row in enumerate(self.model.rows):
            try:
                if installation_id(row) == key:
                    self.model.update_row(position, payload)
                    self._update_update_only_action_text()
                    return
            except ValueError:
                continue

    def on_progress(self, message, value, current, total):
        # Le détail par application vient des événements des workers (journal).
        self.progress.setValue(value)
        self.status_line.setText(f"{message} — {current}/{total}")

    def clear_cache(self):
        if self._busy():
            return
        if self.install_manager.active_keys():
            QMessageBox.information(
                self,
                t("Vider le cache"),
                t("Termine ou annule les mises à jour en cours "
                "avant de vider le cache."),
            )
            return

        answer = QMessageBox.question(
            self,
            t("Vider le cache"),
            t("Supprimer le cache de recherche ?\n"
            "Aucun scan ne sera lancé automatiquement.\n"
            "Les masquages et réglages seront conservés."),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return

        try:
            self.cache.clear()
        except OSError as exc:
            QMessageBox.warning(self, t("Cache non supprimé"), str(exc))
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
            QMessageBox.warning(self, t("Masquage impossible"), str(exc))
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
        self.status_line.setText(t("Ouverture…"))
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

    # --- journal -----------------------------------------------------------

    def _setup_logging(self):
        """Tampon du journal, handler `logging` et copie du journal."""
        self.log_buffer = LogBuffer(self)
        self.log_buffer.batch_ready.connect(self.log_panel.append_events)
        self.log_title_bar.copy_requested.connect(self.log_panel.copy_all)
        root = logging.getLogger()
        # Une fenêtre précédente non fermée (tests) a pu laisser le sien :
        # jamais deux handlers Qt empilés.
        for handler in list(root.handlers):
            if isinstance(handler, QtLogHandler):
                root.removeHandler(handler)
        self._log_handler = QtLogHandler(self.log_buffer, logging.INFO)
        root.addHandler(self._log_handler)

    def _teardown_logging(self):
        handler, self._log_handler = self._log_handler, None
        if handler is not None:
            logging.getLogger().removeHandler(handler)
        self.log_buffer.stop()

    def _log(self, level, message, *, app=None, stage=None, key=None):
        """Journal structuré (niveau, application, étape, clé d'installation).

        Appelable depuis n'importe quel thread (dépôt dans le tampon) ; sur
        le thread de l'interface, le tampon est vidé aussitôt pour que le
        panneau soit à jour (ordre préservé avec les événements des workers).
        """
        self.log_buffer.emit(
            LogEvent(time.time(), level, app, stage, str(message), key)
        )
        if threading.current_thread() is threading.main_thread():
            self.log_buffer.flush()

    def _on_worker_log(self, event):
        """Événement riche d'un worker (reçu sur le thread de l'interface)."""
        self.log_buffer.emit(event)

    # --- ordre d'affichage (fenêtre glissante) -------------------------------

    def _setup_display_order(self):
        """Publie l'ordre visible du tableau pour les workers (regroupé)."""
        self.display_order = DisplayOrder()
        self._order_timer = QTimer(self)
        self._order_timer.setSingleShot(True)
        self._order_timer.setInterval(ORDER_PUBLISH_DELAY_MS)
        self._order_timer.timeout.connect(self._publish_display_order)
        for signal in (
            self.proxy.rowsInserted,
            self.proxy.rowsRemoved,
            self.proxy.modelReset,
            self.proxy.layoutChanged,
            self.table.horizontalHeader().sortIndicatorChanged,
            self.search.textChanged,
        ):
            signal.connect(self._schedule_order_publish)

    def _schedule_order_publish(self, *args):
        """Programme une publication ; les demandes rapprochées fusionnent."""
        if not self._order_timer.isActive():
            self._order_timer.start()

    def _publish_display_order(self):
        self._order_timer.stop()
        self.display_order.publish(
            visible_installation_ids(self.proxy, self.model)
        )

    # --- parallélisme (menu Options) -------------------------------------------

    PARALLEL_CHOICES = (
        ("max_parallel_updates", "parallel_updates_actions"),
        ("max_parallel_apps", "parallel_checks_actions"),
    )

    def _apply_parallel_choices(self):
        """Coche le choix courant et enregistre chaque nouveau choix."""
        for option, attribute in self.PARALLEL_CHOICES:
            actions = getattr(self, attribute)
            current = self.settings.get_ui_option(option)
            for value, action in actions.items():
                action.setChecked(value == current)
                action.triggered.connect(
                    lambda checked=False, o=option, v=value: (
                        self._on_parallel_choice(o, v)
                    )
                )

    def _on_parallel_choice(self, option, value):
        try:
            saved = self.settings.set_ui_option(option, value)
        except (OSError, ValueError) as exc:
            logging.error("Option %s non enregistrée : %s", option, exc)
            saved = False
        if not saved:
            self._log(
                "WARN",
                f"Préférence non enregistrée ({option} = {value}).",
                stage="affichage",
            )
            return
        if option == "max_parallel_updates":
            self._log(
                "INFO",
                f"Mises à jour simultanées : {value}.",
                stage="mise à jour",
            )
            self.install_manager.pump()
        else:
            self._log(
                "INFO",
                f"Vérifications simultanées : {value} (prochain traitement).",
                stage="vérification",
            )

    # --- mises à jour d'applications (en parallèle) ----------------------

    _row_key = staticmethod(ProviderCellDelegate._row_key)

    def _row_name(self, key):
        """Nom affiché de l'installation `key`.

        Une clé de recherche (`search:…`) ne s'affiche jamais : repli sur le
        nom mémorisé par l'installation, puis sur un libellé neutre.
        """
        if is_search_key(key):
            return (
                self.search_controller.row_name(key)
                or self.install_manager.display_name(key)
                or "application"
            )
        position = self._find_row(key) if key else -1
        if position >= 0:
            row = self.model.rows[position]
            name = str(row.get("display_name") or row.get("name") or "")
            if name:
                return name
        return str(key or "")

    def _resolve_view_row(self, view, index):
        """Résout `index` (proxy de `view`) : (modèle source, ligne, dict).

        `None` si la vue n'est pas enregistrée, l'index invalide ou hors
        bornes.
        """
        entry = self._result_views.get(view)
        if entry is None or not index.isValid():
            return None
        proxy, model = entry
        source = proxy.mapToSource(index)
        if not source.isValid() or not 0 <= source.row() < len(model.rows):
            return None
        return model, source.row(), model.rows[source.row()]

    def _on_delegate_update_clicked(self, index):
        """« Mettre à jour » du tableau principal (voir `_on_row_action`)."""
        self._on_row_action(self.table, index)

    def _on_row_action(self, view, index):
        """Action de ligne (colonne standard et zone de la vue compacte)."""
        resolved = self._resolve_view_row(view, index)
        if resolved is None:
            return

        row = resolved[2]
        action = row.get("update_action") or {}
        key = self._row_key(row)
        if row.get("install_key"):
            # Résultat de recherche plus récent qu'une application de
            # l'inventaire : chemin d'Updates (même clé, même ligne), avec la
            # page du résultat. Ligne d'inventaire disparue : installation
            # « search: » ordinaire.
            position = self._find_row(row["install_key"])
            if position >= 0:
                row, key = self.model.rows[position], row["install_key"]
            else:
                key = row.get("installation_id")
        searching = is_search_key(key)
        if not action.get("enabled"):
            QMessageBox.information(
                self,
                t("Installation" if searching else "Mise à jour"),
                t(str(
                    action.get("reason")
                    or (
                        "Installation impossible pour ce résultat."
                        if searching
                        else "Aucune mise à jour disponible."
                    )
                )),
            )
            return

        name = str(row.get("display_name") or row.get("name") or "")
        if key is None:
            self._log(
                "ERROR",
                "Chemin d'installation invalide : mise à jour impossible.",
                app=name,
                stage="mise à jour",
            )
            return

        if self.install_manager.is_active(key):
            # Double clic : jamais de seconde installation de la même ligne.
            self._log(
                "INFO",
                "Une mise à jour est déjà en cours ou en attente : "
                "clic ignoré.",
                app=name,
                stage="mise à jour",
                key=key,
            )
            if self._active_worker is None:
                self.status_line.show()
                self.status_line.setText(
                    f"Mise à jour de {name} déjà en cours."
                )
            return

        if self._aria2_for_update() is None:
            if not self._aria2_checked:
                self._defer_update_until_aria2_probed(index, view)
            else:
                self._offer_aria2_for_update()
            return

        self._log(
            "INFO",
            "installation depuis la recherche : une application identique "
            "déjà présente sera remplacée"
            if searching
            else "l'application existante sera remplacée",
            app=name,
            stage="mise à jour",
            key=key,
        )
        downloads = self._downloads_dir()
        accepted = self.install_manager.submit(
            key,
            copy.deepcopy(row),
            action["page_url"],
            torrents_dir=downloads / "torrents",
            work_root=downloads / "work",
            provider=action.get("provider") or "",
            torrent_id=action.get("torrent_id") or "",
        )
        self._update_protected_snapshot()
        if not accepted:
            self._log(
                "WARN",
                "Mise à jour non démarrée (déjà active ou fermeture "
                "en cours).",
                app=name,
                stage="mise à jour",
                key=key,
            )

    def _setup_install_manager(self):
        """Gestionnaire des mises à jour : un worker par application."""
        manager = InstallManager(
            max_parallel=self._max_parallel_updates,
            provider_resolver=lambda name: next(
                (
                    p for p in self.scraper.providers
                    if getattr(p, "name", None) == name
                ),
                None,
            ),
            parent=self,
        )
        self.install_manager = manager
        manager.queued.connect(self._on_install_queued)
        manager.started.connect(self._on_install_started)
        manager.stage_changed.connect(self._on_install_stage)
        manager.progress.connect(self._on_install_progress)
        manager.installed.connect(self._on_install_installed)
        manager.failed.connect(self._on_install_failed)
        manager.cancelled.connect(self._on_install_cancelled)
        manager.finished.connect(self._on_install_finished)
        manager.idle.connect(self._on_install_idle)
        manager.event.connect(self._on_install_event)

    def _max_parallel_updates(self):
        return self.settings.get_ui_option("max_parallel_updates")

    def _protected_ids(self):
        """Installations dont les champs locaux font foi : en cours, en file
        ou réussies depuis le dernier scan/vérification terminé."""
        # Les installations du mode Search (clés `search:`) n'appartiennent
        # pas à l'inventaire : jamais protégées ni relues.
        return {
            key for key in self.install_manager.active_keys()
            if not is_search_key(key)
        } | set(self._recent_installs)

    def _update_protected_snapshot(self):
        self._protected_snapshot = frozenset(self._protected_ids())

    def _skip_ids(self):
        """`skip_ids` des UpdateWorker. Appelé depuis leurs threads : lit une
        copie immuable (jamais les structures du manager, non thread-safe),
        rafraîchie à chaque changement d'état d'une installation."""
        return set(self._protected_snapshot)

    def _protected_rows(self):
        """Copies des lignes protégées du modèle (avant une remise à zéro)."""
        keys = self._protected_ids()
        if not keys:
            return []
        return [
            copy.deepcopy(row)
            for row in self.model.rows
            if self._row_key(row) in keys
        ]

    def _install_label(self, key, stage_key=None):
        """Libellé court d'étape (PROGRESS_LABELS du worker) pour la pilule."""
        labels = getattr(install_worker_module, "PROGRESS_LABELS", {})
        if stage_key is None:
            stage_key = (self.install_manager.state(key) or {}).get(
                "stage_key"
            )
        return labels.get(stage_key, "En cours")

    def _delegate_for(self, key):
        """Délégué (pastilles de progression) du tableau qui porte `key`."""
        if is_search_key(key):
            return self.search_page.delegate
        # Une ligne de recherche « Mettre à jour » partage la clé de
        # l'inventaire : la pastille s'affiche dans les deux vues.
        return MirroredDelegates(
            self.provider_delegate,
            self.search_page.delegate,
            wanted=lambda k: bool(
                self.search_page.model.positions_for_install_key(k)
            ),
        )

    def _on_install_queued(self, key):
        self._delegate_for(key).set_row_progress(key, None, "En attente…")
        self._update_protected_snapshot()
        self._sync_install_state()

    def _on_install_started(self, key):
        self._update_protected_snapshot()
        self._delegate_for(key).set_row_progress(
            key, 0.0, self._install_label(key)
        )
        self._sync_install_state()

    def _install_is_over(self, key):
        state = self.install_manager.state(key) or {}
        return state.get("status") in ("done", "failed", "cancelled")

    def _on_install_stage(self, key, stage_key, text):
        if self._install_is_over(key):
            return
        percent = (self.install_manager.state(key) or {}).get("percent", 0)
        self._delegate_for(key).set_row_progress(
            key, percent / 100, self._install_label(key, stage_key)
        )
        self._refresh_install_summary()

    def _on_install_progress(self, key, percent, label):
        if self._install_is_over(key):
            return
        self._delegate_for(key).set_row_progress(key, percent / 100, label)
        self._refresh_install_summary()

    def _on_install_event(self, key, app_name, level, stage_key, message):
        self._install_seen.setdefault(key, set()).add(message)
        self._log(
            level,
            message,
            app=app_name or self._row_name(key),
            stage=log_stage_name(stage_key),
            key=key,
        )

    def _on_install_installed(self, key, info):
        name = str(info.get("name") or "") or self._row_name(key)
        seen = self._install_seen.get(key, ())
        self._log(
            "INFO",
            f"installée : {info.get('path') or ''}",
            app=name,
            stage="installation",
            key=key,
        )
        for warning in info.get("warnings") or []:
            if warning not in seen:
                self._log(
                    "WARN",
                    f"Avertissement : {warning}",
                    app=name,
                    stage="installation",
                    key=key,
                )
        self._install_batch["installed"] += 1
        self._delegate_for(key).clear_row_progress(key)
        if is_search_key(key):
            # Nouvelle installation depuis la recherche : pastille « Installé »
            # sur sa ligne ; ni relecture, ni cache, ni protection (aucune
            # ligne d'inventaire n'est concernée).
            self.search_controller.mark_installed(key)
        else:
            self._recent_installs.add(key)
            self._update_protected_snapshot()
            self._recheck_installed(info, key)
            # Lignes de recherche mises à jour par ce même chemin.
            self.search_controller.mark_installed(key)
        self._refresh_install_summary()

    @staticmethod
    def _short_error(message):
        """Message court (une ligne de pilule) tiré du message d'échec."""
        text = str(message or "").strip()
        if text.startswith("Échec") and " : " in text:
            text = text.split(" : ", 1)[1]
        text = " ".join(text.split())
        if len(text) > SHORT_ERROR_MAX:
            text = text[: SHORT_ERROR_MAX - 1].rstrip() + "…"
        return text or "Erreur"

    def _on_install_failed(self, key, stage_key, message):
        name = self._row_name(key)
        short = self._short_error(message)
        self._delegate_for(key).set_row_error(key, short, INSTALL_ERROR_MS)
        self._install_batch["failed"] += 1
        if message not in self._install_seen.get(key, ()):
            self._log(
                "ERROR",
                message,
                app=name,
                stage=log_stage_name(stage_key) or "mise à jour",
                key=key,
            )
        # Notification non modale : ligne d'état (si aucun scan ne la
        # possède) et journal, jamais une boîte de dialogue par échec.
        verb = "Installation" if is_search_key(key) else "Mise à jour"
        self._last_install_failure = f"{verb} de {name} impossible : {short}"
        if self._active_worker is None:
            self.status_line.show()
            self.status_line.setText(self._last_install_failure)
        self.search_controller.notify(self._last_install_failure)
        self._update_protected_snapshot()

    def _on_install_cancelled(self, key):
        self._install_batch["cancelled"] += 1
        self._delegate_for(key).clear_row_progress(key)
        seen = self._install_seen.get(key, ())
        if not any("annulée" in message for message in seen):
            self._log(
                "WARN",
                "Mise à jour annulée.",
                app=self._row_name(key),
                stage="mise à jour",
                key=key,
            )
        self._update_protected_snapshot()
        self._refresh_install_summary()

    def _on_install_finished(self, key):
        delegate = self._delegate_for(key)
        if delegate.row_state(key) != "error":
            delegate.clear_row_progress(key)
        self._install_seen.pop(key, None)
        self.install_manager.forget(key)
        self._update_protected_snapshot()
        self._refresh_install_summary()

    @staticmethod
    def _batch_summary(batch):
        parts = []
        for field, singular, plural in (
            ("installed", "installée", "installées"),
            ("failed", "échec", "échecs"),
            ("cancelled", "annulée", "annulées"),
        ):
            count = batch.get(field, 0)
            if count:
                parts.append(f"{count} {singular if count == 1 else plural}")
        if not parts:
            return None
        return "Mises à jour terminées : " + ", ".join(parts) + "."

    def _on_install_idle(self):
        """Plus aucune installation en cours ni en attente."""
        batch = self._install_batch
        self._install_batch = {"installed": 0, "failed": 0, "cancelled": 0}
        summary = self._batch_summary(batch)
        if summary:
            self._log("INFO", summary, stage="mise à jour")
        self._set_worker_actions_enabled(self._active_worker is None)
        self._sync_cancel_button()
        if self._active_worker is not None:
            return
        self.progress.hide()
        if batch["failed"] == 1 and not batch["installed"] and not batch[
            "cancelled"
        ]:
            summary = getattr(self, "_last_install_failure", None) or summary
        if summary:
            self.status_line.show()
            self.status_line.setText(summary)
            self.search_controller.notify(summary)

    def _sync_install_state(self):
        """Actions du menu, bouton Annuler et agrégat après un changement."""
        self._set_worker_actions_enabled(self._active_worker is None)
        self._refresh_install_summary()

    def _sync_cancel_button(self):
        """Annuler : visible tant qu'un worker annulable ou une installation
        est actif. Pendant un worker, `_start_worker` en reste maître."""
        if self._active_worker is not None:
            return
        active = bool(self.install_manager.active_keys())
        self.cancel_btn.setVisible(active)
        self.cancel_btn.setEnabled(active)

    def _refresh_install_summary(self):
        """Barre et ligne d'état : agrégat des installations en cours.

        Un worker de scan/vérification/aria2 en possède la barre : les
        installations n'y touchent alors pas (pilules et journal seulement).
        """
        self._sync_cancel_button()
        if self._active_worker is not None:
            return
        manager = self.install_manager
        running = manager.running_keys()
        queued = manager.queued_keys()
        if not running and not queued:
            return
        percents = [
            int((manager.state(key) or {}).get("percent", 0))
            for key in running
        ]
        mean = round(sum(percents) / len(percents)) if percents else 0
        parts = [f"{len(running)} en cours"]
        if queued:
            parts.append(f"{len(queued)} en attente")
        text = f"Mises à jour : {', '.join(parts)} — {mean}%"
        failed = self._install_batch["failed"]
        if failed:
            text += f" — {failed} échec{'s' if failed > 1 else ''}"
        self.progress.setRange(0, 100)
        self.progress.setValue(mean)
        self.progress.show()
        self.status_line.show()
        self.status_line.setText(text)

    def _cancel_installs(self, key=None):
        """Annule une installation (`key`) ou toutes (file comprise)."""
        manager = self.install_manager
        keys = [key] if key else manager.active_keys()
        if not keys:
            return
        for target in keys:
            self._log(
                "WARN",
                "Annulation demandée.",
                app=self._row_name(target),
                stage="mise à jour",
                key=target,
            )
        manager.cancel(key)
        if self._active_worker is None:
            self.status_line.show()
            self.status_line.setText(t("Annulation des mises à jour demandée…"))

    # --- aria2 (installation via Homebrew) -------------------------------

    def _schedule_aria2_check(self):
        """Vérification d'aria2 au démarrage, une fois la fenêtre créée."""
        QTimer.singleShot(0, self._startup_aria2_check)

    def _startup_aria2_check(self):
        self._probe_aria2(self._on_startup_aria2_probe)

    def _probe_aria2(self, callback):
        """Cherche aria2c sur un thread daemon ; `callback(path|None)` est
        ensuite appelé sur le thread UI (signal en file d'attente)."""
        probe = find_aria2c  # résolu ici : remplaçable en test

        def task():
            try:
                path = probe()
            except Exception:  # noqa: BLE001 - sonde au mieux
                logging.exception("Recherche d'aria2c")
                path = None
            try:
                self._aria2_probed.emit(callback, path)
            except RuntimeError:  # fenêtre déjà détruite
                pass

        threading.Thread(target=task, name="aria2-probe", daemon=True).start()

    def _on_aria2_probed(self, callback, path):
        self._set_aria2(path)
        callback(self._aria2_path)

    def _set_aria2(self, path):
        self._aria2_path = Path(path) if path else None
        self._aria2_checked = True

    def _aria2_known(self):
        """Chemin d'aria2c encore valide d'après la dernière sonde, sans
        lancer de processus ; None si absent ou inconnu."""
        path = self._aria2_path
        if path is not None and path.is_file() and os.access(path, os.X_OK):
            return path
        return None

    def _aria2_for_update(self):
        """aria2c connu pour une mise à jour, sans aucune sonde synchrone
        (jusqu'à 2 s sur le thread UI). None si absent ou pas encore sondé
        (`_aria2_checked` les distingue) ; un résultat négatif est conservé
        pour la session une fois la sonde revenue."""
        return self._aria2_known()

    def _defer_update_until_aria2_probed(self, index, view=None):
        """Sonde d'aria2 hors thread UI, puis rejeu du clic sur la vue
        d'origine (inventaire par défaut, ou tableau de Search)."""
        # Le dernier clic gagne.
        self._deferred_update = (
            view if view is not None else self.table,
            QPersistentModelIndex(index),
        )
        if self._update_probe_pending:
            return
        self._update_probe_pending = True
        self._log("INFO", "Vérification d'aria2 en cours…", stage="aria2")
        self._probe_aria2(self._on_update_aria2_probe)

    def _on_update_aria2_probe(self, path):
        self._update_probe_pending = False
        deferred, self._deferred_update = self._deferred_update, None
        if deferred is None:
            return
        view, persistent = deferred
        entry = self._result_views.get(view)
        if entry is None or not persistent.isValid():
            return
        self._on_row_action(
            view, entry[0].index(persistent.row(), persistent.column())
        )

    def _on_startup_aria2_probe(self, path):
        if path is not None or self._aria2_prompted:
            return
        if self._active_worker is not None:
            self._log(
                "WARN",
                "aria2 est absent ; installation non proposée "
                "(traitement en cours).",
                stage="aria2",
            )
            self._aria2_prompt_skipped = True
            self._announce_aria2_missing()
            return
        self._aria2_prompted = True
        answer = QMessageBox.question(
            self,
            t("aria2 requis"),
            t("aria2 est nécessaire pour les mises à jour automatiques. "
            "Voulez-vous l'installer maintenant ?"),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if answer == QMessageBox.Yes:
            self._start_aria2_install()
        else:
            self._announce_aria2_missing()

    def _announce_aria2_missing(self):
        message = (
            "aria2 n'est pas installé : les mises à jour automatiques "
            "sont indisponibles. Menu ▸ Installer aria2."
        )
        self._log("WARN", message, stage="aria2")
        self.status_line.show()
        self.status_line.setText(message)

    def _offer_aria2_for_update(self):
        answer = QMessageBox.question(
            self,
            t("aria2 requis"),
            t("aria2 est nécessaire pour mettre à jour. "
            "L'installer maintenant ?"),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if answer == QMessageBox.Yes:
            self._start_aria2_install()
            return
        QMessageBox.information(
            self,
            t("Mises à jour indisponibles"),
            t("Les mises à jour automatiques sont indisponibles tant "
            "qu'aria2 n'est pas installé (menu ▸ Installer aria2)."),
        )

    def install_aria2_from_menu(self):
        """Entrée de menu : info si aria2 est présent, sinon installation."""
        if self._busy() or self._aria2_probe_pending:
            return
        path = self._aria2_known()
        if path is not None:
            self._show_aria2_present(path)
            return
        self._aria2_probe_pending = True
        self._probe_aria2(self._on_menu_aria2_probe)

    def _on_menu_aria2_probe(self, path):
        self._aria2_probe_pending = False
        if path is not None:
            self._show_aria2_present(path)
        else:
            self._start_aria2_install()

    def _show_aria2_present(self, path):
        QMessageBox.information(
            self, t("aria2"), f"aria2 est déjà installé ({path})."
        )

    def _start_aria2_install(self):
        if self._busy():
            return
        self._log(
            "INFO", "Installation d'aria2 via Homebrew…", stage="aria2"
        )
        worker = Aria2InstallWorker()
        worker.log.connect(self._on_aria2_log)
        worker.installed.connect(self._aria2_installed)
        worker.failed.connect(self._aria2_failed)
        self._start_worker(worker, self._on_aria2_progress, indeterminate=True)

    def _on_aria2_log(self, line):
        self._log("INFO", line, stage="aria2")

    def _on_aria2_progress(self, message, percent, current, total):
        self.status_line.setText(message)

    def _aria2_installed(self, path):
        invalidate_aria2_cache()
        self._set_aria2(path)
        self._log("INFO", f"aria2 installé : {path}", stage="aria2")
        message = (
            "aria2 est installé : les mises à jour automatiques sont "
            "disponibles."
        )
        notify_async("aria2 installé", message)
        QMessageBox.information(self, t("aria2 installé"), message)

    def _aria2_failed(self, message):
        self._log("ERROR", f"Échec : {message}", stage="aria2")
        QMessageBox.warning(
            self, t("Installation d'aria2 impossible"), message
        )

    def _recheck_installed(self, info, key=None):
        """Relit l'app installée et met sa ligne à jour (champs LOCAUX seuls).

        Fonctionne même pendant un scan, une vérification ou d'autres
        installations (aucun `_busy()`, aucun UpdateWorker) : version, chemin,
        identifiant, etc. sont relus ; `has_update` est recalculé par la
        préparation normale du modèle ; les champs distants restent intacts.
        Si l'identifiant change (nouveau chemin), la ligne est ré-identifiée.
        """
        name = str(info.get("name") or "") or None
        try:
            path = info["path"]
            fresh = read_app(Path(path))
            key = key or info.get("installation_id")
            position = self._find_row(key) if key else -1
            if position < 0:
                position = self._find_row_by_path(path)
            if position < 0:
                self._log(
                    "WARN",
                    "Ligne introuvable : relance une vérification.",
                    app=name,
                    stage="mise à jour",
                )
                return

            old_key = self._row_key(self.model.rows[position])
            local = {f: fresh[f] for f in LOCAL_FIELDS if f in fresh}
            self.model.update_row(position, local)
            row = self.model.rows[position]
            new_key = self._row_key(row)
            if new_key != old_key:
                self.provider_delegate.clear_row_progress(old_key)
            self._recent_installs.update(
                k for k in (key, old_key, new_key) if k
            )
            self._update_protected_snapshot()
            self._store_local_in_cache([(old_key, new_key, row)])
            self._update_update_only_action_text()
        except Exception as exc:  # relecture non critique : jamais de crash
            logging.exception("Relecture après mise à jour impossible")
            self._log(
                "ERROR",
                f"Relecture impossible : {exc}",
                app=name,
                stage="mise à jour",
            )

    def _store_local_in_cache(self, items):
        """Réécrit les champs locaux d'entrées du cache (lecture-modification-
        écriture d'un seul passage, sans toucher aux champs distants).

        `items` : (ancienne clé, nouvelle clé, ligne du modèle). Une entrée
        absente est créée ; une ancienne clé différente est retirée. Non
        critique : un échec est journalisé, jamais propagé.
        """
        try:
            data = index_cache(self.cache.load())
            for old_key, new_key, row in items:
                local = {
                    field: copy.deepcopy(row[field])
                    for field in LOCAL_FIELDS
                    if field in row
                }
                entry = data.get(new_key) or data.get(old_key)
                entry = dict(entry) if isinstance(entry, dict) else {}
                entry.update(local)
                if old_key and old_key != new_key:
                    data.pop(old_key, None)
                data[new_key] = entry
            self.cache.save(data)
        except Exception:  # noqa: BLE001 - cache au mieux
            logging.exception("Cache non mis à jour après installation")

    def _reconcile_recent_installs(self):
        """Fin de scan/vérification : le cache est réécrit par le worker avec
        sa copie de départ ; les champs locaux des installations récentes y
        sont donc réaffirmés, puis la protection récente est levée."""
        if not self._recent_installs:
            return
        items = []
        for key in list(self._recent_installs):
            position = self._find_row(key)
            if position >= 0:
                items.append((key, key, self.model.rows[position]))
        if items:
            self._store_local_in_cache(items)
        self._recent_installs.clear()
        self._update_protected_snapshot()

    def _find_row_by_path(self, path):
        for position, row in enumerate(self.model.rows):
            if str(row.get("path") or "") == str(path):
                return position
        return -1

    def _exec_menu(self, menu, pos):
        """Affiche un menu contextuel (point d'interception des tests).

        Le menu, créé à chaque ouverture et parenté à la fenêtre, est détruit
        après usage : sans cela chaque ouverture en laisserait un de plus.
        """
        try:
            return menu.exec(pos)
        finally:
            menu.deleteLater()

    def _show_row_menu(self, point):
        index = self.table.indexAt(point)
        if not index.isValid():
            return

        resolved = self._resolve_view_row(self.table, index)
        if resolved is None:
            return
        _model, source_row, row = resolved
        key = self._row_key(row)
        installing = bool(key) and self.install_manager.is_active(key)
        menu = QMenu(self)

        verify = QAction(t("Revérifier cette installation"), menu)
        verify.setEnabled(self._active_worker is None and not installing)
        verify.triggered.connect(
            lambda: self._update_single_row(source_row)
        )
        menu.addAction(verify)

        if installing:
            cancel = QAction(t("Annuler la mise à jour"), menu)
            critical = key in self.install_manager.critical_keys()
            cancel.setEnabled(not critical)
            if critical:
                cancel.setToolTip(t("Remplacement en cours : trop tard."))
            cancel.triggered.connect(lambda: self._cancel_installs(key))
            menu.addAction(cancel)

        hide = menu.addAction(t("Ignorer les mises à jour"))
        hide.triggered.connect(lambda: self.exclude_row(source_row))

        show = menu.addAction(t("Ouvrir le dossier parent"))
        path = str(row.get("path") or "")
        show.setEnabled(bool(path))
        show.triggered.connect(
            lambda: QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(Path(path).parent))
            )
        )
        uninstall = menu.addAction(t("Désinstaller…"))
        uninstall.setEnabled(
            bool(path) and not installing and not self.uninstaller.busy
            and self._active_worker is None
        )
        uninstall.triggered.connect(lambda: self.uninstaller.start(dict(row)))
        self._exec_menu(menu, self.table.viewport().mapToGlobal(point))

    def _show_source_menu(self, index, pos, view=None):
        """Menu du chevron du bouton source (vue compacte ; tableau Search)."""
        view = view if view is not None else self.table
        resolved = self._resolve_view_row(view, index)
        if resolved is None:
            return
        model, _position, row = resolved
        key = self._row_key(row)
        builder = getattr(model, "source_menu_entries", None)
        entries = builder(row) if callable(builder) else source_menu_entries(row)

        menu = QMenu(self)
        self._populate_source_menu(menu, entries, key)
        self._exec_menu(menu, pos)

    def _populate_source_menu(self, menu, entries, key=None):
        """Remplit `menu` : ouvrir, copier (URL réelle, libellé sans URL),
        ignorer (inventaire)."""
        for entry in entries:
            kind = entry.get("kind")
            if kind == "separator":
                menu.addSeparator()
            elif kind == "open" and entry.get("url"):
                action = menu.addAction(str(entry.get("label") or ""))
                opener = (
                    self._open_url if entry.get("direct")
                    else self.open_external
                )
                action.triggered.connect(
                    lambda checked=False, url=entry["url"], fn=opener: fn(url)
                )
            elif kind == "copy" and entry.get("url"):
                action = menu.addAction(str(entry.get("label") or ""))
                action.triggered.connect(
                    lambda checked=False, url=entry["url"]: (
                        QGuiApplication.clipboard().setText(url)
                    )
                )
            elif kind == "hide":
                action = menu.addAction(str(entry.get("label") or ""))
                action.triggered.connect(
                    lambda checked=False: self._hide_key(key)
                )

    def _hide_key(self, key):
        """Masque l'installation `key` (la ligne a pu bouger pendant le menu)."""
        position = self._find_row(key) if key else -1
        if position >= 0:
            self.exclude_row(position)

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

        if not self.uninstaller.shutdown(CLOSE_WAIT_MS):
            QMessageBox.information(
                self,
                t("Désinstallation en cours"),
                t("Attends la fin de la désinstallation avant de fermer."),
            )
            event.ignore()
            return

        manager = self.install_manager
        if manager.any_critical():
            QMessageBox.information(
                self,
                t("Mise à jour en cours"),
                t("Remplacement en cours : attends la fin avant de fermer."),
            )
            event.ignore()
            return

        worker = self._active_worker
        if worker is not None and not hasattr(worker, "cancel"):
            QMessageBox.information(
                self,
                t("Téléchargement en cours"),
                t("Attends la fin du téléchargement avant de fermer."),
            )
            event.ignore()
            return

        consented = False
        pending = len(manager.active_keys())
        if pending:
            answer = QMessageBox.question(
                self,
                t("Mises à jour en cours"),
                f"Annuler {pending} "
                f"{'mise à jour' if pending == 1 else 'mises à jour'} "
                "et fermer ?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                event.ignore()
                return
            consented = True

        if worker is not None and not getattr(worker, "cancelled", False):
            if not consented:
                if isinstance(worker, _ARIA2_WORKER_TYPE):
                    title = "Installation d'aria2 en cours"
                    question = "Annuler l'installation d'aria2 et fermer ?"
                else:
                    title = "Vérification en cours"
                    question = (
                        "Annuler la vérification et fermer ?\n"
                        "Les applications déjà vérifiées sont conservées."
                    )
                answer = QMessageBox.question(
                    self,
                    title,
                    question,
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                if answer != QMessageBox.Yes:
                    event.ignore()
                    return

        # Une seule échéance GLOBALE : l'interface ne doit jamais se figer
        # plus de CLOSE_WAIT_MS, quel que soit le nombre de workers.
        started = time.monotonic()
        if pending:
            manager.cancel()
        if worker is not None:
            worker.cancel()
        stopped = True
        if worker is not None and not worker.wait(CLOSE_WAIT_MS):
            stopped = False
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if pending and not manager.wait_all(
            max(0, CLOSE_WAIT_MS - elapsed_ms)
        ):
            stopped = False
        if not stopped:
            self.cancel_btn.setEnabled(False)
            self.status_line.setText(
                "Annulation en cours : réessaie dans un instant."
            )
            self._log(
                "WARN",
                "Annulation en cours : fermeture reportée.",
                stage="traitement",
            )
            event.ignore()
            return

        manager.shutdown(0)
        if worker is not None or pending:
            self.setEnabled(False)
        self._order_timer.stop()
        self._teardown_logging()
        super().closeEvent(event)
