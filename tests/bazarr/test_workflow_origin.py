# coding=utf-8
"""
Every caller of ``generate_subtitles`` hands its origin to the workflow engine (workflow plan, task R1).

The entry points and the replaced boundaries are those of the acquisition characterisation tests. Only the engine
is replaced on top of them, to record the origin it receives.
"""
import inspect
import json
from types import SimpleNamespace
from typing import Any, Callable, Iterator

import pytest

from test_workflow_char_acquisition import (  # noqa: F401
    Harness, _episode_manual, _episode_search_missing, _event_manual, _event_search_missing,
    _league_search_missing, _movie_manual, _movie_search_missing, _radarr_webhook, _seed, _series_search_missing,
    _sonarr_webhook, _wanted_movies, _wanted_series, _wanted_sports, harness)


@pytest.fixture(autouse=True)
def _fresh_profile_cache() -> Iterator[None]:
    """Keep the languages profiles cached while these tests run from reaching other tests.

    :return: fixture generator.
    """
    yield
    from app.database import update_profile_id_list

    update_profile_id_list.invalidate()


def _spy_origins(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace the engine search by a recorder of the origin it receives.

    :param monkeypatch: pytest monkeypatch.
    :return: the list the origins are appended to.
    """
    from subtitles.workflows import engine

    origins = []

    def run_download(*args: Any, **kwargs: Any) -> Any:
        origins.append(kwargs["origin"])
        return iter(())

    monkeypatch.setattr(engine, "run_download", run_download)
    return origins


def _plex_play(h: Harness, metadata: dict) -> None:
    """Post a Plex playback webhook.

    :param h: harness.
    :param metadata: ``Metadata`` of the payload.
    :return: None
    """
    client = h.request.getfixturevalue("api_client")
    api_key = h.request.getfixturevalue("api_key")
    response = client.post("/api/webhooks/plex", headers={"X-API-KEY": api_key},
                           data={"payload": json.dumps({"event": "media.play", "Metadata": metadata})})
    assert response.status_code == 200, response.get_data(as_text=True)


def _plex_episode(h: Harness) -> None:
    from app.database import TableEpisodes

    h.session.query(TableEpisodes).filter_by(sonarrEpisodeId=17).update({"tvdbId": 99})
    _plex_play(h, {"type": "episode", "parentIndex": 1, "index": 1, "Guid": [{"id": "tvdb://99"}]})


def _plex_movie(h: Harness) -> None:
    _plex_play(h, {"type": "movie", "Guid": [{"id": "imdb://tt3"}]})


def _blacklist(h: Harness, url: str, media_type: str, module_name: str, log_name: str) -> None:
    """Blacklist the current subtitle of the seeded media, which searches a new one.

    :param h: harness.
    :param url: blacklist endpoint with its media ids.
    :param media_type: seeded media type.
    :param module_name: module of the endpoint.
    :param log_name: name of its blacklist logger.
    :return: None
    """
    module = __import__(module_name, fromlist=["delete_subtitles"])
    h.monkeypatch.setattr(module, "delete_subtitles", lambda **kwargs: True)
    h.monkeypatch.setattr(module, log_name, lambda **kwargs: None)
    client = h.request.getfixturevalue("api_client")
    api_key = h.request.getfixturevalue("api_key")
    response = client.post(url, headers={"X-API-KEY": api_key},
                           data={"provider": "provider", "subs_id": "1", "language": "fr",
                                 "subtitles_path": h.media[media_type].current})
    assert response.status_code == 200, response.get_data(as_text=True)


def _episode_blacklist(h: Harness) -> None:
    _blacklist(h, "/api/episodes/blacklist?seriesid=3&episodeid=17", "series", "api.episodes.blacklist",
               "blacklist_log")


def _movie_blacklist(h: Harness) -> None:
    _blacklist(h, "/api/movies/blacklist?radarrid=7", "movie", "api.movies.blacklist", "blacklist_log_movie")


def _event_blacklist(h: Harness) -> None:
    _blacklist(h, "/api/sports/blacklist?leagueid=5&eventid=11", "sports", "api.sports.blacklist",
               "blacklist_log_sports")


ENTRY_POINTS = [
    pytest.param("series", _wanted_series, "scheduled", id="series-wanted"),
    pytest.param("movie", _wanted_movies, "scheduled", id="movie-wanted"),
    pytest.param("sports", _wanted_sports, "scheduled", id="sports-wanted"),
    pytest.param("series", _sonarr_webhook, "import_webhook", id="sonarr-webhook"),
    pytest.param("movie", _radarr_webhook, "import_webhook", id="radarr-webhook"),
    pytest.param("series", _plex_episode, "import_webhook", id="plex-episode"),
    pytest.param("movie", _plex_movie, "import_webhook", id="plex-movie"),
    pytest.param("series", _series_search_missing, "manual_series", id="series-search-missing"),
    pytest.param("sports", _league_search_missing, "manual_series", id="league-search-missing"),
    pytest.param("series", _episode_search_missing, "manual_item", id="episode-search-missing"),
    pytest.param("movie", _movie_search_missing, "manual_item", id="movie-search-missing"),
    pytest.param("sports", _event_search_missing, "manual_item", id="event-search-missing"),
    pytest.param("series", _episode_manual, "manual_item", id="episode-one-language"),
    pytest.param("movie", _movie_manual, "manual_item", id="movie-one-language"),
    pytest.param("sports", _event_manual, "manual_item", id="event-one-language"),
    pytest.param("series", _episode_blacklist, "manual_item", id="episode-blacklist"),
    pytest.param("movie", _movie_blacklist, "manual_item", id="movie-blacklist"),
    pytest.param("sports", _event_blacklist, "manual_item", id="event-blacklist"),
]


@pytest.mark.parametrize("media_type, entry_point, expected_origin", ENTRY_POINTS)
def test_entry_point_origin_reaches_the_engine(harness, monkeypatch, media_type, entry_point, expected_origin):
    harness.monkeypatch = monkeypatch
    media = _seed(harness, media_type, upgradable=entry_point.__name__.endswith("blacklist"))
    harness.media[media_type] = media
    origins = _spy_origins(monkeypatch)

    entry_point(harness)

    assert origins == [expected_origin]


@pytest.mark.parametrize("module_name, function_name", [
    ("subtitles.mass_download.series", "episode_download_subtitles"),
    ("subtitles.mass_download.movies", "movies_download_subtitles"),
    ("subtitles.mass_download.sports", "sports_event_download_subtitles"),
])
def test_origin_survives_the_job_queue(monkeypatch, module_name, function_name):
    module = __import__(module_name, fromlist=[function_name])
    function = getattr(module, function_name)
    queued = []
    monkeypatch.setattr(module, "database", SimpleNamespace(scalar=lambda *args: "Title"))
    monkeypatch.setattr(module.jobs_queue, "feed_jobs_pending_queue", lambda **kwargs: queued.append(kwargs) or 1)

    function(no=1, origin="import_webhook")

    assert queued[0]["kwargs"]["origin"] == "import_webhook"
    inspect.signature(function).bind(**dict(queued[0]["kwargs"], job_id=1))


def _capture_jobs(monkeypatch: pytest.MonkeyPatch, module: Any) -> list[dict]:
    """Replace the job queue of a sync module by a recorder.

    :param monkeypatch: pytest monkeypatch.
    :param module: sync module.
    :return: the list the queued jobs are appended to.
    """
    queued = []
    monkeypatch.setattr(module, "jobs_queue",
                        SimpleNamespace(feed_jobs_pending_queue=lambda **kwargs: queued.append(kwargs)))
    monkeypatch.setattr(module, "database",
                        SimpleNamespace(execute=lambda *args, **kwargs: SimpleNamespace(first=lambda: None)))
    monkeypatch.setattr(module, "event_stream", lambda **kwargs: None)
    monkeypatch.setattr(module.os.path, "exists", lambda path: True)
    return queued


def _assert_queued_import_sync(queued: list[dict], download: Callable) -> None:
    """Check the queued download job carries the origin and matches the download function.

    :param queued: captured jobs.
    :param download: job function.
    :return: None
    """
    assert [job["func"] for job in queued] == [download.__name__]
    assert queued[0]["kwargs"]["origin"] == "import_sync"
    inspect.signature(download).bind(**dict(queued[0]["kwargs"], job_id=1))


def test_sonarr_sync_queues_import_sync(monkeypatch):
    import sonarr.sync.episodes as module
    from subtitles.mass_download.series import episode_download_subtitles

    episode = {"sonarrEpisodeId": 17, "sonarrSeriesId": 3, "path": "/tv/e.mkv", "season": 1, "episode": 1,
               "title": "Pilot"}
    queued = _capture_jobs(monkeypatch, module)
    results = iter([None, ["Show"]])  # no existing episode, then the series title
    monkeypatch.setattr(module, "database", SimpleNamespace(
        execute=lambda *args, **kwargs: SimpleNamespace(first=lambda: next(results))))
    monkeypatch.setattr(module, "get_episodes_from_sonarr_api", lambda **kwargs: {"id": 17})
    monkeypatch.setattr(module, "episodeParser", lambda data: dict(episode))
    monkeypatch.setattr(module, "store_subtitles", lambda *args: None)
    monkeypatch.setattr(module, "_is_there_missing_subtitles", lambda **kwargs: True)

    module.sync_one_episode(17, is_signalr=True)

    _assert_queued_import_sync(queued, episode_download_subtitles)


def test_radarr_sync_queues_import_sync(monkeypatch):
    import radarr.sync.movies as module
    from subtitles.mass_download.movies import movies_download_subtitles

    movie = {"radarrId": 7, "path": "/movies/m.mkv", "title": "Movie", "year": "2024"}
    queued = _capture_jobs(monkeypatch, module)
    monkeypatch.setattr(module.settings.general, "movie_default_enabled", False)
    monkeypatch.setattr(module, "get_profile_list", lambda: [])
    monkeypatch.setattr(module, "get_tags", lambda: [])
    monkeypatch.setattr(module, "get_language_profiles", lambda: [])
    monkeypatch.setattr(module, "get_movies_from_radarr_api", lambda **kwargs: {"id": 7, "hasFile": True})
    monkeypatch.setattr(module, "movieParser", lambda *args, **kwargs: dict(movie))
    monkeypatch.setattr(module, "store_subtitles_movie", lambda *args: None)
    monkeypatch.setattr(module, "_is_there_missing_subtitles", lambda **kwargs: True)

    module.update_one_movie(7, "updated", is_signalr=True)

    _assert_queued_import_sync(queued, movies_download_subtitles)
