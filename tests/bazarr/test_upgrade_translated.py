"""
Upgrade of subtitles translated by a subtitle workflow, and the matching flag of the history APIs.

Every test runs on SQLite in memory. The same tests also run on PostgreSQL when BAZARR_TEST_POSTGRES_URL points at a
throwaway PostgreSQL database; each test then uses its own schema and drops it afterwards.
"""
import importlib
from collections.abc import Iterator
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from subliminal_patch.score import MAX_SCORES

import app.database as db
import subtitles.upgrade as upgrade
from app.config import settings

from test_workflow_repository import engine  # noqa: F401

VIDEO_PATH = "/media/video.mkv"
TRANSLATED_PATH = "/media/video.fr.srt"
# Indexed before the translation in path order, as a kept translation source is.
SOURCE_PATH = "/media/video.en.srt"
SERIES_ID, EPISODE_ID, MOVIE_ID, LEAGUE_ID, EVENT_ID = 3, 17, 7, 5, 11

MEDIA = {
    "series": SimpleNamespace(
        history=db.TableHistory, ids={"sonarrSeriesId": SERIES_ID, "sonarrEpisodeId": EPISODE_ID},
        query="get_upgradable_episode_subtitles", job="upgrade_episodes_subtitles", max_score="episode",
        minimum="minimum_score", api="/api/episodes/history", api_module="api.episodes.history"),
    "movie": SimpleNamespace(
        history=db.TableHistoryMovie, ids={"radarrId": MOVIE_ID},
        query="get_upgradable_movies_subtitles", job="upgrade_movies_subtitles", max_score="movie",
        minimum="minimum_score_movie", api="/api/movies/history", api_module="api.movies.history"),
    "sports": SimpleNamespace(
        history=db.TableHistorySports, ids={"sportsEventId": EVENT_ID, "sportarrLeagueId": LEAGUE_ID},
        query="get_upgradable_sports_subtitles", job="upgrade_sports_subtitles", max_score="episode",
        minimum="minimum_score_sports", api="/api/sports/history", api_module="api.sports.history"),
}


def _add(session: Session, *rows: Any) -> None:
    """
    Insert rows one at a time, so parents exist before the rows that reference them.

    :param session: Session on the test database.
    :param rows: Model instances.
    :return: None
    """
    for row in rows:
        session.add(row)
        session.commit()


@pytest.fixture(params=list(MEDIA))
def media(request: pytest.FixtureRequest, engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:  # noqa: F811
    """
    One media item with an indexed translated subtitle and its kept source, on the test database.

    :param request: Selects series, movie or sports.
    :param engine: The test database.
    :param monkeypatch: Restores the patched attributes afterwards.
    :return: The description of the media type, with the session and a way to add history rows.
    """
    kind = MEDIA[request.param]
    values = {"upgrade_subs": True, "days_to_upgrade_subs": 7, "upgrade_manual": False, "minimum_score": 90,
              "minimum_score_movie": 70, "minimum_score_sports": 90}
    for name, value in values.items():
        monkeypatch.setattr(settings.general, name, value)
    # An earlier test can leave the cached profile list empty.
    db.update_profile_id_list.invalidate()

    with Session(engine) as session:
        _add(session, db.TableLanguagesProfiles(profileId=1, name="French", items="[]"))
        if request.param == "series":
            _add(session,
                 db.TableShows(sonarrSeriesId=SERIES_ID, title="Series", path="/media", profileId=1, tags="[]"),
                 db.TableEpisodes(sonarrSeriesId=SERIES_ID, sonarrEpisodeId=EPISODE_ID, title="Pilot",
                                  path=VIDEO_PATH, season=1, episode=1, monitored="True"))
            subtitles = [db.TableEpisodesSubtitles(language=code, hi=False, forced=False, path=path,
                                                   sonarrSeriesId=SERIES_ID, sonarrEpisodeId=EPISODE_ID)
                         for code, path in (("en", SOURCE_PATH), ("fr", TRANSLATED_PATH))]
        elif request.param == "movie":
            _add(session, db.TableMovies(radarrId=MOVIE_ID, tmdbId="7", title="Movie", path=VIDEO_PATH, profileId=1,
                                         tags="[]", monitored="True"))
            subtitles = [db.TableMoviesSubtitles(language=code, hi=False, forced=False, path=path, radarrId=MOVIE_ID)
                         for code, path in (("en", SOURCE_PATH), ("fr", TRANSLATED_PATH))]
        else:
            _add(session,
                 db.TableSportsLeagues(sportarrLeagueId=LEAGUE_ID, title="League", path="/media", profileId=1,
                                       tags="[]"),
                 db.TableSportsEvents(id=EVENT_ID, sportarrEventId=300, sportarrLeagueId=LEAGUE_ID, season=2026,
                                      episode=1, partNumber=0, title="Event", path=VIDEO_PATH, monitored="True"))
            subtitles = [db.TableSportsEventsSubtitles(language=code, hi=False, forced=False, path=path,
                                                       sportsEventId=EVENT_ID, sportarrLeagueId=LEAGUE_ID)
                         for code, path in (("en", SOURCE_PATH), ("fr", TRANSLATED_PATH))]
        _add(session, *subtitles)

        monkeypatch.setattr(upgrade, "database", session)
        monkeypatch.setattr(upgrade, "get_exclusion_clause", lambda media_type: [])
        monkeypatch.setattr(upgrade, "get_profiles_list",
                            lambda *args, **kwargs: {"items": [{"language": "fr", "forced": "False", "hi": "False"}]})
        maximum = MAX_SCORES[kind.max_score]

        def history(age: int = 0, **columns: Any) -> int:
            """
            Add a history row, by default a workflow translation scored 50 percent.

            :param age: Age of the row in hours.
            :param columns: Columns replacing the defaults.
            :return: The history id.
            """
            row = dict(kind.ids, action=6, description="Translated", language="fr", score=maximum // 2,
                       score_out_of=maximum, subtitles_path=TRANSLATED_PATH, video_path=VIDEO_PATH,
                       workflowId=65535, timestamp=datetime.now() - timedelta(hours=age))
            row.update(columns)
            entry = kind.history(**row)
            _add(session, entry)
            return entry.id

        yield SimpleNamespace(kind=kind, name=request.param, session=session, history=history, maximum=maximum)


def _upgradable(media: Any) -> dict[int, int | None]:
    """
    Run the upgrade query of the media type.

    :param media: The media fixture.
    :return: Upgradable history ids.
    """
    return getattr(upgrade, media.kind.query)()


@pytest.mark.parametrize("upgrade_manual", [False, True])
def test_workflow_translation_is_upgradable(media: Any, upgrade_manual: bool,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings.general, "upgrade_manual", upgrade_manual)
    history_id = media.history()

    assert _upgradable(media) == {history_id: None}


@pytest.mark.parametrize("upgrade_manual", [False, True])
def test_manual_translation_follows_the_manual_upgrade_setting(media: Any, upgrade_manual: bool,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings.general, "upgrade_manual", upgrade_manual)
    history_id = media.history(workflowId=None)

    assert _upgradable(media) == ({history_id: None} if upgrade_manual else {})


@pytest.mark.parametrize("action", [2, 4])
def test_other_manual_actions_with_a_workflow_stay_manual(media: Any, action: int) -> None:
    media.history(action=action)

    assert _upgradable(media) == {}


def test_workflow_translation_is_the_latest_row_after_an_older_download(media: Any) -> None:
    media.history(age=2, action=1, workflowId=None)
    translated_id = media.history()

    assert _upgradable(media) == {translated_id: None}


def test_translation_scored_near_the_maximum_is_not_upgradable(media: Any) -> None:
    # What translator.default_score at 100 stores.
    media.history(score=media.maximum)

    assert _upgradable(media) == {}


def test_translation_outside_the_upgrade_window_is_not_upgradable(media: Any) -> None:
    media.history(age=24 * 8)

    assert _upgradable(media) == {}


@pytest.mark.parametrize("manual_action", [2, 4, 6, 7])
@pytest.mark.parametrize("upgrade_manual", [False, True])
def test_later_manual_replacement_protects_the_file(media: Any, manual_action: int, upgrade_manual: bool,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings.general, "upgrade_manual", upgrade_manual)
    automatic_id = media.history(age=2, action=1, workflowId=None)
    manual_id = media.history(action=manual_action, workflowId=None)

    # With manual actions upgraded, the replacement is itself upgraded; an extraction never is, and does not protect.
    expected: dict[int, None] = {}
    if upgrade_manual:
        expected = {automatic_id if manual_action == 7 else manual_id: None}

    assert _upgradable(media) == expected


def test_later_workflow_translation_is_the_one_upgraded(media: Any) -> None:
    media.history(age=2, action=1, workflowId=None)
    translation_id = media.history(action=6)

    assert _upgradable(media) == {translation_id: None}


@pytest.mark.parametrize("upgrade_manual", [False, True])
def test_later_workflow_extraction_protects_the_file(media: Any, upgrade_manual: bool,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    # A workflow only extracts to a free name, so the earlier download is gone: never upgrade over the track.
    monkeypatch.setattr(settings.general, "upgrade_manual", upgrade_manual)
    media.history(age=2, action=1, workflowId=None)
    media.history(action=7)

    assert _upgradable(media) == {}


def test_download_after_a_manual_replacement_is_upgradable_again(media: Any) -> None:
    media.history(age=2, action=2, workflowId=None)
    download_id = media.history(action=1, workflowId=None)

    assert _upgradable(media) == {download_id: None}


def test_deleted_translation_is_not_upgradable(media: Any) -> None:
    media.history(age=2)
    media.history(action=0, workflowId=None)

    assert _upgradable(media) == {}


def test_upgrade_job_searches_again_for_a_translation(media: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    media.history()
    searches: list[tuple[tuple, dict]] = []
    job = SimpleNamespace(cancel_event=SimpleNamespace(is_set=lambda: False))
    monkeypatch.setattr(upgrade, "get_providers", lambda: ["provider"])
    monkeypatch.setattr(upgrade, "get_audio_profile_languages", lambda audio_language: [])
    monkeypatch.setattr(upgrade, "generate_subtitles",
                        lambda *args, **kwargs: searches.append((args, kwargs)) or [])
    monkeypatch.setattr(upgrade.jobs_queue, "get_job", lambda job_id: job)
    monkeypatch.setattr(upgrade.jobs_queue, "update_job_progress", lambda *args, **kwargs: None)
    monkeypatch.setattr(upgrade.jobs_queue, "update_job_name", lambda *args, **kwargs: None)
    for name in ("path_replace", "path_replace_movie", "path_replace_sports"):
        monkeypatch.setattr(upgrade.path_mappings, name, lambda path: path)

    getattr(upgrade, media.kind.job)(job_id=1)

    assert len(searches) == 1
    args, kwargs = searches[0]
    assert args[1] == [("fr", "False", "False")]
    assert kwargs["previous_subtitles_to_delete"] == TRANSLATED_PATH
    # The normal minimum score is above the translation score, so it is the one a provider has to beat.
    assert kwargs["forced_minimum_score"] == round(getattr(settings.general, media.kind.minimum) * media.maximum / 100)


@pytest.mark.parametrize("workflow_id,expected", [(65535, True), (None, False)])
def test_history_api_flag_agrees_with_the_upgrade_job(media: Any, workflow_id: int | None, expected: bool,
                                                      api_client: Any, api_key: str,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    history_id = media.history(workflowId=workflow_id)
    module = importlib.import_module(media.kind.api_module)
    monkeypatch.setattr(module, "database", media.session)
    monkeypatch.setattr(module, "_language_still_desired", lambda language, profile_id: True)
    monkeypatch.setattr(db, "database", media.session)

    response = api_client.get(media.kind.api, headers={"X-API-KEY": api_key})

    assert response.status_code == 200
    assert [row["upgradable"] for row in response.json["data"]] == [expected]
    assert (history_id in _upgradable(media)) is expected


def test_history_api_does_not_flag_a_translation_removed_from_disk(media: Any, api_client: Any, api_key: str,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    media.history(subtitles_path="/media/gone.fr.srt")
    module = importlib.import_module(media.kind.api_module)
    monkeypatch.setattr(module, "database", media.session)
    monkeypatch.setattr(module, "_language_still_desired", lambda language, profile_id: True)
    monkeypatch.setattr(db, "database", media.session)

    response = api_client.get(media.kind.api, headers={"X-API-KEY": api_key})

    assert [row["upgradable"] for row in response.json["data"]] == [False]


def test_translation_whose_workflow_would_not_search_is_not_upgradable(
        media: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    media.history()
    asked: list[tuple] = []

    def searches(media_type: str, media_id: int, code2: str) -> bool:
        asked.append((media_type, media_id, code2))
        return False

    monkeypatch.setattr(upgrade, "upgrade_searches", searches)

    assert _upgradable(media) == {}
    media_id = {"series": EPISODE_ID, "movie": MOVIE_ID, "sports": EVENT_ID}[media.name]
    assert asked == [(media.name, media_id, "fr")]
