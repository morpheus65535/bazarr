# -*- coding: utf-8 -*-
"""
Tests that the Socket.IO endpoint only accepts cross-origin browser handshakes when CORS is enabled.
"""
import pytest

HANDSHAKE = '/api/socket.io/?EIO=4&transport=polling'


@pytest.fixture
def make_client(monkeypatch):
    """Build the real application with ``cors.enabled`` set by the test and return its test client."""
    from app import app as app_module, config
    from app.database import database

    def build(enabled: bool):
        database.close()
        monkeypatch.setattr(config.settings.cors, 'enabled', enabled)
        return app_module.create_app().test_client()

    return build


@pytest.mark.parametrize('enabled', [False, True])
def test_same_origin_handshake_is_accepted(make_client, enabled):
    client = make_client(enabled)
    response = client.get(HANDSHAKE, headers={'Host': 'localhost', 'Origin': 'http://localhost'})
    assert response.status_code == 200


def test_foreign_origin_refused_when_cors_disabled(make_client):
    client = make_client(False)
    response = client.get(HANDSHAKE, headers={'Host': 'localhost', 'Origin': 'https://attacker.example'})
    assert response.status_code == 400


def test_foreign_origin_accepted_when_cors_enabled(make_client):
    client = make_client(True)
    response = client.get(HANDSHAKE, headers={'Host': 'localhost', 'Origin': 'https://attacker.example'})
    assert response.status_code == 200


def test_request_without_origin_accepted_when_cors_disabled(make_client):
    client = make_client(False)
    response = client.get(HANDSHAKE, headers={'Host': 'localhost'})
    assert response.status_code == 200
