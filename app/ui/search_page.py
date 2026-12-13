"""Page du mode Search : saisie d'une requête, progression réelle, résultats."""

from dataclasses import dataclass, field

from PySide6.QtCore import QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.core.search_relevance import clean_query
from app.ui import theme
from app.ui.i18n import t
from app.ui.main_window_parts.results_table import build_results_table
from app.ui.main_window_parts.search_field import build_search_field
from app.ui.provider_cell_delegate import ProviderCellDelegate
from app.ui.search_model import SearchResultsModel, mask_url
from app.ui.search_worker import GLOBAL_ERROR_KEY, PREPARING
from app.ui.state_widgets import EmptyStateOverlay

PLACEHOLDER = "Rechercher une application…"
INSTRUCTION = (
    "Saisis le nom d'une application, puis lance la recherche (Entrée).\n"
    "Chaque recherche remplace les résultats précédents."
)
LOADING = "Recherche en cours…"
ACTION_LABEL = "Installer"
NO_SOURCE = "Aucune source disponible pour la recherche libre"
ALL_FAILED = "Recherche impossible : sources en erreur"
EMPTY_HINT = "Saisis le nom d'une application à rechercher."
# Au-delà de ce nombre de lignes, « Vider » demande confirmation.
CLEAR_CONFIRM_THRESHOLD = 10
# Éléments cités au plus dans la ligne d'état, longueur max. d'un nom.
STATUS_LIST_LIMIT = 3
STATUS_TERM_MAX = 40


def _plural(count: int, singular: str, plural: str) -> str:
    return f"{count} {t(singular if count == 1 else plural)}"


def _shorten(text: str, limit: int = STATUS_TERM_MAX) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _listing(items, limit: int = STATUS_LIST_LIMIT) -> str:
    """« a, b, c +2 » : au plus `limit` éléments cités."""
    items = [_shorten(item) for item in items]
    shown = ", ".join(items[:limit])
    return shown + (f" +{len(items) - limit}" if len(items) > limit else "")


@dataclass
class RunStats:
    """Bilan d'une recherche (une requête, tous ses providers)."""

    query: str = ""
    added: int = 0
    duplicates: int = 0
    # Nombre de résultats reçus ; None tant que la recherche n'a rien rendu.
    found: int | None = None
    errors: dict = field(default_factory=dict)
    skipped: list = field(default_factory=list)
    keys: set = field(default_factory=set)
    # Toutes les sources interrogées ont échoué.
    failed: bool = False


def summarize(stats: RunStats, label_of=lambda name: name) -> tuple[str, str]:
    """(ligne d'état, infobulle détaillée) d'une recherche.

    Ex. « 12 résultats · 3 doublons · 1 source en erreur (C411) ». Les
    sources sans recherche libre ne figurent que dans l'infobulle ; les
    raisons d'erreur y sont masquées (`mask_url`).
    """
    parts = [
        t("Aucun résultat")
        if not stats.found
        else _plural(stats.added, "résultat", "résultats")
    ]
    details = list(parts)
    if stats.duplicates:
        parts.append(_plural(stats.duplicates, "doublon", "doublons"))
        details.append(parts[-1])
    if stats.errors:
        names = [label_of(n) for n in stats.errors]
        text = _plural(len(names), "source en erreur", "sources en erreur")
        parts.append(f"{text} ({_listing(names, 2)})")
        details.append(text)
        details.extend(
            f"  {label_of(n)} : {mask_url(reason)}"
            for n, reason in stats.errors.items()
        )
    if stats.skipped:
        names = [label_of(n) for n in stats.skipped]
        details.append(t("Sans recherche libre : ") + ", ".join(names))
    return " · ".join(parts), "\n".join(details)


class SearchPage(QWidget):
    """Saisie, progression, ligne d'état et tableau des résultats.

    Une recherche REMPLACE les résultats précédents (hors lignes dont
    l'installation est en cours). Aucune dépendance envers la fenêtre : elle
    émet `search_requested(requête)` et `cancel_requested`, et expose son
    modèle/proxy/tableau/délégué pour l'enregistrement de la vue (voir
    `search_controller`).
    """

    search_requested = Signal(str)
    cancel_requested = Signal()

    def __init__(self, parent=None, confirm=None):
        super().__init__(parent)
        # `confirm(nombre) -> bool` : remplaçable (tests).
        self.confirm = confirm or self._ask_clear
        self._busy = False
        self._run: RunStats | None = None
        self._no_result_query: str | None = None
        self._empty_message: str | None = None
        self._cancelling = False
        self.label_of = lambda name: name
        # `is_protected(clé) -> bool` : lignes à conserver (installation en
        # cours) ; branché par le contrôleur.
        self.is_protected = lambda key: False

        self.model = SearchResultsModel()
        self.proxy = QSortFilterProxyModel(self)
        self.proxy.setSourceModel(self.model)
        self.proxy.setSortCaseSensitivity(Qt.CaseInsensitive)
        self.table = build_results_table(self, self.model, self.proxy)
        self.delegate = ProviderCellDelegate(
            self.table, action_label=ACTION_LABEL, search_mode=True
        )
        self.table.setItemDelegate(self.delegate)
        self.table.setMouseTracking(True)
        self.table.viewport().setMouseTracking(True)
        self.table.viewport().installEventFilter(self.delegate)
        self.table.setObjectName("search_table")

        # Même champ que le filtre d'Updates (`window.search`).
        self.input = build_search_field(PLACEHOLDER)
        self.input.setAccessibleName("Application à rechercher")

        self.search_btn = QPushButton("Rechercher")
        self.search_btn.setToolTip("Lancer la recherche (Entrée)")
        self.search_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.delete_btn = QPushButton("Supprimer la sélection")
        self.delete_btn.setToolTip("Retirer les lignes sélectionnées (Suppr)")
        self.delete_btn.setFixedHeight(theme.CONTROL_HEIGHT)
        self.clear_btn = QPushButton("Vider")
        self.clear_btn.setToolTip("Retirer tous les résultats")
        self.clear_btn.setFixedHeight(theme.CONTROL_HEIGHT)
        self.status_label = QLabel("")
        self.status_label.setObjectName("muted")
        self.status_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )

        # Progression réelle (providers terminés / interrogés), sous le
        # champ ; visible seulement pendant une recherche.
        self.progress = QProgressBar()
        self.progress.setObjectName("search_progress")
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 0)
        self.cancel_btn = QPushButton("Annuler")
        self.cancel_btn.setToolTip("Interrompre la recherche en cours")
        self.cancel_btn.setAccessibleName("Annuler la recherche")
        self.progress_row = QWidget()
        progress_layout = QHBoxLayout(self.progress_row)
        progress_layout.setContentsMargins(0, 0, 0, 0)
        progress_layout.setSpacing(theme.SPACE_LG)
        progress_layout.addWidget(
            self.progress, 1, Qt.AlignmentFlag.AlignVCenter
        )
        progress_layout.addWidget(self.cancel_btn)
        self.progress_row.hide()

        top = QHBoxLayout()
        top.setSpacing(theme.SPACE_LG)
        top.addWidget(self.input, 1)
        top.addWidget(self.search_btn)
        actions = QHBoxLayout()
        actions.setSpacing(theme.SPACE_MD)
        actions.addWidget(self.delete_btn)
        actions.addWidget(self.clear_btn)
        actions.addWidget(self.status_label, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACE_MD)
        layout.addLayout(top)
        layout.addWidget(self.progress_row)
        layout.addLayout(actions)
        layout.addWidget(self.table, 1)

        self.overlay = EmptyStateOverlay(INSTRUCTION, self.table.viewport())

        self.input.returnPressed.connect(self.request_search)
        self.search_btn.clicked.connect(self.request_search)
        self.cancel_btn.clicked.connect(self._cancel_clicked)
        self.delete_btn.clicked.connect(self.delete_selection)
        self.clear_btn.clicked.connect(self.clear_all)
        self.shortcuts = []
        for sequence in ("Delete", "Backspace"):
            shortcut = QShortcut(QKeySequence(sequence), self.table)
            shortcut.setContext(Qt.WidgetShortcut)
            shortcut.activated.connect(self.delete_selection)
            self.shortcuts.append(shortcut)

        self.table.selectionModel().selectionChanged.connect(
            self.refresh_controls
        )
        for signal in (
            self.proxy.rowsInserted,
            self.proxy.rowsRemoved,
            self.proxy.modelReset,
            self.proxy.layoutChanged,
        ):
            signal.connect(self.refresh_controls)
        self.model.modelReset.connect(self.adjust_columns)
        self.adjust_columns()
        self.refresh_controls()

    # ---- saisie ---------------------------------------------------------

    def query(self) -> str:
        """Saisie nettoyée : UNE requête (la virgule n'est pas un séparateur)."""
        return clean_query(self.input.text())

    def focus_input(self) -> None:
        self.input.setFocus(Qt.FocusReason.OtherFocusReason)

    def request_search(self) -> None:
        """Entrée ou « Rechercher » : lance la recherche de la saisie.

        Saisie vide : rien n'est touché (ni tableau, ni worker), le focus
        reste sur le champ et la ligne d'état donne un court indice.
        """
        if self._busy:
            return self.set_status(
                "Un traitement est déjà en cours : attends sa fin ou "
                "annule-le."
            )
        query = self.query()
        if not query:
            self.set_status(EMPTY_HINT)
            return self.focus_input()
        self.search_requested.emit(query)

    # ---- exécution ------------------------------------------------------

    def set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        self.refresh_controls()

    @property
    def busy(self) -> bool:
        return self._busy

    def begin_run(self, query) -> None:
        """Nouvelle recherche : les résultats précédents sont retirés tout
        de suite (hors installations en cours) et l'incitation « Recherche en
        cours… » prend leur place ; la barre passe en mode « préparation »."""
        self._run = RunStats(query=query)
        self._no_result_query = None
        self._empty_message = None
        self._cancelling = False
        self._drop_rows(
            [p for p in range(len(self.model.rows))
             if not self._row_protected(p)]
        )
        self.progress.setRange(0, 0)
        self.cancel_btn.setEnabled(True)
        self.progress_row.show()
        self.set_status(PREPARING)
        self.refresh_controls()

    def set_progress(self, label, done, total) -> None:
        """Avancement réel : `done` providers terminés sur `total`
        interrogés ; `total` nul : état indéterminé (préparation)."""
        if self._run is None:
            return
        if total > 0:
            self.progress.setRange(0, total)
            self.progress.setValue(max(0, min(done, total)))
        else:
            self.progress.setRange(0, 0)
        if not self._cancelling:
            self.set_status(label)

    def _cancel_clicked(self) -> None:
        self._cancelling = True
        self.cancel_btn.setEnabled(False)
        self.set_status("Annulation demandée…")
        self.cancel_requested.emit()

    def apply_result(self, query, hits, errors, skipped) -> None:
        run = self._run
        if run is None:
            run = self._run = RunStats(query=query)
        added, duplicates = self.model.add_hits(hits, query, run.keys)
        run.added += added
        run.duplicates += duplicates
        run.found = len(hits or [])
        run.errors.update(errors or {})
        run.failed = self._all_sources_failed(errors)
        for name in skipped or []:
            if name not in run.skipped:
                run.skipped.append(name)

    def finish_run(self, cancelled: bool = False) -> str:
        """Termine la recherche (barre masquée) ; retourne la ligne d'état."""
        run = self._run or RunStats()
        text, tip = summarize(run, self.label_of)
        if cancelled:
            text = tip = t("Recherche annulée")
        elif not self.model.rows and run.query:
            self._no_result_query = run.query
            if not self.model.provider_columns:
                self._empty_message = NO_SOURCE
            elif run.failed:
                self._empty_message = ALL_FAILED
        self.set_status(text, tip)
        self._run = None
        self._cancelling = False
        self.progress_row.hide()
        self.refresh_controls()
        return text

    def _all_sources_failed(self, errors) -> bool:
        """Toutes les sources interrogeables ont échoué."""
        errors = errors or {}
        if not errors:
            return False
        if GLOBAL_ERROR_KEY in errors:  # échec de la recherche entière
            return True
        searchable = self.model.provider_columns
        return not searchable or all(name in errors for name in searchable)

    def set_status(self, text: str, tooltip: str = "") -> None:
        text, tooltip = t(text), t(tooltip)
        self.status_label.setText(text)
        self.status_label.setToolTip(tooltip or text)

    # ---- sélection et suppression ---------------------------------------

    def selected_source_rows(self) -> list[int]:
        rows = {
            self.proxy.mapToSource(index).row()
            for index in self.table.selectionModel().selectedRows()
        }
        return sorted(row for row in rows if row >= 0)

    def _row_protected(self, position: int) -> bool:
        """Ligne dont l'installation est active (jamais supprimée)."""
        rows = self.model.rows
        if not 0 <= position < len(rows):
            return False
        row = rows[position]
        key = row.get("install_key") or row.get("installation_id")
        return bool(key) and bool(self.is_protected(key))

    @staticmethod
    def _kept_note(kept: int) -> str:
        return _plural(
            kept,
            "ligne en cours d'installation conservée",
            "lignes en cours d'installation conservées",
        )

    def delete_selection(self) -> int:
        rows = self.selected_source_rows()
        if not rows:
            return 0
        deletable = [r for r in rows if not self._row_protected(r)]
        kept = len(rows) - len(deletable)
        removed = self.model.remove_rows(deletable)
        self.table.clearSelection()
        if removed:
            text = _plural(removed, "ligne supprimée", "lignes supprimées")
            if kept:
                text += f" · {self._kept_note(kept)}"
        else:
            text = (
                f"{t('Rien supprimé : ')}{self._kept_note(kept)} "
                + t("(annule l'installation d'abord)")
            )
        self.set_status(text)
        return removed

    def _ask_clear(self, count: int) -> bool:
        answer = QMessageBox.question(
            self,
            t("Vider les résultats"),
            t("Retirer les {count} résultats de la liste ?", count=count),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        return answer == QMessageBox.Yes

    def _drop_rows(self, removable) -> None:
        """Retire les lignes `removable` (positions source) ; tout le tableau
        d'un coup quand elles sont toutes retirables."""
        if removable and len(removable) == len(self.model.rows):
            self.model.clear()
        elif removable:
            self.model.remove_rows(removable)
        self.table.clearSelection()

    def clear_all(self) -> bool:
        total = len(self.model.rows)
        if not total:
            return False
        removable = [
            p for p in range(total) if not self._row_protected(p)
        ]
        kept = total - len(removable)
        count = len(removable)
        if not count:
            self.set_status(
                f"{t('Rien retiré : ')}{self._kept_note(kept)} "
                + t("(annule l'installation d'abord)")
            )
            return False
        if count > CLEAR_CONFIRM_THRESHOLD and not self.confirm(count):
            return False
        self._drop_rows(removable)
        text = _plural(count, "ligne retirée", "lignes retirées")
        if kept:
            text += f" · {self._kept_note(kept)}"
        self.set_status(text)
        return True

    # ---- présentation ---------------------------------------------------

    def refresh_controls(self, *args) -> None:
        rows = len(self.model.rows)
        self.search_btn.setEnabled(not self._busy)
        self.delete_btn.setEnabled(
            bool(self.table.selectionModel().hasSelection())
        )
        self.clear_btn.setEnabled(rows > 0)
        self.refresh_empty()

    def refresh_empty(self) -> None:
        if self.model.rows:
            self._no_result_query = None
            self._empty_message = None
            self.overlay.setVisible(False)
            return
        if self._run is not None:
            text = LOADING
        elif self._no_result_query and self._empty_message:
            text = self._empty_message
        elif self._no_result_query:
            text = t(
                "Aucun résultat pour « {query} »",
                query=_shorten(self._no_result_query),
            )
        else:
            text = INSTRUCTION
        self.overlay.setText(t(text))
        self.overlay.setVisible(True)

    def adjust_columns(self) -> None:
        model = self.model
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        self.table.setColumnHidden(0, True)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        providers = list(model.provider_range())
        width = 150
        if providers:
            available = self.table.viewport().width() - self.ACTION_WIDTH
            share = (available - 320) // len(providers)
            width = max(120, min(175, share))
        for column in providers:
            self.table.setColumnHidden(column, False)
            header.setSectionResizeMode(column, QHeaderView.Fixed)
            self.table.setColumnWidth(column, width)
        action = model.action_column
        self.table.setColumnHidden(action, False)
        header.setSectionResizeMode(action, QHeaderView.Fixed)
        self.table.setColumnWidth(action, self.ACTION_WIDTH)

    ACTION_WIDTH = 170

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.adjust_columns()
