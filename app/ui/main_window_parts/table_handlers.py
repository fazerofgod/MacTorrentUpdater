"""Actions sur les lignes et les liens des providers."""

from copy import deepcopy
import logging

from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QDesktopServices

from app.core.installation_identity import index_cache, installation_id


class TableController:
    def __init__(self, window):
        self.window = window

    def on_table_clicked(self, proxy_index):
        if not proxy_index.isValid():
            return

        source_index = self.window.proxy.mapToSource(proxy_index)
        source_row = source_index.row()
        column = source_index.column()

        if not 0 <= source_row < len(self.window.model.rows):
            return

        # Aucun clic « par défaut » ne lance l'application : les zones
        # explicites sont gérées par ProviderCellDelegate (hit_action).
        if column < 3:
            return

        data = self.window.model.data(source_index, Qt.UserRole)
        if not isinstance(data, dict):
            return
        if data.get("kind") != "provider_cell":
            return
        if not data.get("clickable"):
            return

        url = data.get("update_url")
        if url:
            self.window.open_external(str(url))

    def on_torrent_icon_clicked(self, source_index):
        if source_index is None or not source_index.isValid():
            return

        data = self.window.model.data(source_index, Qt.UserRole)
        if not isinstance(data, dict):
            return
        if data.get("kind") != "provider_cell":
            return

        url = data.get("torrent_url")
        if url:
            QDesktopServices.openUrl(QUrl(str(url)))

    def update_single_row(self, source_row: int):
        if source_row is None:
            return
        if not 0 <= source_row < len(self.window.model.rows):
            return

        row = deepcopy(self.window.model.rows[source_row])
        name = str(row.get("name") or "")
        if not name:
            return

        self.window._log("INFO", "début", app=name, stage="ligne")

        try:
            # Le champ `installation_id` prime (lignes `search:` sans chemin).
            key = row.get("installation_id") or installation_id(row)
            found = self.window.scraper.search(name)
            if not isinstance(found, dict):
                return

            updated = {
                "installation_id": key,
                "latest_version": found.get("latest_version"),
                "update_url": found.get("update_url"),
                "torrent_url": found.get("torrent_url"),
                "provider": found.get("provider"),
                "by_provider": deepcopy(found.get("by_provider") or {}),
                "providers_order": list(
                    found.get("providers_order") or []
                ),
                "downloads": deepcopy(found.get("downloads") or []),
            }

            row.update(updated)
            cache_data = index_cache(self.window.cache.load())
            cache_data[key] = deepcopy(row)
            self.window.cache.save(cache_data)

            self.window.model.update_row(source_row, updated)
            self.window._update_update_only_action_text()
            self.window._log("INFO", "terminé", app=name, stage="ligne")

        except Exception:
            logging.exception("Échec de mise à jour de %s", name)
            self.window._log(
                "ERROR", "échec, consulter les logs", app=name, stage="ligne"
            )
