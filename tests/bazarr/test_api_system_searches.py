# -*- coding: utf-8 -*-
import pytest


@pytest.fixture
def league_row():
    from app.database import TableSportsLeagues, database, delete, insert

    database.execute(insert(TableSportsLeagues).values(
        sportarrLeagueId=9201, title="Ultimate Fighting Championship", sortTitle="ultimate fighting championship",
        sport="Fighting", path="/sports/9201", poster="https://sportarr.example/ufc.jpg", monitored="True",
        tags="[]"))
    try:
        yield
    finally:
        database.execute(delete(TableSportsLeagues).where(TableSportsLeagues.sportarrLeagueId == 9201))


@pytest.fixture
def only_sportarr(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings.general, 'use_sonarr', False)
    monkeypatch.setattr(settings.general, 'use_radarr', False)
    monkeypatch.setattr(settings.general, 'use_sportarr', True)


def test_search_finds_sports_leagues(api_client, api_key, league_row, only_sportarr):
    response = api_client.get("/api/system/searches", query_string={"query": "fighting"},
                              headers={"X-API-KEY": api_key})

    assert response.status_code == 200
    assert response.json == [{
        "title": "Ultimate Fighting Championship",
        "sport": "Fighting",
        "sportarrLeagueId": 9201,
        "poster": "https://sportarr.example/ufc.jpg",
    }]


def test_search_skips_sports_leagues_when_sportarr_is_off(api_client, api_key, league_row, only_sportarr,
                                                          monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings.general, 'use_sportarr', False)

    response = api_client.get("/api/system/searches", query_string={"query": "fighting"},
                              headers={"X-API-KEY": api_key})

    assert response.status_code == 200
    assert response.json == []


def test_search_keeps_series_results_next_to_sports_leagues(api_client, api_key, league_row, only_sportarr,
                                                            monkeypatch):
    from api.system.searches import base_url
    from app.config import settings
    from app.database import TableShows, database, delete, insert

    monkeypatch.setattr(settings.general, 'use_sonarr', True)
    database.execute(insert(TableShows).values(
        sonarrSeriesId=9201, title="Fighting Spirit", path="/tv/9201", year="2000", poster="/MediaCover/9201.jpg",
        tags="[]"))
    try:
        response = api_client.get("/api/system/searches", query_string={"query": "fighting"},
                                  headers={"X-API-KEY": api_key})
    finally:
        database.execute(delete(TableShows).where(TableShows.sonarrSeriesId == 9201))

    assert response.status_code == 200
    results = {result["title"]: result for result in response.json}
    assert results["Fighting Spirit"] == {
        "title": "Fighting Spirit",
        "year": "2000",
        "sonarrSeriesId": 9201,
        "poster": f"{base_url}/images/series/MediaCover/9201.jpg",
    }
    assert results["Ultimate Fighting Championship"]["sportarrLeagueId"] == 9201
    assert "year" not in results["Ultimate Fighting Championship"]
