"""Recherche, exclusions historiques et masquages par installation."""

from typing import Iterable

from PySide6.QtCore import QSortFilterProxyModel, Qt

from app.core.installation_identity import installation_id
from app.core.version_utils import normalize_app_name


class ApplicationFilterModel(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.setSortCaseSensitivity(Qt.CaseInsensitive)
        self.setFilterKeyColumn(1)
        self._update_only = False
        self._require_best = False
        self._excluded_apps = set()
        self._hidden_installations = set()

    def set_update_only(self, enabled: bool) -> None:
        self._update_only = bool(enabled)
        self.invalidateFilter()

    def set_require_best(self, enabled: bool) -> None:
        """Vue compacte : exige aussi une meilleure source (best_update)."""
        self._require_best = bool(enabled)
        self.invalidateFilter()

    def is_update_only(self) -> bool:
        return self._update_only

    def set_excluded_apps(self, excluded: Iterable[str]) -> None:
        self._excluded_apps = {
            normalize_app_name(name)
            for name in excluded
            if isinstance(name, str) and name
        }
        self.invalidateFilter()

    def set_hidden_installations(self, keys: Iterable[str]) -> None:
        self._hidden_installations = set(keys)
        self.invalidateFilter()

    def add_excluded_app(self, app_name: str) -> None:
        key = normalize_app_name(app_name or "")
        if key:
            self._excluded_apps.add(key)
            self.invalidateFilter()

    def remove_excluded_app(self, app_name: str) -> None:
        self._excluded_apps.discard(normalize_app_name(app_name or ""))
        self.invalidateFilter()

    def is_hidden_row(self, row: dict) -> bool:
        name = str(row.get("name") or "")
        if normalize_app_name(name) in self._excluded_apps:
            return True

        key = row.get("installation_id")
        if not (isinstance(key, str) and key):
            try:
                key = installation_id(row)
            except ValueError:
                return False
        return key in self._hidden_installations

    def filterAcceptsRow(self, source_row, source_parent):
        if not super().filterAcceptsRow(source_row, source_parent):
            return False

        model = self.sourceModel()
        if model is None or not 0 <= source_row < len(model.rows):
            return False

        row = model.rows[source_row]
        if self.is_hidden_row(row):
            return False

        if self._require_best and row.get("best_update") is None:
            return False
        return not self._update_only or bool(row.get("has_update"))
