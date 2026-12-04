# -*- coding: utf-8 -*-
"""
Tests that saving ``general.allowed_hosts`` from the settings form refuses a list that would lock out the browser
saving it, and that nothing is written in that case.
"""
import pytest
from sqlalchemy import select

from api.system import settings as settings_api
from app.database import TableSettingsLanguages


@pytest.fixture
def recorded(memory_session, monkeypatch):
    """Route the endpoint to an in-memory database and record whether settings were written."""
    calls = {'save_settings': 0}
    monkeypatch.setattr(settings_api, 'database', memory_session)
    monkeypatch.setattr(settings_api, 'event_stream', lambda *args, **kwargs: None)
    monkeypatch.setattr(settings_api, 'list_missing_subtitles', lambda *args, **kwargs: None)
    monkeypatch.setattr(settings_api, 'list_missing_subtitles_movies', lambda *args, **kwargs: None)

    def record_save(*args, **kwargs):
        calls['save_settings'] += 1
    monkeypatch.setattr(settings_api, 'save_settings', record_save)
    return memory_session, calls


def _post(client, api_key, host, **form):
    return client.post('/api/system/settings', data=form, headers={'X-API-KEY': api_key, 'Host': host})


def test_list_excluding_saving_host_is_refused_before_any_write(recorded, api_client, api_key):
    session, calls = recorded
    response = _post(api_client, api_key, 'localhost:6767', **{
        'settings-general-allowed_hosts': ['bazarr.lan'],
        'settings-general-ip': '*',
        'languages-enabled': ['en'],
    })
    assert response.status_code == 400
    assert calls['save_settings'] == 0
    assert session.execute(select(TableSettingsLanguages)).all() == []


def test_list_including_saving_host_is_saved(recorded, api_client, api_key):
    _, calls = recorded
    response = _post(api_client, api_key, 'localhost:6767', **{
        'settings-general-allowed_hosts': ['localhost', 'bazarr.lan'],
        'settings-general-ip': '*',
    })
    assert response.status_code == 204
    assert calls['save_settings'] == 1


def test_empty_list_is_saved(recorded, api_client, api_key):
    _, calls = recorded
    response = _post(api_client, api_key, 'localhost:6767', **{'settings-general-allowed_hosts': ['']})
    assert response.status_code == 204
    assert calls['save_settings'] == 1
