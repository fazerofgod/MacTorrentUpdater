"""Popin « Gérer les sources » : liste de blocs et formulaire, même fenêtre."""

import html
import re
from pathlib import Path
from urllib.parse import quote_plus

from PySide6.QtCore import QObject, QThread, QUrl, Qt, Signal
from PySide6.QtGui import QColor, QDesktopServices, QImage, QPalette, QPixmap
from PySide6.QtNetwork import (
    QNetworkAccessManager,
    QNetworkReply,
    QNetworkRequest,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QAbstractItemView,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.core.providers.custom import (
    DEFAULT_RESULT_XPATH,
    _fetch_error_message,
    analyze_source,
    test_source,
    validate_source_config,
)
from app.core.providers.custom_structure import check_xpath
from app.core.providers.torznab import (
    TorznabProvider,
    check_api_key,
    check_endpoint,
)
from app.core.query_template import PLACEHOLDER, replace_sample
from app.core.settings_manager import host_of
from app.core.sources import builtin_names, describe_sources
from app.ui import theme
from app.ui.i18n import retranslate, t
from app.ui.icons import (
    initial_pixmap,
    rounded_pixmap,
    sliders_icon,
    style_icon_button,
)
from app.ui.query_url_edit import QueryUrlEdit
from app.ui.styles import app_stylesheet
from app.ui.table_model import safe_link

URL_HELP = "{query} sera remplacé par le nom de l'application"
ADVANCED_HELP = (
    "Le bloc est le XPath d'un résultat entier ; nom, version et lien sont "
    "relatifs à ce bloc (commencent par « . »). « Analyser la page » les "
    "remplit automatiquement."
)
LOCKED_NOTE = (
    "Cette source intégrée n'a pas de page de recherche modifiable : "
    "seul son nom peut être changé."
)

NEW_HOST_KEY_MESSAGE = "Saisissez la clé API pour ce nouvel hôte"
TORZNAB_URL_PLACEHOLDER = "https://hote/api/v2.0/indexers/…/results/torznab/"
TORZNAB_URL_HELP = (
    "URL Torznab complète, copiée depuis Prowlarr ou Jackett (« Copier "
    "l'URL du flux Torznab »). Ne colle pas la clé API dans cette URL."
)
TORZNAB_KEY_KEPT = "Clé enregistrée — laisser vide pour la conserver"
TORZNAB_KEY_HELP = (
    "Stockée uniquement sur cet ordinateur ; jamais réaffichée après "
    "l'enregistrement."
)
TORZNAB_CATEGORIES_HELP = (
    "Numéros séparés par des virgules (défaut 4030 : applications Mac). "
    "« Choisir… » liste les catégories après un test de connexion réussi."
)
UNCONFIGURED_TEXT = "Non configurée"
CATEGORIES_SHOWN = 5

# (clé de configuration, libellé, relatif au bloc)
XPATH_FIELDS = (
    ("item_xpath", "Bloc (XPath)", False),
    ("name_xpath", "Nom (relatif)", True),
    ("version_xpath", "Version (relatif)", True),
    ("link_xpath", "Lien (relatif)", True),
)

FAVICON_LIMIT = 256 * 1024
FAVICON_TIMEOUT_MS = 5000
DEFAULT_FAVICON_DIR = Path("data") / "favicons"  # dossier courant : app.core.paths
_HOST_RE = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?")

LABEL_WIDTH = 150

_orphans: list = []


def _release(worker) -> None:
    if worker in _orphans:
        _orphans.remove(worker)


def _button(text: str, name: str | None = None) -> QPushButton:
    """Bouton qui ne se déclenche pas sur Entrée (réservé à Enregistrer)."""
    button = QPushButton(text)
    button.setAutoDefault(False)
    if name:
        button.setObjectName(name)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


def _label(text: str) -> QLabel:
    """Libellé de formulaire de largeur fixe (colonnes alignées)."""
    label = QLabel(text)
    label.setFixedWidth(LABEL_WIDTH)
    return label


_APIKEY_QUERY = re.compile(r"(?i)((?:api_?key|token|passkey)=)[^&\s\"'<>]*")


def scrub_secret(text: str, api_key: str = "") -> str:
    """Masque la clé d'API (et tout paramètre apikey=…) d'un texte affiché."""
    text = str(text)
    if api_key:
        text = text.replace(api_key, "***")
    return _APIKEY_QUERY.sub(r"\1***", text)


# --- Workers -----------------------------------------------------------------


class TorznabTestWorker(QThread):
    """Teste un point d'accès Torznab hors du thread UI (`test_connection`)."""

    outcome = Signal(object)

    def __init__(self, base_url: str, api_key: str, parent=None) -> None:
        super().__init__(parent)
        self.base_url = base_url
        self.api_key = api_key

    def run(self) -> None:
        try:
            result = TorznabProvider().test_connection(
                self.base_url, self.api_key
            )
        except Exception as exc:  # le test ne doit jamais planter l'UI
            result = {
                "ok": False,
                "error": f"Erreur inattendue : {type(exc).__name__}",
                "categories": [],
            }
        self.outcome.emit(result)


class SourceTestWorker(QThread):
    """Teste une source hors du thread UI (résultat de `test_source`)."""

    outcome = Signal(object)

    def __init__(self, config: dict, app_name: str, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self.app_name = app_name

    def run(self) -> None:
        try:
            result = test_source(self.config, self.app_name)
        except Exception as exc:  # le test ne doit jamais planter l'UI
            result = {
                "status": "error",
                "message": f"Erreur inattendue : {type(exc).__name__}",
                "first_result": None,
                "result": None,
            }
        self.outcome.emit(result)


class AnalyzeWorker(QThread):
    """Analyse la page de résultats d'une source hors du thread UI."""

    outcome = Signal(object)

    def __init__(self, config: dict, app_name: str, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self.app_name = app_name

    def run(self) -> None:
        try:
            result = analyze_source(self.config, self.app_name)
        except Exception as exc:  # l'analyse ne doit jamais planter l'UI
            result = {"error": _fetch_error_message(exc)}
        self.outcome.emit(result)


# --- Favicons ------------------------------------------------------------------


class FaviconLoader(QObject):
    """Favicons de sources : mémoire, disque (data/favicons), puis réseau.

    Requêtes asynchrones (QNetworkAccessManager), https uniquement,
    256 Ko maximum, une seule tentative par site et par session.
    """

    ready = Signal(str)

    def __init__(self, parent=None, cache_dir=None, network: bool = True):
        super().__init__(parent)
        self._dir = Path(cache_dir) if cache_dir else DEFAULT_FAVICON_DIR
        self._manager = QNetworkAccessManager(self) if network else None
        self._memory: dict[str, QPixmap] = {}
        self._pending: set[str] = set()
        self._failed: set[str] = set()

    @staticmethod
    def valid_host(host: str) -> bool:
        return bool(host) and len(host) <= 253 and bool(
            _HOST_RE.fullmatch(host)
        )

    def pixmap(self, host: str) -> QPixmap | None:
        """Favicon si connu ; sinon lance (une fois) son chargement."""
        host = (host or "").strip().lower()
        if not self.valid_host(host):
            return None
        if host in self._memory:
            return self._memory[host]

        path = self._dir / f"{host}.png"
        if path.is_file():
            pixmap = QPixmap(str(path))
            if not pixmap.isNull():
                self._memory[host] = pixmap
                return pixmap

        if (
            self._manager is not None
            and host not in self._pending
            and host not in self._failed
        ):
            self._fetch(host)
        return None

    def _fetch(self, host: str) -> None:
        self._pending.add(host)
        request = QNetworkRequest(QUrl(f"https://{host}/favicon.ico"))
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy,
        )
        request.setTransferTimeout(FAVICON_TIMEOUT_MS)
        request.setRawHeader(b"User-Agent", b"MacTorrentUpdaterBeta6/Favicon")
        reply = self._manager.get(request)
        reply.setReadBufferSize(FAVICON_LIMIT + 1)

        def on_progress(received, total):
            if received > FAVICON_LIMIT or total > FAVICON_LIMIT:
                reply.abort()

        reply.downloadProgress.connect(on_progress)
        reply.finished.connect(lambda: self._finished(host, reply))

    def _finished(self, host: str, reply: QNetworkReply) -> None:
        self._pending.discard(host)
        try:
            ok = reply.error() == QNetworkReply.NetworkError.NoError
            data = bytes(reply.read(FAVICON_LIMIT + 1)) if ok else b""
        finally:
            reply.deleteLater()

        image = QImage.fromData(data) if 0 < len(data) <= FAVICON_LIMIT else None
        if image is None or image.isNull():
            self._failed.add(host)
            return

        pixmap = QPixmap.fromImage(image)
        self._memory[host] = pixmap
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            pixmap.save(str(self._dir / f"{host}.png"), "PNG")
        except OSError:
            pass  # le cache disque est facultatif
        self.ready.emit(host)


# --- Bloc de la liste -----------------------------------------------------------


class SourceCard(QFrame):
    """Un bloc de la liste : favicon, nom, type, état et actions."""

    def __init__(self, row: dict, parent=None) -> None:
        super().__init__(parent)
        self.row = row
        self.setObjectName("source_card")
        self.setProperty("dim", not row["enabled"])

        self.icon_label = QLabel()
        self.icon_label.setFixedSize(theme.FAVICON_SIZE, theme.FAVICON_SIZE)
        self.set_favicon(None)

        self.name_label = QLabel(row["label"])
        self.name_label.setTextFormat(Qt.PlainText)
        self.kind_label = QLabel("Intégré" if row["builtin"] else "Personnalisé")
        self.kind_label.setObjectName("badge")
        self.torrent_label = QLabel("Torrent")
        self.torrent_label.setObjectName("badge")
        self.torrent_label.setVisible(bool(row.get("is_torrent")))
        unconfigured = bool(row["builtin"]) and not row.get("configured", True)
        self.state_label = QLabel(
            "Désactivée" if not row["enabled"] else UNCONFIGURED_TEXT
        )
        self.state_label.setObjectName("muted")
        self.state_label.setVisible(not row["enabled"] or unconfigured)
        if row.get("search_url"):
            self.setToolTip(row["search_url"])

        self.toggle_btn = _button("Désactiver" if row["enabled"] else "Activer")
        self.edit_btn = _button("Éditer")
        self.delete_btn = _button("Supprimer", "danger")
        for button in (self.toggle_btn, self.edit_btn, self.delete_btn):
            button.setAccessibleName(f"{button.text()} {row['label']}")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(
            theme.SPACE_MD, theme.SPACE_SM, theme.SPACE_MD, theme.SPACE_SM
        )
        layout.setSpacing(theme.SPACE_MD)
        layout.addWidget(self.icon_label)
        layout.addWidget(self.name_label)
        layout.addWidget(self.kind_label)
        layout.addWidget(self.torrent_label)
        layout.addWidget(self.state_label)
        layout.addStretch()
        layout.addWidget(self.toggle_btn)
        layout.addWidget(self.edit_btn)
        layout.addWidget(self.delete_btn)

    def set_favicon(self, pixmap: QPixmap | None) -> None:
        if pixmap is None or pixmap.isNull():
            pixmap = initial_pixmap(
                self.row["label"], theme.FAVICON_SIZE, theme.RADIUS_SM
            )
        else:
            pixmap = rounded_pixmap(
                pixmap, theme.FAVICON_SIZE, theme.RADIUS_SM
            )
        self.icon_label.setPixmap(pixmap)


# --- Formulaire -------------------------------------------------------------------


class SourceForm(QWidget):
    """Page formulaire : ajout ou édition (source perso ou intégrée)."""

    saved = Signal()      # enregistré : retour à la liste
    changed = Signal()    # configuration modifiée sans quitter (rétablir)
    cancelled = Signal()  # retour à la liste sans enregistrer

    def __init__(self, settings, parent=None) -> None:
        super().__init__(parent)
        self.settings = settings
        self._row: dict | None = None
        self._legacy_xpath = ""
        self._worker = None
        self._analysis_worker = None
        self._torznab_worker = None
        self._structures: list[dict] = []
        self.open_url = None  # callable(str) injecté par la popin

        # --- en-tête
        self.back_btn = _button("← Sources", "link")
        self.title_label = QLabel("Ajouter une source")
        self.title_label.setObjectName("dialog_title")
        header = QHBoxLayout()
        header.addWidget(self.back_btn)
        header.addStretch()

        self.locked_note = QLabel(LOCKED_NOTE)
        self.locked_note.setObjectName("muted")
        self.locked_note.setWordWrap(True)

        # --- champs Torznab (source intégrée à clé d'API)
        self.torznab_url_edit = QLineEdit()
        self.torznab_url_edit.setPlaceholderText(TORZNAB_URL_PLACEHOLDER)
        self.torznab_url_help = QLabel(TORZNAB_URL_HELP)
        self.torznab_url_help.setObjectName("muted")
        self.torznab_url_help.setWordWrap(True)
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("Clé API")
        self.api_key_edit.setAccessibleName("Clé API")
        self.api_key_toggle = _button("Afficher")
        self.api_key_toggle.setCheckable(True)
        self.api_key_toggle.setFixedWidth(84)
        self.api_key_toggle.setAccessibleName("Afficher la clé API saisie")
        self.api_key_toggle.toggled.connect(self._toggle_key_echo)
        self.categories_edit = QLineEdit()
        self.categories_edit.setPlaceholderText("4030")
        self.categories_edit.setAccessibleName("Catégories")
        self.categories_edit.setFixedHeight(theme.FIELD_HEIGHT)
        self.categories_edit.setFixedWidth(theme.FORM_WIDTH - 110 - theme.SPACE_SM)
        self.categories_pick = _button("Choisir…")
        self.categories_pick.setFixedWidth(110)
        self.categories_pick.setFixedHeight(theme.FIELD_HEIGHT)
        self.categories_pick.setEnabled(False)
        self.categories_pick.clicked.connect(self._pick_categories)
        self._known_categories: list[tuple[str, str]] = []
        self.categories_help = QLabel(TORZNAB_CATEGORIES_HELP)
        self.categories_help.setObjectName("muted")
        self.categories_help.setWordWrap(True)
        self.api_key_help = QLabel(TORZNAB_KEY_HELP)
        self.api_key_help.setObjectName("muted")
        self.api_key_help.setWordWrap(True)
        # QFormLayout sous-estime la hauteur d'un texte replié : sans ce
        # minimum, l'aide de la clé chevauchait le champ.
        for help_label in (
            self.torznab_url_help, self.api_key_help, self.categories_help
        ):
            help_label.setMinimumHeight(
                help_label.heightForWidth(theme.FORM_WIDTH)
            )
        for edit in (self.torznab_url_edit, self.api_key_edit):
            edit.setFixedHeight(theme.FIELD_HEIGHT)
        self.api_key_toggle.setFixedHeight(theme.FIELD_HEIGHT)
        self.torznab_url_edit.setFixedWidth(theme.FORM_WIDTH)
        self.api_key_edit.setFixedWidth(theme.FORM_WIDTH - 84 - theme.SPACE_SM)

        torznab_url_box = QWidget()
        torznab_url_layout = QVBoxLayout(torznab_url_box)
        torznab_url_layout.setContentsMargins(0, 0, 0, 0)
        torznab_url_layout.setSpacing(theme.SPACE_XS)
        torznab_url_layout.addWidget(self.torznab_url_edit)
        torznab_url_layout.addWidget(self.torznab_url_help)
        self.torznab_url_box = torznab_url_box

        api_key_box = QWidget()
        api_key_layout = QVBoxLayout(api_key_box)
        api_key_layout.setContentsMargins(0, 0, 0, 0)
        api_key_layout.setSpacing(theme.SPACE_XS)
        key_row = QHBoxLayout()
        key_row.setSpacing(theme.SPACE_SM)
        key_row.addWidget(self.api_key_edit)
        key_row.addWidget(self.api_key_toggle)
        key_row.addStretch()
        api_key_layout.addLayout(key_row)
        api_key_layout.addWidget(self.api_key_help)
        self.api_key_box = api_key_box

        categories_box = QWidget()
        categories_layout = QVBoxLayout(categories_box)
        categories_layout.setContentsMargins(0, 0, 0, 0)
        categories_layout.setSpacing(theme.SPACE_XS)
        categories_row = QHBoxLayout()
        categories_row.setSpacing(theme.SPACE_SM)
        categories_row.addWidget(self.categories_edit)
        categories_row.addWidget(self.categories_pick)
        categories_row.addStretch()
        categories_layout.addLayout(categories_row)
        categories_layout.addWidget(self.categories_help)
        self.categories_box = categories_box

        # --- champs principaux
        self.name_edit = QLineEdit()
        self.url_edit = QueryUrlEdit()
        self.url_edit.setPlaceholderText("https://exemple.com/?s={query}")
        self.url_help = QLabel(URL_HELP)
        self.url_help.setObjectName("muted")
        self.url_help.setWordWrap(True)
        self.replace_btn = _button("")
        self.replace_btn.setVisible(False)
        self.replace_btn.clicked.connect(self._replace_sample)
        self.test_app_edit = QLineEdit(
            self.settings.get_ui_option("test_app_name")
        )
        self.test_app_edit.setFixedWidth(150)
        self.test_app_edit.editingFinished.connect(self._persist_test_app)

        self.analyze_btn = _button("Analyser la page")
        self.analyze_btn.clicked.connect(self._start_analysis)
        self.advanced_btn = QToolButton()
        style_icon_button(
            self.advanced_btn,
            sliders_icon(),
            "Avancé : afficher les champs XPath",
        )
        self.advanced_btn.setCheckable(True)
        self.advanced_btn.setAccessibleName("Avancé")

        for edit in (self.name_edit, self.url_edit, self.test_app_edit):
            edit.setFixedHeight(theme.FIELD_HEIGHT)
        self.name_edit.setFixedWidth(theme.FORM_WIDTH)
        self.url_edit.setFixedWidth(theme.FORM_WIDTH)
        self.analyze_btn.setFixedHeight(theme.FIELD_HEIGHT)

        url_box = QWidget()
        url_layout = QVBoxLayout(url_box)
        url_layout.setContentsMargins(0, 0, 0, 0)
        url_layout.setSpacing(theme.SPACE_XS)
        url_layout.addWidget(self.url_edit)
        url_layout.addWidget(self.url_help)
        url_layout.addWidget(self.replace_btn, 0, Qt.AlignLeft)
        self.url_box = url_box

        test_box = QWidget()
        test_layout = QHBoxLayout(test_box)
        test_layout.setContentsMargins(0, 0, 0, 0)
        test_layout.setSpacing(theme.SPACE_SM)
        test_layout.addWidget(self.test_app_edit)
        test_layout.addWidget(self.analyze_btn)
        test_layout.addWidget(self.advanced_btn)
        test_layout.addStretch()
        self.test_box = test_box

        self.form = QFormLayout()
        self.form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.form.setFormAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.form.setFieldGrowthPolicy(
            QFormLayout.FieldGrowthPolicy.FieldsStayAtSizeHint
        )
        self.form.setHorizontalSpacing(theme.SPACE_LG)
        self.form.setVerticalSpacing(theme.SPACE_MD)
        self.form.addRow(_label("Nom"), self.name_edit)
        self.form.addRow(_label("URL Torznab"), torznab_url_box)
        self.form.addRow(_label("Clé API"), api_key_box)
        self.form.addRow(_label("Catégories"), categories_box)
        self.form.addRow(_label("URL de recherche"), url_box)
        self.form.addRow(_label("Application de test"), test_box)
        self.torrent_check = QCheckBox("Est-ce un site torrent ?")
        self.form.addRow(_label("Type de site"), self.torrent_check)

        # --- analyse et structures détectées
        self.analysis_message = QLabel("")
        self.analysis_message.setWordWrap(True)
        self.analysis_message.setVisible(False)
        self.structure_list = QListWidget()
        self.structure_list.setMaximumHeight(96)
        self.structure_list.currentRowChanged.connect(self._structure_chosen)
        self.structure_list.setVisible(False)
        self.samples_table = QTableWidget(0, 4)
        self.samples_table.setHorizontalHeaderLabels(
            ["Nom", "Version", "Lien", "Correspond"]
        )
        self.samples_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.samples_table.setMaximumHeight(190)
        self.samples_table.horizontalHeader().setStretchLastSection(True)
        self.samples_table.setVisible(False)

        # --- section avancée (XPath, validation inline)
        self.advanced_box = QWidget()
        advanced_layout = QVBoxLayout(self.advanced_box)
        advanced_layout.setContentsMargins(0, 0, 0, 0)
        advanced_help = QLabel(ADVANCED_HELP)
        advanced_help.setObjectName("muted")
        advanced_help.setWordWrap(True)
        advanced_layout.addWidget(advanced_help)
        advanced_form = QFormLayout()
        advanced_form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        advanced_form.setFormAlignment(Qt.AlignLeft | Qt.AlignTop)
        advanced_form.setFieldGrowthPolicy(
            QFormLayout.FieldGrowthPolicy.FieldsStayAtSizeHint
        )
        advanced_form.setHorizontalSpacing(theme.SPACE_LG)
        advanced_form.setVerticalSpacing(theme.SPACE_SM)
        self.xpath_edits: dict[str, QLineEdit] = {}
        self.xpath_errors: dict[str, QLabel] = {}
        for key, label, relative in XPATH_FIELDS:
            edit = QLineEdit()
            edit.setFixedHeight(theme.FIELD_HEIGHT)
            edit.setFixedWidth(theme.FORM_WIDTH)
            error = QLabel("")
            error.setObjectName("field_error")
            error.setWordWrap(True)
            error.setFixedWidth(theme.FORM_WIDTH)
            error.setVisible(False)
            box = QWidget()
            box_layout = QVBoxLayout(box)
            box_layout.setContentsMargins(0, 0, 0, 0)
            box_layout.setSpacing(2)
            box_layout.addWidget(edit)
            box_layout.addWidget(error)
            advanced_form.addRow(_label(label), box)
            edit.textChanged.connect(
                lambda _t, k=key: self._check_field(k)
            )
            self.xpath_edits[key] = edit
            self.xpath_errors[key] = error
        advanced_layout.addLayout(advanced_form)
        self.item_edit = self.xpath_edits["item_xpath"]
        self.name_xpath_edit = self.xpath_edits["name_xpath"]
        self.version_edit = self.xpath_edits["version_xpath"]
        self.link_edit = self.xpath_edits["link_xpath"]
        self.advanced_box.setVisible(False)
        self.advanced_btn.toggled.connect(self.advanced_box.setVisible)

        # --- résultat (texte sélectionnable, lien cliquable)
        self.message = QLabel("")
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.RichText)
        self.message.setTextInteractionFlags(
            Qt.TextBrowserInteraction | Qt.TextSelectableByMouse
        )
        self.message.setOpenExternalLinks(False)
        self.message.linkActivated.connect(self._open_link)
        palette = self.message.palette()
        palette.setColor(QPalette.Link, QColor(theme.ACCENT_STRONG))
        self.message.setPalette(palette)

        # --- contenu défilant
        content = QWidget()
        body = QVBoxLayout(content)
        body.setContentsMargins(0, 0, theme.SPACE_SM, 0)
        body.setSpacing(theme.SPACE_MD)
        body.addWidget(self.locked_note)
        body.addLayout(self.form)
        body.addWidget(self.analysis_message)
        body.addWidget(self.structure_list)
        body.addWidget(self.samples_table)
        body.addWidget(self.advanced_box)
        body.addWidget(self.message)
        body.addStretch()
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setWidget(content)

        # --- boutons du formulaire
        self.test_btn = _button("Tester")
        self.test_btn.clicked.connect(self._start_test)
        self.save_btn = _button("Enregistrer", "primary")
        self.save_btn.setAutoDefault(True)
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(self.save)
        self.cancel_btn = _button("Annuler")
        self.cancel_btn.clicked.connect(self._cancel)
        self.reset_btn = _button("Rétablir les valeurs par défaut", "link")
        self.reset_btn.clicked.connect(self._reset_builtin)
        self.back_btn.clicked.connect(self._cancel)

        buttons = QHBoxLayout()
        buttons.setSpacing(theme.SPACE_SM)
        buttons.addWidget(self.test_btn)
        buttons.addWidget(self.save_btn)
        buttons.addWidget(self.cancel_btn)
        buttons.addStretch()
        buttons.addWidget(self.reset_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACE_MD)
        layout.addLayout(header)
        layout.addWidget(self.title_label)
        layout.addWidget(self.scroll, 1)
        layout.addLayout(buttons)

        self.url_edit.textChanged.connect(self._refresh_url_hints)
        self.test_app_edit.textChanged.connect(self._refresh_url_hints)
        self.load(None)

    # --- Chargement ------------------------------------------------------------

    def load(self, row: dict | None = None) -> None:
        """Affiche le formulaire : `row` (describe_sources) ou nouvelle source."""
        self._stop_worker()
        self._row = row
        builtin = bool(row and row["builtin"])
        editable = set(row["editable_fields"]) if row else None

        def can(field: str) -> bool:
            return editable is None or field in editable

        config = row["config"] if row else {}
        self.title_label.setText(
            t("Éditer « {label} »", label=row["label"])
            if row else t("Ajouter une source")
        )
        self.name_edit.setText(config.get("label", ""))
        self.url_edit.setText(config.get("search_url", ""))
        self._legacy_xpath = config.get("result_xpath") or ""
        for key, _label, _rel in XPATH_FIELDS:
            self.xpath_edits[key].setText(config.get(key, "") or "")
        self.test_app_edit.setText(self.settings.get_ui_option("test_app_name"))
        self.torrent_check.setChecked(bool(config.get("is_torrent", False)))
        self.form.setRowVisible(self.torrent_check, can("is_torrent"))

        torznab = self._is_torznab()
        self.torznab_url_edit.setText(config.get("base_url", "") or "")
        # La clé enregistrée n'est jamais préremplie ni exposée.
        self.api_key_edit.clear()
        self.api_key_toggle.setChecked(False)
        self.api_key_edit.setPlaceholderText(
            TORZNAB_KEY_KEPT if config.get("has_api_key") else "Clé API"
        )
        self.form.setRowVisible(self.torznab_url_box, torznab)
        self.form.setRowVisible(self.api_key_box, torznab)
        self.categories_edit.setText(config.get("categories", "") or "")
        self._known_categories = []
        self.categories_pick.setEnabled(False)
        self.form.setRowVisible(self.categories_box, torznab)

        has_url = can("search_url")
        has_structure = can("item_xpath")
        self.form.setRowVisible(self.url_box, has_url)
        self.form.setRowVisible(self.test_box, has_url)
        self.advanced_btn.setVisible(has_structure)
        self.locked_note.setVisible(not has_url and not torznab)
        self.test_btn.setVisible(has_url or torznab)
        self.reset_btn.setVisible(builtin)
        self.save_btn.setText("Enregistrer")

        if row is None:
            opened = False
        elif builtin:
            opened = has_structure and bool(row.get("overridden"))
        else:
            opened = any(
                config.get(key) for key, _l, _r in XPATH_FIELDS
            ) or (self._legacy_xpath not in ("", DEFAULT_RESULT_XPATH))
        self.advanced_btn.setChecked(bool(opened) and has_structure)
        self.advanced_box.setVisible(self.advanced_btn.isChecked())

        self._clear_results()
        self._refresh_url_hints()
        for key, _l, _r in XPATH_FIELDS:
            self._check_field(key)

    def _clear_results(self) -> None:
        self._structures = []
        self.structure_list.clear()
        self.structure_list.setVisible(False)
        self.samples_table.setRowCount(0)
        self.samples_table.setVisible(False)
        self._set_analysis("")
        self._set_message("", None)

    # --- Torznab -----------------------------------------------------------------

    def _is_torznab(self) -> bool:
        """Source intégrée à point d'accès + clé d'API (c411)."""
        row = self._row
        return bool(
            row
            and row["builtin"]
            and {"base_url", "api_key"} <= set(row["editable_fields"])
        )

    def _toggle_key_echo(self, shown: bool) -> None:
        self.api_key_edit.setEchoMode(
            QLineEdit.EchoMode.Normal
            if shown
            else QLineEdit.EchoMode.Password
        )
        self.api_key_toggle.setText("Masquer" if shown else "Afficher")

    def _stored_api_key(self) -> str:
        """Clé enregistrée (lecture seule, jamais affichée ni journalisée)."""
        if not self._row:
            return ""
        stored = self.settings.get_builtin_override(self._row["name"])
        key = stored.get("api_key") if isinstance(stored, dict) else ""
        return key if isinstance(key, str) else ""

    def _host_changed(self, url: str) -> bool:
        """URL saisie vers un autre hôte que celui de la clé enregistrée."""
        if not url or not self._row:
            return False
        stored = self.settings.get_builtin_override(self._row["name"])
        stored_url = stored.get("base_url", "") if isinstance(stored, dict) else ""
        return host_of(url) != host_of(stored_url)

    def _torznab_inputs(self) -> tuple[str, str]:
        """(URL, clé effective) : clé saisie, sinon clé enregistrée.

        La clé enregistrée n'est pas réutilisée pour un autre hôte.
        """
        url = self.torznab_url_edit.text().strip()
        key = self.api_key_edit.text().strip()
        if not key and not self._host_changed(url):
            key = self._stored_api_key()
        return url, key

    def _torznab_problem(self) -> str | None:
        """Erreur de validation des champs saisis (vides tolérés)."""
        url = self.torznab_url_edit.text().strip()
        key = self.api_key_edit.text().strip()
        try:
            if url:
                check_endpoint(url)
            if self.api_key_edit.text() and not key:
                raise ValueError("Clé d'API invalide.")
            if key:
                check_api_key(key)
            elif url and self._stored_api_key() and self._host_changed(url):
                raise ValueError(NEW_HOST_KEY_MESSAGE)
        except ValueError as exc:
            return scrub_secret(str(exc), key)
        return None

    def _set_torznab_busy(self, busy: bool) -> None:
        for widget in (
            self.torznab_url_edit,
            self.api_key_edit,
            self.api_key_toggle,
            self.categories_edit,
            self.test_btn,
            self.reset_btn,
        ):
            widget.setEnabled(not busy)

    def _start_torznab_test(self) -> None:
        if self._torznab_worker is not None:
            return
        problem = self._torznab_problem()
        if problem:
            self._show_error(problem)
            return
        url, key = self._torznab_inputs()
        if not url:
            self._show_error("Renseigne l'URL Torznab avant de tester.")
            return
        if not key:
            self._show_error("Renseigne la clé API avant de tester.")
            return
        self._set_message("Test en cours…", None)
        self._set_torznab_busy(True)
        self._torznab_worker = TorznabTestWorker(url, key, self)
        self._torznab_worker.outcome.connect(self._torznab_done)
        self._torznab_worker.finished.connect(self._torznab_finished)
        self._torznab_worker.start()

    def _torznab_done(self, result) -> None:
        key = self._torznab_inputs()[1]
        if not isinstance(result, dict):
            result = {"ok": False, "error": "Réponse inattendue."}
        if result.get("ok"):
            names = [
                str(item.get("name"))
                for item in result.get("categories") or []
                if isinstance(item, dict) and item.get("name")
            ]
            self._known_categories = [
                (str(item["id"]), str(item["name"]))
                for item in result.get("categories") or []
                if isinstance(item, dict)
                and str(item.get("id") or "").isdigit()
                and item.get("name")
            ]
            self.categories_pick.setEnabled(bool(self._known_categories))
            if names:
                shown = ", ".join(names[:CATEGORIES_SHOWN])
                more = len(names) - CATEGORIES_SHOWN
                if more > 0:
                    shown += f" (+{more})"
                text = (
                    f"Connexion réussie : {len(names)} catégorie(s) "
                    f"disponible(s) — {shown}."
                )
            else:
                text = "Connexion réussie (aucune catégorie annoncée)."
            self._set_message(
                html.escape(scrub_secret(text, key)), theme.SUCCESS
            )
        else:
            error = result.get("error") or "Échec de la connexion."
            self._set_message(
                html.escape(
                    "Échec du test : " + scrub_secret(error, key)
                ),
                theme.DANGER,
            )

    def _pick_categories(self) -> None:
        """Menu de cases à cocher (id + nom) qui remplit le champ (un clic
        coche ou décoche, puis le menu se ferme)."""
        chosen = {
            part.strip()
            for part in self.categories_edit.text().split(",")
            if part.strip()
        }
        menu = QMenu(self)
        actions = []
        for identifier, name in self._known_categories:
            action = menu.addAction(f"{identifier} — {name}")
            action.setCheckable(True)
            action.setChecked(identifier in chosen)
            action.setData(identifier)
            actions.append(action)
        menu.exec(self.categories_pick.mapToGlobal(
            self.categories_pick.rect().bottomLeft()
        ))
        picked = [a.data() for a in actions if a.isChecked()]
        # Ids saisis à la main mais absents de la liste : conservés.
        known = {identifier for identifier, _ in self._known_categories}
        extra = [c for c in sorted(chosen) if c not in known]
        self.categories_edit.setText(",".join([*picked, *extra]))

    def _torznab_finished(self) -> None:
        worker, self._torznab_worker = self._torznab_worker, None
        self._set_torznab_busy(False)
        if worker is not None:
            worker.deleteLater()

    # --- Saisie de l'URL ---------------------------------------------------------

    def _test_app(self) -> str:
        return " ".join(self.test_app_edit.text().split())

    def _persist_test_app(self) -> None:
        app = self._test_app()
        if app and app != self.settings.get_ui_option("test_app_name"):
            try:
                self.settings.set_ui_option("test_app_name", app)
            except OSError:
                pass  # préférence non critique

    def _refresh_url_hints(self, *_args) -> None:
        url = self.url_edit.text().strip()
        app = self._test_app()
        if PLACEHOLDER in url:
            self.url_help.setText(
                t("Aperçu pour « {app} » : ", app=app)
                + url.replace(PLACEHOLDER, quote_plus(app))
                if app
                else URL_HELP
            )
        elif url:
            self.url_help.setText(
                f"Ajoute {PLACEHOLDER} à l'endroit où le nom de "
                "l'application doit apparaître (clic dans le champ)."
            )
        else:
            self.url_help.setText(URL_HELP)

        replaced = replace_sample(url, app) if app else None
        self.replace_btn.setVisible(replaced is not None)
        if replaced is not None:
            self.replace_btn.setText(f"Remplacer « {app} » par {PLACEHOLDER}")

    def _replace_sample(self) -> None:
        replaced = replace_sample(self.url_edit.text().strip(), self._test_app())
        if replaced is not None:
            self.url_edit.setText(replaced)

    # --- Configuration -------------------------------------------------------------

    def _base_config(self) -> dict:
        self.url_edit.normalize()
        config = {
            "label": self.name_edit.text(),
            "search_url": self.url_edit.text(),
            "is_torrent": self.torrent_check.isChecked(),
        }
        if self._row and not self._row["builtin"]:
            config["name"] = self._row["name"]
        return config

    def _config(self) -> dict:
        config = {
            **self._base_config(),
            "result_xpath": self._legacy_xpath,
            **{
                key: edit.text() for key, edit in self.xpath_edits.items()
            },
        }
        if self._is_torznab():
            config["base_url"] = self.torznab_url_edit.text().strip()
            # Vide : update_builtin_source conserve la clé enregistrée.
            config["api_key"] = self.api_key_edit.text().strip()
            config["categories"] = self.categories_edit.text()
        return config

    def _reserved(self) -> set[str]:
        if self._row and self._row["builtin"]:
            return set()
        own = self._row["name"] if self._row else None
        existing = {
            item["name"]
            for item in self.settings.get_sources_config()["custom_sources"]
            if item["name"] != own
        }
        return set(builtin_names()) | existing

    def _validated(self) -> dict | None:
        try:
            return validate_source_config(
                self._config(), reserved_names=self._reserved()
            )
        except ValueError as exc:
            self._show_error(str(exc))
            return None

    # --- Messages --------------------------------------------------------------------

    @staticmethod
    def _style(label: QLabel, color: str | None) -> None:
        label.setStyleSheet(f"color: {color};" if color else "")

    def _set_analysis(self, text: str, color: str | None = None) -> None:
        self._style(self.analysis_message, color)
        self.analysis_message.setText(text)
        self.analysis_message.setVisible(bool(text))

    def _set_message(self, rich_text: str, color: str | None) -> None:
        self._style(self.message, color)
        self.message.setText(rich_text)

    def _show_error(self, text: str) -> None:
        self._set_message(html.escape(text), theme.DANGER)

    def _open_link(self, url: str) -> None:
        validated = safe_link(url)
        if not validated:
            return
        if callable(self.open_url):
            self.open_url(validated)
        else:
            QDesktopServices.openUrl(QUrl.fromEncoded(validated.encode()))

    # --- Validation XPath inline ---------------------------------------------------

    def _check_field(self, key: str) -> str | None:
        relative = next(rel for k, _l, rel in XPATH_FIELDS if k == key)
        text = self.xpath_edits[key].text().strip()
        problem = check_xpath(text, relative) if text else None
        label = self.xpath_errors[key]
        label.setText(problem or "")
        if problem:
            label.setFixedHeight(label.heightForWidth(theme.FORM_WIDTH))
        label.setVisible(bool(problem))
        return problem

    def _xpath_problems(self) -> dict[str, str]:
        problems = {}
        for key, _label, _rel in XPATH_FIELDS:
            problem = self._check_field(key)
            if problem:
                problems[key] = problem
        return problems

    def _structure_fields_empty(self) -> bool:
        return not any(e.text().strip() for e in self.xpath_edits.values())

    def _ensure_structure(self) -> None:
        """Sans choix explicite, retient la première structure qui correspond."""
        if (
            self._structures
            and self.structure_list.currentRow() < 0
            and self._structure_fields_empty()
            and self._structures[0]["matched"] > 0
        ):
            self.structure_list.setCurrentRow(0)

    # --- Analyse de la page ----------------------------------------------------------

    def _start_analysis(self) -> None:
        if self._analysis_worker is not None:
            return
        try:
            base = validate_source_config(
                self._base_config(), reserved_names=self._reserved()
            )
        except ValueError as exc:
            self._show_error(str(exc))
            return
        app_name = self._test_app()
        if not app_name:
            self._show_error("Indique une application de test.")
            return
        self._persist_test_app()

        self._set_message("", None)
        self._set_analysis("Analyse de la page en cours…")
        self.analyze_btn.setEnabled(False)
        self._analysis_worker = AnalyzeWorker(base, app_name, self)
        self._analysis_worker.outcome.connect(self._analysis_done)
        self._analysis_worker.finished.connect(self._analysis_finished)
        self._analysis_worker.start()

    def _analysis_done(self, result) -> None:
        self._structures = []
        self.structure_list.clear()
        self.samples_table.setRowCount(0)
        self.samples_table.setVisible(False)
        self.structure_list.setVisible(False)

        if result.get("error"):
            self._set_analysis(
                f"Analyse impossible : {result['error']}", theme.DANGER
            )
            return
        if result.get("blocked"):
            self._set_analysis(
                f"{result['blocked']}. Ce site n'est pas pris en charge : "
                "il demande un vrai navigateur.",
                theme.DANGER,
            )
            return

        structures = result.get("structures") or []
        if not structures:
            self._set_analysis(
                "Aucune structure reconnue. Vérifie que l'application de "
                "test existe sur ce site, ou renseigne les champs avancés.",
                theme.WARNING,
            )
            return

        self._structures = structures
        self._set_analysis(
            "Choisis la structure qui reflète le mieux les résultats."
        )
        for number, item in enumerate(structures, start=1):
            best = item["best"]["version"] if item["best"] else "aucune"
            self.structure_list.addItem(
                f"Structure {number} — {item['count']} résultats, "
                f"{item['matched']} correspondent · meilleure : {best}"
            )
        self.structure_list.setVisible(True)

    def _structure_chosen(self, row: int) -> None:
        if not 0 <= row < len(self._structures):
            return
        structure = self._structures[row]
        for key, _label, _rel in XPATH_FIELDS:
            self.xpath_edits[key].setText(structure[key])
        self.advanced_btn.setChecked(True)

        samples = structure["samples"]
        self.samples_table.setRowCount(len(samples))
        for index, sample in enumerate(samples):
            cells = (
                sample["name"],
                sample["version"],
                sample["url"],
                "✓" if sample["match"] else "✗",
            )
            for column, text in enumerate(cells):
                self.samples_table.setItem(
                    index, column, QTableWidgetItem(text)
                )
        self.samples_table.setVisible(True)

    def _analysis_finished(self) -> None:
        worker, self._analysis_worker = self._analysis_worker, None
        self.analyze_btn.setEnabled(True)
        if worker is not None:
            worker.deleteLater()

    # --- Test --------------------------------------------------------------------------

    def _start_test(self) -> None:
        if self._is_torznab():
            self._start_torznab_test()
            return
        if self._worker is not None:
            return
        self._ensure_structure()
        if self._xpath_problems():
            self._show_error(
                "Corrige les XPath signalés avant de tester la source."
            )
            return
        config = self._validated()
        if config is None:
            return
        app_name = self._test_app()
        if not app_name:
            self._show_error("Indique une application de test.")
            return
        self._persist_test_app()

        self._set_message("Test en cours…", None)
        self.test_btn.setEnabled(False)
        self._worker = SourceTestWorker(config, app_name, self)
        self._worker.outcome.connect(self._test_done)
        self._worker.finished.connect(self._worker_finished)
        self._worker.start()

    def _test_done(self, result) -> None:
        if not isinstance(result, dict):
            result = {"status": "error", "message": str(result)}
        status = result.get("status")
        color = {"found": theme.SUCCESS, "not_found": theme.WARNING}.get(
            status, theme.DANGER
        )
        text = html.escape(str(result.get("message") or "Test terminé."))

        first = result.get("first_result")
        url = safe_link(first.get("url")) if isinstance(first, dict) else None
        if url:
            link = (
                f'<a href="{html.escape(url, quote=True)}" '
                f'style="color:{theme.ACCENT_STRONG}">'
                f"{html.escape(url)}</a>"
            )
            if html.escape(url) in text:
                text = text.replace(html.escape(url), link, 1)
            else:
                name = " ".join(
                    part
                    for part in (first.get("name"), first.get("version"))
                    if part
                )
                text += f"<br>1er résultat : {html.escape(name)} → {link}"
        self._set_message(text, color)

    def _worker_finished(self) -> None:
        worker, self._worker = self._worker, None
        self.test_btn.setEnabled(True)
        if worker is not None:
            worker.deleteLater()

    def _detach(self, worker, slot, finished_slot) -> None:
        """Détache un thread sans bloquer l'UI ; il finit en arrière-plan."""
        for signal, target in (
            (worker.outcome, slot),
            (worker.finished, finished_slot),
        ):
            try:
                signal.disconnect(target)
            except (RuntimeError, TypeError):
                pass
        if worker.isRunning():
            # Le thread reste référencé jusqu'à sa fin.
            worker.setParent(None)
            _orphans.append(worker)
            worker.finished.connect(lambda w=worker: _release(w))
            worker.finished.connect(worker.deleteLater)

    def _stop_worker(self) -> None:
        """Détache les threads de test et d'analyse (idempotent)."""
        worker, self._worker = self._worker, None
        if worker is not None:
            self._detach(worker, self._test_done, self._worker_finished)
        analysis, self._analysis_worker = self._analysis_worker, None
        if analysis is not None:
            self._detach(
                analysis, self._analysis_done, self._analysis_finished
            )
        torznab, self._torznab_worker = self._torznab_worker, None
        if torznab is not None:
            self._detach(torznab, self._torznab_done, self._torznab_finished)
        self._set_torznab_busy(False)
        self.test_btn.setEnabled(True)
        self.analyze_btn.setEnabled(True)

    # --- Enregistrement ------------------------------------------------------------------

    def save(self) -> bool:
        """Valide puis enregistre ; retourne False (message inline) sinon."""
        if self._is_torznab():
            problem = self._torznab_problem()
            if problem:
                self._show_error(problem)
                return False
        self._ensure_structure()
        if self._xpath_problems():
            self._show_error(
                "Corrige les XPath signalés avant d'enregistrer."
            )
            return False
        self._persist_test_app()

        row = self._row
        try:
            if row is not None and row["builtin"]:
                self.settings.update_builtin_source(
                    row["name"], self._config()
                )
            else:
                config = self._validated()
                if config is None:
                    return False
                if row is None:
                    self.settings.add_custom_source(config)
                else:
                    self.settings.update_custom_source(row["name"], config)
        except (OSError, ValueError) as exc:
            self._show_error(f"Impossible d'enregistrer la source : {exc}")
            return False
        self._stop_worker()
        self.saved.emit()
        return True

    def _reset_builtin(self) -> None:
        row = self._row
        if row is None or not row["builtin"]:
            return
        try:
            self.settings.reset_builtin_source(row["name"])
        except (OSError, ValueError) as exc:
            self._show_error(f"Rétablissement impossible : {exc}")
            return
        fresh = next(
            (
                item
                for item in describe_sources(self.settings.get_sources_config())
                if item["name"] == row["name"]
            ),
            row,
        )
        self.load(fresh)
        self.changed.emit()
        self._set_message("Valeurs par défaut rétablies.", theme.SUCCESS)

    def _cancel(self) -> None:
        self._stop_worker()
        self.cancelled.emit()


# --- Popin ------------------------------------------------------------------------------


class SourcesDialog(QDialog):
    """« Gérer les sources » : liste de blocs, puis formulaire (même popin)."""

    sources_changed = Signal()

    def __init__(self, settings, parent=None, *, favicons=None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.setWindowTitle("Gérer les sources")
        self.setMinimumSize(700, 580)
        self.setStyleSheet(app_stylesheet())
        self.favicons = favicons or FaviconLoader(self)
        self.favicons.ready.connect(self._on_favicon)
        self.cards: dict[str, SourceCard] = {}

        # Page liste
        title = QLabel("Gérer les sources")
        title.setObjectName("dialog_title")
        subtitle = QLabel(
            "Active, modifie ou supprime les sources de recherche, "
            "ou ajoutes-en une nouvelle."
        )
        subtitle.setObjectName("muted")
        subtitle.setWordWrap(True)

        self.cards_layout = QVBoxLayout()
        self.cards_layout.setSpacing(theme.SPACE_SM)
        self.add_block = _button("+ ajouter une source", "add_block")
        self.add_block.setAccessibleName("Ajouter une source")
        self.add_block.clicked.connect(lambda: self.show_form(None))
        self.restore_link = _button(
            "Restaurer les sources intégrées", "link"
        )
        self.restore_link.clicked.connect(self._restore_builtin)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, theme.SPACE_SM, 0)
        content_layout.setSpacing(theme.SPACE_SM)
        content_layout.addLayout(self.cards_layout)
        content_layout.addWidget(self.add_block)
        content_layout.addWidget(self.restore_link, 0, Qt.AlignLeft)
        content_layout.addStretch()
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setWidget(content)

        self.list_page = QWidget()
        list_layout = QVBoxLayout(self.list_page)
        list_layout.setContentsMargins(0, 0, 0, 0)
        list_layout.setSpacing(theme.SPACE_MD)
        list_layout.addWidget(title)
        list_layout.addWidget(subtitle)
        list_layout.addWidget(self.scroll, 1)

        # Page formulaire
        self.form = SourceForm(settings)
        self.form.open_url = self._open_url
        self.form.saved.connect(self._form_saved)
        self.form.changed.connect(self.sources_changed)
        self.form.cancelled.connect(self.show_list)

        self.stack = QStackedWidget()
        self.stack.addWidget(self.list_page)
        self.stack.addWidget(self.form)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            theme.SPACE_XL, theme.SPACE_XL, theme.SPACE_XL, theme.SPACE_XL
        )
        layout.addWidget(self.stack)

        self._rebuild()
        retranslate(self)

    # --- Navigation ---------------------------------------------------------------

    def show_list(self) -> None:
        self._rebuild()
        self.stack.setCurrentWidget(self.list_page)

    def show_form(self, name: str | None = None) -> None:
        """Ouvre le formulaire : nouvelle source ou édition de `name`."""
        row = None
        if name is not None:
            row = next(
                (
                    item
                    for item in describe_sources(
                        self.settings.get_sources_config()
                    )
                    if item["name"] == name
                ),
                None,
            )
            if row is None:
                return
        self.form.load(row)
        retranslate(self.form)
        self.stack.setCurrentWidget(self.form)

    def in_form(self) -> bool:
        return self.stack.currentWidget() is self.form

    def _form_saved(self) -> None:
        self.show_list()
        self.sources_changed.emit()

    def _open_url(self, url: str) -> None:
        parent = self.parent()
        opener = getattr(parent, "open_external", None)
        if callable(opener):
            opener(url)
        else:
            QDesktopServices.openUrl(QUrl.fromEncoded(url.encode()))

    # --- Liste ----------------------------------------------------------------------

    def _rebuild(self) -> None:
        while self.cards_layout.count():
            item = self.cards_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self.cards = {}

        rows = describe_sources(self.settings.get_sources_config())
        for row in rows:
            if row["hidden"]:
                continue
            card = SourceCard(row)
            name = row["name"]
            card.toggle_btn.clicked.connect(
                lambda _c=False, n=name: self._toggle(n)
            )
            card.edit_btn.clicked.connect(
                lambda _c=False, n=name: self.show_form(n)
            )
            card.delete_btn.clicked.connect(
                lambda _c=False, n=name: self._delete(n)
            )
            self.cards[name] = card
            self.cards_layout.addWidget(card)
            card.set_favicon(self.favicons.pixmap(self._favicon_host(row)))

        self.restore_link.setVisible(any(row["hidden"] for row in rows))
        retranslate(self.list_page)

    @staticmethod
    def _favicon_host(row: dict) -> str:
        # Source à clé d'API : l'hôte est celui d'un indexeur privé, on
        # n'y envoie pas de requête de favicon.
        if "api_key" in row["config"]:
            return ""
        return row.get("host") or ""

    def _on_favicon(self, host: str) -> None:
        for card in self.cards.values():
            if (card.row.get("host") or "").lower() == host:
                card.set_favicon(self.favicons.pixmap(host))

    def _persist(self, action) -> bool:
        try:
            action()
        except (OSError, ValueError) as exc:
            QMessageBox.warning(
                self, t("Sources"),
                t("Modification impossible : {exc}", exc=exc),
            )
            return False
        self._rebuild()
        self.sources_changed.emit()
        return True

    def _toggle(self, name: str) -> None:
        card = self.cards.get(name)
        if card is None:
            return
        if card.row["enabled"]:
            self._persist(lambda: self.settings.remove_source(name))
        else:
            self._persist(lambda: self.settings.restore_source(name))

    def _delete(self, name: str) -> None:
        card = self.cards.get(name)
        if card is None:
            return
        extra = (
            "\nElle pourra être restaurée depuis cette fenêtre."
            if card.row["builtin"]
            else ""
        )
        answer = QMessageBox.question(
            self,
            t("Supprimer la source"),
            t("Supprimer la source « {label} » ?", label=card.row["label"])
            + extra,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._persist(lambda: self.settings.delete_source(name))

    def _restore_builtin(self) -> None:
        self._persist(self.settings.restore_builtin_sources)

    # --- Fermeture ---------------------------------------------------------------------

    def reject(self) -> None:
        # Échap depuis le formulaire : retour à la liste avant de fermer.
        if self.in_form():
            self.form._cancel()
            return
        super().reject()

    def done(self, result: int) -> None:
        # Les threads sont détachés avant la destruction de la popin.
        self.form._stop_worker()
        super().done(result)

    def closeEvent(self, event) -> None:
        self.form._stop_worker()
        super().closeEvent(event)
