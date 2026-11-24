"""Modèle des applications avec états communs et repli des icônes."""

from copy import deepcopy
from urllib.parse import parse_qs, urlsplit

from PySide6.QtCore import (
    QAbstractTableModel,
    QFileInfo,
    QModelIndex,
    QSize,
    Qt,
)
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QApplication, QFileIconProvider

from app.core.torrentmac_download import validate_url
from app.core.sparkle import numeric_version
from app.core.version_utils import _strictly_newer, evaluate_version_state
from app.ui.icon_loader import LOAD_SIZE, IconLoader


OFFICIAL_PROVIDER = "official"


def safe_link(value, *, allow_magnet=False) -> str | None:
    """Autorise les liens web et, explicitement, les liens magnet."""
    if not isinstance(value, str) or not value:
        return None
    if any(character.isspace() for character in value):
        return None

    try:
        parsed = urlsplit(value)
        if parsed.scheme in {"https", "http"}:
            if (
                parsed.hostname
                and parsed.username is None
                and parsed.password is None
            ):
                _ = parsed.port
                return value

        if allow_magnet and parsed.scheme == "magnet":
            identifiers = parse_qs(parsed.query).get("xt", [])
            if any(
                identifier.startswith(("urn:btih:", "urn:btmh:"))
                for identifier in identifiers
            ):
                return value
    except ValueError:
        return None

    return None


def active_view(row: dict) -> dict:
    """Ligne dont `by_provider` est limité aux sources actives.

    `_prepare_row` stocke cette restriction dans `active_by_provider` ; la
    donnée brute du cache reste intacte dans `by_provider`.
    """
    if "active_by_provider" not in row:
        return row
    return {**row, "by_provider": row["active_by_provider"]}


def provider_display_name(provider: str) -> str:
    """Libellé par défaut d'un provider sans `label` explicite."""
    return {
        "torrentmac": "TorrentMac",
        "macappdownload": "MacAppDownload",
        "homebrew": "Homebrew",
        "github": "GitHub",
    }.get(provider, provider.title())


def provider_cell_state(row: dict, provider: str) -> tuple[str, str]:
    """État d'une cellule provider : (état, nom d'erreur éventuel).

    pending : provider absent de by_provider (jamais vérifié) ;
    error : vérification en échec ; not_found : aucune version ;
    available : version strictement supérieure à l'installée ;
    current : version trouvée, égale, inférieure ou non comparable.
    """
    providers = row.get("by_provider")
    if not isinstance(providers, dict) or provider not in providers:
        return "pending", ""

    data = providers[provider]
    if not isinstance(data, dict):
        return "pending", ""

    if data.get("status") == "error":
        return "error", str(data.get("error") or "")

    latest = data.get("latest_version")
    if not latest:
        return "not_found", ""

    if _strictly_newer(str(latest), row.get("version")):
        return "available", ""
    return "current", ""


def provider_tooltip(
    state: str, label: str, version, error: str, clickable: bool
) -> str:
    """Infobulle explicite par état de cellule."""
    open_hint = " — cliquer pour ouvrir la page" if clickable else ""
    if state == "available":
        return f"Version {version} disponible sur {label}{open_hint}"
    if state == "current":
        return (
            f"Version {version} sur {label} : "
            f"pas de version plus récente{open_hint}"
        )
    if state == "not_found":
        return f"Application introuvable sur {label}"
    if state == "error":
        detail = f" ({error})" if error else ""
        return f"Erreur lors de la vérification sur {label}{detail}"
    return f"Pas encore vérifié sur {label}"


def official_link(official: dict) -> str | None:
    """Lien web sûr de la version officielle, ou None."""
    for key in ("download_url", "update_url", "url"):
        url = safe_link(official.get(key))
        if url:
            return url
    return None


def compact_entries(
    row: dict,
    labels: dict | None = None,
    torrent_flags: dict | None = None,
) -> list[dict]:
    """Sources proposant une version strictement supérieure à l'installée.

    Retourne des dicts `label`, `version`, `url` (lien web sûr ou None),
    `provider` (nom de la source, « official » pour l'officiel) et
    `is_torrent`, providers d'abord (ordre de by_provider), puis la version
    officielle si son statut est « available ». `torrent_flags` (valeur
    ACTUELLE des sources) prime sur le drapeau mémorisé dans le cache.
    """
    labels = labels or {}
    torrent_flags = torrent_flags or {}
    state = evaluate_version_state(row)
    providers = row.get("by_provider")
    providers = providers if isinstance(providers, dict) else {}
    entries = []

    for name in state["newer_providers"]:
        data = providers.get(name) or {}
        entries.append({
            "label": labels.get(name) or provider_display_name(name),
            "version": str(data.get("latest_version")),
            "url": safe_link(data.get("update_url")),
            "provider": name,
            "is_torrent": bool(
                torrent_flags[name]
                if name in torrent_flags
                else data.get("is_torrent", False)
            ),
        })

    if state["has_official_update"]:
        official = state["official"]
        version = official.get("latest_version") or (
            f"build {official.get('latest_build') or '?'}"
        )
        url = official_link(official)
        entries.append({
            "label": "Officiel",
            "version": str(version),
            "url": url,
            "provider": OFFICIAL_PROVIDER,
            "is_torrent": False,
        })

    return entries


def best_update(
    row: dict, labels: dict | None = None, torrent_flags: dict | None = None
) -> dict | None:
    """Meilleure source à proposer pour une ligne (règle unique).

    Candidats : sources actives dont la version est strictement supérieure
    à l'installée, plus l'officiel s'il est « available » ; les versions non
    numériques sont exclues. Gagne la version la plus élevée ; à version
    égale, une source torrent d'abord, puis l'ordre des colonnes (celui de
    `labels`, à défaut celui de by_provider), l'officiel en dernier.
    Retourne {label, provider, version, url, is_torrent, others} ou None.
    """
    labels = labels or {}
    order = {name: position for position, name in enumerate(labels)}
    providers = row.get("by_provider")
    for position, name in enumerate(
        providers if isinstance(providers, dict) else {}
    ):
        order.setdefault(name, len(labels) + position)

    candidates = []
    for entry in compact_entries(row, labels, torrent_flags):
        try:
            key = numeric_version(entry["version"])
        except ValueError:
            continue
        official = entry["provider"] == OFFICIAL_PROVIDER
        tie_break = (
            official,
            not entry["is_torrent"],
            order.get(entry["provider"], len(order)),
        )
        candidates.append((key, tie_break, entry))
    if not candidates:
        return None

    # Tri stable en deux temps : départage (torrent, colonnes, officiel en
    # dernier), puis version décroissante sans toucher à cet ordre.
    candidates.sort(key=lambda item: item[1])
    candidates.sort(key=lambda item: item[0], reverse=True)
    best, *rest = [item[2] for item in candidates]
    return {
        "label": best["label"],
        "provider": best["provider"],
        "version": best["version"],
        "url": best["url"],
        "is_torrent": best["is_torrent"],
        "others": [
            {
                key: entry[key]
                for key in ("label", "version", "url", "is_torrent")
            }
            for entry in rest
        ],
    }


def best_version(entries: list[dict]) -> str | None:
    """Plus grande version numérique des entrées (sinon la première)."""
    best = None
    best_key = None
    for entry in entries:
        try:
            key = numeric_version(entry["version"])
        except ValueError:
            continue
        if best_key is None or key > best_key:
            best, best_key = entry["version"], key
    if best is None and entries:
        return entries[0]["version"]
    return best


def torrent_links(row: dict) -> list[dict]:
    """Conserve l'API historique de collecte des liens torrent."""
    links = []
    seen = set()

    def add(value, provider):
        url = safe_link(value, allow_magnet=True)
        if url and url not in seen:
            seen.add(url)
            links.append({"provider": str(provider), "url": url})

    providers = row.get("by_provider") or {}
    if isinstance(providers, dict):
        for provider, data in providers.items():
            if not isinstance(data, dict):
                continue
            add(data.get("torrent_url"), provider)
            for download in data.get("downloads") or []:
                if (
                    isinstance(download, dict)
                    and download.get("kind") == "torrent"
                ):
                    add(download.get("url"), provider)

    add(row.get("torrent_url"), row.get("provider") or "Torrent")

    for download in row.get("downloads") or []:
        if (
            isinstance(download, dict)
            and download.get("kind") == "torrent"
        ):
            add(download.get("url"), row.get("provider") or "Torrent")

    return links


def torrentmac_action_links(row: dict) -> list[dict]:
    """N'active que les torrents compatibles avec le bouton TorrentMac."""
    providers = row.get("by_provider") or {}
    data = providers.get("torrentmac") if isinstance(providers, dict) else None
    if not isinstance(data, dict):
        return []

    try:
        validate_url(data.get("update_url"))
    except ValueError:
        return []

    links = torrent_links({"by_provider": {"torrentmac": data}})
    valid = []
    for link in links:
        try:
            validate_url(link["url"])
        except ValueError:
            continue
        if urlsplit(link["url"]).path.lower().endswith(".torrent"):
            valid.append(link)
    return valid


class ApplicationTableModel(QAbstractTableModel):
    BASE_HEADERS = ["", "Application", "Version installée"]
    OFFICIAL_HEADER = "Version officielle"

    def __init__(self):
        super().__init__()
        self.rows = []
        # Icônes : chargement asynchrone des fichiers .icns/.png ; repli
        # QFileIconProvider (thread UI) seulement à la demande, mis en cache.
        self.icon_loader = IconLoader(self)
        self.icon_loader.icon_ready.connect(self._on_icon_ready)
        self._fallback_icons = {}
        self._file_icon_provider = None
        self.provider_columns = []
        self.provider_labels = {}
        self.provider_torrent = {}
        # Tant que les colonnes ne sont pas définies, aucune restriction.
        self._columns_configured = False

    def provider_range(self):
        """Indices des colonnes provider."""
        return range(len(self.BASE_HEADERS), self.official_column)

    @property
    def official_column(self):
        return len(self.BASE_HEADERS) + len(self.provider_columns)

    @property
    def torrent_column(self):
        return self.official_column + 1

    @property
    def HEADERS(self):
        return (
            self.BASE_HEADERS
            + self.provider_columns
            + [self.OFFICIAL_HEADER, "Téléchargements"]
        )

    def set_provider_columns(self, providers):
        """Accepte des noms ou des providers (le libellé vient de `label`)."""
        unique = []
        labels = {}
        torrent = {}
        for provider in providers:
            raw = getattr(provider, "name", provider)
            name = str(raw or "").strip().lower()
            if name and name not in unique:
                unique.append(name)
                label = getattr(provider, "label", None)
                if isinstance(label, str) and label.strip():
                    labels[name] = label.strip()
                flag = getattr(provider, "is_torrent", None)
                if isinstance(flag, bool):
                    torrent[name] = flag

        self.beginResetModel()
        self._columns_configured = True
        self.provider_columns = unique
        self.provider_labels = labels
        self.provider_torrent = torrent
        self.rows = [self._prepare_row(row) for row in self.rows]
        self.endResetModel()

    @staticmethod
    def _provider_display_name(provider):
        return provider_display_name(provider)

    def provider_label(self, provider):
        return self.provider_labels.get(provider) or (
            provider_display_name(provider)
        )

    @staticmethod
    def _official_text(result):
        status = result.get("status")
        version = result.get("latest_version")
        build = result.get("latest_build")
        label = str(version or (f"build {build}" if build else "?"))

        if status == "available":
            return f"{label} — disponible"
        if status == "current":
            return f"{label} — à jour selon le flux"
        if status == "ahead":
            return f"{label} — installation plus récente"
        if status == "error":
            return "Erreur de vérification"
        return "Non déterminée" if result else "Non vérifiée"

    def _prepare_row(self, original):
        raw = deepcopy(original)
        raw_providers = raw.get("by_provider")
        raw_providers = (
            raw_providers if isinstance(raw_providers, dict) else {}
        )
        active = {
            name: data for name, data in raw_providers.items()
            if not self._columns_configured or name in self.provider_columns
        }
        raw["active_by_provider"] = active
        row = raw
        # Les calculs ne voient que les sources actives ; `row` conserve
        # la donnée brute du cache.
        view = active_view(row)
        row["display_name"] = row.get("display_name") or row.get("name", "")
        row["display_version"] = row.get("version", "")

        providers = active
        cells = {}

        for provider in self.provider_columns:
            data = providers.get(provider)
            data = data if isinstance(data, dict) else {}
            latest = data.get("latest_version")

            if latest:
                cells[provider] = str(latest)
            elif safe_link(data.get("update_url")):
                cells[provider] = "Ouvrir"
            else:
                cells[provider] = "n/a"

        state = evaluate_version_state(view)
        row["provider_cells"] = cells
        row["version_state"] = state["status"]
        row["is_current"] = state["is_current"]
        row["has_provider_update"] = state["has_provider_update"]
        row["has_official_update"] = state["has_official_update"]
        row["has_update"] = state["has_update"]
        row["version_diagnostic"] = state["reason"]
        row["official_display_result"] = state["official"]
        row["official_url"] = (
            official_link(state["official"])
            if state["has_official_update"]
            else None
        )
        row["compact_entries"] = compact_entries(
            view, self.provider_labels, self.provider_torrent
        )
        row["best_update"] = best_update(
            view, self.provider_labels, self.provider_torrent
        )
        row["best_version"] = (
            row["best_update"]["version"]
            if row["best_update"]
            else best_version(row["compact_entries"])
        )
        row["official_display"] = self._official_text(state["official"])
        if state["status"] == "conflict":
            row["official_display"] = "Sources contradictoires"
        row["torrent_links"] = torrentmac_action_links(view)
        return row

    def icon_pixmap(self, row) -> QPixmap | None:
        """Icône de l'application, ou None (le délégué dessine un repli).

        Le fichier `icon_path` est lu hors du thread UI par `IconLoader` ;
        tant qu'il n'est pas prêt, retourne None. Sans fichier utilisable
        (ou s'il est illisible), repli sur QFileIconProvider, une seule
        fois par chemin.
        """
        icon_path = str(row.get("icon_path") or "")
        if icon_path:
            pixmap = self.icon_loader.pixmap(icon_path)
            if pixmap is not None:
                return pixmap
            if not self.icon_loader.has_failed(icon_path):
                self.icon_loader.request(icon_path)
                return None
        return self._fallback_pixmap(str(row.get("path") or ""))

    def _fallback_pixmap(self, path: str) -> QPixmap | None:
        if not path or not isinstance(QApplication.instance(), QApplication):
            return None
        if path in self._fallback_icons:
            return self._fallback_icons[path]

        pixmap = None
        if QFileInfo(path).exists():
            if self._file_icon_provider is None:
                self._file_icon_provider = QFileIconProvider()
            icon = self._file_icon_provider.icon(QFileInfo(path))
            if not icon.isNull():
                candidate = icon.pixmap(QSize(LOAD_SIZE, LOAD_SIZE))
                pixmap = None if candidate.isNull() else candidate
        self._fallback_icons[path] = pixmap
        return pixmap

    def _on_icon_ready(self, icon_path: str) -> None:
        """Signale les lignes concernées dès qu'une icône est arrivée."""
        roles = [Qt.DecorationRole]
        for position, row in enumerate(self.rows):
            if row.get("icon_path") == icon_path:
                self.dataChanged.emit(
                    self.index(position, 0), self.index(position, 1), roles
                )

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if (
            role == Qt.TextAlignmentRole
            and orientation == Qt.Horizontal
            and section == 1
        ):
            return int(Qt.AlignLeft | Qt.AlignVCenter)
        if role != Qt.DisplayRole or orientation != Qt.Horizontal:
            return None
        if not 0 <= section < self.columnCount():
            return None
        if section < len(self.BASE_HEADERS):
            return self.BASE_HEADERS[section]
        if section == self.official_column:
            return self.OFFICIAL_HEADER
        if section == self.torrent_column:
            return "Téléchargements"
        provider = self.provider_columns[section - len(self.BASE_HEADERS)]
        return self.provider_labels.get(provider) or (
            self._provider_display_name(provider)
        )

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None

        row = self.rows[index.row()]
        column = index.column()
        provider_index = column - len(self.BASE_HEADERS)
        is_provider = 0 <= provider_index < len(self.provider_columns)

        if role == Qt.DisplayRole:
            if column == 0:
                return ""
            if column == 1:
                return row["display_name"]
            if column == 2:
                return row["display_version"]
            if column == self.official_column:
                return row["official_display"]
            if column == self.torrent_column:
                return "" if row["torrent_links"] else "n/a"
            if is_provider:
                return row["provider_cells"].get(
                    self.provider_columns[provider_index], "n/a"
                )

        if role == Qt.TextAlignmentRole and column >= 2:
            return Qt.AlignCenter

        if role == Qt.ToolTipRole:
            if column in (0, 1, 2, self.official_column):
                result = row["official_display_result"]
                return (
                    f"{row.get('path', '')}\n"
                    f"Source : {result.get('source') or 'non identifiée'}\n"
                    f"Diagnostic : {row['version_diagnostic'] or 'aucun'}\n"
                    f"Vérification UTC : {result.get('checked_at') or '?'}\n"
                    "Résultat mémorisé ; pas nécessairement vérifié "
                    "à ce lancement."
                )
            if is_provider:
                provider = self.provider_columns[provider_index]
                cell = self._provider_cell_data(row, provider)
                return provider_tooltip(
                    cell["state"],
                    self.provider_label(provider),
                    cell["version"],
                    cell["error"],
                    cell["clickable"],
                )
            if column == self.torrent_column:
                return (
                    "Télécharger et ouvrir le fichier torrent de TorrentMac"
                    if row["torrent_links"]
                    else "Aucun torrent TorrentMac identifié"
                )

        if role == Qt.DecorationRole and column == 0:
            pixmap = self.icon_pixmap(row)
            return QIcon(pixmap) if pixmap is not None else None

        if role == Qt.UserRole:
            if column == 2:
                return {
                    "kind": "installed_version",
                    "name": row.get("name"),
                    "path": row.get("path"),
                }
            if column == self.official_column:
                return {
                    "kind": "official_version",
                    **deepcopy(row["official_display_result"]),
                }
            if column == self.torrent_column:
                return {
                    "kind": "torrent_downloads",
                    "links": deepcopy(row["torrent_links"]),
                }
            if is_provider:
                return self._provider_cell_data(
                    row, self.provider_columns[provider_index]
                )
        return None

    def _provider_cell_data(self, row, provider):
        row = active_view(row)
        providers = row.get("by_provider") or {}
        data = providers.get(provider) or {}
        state, error = provider_cell_state(row, provider)
        return {
            "kind": "provider_cell",
            "provider": provider,
            "display_value": row["provider_cells"].get(provider, "n/a"),
            "version": data.get("latest_version"),
            "state": state,
            "error": error,
            "update_url": safe_link(data.get("update_url")),
            "torrent_url": safe_link(
                data.get("torrent_url"), allow_magnet=True
            ),
            "downloads": deepcopy(data.get("downloads") or []),
            "clickable": bool(safe_link(data.get("update_url"))),
        }

    def add_rows(self, apps):
        if not apps:
            return
        prepared = [self._prepare_row(app) for app in apps]
        first = len(self.rows)
        self.beginInsertRows(
            QModelIndex(), first, first + len(prepared) - 1
        )
        self.rows.extend(prepared)
        self.endInsertRows()

    def reset(self):
        self.beginResetModel()
        self.rows = []
        self._fallback_icons.clear()
        self.endResetModel()

    def update_row(self, row_index, updated):
        if not 0 <= row_index < len(self.rows):
            return
        row = {**self.rows[row_index], **deepcopy(updated)}
        self.rows[row_index] = self._prepare_row(row)
        self.dataChanged.emit(
            self.index(row_index, 0),
            self.index(row_index, self.columnCount() - 1),
            [
                Qt.DisplayRole,
                Qt.UserRole,
                Qt.ToolTipRole,
                Qt.DecorationRole,
            ],
        )
