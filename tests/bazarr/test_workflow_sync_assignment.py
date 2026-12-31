"""
Subtitle workflow given to series, movies and leagues by the Sonarr, Radarr and Sportarr syncs.

The default workflow is given on insert only, a workflow tag applies on insert and update, and a workflow chosen by
the user is never reset. Every test runs the sync on its own SQLite file: the application database is replaced.
"""
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import database as db
from app.config import settings
from radarr.sync import movies as movies_sync
from radarr.sync import parser as movies_parser
from sonarr.sync import series as series_sync
from sportarr.sync import leagues as leagues_sync
from subtitles import wanted_state
from subtitles.workflows import repository
from subtitles.workflows.model import DEFAULT_WORKFLOW_ID

# Custom workflows of the test database: the configured default, the tagged one and the one a user chose.
DEFAULT_ID, TAGGED_ID, CHOSEN_ID = 1, 2, 3
TAGS = [{'id': 1, 'label': 'anime'}, {'id': 2, 'label': 'other'}]
MEDIA = ('series', 'movie', 'movie_bulk', 'league')
TABLES = {'series': db.TableShows, 'movie': db.TableMovies, 'movie_bulk': db.TableMovies,
          'league': db.TableSportsLeagues}
TAG_SETTINGS = ('serie_tag_enabled', 'movie_tag_enabled', 'league_tag_enabled')
DEFAULT_SETTINGS = ('serie_default_workflow', 'movie_default_workflow', 'league_default_workflow')

Sync = Callable[..., None]


@pytest.fixture
def session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    """
    Point the syncs and the workflow repository at a new database holding three custom workflows.

    :param tmp_path: Folder of the database file.
    :param monkeypatch: Restores the module attributes and settings afterwards.
    :return: The session the syncs use.
    """
    engine = create_engine(f'sqlite:///{tmp_path / "sync.sqlite"}', isolation_level='AUTOCOMMIT')
    db.metadata.create_all(engine)
    with Session(engine) as session:
        for module in (repository, series_sync, movies_sync, leagues_sync, wanted_state):
            monkeypatch.setattr(module, 'database', session)
        for workflow_id, tag in ((DEFAULT_ID, None), (TAGGED_ID, 'anime'), (CHOSEN_ID, None)):
            definition = {'version': 1, 'name': f'Workflow {workflow_id}', 'tag': tag,
                          'attempts': [{'id': 'a1', 'source': 'providers'}]}
            session.execute(db.insert(db.TableWorkflows).values(
                workflowId=workflow_id, name=definition['name'], tag=tag, definition=json.dumps(definition)))
        for name in DEFAULT_SETTINGS:
            monkeypatch.setattr(settings.general, name, DEFAULT_ID)
        for name in TAG_SETTINGS:
            monkeypatch.setattr(settings.general, name, False)
        monkeypatch.setattr(settings.general, 'remove_profile_tags', [])
        repository._load_workflows.invalidate()
        try:
            yield session
        finally:
            repository._load_workflows.invalidate()
    engine.dispose()


@pytest.fixture(params=MEDIA)
def media(request: pytest.FixtureRequest) -> str:
    """
    Name the sync path under test.

    :param request: Selects the media type, and the bulk or single movie sync.
    :return: The name.
    """
    return request.param


def _series_payload(title: str, tag_ids: list[int]) -> dict:
    """
    Return a series as Sonarr sends it.

    :param title: Series title.
    :param tag_ids: Sonarr tag ids.
    :return: The payload.
    """
    return {'id': 5, 'title': title, 'sortTitle': title, 'path': '/tv/show', 'tvdbId': 50, 'images': [],
            'alternateTitles': [], 'year': 2026, 'tags': tag_ids, 'seriesType': 'standard', 'monitored': True}


def _movie_payload(title: str, tag_ids: list[int]) -> dict:
    """
    Return a movie with a file as Radarr sends it.

    :param title: Movie title.
    :param tag_ids: Radarr tag ids.
    :return: The payload.
    """
    return {'id': 5, 'title': title, 'sortTitle': title, 'tmdbId': 50, 'year': 2026, 'tags': tag_ids,
            'monitored': True, 'hasFile': True,
            'movieFile': {'id': 9, 'path': '/movies/movie.mkv', 'size': 999999999,
                          'quality': {'quality': {'name': 'WEBDL-1080p'}}}}


def _league_payload(title: str, tag_ids: list[int], league_id: int = 5) -> dict:
    """
    Return a league as Sportarr sends it.

    :param title: League name.
    :param tag_ids: Sportarr tag ids.
    :param league_id: Sportarr league id.
    :return: The payload.
    """
    return {'id': league_id, 'name': title, 'path': '/sports/league', 'externalId': 'lg-1', 'monitored': True,
            'tags': tag_ids}


@pytest.fixture
def sync(media: str, session: Session, monkeypatch: pytest.MonkeyPatch) -> Sync:
    """
    Return a function that runs the sync of one media with the arr mocked.

    :param media: Sync path under test.
    :param session: Test database.
    :param monkeypatch: Restores the sync modules afterwards.
    :return: ``sync(title='Title', tag_ids=None)``; it inserts the media first, then updates it.
    """
    if media == 'series':
        monkeypatch.setattr(settings.general, 'parse_embedded_audio_track', True)
        monkeypatch.setattr(series_sync, 'event_stream', lambda **kwargs: None)

        def run(title: str = 'Title', tag_ids: list[int] | None = None) -> None:
            """
            Sync the series.

            :param title: Series title.
            :param tag_ids: Sonarr tag ids.
            :return: None
            """
            series_sync.update_one_series(5, 'updated', sync_episodes_after_update=False,
                                          series_data=[_series_payload(title, tag_ids or [])], audio_profiles=[],
                                          tagsDict=TAGS, language_profiles=[])

        return run

    if media == 'league':
        def run(title: str = 'Title', tag_ids: list[int] | None = None) -> None:
            """
            Sync the league.

            :param title: League name.
            :param tag_ids: Sportarr tag ids.
            :return: None
            """
            leagues_sync.update_one_league(5, 'updated', sync_events_after_update=False,
                                           league_data=[_league_payload(title, tag_ids or [])], tagsDict=TAGS,
                                           language_profiles=[])

        monkeypatch.setattr(leagues_sync, 'event_stream', lambda **kwargs: None)
        return run

    monkeypatch.setattr(settings.general, 'parse_embedded_audio_track', True)
    monkeypatch.setattr(movies_parser, 'embedded_audio_reader', lambda *args, **kwargs: [])
    monkeypatch.setattr(movies_parser.get_radarr_info, 'is_legacy', lambda: False)
    monkeypatch.setattr(settings.radarr, 'apikey', 'test')
    monkeypatch.setattr(settings.radarr, 'sync_only_monitored_movies', False)
    monkeypatch.setattr(movies_sync, 'check_radarr_rootfolder', lambda: None)
    monkeypatch.setattr(movies_sync, 'get_profile_list', lambda: [])
    monkeypatch.setattr(movies_sync, 'get_tags', lambda: TAGS)
    monkeypatch.setattr(movies_sync, 'get_language_profiles', lambda: [])
    monkeypatch.setattr(movies_sync, 'store_subtitles_movie', lambda movie_id: None)
    monkeypatch.setattr(movies_sync, 'event_stream', lambda **kwargs: None)
    monkeypatch.setattr(movies_sync, 'jobs_queue', SimpleNamespace(
        get_job=lambda **kwargs: SimpleNamespace(cancel_event=SimpleNamespace(is_set=lambda: False)),
        update_job_progress=lambda **kwargs: None, update_job_name=lambda **kwargs: None))

    def run(title: str = 'Title', tag_ids: list[int] | None = None) -> None:
        """
        Sync the movie, with the full sync or the single movie sync.

        :param title: Movie title.
        :param tag_ids: Radarr tag ids.
        :return: None
        """
        payload = _movie_payload(title, tag_ids or [])
        if media == 'movie_bulk':
            monkeypatch.setattr(movies_sync, 'get_movies_from_radarr_api', lambda **kwargs: [payload])
            movies_sync.update_movies(job_id=1)
        else:
            monkeypatch.setattr(movies_sync, 'get_movies_from_radarr_api', lambda **kwargs: payload)
            movies_sync.update_one_movie(5, 'updated', defer_search=True)

    return run


def _row(session: Session, media: str) -> tuple[str, int, object]:
    """
    Return the stored media.

    :param session: Test database.
    :param media: Sync path under test.
    :return: Its title, workflow id and update date.
    """
    table = TABLES[media]
    return tuple(session.execute(db.select(table.title, table.workflowId, table.updated_at_timestamp)).one())


def _choose(session: Session, media: str, workflow_id: int) -> None:
    """
    Assign a workflow as the user does.

    :param session: Test database.
    :param media: Sync path under test.
    :param workflow_id: Chosen workflow.
    :return: None
    """
    session.execute(db.update(TABLES[media]).values(workflowId=workflow_id))


def test_insert_gives_the_default_workflow(session: Session, sync: Sync, media: str) -> None:
    sync(tag_ids=[1])

    # Tags are off, so the matching one is ignored.
    assert _row(session, media)[1] == DEFAULT_ID


def test_insert_gives_the_built_in_workflow_when_the_default_is_gone(session: Session, sync: Sync, media: str,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    for name in DEFAULT_SETTINGS:
        monkeypatch.setattr(settings.general, name, 99)

    sync()

    assert _row(session, media)[1] == DEFAULT_WORKFLOW_ID


@pytest.mark.parametrize('chosen', [CHOSEN_ID, DEFAULT_WORKFLOW_ID])
@pytest.mark.parametrize('tags_enabled', [False, True])
def test_update_keeps_the_chosen_workflow(session: Session, sync: Sync, media: str, chosen: int, tags_enabled: bool,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    sync()
    _choose(session, media, chosen)
    for name in TAG_SETTINGS:
        monkeypatch.setattr(settings.general, name, tags_enabled)

    sync(title='Renamed', tag_ids=[2])

    assert _row(session, media)[:2] == ('Renamed', chosen)


def test_matching_tag_applies_on_insert_and_update(session: Session, sync: Sync, media: str,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    for name in TAG_SETTINGS:
        monkeypatch.setattr(settings.general, name, True)

    sync(tag_ids=[1])
    assert _row(session, media)[1] == TAGGED_ID

    _choose(session, media, CHOSEN_ID)
    sync(tag_ids=[1])
    assert _row(session, media)[1] == TAGGED_ID


def test_unchanged_media_is_not_updated(session: Session, sync: Sync, media: str,
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    if media == 'movie':
        pytest.skip('the single movie sync always writes the row')
    for name in TAG_SETTINGS:
        monkeypatch.setattr(settings.general, name, True)
    sync(tag_ids=[1])
    before = _row(session, media)

    sync(tag_ids=[1])

    assert _row(session, media) == before


@pytest.mark.parametrize('tags_enabled', [False, True])
def test_league_added_again_keeps_its_workflow(session: Session, tags_enabled: bool,
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(leagues_sync, 'event_stream', lambda **kwargs: None)
    leagues_sync.update_one_league(5, 'updated', sync_events_after_update=False,
                                   league_data=[_league_payload('League', [])], tagsDict=TAGS, language_profiles=[])
    _choose(session, 'league', CHOSEN_ID)
    monkeypatch.setattr(settings.general, 'league_tag_enabled', tags_enabled)

    # Sportarr removed league 5 and added it again as league 8, and the complete list proves it.
    leagues_sync.update_one_league(8, 'updated', sync_events_after_update=False,
                                   league_data=[_league_payload('League', [1], league_id=8)], tagsDict=TAGS,
                                   language_profiles=[], sportarr_league_ids={8}, from_full_sync=True)

    assert session.execute(db.select(db.TableSportsLeagues.sportarrLeagueId,
                                     db.TableSportsLeagues.workflowId)).all() == [(8, CHOSEN_ID)]
