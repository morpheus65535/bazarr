"""
Revision 9fbad28db8a8 adds the subtitle workflows schema.

Every test runs on SQLite. The same tests also run on PostgreSQL when BAZARR_TEST_POSTGRES_URL points at a throwaway
PostgreSQL database; each test then uses its own schema and drops it afterwards.
"""
import importlib
import os
import sys
from collections.abc import Callable, Iterator
from datetime import datetime
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from flask import Flask
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import database as db


migration = importlib.import_module('migrations.versions.9fbad28db8a8_')

POSTGRES_URL_ENV = 'BAZARR_TEST_POSTGRES_URL'
MEDIA_INDEXES = {
    'table_shows': 'ix_shows_workflow_id',
    'table_movies': 'ix_movies_workflow_id',
    'table_sports_leagues': 'ix_sports_leagues_workflow_id',
}
HISTORY_TABLES = ('table_history', 'table_history_movie', 'table_history_sports')


def _remove_sqlite_pragma_listeners() -> list[Callable[..., None]]:
    """
    Remove every SQLite pragma listener that app.database installed on the Engine class.

    Bazarr installs it on every Engine when it is configured for SQLite, and it would run PRAGMA statements on
    PostgreSQL connections. The test suite imports the module under two names, app.database and bazarr.app.database
    (through the relative imports of bazarr.app.notifier, for example), so there can be one listener per copy.

    :return: The listeners removed, to install again afterwards.
    """
    removed = []
    for name in ('app.database', 'bazarr.app.database'):
        listener = getattr(sys.modules.get(name), 'set_sqlite_pragma', None)
        if listener is not None and event.contains(Engine, 'connect', listener):
            event.remove(Engine, 'connect', listener)
            removed.append(listener)
    return removed


@pytest.fixture(params=['sqlite', 'postgresql'])
def workflow_engine(request: pytest.FixtureRequest, tmp_path) -> Iterator[Engine]:
    """
    Yield an empty database engine with AUTOCOMMIT, as Bazarr uses.

    :param request: Selects SQLite (a file in tmp_path) or PostgreSQL (a new schema in BAZARR_TEST_POSTGRES_URL).
    :param tmp_path: Folder of the SQLite file.
    :return: The engine, disposed afterwards. The PostgreSQL schema is dropped afterwards.
    """
    if request.param == 'sqlite':
        engine = create_engine(f'sqlite:///{tmp_path / "workflows.sqlite"}', isolation_level='AUTOCOMMIT')
        try:
            yield engine
        finally:
            engine.dispose()
        return

    postgres_url = os.environ.get(POSTGRES_URL_ENV)
    if not postgres_url:
        pytest.skip(f'set {POSTGRES_URL_ENV} to a throwaway PostgreSQL database')
    listeners = _remove_sqlite_pragma_listeners()
    schema = 'bazarr_workflow_test_' + uuid4().hex
    admin = create_engine(postgres_url, isolation_level='AUTOCOMMIT')
    engine = None
    try:
        with admin.connect() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        url = make_url(postgres_url).update_query_dict({'options': f'-csearch_path={schema}'})
        engine = create_engine(url, isolation_level='AUTOCOMMIT')
        yield engine
    finally:
        if engine is not None:
            engine.dispose()
        with admin.connect() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        admin.dispose()
        for listener in listeners:
            event.listen(Engine, 'connect', listener)


def _use_engine(monkeypatch: pytest.MonkeyPatch, engine: Engine, session: Session) -> None:
    """
    Point app.database at the test engine, as init_db() and migrate_db() read it from there.

    :param monkeypatch: Restores the module attributes afterwards.
    :param engine: The test engine.
    :param session: Session on the test engine, used as app.database.database.
    :return: None
    """
    monkeypatch.setattr(db, 'engine', engine)
    monkeypatch.setattr(db, 'url', engine.url)
    monkeypatch.setattr(db, 'database', session)
    if engine.dialect.name == 'postgresql':
        from sqlalchemy.dialects.postgresql import insert as postgresql_insert
        monkeypatch.setattr(db, 'insert', postgresql_insert)


def _stamp(session: Session, revision: str) -> None:
    """
    Record a revision in alembic_version, as a database last migrated by that revision has.

    :param session: Session on the test engine.
    :param revision: The revision to record.
    :return: None
    """
    session.execute(db.text('CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) PRIMARY KEY)'))
    session.execute(db.text('DELETE FROM alembic_version'))
    session.execute(db.text('INSERT INTO alembic_version VALUES (:revision)'), {'revision': revision})
    session.commit()


def _current_revision(session: Session) -> str:
    """
    Return the revision recorded in alembic_version.

    :param session: Session on the test engine.
    :return: The revision id.
    """
    return session.execute(db.text('SELECT version_num FROM alembic_version')).scalar_one()


def _make_previous_head_schema(engine: Engine, keep_workflows_table: bool) -> None:
    """
    Turn a schema built from the current models into the schema of revision 7a18cc50f39e.

    :param engine: The test engine, with every model table created.
    :param keep_workflows_table: Keep table_workflows, as create_all() in init_db() builds it before the migrations.
    :return: None
    """
    with engine.begin() as connection:
        if not keep_workflows_table:
            connection.exec_driver_sql('DROP TABLE table_workflows')
        for table, index in MEDIA_INDEXES.items():
            # SQLite refuses to drop an indexed column.
            connection.exec_driver_sql(f'DROP INDEX {index}')
            connection.exec_driver_sql(f'ALTER TABLE {table} DROP COLUMN "workflowId"')
        for table in HISTORY_TABLES:
            connection.exec_driver_sql(f'ALTER TABLE {table} DROP COLUMN "workflowId"')
            connection.exec_driver_sql(f'ALTER TABLE {table} DROP COLUMN "workflowAttempt"')
        connection.exec_driver_sql('ALTER TABLE table_missing_subtitles DROP COLUMN "missingSince"')
    engine.dispose()
    _assert_previous_head_schema(engine, keep_workflows_table)


def _assert_previous_head_schema(engine: Engine, keep_workflows_table: bool) -> None:
    """
    Check that no part of the new schema is left before the upgrade runs.

    :param engine: The test engine.
    :param keep_workflows_table: Whether table_workflows is expected to exist.
    :return: None
    """
    inspector = inspect(engine)
    assert inspector.has_table('table_workflows') is keep_workflows_table
    for table, index in MEDIA_INDEXES.items():
        assert 'workflowId' not in {column['name'] for column in inspector.get_columns(table)}
        assert index not in {item['name'] for item in inspector.get_indexes(table)}
    for table in HISTORY_TABLES:
        assert not {'workflowId', 'workflowAttempt'} & {column['name'] for column in inspector.get_columns(table)}
    assert 'missingSince' not in {column['name'] for column in inspector.get_columns('table_missing_subtitles')}


def _assert_workflow_schema(engine: Engine) -> None:
    """
    Check every table, column, index and constraint of section 4 of the plan.

    :param engine: The test engine, after the migrations.
    :return: None
    """
    # Alembic writes through its own engine. Reflect with fresh connections.
    engine.dispose()
    inspector = inspect(engine)

    columns = {column['name']: column for column in inspector.get_columns('table_workflows')}
    assert set(columns) == {'workflowId', 'name', 'tag', 'definition', 'created_at_timestamp',
                            'updated_at_timestamp'}
    assert columns['name']['nullable'] is False
    assert columns['definition']['nullable'] is False
    assert columns['tag']['nullable'] is True
    assert inspector.get_pk_constraint('table_workflows')['constrained_columns'] == ['workflowId']
    assert {(tuple(item['column_names']), item['name']) for item in
            inspector.get_unique_constraints('table_workflows')} == {
        (('name',), 'uc_workflows_name'), (('tag',), 'uc_workflows_tag')}
    if engine.dialect.name == 'sqlite':
        with engine.connect() as connection:
            table_sql = connection.exec_driver_sql(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'table_workflows'").scalar_one()
        assert 'AUTOINCREMENT' in table_sql.upper()

    for table, index in MEDIA_INDEXES.items():
        column = {item['name']: item for item in inspector.get_columns(table)}['workflowId']
        assert column['nullable'] is False
        assert '65535' in str(column['default'])
        assert index in {item['name'] for item in inspector.get_indexes(table)}
        assert not [key for key in inspector.get_foreign_keys(table) if 'workflowId' in key['constrained_columns']]

    for table in HISTORY_TABLES:
        history_columns = {column['name']: column for column in inspector.get_columns(table)}
        assert history_columns['workflowId']['nullable'] is True
        assert history_columns['workflowAttempt']['nullable'] is True

    missing_since = {column['name']: column for column in
                     inspector.get_columns('table_missing_subtitles')}['missingSince']
    assert missing_since['nullable'] is True


def _assert_workflow_table_rules(session: Session) -> None:
    """
    Check the unique name and tag, that several workflows may have no tag, and that ids are never reused.

    :param session: Session on the migrated test engine. Every statement commits on its own (AUTOCOMMIT), so a
        rejected insert does not abort the session on PostgreSQL.
    :return: None
    """
    def add(name: str, tag: str | None) -> int:
        return session.execute(db.insert(db.TableWorkflows).values(
            name=name, tag=tag, definition='{"version": 1}', created_at_timestamp=datetime.now(),
            updated_at_timestamp=datetime.now()).returning(db.TableWorkflows.workflowId)).scalar_one()

    first = add('Anime', 'anime')
    add('No tag 1', None)
    add('No tag 2', None)
    with pytest.raises(IntegrityError):
        add('Anime', None)
    session.rollback()
    with pytest.raises(IntegrityError):
        add('Other', 'anime')
    session.rollback()
    session.execute(db.delete(db.TableWorkflows).where(db.TableWorkflows.workflowId != first))
    last = session.execute(db.select(db.func.max(db.TableWorkflows.workflowId))).scalar_one()
    assert last == first
    assert add('After delete', None) > first + 2


def test_revision_is_the_only_head_after_the_previous_head() -> None:
    with create_engine('sqlite://').connect() as connection, \
            Operations.context(MigrationContext.configure(connection)):
        scripts = ScriptDirectory('migrations')
        assert scripts.get_heads() == [migration.revision]
    assert migration.down_revision == '7a18cc50f39e'


def test_fresh_database_and_restart(monkeypatch: pytest.MonkeyPatch, workflow_engine: Engine) -> None:
    engine = workflow_engine
    with Session(engine) as session:
        _use_engine(monkeypatch, engine, session)
        db.init_db()
        db.migrate_db(Flask(__name__))
        assert _current_revision(session) == migration.revision
        _assert_workflow_schema(engine)

        # A restart runs init_db() and migrate_db() again. init_db() begins a transaction on the session.
        session.commit()
        db.init_db()
        db.migrate_db(Flask(__name__))
        assert _current_revision(session) == migration.revision
        _assert_workflow_schema(engine)

        # Rows inserted without a workflow get the default from the server default, through the model or raw SQL.
        session.execute(db.insert(db.TableShows).values(sonarrSeriesId=1, title='Series', path='/series'))
        session.execute(db.text("INSERT INTO table_movies (\"radarrId\", title, path, \"tmdbId\", "
                                "missing_subtitles_calculated) VALUES (2, 'Movie', '/movie.mkv', '2', false)"))
        assert session.execute(db.select(db.TableShows.workflowId)).scalar_one() == 65535
        assert session.execute(db.select(db.TableMovies.workflowId)).scalar_one() == 65535
        _assert_workflow_table_rules(session)


@pytest.mark.parametrize('workflows_table_precreated', [True, False])
def test_upgrade_from_previous_head_keeps_rows(monkeypatch: pytest.MonkeyPatch, workflow_engine: Engine,
                                               workflows_table_precreated: bool) -> None:
    engine = workflow_engine
    db.metadata.create_all(engine)
    _make_previous_head_schema(engine, keep_workflows_table=workflows_table_precreated)

    with engine.begin() as connection:
        connection.exec_driver_sql("INSERT INTO table_shows (\"sonarrSeriesId\", title, path) "
                                   "VALUES (3, 'Series', '/series')")
        connection.exec_driver_sql("INSERT INTO table_episodes (\"sonarrEpisodeId\", \"sonarrSeriesId\", title, path, "
                                   "season, episode, missing_subtitles_calculated) "
                                   "VALUES (30, 3, 'Episode', '/series/e.mkv', 1, 1, true)")
        connection.exec_driver_sql("INSERT INTO table_movies (\"radarrId\", title, path, \"tmdbId\", "
                                   "missing_subtitles_calculated) VALUES (7, 'Movie', '/movie.mkv', '7', true)")
        connection.exec_driver_sql("INSERT INTO table_sports_leagues (\"sportarrLeagueId\", title, path) "
                                   "VALUES (5, 'League', '/league')")
        connection.exec_driver_sql("INSERT INTO table_sports_events (id, \"sportarrLeagueId\", \"sportarrEventId\", "
                                   "title, path, season, episode, \"partNumber\", missing_subtitles_calculated) "
                                   "VALUES (50, 5, 500, 'Event', '/league/event.mkv', 1, 1, 0, true)")
        connection.exec_driver_sql("INSERT INTO table_history (action, description, timestamp, \"sonarrSeriesId\", "
                                   "\"sonarrEpisodeId\") VALUES (1, 'downloaded', '2026-01-01 00:00:00', 3, 30)")
        connection.exec_driver_sql("INSERT INTO table_history_movie (action, description, timestamp, \"radarrId\") "
                                   "VALUES (1, 'downloaded', '2026-01-01 00:00:00', 7)")
        connection.exec_driver_sql("INSERT INTO table_history_sports (action, description, timestamp, "
                                   "\"sportarrLeagueId\", \"sportsEventId\") "
                                   "VALUES (1, 'downloaded', '2026-01-01 00:00:00', 5, 50)")
        connection.exec_driver_sql("INSERT INTO table_missing_subtitles (media_type, media_id, language) VALUES "
                                   "('series', 30, 'en'), ('series', 30, 'fr'), ('movie', 7, 'en:hi'), "
                                   "('sports', 50, 'de')")
        # Only series 30 'en' has a failed search. 'fr' matches no attempt row, so it gets the migration time.
        connection.exec_driver_sql("INSERT INTO table_failed_subtitle_attempts (media_type, media_id, language, "
                                   "initial_attempt_at, latest_attempt_at) VALUES "
                                   "('series', 30, 'en', 1000.5, 2000.5), ('movie', 7, 'en', 3000.0, 3000.0)")
    engine.dispose()

    before = datetime.timestamp(datetime.now())
    with Session(engine) as session:
        _use_engine(monkeypatch, engine, session)
        _stamp(session, migration.down_revision)
        if workflows_table_precreated:
            # A normal start: create_all() in init_db() has already built table_workflows.
            db.init_db()
        db.migrate_db(Flask(__name__))
        after = datetime.timestamp(datetime.now())
        assert _current_revision(session) == migration.revision
        _assert_workflow_schema(engine)

        assert session.execute(db.select(db.TableShows.sonarrSeriesId, db.TableShows.workflowId)).all() == [
            (3, 65535)]
        assert session.execute(db.select(db.TableMovies.radarrId, db.TableMovies.workflowId)).all() == [(7, 65535)]
        assert session.execute(db.select(db.TableSportsLeagues.sportarrLeagueId,
                                         db.TableSportsLeagues.workflowId)).all() == [(5, 65535)]
        for model in (db.TableHistory, db.TableHistoryMovie, db.TableHistorySports):
            assert session.execute(db.select(model.action, model.workflowId, model.workflowAttempt)).all() == [
                (1, None, None)]

        missing_since = {
            (row.media_type, row.media_id, row.language): row.missingSince
            for row in session.execute(db.select(db.TableMissingSubtitles)).scalars()
        }
        assert set(missing_since) == {('series', 30, 'en'), ('series', 30, 'fr'), ('movie', 7, 'en:hi'),
                                      ('sports', 50, 'de')}
        assert missing_since.pop(('series', 30, 'en')) == 1000.5
        # A migration-time value is shared by all rows that had no failed search.
        assert len(set(missing_since.values())) == 1
        assert all(before - 1 <= value <= after + 1 for value in missing_since.values())

        # A restart keeps the values: only rows without missingSince are ever filled.
        session.execute(db.update(db.TableMissingSubtitles).values(missingSince=42.0)
                        .where(db.TableMissingSubtitles.language == 'de'))
        session.execute(db.update(db.TableShows).values(workflowId=12))
        session.commit()
        db.init_db()
        db.migrate_db(Flask(__name__))
        assert session.execute(db.select(db.TableMissingSubtitles.missingSince)
                               .where(db.TableMissingSubtitles.language == 'de')).scalar_one() == 42.0
        assert session.execute(db.select(db.TableShows.workflowId)).scalar_one() == 12

        # The model still reads and writes every changed table.
        _assert_workflow_table_rules(session)


def test_revision_run_twice_changes_nothing(monkeypatch: pytest.MonkeyPatch, workflow_engine: Engine) -> None:
    engine = workflow_engine
    db.metadata.create_all(engine)
    _make_previous_head_schema(engine, keep_workflows_table=False)
    with engine.connect() as connection:
        monkeypatch.setattr(migration, 'op', Operations(MigrationContext.configure(connection)))
        migration.upgrade()
        migration.upgrade()
    _assert_workflow_schema(engine)
