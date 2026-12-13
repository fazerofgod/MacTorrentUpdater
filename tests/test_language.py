"""Changement de langue FR/EN : catalogue, retranslate, fenêtre, réglages."""

import re

import pytest
from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QLabel, QMenu, QPushButton, QWidget

from app.core.settings_manager import SettingsManager
from app.ui import i18n
from app.ui.main_window_parts.language import apply_language
from install_fakes import drain_and_close, make_window

ACCENT = re.compile("[éèêàùçôÉÀ]")
PROPS = ("text", "title", "toolTip", "placeholderText", "windowTitle")


@pytest.fixture(autouse=True)
def back_to_french():
    yield
    i18n.set_language("fr")


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_catalog_has_no_ambiguous_reverse():
    assert len(set(i18n.EN.values())) == len(i18n.EN)


def test_t_and_retranslate_roundtrip(qapp):
    root = QWidget()
    label = QLabel("Annuler", root)
    button = QPushButton("Vider", root)
    button.setToolTip("Retirer tous les résultats")
    unknown = QLabel("Texte inconnu é", root)
    action = QAction("Installer", root)
    before = (label.text(), button.text(), button.toolTip(), action.text())

    i18n.set_language("en")
    i18n.retranslate(root)
    assert label.text() == i18n.EN["Annuler"] != "Annuler"
    assert button.toolTip() == i18n.EN["Retirer tous les résultats"]
    assert action.text() == i18n.EN["Installer"]
    assert unknown.text() == "Texte inconnu é"
    assert i18n.t("{n} élément(s) · {size}", n=2, size="1 Mo").startswith("2 ")

    i18n.set_language("fr")
    i18n.retranslate(root)
    assert (label.text(), button.text(), button.toolTip(), action.text()) == before
    assert unknown.text() == "Texte inconnu é"
    i18n.set_language("de")  # code inconnu ignoré
    assert i18n.language() == "fr"


@pytest.fixture
def win(qapp, tmp_path, monkeypatch):
    window = make_window(tmp_path, monkeypatch)
    yield window
    drain_and_close(window)


def header(window):
    return window.model.headerData(2, Qt.Horizontal)


def test_window_switch_and_persist(win):
    fr_text, fr_header = win.action_changelog.text(), header(win)
    assert fr_header == "Version installée"
    apply_language(win, "en")
    assert win.action_changelog.text() != fr_text
    assert header(win) == i18n.EN["Version installée"]
    assert win.settings.get_ui_option("language") == "en"
    assert win.language_actions["English"].isChecked()
    apply_language(win, "fr")
    assert win.action_changelog.text() == fr_text
    assert header(win) == fr_header
    assert win.settings.get_ui_option("language") == "fr"


def test_catalog_covers_window_texts(win):
    apply_language(win, "en", save=False)
    missing = set()
    for obj in [win, win.actions_menu, *win.findChildren(QObject),
                *win.actions_menu.findChildren(QObject)]:
        meta = obj.metaObject()
        for name in PROPS:
            if meta.indexOfProperty(name) < 0:
                continue
            value = obj.property(name)
            # « Français » : nom de langue, volontairement jamais traduit.
            if value == "Français":
                continue
            if isinstance(value, str) and (
                ACCENT.search(value)
                or (value in i18n.EN and i18n.EN[value] != value)
            ):
                missing.add(f"{type(obj).__name__}.{name}: {value!r}")
    assert not missing, "\n".join(sorted(missing))


def test_invalid_language_falls_back_to_french(tmp_path):
    path = tmp_path / "s.json"
    manager = SettingsManager(str(path))
    assert manager.set_ui_option("language", "en")
    assert manager.get_ui_option("language") == "en"
    assert not manager.set_ui_option("language", "de")
    path.write_text('{"ui_options": {"language": "de"}}', encoding="utf-8")
    assert SettingsManager(str(path)).get_ui_option("language") == "fr"


def test_dialogs_follow_language(win, tmp_path):
    from app.core.uninstaller import Trace
    from app.ui import sources_dialog as sd
    from app.ui.uninstall_dialog import UninstallDialog

    apply_language(win, "en", save=False)
    loader = sd.FaviconLoader(cache_dir=tmp_path / "fav", network=False)
    dialogs = [
        sd.SourcesDialog(win.settings, favicons=loader),
        UninstallDialog(
            "Demo", [Trace(tmp_path / "Demo.app", "Application", 10, False)]
        ),
    ]
    missing = set()
    for dialog in dialogs:
        for obj in [dialog, *dialog.findChildren(QObject)]:
            meta = obj.metaObject()
            for name in PROPS:
                value = obj.property(name) if meta.indexOfProperty(name) >= 0 else None
                if isinstance(value, str) and ACCENT.search(value):
                    missing.add(f"{type(obj).__name__}.{name}: {value!r}")
    assert not missing, "\n".join(sorted(missing))


def test_untranslated_labels_are_not_catalog_values():
    # Un libellé déjà anglais (modes, langues) ne doit jamais être retraduit.
    for fixed in ("Search", "Updates", "English", "Torrent", "Sources"):
        assert fixed not in i18n._REVERSE
