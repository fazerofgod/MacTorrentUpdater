"""Contrôle segmenté (boutons exclusifs) réutilisable, stylé par `styles.py`."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QPushButton,
    QSizePolicy,
)

from app.ui import theme


def build_segmented(parent, items, object_prefix="segment"):
    """Construit un contrôle segmenté exclusif.

    `items` : liste de `(clé, libellé)`. Retourne `(frame, groupe, boutons)`
    où `boutons` est un dict `{clé: QPushButton}` (ordre des `items`).

    Noms d'objets (sélecteurs QSS) : le cadre est toujours `segmented`,
    les boutons `<prefix>_left` / `<prefix>_mid` / `<prefix>_right` et les
    séparateurs `<prefix>_sep`. Le préfixe par défaut (« segment ») est celui
    ciblé par `app/ui/styles.py`.
    """
    group = QButtonGroup(parent)
    group.setExclusive(True)
    frame = QFrame()
    frame.setObjectName("segmented")
    frame.setFixedHeight(theme.CONTROL_HEIGHT)
    layout = QHBoxLayout(frame)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)

    buttons = {}
    last = len(items) - 1
    for position, (key, label) in enumerate(items):
        button = QPushButton(label)
        if position == 0:
            side = "left"
        elif position == last:
            side = "right"
        else:
            side = "mid"
        button.setObjectName(f"{object_prefix}_{side}")
        button.setCheckable(True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        button.setSizePolicy(
            QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding
        )
        group.addButton(button)
        if position:
            separator = QFrame()
            separator.setObjectName(f"{object_prefix}_sep")
            separator.setFixedWidth(1)
            layout.addWidget(separator)
        layout.addWidget(button)
        buttons[key] = button
    return frame, group, buttons
