"""Fenêtre « Nouveautés » : affiche CHANGELOG.md (Markdown) du projet."""

from pathlib import Path

from app.core.app_version import current_version
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QTextBrowser, QVBoxLayout

ROOT = Path(__file__).resolve().parents[2]
CHANGELOG = ROOT / "CHANGELOG.md"


def changelog_text(path: Path = CHANGELOG) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return "Journal des modifications introuvable (CHANGELOG.md)."


def show_changelog(parent=None) -> QDialog:
    dialog = QDialog(parent)
    dialog.setWindowTitle(f"Nouveautés — version {current_version()}")
    dialog.resize(760, 620)
    browser = QTextBrowser(dialog)
    browser.setOpenExternalLinks(True)
    browser.setMarkdown(changelog_text())
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dialog)
    buttons.rejected.connect(dialog.reject)
    layout = QVBoxLayout(dialog)
    layout.addWidget(browser)
    layout.addWidget(buttons)
    dialog.open()
    return dialog
