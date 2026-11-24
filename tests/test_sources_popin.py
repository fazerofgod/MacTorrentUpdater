"""Popin « Gérer les sources » : liste de blocs, formulaire, enregistrement."""

import pytest
from PySide6.QtCore import QObject
from PySide6.QtWidgets import (
    QApplication,
    QDialogButtonBox,
    QMessageBox,
    QPushButton,
)

from app.core.settings_manager import SettingsManager
from app.core.sources import builtin_names, describe_sources
from app.ui import sources_dialog as sd

URL = "https://exemple.com/?s={query}"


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


def drain(worker):
    worker.wait(5000)
    for _ in range(5):
        QApplication.processEvents()


def test_list_page_has_one_block_per_source_and_add_block(popin, settings):
    settings.add_custom_source({"label": "Mon Site", "search_url": URL})
    popin._rebuild()
    expected = len(builtin_names()) + 1
    assert len(popin.cards) == expected
    assert popin.stack.currentWidget() is popin.list_page
    assert popin.form.isHidden()
    assert not popin.add_block.isHidden()
    assert popin.add_block.isEnabled()
    # Sans source cachée, pas de lien de restauration.
    assert popin.restore_link.isHidden()


def test_no_button_box_and_no_close_button(popin):
    assert popin.findChildren(QDialogButtonBox) == []
    texts = {b.text() for b in popin.findChildren(QPushButton)}
    assert "Fermer" not in texts


def test_card_actions_and_kind_badge(popin, settings):
    settings.add_custom_source({"label": "Mon Site", "search_url": URL})
    popin._rebuild()
    custom = popin.cards["mon-site"]
    builtin = popin.cards[builtin_names()[0]]
    assert custom.kind_label.text() == "Personnalisé"
    assert builtin.kind_label.text() == "Intégré"
    for card in (custom, builtin):
        assert card.toggle_btn.text() == "Désactiver"
        assert card.edit_btn.text() == "Éditer"
        assert card.delete_btn.text() == "Supprimer"


def test_add_block_opens_form_in_same_dialog_and_back(popin):
    popin.add_block.click()
    assert popin.stack.currentWidget() is popin.form
    assert popin.list_page.isHidden()
    assert popin.form.title_label.text() == "Ajouter une source"
    popin.form.back_btn.click()
    assert popin.stack.currentWidget() is popin.list_page
    assert popin.form.isHidden()


def test_escape_from_form_returns_to_list(popin):
    popin.show_form(None)
    popin.reject()
    assert popin.stack.currentWidget() is popin.list_page


def test_disabled_source_is_dimmed_and_can_be_reenabled(popin, settings):
    name = builtin_names()[0]
    changed = []
    popin.sources_changed.connect(lambda: changed.append(True))
    popin.cards[name].toggle_btn.click()
    card = popin.cards[name]
    assert card.property("dim") is True
    assert card.toggle_btn.text() == "Activer"
    assert name in settings.get_sources_config()["disabled_sources"]
    card.toggle_btn.click()
    assert popin.cards[name].property("dim") is False
    assert changed == [True, True]


def test_edit_homebrew_only_name_is_editable(popin, settings):
    popin.cards["homebrew"].edit_btn.click()
    form = popin.form
    assert popin.stack.currentWidget() is form
    assert not form.name_edit.isHidden()
    assert form.url_box.isHidden()
    assert form.test_box.isHidden()
    assert form.advanced_btn.isHidden()
    assert form.test_btn.isHidden()
    assert not form.locked_note.isHidden()
    assert not form.reset_btn.isHidden()

    form.name_edit.setText("Brew perso")
    assert form.save()
    assert popin.stack.currentWidget() is popin.list_page
    rows = {r["name"]: r for r in describe_sources(settings.get_sources_config())}
    assert rows["homebrew"]["label"] == "Brew perso"
    assert popin.cards["homebrew"].name_label.text() == "Brew perso"


def test_reset_builtin_defaults(popin, settings):
    settings.update_builtin_source("homebrew", {"label": "Brew perso"})
    popin.show_form("homebrew")
    assert popin.form.name_edit.text() == "Brew perso"
    popin.form.reset_btn.click()
    assert popin.form.name_edit.text() == "Homebrew"
    assert settings.get_builtin_override("homebrew") == {}


def test_edit_html_builtin_exposes_all_fields(popin):
    popin.show_form("torrentmac")
    form = popin.form
    assert not form.url_box.isHidden()
    assert not form.test_box.isHidden()
    assert not form.advanced_btn.isHidden()
    assert not form.test_btn.isHidden()
    assert form.url_edit.text()


def test_delete_builtin_hides_it_and_restore_link_brings_it_back(
    popin, settings, monkeypatch
):
    monkeypatch.setattr(
        QMessageBox, "question",
        staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes),
    )
    name = builtin_names()[0]
    popin.cards[name].delete_btn.click()
    assert name not in popin.cards
    assert name in settings.get_sources_config()["hidden_builtin_sources"]
    assert not popin.restore_link.isHidden()

    popin.restore_link.click()
    assert name in popin.cards
    assert popin.restore_link.isHidden()


def test_delete_cancelled_keeps_source(popin, settings, monkeypatch):
    monkeypatch.setattr(
        QMessageBox, "question",
        staticmethod(lambda *a, **k: QMessageBox.StandardButton.No),
    )
    name = builtin_names()[0]
    popin.cards[name].delete_btn.click()
    assert name in popin.cards


def test_delete_custom_removes_it(popin, settings, monkeypatch):
    monkeypatch.setattr(
        QMessageBox, "question",
        staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes),
    )
    settings.add_custom_source({"label": "Mon Site", "search_url": URL})
    popin._rebuild()
    popin.cards["mon-site"].delete_btn.click()
    assert "mon-site" not in popin.cards
    assert settings.get_sources_config()["custom_sources"] == []


def test_default_test_app_is_adobe_and_persisted(popin, settings):
    form = popin.form
    assert form.test_app_edit.text() == "adobe"
    form.test_app_edit.setText("VLC")
    form._persist_test_app()
    assert settings.get_ui_option("test_app_name") == "VLC"
    other = sd.SourceForm(settings)
    assert other.test_app_edit.text() == "VLC"


def test_advanced_button_toggles_xpath_fields(popin):
    form = popin.form
    assert form.advanced_box.isHidden()
    form.advanced_btn.click()
    assert not form.advanced_box.isHidden()
    form.advanced_btn.click()
    assert form.advanced_box.isHidden()
    assert form.advanced_btn.isCheckable()
    assert form.test_app_edit.parentWidget() is form.analyze_btn.parentWidget()
    assert form.advanced_btn.parentWidget() is form.analyze_btn.parentWidget()


def test_invalid_xpath_shows_inline_message_and_blocks_save(popin, settings):
    form = popin.form
    form.name_edit.setText("Mon Site")
    form.url_edit.setText(URL)
    form.item_edit.setText("//li")
    form.name_xpath_edit.setText("//span")  # doit être relatif
    assert not form.xpath_errors["name_xpath"].isHidden()
    assert "relatif" in form.xpath_errors["name_xpath"].text()
    assert form.xpath_errors["item_xpath"].isHidden()

    assert form.save() is False
    assert settings.get_sources_config()["custom_sources"] == []
    assert "XPath" in form.message.text()

    form.name_xpath_edit.setText(".//span")
    assert form.xpath_errors["name_xpath"].isHidden()
    assert form.save() is True


def test_save_new_custom_returns_to_list_and_signals(popin, settings):
    changed = []
    popin.sources_changed.connect(lambda: changed.append(True))
    popin.show_form(None)
    popin.form.name_edit.setText("Mon Site")
    popin.form.url_edit.setText(URL)
    popin.form.save_btn.click()
    assert popin.stack.currentWidget() is popin.list_page
    assert "mon-site" in popin.cards
    assert changed == [True]
    saved = settings.get_sources_config()["custom_sources"]
    assert [s["label"] for s in saved] == ["Mon Site"]


def test_save_error_is_displayed_inline(popin):
    popin.show_form(None)
    popin.form.name_edit.setText("")
    popin.form.url_edit.setText(URL)
    assert popin.form.save() is False
    assert "obligatoire" in popin.form.message.text()
    assert popin.stack.currentWidget() is popin.form


def test_test_button_displays_message_and_link(popin, monkeypatch):
    seen = {}

    def fake(config, app_name):
        seen["app"] = app_name
        return {
            "status": "found",
            "message": "1er résultat : Adobe 1.0 → https://a.com/x?y=1&z=2",
            "first_result": {
                "name": "Adobe", "version": "1.0",
                "url": "https://a.com/x?y=1&z=2", "match": True,
            },
            "result": {},
        }

    monkeypatch.setattr(sd, "test_source", fake)
    form = popin.form
    form.name_edit.setText("Mon Site")
    form.url_edit.setText(URL)
    opened = []
    form.open_url = opened.append
    form._start_test()
    assert form._worker is not None
    drain(form._worker)
    assert seen["app"] == "adobe"
    assert "1er résultat" in form.message.text()
    assert "<a href" in form.message.text()
    form._open_link("https://a.com/x?y=1&z=2")
    assert opened == ["https://a.com/x?y=1&z=2"]
    assert form.test_btn.isEnabled()


@pytest.mark.parametrize("status", ["not_found", "blocked", "error"])
def test_test_result_statuses_never_crash(popin, monkeypatch, status):
    monkeypatch.setattr(
        sd, "test_source",
        lambda c, a: {
            "status": status, "message": f"Message {status}",
            "first_result": None, "result": None,
        },
    )
    form = popin.form
    form.name_edit.setText("Mon Site")
    form.url_edit.setText(URL)
    form._start_test()
    drain(form._worker)
    assert f"Message {status}" in form.message.text()


def test_test_worker_exception_is_reported(popin, monkeypatch):
    def boom(config, app):
        raise RuntimeError("x")

    monkeypatch.setattr(sd, "test_source", boom)
    form = popin.form
    form.name_edit.setText("Mon Site")
    form.url_edit.setText(URL)
    form._start_test()
    drain(form._worker)
    assert "Erreur inattendue" in form.message.text()


def test_analyze_fills_advanced_fields_and_opens_section(popin, monkeypatch):
    structure = {
        "item_xpath": "//li", "name_xpath": ".//b", "version_xpath": ".//i",
        "link_xpath": "", "count": 2, "matched": 1,
        "samples": [
            {"name": "Foo", "version": "1.0", "url": "https://a.com", "match": True}
        ],
        "best": {"version": "1.0", "url": "https://a.com"},
        "first_result": None,
    }
    monkeypatch.setattr(
        sd, "analyze_source",
        lambda c, a: {"blocked": None, "structures": [structure]},
    )
    form = popin.form
    form.name_edit.setText("Mon Site")
    form.url_edit.setText(URL)
    assert form.advanced_box.isHidden()
    form._start_analysis()
    drain(form._analysis_worker)
    assert form.structure_list.count() == 1
    form.structure_list.setCurrentRow(0)
    assert form.item_edit.text() == "//li"
    assert not form.advanced_box.isHidden()


def test_close_dialog_while_worker_running_is_clean(popin, monkeypatch, recwarn):
    import time

    monkeypatch.setattr(
        sd, "test_source",
        lambda c, a: (time.sleep(0.2), {"status": "error", "message": "x"})[1],
    )
    form = popin.form
    form.name_edit.setText("Mon Site")
    form.url_edit.setText(URL)
    form._start_test()
    popin.close()
    popin.close()
    assert not [w for w in recwarn if "disconnect" in str(w.message)]
    for worker in list(sd._orphans):
        worker.wait(3000)


def test_favicon_loader_cache_and_host_validation(qapp, tmp_path):
    from PySide6.QtGui import QImage

    loader = sd.FaviconLoader(cache_dir=tmp_path, network=False)
    assert loader.pixmap("") is None
    assert loader.pixmap("../etc") is None
    assert loader.pixmap("exemple.com") is None
    image = QImage(16, 16, QImage.Format_ARGB32)
    image.fill(0xFF336699)
    assert image.save(str(tmp_path / "exemple.com.png"))
    assert loader.pixmap("exemple.com") is not None
    assert loader.pixmap("EXEMPLE.com") is not None


def test_favicon_loader_rejects_oversized_and_invalid_data(qapp, tmp_path):
    loader = sd.FaviconLoader(cache_dir=tmp_path, network=False)

    class FakeReply(QObject):
        def __init__(self, data):
            super().__init__()
            self._data = data

        def error(self):
            from PySide6.QtNetwork import QNetworkReply
            return QNetworkReply.NetworkError.NoError

        def read(self, limit):
            return self._data[:limit]

        def deleteLater(self):
            pass

    loader._finished("a.com", FakeReply(b"x" * (sd.FAVICON_LIMIT + 10)))
    loader._finished("b.com", FakeReply(b"pas une image"))
    assert loader._failed == {"a.com", "b.com"}
    assert not list(tmp_path.iterdir())
