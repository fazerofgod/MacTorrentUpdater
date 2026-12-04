"""Popin « Gérer les sources » : configuration Torznab de la source C411."""

import html
import json
import threading
import time

import pytest
from PySide6.QtWidgets import QApplication, QLineEdit

from app.core.providers.torznab import TorznabProvider
from app.core.settings_manager import SettingsManager
from app.core.sources import describe_sources
from app.ui import sources_dialog as sd

URL = "https://prowlarr.example.org/1/api"
KEY = "k3y-SECRET-0123456789abcdef"
NEW_KEY = "n3w-SECRET-fedcba9876543210"


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def settings(tmp_path):
    return SettingsManager(str(tmp_path / "settings.json"))


@pytest.fixture
def popin(qapp, settings, tmp_path):
    loader = sd.FaviconLoader(cache_dir=tmp_path / "fav", network=False)
    dialog = sd.SourcesDialog(settings, favicons=loader)
    yield dialog
    dialog.close()
    for _ in range(5):
        QApplication.processEvents()


def wait_for(condition, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QApplication.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    return False


def row_of(settings, name="c411"):
    return next(
        r for r in describe_sources(settings.get_sources_config())
        if r["name"] == name
    )


def configure(settings, url=URL, key=KEY):
    settings.update_builtin_source(
        "c411", {"label": "C411", "base_url": url, "api_key": key}
    )


def stored_key(settings):
    return settings.get_builtin_override("c411").get("api_key")


def message_text(form):
    return html.unescape(form.message.text())


def fake_connection(result, calls=None, gate=None):
    def fake(self, base_url=None, api_key=None):
        if calls is not None:
            calls.append((base_url, api_key))
        if gate is not None:
            gate.wait(5)
        return result
    return fake


# --- Champs affichés ---------------------------------------------------------


def test_torznab_fields_shown_only_for_c411(popin):
    form = popin.form
    popin.show_form("c411")
    assert popin.in_form()
    assert not form.torznab_url_box.isHidden()
    assert not form.api_key_box.isHidden()
    assert form.url_box.isHidden()
    assert form.test_box.isHidden()
    assert form.torrent_check.isHidden()
    assert form.locked_note.isHidden()
    assert not form.test_btn.isHidden()
    assert form.api_key_edit.echoMode() == QLineEdit.EchoMode.Password

    for name in ("torrentmac", "macappdownload"):
        popin.show_form(name)
        assert form.torznab_url_box.isHidden()
        assert form.api_key_box.isHidden()

    popin.show_form(None)
    assert form.torznab_url_box.isHidden()
    assert form.api_key_box.isHidden()
    assert not form.url_box.isHidden()


def test_url_prefilled_but_key_never(popin, settings):
    configure(settings)
    popin.show_form("c411")
    form = popin.form
    assert form.torznab_url_edit.text() == URL
    assert form.api_key_edit.text() == ""
    assert "laisser vide" in form.api_key_edit.placeholderText()
    assert KEY not in form.api_key_edit.placeholderText()
    assert all(KEY not in e.text() for e in form.findChildren(QLineEdit))


def test_placeholder_without_stored_key(popin):
    popin.show_form("c411")
    assert "laisser vide" not in popin.form.api_key_edit.placeholderText()
    assert popin.form.torznab_url_edit.text() == ""


def test_show_toggle_reveals_only_typed_text(popin, settings):
    configure(settings)
    popin.show_form("c411")
    form = popin.form
    form.api_key_edit.setText("typed")
    form.api_key_toggle.setChecked(True)
    assert form.api_key_edit.echoMode() == QLineEdit.EchoMode.Normal
    assert form.api_key_edit.text() == "typed"
    popin.show_form("c411")  # rechargement : masqué et vidé
    assert form.api_key_edit.echoMode() == QLineEdit.EchoMode.Password
    assert form.api_key_edit.text() == ""


# --- Liste -----------------------------------------------------------------


def test_list_shows_unconfigured_then_configured(popin, settings):
    popin._rebuild()
    card = popin.cards["c411"]
    assert not card.state_label.isHidden()
    assert card.state_label.text() == "Non configurée"

    configure(settings)
    popin._rebuild()
    assert popin.cards["c411"].state_label.isHidden()
    assert row_of(settings)["configured"] is True


def test_list_unconfigured_disabled_shows_disabled(popin, settings):
    settings.remove_source("c411")
    popin._rebuild()
    assert popin.cards["c411"].state_label.text() == "Désactivée"


# --- Enregistrement ------------------------------------------------------------


def test_save_stores_url_and_key_then_clears_field(popin, settings):
    popin.show_form("c411")
    form = popin.form
    form.torznab_url_edit.setText(URL)
    form.api_key_edit.setText(KEY)
    assert form.save() is True
    assert stored_key(settings) == KEY
    assert row_of(settings)["configured"] is True
    assert KEY not in json.dumps(describe_sources(settings.get_sources_config()))
    popin.show_form("c411")
    assert form.api_key_edit.text() == ""


def test_empty_key_keeps_stored_key_on_save(popin, settings):
    configure(settings)
    popin.show_form("c411")
    form = popin.form
    # Même hôte (autre chemin) : la clé enregistrée est conservée.
    form.torznab_url_edit.setText("https://prowlarr.example.org/2/api")
    assert form.api_key_edit.text() == ""
    assert form.save() is True
    override = settings.get_builtin_override("c411")
    assert override["api_key"] == KEY
    assert override["base_url"] == "https://prowlarr.example.org/2/api"


def test_new_host_without_key_blocks_save(popin, settings):
    configure(settings)
    popin.show_form("c411")
    form = popin.form
    form.torznab_url_edit.setText("https://autre.example.org/api")
    assert form.save() is False
    assert popin.in_form()
    assert "Saisissez la clé API pour ce nouvel hôte" in message_text(form)
    assert KEY not in message_text(form)
    assert settings.get_builtin_override("c411")["base_url"] == URL
    assert stored_key(settings) == KEY


def test_new_host_with_key_saves(popin, settings):
    configure(settings)
    popin.show_form("c411")
    form = popin.form
    form.torznab_url_edit.setText("https://autre.example.org/api")
    form.api_key_edit.setText(NEW_KEY)
    assert form.save() is True
    assert stored_key(settings) == NEW_KEY


def test_new_host_without_key_blocks_test(popin, settings, monkeypatch):
    configure(settings)
    calls = []
    monkeypatch.setattr(
        TorznabProvider,
        "test_connection",
        fake_connection({"ok": True, "error": None, "categories": []}, calls),
    )
    popin.show_form("c411")
    form = popin.form
    form.torznab_url_edit.setText("https://autre.example.org/api")
    form.test_btn.click()
    assert calls == []
    assert "Saisissez la clé API pour ce nouvel hôte" in message_text(form)


def test_api_key_in_url_blocks_save(popin, settings):
    popin.show_form("c411")
    form = popin.form
    form.torznab_url_edit.setText(f"{URL}?apikey=abc123")
    form.api_key_edit.setText(NEW_KEY)
    assert form.save() is False
    assert "Ne collez pas la clé API dans l'URL" in message_text(form)
    assert "abc123" not in message_text(form)
    assert stored_key(settings) is None


def test_typed_key_replaces_stored_key(popin, settings):
    configure(settings)
    popin.show_form("c411")
    popin.form.api_key_edit.setText(NEW_KEY)
    assert popin.form.save() is True
    assert stored_key(settings) == NEW_KEY


@pytest.mark.parametrize(
    "url, expected",
    [
        ("ftp://exemple.org/api", "https://"),
        ("http://exemple.org/api", "http://"),
        ("https://user:pw@exemple.org/api", "identifiants"),
        ("https://exemple .org/api", "invalide"),
    ],
)
def test_invalid_url_blocks_save(popin, settings, url, expected):
    configure(settings)
    popin.show_form("c411")
    form = popin.form
    saved = []
    form.saved.connect(lambda: saved.append(True))
    form.torznab_url_edit.setText(url)
    form.api_key_edit.setText(NEW_KEY)
    assert form.save() is False
    assert saved == []
    assert popin.in_form()
    assert expected in message_text(form)
    assert NEW_KEY not in message_text(form)
    # Rien n'a été modifié.
    assert settings.get_builtin_override("c411")["base_url"] == URL
    assert stored_key(settings) == KEY


def test_invalid_key_blocks_save(popin, settings):
    popin.show_form("c411")
    form = popin.form
    form.torznab_url_edit.setText(URL)
    form.api_key_edit.setText("cle avec espace")
    assert form.save() is False
    assert "Clé d'API invalide" in message_text(form)
    assert "cle avec espace" not in message_text(form)
    assert stored_key(settings) is None


def test_reset_clears_url_and_key(popin, settings):
    configure(settings)
    popin.show_form("c411")
    form = popin.form
    form.reset_btn.click()
    assert settings.get_builtin_override("c411") == {}
    assert form.torznab_url_edit.text() == ""
    assert row_of(settings)["configured"] is False
    assert "laisser vide" not in form.api_key_edit.placeholderText()
    raw = json.loads(open(settings.path, encoding="utf-8").read())
    assert KEY not in json.dumps(raw)


# --- Test de connexion -----------------------------------------------------------


def run_test(popin):
    form = popin.form
    form.test_btn.click()
    worker = form._torznab_worker
    assert worker is not None
    assert wait_for(lambda: form._torznab_worker is None)
    return form


def test_test_success_lists_categories(popin, monkeypatch):
    calls = []
    cats = [{"id": str(i), "name": f"Cat{i}"} for i in range(8)]
    monkeypatch.setattr(
        TorznabProvider,
        "test_connection",
        fake_connection({"ok": True, "error": None, "categories": cats}, calls),
    )
    popin.show_form("c411")
    form = popin.form
    form.torznab_url_edit.setText(URL)
    form.api_key_edit.setText(KEY)
    form = run_test(popin)
    assert calls == [(URL, KEY)]
    text = message_text(form)
    assert "Connexion réussie" in text
    assert "8 catégorie" in text
    assert "Cat0" in text and "Cat4" in text and "Cat7" not in text
    assert KEY not in text
    assert form.test_btn.isEnabled()
    assert form.api_key_edit.isEnabled()
    assert form.torznab_url_edit.isEnabled()


def test_test_falls_back_to_stored_key(popin, settings, monkeypatch):
    configure(settings)
    calls = []
    monkeypatch.setattr(
        TorznabProvider,
        "test_connection",
        fake_connection({"ok": True, "error": None, "categories": []}, calls),
    )
    popin.show_form("c411")
    form = run_test(popin)
    assert calls == [(URL, KEY)]
    assert "aucune catégorie" in message_text(form)
    assert KEY not in message_text(form)


def test_test_error_is_sanitized(popin, monkeypatch):
    leaked = f"ConnectionError {URL}?t=caps&apikey={KEY} {KEY}"
    monkeypatch.setattr(
        TorznabProvider,
        "test_connection",
        fake_connection({"ok": False, "error": leaked, "categories": []}),
    )
    popin.show_form("c411")
    popin.form.torznab_url_edit.setText(URL)
    popin.form.api_key_edit.setText(KEY)
    form = run_test(popin)
    text = message_text(form)
    assert "Échec du test" in text
    assert "ConnectionError" in text
    assert KEY not in text
    assert "apikey=***" in text


def test_test_exception_never_leaks_or_crashes(popin, monkeypatch):
    def boom(self, base_url=None, api_key=None):
        raise RuntimeError(f"boom {api_key}")

    monkeypatch.setattr(TorznabProvider, "test_connection", boom)
    popin.show_form("c411")
    popin.form.torznab_url_edit.setText(URL)
    popin.form.api_key_edit.setText(KEY)
    form = run_test(popin)
    assert "RuntimeError" in message_text(form)
    assert KEY not in message_text(form)


def test_test_requires_url_and_key(popin, monkeypatch):
    calls = []
    monkeypatch.setattr(
        TorznabProvider, "test_connection", fake_connection({}, calls)
    )
    popin.show_form("c411")
    form = popin.form
    form.test_btn.click()
    assert form._torznab_worker is None
    assert "URL Torznab" in message_text(form)
    form.torznab_url_edit.setText(URL)
    form.test_btn.click()
    assert form._torznab_worker is None
    assert "clé API" in message_text(form)
    form.torznab_url_edit.setText("http://exemple.org/api")
    form.api_key_edit.setText(KEY)
    form.test_btn.click()
    assert form._torznab_worker is None
    assert "http://" in message_text(form)
    assert calls == []


def test_controls_disabled_while_testing(popin, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(
        TorznabProvider,
        "test_connection",
        fake_connection({"ok": True, "error": None, "categories": []}, gate=gate),
    )
    popin.show_form("c411")
    form = popin.form
    form.torznab_url_edit.setText(URL)
    form.api_key_edit.setText(KEY)
    form.test_btn.click()
    try:
        assert not form.test_btn.isEnabled()
        assert not form.api_key_edit.isEnabled()
        assert not form.torznab_url_edit.isEnabled()
        assert "en cours" in message_text(form)
        form._start_test()  # second lancement ignoré
    finally:
        gate.set()
    assert wait_for(lambda: form._torznab_worker is None)
    assert form.test_btn.isEnabled()


def test_close_during_test_is_safe(qapp, settings, tmp_path, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(
        TorznabProvider,
        "test_connection",
        fake_connection({"ok": True, "error": None, "categories": []}, gate=gate),
    )
    loader = sd.FaviconLoader(cache_dir=tmp_path / "fav", network=False)
    dialog = sd.SourcesDialog(settings, favicons=loader)
    dialog.show_form("c411")
    form = dialog.form
    form.torznab_url_edit.setText(URL)
    form.api_key_edit.setText(KEY)
    form.test_btn.click()
    worker = form._torznab_worker
    assert worker is not None and worker.isRunning()

    dialog.close()
    dialog.deleteLater()
    assert form._torznab_worker is None
    assert worker in sd._orphans
    gate.set()
    assert wait_for(lambda: worker not in sd._orphans)
    for _ in range(5):
        QApplication.processEvents()


def test_cancel_during_test_detaches_worker(popin, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(
        TorznabProvider,
        "test_connection",
        fake_connection({"ok": True, "error": None, "categories": []}, gate=gate),
    )
    popin.show_form("c411")
    form = popin.form
    form.torznab_url_edit.setText(URL)
    form.api_key_edit.setText(KEY)
    form.test_btn.click()
    worker = form._torznab_worker
    form.cancel_btn.click()
    assert form._torznab_worker is None
    assert form.test_btn.isEnabled()
    assert popin.stack.currentWidget() is popin.list_page
    gate.set()
    assert wait_for(lambda: worker not in sd._orphans)
    assert message_text(form) == "" or "Connexion" not in message_text(form)
