"""Ordre d'affichage courant, partagé entre l'UI et les workers de vérification.

L'UI (thread principal) publie l'ordre visible du tableau ; les threads de
vérification le lisent pour traiter d'abord les lignes que l'utilisateur voit
(fenêtre glissante « visibles d'abord, masquées ensuite »).
"""

from __future__ import annotations

import threading
from typing import Sequence


class DisplayOrder:
    """Conteneur thread-safe de l'ordre visible (identifiants d'installation)."""

    def __init__(self, ids: Sequence[str] = ()):
        self._lock = threading.Lock()
        self._ids: list[str] = list(ids)
        self._version = 0

    def publish(self, ids: Sequence[str]) -> None:
        """Remplace l'ordre visible ; incrémente `version` s'il change."""
        new = list(ids)
        with self._lock:
            if new == self._ids:
                return
            self._ids = new
            self._version += 1

    def snapshot(self) -> list[str]:
        """Copie de l'ordre visible, du haut vers le bas du tableau."""
        with self._lock:
            return list(self._ids)

    @property
    def version(self) -> int:
        with self._lock:
            return self._version


def visible_installation_ids(proxy, model) -> list[str]:
    """Identifiants des lignes visibles, dans l'ordre du proxy (haut → bas).

    `proxy` est le QSortFilterProxyModel affiché (filtres et tri appliqués),
    `model` son modèle source (`model.rows[i]["installation_id"]`).
    Les lignes sans `installation_id` sont ignorées.

    Usage (intégration, thread UI) : publier le résultat dans un
    `DisplayOrder`, avec anti-rebond (QTimer single-shot ~100-150 ms), sur
    `rowsInserted`, `rowsRemoved`, `modelReset`, `layoutChanged` et
    `sortIndicatorChanged`/changement de tri ou de filtre ; ne jamais appeler
    depuis un autre thread.
    """
    ids: list[str] = []
    rows = getattr(model, "rows", [])
    for proxy_row in range(proxy.rowCount()):
        source = proxy.mapToSource(proxy.index(proxy_row, 1))
        if not source.isValid():
            continue
        source_row = source.row()
        if not 0 <= source_row < len(rows):
            continue
        key = rows[source_row].get("installation_id")
        if isinstance(key, str) and key:
            ids.append(key)
    return ids
