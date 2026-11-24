"""Dialogue de source : aide {query}, analyse et modification (offscreen)."""

import pytest
from PySide6.QtWidgets import QApplication

from app.core.settings_manager import SettingsManager
from app.core.sources import describe_sources
from app.ui.sources_dialog import SourceForm

STRUCTURE = {
    "item_xpath": "//li",
    "name_xpath": ".//b",
    "version_xpath": ".//i",
    "link_xpath": "",
    "count": 3,
    "matched": 2,
    "samples": [
        {"name": "Foo", "version": "1.0", "url": "https://a.com/1", "match": True},
        {"name": "Bar", "version": "2.0", "url": "https://a.com/2", "match": False},
    ],
    "best": {"version": "1.0", "url": "https://a.com/1"},
}


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def dialog(qapp, tmp_path):
    return SourceForm(SettingsManager(str(tmp_path / "s.json")))


def test_pasted_url_gets_query(dialog):
    dialog.url_edit.insert("https://cmacked.com/?s=")
    assert dialog.url_edit.text() == "https://cmacked.com/?s={query}"
    assert "{query}" in dialog.url_help.text() or "Aperçu" in dialog.url_help.text()


def test_typing_does_not_add_query(dialog):
    for char in "https://a.com/?s=":
        dialog.url_edit.insert(char)
    assert dialog.url_edit.text() == "https://a.com/?s="
    dialog.url_edit.editingFinished.emit()
    assert dialog.url_edit.text() == "https://a.com/?s={query}"


def test_sample_name_proposes_replacement(dialog):
    dialog.test_app_edit.setText("CleanMyMac")
    dialog.url_edit.setText("https://a.com/?s=CleanMyMac")
    assert not dialog.replace_btn.isHidden()
    assert "CleanMyMac" in dialog.replace_btn.text()
    dialog.replace_btn.click()
    assert dialog.url_edit.text() == "https://a.com/?s={query}"
    assert dialog.replace_btn.isHidden()
    assert "?s=CleanMyMac" in dialog.url_help.text()


def test_insert_at_position_and_no_duplicate(dialog):
    dialog.url_edit.setText("https://a.com/search/")
    dialog.url_edit.insert_query_at(len("https://a.com/search/"))
    assert dialog.url_edit.text() == "https://a.com/search/{query}"
    dialog.url_edit.insert_query_at(0)
    assert dialog.url_edit.text().count("{query}") == 1
    assert "Ajoute" not in dialog.url_help.text()


def test_missing_query_hint(dialog):
    dialog.url_edit.setText("https://a.com/search/")
    assert "Ajoute {query}" in dialog.url_help.text()


def test_analysis_result_fills_advanced_fields(dialog):
    dialog._analysis_done({"blocked": None, "structures": [STRUCTURE]})
    assert dialog.structure_list.count() == 1
    assert "2 correspondent" in dialog.structure_list.item(0).text()
    dialog.structure_list.setCurrentRow(0)
    assert dialog.item_edit.text() == "//li"
    assert dialog.version_edit.text() == ".//i"
    assert dialog.samples_table.rowCount() == 2
    assert dialog.samples_table.item(1, 3).text() == "✗"


def test_analysis_blocked_and_empty(dialog):
    dialog._analysis_done({"blocked": "Ce site bloque", "structures": []})
    assert "n'est pas pris en charge" in dialog.analysis_message.text()
    assert not dialog.structure_list.isVisible()
    dialog._analysis_done({"blocked": None, "structures": []})
    assert "Aucune structure" in dialog.analysis_message.text()


def test_first_structure_is_chosen_on_add(dialog):
    dialog.name_edit.setText("Mon Site")
    dialog.url_edit.setText("https://a.com/?s={query}")
    dialog._analysis_done({"blocked": None, "structures": [STRUCTURE]})
    assert dialog.save()
    saved = dialog.settings.get_sources_config()["custom_sources"][0]
    assert saved["item_xpath"] == "//li" and saved["version_xpath"] == ".//i"


def test_no_auto_choice_without_match(dialog):
    dialog._analysis_done(
        {"blocked": None, "structures": [{**STRUCTURE, "matched": 0}]}
    )
    dialog._ensure_structure()
    assert dialog.item_edit.text() == ""


def test_edit_form_prefilled_and_saved(qapp, tmp_path):
    settings = SettingsManager(str(tmp_path / "s.json"))
    url = "https://a.com/?s={query}"
    settings.add_custom_source({"label": "Un", "search_url": url})
    row = next(
        r for r in describe_sources(settings.get_sources_config())
        if r["name"] == "un"
    )

    form = SourceForm(settings)
    form.load(row)
    assert form.name_edit.text() == "Un"
    saved = []
    form.saved.connect(lambda: saved.append(True))
    form.name_edit.setText("Un renommé")
    form.item_edit.setText("//li")
    assert form.save()
    assert saved == [True]
    stored = settings.get_sources_config()["custom_sources"]
    assert [(s["name"], s["label"]) for s in stored] == [("un", "Un renommé")]
    assert stored[0]["item_xpath"] == "//li"


def test_analysis_worker_detached_cleanly(dialog, monkeypatch, recwarn):
    from app.ui import sources_dialog

    monkeypatch.setattr(
        sources_dialog, "analyze_source",
        lambda config, app: {"blocked": None, "structures": []},
    )
    dialog.name_edit.setText("Mon Site")
    dialog.url_edit.setText("https://a.com/?s={query}")
    dialog._start_analysis()
    assert dialog._analysis_worker is not None
    dialog._stop_worker()
    dialog._stop_worker()
    dialog.close()
    assert not [w for w in recwarn if "disconnect" in str(w.message)]
