"""Isolation commune des tests."""

import pytest


@pytest.fixture(autouse=True)
def no_real_work_purge(monkeypatch):
    """MainWindow purge data/downloads/work au démarrage : jamais en test."""
    monkeypatch.setattr(
        "app.ui.main_window.purge_stale_work", lambda *args, **kwargs: []
    )


@pytest.fixture(autouse=True)
def no_torznab_throttle(monkeypatch):
    """Pas d'espacement C411 (3,5 s) entre les requêtes factices des tests."""
    from app.core.providers.torznab import TorznabProvider

    monkeypatch.setattr(TorznabProvider, "MIN_INTERVAL", 0.0)


@pytest.fixture(autouse=True)
def no_real_aria2_or_notification(monkeypatch):
    """Ni sonde aria2c au démarrage, ni brew, ni osascript pendant les tests.

    La vérification de démarrage n'est pas planifiée ; un test qui la veut
    appelle `window._startup_aria2_check()` après avoir remplacé
    `main_window.find_aria2c`. Les notifications système sont enregistrées
    dans la liste fournie par la fixture (requise par son nom).
    """
    from app.core import aria2_client

    aria2_client.invalidate_aria2_cache()
    monkeypatch.setattr(
        "app.ui.main_window.MainWindow._schedule_aria2_check",
        lambda self: None,
    )
    sent = []
    monkeypatch.setattr(
        "app.ui.main_window.notify_async",
        lambda title, message, **kwargs: sent.append((title, message)),
    )
    yield sent
    aria2_client.invalidate_aria2_cache()


@pytest.fixture
def notifications(no_real_aria2_or_notification):
    """Notifications système demandées pendant le test : (titre, message)."""
    return no_real_aria2_or_notification
