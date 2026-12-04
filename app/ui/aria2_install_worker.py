"""Worker Qt : installe aria2 via Homebrew sans bloquer l'interface."""

from __future__ import annotations

import logging
import subprocess
from typing import Callable

from PySide6.QtCore import Signal

from app.core import aria2_client, aria2_setup
from app.ui.workers import CancellableWorker

PROGRESS_MESSAGE = "Installation d'aria2 en cours…"
NOT_FOUND_AFTER_INSTALL = (
    "Homebrew a terminé, mais aria2c reste introuvable. "
    "Relance l'application ou installe-le manuellement : brew install aria2"
)


class Aria2InstallWorker(CancellableWorker):
    """`brew install aria2` annulable ; progression indéterminée (0 %)."""

    progress = Signal(str, int, int, int)
    log = Signal(str)
    installed = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        *,
        find_brew: Callable = aria2_setup.find_brew,
        popen: Callable = subprocess.Popen,
        find_aria2c: Callable = aria2_client.find_aria2c,
        invalidate_cache: Callable = aria2_client.invalidate_aria2_cache,
        timeout: float = aria2_setup.INSTALL_TIMEOUT,
    ):
        super().__init__()
        self._find_brew = find_brew
        self._popen = popen
        self._find_aria2c = find_aria2c
        self._invalidate_cache = invalidate_cache
        self._timeout = timeout

    def run(self) -> None:
        try:
            self._install()
        except aria2_setup.Aria2SetupCancelled:
            self.log.emit("Installation annulée.")
        except aria2_setup.Aria2SetupError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 - jamais de crash du thread
            logging.exception("Installation d'aria2")
            self.failed.emit(f"Installation d'aria2 impossible ({exc}).")

    def _install(self) -> None:
        self.progress.emit(PROGRESS_MESSAGE, 0, 1, 1)
        brew = self._find_brew()
        if brew is None:
            raise aria2_setup.Aria2SetupError(
                aria2_setup.BREW_MISSING_MESSAGE
            )
        if self.cancelled:
            raise aria2_setup.Aria2SetupCancelled()

        command = aria2_setup.brew_install_command(brew)
        self.log.emit(f"Lancement de : {' '.join(command)}")
        aria2_setup.run_brew_install(
            brew,
            on_line=self.log.emit,
            is_cancelled=lambda: self.cancelled,
            popen=self._popen,
            timeout=self._timeout,
        )

        self._invalidate_cache()
        path = self._find_aria2c()
        if not path:
            raise aria2_setup.Aria2SetupError(NOT_FOUND_AFTER_INSTALL)
        self.installed.emit(str(path))
