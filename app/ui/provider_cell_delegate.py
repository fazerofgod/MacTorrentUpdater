"""Rendu des applications, pastilles d'état par source et bouton de mise à jour."""

from PySide6.QtCore import (
    QElapsedTimer,
    QEvent,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QToolTip,
)

from app.core.installation_identity import installation_id
from app.core.version_utils import evaluate_version_state
from app.ui import theme
from app.ui.i18n import t
from app.ui.compact_grid import (
    compact_grid,
    small_font,
    source_tooltip,
    title_font,
)
from app.ui.icons import initial_pixmap, rounded_pixmap
from app.ui.table_model import (
    active_view,
    compact_update_visible,
    source_button_text,
)


def version_presentation(row):
    """Produit le sous-titre à partir de l'état commun."""
    installed = str(row.get("version") or t("Version inconnue"))
    state = evaluate_version_state(row)
    status = state["status"]

    if status == "current":
        return f"{installed} · {t('À jour ✓')}", theme.STATE_STYLES["current"]["fg"]

    if status == "available":
        official = state["official"]
        latest = official.get("latest_version")
        if not latest:
            latest = f"build {official.get('latest_build') or '?'}"
        return f"{installed}  →  {latest}", theme.ACCENT

    if status == "conflict":
        return f"{installed} · {t('sources contradictoires')}", theme.WARNING
    if status == "unconfirmed":
        return f"{installed} · {t('mise à jour à confirmer')}", theme.WARNING
    if status == "stale":
        return f"{installed} · {t('à revérifier')}", theme.TEXT_SECONDARY

    return installed, theme.TEXT_SECONDARY


DOTS_INTERVAL_MS = 400


def stage_suffix(label, tick=0) -> str:
    """« (décompression ...) » : étape en minuscules, points animés (tick)."""
    text = t(str(label or "en cours").strip()).rstrip("….").rstrip()
    text = text[:1].lower() + text[1:]
    return f"({text} {'.' * (tick % 3 + 1)})"


def provider_badge_text(data: dict) -> str:
    """Texte de la pastille d'une cellule provider selon son état."""
    state = data.get("state")
    version = data.get("version")
    if state == "available":
        return f"{theme.STATE_STYLES['available']['icon']} {version}"
    if state == "current":
        return f"{version} {theme.STATE_STYLES['current']['icon']}"
    if state == "not_found":
        return t("Introuvable")
    if state == "error":
        return t("Erreur")
    return "—"


_small_font = small_font
_title_font = title_font


class ProviderCellDelegate(QStyledItemDelegate):
    update_clicked = Signal(object)
    application_clicked = Signal(object)
    hide_requested = Signal(object)
    link_requested = Signal(str)
    # Chevron du bouton source (vue compacte) : index (proxy) et position
    # globale (coin bas-gauche du bouton) où ouvrir le menu.
    source_menu_requested = Signal(object, QPoint)

    # Barre de chargement de la ligne active.
    ANIMATION_INTERVAL_MS = 33
    ANIMATION_PERIOD_MS = 1400
    BAR_HEIGHT = 3
    SEGMENT_MIN = 120
    SEGMENT_MAX = 360
    SEGMENT_RATIO = 0.22

    # Bouton « Mettre à jour » (colonne de 125 px).
    UPDATE_WIDTH = 112
    UPDATE_HEIGHT = 26
    UPDATE_LABEL = "Mettre à jour"
    # Pilule verte pendant la mise à jour : deux lignes (titre + étape).
    UPDATE_ACTIVE_HEIGHT = 40
    UPDATE_ACTIVE_TITLE = "Mise à jour"
    UPDATE_ACTIVE_DEFAULT_LABEL = "En cours…"
    # Pilule rouge d'une installation en échec.
    UPDATE_ERROR_TITLE = "Échec"
    ERROR_DISPLAY_MS = 8000
    QUEUED_LABEL = "En attente…"

    def __init__(self, parent=None, action_label=None, search_mode=False):
        super().__init__(parent)
        # Libellé du bouton d'action (« Installer » pour la recherche).
        self.action_label = action_label or self.UPDATE_LABEL
        # Tableau du mode Search : pas de « Ignorer les mises à jour », sous-
        # titre fourni par la ligne, colonne d'action en bouton scindé
        # (voir `_split_rects`) et pastille « Installation ».
        self.search_mode = bool(search_mode)
        if self.search_mode:
            self.UPDATE_ACTIVE_TITLE = "Installation"
        self._pressed = None
        self.compact = False
        # Option « Lancer l'application au clic sur son nom » (défaut : non).
        self.launch_on_title = False
        self._hover_row = -1
        self._icon_cache: dict = {}
        # Lignes en cours : identifiées par `installation_id` (le proxy
        # trie et filtre : aucun index n'est mémorisé durablement).
        # Dict utilisé comme ensemble ordonné ; la dernière clé est la plus
        # récemment activée.
        self._active_ids: dict[str, None] = {}
        self._active_hint = -1
        # Progression PAR LIGNE (clé installation_id) des seules lignes
        # d'installation : {"state": "progress"|"error", "fraction": float|
        # None, "label": str|None}. Une ligne active sans entrée ici est
        # une ligne d'analyse : barre indéterminée, jamais de pilule.
        self._rows: dict[str, dict] = {}
        # Progression « par défaut » (set_active_progress sans ligne active).
        self._default_fraction: float | None = None
        self._default_label: str | None = None
        self.phase = 0.0
        self._dots = 0
        self._clock = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setInterval(self.ANIMATION_INTERVAL_MS)
        self._timer.timeout.connect(self._tick)

    # ---- données -------------------------------------------------------

    @staticmethod
    def _source_row(index):
        model = index.model()
        if hasattr(model, "mapToSource"):
            index = model.mapToSource(index)
            model = model.sourceModel()
        if hasattr(model, "rows") and 0 <= index.row() < len(model.rows):
            return model.rows[index.row()]
        return {}

    @staticmethod
    def _source_model(index):
        model = index.model()
        return model.sourceModel() if hasattr(model, "sourceModel") else model

    def _icon_for(self, index, row):
        """Icône arrondie de l'application, ou pastille à initiale."""
        size = theme.APP_ICON_SIZE
        radius = theme.RADIUS_MD
        provider = getattr(self._source_model(index), "icon_pixmap", None)
        source = provider(row) if callable(provider) else None
        if isinstance(source, QPixmap) and not source.isNull():
            key = ("icon", source.cacheKey())
            builder = lambda: rounded_pixmap(source, size, radius)
        else:
            letter = self._title_text(row).strip()[:1].upper()
            key = ("initial", letter)
            builder = lambda: initial_pixmap(letter, size, radius)
        if key not in self._icon_cache:
            if len(self._icon_cache) > 512:
                self._icon_cache.clear()
            self._icon_cache[key] = builder()
        return self._icon_cache[key]

    @staticmethod
    def icon_rect(rect, compact=False):
        """Zone de l'icône, à gauche du nom (alignée sur le titre)."""
        size = theme.APP_ICON_SIZE
        top = (
            rect.top() + theme.SPACE_MD
            if compact
            else rect.center().y() - size // 2
        )
        return QRect(rect.left() + theme.SPACE_MD, top, size, size)

    @staticmethod
    def text_left(rect):
        """Abscisse du texte, décalée de la largeur de l'icône."""
        return (
            rect.left()
            + theme.SPACE_MD
            + theme.APP_ICON_SIZE
            + theme.SPACE_MD
        )

    # ---- géométrie (partagée par paint, editorEvent et le curseur) ------

    @staticmethod
    def _hide_rect(rect):
        return QRect(rect.right() - 178, rect.center().y() - 14, 170, 28)

    @staticmethod
    def _update_rect(rect):
        """Pilule « Mettre à jour », bornée à la largeur de la cellule."""
        width = min(
            ProviderCellDelegate.UPDATE_WIDTH,
            max(0, rect.width() - 2 * theme.SPACE_SM),
        )
        height = ProviderCellDelegate.UPDATE_HEIGHT
        return QRect(
            rect.center().x() - width // 2,
            rect.center().y() - height // 2,
            width,
            height,
        )

    @staticmethod
    def _compact_update_rect(zone):
        """Pilule « Mettre à jour » de la vue compacte, centrée dans `zone`."""
        width = min(ProviderCellDelegate.UPDATE_WIDTH, zone.width())
        height = min(ProviderCellDelegate.UPDATE_HEIGHT, zone.height())
        return QRect(
            zone.left() + (zone.width() - width) // 2,
            zone.top() + (zone.height() - height) // 2,
            width,
            height,
        )

    def _compact_update_shown(self, row) -> bool:
        """Bouton compact présent et cliquable (pas de pilule d'installation)."""
        return (
            compact_update_visible(row)
            and self._pill_state(self._row_key(row)) is None
        )

    @staticmethod
    def _badge_rect(rect):
        """Même géométrie de pastille pour tous les états."""
        width = min(
            max(0, rect.width() - 2 * theme.SPACE_SM), 124
        )
        return QRect(
            rect.center().x() - width // 2,
            rect.center().y() - theme.BADGE_HEIGHT // 2,
            width,
            theme.BADGE_HEIGHT,
        )

    @staticmethod
    def _split_rects(rect):
        """Bouton scindé de la colonne Action (mode Search) : (ensemble,
        zone principale, chevron), centré et borné à la largeur de la cellule.
        """
        arrow_width = theme.COMPACT_SOURCE_ARROW_WIDTH
        width = min(
            ProviderCellDelegate.UPDATE_WIDTH + arrow_width,
            max(0, rect.width() - 2 * theme.SPACE_SM),
        )
        height = ProviderCellDelegate.UPDATE_HEIGHT
        full = QRect(
            rect.center().x() - width // 2,
            rect.center().y() - height // 2,
            width,
            height,
        )
        arrow_width = min(arrow_width, width // 2)
        main = QRect(full.left(), full.top(), width - arrow_width, height)
        arrow = QRect(main.right() + 1, full.top(), arrow_width, height)
        return full, main, arrow

    def _row_label(self, data) -> str:
        """Libellé de la ligne (`action_label`), à défaut celui du délégué."""
        return str(data.get("action_label") or "") or self.action_label

    def _split_label(self, data) -> str:
        if data.get("mode") == "install":
            return t(self._row_label(data))
        return t("Ouvrir")

    def _split_action(self, data, rect, pos):
        """Action du bouton scindé à `pos` : (nom, charge utile)."""
        _, main, arrow = self._split_rects(rect)
        if data.get("has_menu") and arrow.contains(pos):
            return "source_menu", None
        if main.contains(pos):
            if data.get("mode") == "install":
                if data.get("can_update") and not data.get("installed"):
                    return "update", None
            elif data.get("open_url"):
                return "link", data["open_url"]
        return None, None

    def split_tooltip(self, data, title, rect, pos) -> str | None:
        """Infobulle du bouton scindé (jamais d'URL : elle peut porter une
        clé d'API)."""
        full, main, arrow = self._split_rects(rect)
        if not full.contains(pos):
            return None
        if data.get("has_menu") and arrow.contains(pos):
            return t("Ouvrir la page, ouvrir le lien torrent ou copier un lien")
        if data.get("installed"):
            return t("Installé")
        if data.get("mode") == "install":
            if data.get("can_update"):
                label = t(self._row_label(data))
                tail = t(
                    "remplace l'application installée"
                    if data.get("action_label") == "Mettre à jour"
                    else "télécharge puis installe l'application"
                )
                return f"{label} {title} (torrent, aria2) — {tail}"
            return t(str(data.get("reason") or "")) or None
        return (
            t("Ouvrir la page de la source") if data.get("open_url") else None
        )

    @classmethod
    def standard_layout(cls, rect, with_hide=True):
        """Rects de la cellule Application en vue standard."""
        left = cls.text_left(rect)
        hide = (
            cls._hide_rect(rect)
            if with_hide
            else QRect(rect.right() - theme.SPACE_MD, rect.center().y(), 0, 0)
        )
        width = max(0, hide.left() - left - theme.SPACE_LG)
        center = rect.center().y()
        return {
            "icon": cls.icon_rect(rect),
            "title": QRect(left, center - 23, width, 22),
            "subtitle": QRect(left, center + 2, width, 20),
            "hide": hide,
        }

    def _title_action(self):
        return ("application", None) if self.launch_on_title else (None, None)

    def hit_action(self, index, rect, pos, font):
        """Action déclenchée à `pos` : (nom, charge utile) ou (None, None).

        Aucune zone par défaut : seules les zones explicites agissent.
        """
        data = index.data(Qt.UserRole)
        kind = data.get("kind") if isinstance(data, dict) else None

        if index.column() == 1:
            row = self._source_row(index)
            if self.compact:
                grid = compact_grid(rect, font)
                best = row.get("best_update")
                if best:
                    # Chevron : menu des sources ; zone principale : page.
                    if grid["source_arrow"].contains(pos):
                        return "source_menu", None
                    if best.get("url") and grid["source_main"].contains(pos):
                        return "link", best["url"]
                if (
                    self._compact_update_shown(row)
                    and self._compact_update_rect(grid["update"]).contains(pos)
                ):
                    return "update", None
                if grid["icon"].contains(pos) or grid["name"].contains(pos):
                    return self._title_action()
                return None, None

            layout = self.standard_layout(rect, not self.search_mode)
            if layout["hide"].contains(pos):
                return "hide", None
            if row.get("official_url") and layout["subtitle"].contains(pos):
                return "link", row["official_url"]
            if layout["icon"].contains(pos) or layout["title"].contains(pos):
                return self._title_action()
            return None, None

        if kind == "provider_cell":
            url = data.get("update_url")
            if (
                url
                and data.get("state") in {"available", "current"}
                and self._badge_rect(rect).contains(pos)
            ):
                return "link", url
        elif kind == "torrent_downloads" and data.get("split"):
            key = self._row_key(self._source_row(index))
            if self._pill_state(key) is None:
                return self._split_action(data, rect, pos)
        elif kind == "torrent_downloads" and data.get("can_update"):
            if (
                self._update_rect(rect).contains(pos)
                and self._pill_state(self._row_key(self._source_row(index)))
                is None
            ):
                return "update", None

        return None, None

    # ---- ligne en cours d'analyse ---------------------------------------

    @property
    def active_row(self) -> str | None:
        """Dernière ligne activée, ou None."""
        return next(reversed(self._active_ids), None)

    @property
    def active_rows(self) -> tuple[str, ...]:
        return tuple(self._active_ids)

    def animation_running(self) -> bool:
        return self._timer.isActive()

    def _sync_timer(self) -> None:
        """Le timer ne tourne que tant qu'au moins une ligne est active."""
        if not self._active_ids:
            self._timer.stop()
        elif not self._timer.isActive():
            self.phase = 0.0
            self._dots = 0
            self._clock.restart()
            self._timer.start()

    def set_active_row(self, key: str | None) -> None:
        """Remplace les lignes actives par {key} ; None les efface.

        Les progressions des lignes retirées sont supprimées (pas les
        échecs, qui s'affichent brièvement après la fin des travaux).
        """
        key = key or None
        previous = list(self._active_ids)
        self._active_ids = {key: None} if key else {}
        self._active_hint = -1
        for old in previous:
            if old != key:
                self._drop_progress(old)
        if key is None:
            self._default_fraction = None
            self._default_label = None
        self._sync_timer()

        for old in previous:
            if old != key:
                self._invalidate_row(old)
        if key is not None and key not in previous:
            self._invalidate_row(key)

    def activate_row(self, key: str | None) -> None:
        """Ajoute `key` aux lignes actives (plusieurs possibles).

        Une ligne ainsi activée est une ligne d'analyse : barre indéterminée
        et fond « en cours », mais jamais la pilule d'installation (réservée
        aux lignes enregistrées par `set_row_progress`).
        """
        if not key:
            return
        if key in self._active_ids:
            # Réactivation : devient la plus récente.
            del self._active_ids[key]
        self._active_ids[key] = None
        self._active_hint = -1
        self._sync_timer()
        self._invalidate_row(key)

    def deactivate_row(self, key: str | None) -> None:
        """Retire `key` des lignes actives et sa progression d'installation."""
        if not key:
            return
        dropped = self._drop_progress(key)
        if key not in self._active_ids:
            if dropped:
                self._invalidate_row(key)
            return
        del self._active_ids[key]
        self._active_hint = -1
        if not self._active_ids:
            self._default_fraction = None
            self._default_label = None
        self._sync_timer()
        self._invalidate_row(key)

    # ---- progression par ligne (installations en parallèle) -------------

    @staticmethod
    def _clamp_fraction(fraction) -> float | None:
        if fraction is None:
            return None
        try:
            return min(1.0, max(0.0, float(fraction)))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _clean_label(label) -> str | None:
        text = str(label).strip() if label is not None else ""
        return text or None

    def _drop_progress(self, key) -> bool:
        """Supprime la progression (pas l'échec) de `key` ; vrai si retirée."""
        entry = self._rows.get(key)
        if entry is not None and entry["state"] == "progress":
            del self._rows[key]
            return True
        return False

    def _pill_state(self, key) -> dict | None:
        """Entrée d'installation de la ligne `key` (progression ou échec)."""
        return self._rows.get(key) if key else None

    @property
    def install_rows(self) -> tuple[str, ...]:
        """Clés des lignes en cours d'installation (hors échecs)."""
        return tuple(
            key for key, entry in self._rows.items()
            if entry["state"] == "progress"
        )

    def row_progress(self, key) -> tuple[float | None, str | None] | None:
        """(fraction, libellé) de l'installation de `key`, ou None."""
        entry = self._rows.get(key) if key else None
        if entry is None:
            return None
        return entry["fraction"], entry["label"]

    def row_state(self, key) -> str | None:
        """« progress », « queued », « error » ou None (ligne sans pilule)."""
        entry = self._rows.get(key) if key else None
        if entry is None:
            return None
        if entry["state"] == "error":
            return "error"
        if entry["fraction"] is None and entry["label"] == self.QUEUED_LABEL:
            return "queued"
        return "progress"

    def row_error(self, key) -> str | None:
        """Message d'échec affiché pour `key`, ou None."""
        entry = self._rows.get(key) if key else None
        if entry is not None and entry["state"] == "error":
            return entry["label"]
        return None

    def set_row_progress(
        self, key: str | None, fraction: float | None,
        label: str | None = None,
    ) -> None:
        """Progression propre à la ligne `key` (0..1, None = indéterminée).

        Enregistre la ligne comme installation (pilule verte « Mise à jour
        N % » + étape) et l'active (fond, barre déterminée). `label` vide :
        « En cours… » ; `(None, "En attente…")` = installation en file.
        """
        if not key:
            return
        entry = {
            "state": "progress",
            "fraction": self._clamp_fraction(fraction),
            "label": self._clean_label(label),
        }
        if self._rows.get(key) == entry and key in self._active_ids:
            return
        self._rows[key] = entry
        if key not in self._active_ids:
            self._active_ids[key] = None
            self._active_hint = -1
            self._sync_timer()
        self._invalidate_row(key)

    def clear_row_progress(self, key: str | None) -> None:
        """Retire la pilule (progression ou échec) de `key` et la désactive."""
        if not key or key not in self._rows:
            return
        del self._rows[key]
        if key in self._active_ids:
            del self._active_ids[key]
            self._active_hint = -1
            self._sync_timer()
        self._invalidate_row(key)

    def set_row_error(
        self, key: str | None, message: str | None,
        timeout_ms: int | None = ERROR_DISPLAY_MS,
    ) -> None:
        """Affiche la pilule rouge « Échec » + `message` sur la ligne `key`.

        La ligne cesse d'être active (plus de barre). L'échec disparaît seul
        après `timeout_ms` (0 ou None : jusqu'à `clear_row_progress`).
        """
        if not key:
            return
        entry = {
            "state": "error",
            "fraction": None,
            "label": self._clean_label(message) or "Erreur",
        }
        self._rows[key] = entry
        if key in self._active_ids:
            del self._active_ids[key]
            self._active_hint = -1
            self._sync_timer()
        self._invalidate_row(key)
        if timeout_ms and timeout_ms > 0:
            QTimer.singleShot(
                int(timeout_ms), self, lambda: self._expire_error(key, entry)
            )

    def _expire_error(self, key, entry) -> None:
        if self._rows.get(key) is entry:
            self.clear_row_progress(key)

    def set_active_progress(
        self, fraction: float | None, label: str | None = None
    ) -> None:
        """Compatibilité : progression de la DERNIÈRE ligne active.

        Équivaut à `set_row_progress(active_row, ...)`. Sans ligne active (ou
        sans information : `(None, None)` sur une ligne d'analyse), la valeur
        est mémorisée comme progression par défaut. `label` est le texte de
        l'étape sous « Mise à jour N % » ; None (ou vide) : « En cours… ».
        """
        value = self._clamp_fraction(fraction)
        text = self._clean_label(label)
        key = self.active_row
        if key is not None:
            entry = self._rows.get(key)
            if entry is None and (value is not None or text is not None):
                self.set_row_progress(key, value, text)
                return
            if entry is not None and entry["state"] == "progress":
                self.set_row_progress(key, value, text)
                return
        if value == self._default_fraction and text == self._default_label:
            return
        self._default_fraction = value
        self._default_label = text
        for active in list(self._active_ids):
            if active in self._rows:
                self._invalidate_row(active)

    def _entry_for(self, key=None) -> dict:
        """Entrée de `key` ; sans clé : dernière ligne active, puis défaut."""
        if key is None:
            for candidate in reversed(self._rows):
                if self._rows[candidate]["state"] == "progress":
                    key = candidate
                    break
        entry = self._rows.get(key) if key else None
        if entry is not None:
            return entry
        return {
            "state": "progress",
            "fraction": self._default_fraction,
            "label": self._default_label,
        }

    @property
    def _active_fraction(self) -> float | None:
        """Compatibilité : fraction de la dernière installation (ou défaut)."""
        return self._entry_for()["fraction"]

    @property
    def _active_label(self) -> str | None:
        return self._entry_for()["label"]

    def active_text(self, key: str | None = None) -> str:
        """Texte complet de la pilule de `key` (infobulle, sans élision)."""
        title, stage = self._active_lines(key)
        return f"{title} — {stage}"

    @staticmethod
    def _active_pill_rect(rect):
        """Pilule à deux lignes : largeur de la cellule moins 2 marges."""
        width = max(0, rect.width() - 2 * theme.SPACE_SM)
        height = min(
            ProviderCellDelegate.UPDATE_ACTIVE_HEIGHT,
            max(0, rect.height() - 2 * theme.SPACE_SM),
        )
        return QRect(
            rect.center().x() - width // 2,
            rect.center().y() - height // 2,
            width,
            height,
        )

    def _active_lines(self, key: str | None = None) -> tuple[str, str]:
        """(titre, étape) tels que peints, avant élision."""
        entry = self._entry_for(key)
        if entry["state"] == "error":
            return t(self.UPDATE_ERROR_TITLE), t(entry["label"] or "Erreur")
        fraction = entry["fraction"]
        active = t(self.UPDATE_ACTIVE_TITLE)
        if fraction is None:
            title = f"{active}…"
        else:
            title = f"{active} {round(fraction * 100)}%"
        return title, t(entry["label"] or self.UPDATE_ACTIVE_DEFAULT_LABEL)

    @staticmethod
    def _row_key(row):
        # Une ligne de recherche qui met à jour une application de
        # l'inventaire porte la clé de cette installation (pastille commune
        # aux deux vues).
        key = row.get("install_key") or row.get("installation_id")
        if key:
            return key
        try:
            return installation_id(row)
        except ValueError:
            return None

    def is_active_index(self, index) -> bool:
        """Vrai si l'index (proxy) appartient à la ligne en cours."""
        if not self._active_ids or not index.isValid():
            return False
        return self._row_key(self._source_row(index)) in self._active_ids

    def _tick(self):
        elapsed = self._clock.elapsed()
        self.phase = (elapsed % self.ANIMATION_PERIOD_MS) / (
            self.ANIMATION_PERIOD_MS
        )
        dots = (elapsed // DOTS_INTERVAL_MS) % 3
        dots_changed = dots != self._dots
        self._dots = dots
        table = self.parent()
        proxy = table.model() if isinstance(table, QTableView) else None
        source = getattr(proxy, "sourceModel", lambda: proxy)()
        rows = getattr(source, "rows", None)
        if rows is not None:  # ligne supprimée sans deactivate_row : on la lâche
            present = {self._row_key(r) for r in rows}
            gone = [k for k in self._active_ids if k not in present]
            for key in gone:
                del self._active_ids[key]
            if gone:
                self._active_hint = -1
                self._sync_timer()
        for key in list(self._active_ids):
            entry = self._rows.get(key)
            if (
                entry is not None
                and entry["state"] == "progress"
                and entry["fraction"] is not None
                and not dots_changed
            ):
                continue  # barre déterminée : seuls les points s'animent
            self._invalidate_row(key)

    @staticmethod
    def _row_span(table):
        """Abscisses (viewport) de gauche et largeur de toute la ligne."""
        header = table.horizontalHeader()
        return -header.offset(), header.length()

    def _row_rect(self, key) -> QRect:
        """Rect viewport de la ligne `key`, résolu à l'instant T (proxy)."""
        table = self.parent()
        if key is None or not isinstance(table, QTableView):
            return QRect()
        proxy = table.model()
        if proxy is None:
            return QRect()
        source = proxy.sourceModel() if hasattr(proxy, "sourceModel") else proxy
        rows = getattr(source, "rows", None) or []

        # L'indice mémorisé n'est fiable que pour une seule ligne active.
        single = len(self._active_ids) == 1 and key in self._active_ids
        position = -1
        if single and 0 <= self._active_hint < len(rows):
            if self._row_key(rows[self._active_hint]) == key:
                position = self._active_hint
        if position < 0:
            for candidate, row in enumerate(rows):
                if self._row_key(row) == key:
                    position = candidate
                    break
        if position < 0:
            return QRect()
        if single:
            self._active_hint = position

        index = source.index(position, 0)
        if source is not proxy:
            index = proxy.mapFromSource(index)
        if not index.isValid() or table.isRowHidden(index.row()):
            return QRect()
        left, width = self._row_span(table)
        return QRect(
            left,
            table.rowViewportPosition(index.row()),
            width,
            table.rowHeight(index.row()),
        )

    def _invalidate_row(self, key) -> None:
        """Repeint uniquement la ligne `key` (jamais le viewport entier)."""
        rect = self._row_rect(key)
        if rect.isValid() and not rect.isEmpty():
            self.parent().viewport().update(rect)

    # ---- peinture ------------------------------------------------------

    def _background(self, painter, option, index):
        """Fond plat : ligne active, puis sélection et survol discrets."""
        if self.is_active_index(index):
            color = theme.BG_ACTIVE_ROW
        elif option.state & QStyle.StateFlag.State_Selected:
            color = theme.BG_SELECTION
        elif index.row() == self._hover_row:
            color = theme.BG_HOVER
        else:
            color = theme.BG_SURFACE
        painter.fillRect(option.rect, QColor(color))

    def _active_bar(self, painter, option, key=None):
        """Barre de chargement : piste fine et segment qui glisse.

        Déterminée pour une ligne d'installation avec sa propre fraction,
        indéterminée (segment qui glisse) pour les lignes d'analyse.

        Le segment est calculé en coordonnées viewport sur la largeur
        totale de la ligne : il reste continu d'une cellule à l'autre, chaque
        cellule n'en dessinant que sa part (clip sur son rect).
        """
        rect = option.rect
        table = self.parent()
        if isinstance(table, QTableView):
            left, width = self._row_span(table)
        else:
            left, width = rect.left(), rect.width()
        width = max(1, width)

        bar = QRect(
            rect.left(),
            rect.bottom() - self.BAR_HEIGHT + 1,
            rect.width(),
            self.BAR_HEIGHT,
        )
        entry = self._rows.get(key) if key else None
        fraction = (
            entry["fraction"]
            if entry is not None and entry["state"] == "progress"
            else None
        )
        if fraction is not None:
            painter.save()
            painter.setClipRect(bar, Qt.IntersectClip)
            painter.fillRect(bar, QColor(theme.ACTIVE_BAR_TRACK))
            painter.fillRect(
                QRectF(left, bar.top(), width * fraction, bar.height()),
                QColor(theme.ACTIVE_BAR),
            )
            painter.restore()
            return

        segment = width * self.SEGMENT_RATIO
        segment = min(
            width, max(self.SEGMENT_MIN, min(self.SEGMENT_MAX, segment))
        )
        head = left - segment + self.phase * (width + segment)

        accent = QColor(theme.ACTIVE_BAR)
        faded = QColor(accent)
        faded.setAlpha(0)
        gradient = QLinearGradient(head, 0, head + segment, 0)
        gradient.setColorAt(0.0, faded)
        gradient.setColorAt(0.5, accent)
        gradient.setColorAt(1.0, faded)

        painter.save()
        painter.setClipRect(bar, Qt.IntersectClip)
        painter.fillRect(bar, QColor(theme.ACTIVE_BAR_TRACK))
        painter.fillRect(
            QRectF(head, bar.top(), segment, bar.height()), QBrush(gradient)
        )
        painter.restore()

    @staticmethod
    def _separator(painter, option):
        """Bordure fine sous chaque cellule (séparation des lignes)."""
        painter.save()
        painter.setPen(QPen(QColor(theme.SEPARATOR), 1))
        painter.drawLine(
            option.rect.left(),
            option.rect.bottom(),
            option.rect.right(),
            option.rect.bottom(),
        )
        painter.restore()

    def paint(self, painter, option, index):
        data = index.data(Qt.UserRole)
        kind = data.get("kind") if isinstance(data, dict) else None
        active = self.is_active_index(index)

        if index.column() == 1:
            self._paint_application(painter, option, index)
        elif kind == "provider_cell":
            self._paint_provider(painter, option, index, data)
        elif kind == "torrent_downloads":
            self._paint_update(painter, option, index, data)
        elif active:
            # Style natif : fond « en cours » d'abord, sans sélection ni
            # survol (le QSS repeindrait sinon son propre fond).
            painter.fillRect(option.rect, QColor(theme.BG_ACTIVE_ROW))
            native = QStyleOptionViewItem(option)
            native.state &= ~(
                QStyle.StateFlag.State_Selected
                | QStyle.StateFlag.State_MouseOver
            )
            super().paint(painter, native, index)
        else:
            super().paint(painter, option, index)

        if active:
            self._active_bar(
                painter, option, self._row_key(self._source_row(index))
            )
        else:
            self._separator(painter, option)

    @staticmethod
    def _title_text(row):
        return str(row.get("display_name") or row.get("name") or "")

    def _paint_application(self, painter, option, index):
        self._background(painter, option, index)
        row = self._source_row(index)
        painter.save()
        painter.setClipRect(option.rect)

        if self.compact:
            self._paint_compact(painter, option, index, row)
        else:
            self._paint_standard(painter, option, index, row)
        painter.restore()

    def _paint_hide_zone(self, painter, option, hide_rect):
        font = _small_font(option.font)
        painter.setFont(font)
        painter.setPen(QColor(theme.TEXT_MUTED))
        text = QFontMetrics(font).elidedText(
            t("Ignorer les mises à jour"), Qt.ElideRight, hide_rect.width()
        )
        painter.drawText(hide_rect, Qt.AlignCenter, text)

    def _paint_title(self, painter, font, rect, row):
        """Nom (prioritaire) puis, si la ligne s'installe, l'étape en italique."""
        metrics = QFontMetrics(font)
        painter.setFont(font)
        painter.setPen(QColor(theme.TEXT_PRIMARY))
        name = metrics.elidedText(
            self._title_text(row), Qt.ElideRight, rect.width()
        )
        painter.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, name)
        entry = self._rows.get(self._row_key(row))
        if entry is None or entry["state"] != "progress":
            return
        gap = metrics.horizontalAdvance(" ")
        left = rect.left() + metrics.horizontalAdvance(name) + gap
        width = rect.right() + 1 - left
        if width <= 0:
            return
        italic = _small_font(font)
        italic.setItalic(True)
        detail = stage_suffix(
            entry["label"] or self.UPDATE_ACTIVE_DEFAULT_LABEL, self._dots
        )
        painter.setFont(italic)
        painter.setPen(QColor(theme.TEXT_SECONDARY))
        painter.drawText(
            QRect(left, rect.top(), width, rect.height()),
            Qt.AlignLeft | Qt.AlignVCenter,
            QFontMetrics(italic).elidedText(detail, Qt.ElideRight, width),
        )

    def _paint_standard(self, painter, option, index, row):
        layout = self.standard_layout(option.rect, not self.search_mode)
        painter.drawPixmap(layout["icon"], self._icon_for(index, row))

        self._paint_title(painter, _title_font(option.font), layout["title"], row)

        if self.search_mode:
            subtitle = str(row.get("subtitle") or "")
            color = theme.TEXT_SECONDARY
        else:
            subtitle, color = version_presentation(active_view(row))
        small = _small_font(option.font)
        painter.setFont(small)
        painter.setPen(QColor(color))
        zone = layout["subtitle"]
        painter.drawText(
            zone,
            Qt.AlignLeft | Qt.AlignVCenter,
            QFontMetrics(small).elidedText(
                subtitle, Qt.ElideRight, zone.width()
            ),
        )

        if not self.search_mode:
            self._paint_hide_zone(painter, option, layout["hide"])

    def _paint_compact(self, painter, option, index, row):
        grid = compact_grid(option.rect, option.font)
        best = row.get("best_update")
        painter.setRenderHint(QPainter.Antialiasing)
        painter.drawPixmap(grid["icon"], self._icon_for(index, row))

        self._paint_title(painter, _title_font(option.font), grid["name"], row)

        small = _small_font(option.font)
        metrics = QFontMetrics(small)
        painter.setFont(small)

        installed = str(row.get("version") or t("inconnue"))
        painter.setPen(QColor(theme.TEXT_SECONDARY))
        painter.drawText(
            grid["installed"],
            Qt.AlignLeft | Qt.AlignVCenter,
            metrics.elidedText(
                installed, Qt.ElideRight, grid["installed"].width()
            ),
        )

        if best:
            self._paint_source_button(painter, grid, best, small)

        key = self._row_key(row)
        if self._pill_state(key) is not None:
            self._paint_active_pill(
                painter, option.rect, small, key=key, pill=grid["update"]
            )
        elif compact_update_visible(row):
            self._paint_update_button(
                painter, small, self._compact_update_rect(grid["update"])
            )

    def _paint_source_button(self, painter, grid, best, small):
        """Bouton scindé : « Site · vX.Y.Z » (page) + chevron (menu)."""
        clickable = bool(best.get("url"))
        full = grid["source"]
        main = grid["source_main"]
        arrow = grid["source_arrow"]
        if clickable:
            main_bg, main_fg = theme.SOURCE_BUTTON_BG, theme.SOURCE_BUTTON_FG
        else:
            main_bg = theme.SOURCE_BUTTON_DISABLED_BG
            main_fg = theme.SOURCE_BUTTON_DISABLED_FG

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        outline = QPainterPath()
        outline.addRoundedRect(QRectF(full), theme.RADIUS_SM, theme.RADIUS_SM)
        painter.setClipPath(outline, Qt.IntersectClip)
        painter.fillRect(main, QColor(main_bg))
        painter.fillRect(arrow, QColor(theme.SOURCE_BUTTON_BG))
        painter.fillRect(
            QRect(arrow.left(), arrow.top(), 1, arrow.height()),
            QColor(theme.SOURCE_BUTTON_DIVIDER),
        )
        painter.restore()

        painter.save()
        font = QFont(small)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor(main_fg))
        text_zone = main.adjusted(theme.SPACE_MD, 0, -theme.SPACE_SM, 0)
        painter.drawText(
            text_zone,
            Qt.AlignLeft | Qt.AlignVCenter,
            QFontMetrics(font).elidedText(
                source_button_text(best), Qt.ElideRight, text_zone.width()
            ),
        )
        self._paint_chevron(painter, arrow, theme.SOURCE_BUTTON_FG)
        painter.restore()

    @staticmethod
    def _paint_chevron(painter, rect, color):
        """Chevron « v » dessiné au trait (aucune image)."""
        cx = rect.x() + rect.width() / 2
        cy = rect.y() + rect.height() / 2
        painter.setRenderHint(QPainter.Antialiasing)
        pen = QPen(QColor(color), 1.6)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPolyline([
            QPointF(cx - 3.5, cy - 1.75),
            QPointF(cx, cy + 1.75),
            QPointF(cx + 3.5, cy - 1.75),
        ])

    @staticmethod
    def _paint_badge(painter, rect, font, state, text):
        style = theme.STATE_STYLES[state]
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(style["bg"]))
        painter.drawRoundedRect(rect, theme.RADIUS_SM, theme.RADIUS_SM)
        painter.setPen(QColor(style["fg"]))
        painter.setFont(font)
        painter.drawText(
            rect,
            Qt.AlignCenter,
            QFontMetrics(font).elidedText(
                text, Qt.ElideRight, max(0, rect.width() - 2 * theme.SPACE_SM)
            ),
        )
        painter.restore()

    def _paint_provider(self, painter, option, index, data):
        self._background(painter, option, index)
        painter.save()
        painter.setClipRect(option.rect)
        state = data.get("state") or "pending"
        if state not in theme.STATE_STYLES:
            state = "pending"
        self._paint_badge(
            painter,
            self._badge_rect(option.rect),
            _small_font(option.font),
            state,
            provider_badge_text(data),
        )
        painter.restore()

    def _paint_update(self, painter, option, index, data):
        self._background(painter, option, index)
        painter.save()
        painter.setClipRect(option.rect)
        font = _small_font(option.font)
        painter.setFont(font)

        if not data.get("links"):
            painter.setPen(QColor(theme.TEXT_MUTED))
            painter.drawText(option.rect, Qt.AlignCenter, "n/a")
            painter.restore()
            return

        key = self._row_key(self._source_row(index))
        if self._pill_state(key) is not None:
            self._paint_active_pill(painter, option.rect, font, key=key)
            painter.restore()
            return

        if data.get("split"):
            self._paint_split(painter, font, option.rect, data)
            painter.restore()
            return

        self._paint_update_button(
            painter,
            font,
            self._update_rect(option.rect),
            enabled=bool(data.get("can_update")),
        )
        painter.restore()

    def _paint_split(self, painter, font, cell, data):
        """Bouton scindé du mode Search : action principale + chevron.

        Principale : « Installer » (grisé sans installation automatique
        possible), « Ouvrir » pour une source sans torrent, ou pastille verte
        « Installé ». Le chevron ouvre le menu des liens de la ligne.
        """
        full, main, arrow = self._split_rects(cell)
        if full.width() <= 0:
            return
        installed = bool(data.get("installed"))
        mode = data.get("mode")
        enabled = (
            not installed
            and (
                bool(data.get("can_update"))
                if mode == "install"
                else bool(data.get("open_url"))
            )
        )
        if installed:
            style = theme.STATE_STYLES["current"]
            background, foreground = style["bg"], style["fg"]
            label = f"{style['icon']} {t('Installé')}"
        elif enabled:
            background, foreground = theme.UPDATE_BG, theme.UPDATE_FG
            label = self._split_label(data)
        else:
            style = theme.STATE_STYLES["pending"]
            background, foreground = style["bg"], style["fg"]
            label = self._split_label(data)

        has_menu = bool(data.get("has_menu"))
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        outline = QPainterPath()
        outline.addRoundedRect(
            QRectF(full), theme.RADIUS_MD, theme.RADIUS_MD
        )
        painter.setClipPath(outline, Qt.IntersectClip)
        painter.fillRect(
            main if has_menu else full, QColor(background)
        )
        if has_menu:
            painter.fillRect(arrow, QColor(theme.SOURCE_BUTTON_BG))
            painter.fillRect(
                QRect(arrow.left(), arrow.top(), 1, arrow.height()),
                QColor(theme.SOURCE_BUTTON_DIVIDER),
            )
        painter.restore()

        painter.save()
        bold = QFont(font)
        if enabled:
            bold.setWeight(QFont.Weight.DemiBold)
        painter.setFont(bold)
        painter.setPen(QColor(foreground))
        zone = main if has_menu else full
        painter.drawText(
            zone,
            Qt.AlignCenter,
            QFontMetrics(bold).elidedText(
                label,
                Qt.ElideRight,
                max(0, zone.width() - 2 * theme.SPACE_SM),
            ),
        )
        if has_menu:
            self._paint_chevron(painter, arrow, theme.SOURCE_BUTTON_FG)
        painter.restore()

    def _paint_update_button(self, painter, font, rect, enabled=True):
        """Pilule « Mettre à jour » (active) ou grisée, commune aux 2 vues."""
        font = QFont(font)
        if enabled:
            background, foreground = theme.UPDATE_BG, theme.UPDATE_FG
            font.setWeight(QFont.Weight.DemiBold)
        else:
            style = theme.STATE_STYLES["pending"]
            background, foreground = style["bg"], style["fg"]
        painter.save()
        painter.setFont(font)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(background))
        painter.drawRoundedRect(rect, theme.RADIUS_MD, theme.RADIUS_MD)
        painter.setPen(QColor(foreground))
        painter.drawText(
            rect,
            Qt.AlignCenter,
            QFontMetrics(font).elidedText(
                t(self.action_label),
                Qt.ElideRight,
                max(0, rect.width() - 2 * theme.SPACE_SM),
            ),
        )
        painter.restore()

    def _paint_active_pill(self, painter, cell, font, key=None, pill=None):
        """Pilule « Mise à jour N % » sans étape ; « Échec » + message (2 lignes).

        Verte pendant l'installation, rouge en cas d'échec. `pill` impose le
        rect (vue compacte) ; sinon la pilule occupe la cellule moins marges.
        """
        rect = QRect(pill) if pill is not None else self._active_pill_rect(cell)
        if rect.width() <= 0 or rect.height() <= 0:
            return
        entry = self._entry_for(key)
        failed = entry["state"] == "error"
        background = theme.UPDATE_ERROR_BG if failed else theme.UPDATE_ACTIVE_BG
        foreground = theme.UPDATE_ERROR_FG if failed else theme.UPDATE_ACTIVE_FG
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(background))
        painter.drawRoundedRect(rect, theme.RADIUS_MD, theme.RADIUS_MD)

        title, stage = self._active_lines(key)
        title_font = QFont(font)
        title_font.setPixelSize(theme.FONT_HEADER_PX)
        title_font.setWeight(QFont.Weight.DemiBold)
        stage_font = QFont(font)
        stage_font.setPixelSize(theme.FONT_CAPTION_PX)
        title_metrics = QFontMetrics(title_font)
        stage_metrics = QFontMetrics(stage_font)

        inner = QRect(rect).adjusted(theme.SPACE_XS, 0, -theme.SPACE_XS, 0)
        # Étape dans la colonne du nom (pas dans le bouton) ; échec : 2 lignes.
        show_stage = failed
        total = title_metrics.height() + (
            stage_metrics.height() if show_stage else 0
        )
        top = rect.top() + max(0, (rect.height() - total) // 2)
        title_rect = QRect(
            inner.left(), top, inner.width(), title_metrics.height()
        )
        stage_rect = QRect(
            inner.left(),
            title_rect.bottom() + 1,
            inner.width(),
            stage_metrics.height(),
        )

        painter.setPen(QColor(foreground))
        painter.setFont(title_font)
        painter.drawText(
            title_rect,
            Qt.AlignCenter,
            title_metrics.elidedText(title, Qt.ElideRight, inner.width()),
        )
        if show_stage:
            painter.setFont(stage_font)
            painter.drawText(
                stage_rect,
                Qt.AlignCenter,
                stage_metrics.elidedText(stage, Qt.ElideRight, inner.width()),
            )
        painter.restore()

    # ---- interactions --------------------------------------------------

    def eventFilter(self, obj, event):
        """Curseur main uniquement au-dessus d'une zone cliquable.

        À installer sur le viewport de la vue (parent du délégué).
        """
        table = self.parent()
        if event.type() == QEvent.Leave:
            obj.unsetCursor()
            self._set_hover_row(obj, -1)
        elif event.type() == QEvent.MouseMove and hasattr(table, "indexAt"):
            pos = event.position().toPoint()
            index = table.indexAt(pos)
            self._set_hover_row(obj, index.row() if index.isValid() else -1)
            action = None
            if index.isValid():
                action, _ = self.hit_action(
                    index, table.visualRect(index), pos, table.font()
                )
            if action:
                obj.setCursor(QCursor(Qt.PointingHandCursor))
            else:
                obj.unsetCursor()
        return False

    def _set_hover_row(self, viewport, row):
        if row != self._hover_row:
            self._hover_row = row
            viewport.update()

    def editorEvent(self, event, model, option, index):
        if not isinstance(event, QMouseEvent):
            return super().editorEvent(event, model, option, index)
        if event.button() != Qt.LeftButton:
            return False

        action, payload = self.hit_action(
            index, option.rect, event.position().toPoint(), option.font
        )

        key = (index.row(), index.column(), action, payload)
        if event.type() == QEvent.MouseButtonPress:
            self._pressed = key
            return action is not None

        if event.type() == QEvent.MouseButtonRelease:
            pressed = self._pressed
            self._pressed = None
            if action is None or pressed != key:
                return False

            if action == "application":
                self.application_clicked.emit(index)
            elif action == "hide":
                self.hide_requested.emit(index)
            elif action == "link":
                self.link_requested.emit(payload)
            elif action == "update":
                self.update_clicked.emit(index)
            elif action == "source_menu":
                self.source_menu_requested.emit(
                    index, self._menu_anchor(option, event)
                )
            return True

        return False

    def _menu_anchor(self, option, event) -> QPoint:
        """Position globale du menu source : sous le bouton, bord gauche."""
        table = self.parent()
        if isinstance(table, QTableView):
            if self.search_mode:
                local = self._split_rects(option.rect)[0].bottomLeft()
            else:
                grid = compact_grid(option.rect, option.font)
                local = grid["source"].bottomLeft()
            return table.viewport().mapToGlobal(local + QPoint(0, 1))
        return event.globalPosition().toPoint()

    def helpEvent(self, event, view, option, index):
        """Infobulles : pilule d'installation, bouton source et mise à jour."""
        if not index.isValid() or event.type() != QEvent.ToolTip:
            return super().helpEvent(event, view, option, index)

        data = index.data(Qt.UserRole)
        if (
            isinstance(data, dict)
            and data.get("kind") == "torrent_downloads"
            and data.get("links")
        ):
            key = self._row_key(self._source_row(index))
            if self._pill_state(key) is not None:
                QToolTip.showText(
                    event.globalPos(), self.active_text(key), view
                )
                return True

        if (
            isinstance(data, dict)
            and data.get("kind") == "torrent_downloads"
            and data.get("split")
        ):
            text = self.split_tooltip(
                data,
                self._title_text(self._source_row(index)),
                option.rect,
                event.pos(),
            )
            if text:
                QToolTip.showText(event.globalPos(), text, view)
                return True

        if self.compact and index.column() == 1:
            row = self._source_row(index)
            key = self._row_key(row)
            grid = compact_grid(option.rect, option.font)
            pos = event.pos()
            best = row.get("best_update")
            text = None
            if self._pill_state(key) is not None:
                if grid["update"].contains(pos):
                    text = self.active_text(key)
            elif (
                compact_update_visible(row)
                and self._compact_update_rect(grid["update"]).contains(pos)
            ):
                action = row["update_action"]
                text = t(
                    "{label} {name} vers {version} (torrent, aria2) — "
                    "remplace l'application existante",
                    label=t(self.action_label), name=self._title_text(row),
                    version=action["version"],
                )
            if text is None and best and grid["source"].contains(pos):
                text = source_tooltip(best)
            if text is not None:
                QToolTip.showText(event.globalPos(), text, view)
                return True
        return super().helpEvent(event, view, option, index)

    def sizeHint(self, option, index):
        base = super().sizeHint(option, index)
        height = theme.COMPACT_ROW_HEIGHT if self.compact else theme.ROW_HEIGHT
        return QSize(base.width(), max(height, base.height()))
