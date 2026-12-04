"""Bascule Updates / Search de la fenêtre principale.

Les deux pages vivent en permanence dans `window.stack` : changer de mode ne
fait qu'afficher l'une ou l'autre, de sorte que modèle, tri, sélection,
défilement et saisie de chaque vue sont conservés en mémoire. Le dernier mode
est enregistré dans l'option d'affichage `app_mode`.
"""

import logging

MODES = ("updates", "search")
DEFAULT_MODE = "updates"


class ModeController:
    def __init__(self, window):
        self.window = window
        self.mode = DEFAULT_MODE
        self.buttons = window.mode_buttons
        for key, button in self.buttons.items():
            button.clicked.connect(
                lambda checked=False, mode=key: self.set_mode(mode)
            )

    def page(self, mode):
        return (
            self.window.search_page if mode == "search"
            else self.window.main_page
        )

    @property
    def in_search(self) -> bool:
        """Vrai si la page Search est celle affichée (pas l'exclusion)."""
        return self.window.stack.currentWidget() is self.window.search_page

    def restore(self) -> None:
        """Mode enregistré (Updates par défaut), sans réécrire le réglage."""
        try:
            saved = self.window.settings.get_ui_option("app_mode")
        except KeyError:
            saved = DEFAULT_MODE
        self.set_mode(
            saved if saved in MODES else DEFAULT_MODE,
            persist=False,
            focus=False,
        )

    def show_current_page(self) -> None:
        """Page du mode courant (retour depuis la page des exclusions)."""
        self.window.stack.setCurrentWidget(self.page(self.mode))

    def set_mode(self, mode, *, persist=True, focus=True) -> None:
        if mode not in MODES:
            raise ValueError(f"Mode inconnu : {mode!r}")
        window = self.window
        self.mode = mode
        for key, button in self.buttons.items():
            blocked = button.blockSignals(True)
            button.setChecked(key == mode)
            button.blockSignals(blocked)
        if mode == "search":
            window.search_controller.sync_columns()
        window.stack.setCurrentWidget(self.page(mode))
        window._sync_navigation()
        if persist:
            try:
                window.settings.set_ui_option("app_mode", mode)
            except (OSError, ValueError) as exc:
                logging.error("Mode non enregistré : %s", exc)
                window._log(
                    "WARN",
                    f"Préférence non enregistrée : {exc}",
                    stage="affichage",
                )
        if focus and mode == "search":
            window.search_page.focus_input()
