# -*- coding: utf-8 -*-
"""
Tests that saving ``general.trusted_proxy`` from the settings form refuses an entry that is neither an IP address, a
CIDR network nor ``*``, and that nothing is written in that case.
"""
import pytest

from api.system import settings as settings_api


@pytest.fixture
def recorded(monkeypatch):
    """Record whether settings were written, with the side effects of the endpoint stubbed out."""
    calls = {'save_settings': 0}
    monkeypatch.setattr(settings_api, 'event_stream', lambda *args, **kwargs: None)
    monkeypatch.setattr(settings_api, 'list_missing_subtitles', lambda *args, **kwargs: None)
    monkeypatch.setattr(settings_api, 'list_missing_subtitles_movies', lambda *args, **kwargs: None)

    def record_save(*args, **kwargs):
        calls['save_settings'] += 1
    monkeypatch.setattr(settings_api, 'save_settings', record_save)
    return calls


def _post(client, api_key, **form):
    return client.post('/api/system/settings', data=form, headers={'X-API-KEY': api_key, 'Host': 'localhost:6767'})


def test_invalid_entry_is_refused_before_any_write(recorded, api_client, api_key):
    response = _post(api_client, api_key, **{'settings-general-trusted_proxy': ['172.17.0.0/16', 'caddy.internal']})

    assert response.status_code == 400
    assert 'caddy.internal' in response.get_data(as_text=True)
    assert recorded['save_settings'] == 0


@pytest.mark.parametrize('value', [
    [''],
    ['*'],
    ['172.17.0.1'],
    ['172.17.0.0/16', '192.168.1.0/24'],
    ['2001:db8::/32'],
])
def test_valid_entries_are_saved(recorded, api_client, api_key, value):
    response = _post(api_client, api_key, **{'settings-general-trusted_proxy': value})

    assert response.status_code == 204
    assert recorded['save_settings'] == 1
