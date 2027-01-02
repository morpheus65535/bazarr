"""
Subtitle workflow assignment through the series, movies and sports leagues APIs.

Requests go through the real blueprint. The database is in memory, and what a languages profile change triggers
(missing subtitles calculation and UI events) is recorded instead of run.
"""
from collections.abc import Iterator
from dataclasses import dataclass
from importlib import import_module
from typing import Any

import pytest
from flask.testing import FlaskClient
from sqlalchemy.orm import Session
from werkzeug.test import TestResponse

from subtitles.workflows import repository
from subtitles.workflows.model import DEFAULT_WORKFLOW_ID

CUSTOM_ID = 7
IDS = [1, 2]


@dataclass(frozen=True)
class Media:
    """What differs between the three endpoints."""

    module: str
    url: str
    id_field: str
    table: str
    id_column: str
    indexer: str
    item_event: str
    wanted_event: str


MEDIA = {
    'series': Media('api.series.series', '/api/series', 'seriesid', 'TableShows', 'sonarrSeriesId',
                    'list_missing_subtitles', 'series', 'episode-wanted'),
    'movies': Media('api.movies.movies', '/api/movies', 'radarrid', 'TableMovies', 'radarrId',
                    'list_missing_subtitles_movies', 'movie', 'movie-wanted'),
    'sports': Media('api.sports.leagues', '/api/sports/leagues', 'leagueid', 'TableSportsLeagues',
                    'sportarrLeagueId', 'list_missing_subtitles_sports', 'sports-league', 'sports-event-wanted'),
}


@dataclass
class Api:
    """One endpoint with two media on it, and the calls it makes."""

    media: Media
    client: FlaskClient
    session: Session
    api_key: str
    indexed: list[int]
    events: list[tuple[str, int | None]]

    def post(self, **lists: list[Any]) -> TestResponse:
        """
        Send a POST for the two media.

        :param lists: The other form fields.
        :return: The response.
        """
        return self.client.post(self.media.url, headers={'X-API-KEY': self.api_key},
                                data={self.media.id_field: IDS, **lists})

    def column(self, name: str) -> list[int | None]:
        """
        Read a column of the two media.

        :param name: Column name.
        :return: The values, by media id.
        """
        from app import database as db

        table = getattr(db, self.media.table)
        ids = getattr(table, self.media.id_column)
        rows = self.session.execute(db.select(getattr(table, name)).order_by(ids)).all()
        return [row[0] for row in rows]

    def assert_untouched(self) -> None:
        """
        Check that nothing was written and nothing was triggered.

        :return: None
        """
        assert self.column('profileId') == [1, 1]
        assert self.column('workflowId') == [DEFAULT_WORKFLOW_ID, DEFAULT_WORKFLOW_ID]
        assert self.indexed == []
        assert self.events == []


def _add_media(session: Session) -> None:
    """
    Store two series with an episode, two movies and two leagues with an event, all with profile 1.

    :param session: Database session.
    :return: None
    """
    from app.database import (TableEpisodes, TableLanguagesProfiles, TableMovies, TableShows, TableSportsEvents,
                              TableSportsLeagues, TableWorkflows)

    for profile_id in (1, 2):
        session.add(TableLanguagesProfiles(profileId=profile_id, name=f'profile {profile_id}', items='[]'))
    session.add(TableWorkflows(workflowId=CUSTOM_ID, name='Custom', definition=(
        '{"version": 1, "name": "Custom", "attempts": [{"id": "a1", "source": "providers"}], "finalSteps": []}')))
    session.commit()
    for i in IDS:
        session.add(TableShows(sonarrSeriesId=i, title=f'Show {i}', path=f'/tv/{i}', profileId=1, tags='[]',
                               audio_language="['English']"))
        session.add(TableMovies(radarrId=i, tmdbId=str(i), title=f'Movie {i}', path=f'/movies/{i}.mkv',
                                profileId=1, tags='[]', audio_language="['English']"))
        session.add(TableSportsLeagues(sportarrLeagueId=i, title=f'League {i}', path=f'/sports/{i}', profileId=1,
                                       tags='[]', audio_language="['English']"))
    session.commit()
    for i in IDS:
        session.add(TableEpisodes(sonarrEpisodeId=i, sonarrSeriesId=i, path=f'/tv/{i}/ep.mkv', season=1,
                                  episode=1, title='Pilot'))
        session.add(TableSportsEvents(id=i, sportarrEventId=i, sportarrLeagueId=i, season=2026, episode=1,
                                      title='Event', path=f'/sports/{i}/event.mkv'))
    session.commit()


@pytest.fixture(params=list(MEDIA))
def api(request: pytest.FixtureRequest, api_client: FlaskClient, api_key: str, memory_session: Session,
        monkeypatch: pytest.MonkeyPatch) -> Iterator[Api]:
    """
    Yield one of the three endpoints on an in-memory database.

    :param request: Selects the endpoint.
    :param api_client: Client of the API blueprint.
    :param api_key: Accepted API key.
    :param memory_session: In-memory database.
    :param monkeypatch: Restores the replaced names.
    :return: The endpoint.
    """
    media = MEDIA[request.param]
    module = import_module(media.module)
    # The desired languages come from a cache of the profiles that other tests fill.
    monkeypatch.setattr(import_module('api.utils').settings.general, 'embedded_subs_show_desired', False)
    for name in ('app.database', 'api.utils', 'subtitles.wanted_state', 'subtitles.workflows.repository',
                 media.module):
        monkeypatch.setattr(import_module(name), 'database', memory_session)

    indexed: list[int] = []
    events: list[tuple[str, int | None]] = []
    monkeypatch.setattr(module, media.indexer, lambda no: indexed.append(no))
    monkeypatch.setattr(module, 'event_stream', lambda type, payload=None: events.append((type, payload)))

    _add_media(memory_session)
    repository._load_workflows.invalidate()
    try:
        yield Api(media, api_client, memory_session, api_key, indexed, events)
    finally:
        repository._load_workflows.invalidate()


def test_get_returns_the_workflow_of_each_media(api: Api) -> None:
    """
    GET returns workflowId, the default one for media never assigned.

    :param api: Endpoint.
    :return: None
    """
    assert api.post(workflowid=[CUSTOM_ID, DEFAULT_WORKFLOW_ID]).status_code == 204

    response = api.client.get(api.media.url, headers={'X-API-KEY': api.api_key})

    assert response.status_code == 200
    workflows = {row[api.media.id_column]: row['workflowId'] for row in response.json['data']}
    assert workflows == {1: CUSTOM_ID, 2: DEFAULT_WORKFLOW_ID}


def test_workflow_only_update_leaves_the_profile_and_its_triggers_alone(api: Api) -> None:
    """
    Only the workflow changes, and only the media itself is refreshed.

    :param api: Endpoint.
    :return: None
    """
    response = api.post(workflowid=[CUSTOM_ID, CUSTOM_ID])

    assert response.status_code == 204
    assert api.column('workflowId') == [CUSTOM_ID, CUSTOM_ID]
    assert api.column('profileId') == [1, 1]
    assert api.indexed == []
    assert api.events == [(api.media.item_event, 1), (api.media.item_event, 2)]


@pytest.mark.parametrize('values, stored', [(['2', 'null'], [2, None]), (['undefined', ''], [None, None])])
def test_profile_only_update_leaves_the_workflow_alone(api: Api, values: list[str],
                                                      stored: list[int | None]) -> None:
    """
    A request as the current interface sends it behaves as before.

    :param api: Endpoint.
    :param values: Sent profile values.
    :param stored: Expected profile ids.
    :return: None
    """
    assert api.post(workflowid=[CUSTOM_ID, CUSTOM_ID]).status_code == 204
    api.events.clear()

    response = api.post(profileid=values)

    assert response.status_code == 204
    assert api.column('profileId') == stored
    assert api.column('workflowId') == [CUSTOM_ID, CUSTOM_ID]
    assert api.indexed == IDS
    assert api.events == [(api.media.item_event, 1), (api.media.wanted_event, 1),
                          (api.media.item_event, 2), (api.media.wanted_event, 2), ('badges', None)]


def test_profile_and_workflow_update_together(api: Api) -> None:
    """
    Both lists are applied, aligned with the ids.

    :param api: Endpoint.
    :return: None
    """
    response = api.post(profileid=['2', 'null'], workflowid=[DEFAULT_WORKFLOW_ID, CUSTOM_ID])

    assert response.status_code == 204
    assert api.column('profileId') == [2, None]
    assert api.column('workflowId') == [DEFAULT_WORKFLOW_ID, CUSTOM_ID]
    assert api.indexed == IDS
    assert api.events[-1] == ('badges', None)


@pytest.mark.parametrize('bad', ['8', 'abc', '1.5', '', 'null'])
def test_invalid_workflow_changes_nothing(api: Api, bad: str) -> None:
    """
    A bad value anywhere in the list rejects the whole request.

    :param api: Endpoint.
    :param bad: Value that is not a usable workflow.
    :return: None
    """
    response = api.post(profileid=['2', '2'], workflowid=[str(CUSTOM_ID), bad])

    assert response.status_code == 404
    assert response.json == 'Subtitle workflow not found'
    api.assert_untouched()


@pytest.mark.parametrize('lists', [
    {'workflowid': [CUSTOM_ID]},
    {'workflowid': [CUSTOM_ID, CUSTOM_ID, CUSTOM_ID]},
    {'profileid': ['2']},
    {'profileid': ['2'], 'workflowid': [CUSTOM_ID, CUSTOM_ID]},
])
def test_list_not_aligned_with_the_ids_changes_nothing(api: Api, lists: dict[str, list[Any]]) -> None:
    """
    Lists that cannot be matched with the ids are rejected.

    :param api: Endpoint.
    :param lists: Sent form fields.
    :return: None
    """
    response = api.post(**lists)

    assert response.status_code == 400
    api.assert_untouched()
