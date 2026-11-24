"""Réglages persistants : exclusions historiques et installations masquées."""

from copy import deepcopy
import json
import logging
import os
from pathlib import Path
import tempfile
from typing import Any

from app.core.installation_identity import installation_id
from app.core.providers.custom import validate_source_config
from app.core.version_utils import normalize_app_name


VIEW_MODES = ("standard", "compact")
UI_OPTION_DEFAULTS = {
    "show_legend": True,
    "show_source_status": True,
    "open_links_at_download": True,
    "launch_app_on_title_click": False,
    "test_app_name": "adobe",
    "log_panel_width": 520,
}
LOG_PANEL_WIDTH_RANGE = (300, 1200)
MAX_TEST_APP_NAME = 80


class SettingsManager:
    """Conserve les clés inconnues et écrit les réglages atomiquement."""

    def __init__(self, path: str = "data/settings.json") -> None:
        self.path = Path(path)
        self._settings: dict[str, Any] = {
            "excluded_apps": [],
            "hidden_installations": {},
        }
        self._writable = True
        self._load_from_disk()

    def _load_from_disk(self) -> None:
        if not self.path.exists():
            self._save_to_disk()
            return

        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("Racine des réglages non objet")

            excluded = payload.get("excluded_apps", [])
            if not isinstance(excluded, list):
                raise ValueError("excluded_apps doit être une liste")

            hidden = payload.get("hidden_installations", {})
            if not isinstance(hidden, dict):
                raise ValueError("hidden_installations doit être un objet")

            cleaned = []
            for name in excluded:
                if isinstance(name, str):
                    key = normalize_app_name(name)
                    if key and key not in cleaned:
                        cleaned.append(key)

            payload["excluded_apps"] = cleaned
            payload["hidden_installations"] = hidden
            self._settings = payload

        except (OSError, UnicodeError, ValueError) as exc:
            self._writable = False
            logging.error(
                "Réglages illisibles, fichier conservé sans écrasement : %s",
                exc,
            )

    def _write(self, payload: dict[str, Any]) -> None:
        if not self._writable:
            raise OSError(
                "Les réglages sont illisibles. "
                "Le fichier existant est protégé contre l'écrasement."
            )

        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, filename = tempfile.mkstemp(
            dir=self.path.parent,
            prefix=f".{self.path.name}.",
            suffix=".tmp",
        )
        temporary = Path(filename)

        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)

    def _save_to_disk(self) -> None:
        self._write(self._settings)

    def _commit(self, payload: dict[str, Any]) -> None:
        self._write(payload)
        self._settings = payload

    def load(self) -> dict[str, Any]:
        return deepcopy(self._settings)

    def save(self) -> None:
        self._save_to_disk()

    def get_exclusions(self) -> list[str]:
        return list(self._settings.get("excluded_apps", []))

    def is_excluded(self, app_name: str) -> bool:
        return normalize_app_name(app_name or "") in self.get_exclusions()

    def add_exclusion(self, app_name: str) -> bool:
        key = normalize_app_name(app_name or "")
        if not key or self.is_excluded(key):
            return False

        payload = self.load()
        payload["excluded_apps"].append(key)
        self._commit(payload)
        return True

    def remove_exclusion(self, app_name: str) -> bool:
        key = normalize_app_name(app_name or "")
        if key not in self.get_exclusions():
            return False

        payload = self.load()
        payload["excluded_apps"].remove(key)
        self._commit(payload)
        return True

    def get_hidden_installations(self) -> dict[str, dict]:
        return deepcopy(self._settings.get("hidden_installations", {}))

    def hide_installation(self, app: dict) -> bool:
        key = installation_id(app)
        payload = self.load()

        if key in payload["hidden_installations"]:
            return False

        payload["hidden_installations"][key] = {
            "name": app.get("display_name") or app.get("name", ""),
            "path": app["path"],
            "version": app.get("version", ""),
        }
        self._commit(payload)
        return True

    def restore_installation(self, key: str) -> bool:
        payload = self.load()

        if key not in payload["hidden_installations"]:
            return False

        del payload["hidden_installations"][key]
        self._commit(payload)
        return True

    # --- Sources de recherche -------------------------------------------

    def _custom_sources(self) -> list[dict]:
        """Sources perso lisibles ; entrées invalides ignorées."""
        raw = self._settings.get("custom_sources")
        if not isinstance(raw, list):
            return []
        valid = []
        for entry in raw:
            try:
                valid.append(validate_source_config(entry))
            except ValueError:
                continue
        return valid

    def _disabled_sources(self) -> list[str]:
        raw = self._settings.get("disabled_sources")
        if not isinstance(raw, list):
            return []
        names = []
        for name in raw:
            if isinstance(name, str) and name and name not in names:
                names.append(name)
        return names

    def _hidden_builtin_sources(self) -> list[str]:
        raw = self._settings.get("hidden_builtin_sources")
        if not isinstance(raw, list):
            return []
        names = []
        for name in raw:
            if isinstance(name, str) and name and name not in names:
                names.append(name)
        return names

    def _builtin_overrides(self) -> dict[str, dict]:
        """Surcharges lisibles des intégrées ; valeurs invalides ignorées."""
        from app.core.sources import builtin_names, normalize_builtin_override

        raw = self._settings.get("builtin_overrides")
        if not isinstance(raw, dict):
            return {}
        overrides = {}
        for name in builtin_names():
            cleaned = normalize_builtin_override(
                name, raw.get(name), strict=False
            )
            if cleaned:
                overrides[name] = cleaned
        return overrides

    def get_sources_config(self) -> dict[str, Any]:
        """Configuration des sources, consommée par build_providers.

        Clés : custom_sources (liste), disabled_sources (liste de noms),
        builtin_overrides ({nom: surcharge}) et hidden_builtin_sources
        (liste de noms d'intégrées supprimées).
        """
        return {
            "custom_sources": deepcopy(self._custom_sources()),
            "disabled_sources": list(self._disabled_sources()),
            "builtin_overrides": deepcopy(self._builtin_overrides()),
            "hidden_builtin_sources": list(self._hidden_builtin_sources()),
        }

    def get_builtin_override(self, name: str) -> dict:
        """Surcharge enregistrée d'une source intégrée ({} si aucune)."""
        return deepcopy(self._builtin_overrides().get(name, {}))

    def update_builtin_source(self, name: str, config: dict) -> dict:
        """Enregistre la surcharge d'une intégrée (ValueError si invalide).

        config : label, search_url, item_xpath, name_xpath, version_xpath,
        link_xpath, result_xpath. Les champs vides ou égaux à la valeur par
        défaut reviennent à la valeur par défaut ; les champs non modifiables
        pour cette source (editable_fields) sont ignorés. Retourne la
        surcharge effectivement conservée (peut être vide).
        """
        from app.core.sources import normalize_builtin_override

        override = normalize_builtin_override(name, config, strict=True)
        payload = self.load()
        raw = payload.get("builtin_overrides")
        raw = dict(raw) if isinstance(raw, dict) else {}
        if override:
            raw[name] = override
        else:
            raw.pop(name, None)
        payload["builtin_overrides"] = raw
        self._commit(payload)
        return deepcopy(override)

    def reset_builtin_source(self, name: str) -> None:
        """Rétablit les valeurs d'origine d'une source intégrée."""
        payload = self.load()
        raw = payload.get("builtin_overrides")
        if isinstance(raw, dict) and name in raw:
            raw = dict(raw)
            del raw[name]
            payload["builtin_overrides"] = raw
            self._commit(payload)

    def add_custom_source(self, config: dict) -> dict:
        from app.core.sources import builtin_names

        custom = self._custom_sources()
        reserved = set(builtin_names()) | {item["name"] for item in custom}
        normalized = validate_source_config(config, reserved_names=reserved)

        payload = self.load()
        raw = payload.get("custom_sources")
        # Ajout en fin de liste brute : les entrées invalides sont conservées.
        payload["custom_sources"] = (
            list(raw) if isinstance(raw, list) else []
        ) + [normalized]
        self._commit(payload)
        return deepcopy(normalized)

    def update_custom_source(self, name: str, config: dict) -> dict:
        """Remplace uniquement la source perso `name` ; le nom est conservé."""
        from app.core.sources import builtin_names

        payload = self.load()
        raw = payload.get("custom_sources")
        entries = list(raw) if isinstance(raw, list) else []

        index = None
        others = set()
        for position, entry in enumerate(entries):
            try:
                entry_name = validate_source_config(entry)["name"]
            except ValueError:
                continue  # invalide : conservée telle quelle
            if entry_name == name and index is None:
                index = position
            else:
                others.add(entry_name)
        if index is None:
            raise ValueError(f"Source personnalisée introuvable : {name}")

        normalized = validate_source_config(
            {**config, "name": name},
            reserved_names=set(builtin_names()) | others,
        )
        entries[index] = normalized
        payload["custom_sources"] = entries
        self._commit(payload)
        return deepcopy(normalized)

    def remove_source(self, name: str) -> None:
        from app.core.sources import builtin_names

        payload = self.load()
        if name in builtin_names():
            disabled = self._disabled_sources()
            if name not in disabled:
                disabled.append(name)
            payload["disabled_sources"] = disabled
        else:
            raw = payload.get("custom_sources")
            kept = []
            for entry in raw if isinstance(raw, list) else []:
                try:
                    entry_name = validate_source_config(entry)["name"]
                except ValueError:
                    entry_name = None  # invalide : conservée telle quelle
                if entry_name != name:
                    kept.append(entry)
            payload["custom_sources"] = kept
        self._commit(payload)

    def delete_source(self, name: str) -> None:
        """Supprime une source perso ; cache et désactive une intégrée."""
        from app.core.sources import builtin_names

        if name not in builtin_names():
            self.remove_source(name)
            return
        payload = self.load()
        hidden = self._hidden_builtin_sources()
        if name not in hidden:
            hidden.append(name)
        disabled = self._disabled_sources()
        if name not in disabled:
            disabled.append(name)
        payload["hidden_builtin_sources"] = hidden
        payload["disabled_sources"] = disabled
        self._commit(payload)

    def restore_builtin_sources(self) -> None:
        """Réaffiche (et réactive) toutes les intégrées supprimées."""
        hidden = set(self._hidden_builtin_sources())
        payload = self.load()
        payload["hidden_builtin_sources"] = []
        payload["disabled_sources"] = [
            item for item in self._disabled_sources() if item not in hidden
        ]
        self._commit(payload)

    def restore_source(self, name: str) -> None:
        payload = self.load()
        payload["disabled_sources"] = [
            item for item in self._disabled_sources() if item != name
        ]
        self._commit(payload)

    def get_view_mode(self) -> str:
        mode = self._settings.get("view_mode")
        return mode if mode in VIEW_MODES else "standard"

    def set_view_mode(self, mode: str) -> None:
        if mode not in VIEW_MODES:
            raise ValueError(f"Mode d'affichage inconnu : {mode!r}")
        payload = self.load()
        payload["view_mode"] = mode
        self._commit(payload)

    # --- Options d'affichage ----------------------------------------------

    @staticmethod
    def _valid_ui_value(key: str, value: Any) -> Any:
        """Valeur normalisée, ou None si elle est invalide pour cette clé."""
        default = UI_OPTION_DEFAULTS[key]
        if isinstance(default, bool):
            return value if isinstance(value, bool) else None
        if isinstance(default, int):
            low, high = LOG_PANEL_WIDTH_RANGE
            ok = isinstance(value, int) and not isinstance(value, bool)
            return value if ok and low <= value <= high else None
        if not isinstance(value, str):
            return None
        text = " ".join(value.split())
        return text if 0 < len(text) <= MAX_TEST_APP_NAME else None

    def get_ui_option(self, key: str) -> Any:
        """Option d'affichage (show_legend, show_source_status,
        open_links_at_download, test_app_name) ; défaut si absente/invalide.
        """
        if key not in UI_OPTION_DEFAULTS:
            raise KeyError(f"Option inconnue : {key!r}")
        options = self._settings.get("ui_options")
        stored = options.get(key) if isinstance(options, dict) else None
        value = self._valid_ui_value(key, stored)
        return UI_OPTION_DEFAULTS[key] if value is None else value

    def set_ui_option(self, key: str, value: Any) -> bool:
        """Enregistre une option ; une valeur invalide est ignorée (False)."""
        if key not in UI_OPTION_DEFAULTS:
            raise KeyError(f"Option inconnue : {key!r}")
        clean = self._valid_ui_value(key, value)
        if clean is None:
            return False
        payload = self.load()
        options = payload.get("ui_options")
        options = dict(options) if isinstance(options, dict) else {}
        options[key] = clean
        payload["ui_options"] = options
        self._commit(payload)
        return True
