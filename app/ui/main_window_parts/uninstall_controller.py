"""Désinstallation depuis le menu contextuel d'Updates (hors thread UI)."""

import logging
import os
from pathlib import Path

from PySide6.QtWidgets import QDialog, QMessageBox

from app.core.installation_identity import index_cache, installation_id
from app.ui.uninstall_dialog import UninstallDialog, short_path
from app.ui.i18n import t
from app.ui.uninstall_worker import FindTracesWorker, TrashWorker


class UninstallController:
    def __init__(self, window):
        self.win = window
        self.busy = False
        self._worker = None

    def start(self, row):
        path = str(row.get("path") or "")
        if self.busy or not path or self.win._active_worker is not None:
            return
        self.busy = True
        name = str(row.get("name") or Path(path).stem)
        self.win.status_line.setText(t("Recherche des fichiers de {name}…", name=name))
        self._worker = FindTracesWorker(path, self.win)
        self._worker.found.connect(lambda traces: self._on_found(row, name, traces))
        self._worker.refused.connect(lambda msg: self._on_refused(name, msg))
        self._worker.start()

    def _on_refused(self, name, message):
        self.busy = False
        self.win.status_line.setText("")
        self.win._log("WARNING", message, app=name, stage="désinstallation")
        QMessageBox.warning(
            self.win, t("Désinstaller {name}", name=name), message
        )

    def _on_found(self, row, name, traces):
        dialog = UninstallDialog(name, traces, self.win)
        accepted = dialog.exec() == QDialog.Accepted
        chosen = dialog.selected() if accepted else []
        dialog.deleteLater()
        if not chosen:
            self.busy = False
            self.win.status_line.setText("")
            return
        self._worker = TrashWorker(chosen, self.win)
        self._worker.done.connect(lambda result: self._on_done(row, name, result))
        self._worker.start()

    def _on_done(self, row, name, result):
        self.busy = False
        win = self.win
        win.status_line.setText("")
        app_path = os.path.normpath(str(row.get("path") or ""))
        if app_path in {os.path.normpath(str(p)) for p in result.trashed}:
            self._forget(row)
        if result.failed:
            lines = "\n".join(f"{short_path(p)} : {why}" for p, why in result.failed)
            win._log("ERROR", f"Éléments non déplacés : {lines}", app=name, stage="désinstallation")
            QMessageBox.warning(
                win, t("Désinstaller {name}", name=name),
                t("Certains éléments n'ont pas pu être placés dans la "
                  "corbeille :\n{lines}", lines=lines),
            )
        if result.trashed:
            message = f"{name} désinstallée ({len(result.trashed)} éléments placés dans la corbeille)"
            win.status_line.setText(t(
                "{name} désinstallée ({n} éléments placés dans la corbeille)",
                name=name, n=len(result.trashed),
            ))
            win._log("INFO", message, app=name, stage="désinstallation")

    def shutdown(self, timeout_ms) -> bool:
        """Vrai si aucun thread de désinstallation ne tourne (attente bornée)."""
        worker = self._worker
        return worker is None or worker.wait(timeout_ms)

    def _forget(self, row):
        win = self.win
        try:
            key = installation_id(row)
        except ValueError:
            return
        position = win._find_row(key)
        if position >= 0:
            win.model.remove_row(position)
        try:
            data = index_cache(win.cache.load())
            if data.pop(key, None) is not None:
                win.cache.save(data)
        except Exception:  # noqa: BLE001 - cache au mieux
            logging.exception("Cache non mis à jour après désinstallation")
