"""Liste réversible des installations masquées et exclusions historiques."""

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QMessageBox

from app.ui import theme
from app.ui.i18n import t


class ExcludedAppsTableModel(QAbstractTableModel):
    HEADERS = ["Application", "Chemin / type", "Action"]

    def __init__(self):
        super().__init__()
        self._entries = []

    def set_entries(self, entries):
        self.beginResetModel()
        self._entries = sorted(
            entries,
            key=lambda entry: str(entry.get("name", "")).casefold(),
        )
        self.endResetModel()

    def set_excluded_apps(self, apps):
        self.set_entries([
            {"name": name, "kind": "legacy", "key": name, "path": ""}
            for name in apps
            if name
        ])

    def get_app_name(self, row):
        if 0 <= row < len(self._entries):
            return self._entries[row]["name"]
        return ""

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._entries)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            if 0 <= section < len(self.HEADERS):
                return t(self.HEADERS[section])
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self._entries):
            return None

        entry = self._entries[index.row()]
        if role == Qt.UserRole:
            return dict(entry)
        if role == Qt.DisplayRole:
            if index.column() == 0:
                return entry["name"]
            if index.column() == 1:
                return entry.get("path") or t("Exclusion historique par nom")
            return "Réintégrer"
        if role == Qt.ForegroundRole and index.column() == 2:
            return QColor(theme.ACCENT)
        if role == Qt.ToolTipRole:
            return entry.get("path") or t("Exclusion historique par nom")
        return None


class ExclusionsController:
    def __init__(self, window):
        self.window = window

    def show_excluded_view(self):
        entries = []

        for key, metadata in self.window.settings.get_hidden_installations().items():
            if isinstance(metadata, dict):
                entries.append({
                    "name": metadata.get("name") or key,
                    "path": metadata.get("path", ""),
                    "kind": "installation",
                    "key": key,
                })

        for name in self.window.settings.get_exclusions():
            entries.append({
                "name": name,
                "path": "",
                "kind": "legacy",
                "key": name,
            })

        self.window.excluded_model.set_entries(entries)
        self.window.excluded_table.setModel(self.window.excluded_model)
        self.window.excluded_table.setColumnWidth(0, 260)
        self.window.excluded_table.setColumnWidth(1, 580)
        self.window.excluded_table.setColumnWidth(2, 120)

        self.window.excluded_title.setText(
            t("Applications masquées et exclues · {n}", n=len(entries))
        )
        self.window.stack.setCurrentWidget(self.window.excluded_page)
        self.window.actions_btn.setText(t("← Retour à l’inventaire"))

    def show_main_view(self):
        # Page du mode courant (inventaire ou recherche).
        self.window.mode_controller.show_current_page()
        self.window.actions_btn.setText(t("Options  ▾"))

    def on_excluded_table_clicked(self, index):
        if not index.isValid() or index.column() != 2:
            return

        entry = index.data(Qt.UserRole)
        if not isinstance(entry, dict):
            return

        try:
            if entry["kind"] == "installation":
                self.window.settings.restore_installation(entry["key"])
            else:
                self.window.settings.remove_exclusion(entry["key"])
        except OSError as exc:
            QMessageBox.warning(
                self.window,
                "Réintégration impossible",
                str(exc),
            )
            return

        self.window.sync_visibility()
        self.show_excluded_view()
        self.window._log(
            "INFO", f"Réintégrée : {entry['name']}", stage="visibilité"
        )
