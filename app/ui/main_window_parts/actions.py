# app/ui/main_window_parts/actions.py
from app.ui.changelog_dialog import show_changelog
from app.ui.main_window_parts.language import LANGUAGES, apply_language


def connect_main_actions(window):
    window.search.textChanged.connect(window.proxy.setFilterFixedString)
    window.log_toggle_btn.clicked.connect(window.toggle_log)

    window.action_refresh.triggered.connect(lambda: window.refresh(force=True))
    window.action_check_updates.triggered.connect(window.refresh_updates_only)
    window.action_toggle_update_only.triggered.connect(window._toggle_update_only_from_menu)
    window.action_show_excluded.triggered.connect(window.exclusions_controller.show_excluded_view)
    window.action_clear_cache.triggered.connect(window.clear_cache)
    window.action_changelog.triggered.connect(
        lambda: setattr(window, "changelog_dialog", show_changelog(window))
    )
    for label, action in window.language_actions.items():
        action.triggered.connect(
            lambda checked=False, c=LANGUAGES[label]: apply_language(window, c)
        )

    window.excluded_done_btn.clicked.connect(window.exclusions_controller.show_main_view)

    window.table.clicked.connect(window.table_controller.on_table_clicked)
    window.excluded_table.clicked.connect(window.exclusions_controller.on_excluded_table_clicked)
