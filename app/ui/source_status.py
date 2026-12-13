"""Indicateurs asynchrones d'accessibilité HTTP des providers."""

from datetime import datetime

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtNetwork import (
    QNetworkAccessManager,
    QNetworkReply,
    QNetworkRequest,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from app.ui import theme
from app.ui.i18n import t

TIMEOUT_MS = 8000

COLORS = {
    "pending": theme.TEXT_MUTED,
    "available": theme.SUCCESS,
    "unavailable": theme.DANGER,
}


def classify_response(
    status: int | None,
    network_ok: bool,
    timed_out: bool = False,
) -> tuple[str, str]:
    """Traduit un résultat HTTP en état lisible, sans prétendre tester le scraper."""
    if timed_out:
        return "unavailable", "Délai de réponse dépassé"

    if status is not None and 200 <= status < 300 and network_ok:
        return "available", f"Site accessible — HTTP {status}"

    if status is not None:
        return "unavailable", f"Accès non confirmé — HTTP {status}"

    return "unavailable", "Connexion impossible ou erreur TLS/DNS"


class SourceStatusWidget(QWidget):
    """Vérifie les URLs des providers sans modifier leurs sessions de scraping."""

    def __init__(
        self, providers, parent=None, *, auto_start=True, checks_enabled=True
    ):
        super().__init__(parent)
        # Désactivé (widget masqué) : aucune requête réseau n'est lancée ;
        # le contrôle est rattrapé à la réactivation.
        self._checks_enabled = bool(checks_enabled)
        self._stale = False
        self.manager = QNetworkAccessManager(self)
        self._sources = {}
        self._display = {}
        self._labels = {}
        self._pending = set()
        self._shown = {}  # nom -> (état, raison FR, heure) pour retraduire
        self._generation = 0

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        self._layout = layout

        title = QLabel("Sources")
        title.setObjectName("muted")
        layout.addWidget(title)

        self._build_labels(providers)

        layout.addStretch()

        self.retry_button = QPushButton("Retester les sites")
        self.retry_button.clicked.connect(self.refresh)
        layout.addWidget(self.retry_button)

        if auto_start and self._checks_enabled:
            QTimer.singleShot(0, self.refresh)
        elif auto_start:
            self._stale = True

    def set_checks_enabled(self, enabled: bool) -> None:
        """Active ou suspend les contrôles réseau ; rattrape si nécessaire."""
        self._checks_enabled = bool(enabled)
        if self._checks_enabled and self._stale:
            self.refresh()

    def _build_labels(self, providers) -> None:
        """Crée une pastille par provider, à la suite du titre."""
        for provider in providers:
            name = str(getattr(provider, "name", "") or "").strip()
            if not name or name in self._sources:
                continue

            url = str(getattr(provider, "base_url", "") or "")
            self._sources[name] = url
            display = getattr(provider, "label", None)
            self._display[name] = (
                display if isinstance(display, str) and display else name
            )

            label = QLabel()
            # Pas d'interprétation HTML des noms de providers.
            label.setTextFormat(Qt.PlainText)
            self._labels[name] = label
            # Après le titre (index 0) et les pastilles déjà présentes.
            self._layout.insertWidget(1 + len(self._labels) - 1, label)
            self._set_status(name, "pending", "Pas encore vérifié")

    def set_providers(self, providers) -> None:
        """Reconstruit les pastilles et relance le contrôle."""
        self._generation += 1
        for label in self._labels.values():
            self._layout.removeWidget(label)
            label.deleteLater()
        self._sources = {}
        self._display = {}
        self._labels = {}
        self._shown = {}
        self._pending = set()
        self._build_labels(providers)
        self.retry_button.setEnabled(True)
        self.refresh()

    def _set_status(self, name: str, state: str, reason: str) -> None:
        label = self._labels.get(name)
        if label is None:
            return
        self._shown[name] = (state, reason, datetime.now().strftime("%H:%M:%S"))
        self.retranslate_status()

    def retranslate_status(self) -> None:
        """Réécrit infobulles et noms accessibles dans la langue courante."""
        for name, (state, reason, stamp) in self._shown.items():
            label = self._labels.get(name)
            if label is None:
                continue
            shown = self._display.get(name, name)
            label.setText(f"● {shown}")
            label.setStyleSheet(f"color: {COLORS[state]};")
            label.setToolTip(
                f"{t(reason)}\n"
                f"{t('Contrôle : {stamp}', stamp=stamp)}\n"
                f"{t('Ce contrôle ne valide pas les résultats du scraper.')}"
            )
            label.setAccessibleName(f"{shown} : {t(reason)}")

    def refresh(self) -> None:
        """Ne lance pas une deuxième série pendant la première."""
        if not self._checks_enabled:
            self._stale = True
            return
        if self._pending:
            return
        self._stale = False

        self.retry_button.setEnabled(False)
        self._pending = set(self._sources)

        for name, url in self._sources.items():
            self._set_status(name, "pending", "Vérification en cours")
            parsed = QUrl(url)

            if (
                not parsed.isValid()
                or parsed.scheme() != "https"
                or not parsed.host()
                or parsed.userName()
                or parsed.password()
            ):
                self._complete(
                    name,
                    "pending",
                    "URL HTTPS exploitable non configurée",
                )
                continue

            self._start_request(name, parsed, use_get=False)

        if not self._pending:
            self.retry_button.setEnabled(True)

    def _complete(self, name: str, state: str, reason: str) -> None:
        self._set_status(name, state, reason)
        self._pending.discard(name)
        if not self._pending:
            self.retry_button.setEnabled(True)

    def _start_request(self, name: str, url: QUrl, *, use_get: bool) -> None:
        generation = self._generation
        request = QNetworkRequest(url)
        request.setRawHeader(
            b"User-Agent",
            b"MacTorrentUpdaterBeta6/SourceAvailability",
        )
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy,
        )

        reply = (
            self.manager.get(request)
            if use_get
            else self.manager.head(request)
        )
        reply.setReadBufferSize(65536)

        timer = QTimer(reply)
        timer.setSingleShot(True)
        state = {"completed": False, "timed_out": False}

        def http_status():
            value = reply.attribute(
                QNetworkRequest.Attribute.HttpStatusCodeAttribute
            )
            return int(value) if value is not None else None

        def complete(*args):
            # Une réponse d'une génération précédente est ignorée.
            if generation == self._generation:
                self._complete(*args)

        def on_timeout():
            state["timed_out"] = True
            reply.abort()

        def on_data():
            # Le GET de secours teste seulement l'accessibilité :
            # inutile de télécharger toute la page.
            status = http_status()
            if use_get and status is not None and 200 <= status < 300:
                state["completed"] = True
                timer.stop()
                complete(
                    name,
                    "available",
                    f"Site accessible — HTTP {status}",
                )
                reply.abort()

        def on_finished():
            timer.stop()
            status = http_status()

            if not state["completed"]:
                if (
                    not use_get
                    and not state["timed_out"]
                    and status in {405, 501}
                ):
                    if generation == self._generation:
                        self._start_request(
                            name, reply.url(), use_get=True
                        )
                else:
                    network_ok = (
                        reply.error()
                        == QNetworkReply.NetworkError.NoError
                    )
                    result, reason = classify_response(
                        status,
                        network_ok,
                        state["timed_out"],
                    )
                    complete(name, result, reason)

            reply.deleteLater()

        timer.timeout.connect(on_timeout)
        reply.readyRead.connect(on_data)
        reply.finished.connect(on_finished)
        timer.start(TIMEOUT_MS)
