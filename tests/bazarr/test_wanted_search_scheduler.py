import sqlite3
from functools import partial
from unittest.mock import Mock

import pytest
from sqlalchemy import select

import subtitles.wanted_state as wanted_state


def _no_exclusions(media_type):
    return []


def _single_provider_list():
    return ["provider"]


def _empty_provider_list():
    return []


def _capture_wanted_download_subtitles(calls, item_id, **kwargs):
    calls.append(item_id)


@pytest.mark.parametrize("kind", ["movies", "series"])
def test_scheduled_search_uses_normalized_due_rows(
    monkeypatch,
    wanted_module,
    row_factory,
    jobs_queue_factory,
    wanted_search_job,
    kind,
):
    searched = []
    row = row_factory(missing_languages=["en"], failed_attempts=[])
    wanted_download_subtitles = partial(_capture_wanted_download_subtitles, searched)

    if kind == "movies":
        monkeypatch.setattr(wanted_module, "wanted_download_subtitles_movie", wanted_download_subtitles)
    else:
        monkeypatch.setattr(wanted_module, "wanted_download_subtitles", wanted_download_subtitles)

    monkeypatch.setattr(wanted_module, "jobs_queue", jobs_queue_factory())
    monkeypatch.setattr(wanted_module, "get_exclusion_clause", _no_exclusions)
    monkeypatch.setattr(wanted_module, "get_providers", _single_provider_list)

    wanted_search_job(job_id="job")

    key = row.radarrId if kind == "movies" else row.sonarrEpisodeId
    assert searched == [key]


@pytest.mark.parametrize("kind", ["movies", "series"])
def test_wanted_download_rechecks_batched_due_languages(monkeypatch, wanted_module, row_factory, kind):
    item = row_factory(missing_languages=["en"], failed_attempts=[])
    provider_searches = []

    monkeypatch.setattr(
        wanted_module,
        "get_due_missing_languages_map",
        lambda media_type, media_ids, adaptive_search_policy=None: {media_ids[0]: []},
    )
    monkeypatch.setattr(
        wanted_module,
        "generate_subtitles",
        lambda *args, **kwargs: provider_searches.append(args) or iter(()),
    )

    if kind == "movies":
        wanted_module._wanted_movie(item, ["provider"], due_languages=["en"], adaptive_search_policy={})
    else:
        wanted_module._wanted_episode(item, ["provider"], due_languages=["en"], adaptive_search_policy={})

    assert provider_searches == []


@pytest.mark.skipif(not hasattr(sqlite3.Connection, "setlimit"), reason="requires SQLite connection limits")
@pytest.mark.parametrize("kind", ["movies", "series"])
def test_scheduled_search_bounds_detail_queries_for_legacy_sqlite(
    kind,
    monkeypatch,
    wanted_module,
    row_factory,
    jobs_queue_factory,
    transactional_connection,
):
    raw_connection = transactional_connection.connection.driver_connection
    previous_limit = raw_connection.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)
    raw_connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 999)

    for media_id in range(1, 1001):
        overrides = {"radarrId": media_id} if kind == "movies" else {
            "sonarrEpisodeId": media_id,
            "episode": media_id,
        }
        row_factory(**overrides, missing_languages=["en"], failed_attempts=[])

    monkeypatch.setattr(wanted_module, "jobs_queue", jobs_queue_factory())
    monkeypatch.setattr(wanted_module, "get_exclusion_clause", _no_exclusions)
    monkeypatch.setattr(wanted_module, "get_providers", _empty_provider_list)

    try:
        if kind == "movies":
            wanted_module._run_wanted_search_missing_subtitles_movies("job", {})
        else:
            wanted_module._run_wanted_search_missing_subtitles_series("job", {})
    finally:
        raw_connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, previous_limit)


@pytest.mark.parametrize("kind", ["movies", "series"])
def test_scheduled_search_filters_excluded_media_before_pagination(
    kind, monkeypatch, wanted_module, row_factory, jobs_queue_factory, wanted_search_job
):
    table = wanted_module.TableMovies if kind == "movies" else wanted_module.TableEpisodes
    searched = []
    batches = []
    key = "radarrId" if kind == "movies" else "sonarrEpisodeId"
    for media_id in range(1, 302):
        overrides = {"radarrId": media_id} if kind == "movies" else {
            "sonarrEpisodeId": media_id,
            "episode": media_id,
        }
        row_factory(**overrides, missing_languages=["en"], failed_attempts=[], monitored=media_id == 301)

    monkeypatch.setattr(wanted_module, "jobs_queue", jobs_queue_factory())
    monkeypatch.setattr(wanted_module, "get_adaptive_search_policy", lambda: None)
    monkeypatch.setattr(wanted_state, "get_adaptive_search_policy", lambda: None)
    monkeypatch.setattr(wanted_module, "get_exclusion_clause", lambda media_type: [table.monitored.is_(True)])
    monkeypatch.setattr(wanted_module, "get_providers", lambda: ["provider"])
    monkeypatch.setattr(
        wanted_module,
        "_movie_needs_wanted_lookup_refresh" if kind == "movies" else "_episode_needs_wanted_lookup_refresh",
        lambda item: False,
    )
    monkeypatch.setattr(
        wanted_module,
        "_wanted_movie" if kind == "movies" else "_wanted_episode",
        lambda item, *args, **kwargs: searched.append(getattr(item, key)),
    )

    original_iterator = wanted_module.iter_due_missing_languages_maps

    def capture_batches(*args, **kwargs):
        for batch in original_iterator(*args, **kwargs):
            batches.extend(batch)
            yield batch

    monkeypatch.setattr(wanted_module, "iter_due_missing_languages_maps", capture_batches)
    wanted_search_job(job_id="job")

    assert searched == [301]
    assert batches == [301]


@pytest.mark.parametrize("kind", ["movies", "series"])
def test_scheduled_search_keeps_each_failure_completion_time(
    kind, monkeypatch, wanted_module, row_factory, jobs_queue_factory, wanted_search_job, wanted_search_tables
):
    from datetime import datetime

    for media_id in range(1, 4):
        overrides = {"radarrId": media_id} if kind == "movies" else {
            "sonarrEpisodeId": media_id,
            "episode": media_id,
        }
        row_factory(**overrides, missing_languages=["en"], failed_attempts=[])

    monkeypatch.setattr(wanted_module, "jobs_queue", jobs_queue_factory())
    monkeypatch.setattr(wanted_module, "get_adaptive_search_policy", lambda: None)
    monkeypatch.setattr(wanted_state, "get_adaptive_search_policy", lambda: None)
    monkeypatch.setattr(wanted_module, "get_exclusion_clause", _no_exclusions)
    monkeypatch.setattr(wanted_module, "get_providers", _single_provider_list)
    monkeypatch.setattr(
        wanted_module,
        "_movie_needs_wanted_lookup_refresh" if kind == "movies" else "_episode_needs_wanted_lookup_refresh",
        lambda item: False,
    )
    clock = [1000.0]
    finished = []

    class Clock:
        timestamp = staticmethod(datetime.timestamp)

        @staticmethod
        def now():
            return datetime.fromtimestamp(clock[0])

    def search(*args, **kwargs):
        kwargs["attempted_languages"].update(args[1])
        clock[0] += 60
        finished.append(clock[0])
        return iter(())

    monkeypatch.setattr(wanted_state, "datetime", Clock)
    monkeypatch.setattr(wanted_module.time, "time", lambda: clock[0])
    monkeypatch.setattr(wanted_module, "generate_subtitles", search)
    wanted_search_job(job_id="job")

    attempts = wanted_search_tables.failed_subtitle_attempts
    persisted = wanted_module.database.execute(
        select(attempts.c.latest_attempt_at).order_by(attempts.c.media_id)
    ).scalars().all()
    assert finished == [1060.0, 1120.0, 1180.0]
    assert persisted == finished


@pytest.mark.parametrize("kind", ["movies", "series"])
def test_wanted_search_reports_throttled_when_all_providers_are_throttled(
    monkeypatch, wanted_module, row_factory, jobs_queue_factory, kind
):
    progress_updates = []

    row_factory()

    monkeypatch.setattr(wanted_module, "jobs_queue", jobs_queue_factory(progress_updates=progress_updates))
    monkeypatch.setattr(wanted_module, "get_exclusion_clause", _no_exclusions)
    monkeypatch.setattr(wanted_module, "get_providers", _empty_provider_list)

    if kind == "movies":
        wanted_module.wanted_search_missing_subtitles_movies(job_id="job")
    else:
        wanted_module.wanted_search_missing_subtitles_series(job_id="job")

    assert progress_updates[-1]["progress_message"] == "All providers throttled"


@pytest.mark.parametrize("kind", ["movies", "series"])
def test_wanted_search_marks_empty_run_complete(monkeypatch, wanted_module, jobs_queue_factory, kind):
    progress_updates = []

    monkeypatch.setattr(wanted_module, "jobs_queue", jobs_queue_factory(progress_updates=progress_updates))
    monkeypatch.setattr(wanted_module, "get_exclusion_clause", _no_exclusions)
    monkeypatch.setattr(wanted_module, "get_providers", _single_provider_list)

    if kind == "movies":
        wanted_module.wanted_search_missing_subtitles_movies(job_id="job")
    else:
        wanted_module.wanted_search_missing_subtitles_series(job_id="job")

    assert any(update.get("progress_value") == "max" for update in progress_updates)
    assert progress_updates[-1]["progress_message"] == "Search completed"


@pytest.mark.parametrize("kind,id_attr", [("movies", "radarrId"), ("series", "sonarrEpisodeId")])
def test_wanted_search_refreshes_provider_availability(
    monkeypatch, wanted_module, row_factory, jobs_queue_factory, kind, id_attr
):
    row_one = row_factory()
    if kind == "movies":
        row_factory(radarrId=20, title="Second")
    else:
        row_factory(sonarrEpisodeId=20, title="Series", episodeTitle="Second", episode=2)

    provider_results = Mock(side_effect=[["provider"], []])
    searches = []
    monkeypatch.setattr(wanted_module, "jobs_queue", jobs_queue_factory())

    monkeypatch.setattr(wanted_module, "get_exclusion_clause", _no_exclusions)
    monkeypatch.setattr(wanted_module, "get_providers", provider_results)
    if kind == "movies":
        monkeypatch.setattr(
            wanted_module,
            "wanted_download_subtitles_movie",
            partial(_capture_wanted_download_subtitles, searches),
        )
        wanted_module.wanted_search_missing_subtitles_movies(job_id="job")
    else:
        monkeypatch.setattr(
            wanted_module,
            "wanted_download_subtitles",
            partial(_capture_wanted_download_subtitles, searches),
        )
        wanted_module.wanted_search_missing_subtitles_series(job_id="job")

    assert searches == [getattr(row_one, id_attr)]


@pytest.mark.parametrize("kind", ["movies", "series"])
def test_wanted_search_completes_with_empty_list(monkeypatch, wanted_module, jobs_queue_factory, kind):
    names = []

    monkeypatch.setattr(wanted_module, "jobs_queue", jobs_queue_factory(names=names))
    monkeypatch.setattr(wanted_module, "get_exclusion_clause", _no_exclusions)
    monkeypatch.setattr(wanted_module, "get_providers", _single_provider_list)

    expected_name = (
        "Searched for missing movies subtitles"
        if kind == "movies"
        else "Searched for missing series subtitles"
    )
    if kind == "movies":
        wanted_module.wanted_search_missing_subtitles_movies(job_id="job")
    else:
        wanted_module.wanted_search_missing_subtitles_series(job_id="job")
    assert names == [expected_name]


@pytest.mark.parametrize("bad_value", [None, "1", "x", 1.5])
def test_wanted_series_scheduled_search_handles_noninteger_episode_numbers(
    monkeypatch, bad_value, wanted_module, jobs_queue_factory, row_factory
):
    searched = []
    progress = []
    row = row_factory(
        sonarrEpisodeId=101,
        sonarrSeriesId=3,
        title="Series",
        season=bad_value,
        episode=bad_value,
        episodeTitle="Pilot",
        monitored=True,
    )

    monkeypatch.setattr(wanted_module, "jobs_queue", jobs_queue_factory(progress_updates=progress))
    monkeypatch.setattr(wanted_module, "wanted_download_subtitles", partial(_capture_wanted_download_subtitles, searched))
    monkeypatch.setattr(wanted_module, "get_exclusion_clause", _no_exclusions)
    monkeypatch.setattr(wanted_module, "get_providers", _single_provider_list)

    wanted_module.wanted_search_missing_subtitles_series(job_id="job")

    assert searched == [101]
    assert any("progress_message" in update for update in progress)


@pytest.mark.parametrize("kind", ["movies", "series"])
def test_completed_failures_are_saved_when_later_search_raises(
    monkeypatch,
    wanted_module,
    wanted_search_job,
    row_factory,
    jobs_queue_factory,
    wanted_search_tables,
    transactional_session,
    kind,
):
    first = row_factory(missing_languages=["en"], failed_attempts=[])
    second = row_factory(
        **({"radarrId": 20} if kind == "movies" else {"sonarrEpisodeId": 20, "episode": 2}),
        missing_languages=["en"],
        failed_attempts=[],
    )
    id_attr = "radarrId" if kind == "movies" else "sonarrEpisodeId"
    media_type = "movie" if kind == "movies" else "series"
    media_table = wanted_module.TableMovies if kind == "movies" else wanted_module.TableEpisodes
    monkeypatch.setattr(
        wanted_state,
        "TableMovies" if kind == "movies" else "TableEpisodes",
        media_table,
    )
    calls = []

    def search(item, *args, **kwargs):
        calls.append(getattr(item, id_attr))
        if getattr(item, id_attr) == getattr(second, id_attr):
            raise RuntimeError("later search failed")
        return ["en"]

    monkeypatch.setattr(wanted_module, "_movie_needs_wanted_lookup_refresh" if kind == "movies"
                        else "_episode_needs_wanted_lookup_refresh", lambda item: False)
    monkeypatch.setattr(wanted_module, "_wanted_movie" if kind == "movies" else "_wanted_episode", search)
    monkeypatch.setattr(wanted_module, "get_exclusion_clause", _no_exclusions)
    monkeypatch.setattr(wanted_module, "get_providers", _single_provider_list)
    monkeypatch.setattr(wanted_module, "jobs_queue", jobs_queue_factory())

    with pytest.raises(RuntimeError, match="later search failed"):
        wanted_search_job(job_id="job")

    assert calls == [getattr(first, id_attr), getattr(second, id_attr)]
    media_id = getattr(first, id_attr)
    attempts = wanted_search_tables.failed_subtitle_attempts
    saved_languages = transactional_session.execute(
        select(attempts.c.language)
        .where(attempts.c.media_type == media_type)
        .where(attempts.c.media_id == media_id)
    ).scalars().all()
    assert saved_languages == ["en"]
    window = transactional_session.execute(
        select(attempts.c.initial_attempt_at, attempts.c.latest_attempt_at)
        .where(attempts.c.media_type == media_type)
        .where(attempts.c.media_id == media_id)
    ).one()
    assert window.initial_attempt_at == window.latest_attempt_at


def _enable_search_without_providers(monkeypatch, enabled=True):
    from app.config import settings

    monkeypatch.setattr(settings.translator, "translate_fallback_enabled", enabled)
    monkeypatch.setattr(settings.general, "use_embedded_subs", True)


@pytest.mark.parametrize("kind,id_attr", [("movies", "radarrId"), ("series", "sonarrEpisodeId")])
def test_wanted_search_goes_on_without_providers_when_a_step_needs_none(
    monkeypatch, wanted_module, row_factory, jobs_queue_factory, wanted_search_job, kind, id_attr
):
    # G5: without a provider, the embedded translation can still run, so the search goes on.
    _enable_search_without_providers(monkeypatch)
    row_one = row_factory()
    if kind == "movies":
        row_two = row_factory(radarrId=20, title="Second")
    else:
        row_two = row_factory(sonarrEpisodeId=20, title="Series", episodeTitle="Second", episode=2)
    searches = []
    progress_updates = []

    monkeypatch.setattr(wanted_module, "jobs_queue", jobs_queue_factory(progress_updates=progress_updates))
    monkeypatch.setattr(wanted_module, "get_exclusion_clause", _no_exclusions)
    monkeypatch.setattr(wanted_module, "get_providers", _empty_provider_list)
    monkeypatch.setattr(wanted_module, "wanted_download_subtitles_movie" if kind == "movies"
                        else "wanted_download_subtitles", partial(_capture_wanted_download_subtitles, searches))

    wanted_search_job(job_id="job")

    assert sorted(searches) == sorted([getattr(row_one, id_attr), getattr(row_two, id_attr)])
    assert progress_updates[-1]["progress_message"] == "Search completed, providers throttled"


@pytest.mark.parametrize("kind", ["movies", "series"])
@pytest.mark.parametrize("engine_attempted", [False, True])
def test_wanted_item_without_providers_records_only_the_searched_languages(
    monkeypatch, wanted_module, row_factory, kind, engine_attempted
):
    _enable_search_without_providers(monkeypatch)
    item = row_factory(missing_languages=["en"], failed_attempts=[])
    recorded = []
    received = []

    def generate(*args, attempted_languages=None, **kwargs):
        received.append(attempted_languages)
        if engine_attempted:
            attempted_languages.add(("en", "False", "False"))
        return iter(())

    monkeypatch.setattr(wanted_module, "generate_subtitles", generate)
    monkeypatch.setattr(wanted_module, "record_failed_subtitle_attempts",
                        lambda media_type, media_id, languages: recorded.append(languages))

    item_id = item.radarrId if kind == "movies" else item.sonarrEpisodeId
    monkeypatch.setattr(wanted_module, "get_due_missing_languages_map",
                        lambda media_type, media_ids, adaptive_search_policy=None: {item_id: ["en"]})

    search = wanted_module._wanted_movie if kind == "movies" else wanted_module._wanted_episode
    search(item, [], due_languages=["en"], adaptive_search_policy=None)

    # Without a provider, the searched languages always come from the engine, never assumed.
    assert len(received) == 1 and isinstance(received[0], set)
    assert recorded == ([["en"]] if engine_attempted else [])


@pytest.mark.parametrize("kind", ["movies", "series"])
def test_wanted_download_without_providers_searches_when_a_step_needs_none(
    monkeypatch, wanted_module, wanted_download_subtitles, row_factory, kind
):
    _enable_search_without_providers(monkeypatch)
    item = row_factory(missing_languages=["en"], failed_attempts=[])
    searches = []
    monkeypatch.setattr(wanted_module, "_movie_needs_wanted_lookup_refresh" if kind == "movies"
                        else "_episode_needs_wanted_lookup_refresh", lambda row: False)
    monkeypatch.setattr(wanted_module, "_wanted_movie" if kind == "movies" else "_wanted_episode",
                        lambda row, providers_list, **kwargs: searches.append(providers_list))
    monkeypatch.setattr(wanted_module, "get_providers", _empty_provider_list)

    wanted_download_subtitles(item.radarrId if kind == "movies" else item.sonarrEpisodeId, job_id="job")

    assert searches == [[]]
