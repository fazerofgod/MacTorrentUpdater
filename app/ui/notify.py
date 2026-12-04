"""Notification système macOS (osascript), jamais bloquante ni fatale."""

from __future__ import annotations

import logging
import subprocess
import threading
from typing import Callable

OSASCRIPT = "/usr/bin/osascript"
NOTIFY_TIMEOUT = 5.0


def applescript_quote(text: object) -> str:
    """Littéral AppleScript entre guillemets (échappe \\ et ")."""
    value = str(text).replace("\r", " ").replace("\n", " ")
    value = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{value}"'


def notification_command(title: str, message: str) -> list[str]:
    script = (
        f"display notification {applescript_quote(message)} "
        f"with title {applescript_quote(title)}"
    )
    return [OSASCRIPT, "-e", script]


def notify(
    title: str, message: str, *, run: Callable = subprocess.run
) -> bool:
    """Affiche une notification macOS ; retourne False en cas d'échec."""
    try:
        result = run(
            notification_command(title, message),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=NOTIFY_TIMEOUT,
            check=False,
        )
    except Exception as exc:  # noqa: BLE001 - une notification est facultative
        logging.warning("Notification non affichée : %s", exc)
        return False
    code = getattr(result, "returncode", 0)
    if code:
        logging.warning("Notification non affichée (osascript code %s)", code)
        return False
    return True


def notify_async(
    title: str, message: str, *, run: Callable = subprocess.run
) -> threading.Thread:
    """Comme notify(), sur un thread daemon (n'attend jamais l'interface)."""
    thread = threading.Thread(
        target=notify,
        args=(title, message),
        kwargs={"run": run},
        name="notify",
        daemon=True,
    )
    thread.start()
    return thread
