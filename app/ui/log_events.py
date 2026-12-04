"""Moteur de journal structuré : événements, tampon thread-safe, handler Qt.

Les producteurs (workers, installateur, aria2) appellent `LogBuffer.emit`
depuis n'importe quel thread sans jamais toucher à l'UI ; le tampon livre des
lots (`batch_ready`) au thread propriétaire via un QTimer.
"""

from __future__ import annotations

import contextvars
import logging
import re
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator

from PySide6.QtCore import QObject, QTimer, Signal

LEVELS = ("DEBUG", "INFO", "WARN", "ERROR")
FLUSH_INTERVAL_MS = 100
MAX_PENDING = 5000


@dataclass
class LogEvent:
    ts: float
    level: str
    app: str | None
    stage: str | None
    message: str
    key: str | None = None


def format_event(ev: LogEvent) -> str:
    """« HH:MM:SS  [App] [étape] message » (heure locale, parties absentes omises)."""
    stamp = time.strftime("%H:%M:%S", time.localtime(ev.ts))
    parts = []
    if ev.app:
        parts.append(f"[{ev.app}]")
    if ev.stage:
        parts.append(f"[{ev.stage}]")
    if ev.message:
        parts.append(str(ev.message))
    return f"{stamp}  " + " ".join(parts)


# --- contexte de journalisation (hérité par les appels `logging.*`) ----------

LOG_APP: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "log_app", default=None
)
LOG_STAGE: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "log_stage", default=None
)


def set_log_context(
    app: str | None = None, stage: str | None = None
) -> tuple[str | None, str | None]:
    """Fixe app et étape du thread courant (None efface) ; retourne l'ancien état."""
    previous = (LOG_APP.get(), LOG_STAGE.get())
    LOG_APP.set(app)
    LOG_STAGE.set(stage)
    return previous


@contextmanager
def log_context(
    app: str | None = None, stage: str | None = None
) -> Iterator[None]:
    """Contexte temporaire ; un paramètre None conserve la valeur héritée."""
    tokens = []
    if app is not None:
        tokens.append((LOG_APP, LOG_APP.set(app)))
    if stage is not None:
        tokens.append((LOG_STAGE, LOG_STAGE.set(stage)))
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


# --- masquage des secrets -----------------------------------------------------

_KEYWORDS = r"(?:secret|token|passw(?:or)?d|pwd|api[-_]?key)"
_SCHEMES = r"(?:Bearer|Basic|Digest|Token)"

# « clé: valeur », « clé=valeur », JSON/dict (« {"token": "x"} »), valeurs
# entre guillemets (espaces permis) et en-têtes « Authorization: Basic x ».
# Le préfixe de clé est borné ({0,30}) : pas de retour arrière quadratique.
_SECRET_RE = re.compile(
    r"(?i)(?P<key>[\"']?\b(?:[\w.-]{0,30}" + _KEYWORDS + r"|authorization)"
    r"[\"']?)"
    r"(?P<sep>\s*[=:]\s*)"
    r"(?:(?P<scheme>" + _SCHEMES + r")\s+)?"
    r"(?P<value>\"[^\"]*\"|'[^']*'|[^\s,;&'\"}\])]+)"
)
# Option de ligne de commande : « --rpc-secret valeur ».
_FLAG_RE = re.compile(
    r"(?i)(?P<flag>--[\w-]{0,30}" + _KEYWORDS + r")(?P<sep>\s+)"
    r"(?P<value>\"[^\"]*\"|'[^']*'|(?!-)[^\s'\"]+)"
)
# Identifiants dans une URL : « https://utilisateur:mot-de-passe@hôte ».
_USERINFO_RE = re.compile(
    r"(?P<scheme>\b[A-Za-z][A-Za-z0-9+.-]{0,20}://)"
    r"(?P<user>[^\s/:@?#]*):(?P<secret>[^\s/@?#]*)@"
)


def _mask(value: str) -> str:
    quote = value[0] if value[:1] in ("\"", "'") else ""
    return f"{quote}***{quote}"


def _mask_secret(match: re.Match) -> str:
    scheme = f"{match['scheme']} " if match["scheme"] else ""
    return f"{match['key']}{match['sep']}{scheme}{_mask(match['value'])}"


def redact(text: str) -> str:
    """Masque les secrets : « rpc-secret=… », « token: … », JSON, URL, flags."""
    text = _USERINFO_RE.sub(r"\g<scheme>\g<user>:***@", text)
    text = _FLAG_RE.sub(
        lambda m: f"{m['flag']}{m['sep']}{_mask(m['value'])}", text
    )
    return _SECRET_RE.sub(_mask_secret, text)


# --- tampon -------------------------------------------------------------------


class LogBuffer(QObject):
    """File thread-safe d'événements, vidée par lots sur le thread propriétaire."""

    batch_ready = Signal(list)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        interval_ms: int = FLUSH_INTERVAL_MS,
        max_pending: int = MAX_PENDING,
    ):
        super().__init__(parent)
        self._lock = threading.Lock()
        self._pending: deque[LogEvent] = deque()
        self._dropped = 0
        self._max_pending = max(1, int(max_pending))
        # Créé sur le thread propriétaire : le timeout y est livré.
        self._timer = QTimer(self)
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self.flush)
        self._timer.start()

    def emit(self, event, *args):
        """Dépose un événement ; appelable depuis n'importe quel thread.

        PySide6 appelle `QObject.emit(signal, *valeurs)` pour émettre ses
        signaux : tout autre appel que `emit(LogEvent)` est donc relayé tel
        quel à l'implémentation de Qt (sinon `batch_ready` ne partirait plus).
        """
        if args or not isinstance(event, LogEvent):
            return super().emit(event, *args)
        with self._lock:
            self._pending.append(event)
            while len(self._pending) > self._max_pending:
                self._pending.popleft()
                self._dropped += 1

    def flush(self) -> None:
        """Émet immédiatement le lot en attente (timer, tests, closeEvent)."""
        with self._lock:
            if not self._pending and not self._dropped:
                return
            batch = list(self._pending)
            self._pending.clear()
            dropped, self._dropped = self._dropped, 0
        if dropped:
            batch.insert(
                0,
                LogEvent(
                    ts=batch[0].ts if batch else time.time(),
                    level="WARN",
                    app=None,
                    stage=None,
                    message=f"… {dropped} messages omis",
                ),
            )
        self.batch_ready.emit(batch)

    def stop(self) -> None:
        """Arrête le timer après un dernier vidage."""
        self.flush()
        self._timer.stop()


# --- handler logging ----------------------------------------------------------

def _level_name(levelno: int) -> str:
    if levelno >= logging.ERROR:
        return "ERROR"
    if levelno >= logging.WARNING:
        return "WARN"
    if levelno >= logging.INFO:
        return "INFO"
    return "DEBUG"


# `logging.error(..., extra=NO_JOURNAL)` : reste dans le fichier de log et la
# console, mais n'est pas répété dans le journal quand un événement riche
# (LogEvent émis directement) décrit déjà la même chose.
NO_JOURNAL = {"journal": False}


class QtLogHandler(logging.Handler):
    """Transmet les enregistrements `logging` d'« app.* » à un LogBuffer.

    Les appels `logging.xxx(...)` directs (logger racine, nommé « root »)
    sont aussi acceptés par défaut : l'application les utilise partout ; les
    bibliothèques tierces (loggers nommés) restent exclues. Ne lève jamais et
    ne bloque jamais (simple dépôt dans une file bornée).
    """

    def __init__(
        self,
        buffer: LogBuffer,
        level: int = logging.NOTSET,
        prefixes: tuple[str, ...] = ("app.", "root"),
    ):
        super().__init__(level)
        self._buffer = buffer
        self._prefixes = prefixes

    def _accepts(self, name: str) -> bool:
        return any(
            name == p.rstrip(".") or name.startswith(p if p.endswith(".") else p + ".")
            for p in self._prefixes
        )

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if not self._accepts(record.name):
                return
            if getattr(record, "journal", True) is False:
                return  # déjà publié par un événement dédié (NO_JOURNAL)
            message = redact(record.getMessage())
            if record.exc_info and record.exc_info[0] is not None:
                message += f" ({record.exc_info[0].__name__})"
            self._buffer.emit(
                LogEvent(
                    ts=record.created,
                    level=_level_name(record.levelno),
                    app=LOG_APP.get(),
                    stage=LOG_STAGE.get(),
                    message=message,
                )
            )
        except Exception:  # un journal ne doit jamais casser l'appelant
            pass
