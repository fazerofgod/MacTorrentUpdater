"""Changement de langue FR/EN appliqué immédiatement."""

import logging

from PySide6.QtCore import Qt

from app.ui.i18n import retranslate, set_language

LANGUAGES = {"Français": "fr", "English": "en"}


def apply_language(window, code, save=True):
    set_language(code)
    if save:
        try:
            window.settings.set_ui_option("language", code)
        except (OSError, ValueError) as exc:
            logging.error("Langue non enregistrée : %s", exc)
    retranslate(window)
    # Menus, dialogues et fenêtres hors de l'arbre d'objets de la fenêtre.
    retranslate(window.actions_menu)
    for name in ("changelog_dialog",):
        dialog = getattr(window, name, None)
        if dialog is not None:
            retranslate(dialog)
    window.source_status.retranslate_status()
    window._update_update_only_action_text()
    window._sync_navigation()
    window._sync_log_button(window.log_dock.isVisible())
    models = [model for _proxy, model in window._result_views.values()]
    views = list(window._result_views)
    models.append(window.excluded_model)
    views.append(window.excluded_table)
    for model in models:
        model.headerDataChanged.emit(
            Qt.Horizontal, 0, max(0, model.columnCount() - 1)
        )
    for view in views:
        view.viewport().update()
    for label, action in window.language_actions.items():
        action.setChecked(LANGUAGES[label] == code)
