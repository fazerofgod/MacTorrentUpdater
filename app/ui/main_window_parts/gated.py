"""Widgets dont l'affichage peut être suspendu sans perdre l'état voulu.

La fenêtre masque sa ligne d'état et sa barre de progression en mode Search
(la page Search a les siennes) : tout `show()` / `setVisible(True)` demandé
pendant ce temps est mémorisé, puis réappliqué au retour sur Updates (un scan
qui tourne y retrouve donc sa barre).
"""

from PySide6.QtWidgets import QLabel, QProgressBar


class _Gate:
    _suppressed = False
    _wanted = True

    def setVisible(self, visible):
        self._wanted = bool(visible)
        super().setVisible(self._wanted and not self._suppressed)

    def set_suppressed(self, suppressed: bool) -> None:
        self._suppressed = bool(suppressed)
        super().setVisible(self._wanted and not self._suppressed)

    @property
    def wanted_visible(self) -> bool:
        """Visibilité demandée par le code appelant (hors suspension)."""
        return self._wanted


class GatedLabel(_Gate, QLabel):
    pass


class GatedProgressBar(_Gate, QProgressBar):
    pass
