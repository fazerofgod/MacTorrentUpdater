"""Tests des indicateurs d'accessibilité, sans réseau."""

import pytest

from app.ui.source_status import classify_response


@pytest.mark.parametrize("status", [200, 204, 206])
def test_successful_http_response_is_green(status):
    state, reason = classify_response(status, True)

    assert state == "available"
    assert str(status) in reason


@pytest.mark.parametrize("status", [403, 404, 429, 500, 503])
def test_unsuccessful_http_response_is_red(status):
    state, reason = classify_response(status, False)

    assert state == "unavailable"
    assert str(status) in reason


def test_connection_failure_is_red():
    state, reason = classify_response(None, False)

    assert state == "unavailable"
    assert "Connexion" in reason


def test_timeout_takes_priority_over_received_status():
    state, reason = classify_response(200, True, timed_out=True)

    assert state == "unavailable"
    assert "Délai" in reason


def test_network_failure_does_not_become_green_from_status_alone():
    state, reason = classify_response(200, False)

    assert state == "unavailable"
