"""missingSince is kept per language while that language stays missing."""
from collections.abc import Callable, Iterator
from datetime import datetime

import pytest
from sqlalchemy import create_engine, insert, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app import database as db
import subtitles.wanted_state as state


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch, tmp_path) -> Iterator[Session]:
    """
    Bind the wanted state module to a temporary autocommit SQLite database holding one movie.

    :param monkeypatch: Pytest patching helper.
    :type monkeypatch: pytest.MonkeyPatch
    :param tmp_path: Temporary directory of the test.
    :type tmp_path: pathlib.Path
    :return: Session on the temporary database.
    :rtype: collections.abc.Iterator[sqlalchemy.orm.Session]
    """
    engine: Engine = create_engine(f'sqlite:///{tmp_path / "missing.sqlite"}', isolation_level='AUTOCOMMIT')
    db.metadata.create_all(engine)
    with Session(engine) as session:
        monkeypatch.setattr(state, 'database', session)
        session.execute(insert(db.TableLanguagesProfiles).values(profileId=1, name='English', items='[]'))
        session.execute(insert(db.TableMovies).values(
            radarrId=7, profileId=1, path='/movie.mkv', title='Movie', tmdbId='7',
        ))
        yield session
    engine.dispose()


def _store(languages: list[str]) -> None:
    """
    Save missing languages the way the indexers do.

    :param languages: Missing languages.
    :type languages: list[str]
    :return: None
    :rtype: None
    """
    state.store_missing_subtitles(db.TableMovies.__table__, 'radarrId', 'movie', 7, languages)


def _refresh(languages: list[str]) -> None:
    """
    Save missing languages through the full wanted state refresh.

    :param languages: Missing languages.
    :type languages: list[str]
    :return: None
    :rtype: None
    """
    state.refresh_wanted_search_state('movie', 7, languages)


def _seed(session: Session, language: str, missing_since: float | None) -> None:
    """
    Insert a missing language row.

    :param session: Database session.
    :type session: sqlalchemy.orm.Session
    :param language: Missing language.
    :type language: str
    :param missing_since: Stored timestamp.
    :type missing_since: float | None
    :return: None
    :rtype: None
    """
    session.execute(insert(db.TableMissingSubtitles).values(
        media_type='movie', media_id=7, language=language, missingSince=missing_since,
    ))


def _rows(session: Session) -> dict[str, float | None]:
    """
    Read the stored timestamp of each missing language.

    :param session: Database session.
    :type session: sqlalchemy.orm.Session
    :return: Timestamp by language, in row order.
    :rtype: dict[str, float | None]
    """
    table = db.TableMissingSubtitles
    return dict(session.execute(select(table.language, table.missingSince).order_by(table.id)).tuples().all())


@pytest.mark.parametrize('save', [_store, _refresh])
def test_kept_language_keeps_timestamp_and_new_language_gets_now(
    session: Session, save: Callable[[list[str]], None],
) -> None:
    """A changed language list keeps old timestamps and dates the added language."""
    _seed(session, 'en', 100.0)
    _seed(session, 'de', 200.0)
    before = datetime.timestamp(datetime.now())

    save(['fr', 'en'])

    rows = _rows(session)
    assert list(rows) == ['fr', 'en']
    assert rows['en'] == 100.0
    assert before <= rows['fr'] <= datetime.timestamp(datetime.now())


@pytest.mark.parametrize('save', [_store, _refresh])
def test_language_missing_again_restarts(session: Session, save: Callable[[list[str]], None]) -> None:
    """A language which stopped being missing does not get its old timestamp back."""
    _seed(session, 'en', 100.0)
    save([])
    assert _rows(session) == {}

    before = datetime.timestamp(datetime.now())
    save(['en'])

    assert _rows(session)['en'] >= before


@pytest.mark.parametrize('save', [_store, _refresh])
@pytest.mark.parametrize('languages', [['en', 'fr'], ['en', 'fr', 'de']])
def test_row_without_timestamp_is_filled(
    session: Session, save: Callable[[list[str]], None], languages: list[str],
) -> None:
    """A NULL timestamp is replaced, whether or not the language list changed."""
    _seed(session, 'en', None)
    _seed(session, 'fr', 100.0)
    before = datetime.timestamp(datetime.now())

    save(languages)

    rows = _rows(session)
    assert rows['en'] >= before
    assert rows['fr'] == 100.0
