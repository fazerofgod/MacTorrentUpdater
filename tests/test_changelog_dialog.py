from PySide6.QtWidgets import QApplication, QTextBrowser

from app.ui.changelog_dialog import changelog_text, show_changelog


def test_changelog_text_reads_file_and_falls_back(tmp_path):
    assert "## [Non publié]" in changelog_text()
    assert "introuvable" in changelog_text(tmp_path / "absent.md")


def test_show_changelog_renders_markdown():
    app = QApplication.instance() or QApplication([])
    dialog = show_changelog()
    try:
        assert dialog.windowTitle().startswith("Nouveautés — version ")
        assert "Changelog" in dialog.findChild(QTextBrowser).toPlainText()
    finally:
        dialog.close()
        app.processEvents()
