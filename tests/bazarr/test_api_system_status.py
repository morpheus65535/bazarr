# -*- coding: utf-8 -*-
from types import SimpleNamespace

import pytest


@pytest.fixture
def status_api(monkeypatch):
    import api.system.status as status_api

    monkeypatch.setenv("BAZARR_DB_ENGINE_VERSION", "Sqlite 3")
    monkeypatch.setenv("BAZARR_DB_MIGRATION_VERSION", "test")
    monkeypatch.setattr(status_api.get_sonarr_info, "version", lambda: "4.0.0")
    monkeypatch.setattr(status_api.get_radarr_info, "version", lambda: "5.0.0")
    monkeypatch.setattr(status_api.get_sportarr_info, "version", lambda: "4.1.12.1122")
    return status_api


def test_status_reports_the_sportarr_version(api_client, api_key, status_api, monkeypatch):
    monkeypatch.setattr(status_api.settings.general, "use_sportarr", True)

    response = api_client.get("/api/system/status", headers={"X-API-KEY": api_key})

    assert response.status_code == 200
    data = response.json["data"]
    assert data["sonarr_version"] == "4.0.0"
    assert data["radarr_version"] == "5.0.0"
    assert data["sportarr_version"] == "4.1.12.1122"


def test_status_sends_no_sportarr_version_when_sportarr_is_off(api_client, api_key, status_api, monkeypatch):
    # A version cached while Sportarr was on must not keep the row visible.
    monkeypatch.setattr(status_api.settings.general, "use_sportarr", False)

    response = api_client.get("/api/system/status", headers={"X-API-KEY": api_key})

    assert response.status_code == 200
    assert response.json["data"]["sportarr_version"] == ""


@pytest.mark.parametrize("enabled", [False, True], ids=["unset", "set"])
def test_status_reports_oidc_insecure_transport(api_client, api_key, status_api, monkeypatch, enabled):
    if enabled:
        monkeypatch.setenv("OAUTHLIB_INSECURE_TRANSPORT", "1")
    else:
        monkeypatch.delenv("OAUTHLIB_INSECURE_TRANSPORT", raising=False)

    response = api_client.get("/api/system/status", headers={"X-API-KEY": api_key})

    assert response.status_code == 200
    assert response.json["data"]["oidc_insecure_transport"] is enabled


@pytest.mark.parametrize('health, expected', [
    ({'status': 'healthy', 'version': '4.1.12', 'build': '4.1.12.1122'}, '4.1.12.1122'),
    ({'status': 'healthy', 'version': '4.1.12'}, '4.1.12'),
], ids=['build', 'version-only'])
def test_sportarr_version_is_the_full_build_number_when_sportarr_sends_it(monkeypatch, health, expected):
    from sportarr import info

    monkeypatch.setattr(info.settings.general, 'use_sportarr', True)
    monkeypatch.setattr(info, 'url_sportarr', lambda: 'http://sportarr:1867')
    monkeypatch.setattr(info.requests, 'get', lambda *args, **kwargs: SimpleNamespace(json=lambda: health))
    info.region.delete('sportarr_version')
    try:
        assert info.get_sportarr_info.version() == expected
    finally:
        info.region.delete('sportarr_version')
