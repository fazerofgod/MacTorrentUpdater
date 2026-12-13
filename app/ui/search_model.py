"""Modèle des résultats du mode Search (recherche libre).

`SearchResultsModel` réutilise `ApplicationTableModel` (colonnes sources par
provider, icônes, chargeur, `update_row`) et n'en remplace que la sémantique :
pas de version installée ni officielle, une ligne par résultat de recherche
(« hit »), une colonne « Action » à la place de « Mise à jour ». Les charges
utiles `UserRole` gardent les mêmes `kind` (`provider_cell`,
`torrent_downloads`) : le `ProviderCellDelegate` existant les peint tel quel.
"""

from copy import deepcopy
import re
from types import SimpleNamespace
from urllib.parse import urlsplit

from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtGui import QIcon

from app.core.providers.torznab import INFOHASH_RE
from app.core.torrentmac_download import validate_url
from app.core.version_utils import is_strictly_newer
from app.ui.i18n import t
from app.ui.log_events import redact
from app.ui.row_key import search_row_key
from app.ui.table_model import (
    ApplicationTableModel,
    format_version,
    provider_tooltip,
    safe_link,
)

# Providers dont la page est prise en charge par l'installation automatique
# (TorrentMac : page validée ; C411 : infohash, .torrent via l'API Torznab).
INSTALL_PROVIDERS = frozenset({"torrentmac", "c411"})
# Providers torrent connus, au cas où leur drapeau `is_torrent` manque.
TORRENT_PROVIDERS = frozenset({"torrentmac", "c411"})

INSTALL_ONLY_REASON = (
    "Installation automatique disponible uniquement pour TorrentMac et C411"
)
OPEN_ONLY_REASON = "Pas de torrent pour cette source : ouvrir sa page"
NO_LINK_REASON = "Aucun lien exploitable pour ce résultat"

# Libellés d'action propres à une ligne TorrentMac (selon l'installé).
INSTALL_LABEL = "Installer"
UPDATE_LABEL = "Mettre à jour"
CURRENT_LABEL = "À jour"

ACTION_HEADER = "Action"
FOUND_LABEL = "Trouvé"

# Paramètres de requête dont la valeur ne doit jamais s'afficher.
_SENSITIVE_PARAM = re.compile(
    r"(?i)([?&;](?:[\w.-]*(?:api[_-]?key|token|passkey|secret|password|pwd"
    r"|auth)[\w.-]*)=)[^&#\s]*"
)


def mask_url(text) -> str:
    """Texte (URL) affichable : valeurs `apikey`/`token`/… masquées.

    À utiliser pour toute infobulle, libellé de menu ou ligne de journal ;
    l'URL réelle n'est utilisée que pour ouvrir ou copier.
    """
    return redact(_SENSITIVE_PARAM.sub(r"\1***", str(text or "")))


def _clean(value) -> str:
    return " ".join(str(value or "").split())


def _int_or_none(value):
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def human_size(size) -> str:
    """Taille lisible (« 1,4 Go ») ; vide si inconnue."""
    number = _int_or_none(size)
    if number is None:
        return ""
    value = float(number)
    for unit in ("o", "Ko", "Mo", "Go", "To"):
        if value < 1024 or unit == "To":
            text = f"{value:.0f}" if unit == "o" else f"{value:.1f}".replace(
                ".", ","
            )
            return f"{text} {unit}"
        value /= 1024
    return ""


def hit_key(hit: dict) -> str | None:
    """Clé de dédoublonnage d'un résultat : (provider, URL normalisée), à
    défaut (provider, titre normalisé), sous la forme `search:<p>:<sha1>`."""
    row = row_from_hit(hit, "")
    return row["installation_id"] if row else None


def row_from_hit(hit: dict, term: str) -> dict | None:
    """Ligne (avant `_prepare_row`) d'un résultat de recherche, ou None si
    le résultat est inexploitable (sans titre ni provider)."""
    if not isinstance(hit, dict):
        return None
    title = _clean(hit.get("title"))
    provider = _clean(hit.get("provider")).lower()
    if not title or not provider:
        return None
    page_url = safe_link(hit.get("page_url"))
    torrent_url = safe_link(hit.get("torrent_url"), allow_magnet=True)
    downloads = []
    for item in hit.get("downloads") or []:
        if not isinstance(item, dict):
            continue
        url = safe_link(item.get("url"), allow_magnet=True)
        if url:
            downloads.append({
                "label": _clean(item.get("label")),
                "url": url,
                "kind": _clean(item.get("kind")),
            })
    version = _clean(hit.get("version"))
    torrent_id = _clean(hit.get("torrent_id"))
    key = search_row_key(provider, page_url or torrent_url or title)
    local = _clean_local(hit.get("local"))
    return {
        "name": title,
        "display_name": title,
        "installation_id": key,
        "provider": provider,
        "version": version,
        "by_provider": {
            provider: {
                "status": "ok",
                "latest_version": version or None,
                "update_url": page_url,
                "torrent_url": torrent_url,
                "downloads": downloads,
                **(
                    {"torrent_id": torrent_id}
                    if INFOHASH_RE.fullmatch(torrent_id)
                    else {}
                ),
                "title": title,
                "size": _int_or_none(hit.get("size")),
                "seeders": _int_or_none(hit.get("seeders")),
                "published": _clean(hit.get("published")),
            }
        },
        "providers_order": [provider],
        "queries": {term} if term else set(),
        **({"local": local} if local else {}),
    }


def _clean_local(value) -> dict | None:
    """Application installée rapprochée d'un résultat (voir
    `installed_match.InstalledIndex.lookup`), réduite à ses champs texte."""
    if not isinstance(value, dict):
        return None
    local = {
        field: _clean(value.get(field))
        for field in ("name", "version", "path", "key")
    }
    return local if (local["name"] or local["path"]) else None


def _sorted_terms(row: dict) -> list[str]:
    return sorted(row.get("queries") or (), key=str.casefold)


class SearchResultsModel(ApplicationTableModel):
    """Résultats cumulés : Application | sources par provider | Action."""

    BASE_HEADERS = ["", "Application"]

    def __init__(self):
        super().__init__()
        # clé de ligne -> position source (dédoublonnage, recherche rapide).
        self._index: dict[str, int] = {}

    # ---- colonnes -------------------------------------------------------

    @property
    def action_column(self) -> int:
        return len(self.BASE_HEADERS) + len(self.provider_columns)

    @property
    def official_column(self) -> int:
        # Pas de colonne « officielle » : `provider_range` (hérité) s'arrête
        # donc juste avant la colonne Action.
        return self.action_column

    @property
    def torrent_column(self) -> int:
        return self.action_column

    @property
    def HEADERS(self):
        labels = [self.provider_label(name) for name in self.provider_columns]
        return self.BASE_HEADERS + labels + [ACTION_HEADER]

    def _provider_specs(self) -> list:
        return [
            SimpleNamespace(
                name=name,
                label=self.provider_labels.get(name),
                is_torrent=self.provider_torrent.get(name),
            )
            for name in self.provider_columns
        ]

    def sync_providers(self, providers) -> bool:
        """Aligne les colonnes sur `providers` (objets avec `name`, `label`,
        `is_torrent`), en gardant celles des résultats déjà présents.
        Retourne vrai si les colonnes ont changé."""
        wanted, names, labels, flags = [], [], {}, {}
        for provider in providers or []:
            name = _clean(getattr(provider, "name", "")).lower()
            if not name or name in names:
                continue
            names.append(name)
            wanted.append(provider)
            label = getattr(provider, "label", None)
            if isinstance(label, str) and label.strip():
                labels[name] = label.strip()
            flag = getattr(provider, "is_torrent", None)
            if isinstance(flag, bool):
                flags[name] = flag
        extras = []
        for row in self.rows:
            name = row.get("provider")
            if name and name not in names and name not in extras:
                extras.append(name)
        combined = names + extras
        if (
            self._columns_configured
            and combined == self.provider_columns
            and all(self.provider_labels.get(n) == l for n, l in labels.items())
            and all(self.provider_torrent.get(n) == f for n, f in flags.items())
        ):
            return False
        keep = [
            spec for spec in self._provider_specs() if spec.name in extras
        ]
        self.set_provider_columns(wanted + keep)
        return True

    def _ensure_hit_providers(self, rows) -> None:
        missing = []
        for row in rows:
            name = row["provider"]
            if name not in self.provider_columns and name not in missing:
                missing.append(name)
        if missing:
            specs = self._provider_specs()
            specs.extend(
                SimpleNamespace(name=n, label=None, is_torrent=None)
                for n in missing
            )
            self.set_provider_columns(specs)

    # ---- préparation d'une ligne ----------------------------------------

    def is_torrent_provider(self, provider: str, data: dict | None = None):
        flag = self.provider_torrent.get(provider)
        if isinstance(flag, bool):
            return flag
        data = data or {}
        return bool(
            provider in TORRENT_PROVIDERS
            or data.get("torrent_url")
            or any(
                isinstance(d, dict) and d.get("kind") == "torrent"
                for d in data.get("downloads") or []
            )
        )

    @staticmethod
    def source_links(row: dict) -> list[dict]:
        """Liens ouvrables du résultat : page puis torrent(s).

        `direct` : lien de fichier/magnet, jamais résolu vers une « zone de
        téléchargement ». Les URL sont les vraies (ouverture, copie) : ne
        jamais les afficher sans `mask_url`.
        """
        data = (row.get("by_provider") or {}).get(row.get("provider")) or {}
        links, seen = [], set()

        def add(kind, label, url, direct):
            if url and url not in seen:
                seen.add(url)
                links.append(
                    {"kind": kind, "label": label, "url": url,
                     "direct": direct}
                )

        add("page", "la page", safe_link(data.get("update_url")), False)
        add(
            "torrent", "le lien torrent",
            safe_link(data.get("torrent_url"), allow_magnet=True), True,
        )
        for download in data.get("downloads") or []:
            if isinstance(download, dict):
                add(
                    str(download.get("kind") or "download"),
                    "le téléchargement",
                    safe_link(download.get("url"), allow_magnet=True),
                    True,
                )
        return links

    def source_menu_entries(self, row: dict) -> list[dict]:
        """Entrées du menu du chevron : ouvrir et copier chaque lien.

        Aucune URL dans les libellés (l'hôte seul, jamais la requête).
        """
        label = self.provider_label(row.get("provider") or "")
        entries, copies = [], []
        for link in row.get("source_links") or []:
            try:
                host = urlsplit(link["url"]).hostname or ""
            except ValueError:
                host = ""
            where = f" ({host})" if host else ""
            entries.append({
                "kind": "open",
                "label": t(
                    "Ouvrir {what} · {source}{where}",
                    what=t(link["label"]), source=label, where=where,
                ),
                "url": link["url"],
                "direct": link["direct"],
            })
            copies.append({
                "kind": "copy",
                "label": t("Copier {what}", what=t(link["label"])),
                "url": link["url"],
            })
        if entries:
            entries.append({"kind": "separator"})
        return entries + copies

    @staticmethod
    def action_for(row: dict) -> dict:
        """Action de la ligne, même forme que `update_action` d'Updates
        (`enabled`, `reason`, `page_url`, `version`) pour `_on_row_action`,
        plus `label` (propre à la ligne, absent hors TorrentMac).

        Activée seulement pour une page TorrentMac valide ou un torrent C411
        (`torrent_id`) : les flux automatisés. Pour ces deux sources, le libellé suit
        l'installé (`row["local"]`) : « Installer » (absent), « Mettre à
        jour » (installé et résultat strictement plus récent) ou « À jour »
        (grisé ; infobulle : version installée).
        """
        provider = row.get("provider")
        data = (row.get("by_provider") or {}).get(provider) or {}
        page_url = safe_link(data.get("update_url"))
        version = str(data.get("latest_version") or "") or None
        label = None
        if provider in INSTALL_PROVIDERS:
            if provider == "c411":
                torrent_id = str(data.get("torrent_id") or "")
                enabled = bool(INFOHASH_RE.fullmatch(torrent_id))
                reason = "" if enabled else "Torrent C411 absent ou invalide"
            else:
                try:
                    validate_url(page_url)
                    enabled, reason = True, ""
                except ValueError:
                    enabled, reason = (
                        False, "Page TorrentMac absente ou invalide"
                    )
            label = INSTALL_LABEL
            local = row.get("local")
            if enabled and isinstance(local, dict):
                installed = str(local.get("version") or "")
                if version and installed and is_strictly_newer(
                    version, installed
                ):
                    label = UPDATE_LABEL
                else:
                    label, enabled = CURRENT_LABEL, False
                    reason = (
                        f"Version installée : {installed}"
                        if installed
                        else "Version installée inconnue : mise à jour "
                        "non proposée"
                    )
                    if not version:
                        reason += " (version du résultat inconnue)"
        elif row.get("is_torrent"):
            enabled, reason = False, INSTALL_ONLY_REASON
        else:
            enabled, reason = False, OPEN_ONLY_REASON
        action = {
            "enabled": enabled,
            "reason": reason,
            "page_url": page_url,
            "version": version,
        }
        if provider in INSTALL_PROVIDERS:
            action["provider"] = provider
            if provider == "c411" and enabled:
                action["torrent_id"] = torrent_id
        if label:
            action["label"] = label
        return action

    @staticmethod
    def subtitle(row: dict) -> str:
        data = (row.get("by_provider") or {}).get(row.get("provider")) or {}
        parts = []
        version = format_version(row.get("version"))
        if version:
            parts.append(version)
        size = human_size(data.get("size"))
        if size:
            parts.append(size)
        if data.get("seeders") is not None:
            parts.append(f"{data['seeders']} seeders")
        return " · ".join(parts)

    def _prepare_row(self, original):
        row = deepcopy(original)
        providers = row.get("by_provider")
        providers = providers if isinstance(providers, dict) else {}
        row["by_provider"] = providers
        row["active_by_provider"] = providers
        row["queries"] = set(row.get("queries") or ())
        row["display_name"] = row.get("display_name") or row.get("name", "")
        provider = row.get("provider") or next(iter(providers), "")
        row["provider"] = provider
        data = providers.get(provider) or {}
        version = _clean(data.get("latest_version") or row.get("version"))
        row["version"] = version
        row["display_version"] = version
        row["is_torrent"] = self.is_torrent_provider(provider, data)
        row["provider_cells"] = {
            name: (
                _clean((providers[name] or {}).get("latest_version"))
                or FOUND_LABEL
            )
            if isinstance(providers.get(name), dict)
            else "n/a"
            for name in self.provider_columns
        }
        row["source_links"] = self.source_links(row)
        action = self.action_for(row)
        row["update_action"] = action
        # Libellé par ligne (le délégué retombe sur le sien s'il est absent).
        for field in ("action_label", "action_enabled", "action_reason"):
            row.pop(field, None)
        if action.get("label"):
            row["action_label"] = action["label"]
            row["action_enabled"] = action["enabled"]
            row["action_reason"] = action["reason"]
        # « Mettre à jour » d'une application de l'inventaire : la ligne
        # emprunte le chemin d'Updates (même clé d'installation).
        local = row.get("local") or {}
        row.pop("install_key", None)
        if action.get("label") == UPDATE_LABEL and local.get("key"):
            row["install_key"] = local["key"]
        row["subtitle"] = self.subtitle(row)
        return row

    # ---- données --------------------------------------------------------

    def _provider_cell_data(self, row, provider):
        data = (row.get("by_provider") or {}).get(provider)
        found = isinstance(data, dict)
        data = data if found else {}
        version = data.get("latest_version")
        page_url = safe_link(data.get("update_url"))
        return {
            "kind": "provider_cell",
            "provider": provider,
            "display_value": row["provider_cells"].get(provider, "n/a"),
            "version": version or FOUND_LABEL,
            "state": "current" if found else "pending",
            "error": "",
            "update_url": page_url,
            "torrent_url": safe_link(
                data.get("torrent_url"), allow_magnet=True
            ),
            "downloads": deepcopy(data.get("downloads") or []),
            "clickable": bool(page_url),
        }

    def _action_payload(self, row) -> dict:
        action = row["update_action"]
        links = row["source_links"]
        mode = "install" if row["is_torrent"] else "open"
        return {
            "kind": "torrent_downloads",
            "links": [
                {"provider": row["provider"], "url": link["url"]}
                for link in links
            ],
            "can_update": action["enabled"],
            "reason": action["reason"],
            "action_label": row.get("action_label"),
            "version": action["version"],
            "installation_id": row.get("installation_id"),
            "split": True,
            "mode": mode,
            "open_url": links[0]["url"] if links else None,
            "has_menu": bool(links),
            "installed": bool(row.get("installed")),
        }

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if (
            role == Qt.TextAlignmentRole
            and orientation == Qt.Horizontal
            and section == 1
        ):
            return int(Qt.AlignLeft | Qt.AlignVCenter)
        if role != Qt.DisplayRole or orientation != Qt.Horizontal:
            return None
        headers = self.HEADERS
        return t(headers[section]) if 0 <= section < len(headers) else None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        row = self.rows[index.row()]
        column = index.column()
        provider_index = column - len(self.BASE_HEADERS)
        is_provider = 0 <= provider_index < len(self.provider_columns)
        is_action = column == self.action_column

        if role == Qt.DisplayRole:
            if column == 0:
                return ""
            if column == 1:
                return row["display_name"]
            if is_provider:
                return row["provider_cells"].get(
                    self.provider_columns[provider_index], "n/a"
                )
            if is_action:
                if row.get("installed"):
                    return t("Installé")
                return t("Installer") if row["update_action"]["enabled"] else ""

        if role == Qt.TextAlignmentRole and column >= 2:
            return Qt.AlignCenter

        if role == Qt.ToolTipRole:
            if column in (0, 1):
                return self._name_tooltip(row)
            if is_provider:
                provider = self.provider_columns[provider_index]
                label = self.provider_label(provider)
                cell = self._provider_cell_data(row, provider)
                if cell["state"] == "pending":
                    return t(
                        "Aucun résultat de {label} pour cette ligne",
                        label=label,
                    )
                return provider_tooltip(
                    "current", label, row["version"] or FOUND_LABEL, "",
                    cell["clickable"],
                )
            if is_action:
                return (
                    t("Installé") if row.get("installed")
                    else t(row["update_action"]["reason"])
                    or t(
                        "Installer {name} (torrent, aria2)",
                        name=row["display_name"],
                    )
                )

        if role == Qt.DecorationRole and column == 0:
            pixmap = self.icon_pixmap(row)
            return QIcon(pixmap) if pixmap is not None else None

        if role == Qt.UserRole:
            if is_provider:
                return self._provider_cell_data(
                    row, self.provider_columns[provider_index]
                )
            if is_action:
                return self._action_payload(row)
        return None

    def _name_tooltip(self, row) -> str:
        lines = [row["display_name"]]
        lines.append(
            t("Source : {name}", name=self.provider_label(row["provider"]))
        )
        terms = _sorted_terms(row)
        if terms:
            lines.append(t("Trouvé pour : ") + ", ".join(terms))
        data = row["by_provider"].get(row["provider"]) or {}
        size = human_size(data.get("size"))
        if size:
            lines.append(t("Taille : {size}", size=size))
        if data.get("published"):
            lines.append(t("Publié : {date}", date=data["published"]))
        link = row["source_links"][0]["url"] if row["source_links"] else ""
        if link:
            lines.append(f"Lien : {mask_url(link)}")
        return "\n".join(lines)

    # ---- cumul, dédoublonnage, suppression ------------------------------

    def row_position(self, key) -> int:
        """Position source de la ligne `key`, ou -1 : clé `search:` de la
        ligne, ou clé d'inventaire (`install_key`) d'une ligne qui met à jour
        une application de l'inventaire."""
        if not key:
            return -1
        if key in self._index:
            return self._index[key]
        return next(
            (p for p, row in enumerate(self.rows)
             if row.get("install_key") == key),
            -1,
        )

    def positions_for_install_key(self, key) -> list[int]:
        return [
            p for p, row in enumerate(self.rows)
            if row.get("install_key") == key
            or row.get("installation_id") == key
        ]

    def has_key(self, key) -> bool:
        return key in self._index

    def _touch(self, position: int) -> None:
        self.dataChanged.emit(
            self.index(position, 0),
            self.index(position, max(0, self.columnCount() - 1)),
            [Qt.DisplayRole, Qt.UserRole, Qt.ToolTipRole],
        )

    def add_hits(self, hits, term, run_keys: set | None = None):
        """Ajoute les résultats de `term` ; retourne (ajoutés, doublons).

        Un résultat déjà présent (même provider et même URL normalisée, à
        défaut même titre) n'ajoute aucune ligne : `term` est fusionné dans
        ses `queries` et il compte pour un doublon (une fois par ligne et par
        appel). `run_keys` (clés ajoutées par la recherche en cours) évite de
        compter comme doublon une ligne déjà ajoutée par un autre terme de la
        même recherche : elle ne compte qu'une fois, comme « ajoutée ».
        """
        term = _clean(term)
        fresh = run_keys if run_keys is not None else set()
        new_rows: dict[str, dict] = {}
        duplicates: set[str] = set()
        for hit in hits or []:
            row = row_from_hit(hit, term)
            if row is None:
                continue
            key = row["installation_id"]
            if key in new_rows:
                # Même résultat répété dans le lot : une seule ligne.
                new_rows[key]["queries"].update(row["queries"])
            elif key in self._index:
                self._merge_term(self._index[key], term)
                if key not in fresh:
                    duplicates.add(key)
            else:
                new_rows[key] = row
        if new_rows:
            self._ensure_hit_providers(new_rows.values())
            self._append([self._prepare_row(r) for r in new_rows.values()])
            fresh.update(new_rows)
        return len(new_rows), len(duplicates)

    def _merge_term(self, position: int, term: str) -> None:
        if not term:
            return
        row = self.rows[position]
        if term in row["queries"]:
            return
        row["queries"].add(term)
        row["subtitle"] = self.subtitle(row)
        self._touch(position)

    def _append(self, prepared: list[dict]) -> None:
        first = len(self.rows)
        self.beginInsertRows(QModelIndex(), first, first + len(prepared) - 1)
        for offset, row in enumerate(prepared):
            self.rows.append(row)
            self._index[row["installation_id"]] = first + offset
        self.endInsertRows()

    def add_rows(self, apps):
        """Ajoute des lignes déjà au format hit, sans doublon de clé."""
        prepared = []
        seen = set()
        for app in apps or []:
            key = app.get("installation_id")
            if not key or key in self._index or key in seen:
                continue
            seen.add(key)
            prepared.append(self._prepare_row(app))
        if prepared:
            self._ensure_hit_providers(prepared)
            self._append(prepared)

    def _reindex(self) -> None:
        self._index = {
            row["installation_id"]: position
            for position, row in enumerate(self.rows)
        }

    def remove_rows(self, source_rows) -> int:
        """Supprime plusieurs lignes (positions source) ; retourne le nombre
        retiré. Du bas vers le haut : les positions restent valides."""
        positions = sorted(
            {p for p in source_rows if 0 <= p < len(self.rows)}, reverse=True
        )
        for position in positions:
            self.beginRemoveRows(QModelIndex(), position, position)
            del self.rows[position]
            self.endRemoveRows()
        if positions:
            self._reindex()
        return len(positions)

    def remove_row(self, row_index):
        self.remove_rows([row_index])

    def reset(self):
        super().reset()
        self._index = {}

    def clear(self) -> int:
        """Vide le tableau ; retourne le nombre de lignes retirées."""
        count = len(self.rows)
        self.reset()
        return count

    def mark_installed(self, key) -> bool:
        """Marque installées les lignes de `key` (pastille verte « Installé »),
        clé `search:` ou clé d'inventaire."""
        positions = self.positions_for_install_key(key)
        for position in positions:
            self.update_row(position, {"installed": True})
        return bool(positions)
