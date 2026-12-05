# -*- coding: utf-8 -*-
import os

import pytest

FLARESOLVERR_ENV = ('SZ_FLARESOLVERR_URL', 'SZ_FLARESOLVERR_TIMEOUT', 'SZ_FLARESOLVERR_PROVIDERS',
                    'SZ_FLARESOLVERR_MAX_SESSIONS')


@pytest.fixture
def flaresolverr_settings():
    """Yield the real settings object and restore the FlareSolverr values after each test."""
    from app.config import settings
    original = {key: settings.get(f'flaresolverr.{key}')
                for key in ('url', 'timeout', 'protected_providers', 'max_sessions')}
    yield settings
    for key, value in original.items():
        settings.set(f'flaresolverr.{key}', value)


def test_environment_is_exported_when_url_and_providers_are_set(monkeypatch, flaresolverr_settings):
    from app.config import configure_flaresolverr_func
    # monkeypatch restores the environment after the test, so exported values do not leak
    for name in FLARESOLVERR_ENV:
        monkeypatch.setenv(name, '')
    flaresolverr_settings.set('flaresolverr.url', 'http://10.0.0.4:8191')
    flaresolverr_settings.set('flaresolverr.timeout', 45.0)
    flaresolverr_settings.set('flaresolverr.protected_providers', ['yavkanet', 'subdl'])
    flaresolverr_settings.set('flaresolverr.max_sessions', 3)

    configure_flaresolverr_func()

    assert os.environ['SZ_FLARESOLVERR_URL'] == 'http://10.0.0.4:8191'
    assert os.environ['SZ_FLARESOLVERR_TIMEOUT'] == '45'
    assert os.environ['SZ_FLARESOLVERR_PROVIDERS'] == 'yavkanet,subdl'
    assert os.environ['SZ_FLARESOLVERR_MAX_SESSIONS'] == '3'


def test_environment_is_cleared_without_providers(monkeypatch, flaresolverr_settings):
    from app.config import configure_flaresolverr_func
    flaresolverr_settings.set('flaresolverr.url', 'http://10.0.0.4:8191')
    flaresolverr_settings.set('flaresolverr.protected_providers', [])
    for name in FLARESOLVERR_ENV:
        monkeypatch.setenv(name, 'stale')

    configure_flaresolverr_func()

    assert all(name not in os.environ for name in FLARESOLVERR_ENV)


def test_environment_is_cleared_without_url(monkeypatch, flaresolverr_settings):
    from app.config import configure_flaresolverr_func
    flaresolverr_settings.set('flaresolverr.url', '  ')
    flaresolverr_settings.set('flaresolverr.protected_providers', ['yavkanet'])
    for name in FLARESOLVERR_ENV:
        monkeypatch.setenv(name, 'stale')

    configure_flaresolverr_func()

    assert all(name not in os.environ for name in FLARESOLVERR_ENV)
