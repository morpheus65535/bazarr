"""
Revision b5d9e3f17c42 adds the column that records when Sportarr marked the file of a sports event missing.

Run this file with Bazarr's POSTGRES_ENABLED/POSTGRES_URL environment to exercise PostgreSQL.
"""
import importlib

import pytest
from flask import Flask
from sqlalchemy import inspect
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app import database as db
from tests.bazarr.test_wanted_search_migration import migration_engine, current_head  # noqa: F401


migration = importlib.import_module('migrations.versions.b5d9e3f17c42_')


@pytest.mark.parametrize('column_built', [False, True], ids=['upgrade', 'built-from-the-model'])
def test_migration_adds_the_missing_since_column_and_keeps_the_rows(monkeypatch: pytest.MonkeyPatch,
                                                                     migration_engine: Engine,  # noqa: F811
                                                                     column_built: bool) -> None:
    engine = migration_engine
    if not column_built:
        with engine.begin() as connection:
            connection.exec_driver_sql('ALTER TABLE table_sports_events DROP COLUMN "missingSince"')
    with Session(engine) as session:
        monkeypatch.setattr(db, 'engine', engine)
        monkeypatch.setattr(db, 'url', engine.url)
        monkeypatch.setattr(db, 'database', session)
        session.execute(db.text('CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)'))
        session.execute(db.text(f"INSERT INTO alembic_version VALUES ('{migration.down_revision}')"))
        session.execute(db.insert(db.TableSportsLeagues).values(sportarrLeagueId=3, title='UFC', path='/ufc'))
        session.execute(db.text("INSERT INTO table_sports_events (id, \"sportarrLeagueId\", \"sportarrEventId\", "
                                "\"partNumber\", path, title, season, episode, missing_subtitles_calculated) "
                                "VALUES (17, 3, 318, 0, '/ufc/card.mkv', 'UFC 318', 2026, 1, true)"))
        session.commit()

        db.migrate_db(Flask(__name__))

        assert 'missingSince' in {column['name'] for column in inspect(engine).get_columns('table_sports_events')}
        assert session.execute(db.select(db.TableSportsEvents.id, db.TableSportsEvents.missingSince)).all() == \
            [(17, None)]
        assert session.execute(db.text('SELECT version_num FROM alembic_version')).scalar_one() == \
            current_head(engine)
