"""
Workflow fields of the history APIs (api.workflow_history and the episodes, movies and sports history endpoints).

Every test runs on SQLite in memory. The same tests also run on PostgreSQL when BAZARR_TEST_POSTGRES_URL points at a
throwaway PostgreSQL database; each test then uses its own schema and drops it afterwards. The database of the
application is replaced: no test reads or writes the real one.
"""
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app import database as db
from subtitles.workflows.model import DEFAULT_WORKFLOW_ID

# The fixture gives an empty SQLite or PostgreSQL database with the application schema.
from test_workflow_repository import engine  # noqa: F401

CUSTOM_ID = 3
INVALID_ID = 4
DELETED_ID = 99

#: description of the history row, stored workflowId and workflowAttempt, expected name and attempt.
CASES: list[tuple[str, int | None, str | None, str | None, dict[str, str] | None]] = [
    ("before the feature", None, None, None, None),
    ("default", DEFAULT_WORKFLOW_ID, '{"id": "providers", "source": "providers"}', "Default workflow",
     {"id": "providers", "source": "providers"}),
    ("custom", CUSTOM_ID, '{"id": "a2", "source": "whisper"}', "Anime", {"id": "a2", "source": "whisper"}),
    ("manual pick", CUSTOM_ID, None, "Anime", None),
    ("invalid definition", INVALID_ID, None, "Broken", None),
    ("deleted", DELETED_ID, '{"id": "a1", "source": "embedded"}', None, {"id": "a1", "source": "embedded"}),
    ("empty", CUSTOM_ID, "", "Anime", None),
    ("not json", CUSTOM_ID, "{a1", "Anime", None),
    ("not an object", CUSTOM_ID, '["a1", "providers"]', "Anime", None),
    ("missing source", CUSTOM_ID, '{"id": "a1"}', "Anime", None),
    ("wrong type", CUSTOM_ID, '{"id": 1, "source": "providers"}', "Anime", None),
]

ENDPOINTS = ("/api/episodes/history", "/api/movies/history", "/api/sports/history")


@pytest.fixture
def history_database(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:  # noqa: F811
    """
    Fill the database with one episode, movie and sports event, each with one history row per case.

    :param engine: Empty database with the application schema.
    :param monkeypatch: Points every module the endpoints read through at this database, and restores them.
    :return: The session the endpoints use.
    """
    import api.episodes.history as episodes_history
    import api.movies.history as movies_history
    import api.sports.history as sports_history
    import api.workflow_history as workflow_history
    import subtitles.upgrade as upgrade

    session = Session(bind=engine)
    for module in (db, episodes_history, movies_history, sports_history, workflow_history, upgrade):
        monkeypatch.setattr(module, "database", session)
    for module in (episodes_history, movies_history, sports_history):
        monkeypatch.setattr(module, "_language_still_desired", lambda language, profile_id: False)

    session.execute(db.insert(db.TableWorkflows), [
        {"workflowId": workflow_id, "name": name, "definition": "not a definition",
         "created_at_timestamp": datetime.now(), "updated_at_timestamp": datetime.now()}
        for workflow_id, name in ((CUSTOM_ID, "Anime"), (INVALID_ID, "Broken"))
    ])
    session.execute(db.insert(db.TableShows).values(sonarrSeriesId=1, title="Show", path="/tv/show", tags="[]"))
    session.execute(db.insert(db.TableEpisodes).values(
        sonarrEpisodeId=1, sonarrSeriesId=1, path="/tv/show/ep.mkv", season=1, episode=1, title="Pilot",
        monitored="True"))
    session.execute(db.insert(db.TableMovies).values(
        radarrId=1, tmdbId="1", title="Movie", path="/movies/movie.mkv", tags="[]", monitored="True"))
    session.execute(db.insert(db.TableSportsLeagues).values(
        sportarrLeagueId=1, title="UFC", sortTitle="UFC", path="/sports/ufc", tags="[]", monitored="True"))
    session.execute(db.insert(db.TableSportsEvents).values(
        id=1, sportarrLeagueId=1, sportarrEventId=1, partNumber=0, title="UFC 300", path="/sports/ufc/300.mkv",
        season=2026, episode=1, monitored="True"))

    targets = ((db.TableHistory, {"sonarrSeriesId": 1, "sonarrEpisodeId": 1}),
               (db.TableHistoryMovie, {"radarrId": 1}),
               (db.TableHistorySports, {"sportarrLeagueId": 1, "sportsEventId": 1}))
    for table, media in targets:
        for index, (description, workflow_id, attempt, _, _) in enumerate(CASES):
            session.execute(db.insert(table).values(
                action=1, description=description, language="en", provider="provider", score=200, score_out_of=360,
                timestamp=datetime.now() - timedelta(minutes=index), workflowId=workflow_id,
                workflowAttempt=attempt, **media))
    session.commit()
    try:
        yield session
    finally:
        session.close()


def _get(api_client: Any, api_key: str, path: str) -> list[dict[str, Any]]:
    """
    Request a history endpoint.

    :param api_client: Test client of the API.
    :param api_key: Key the client is configured with.
    :param path: Endpoint and query string.
    :return: The history rows.
    """
    response = api_client.get(path, headers={"X-API-KEY": api_key})

    assert response.status_code == 200
    return response.json["data"]


@pytest.mark.parametrize("path", ENDPOINTS)
def test_history_rows_expose_the_workflow(api_client: Any, api_key: str, history_database: Session,
                                          path: str) -> None:
    rows = {row["description"]: row for row in _get(api_client, api_key, path)}

    assert len(rows) == len(CASES)
    for description, workflow_id, _, name, attempt in CASES:
        row = rows[description]
        assert (row["workflowId"], row["workflowName"], row["workflowAttempt"]) == (workflow_id, name, attempt), \
            description
    # The fields that were there before are unchanged.
    row = rows["custom"]
    assert (row["action"], row["provider"], row["score"], row["language"]["code2"]) == (1, "provider", "55.56%", "en")


@pytest.mark.parametrize("path", ENDPOINTS)
def test_workflow_names_are_read_once_per_request(api_client: Any, api_key: str, history_database: Session,
                                                  path: str) -> None:
    statements: list[str] = []

    def record(connection: Any, cursor: Any, statement: str, *args: Any) -> None:
        """
        Keep the statements that read the workflows.

        :param connection: Unused.
        :param cursor: Unused.
        :param statement: SQL about to run.
        :param args: Unused.
        """
        if "table_workflows" in statement:
            statements.append(statement)

    event.listen(history_database.get_bind(), "before_cursor_execute", record)
    try:
        rows = _get(api_client, api_key, path)
    finally:
        event.remove(history_database.get_bind(), "before_cursor_execute", record)

    assert len(rows) == len(CASES)
    assert len(statements) == 1


@pytest.mark.parametrize("path", ENDPOINTS)
def test_history_page_without_rows(api_client: Any, api_key: str, history_database: Session, path: str) -> None:
    assert _get(api_client, api_key, f"{path}?start=1000&length=10") == []
