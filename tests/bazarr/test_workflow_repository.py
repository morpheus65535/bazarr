"""
Storage of the custom subtitle workflows (subtitles.workflows.repository).

Every test runs on SQLite in memory. The same tests also run on PostgreSQL when BAZARR_TEST_POSTGRES_URL points at a
throwaway PostgreSQL database; each test then uses its own schema and drops it afterwards. The database and the
configuration writer of the repository are replaced: no test reads or writes the real ones.
"""
import json
import os
from collections.abc import Iterator
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import database as db
from app.config import settings
from subtitles.workflows import repository
from subtitles.workflows.model import DEFAULT_WORKFLOW_ID
from subtitles.workflows.schema import WorkflowValidationError, serialize_workflow

from test_workflow_migration import POSTGRES_URL_ENV, _remove_sqlite_pragma_listeners

MEDIA_TYPES = ('series', 'movie', 'sports')
DEFAULT_SETTINGS = ('serie_default_workflow', 'movie_default_workflow', 'league_default_workflow')


@pytest.fixture(params=['sqlite', 'postgresql'])
def engine(request: pytest.FixtureRequest) -> Iterator[Engine]:
    """
    Yield an empty database with the application schema and AUTOCOMMIT, as Bazarr uses.

    :param request: Selects SQLite in memory or PostgreSQL (a new schema in BAZARR_TEST_POSTGRES_URL).
    :return: The engine.
    """
    if request.param == 'sqlite':
        engine = create_engine('sqlite://', isolation_level='AUTOCOMMIT', poolclass=StaticPool,
                               connect_args={'check_same_thread': False})
        db.metadata.create_all(engine)
        try:
            yield engine
        finally:
            engine.dispose()
        return

    postgres_url = os.environ.get(POSTGRES_URL_ENV)
    if not postgres_url:
        pytest.skip(f'set {POSTGRES_URL_ENV} to a throwaway PostgreSQL database')
    listeners = _remove_sqlite_pragma_listeners()
    schema = 'bazarr_repository_test_' + uuid4().hex
    admin = create_engine(postgres_url, isolation_level='AUTOCOMMIT')
    engine = None
    try:
        with admin.connect() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        url = make_url(postgres_url).update_query_dict({'options': f'-csearch_path={schema}'})
        engine = create_engine(url, isolation_level='AUTOCOMMIT')
        db.metadata.create_all(engine)
        yield engine
    finally:
        if engine is not None:
            engine.dispose()
        with admin.connect() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        admin.dispose()
        for listener in listeners:
            event.listen(Engine, 'connect', listener)


@pytest.fixture
def config_writes(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, int]]:
    """
    Fix the settings the repository reads and record configuration writes instead of doing them.

    :param monkeypatch: Restores the settings and the writer afterwards.
    :return: One snapshot of the default workflow settings per write.
    """
    values = {
        'general': {'use_whisper_fallback': False, 'use_whisper_fallback_series': False,
                    'use_whisper_fallback_on_import': False, 'enabled_providers': [], 'subzero_mods': '',
                    'use_postprocessing': False, 'postprocessing_cmd': '',
                    'use_postprocessing_threshold': False, 'use_postprocessing_threshold_movie': False,
                    **{name: DEFAULT_WORKFLOW_ID for name in DEFAULT_SETTINGS}},
        'embeddedsubtitles': {'prefer_embedded': False},
        'translator': {'translate_fallback_enabled': False},
        'subsync': {'use_subsync': False},
    }
    for section, items in values.items():
        for name, value in items.items():
            monkeypatch.setattr(getattr(settings, section), name, value)

    writes: list[dict[str, int]] = []
    monkeypatch.setattr(repository, 'write_config',
                        lambda: writes.append({name: getattr(settings.general, name) for name in DEFAULT_SETTINGS}))
    return writes


@pytest.fixture
def session(engine: Engine, config_writes: list, monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    """
    Point the repository at the test database, with an empty cache.

    :param engine: The test database.
    :param config_writes: Ensures the configuration is never written.
    :param monkeypatch: Restores the module attributes afterwards.
    :return: The session the repository uses.
    """
    with Session(engine) as session:
        monkeypatch.setattr(repository, 'database', session)
        if engine.dialect.name == 'postgresql':
            from sqlalchemy.dialects.postgresql import insert
            monkeypatch.setattr(repository, 'insert', insert)
        repository._load_workflows.invalidate()
        try:
            yield session
        finally:
            repository._load_workflows.invalidate()


def _definition(name: str = 'Anime', tag: str | None = None) -> dict:
    """
    Return a minimal valid definition.

    :param name: Workflow name.
    :param tag: Workflow tag.
    :return: The definition.
    """
    return {'version': 1, 'name': name, 'tag': tag, 'attempts': [{'id': 'a1', 'source': 'providers'}]}


def _add_media(session: Session, workflow_id: int) -> None:
    """
    Add an episode, a movie and a sports event using a workflow, and one series left on the default.

    :param session: Test session.
    :param workflow_id: Workflow of the series, movie and league.
    :return: None
    """
    session.execute(db.insert(db.TableShows).values(sonarrSeriesId=1, title='S', path='/s', workflowId=workflow_id))
    session.execute(db.insert(db.TableShows).values(sonarrSeriesId=2, title='T', path='/t'))
    session.execute(db.insert(db.TableEpisodes).values(sonarrEpisodeId=10, sonarrSeriesId=1, path='/s/e.mkv',
                                                       season=1, episode=1, title='E'))
    session.execute(db.insert(db.TableMovies).values(radarrId=20, title='M', path='/m.mkv', tmdbId='20',
                                                     workflowId=workflow_id))
    session.execute(db.insert(db.TableSportsLeagues).values(sportarrLeagueId=3, title='L', path='/l',
                                                            workflowId=workflow_id))
    session.execute(db.insert(db.TableSportsEvents).values(id=30, sportarrLeagueId=3, sportarrEventId=300,
                                                           title='V', path='/l/v.mkv', season=1, episode=1,
                                                           partNumber=0))


def _stored(session: Session) -> list:
    """
    Return the workflow rows.

    :param session: Test session.
    :return: The rows, by id.
    """
    return session.execute(db.select(db.TableWorkflows.workflowId, db.TableWorkflows.name, db.TableWorkflows.tag,
                                     db.TableWorkflows.definition)
                           .order_by(db.TableWorkflows.workflowId)).all()


def _error_fields(error: pytest.ExceptionInfo) -> list[tuple]:
    """
    Return where and why a definition was refused.

    :param error: Raised WorkflowValidationError.
    :return: (path, code) pairs.
    """
    return [(item.path, item.code) for item in error.value.errors]


def test_create_get_list_update(session: Session) -> None:
    assert repository.list_workflows() == []

    created = repository.create_workflow(json.dumps(_definition('  Anime  ', '')))
    assert (created.name, created.tag) == ('Anime', None)
    assert repository.list_workflows() == [created]
    assert repository.get_workflow(str(created.id)) == created
    assert repository.workflow_exists(created.id)
    [row] = _stored(session)
    assert (row.workflowId, row.name, row.tag) == (created.id, 'Anime', None)
    assert json.loads(row.definition) == serialize_workflow(created)

    updated = repository.update_workflow(created.id, _definition('Films', 'film'))
    assert (updated.id, updated.name, updated.tag) == (created.id, 'Films', 'film')
    assert repository.list_workflows() == [updated]
    [row] = _stored(session)
    assert (row.name, row.tag) == ('Films', 'film')


def test_reads_are_cached_until_a_write(session: Session) -> None:
    created = repository.create_workflow(_definition())
    assert repository.list_workflows() == [created]

    session.execute(db.delete(db.TableWorkflows))
    assert repository.list_workflows() == [created]

    other = repository.create_workflow(_definition('Other'))
    assert repository.list_workflows() == [other]


def test_names_and_tags_are_unique(session: Session) -> None:
    first = repository.create_workflow(_definition('Anime', 'anime'))
    second = repository.create_workflow(_definition('No tag', ''))
    repository.create_workflow(_definition('No tag either', '  '))
    assert [row.tag for row in _stored(session)] == ['anime', None, None]

    with pytest.raises(WorkflowValidationError) as error:
        repository.create_workflow(_definition('Anime', 'anime'))
    assert _error_fields(error) == [(('name',), 'duplicate_value'), (('tag',), 'duplicate_value')]
    with pytest.raises(WorkflowValidationError) as error:
        repository.update_workflow(second.id, _definition('No tag', 'anime'))
    assert _error_fields(error) == [(('tag',), 'duplicate_value')]
    with pytest.raises(WorkflowValidationError) as error:
        repository.create_workflow(_definition('Default workflow'))
    assert _error_fields(error) == [(('name',), 'duplicate_value')]

    # A workflow keeps its own name and tag.
    assert repository.update_workflow(first.id, _definition('Anime', 'anime')) == first
    assert len(_stored(session)) == 3


def test_a_conflict_found_by_the_database_is_a_validation_error(session: Session,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    repository.create_workflow(_definition())
    check = repository._check_unique
    calls = []

    def check_after_the_insert(workflow: repository.Workflow) -> None:
        """
        Miss the conflict the first time, as when another request stores the name in between.

        :param workflow: Workflow being stored.
        :return: None
        """
        calls.append(workflow)
        if len(calls) > 1:
            check(workflow)

    monkeypatch.setattr(repository, '_check_unique', check_after_the_insert)
    with pytest.raises(WorkflowValidationError):
        repository.create_workflow(_definition())
    assert len(_stored(session)) == 1


def test_invalid_definition_writes_nothing(session: Session) -> None:
    with pytest.raises(WorkflowValidationError):
        repository.create_workflow({'version': 1, 'name': 'Empty', 'attempts': []})
    assert _stored(session) == []


def test_unknown_and_default_ids_are_refused(session: Session) -> None:
    for workflow_id, expected in ((DEFAULT_WORKFLOW_ID, repository.DefaultWorkflowReadOnlyError),
                                  (str(DEFAULT_WORKFLOW_ID), repository.DefaultWorkflowReadOnlyError),
                                  (99, repository.WorkflowNotFoundError)):
        with pytest.raises(expected):
            repository.update_workflow(workflow_id, _definition())
        with pytest.raises(expected):
            repository.delete_workflow(workflow_id)
    assert repository.get_workflow(99) is None
    assert not repository.workflow_exists(99)
    assert repository.workflow_exists(DEFAULT_WORKFLOW_ID)
    with pytest.raises(repository.WorkflowNotFoundError):
        repository.duplicate_workflow(99)


def test_the_reserved_id_is_skipped_and_ids_are_not_reused(session: Session) -> None:
    if session.get_bind().dialect.name == 'sqlite':
        session.execute(db.insert(db.TableWorkflows).values(workflowId=DEFAULT_WORKFLOW_ID - 1, name='x',
                                                            definition='{}'))
        session.execute(db.delete(db.TableWorkflows))
    else:
        session.execute(db.text("SELECT setval(pg_get_serial_sequence('table_workflows', 'workflowId'), :value)"),
                        {'value': DEFAULT_WORKFLOW_ID - 1})

    created = repository.create_workflow(_definition())

    assert created.id == DEFAULT_WORKFLOW_ID + 1
    assert [row.workflowId for row in _stored(session)] == [created.id]
    repository.delete_workflow(created.id)
    assert repository.create_workflow(_definition()).id > created.id


def test_resolve_workflow(session: Session) -> None:
    custom = repository.create_workflow(_definition())
    _add_media(session, custom.id)

    for media_type, media_id in zip(MEDIA_TYPES, (10, '20', 30)):
        assert repository.resolve_workflow(media_type, media_id) == custom
        assert repository.get_media_workflow_id(media_type, media_id) == custom.id

    for media_type, media_id in (('series', 999), ('movie', None), ('sports', 999)):
        assert repository.resolve_workflow(media_type, media_id).is_default

    session.execute(db.update(db.TableMovies).values(workflowId=999))
    assert repository.resolve_workflow('movie', 20).is_default


def test_resolved_default_follows_origin_and_whisper(session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    assert repository.resolve_workflow('movie', None, 'upload').attempts == ()
    [attempt] = repository.resolve_workflow('movie', None, 'scheduled', True).attempts
    assert attempt.whisper_last_resort

    assert not repository.get_workflow(DEFAULT_WORKFLOW_ID, 'movie').attempts[0].whisper_last_resort
    monkeypatch.setattr(settings.general, 'use_whisper_fallback', True)
    assert repository.get_workflow(DEFAULT_WORKFLOW_ID, 'movie').attempts[0].whisper_last_resort


def test_invalid_stored_definition_is_ignored_and_can_be_deleted(session: Session) -> None:
    broken = repository.create_workflow(_definition('Broken'))
    good = repository.create_workflow(_definition())
    _add_media(session, broken.id)
    session.execute(db.update(db.TableWorkflows).values(definition='{')
                    .where(db.TableWorkflows.workflowId == broken.id))
    repository._load_workflows.invalidate()

    assert repository.list_workflows() == [good]
    assert repository.resolve_workflow('movie', 20).is_default
    repository.delete_workflow(broken.id)
    assert repository.get_media_workflow_id('movie', 20) == DEFAULT_WORKFLOW_ID


def test_delete_resets_media_and_default_settings_first(session: Session, config_writes: list,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    doomed = repository.create_workflow(_definition('Doomed', 'doomed'))
    kept = repository.create_workflow(_definition('Kept'))
    _add_media(session, doomed.id)
    session.execute(db.update(db.TableShows).values(workflowId=kept.id).where(db.TableShows.sonarrSeriesId == 2))
    monkeypatch.setattr(settings.general, 'serie_default_workflow', doomed.id)
    monkeypatch.setattr(settings.general, 'movie_default_workflow', kept.id)
    monkeypatch.setattr(settings.general, 'league_default_workflow', doomed.id)

    statements = []
    event.listen(session.get_bind(), 'before_cursor_execute',
                 lambda conn, cursor, statement, *args: statements.append(' '.join(statement.split()[:3])))
    repository.delete_workflow(str(doomed.id))

    assert statements[-4:] == ['UPDATE table_shows SET', 'UPDATE table_movies SET',
                               'UPDATE table_sports_leagues SET', 'DELETE FROM table_workflows']
    assert config_writes == [{'serie_default_workflow': DEFAULT_WORKFLOW_ID, 'movie_default_workflow': kept.id,
                              'league_default_workflow': DEFAULT_WORKFLOW_ID}]
    for media_type, media_id in zip(MEDIA_TYPES, (10, 20, 30)):
        assert repository.get_media_workflow_id(media_type, media_id) == DEFAULT_WORKFLOW_ID
    assert session.execute(db.select(db.TableShows.workflowId)
                           .where(db.TableShows.sonarrSeriesId == 2)).scalar_one() == kept.id
    assert repository.list_workflows() == [kept]
    assert repository.get_matching_workflow(['doomed']) is None


def test_delete_of_an_unused_workflow_does_not_write_the_configuration(session: Session,
                                                                       config_writes: list) -> None:
    repository.delete_workflow(repository.create_workflow(_definition()).id)
    assert config_writes == []


def test_tag_match_and_default_for_new_media(session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    repository.create_workflow(_definition('Untagged'))
    anime = repository.create_workflow(_definition('Anime', 'anime'))
    kids = repository.create_workflow(_definition('Kids', 'kids'))

    assert repository.get_matching_workflow(['other', 'kids']) == kids.id
    assert repository.get_matching_workflow(['kids', 'anime']) == anime.id
    assert repository.get_matching_workflow(['Anime']) is None
    assert repository.get_matching_workflow([]) is None

    for media_type, name in zip(MEDIA_TYPES, DEFAULT_SETTINGS):
        assert repository.get_default_workflow_id(media_type) == DEFAULT_WORKFLOW_ID
        monkeypatch.setattr(settings.general, name, anime.id)
        assert repository.get_default_workflow_id(media_type) == anime.id
        monkeypatch.setattr(settings.general, name, 999)
        assert repository.get_default_workflow_id(media_type) == DEFAULT_WORKFLOW_ID


def test_duplicate_custom_workflow(session: Session) -> None:
    source = repository.create_workflow(_definition('Anime', 'anime'))

    first = repository.duplicate_workflow(source.id)
    second = repository.duplicate_workflow(source.id)
    named = repository.duplicate_workflow(source.id, name='Mine')

    assert [copy.name for copy in (first, second, named)] == ['Anime (copy)', 'Anime (copy 2)', 'Mine']
    assert first.tag is None
    assert first.attempts == source.attempts
    with pytest.raises(WorkflowValidationError):
        repository.duplicate_workflow(source.id, name='Mine')


def _set(monkeypatch: pytest.MonkeyPatch, section: str, **values: object) -> None:
    """
    Set settings for the test.

    :param monkeypatch: Restores them afterwards.
    :param section: Settings section.
    :param values: Names and values.
    :return: None
    """
    for name, value in values.items():
        monkeypatch.setattr(getattr(settings, section), name, value)


def test_duplicate_plain_default(session: Session) -> None:
    copy = repository.duplicate_workflow(str(DEFAULT_WORKFLOW_ID))

    assert copy.name == 'Default workflow (copy)'
    assert copy.id != DEFAULT_WORKFLOW_ID
    assert [(attempt.id, attempt.source) for attempt in copy.attempts] == [('providers', 'providers')]
    assert copy.final_steps == ()
    assert repository.list_workflows() == [copy]


@pytest.mark.parametrize('providers, expected', [
    (['embeddedsubtitles', 'whisperai'],
     ['embedded', 'providers', 'whisper', 'embedded-translate', 'providers-translate', 'whisper-translate']),
    ([], ['providers', 'providers-translate', 'embedded-translate']),
])
def test_duplicate_default_adds_embedded_and_whisper_attempts(session: Session, monkeypatch: pytest.MonkeyPatch,
                                                              providers: list[str], expected: list[str]) -> None:
    _set(monkeypatch, 'general', enabled_providers=providers, use_whisper_fallback=True)
    _set(monkeypatch, 'embeddedsubtitles', prefer_embedded=bool(providers))
    _set(monkeypatch, 'translator', translate_fallback_enabled=True)

    copy = repository.duplicate_workflow(DEFAULT_WORKFLOW_ID)

    assert [attempt.id for attempt in copy.attempts] == expected
    for attempt in copy.attempts:
        assert not attempt.whisper_last_resort and not attempt.include_local_sources
        assert attempt.only_if_no_source_from is None
        assert bool(attempt.translate_transform) == attempt.id.endswith('-translate')
    assert repository.get_workflow(copy.id) == copy


def test_duplicate_default_without_fallback_setting_has_no_whisper(session: Session,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    _set(monkeypatch, 'general', enabled_providers=['whisperai'])
    assert [attempt.id for attempt in repository.duplicate_workflow(DEFAULT_WORKFLOW_ID).attempts] == ['providers']


@pytest.mark.parametrize('media_type, expected', [
    ('series', {'scheduled', 'manual', 'import'}),
    ('movie', {'scheduled', 'import'}),
    ('sports', {'scheduled', 'manual'}),
])
def test_duplicate_default_whisper_triggers(session: Session, monkeypatch: pytest.MonkeyPatch, media_type: str,
                                            expected: set[str]) -> None:
    _set(monkeypatch, 'general', enabled_providers=['whisperai'], use_whisper_fallback=True,
         use_whisper_fallback_series=True, use_whisper_fallback_on_import=True)

    copy = repository.duplicate_workflow(DEFAULT_WORKFLOW_ID, media_type)

    assert copy.attempts[1].source == 'whisper'
    assert copy.attempts[1].triggers == expected


@pytest.mark.parametrize('command, kept', [('', False), ('   ', False), ('notify "{{subtitles}}"', True)])
def test_duplicate_default_final_steps(session: Session, monkeypatch: pytest.MonkeyPatch, command: str,
                                       kept: bool) -> None:
    _set(monkeypatch, 'general', use_postprocessing=True, postprocessing_cmd=command,
         use_postprocessing_threshold=True, postprocessing_threshold=80, subzero_mods='remove_HI')
    _set(monkeypatch, 'subsync', use_subsync=True, use_subsync_threshold=True, subsync_threshold=90,
         use_subsync_movie_threshold=False)

    copy = repository.duplicate_workflow(DEFAULT_WORKFLOW_ID)

    assert [step.type for step in copy.final_steps] == ['mods', 'sync'] + (['command'] if kept else [])
    assert (copy.final_steps[1].max_score.episode, copy.final_steps[1].max_score.movie) == (90, None)
    if kept:
        assert copy.final_steps[2].command == command
        assert copy.final_steps[2].max_score.operator == 'lt'
