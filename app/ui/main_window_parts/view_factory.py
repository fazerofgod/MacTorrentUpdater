"""Construction de l'interface claire, avec état des sources."""

from app.core.app_version import current_version
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDockWidget,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QStackedWidget,
    QTableView,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.ui.filter_model import ApplicationFilterModel
from app.ui.main_window_parts.exclusions import ExcludedAppsTableModel
from app.ui.main_window_parts.gated import GatedLabel, GatedProgressBar
from app.ui.main_window_parts.results_table import build_results_table
from app.ui.main_window_parts.search_field import build_search_field
from app.ui.main_window_parts.segmented import build_segmented
from app.ui.search_page import SearchPage
from app.ui.source_status import SourceStatusWidget
from app.ui import icons, theme
from app.ui.state_widgets import EmptyStateOverlay, StateLegend
from app.ui.styles import app_stylesheet
from app.ui.table_model import ApplicationTableModel
from app.ui.widgets import LogDockTitleBar, LogPanel

# Choix proposés pour les réglages de parallélisme (menu Options).
PARALLEL_UPDATES_CHOICES = (1, 2, 3, 4)
PARALLEL_CHECKS_CHOICES = (1, 2, 4, 6, 8, 12)


def _build_choice_menu(window, parent_menu, title, values):
    """Sous-menu à choix exclusif ; retourne (menu, groupe, {valeur: action})."""
    menu = QMenu(title, parent_menu)
    group = QActionGroup(window)
    group.setExclusive(True)
    actions = {}
    for value in values:
        action = QAction(str(value), window)
        action.setCheckable(True)
        group.addAction(action)
        menu.addAction(action)
        actions[value] = action
    return menu, group, actions


def build_main_window_ui(window):
    """Construit la vue tout en préservant les contrats des contrôleurs."""
    window.setWindowTitle(f"MacTorrentUpdater {current_version()}")
    window.resize(1380, 850)

    window.model = ApplicationTableModel()
    window.proxy = ApplicationFilterModel(window)
    window.proxy.setSourceModel(window.model)
    window.proxy.set_excluded_apps(window.settings.get_exclusions())
    window.table = build_results_table(window, window.model, window.proxy)

    window.empty_overlay = EmptyStateOverlay(
        "Aucune mise à jour disponible", window.table.viewport()
    )

    window.excluded_table = QTableView()
    window.excluded_table.setSelectionBehavior(
        QAbstractItemView.SelectionBehavior.SelectRows
    )
    window.excluded_table.verticalHeader().setVisible(False)
    window.excluded_table.horizontalHeader().setStretchLastSection(True)
    window.excluded_table.setShowGrid(False)
    window.excluded_table.setWordWrap(False)
    window.excluded_table.setEditTriggers(
        QAbstractItemView.EditTrigger.NoEditTriggers
    )
    window.excluded_table.verticalHeader().setDefaultSectionSize(48)
    window.excluded_model = ExcludedAppsTableModel()

    window.log_panel = LogPanel()
    window.log_dock = QDockWidget("Journal des opérations", window)
    window.log_dock.setObjectName("log_dock")
    window.log_dock.setFeatures(
        QDockWidget.DockWidgetFeature.DockWidgetMovable
        | QDockWidget.DockWidgetFeature.DockWidgetFloatable
    )
    window.log_title_bar = LogDockTitleBar()
    window.log_dock.setTitleBarWidget(window.log_title_bar)
    window.log_dock.setWidget(window.log_panel)
    window.log_dock.setAllowedAreas(
        Qt.DockWidgetArea.LeftDockWidgetArea
        | Qt.DockWidgetArea.RightDockWidgetArea
    )
    window.addDockWidget(
        Qt.DockWidgetArea.RightDockWidgetArea,
        window.log_dock,
    )
    window.log_dock.hide()

    title = QLabel("MacTorrentUpdater")
    title.setObjectName("app_title")
    subtitle = QLabel("Beta6 · Inventaire et recherche de mises à jour")
    subtitle.setObjectName("muted")

    # Le titre cède la place aux commandes quand la fenêtre est étroite
    # (bascule Updates/Search comprise) : sans cela la largeur minimale de la
    # fenêtre grandit et rogne le panneau de journal.
    title.setMinimumWidth(1)
    subtitle.setMinimumWidth(1)

    heading = QVBoxLayout()
    heading.setSpacing(theme.SPACE_XS)
    heading.addWidget(title)
    heading.addWidget(subtitle)

    window.actions_btn = QToolButton()
    icons.style_icon_button(
        window.actions_btn, icons.menu_icon(), "Actions et préférences"
    )
    window.actions_btn.setPopupMode(
        QToolButton.ToolButtonPopupMode.InstantPopup
    )

    window.actions_menu = QMenu(window)
    window.action_refresh = QAction("Rescanner et vérifier les sources", window)
    window.action_check_updates = QAction(
        "Vérifier les applications de l'inventaire", window
    )
    window.action_toggle_update_only = QAction(
        "Afficher uniquement les mises à jour", window
    )
    window.action_compact_view = QAction("Vue compacte", window)
    window.action_compact_view.setCheckable(True)
    window.action_show_excluded = QAction(
        "Applications exclues", window
    )
    window.action_manage_sources = QAction("Gérer les sources…", window)
    window.action_show_legend = QAction("Afficher la légende", window)
    window.action_show_source_status = QAction(
        "Afficher l'état des sources", window
    )
    window.action_open_links_at_download = QAction(
        "Ouvrir les liens sur la zone de téléchargement", window
    )
    window.action_launch_app_on_title_click = QAction(
        "Lancer l'application au clic sur son nom", window
    )
    for action in (
        window.action_show_legend,
        window.action_show_source_status,
        window.action_open_links_at_download,
        window.action_launch_app_on_title_click,
    ):
        action.setCheckable(True)
    window.action_clear_cache = QAction(
        "Vider le cache et relancer", window
    )
    window.action_changelog = QAction("Nouveautés (journal des modifications)…", window)
    window.action_install_aria2 = QAction("Installer aria2", window)
    window.action_install_aria2.setToolTip(
        "Installe aria2 via Homebrew (nécessaire aux mises à jour "
        "automatiques)"
    )

    window.actions_menu.addAction(window.action_refresh)
    window.actions_menu.addAction(window.action_check_updates)
    window.actions_menu.addAction(window.action_toggle_update_only)
    window.actions_menu.addAction(window.action_compact_view)
    window.actions_menu.addSeparator()
    window.actions_menu.addAction(window.action_show_legend)
    window.actions_menu.addAction(window.action_show_source_status)
    window.actions_menu.addAction(window.action_open_links_at_download)
    window.actions_menu.addAction(window.action_launch_app_on_title_click)
    window.actions_menu.addSeparator()
    (
        window.parallel_updates_menu,
        window.parallel_updates_group,
        window.parallel_updates_actions,
    ) = _build_choice_menu(
        window, window.actions_menu,
        "Mises à jour simultanées", PARALLEL_UPDATES_CHOICES,
    )
    (
        window.parallel_checks_menu,
        window.parallel_checks_group,
        window.parallel_checks_actions,
    ) = _build_choice_menu(
        window, window.actions_menu,
        "Vérifications simultanées", PARALLEL_CHECKS_CHOICES,
    )
    window.actions_menu.addMenu(window.parallel_updates_menu)
    window.actions_menu.addMenu(window.parallel_checks_menu)
    window.actions_menu.addSeparator()
    window.actions_menu.addAction(window.action_manage_sources)
    window.actions_menu.addAction(window.action_show_excluded)
    window.actions_menu.addSeparator()
    window.actions_menu.addAction(window.action_install_aria2)
    window.actions_menu.addAction(window.action_clear_cache)
    window.actions_menu.addSeparator()
    (
        window.language_menu,
        window.language_group,
        window.language_actions,
    ) = _build_choice_menu(
        window, window.actions_menu, "Langue", ["Français", "English"]
    )
    window.actions_menu.addMenu(window.language_menu)
    window.actions_menu.addAction(window.action_changelog)
    window.actions_btn.setMenu(window.actions_menu)

    window.log_toggle_btn = QToolButton()
    icons.style_icon_button(
        window.log_toggle_btn, icons.sidepanel_open_icon(), "Afficher le journal"
    )

    window.segmented, window.view_group, view_buttons = build_segmented(
        window,
        [("standard", "Vue standard"), ("compact", "Vue compacte")],
    )
    window.view_standard_btn = view_buttons["standard"]
    window.view_compact_btn = view_buttons["compact"]
    window.view_standard_btn.setChecked(True)

    # Bascule de mode : Updates (inventaire) | Search (recherche libre).
    window.mode_segmented, window.mode_group, window.mode_buttons = (
        build_segmented(
            window, [("updates", "Updates"), ("search", "Search")]
        )
    )
    window.mode_buttons["updates"].setChecked(True)
    window.mode_buttons["updates"].setToolTip(
        "Inventaire des applications et mises à jour"
    )
    window.mode_buttons["search"].setToolTip(
        "Recherche libre d'une application sur les sources"
    )

    window.add_source_btn = QPushButton("+ Ajouter une source")
    window.add_source_btn.setToolTip("Ajouter ou gérer les sources")
    window.add_source_btn.setCursor(Qt.CursorShape.PointingHandCursor)
    window.add_source_btn.setFixedHeight(theme.CONTROL_HEIGHT)

    top = QHBoxLayout()
    top.setSpacing(theme.SPACE_MD)
    top.addLayout(heading)
    # Bascule de mode à gauche, juste après le titre.
    top.addWidget(window.mode_segmented)
    top.addStretch()
    top.addWidget(window.add_source_btn)
    top.addWidget(window.segmented)
    top.addWidget(window.log_toggle_btn)
    top.addWidget(window.actions_btn)

    window.source_status = SourceStatusWidget(
        getattr(window.scraper, "providers", []) or [],
        parent=window,
        checks_enabled=window.settings.get_ui_option("show_source_status"),
    )

    window.search = build_search_field()

    search_row = QHBoxLayout()
    search_row.setSpacing(theme.SPACE_LG)
    search_row.addWidget(window.search, 1)

    window.state_legend = StateLegend()

    # Masquées en mode Search (la page a sa barre et sa ligne d'état).
    window.progress = GatedProgressBar()
    window.progress.setTextVisible(False)
    window.progress.hide()  # visible uniquement pendant un traitement
    window.status_line = GatedLabel("")
    window.status_line.setObjectName("muted")
    window.status_line.setWordWrap(True)

    window.main_page = QWidget()
    main_layout = QVBoxLayout(window.main_page)
    main_layout.setContentsMargins(0, 0, 0, 0)
    main_layout.addWidget(window.table)

    window.excluded_page = QWidget()
    excluded_layout = QVBoxLayout(window.excluded_page)
    excluded_layout.setContentsMargins(0, 0, 0, 0)

    window.excluded_title = QLabel("Applications exclues")
    window.excluded_done_btn = QPushButton("Retour à l’inventaire")

    excluded_header = QHBoxLayout()
    excluded_header.addWidget(window.excluded_title)
    excluded_header.addStretch()
    excluded_header.addWidget(window.excluded_done_btn)

    excluded_layout.addLayout(excluded_header)
    excluded_layout.addWidget(window.excluded_table)

    window.search_page = SearchPage(window)

    window.stack = QStackedWidget()
    window.stack.addWidget(window.main_page)
    window.stack.addWidget(window.excluded_page)
    window.stack.addWidget(window.search_page)

    container = QWidget()
    layout = QVBoxLayout(container)
    layout.setContentsMargins(
        theme.SPACE_XL, theme.SPACE_XL, theme.SPACE_XL, theme.SPACE_LG
    )
    layout.setSpacing(theme.SPACE_LG)
    layout.addLayout(top)
    layout.addWidget(window.source_status)
    layout.addLayout(search_row)
    layout.addWidget(window.state_legend)
    layout.addWidget(window.progress)
    layout.addWidget(window.status_line)
    layout.addWidget(window.stack, 1)

    window.setCentralWidget(container)
    window.setStyleSheet(app_stylesheet())
