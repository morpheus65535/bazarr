# coding=utf-8
# fmt: off

from typing import cast

import logging
import operator
import time

from functools import reduce

from sqlalchemy import bindparam, func

from utilities.path_mappings import path_mappings
from subtitles.indexer.movies import store_subtitles_movie, list_missing_subtitles_movies
from radarr.history import history_log_movie
from app.notifier import send_notifications_movie
from app.get_providers import get_providers
from app.database import (
    get_exclusion_clause, get_audio_profile_languages, TableMissingSubtitles, TableMovies, TableMoviesSubtitles,
    database, select, get_subtitles,
)
from app.event_handler import event_stream
from app.jobs_queue import jobs_queue, JobCanceled
from app.config import settings

from ..adaptive_searching import AdaptiveSearchPolicy, get_adaptive_search_policy
from subtitles.workflows import finalize
from subtitles.workflows.engine import can_run_without_providers, uses_custom_workflow
from ..download import generate_subtitles
from ..language_utils import has_unindexed_external_subtitle, resolve_audio_language
from subtitles.wanted_state import (
    due_missing_languages_statement,
    get_due_missing_languages_map,
    get_due_missing_languages_for_media,
    get_missing_languages,
    iter_due_missing_languages_maps,
    record_failed_subtitle_attempts,
    record_failed_subtitle_attempts_map,
)
from .utils import wanted_search_can_run, WantedMovie, get_language_search_items


_WANTED_MOVIE_DETAILS_SELECT = select(TableMovies.path,
                                      TableMovies.missing_subtitles_calculated,
                                      TableMovies.radarrId,
                                      TableMovies.audio_language,
                                      TableMovies.sceneName,
                                      TableMovies.title,
                                      TableMovies.profileId,
                                      select(TableMoviesSubtitles.id)
                                      .where(TableMoviesSubtitles.radarrId == TableMovies.radarrId)
                                      .limit(1)
                                      .exists()
                                      .label("has_indexed_subtitles"),
                                      select(TableMoviesSubtitles.id)
                                      .where(TableMoviesSubtitles.radarrId == TableMovies.radarrId)
                                      .where(TableMoviesSubtitles.path.is_(None))
                                      .where(TableMoviesSubtitles.embedded_track_id.is_(None))
                                      .limit(1)
                                      .exists()
                                      .label("has_incomplete_embedded_subtitles"))
_WANTED_MOVIE_DETAILS_STMT = _WANTED_MOVIE_DETAILS_SELECT \
    .where(TableMovies.radarrId == bindparam("wanted_radarr_id"))
_DUE_MOVIE_DETAILS_BATCH_SIZE = 300


_WANTED_MOVIES_SELECT = select(TableMovies.radarrId,
                              TableMovies.audio_language,
                              TableMovies.missing_subtitles_calculated,
                              TableMovies.path,
                              TableMovies.profileId,
                              TableMovies.sceneName,
                              TableMovies.tags,
                              TableMovies.monitored,
                              TableMovies.title,
                              select(TableMoviesSubtitles.id)
                              .where(TableMoviesSubtitles.radarrId == TableMovies.radarrId)
                              .limit(1)
                              .exists()
                              .label("has_indexed_subtitles"),
                              select(TableMoviesSubtitles.id)
                              .where(TableMoviesSubtitles.radarrId == TableMovies.radarrId)
                              .where(TableMoviesSubtitles.path.is_(None))
                              .where(TableMoviesSubtitles.embedded_track_id.is_(None))
                              .limit(1)
                              .exists()
                              .label("has_incomplete_embedded_subtitles"))


def _count_searchable_due_movies(adaptive_search_policy, exclusion_clause):
    statement = (
        due_missing_languages_statement('movie', adaptive_search_policy)
        .join(TableMovies, TableMovies.radarrId == TableMissingSubtitles.media_id)
        .where(*exclusion_clause)
        .with_only_columns(func.count(func.distinct(TableMissingSubtitles.media_id)))
        .order_by(None)
    )
    return database.execute(statement).scalar() or 0


def _movie_needs_wanted_lookup_refresh(movie: WantedMovie) -> bool:
    return (
        not movie.missing_subtitles_calculated or
        not getattr(movie, "has_indexed_subtitles", True) or
        getattr(movie, "has_incomplete_embedded_subtitles", False)
    )


def _wanted_movie(movie: WantedMovie, providers_list: list[str] | None, due_languages: list[str] | None = None,
                  job_id: int | None = None, adaptive_search_policy: AdaptiveSearchPolicy | None = None,
                  fallback_allowed: bool | None = None, defer_failed_attempts: bool = False) -> list[str] | None:
    """Search the due missing subtitles of a wanted Radarr movie, record each result, then the failed languages.

    Without an enabled and unthrottled provider, the search runs only the steps that need none, and only the
    languages the engine reports as searched can count as failed.

    :param movie: wanted Radarr movie row.
    :param providers_list: enabled and unthrottled providers, empty or ``None`` when all are throttled.
    :param due_languages: missing languages due for a search; read from the database when ``None``.
    :param job_id: id of the running job.
    :param adaptive_search_policy: adaptive searching policy deciding which languages are due.
    :param fallback_allowed: whether the providers may use Whisper as a last resort; the setting when ``None``.
    :param defer_failed_attempts: return the failed languages instead of recording them.
    :return: the failed languages when deferred, else ``None``.
    """
    audio_language_list = get_audio_profile_languages(movie.audio_language)
    audio_language = resolve_audio_language(audio_language_list)

    due_missing_languages = due_languages
    if due_missing_languages is None:
        due_missing_languages = get_due_missing_languages_for_media(
            'movie',
            movie.radarrId,
            adaptive_search_policy=adaptive_search_policy,
        )
    else:
        current_due_languages = get_due_missing_languages_map(
            'movie',
            [movie.radarrId],
            adaptive_search_policy=adaptive_search_policy,
        ).get(movie.radarrId, [])
        current_due_languages = set(current_due_languages)
        due_missing_languages = [language for language in due_missing_languages if language in current_due_languages]
    if not due_missing_languages:
        return
    if not movie.path:
        logging.debug("BAZARR wanted movie search skipped because movie path is missing: %s", movie.radarrId)
        return

    if fallback_allowed is None:
        fallback_allowed = settings.general.use_whisper_fallback

    languages = get_language_search_items(due_missing_languages)
    # Without a provider, only the languages that were actually searched may count as failed. So it is with a
    # custom workflow, whose attempts can all be skipped by their conditions.
    attempted_languages = set() if (defer_failed_attempts or not providers_list
                                    or uses_custom_workflow('movie', movie.radarrId)) else None

    found_any = False
    for result in generate_subtitles(path_mappings.path_replace_movie(movie.path),
                                     languages,
                                     audio_language,
                                     movie.sceneName or None,
                                     movie.title,
                                     'movie',
                                     movie.profileId,
                                     check_if_still_required=True,
                                     job_id=job_id,
                                     fallback_allowed=fallback_allowed,
                                     attempted_languages=attempted_languages, media_id=movie.radarrId,
                                     origin="scheduled"):

        if result:
            found_any = True
            try:
                store_subtitles_movie(movie.radarrId)
                history_log_movie(finalize.history_action(result, 1), movie.radarrId, result)
                if hasattr(result, 'message'):
                    send_notifications_movie(movie.radarrId, result.message)
                event_stream(type='movie-wanted', action='delete', payload=movie.radarrId)
            finally:
                # Recorded above: run the synchronization job or the publication.
                finalize.complete(result)

    attempted_due_languages = due_missing_languages
    if attempted_languages is not None:
        attempted_due_languages = [
            missing_language
            for missing_language, search_language in zip(due_missing_languages, languages)
            if search_language in attempted_languages
        ]

    if found_any:
        refreshed_movie = database.execute(
            _WANTED_MOVIE_DETAILS_STMT,
            {"wanted_radarr_id": movie.radarrId},
        ).first()
        if not refreshed_movie:
            return

        current_missing_languages = set(get_missing_languages('movie', movie.radarrId))
        remaining_due_languages = [
            language for language in attempted_due_languages
            if language in current_missing_languages
        ]
    else:
        remaining_due_languages = attempted_due_languages
    if not remaining_due_languages:
        return

    if defer_failed_attempts:
        return remaining_due_languages

    record_failed_subtitle_attempts('movie', movie.radarrId, remaining_due_languages)


def wanted_download_subtitles_movie(
    radarr_id: int,
    job_id: int | None = None,
    providers_list: list[str] | None = None,
    movie: WantedMovie | None = None,
    due_languages: list[str] | None = None,
    adaptive_search_policy: AdaptiveSearchPolicy | None = None,
    fallback_allowed: bool | None = None,
    defer_failed_attempts: bool = False,
) -> list[str] | None:
    """Search the due missing subtitles of a wanted Radarr movie, refreshing its index and missing languages if needed.

    The search runs when a provider is enabled and unthrottled, or when steps that need no provider can run.

    :param radarr_id: id of the Radarr movie.
    :param job_id: id of the running job.
    :param providers_list: enabled and unthrottled providers; read when ``None``.
    :param movie: wanted Radarr movie row already read by the caller.
    :param due_languages: missing languages due for a search, given with ``movie``.
    :param adaptive_search_policy: adaptive searching policy deciding which languages are due.
    :param fallback_allowed: whether the providers may use Whisper as a last resort; the setting when ``None``.
    :param defer_failed_attempts: return the failed languages instead of recording them.
    :return: the failed languages when deferred, else ``None``.
    """
    stmt_params = {"wanted_radarr_id": radarr_id}

    if movie is not None and due_languages is not None and not _movie_needs_wanted_lookup_refresh(movie):
        if providers_list is None:
            providers_list = get_providers()
        if adaptive_search_policy is None:
            adaptive_search_policy = get_adaptive_search_policy()
        if wanted_search_can_run(providers_list, 'movie'):
            return _wanted_movie(
                movie,
                providers_list,
                due_languages=due_languages,
                job_id=job_id,
                adaptive_search_policy=adaptive_search_policy,
                fallback_allowed=fallback_allowed,
                defer_failed_attempts=defer_failed_attempts,
            )
        else:
            logging.info("BAZARR All providers are throttled")
        return

    if movie is None:
        movie = cast(WantedMovie | None, database.execute(_WANTED_MOVIE_DETAILS_STMT, stmt_params).first())

    if not movie:
        logging.debug(f"BAZARR no movie with that radarrId can be found in database: {radarr_id}")
        return
    if _movie_needs_wanted_lookup_refresh(movie):
        rebuilt_wanted_state = False
        previously_indexed_subtitles = get_subtitles(radarr_id=radarr_id) or []
        if not previously_indexed_subtitles or has_unindexed_external_subtitle(previously_indexed_subtitles):
            # subtitles indexing for this movie might be incomplete, we'll do it again
            store_subtitles_movie(radarr_id)
            movie = cast(WantedMovie | None, database.execute(_WANTED_MOVIE_DETAILS_STMT, stmt_params).first())
            if not movie:
                logging.debug(f"BAZARR no movie with that radarrId can be found in database after subtitles refresh: {radarr_id}")
                return
            rebuilt_wanted_state = True
        if not movie.missing_subtitles_calculated:
            # missing subtitles calculation for this movie is incomplete, we'll do it again
            list_missing_subtitles_movies(no=radarr_id)
            rebuilt_wanted_state = True
        if rebuilt_wanted_state:
            movie = cast(WantedMovie | None, database.execute(_WANTED_MOVIE_DETAILS_STMT, stmt_params).first())
            if not movie:
                logging.debug(f"BAZARR no movie with that radarrId can be found in database after missing-subtitles refresh: {radarr_id}")
                return
            due_languages = None
            providers_list = None

    if providers_list is None:
        providers_list = get_providers()
    if adaptive_search_policy is None:
        adaptive_search_policy = get_adaptive_search_policy()

    if wanted_search_can_run(providers_list, 'movie'):
        return _wanted_movie(
            movie,
            providers_list,
            due_languages=due_languages,
            job_id=job_id,
            adaptive_search_policy=adaptive_search_policy,
            fallback_allowed=fallback_allowed,
            defer_failed_attempts=defer_failed_attempts,
        )
    else:
        logging.info("BAZARR All providers are throttled")


def _record_failed_movie_attempts(failed_attempt_languages, attempted_at_by_media_id=None):
    return record_failed_subtitle_attempts_map(
        'movie',
        failed_attempt_languages,
        attempted_at_by_media_id=attempted_at_by_media_id,
    )


def _record_pending_failed_movie_attempts(pending_failed_attempts):
    if not pending_failed_attempts:
        return
    languages_by_media_id = {}
    attempted_at_by_media_id = {}
    for media_id, (languages, attempted_at) in pending_failed_attempts.items():
        languages_by_media_id[media_id] = languages
        attempted_at_by_media_id[media_id] = attempted_at
    _record_failed_movie_attempts(languages_by_media_id, attempted_at_by_media_id)
    pending_failed_attempts.clear()


def wanted_search_missing_subtitles_movies(job_id=None, wait_for_completion=False):
    if not job_id:
        jobs_queue.add_job_from_function("Searching for missing movies subtitles", is_progress=True,
                                         wait_for_completion=wait_for_completion, is_cancellable=True)
        return
    pending_failed_attempts = {}
    try:
        _run_wanted_search_missing_subtitles_movies(job_id, pending_failed_attempts)
    except Exception:
        try:
            _record_pending_failed_movie_attempts(pending_failed_attempts)
        except Exception:
            logging.exception("BAZARR failed to save completed movie search attempts after a search error")
        raise


def _run_wanted_search_missing_subtitles_movies(job_id: int, pending_failed_attempts: dict[int, tuple[list[str], float]]) -> None:
    """Search the due missing subtitles of every wanted Radarr movie, then report the outcome on the job.

    The search stops when no provider is enabled and unthrottled, unless steps that need no provider can run:
    it then goes on with those steps only.

    :param job_id: id of the running job.
    :param pending_failed_attempts: filled with the failed languages and search time by media id, recorded per
        batch; the caller records what is left if the search raises.
    :return: None
    :raises JobCanceled: if the job is canceled.
    """
    job = jobs_queue.get_job(job_id=job_id)
    adaptive_search_policy = get_adaptive_search_policy()
    exclusion_clause = get_exclusion_clause('movie')
    count_movies = _count_searchable_due_movies(adaptive_search_policy, exclusion_clause)
    jobs_queue.update_job_progress(job_id=job_id, progress_max=count_movies)

    throttled = False
    if count_movies == 0:
        jobs_queue.update_job_progress(job_id=job_id, progress_value='max')

    fallback_allowed = settings.general.use_whisper_fallback
    without_providers = can_run_without_providers("scheduled", 'movie')
    searched_without_providers = False
    processed_count = 0
    if count_movies:
        eligible_media_ids = select(TableMovies.radarrId).where(*exclusion_clause)
        for due_languages_by_chunk in iter_due_missing_languages_maps(
            'movie',
            adaptive_search_policy=adaptive_search_policy,
            batch_size=_DUE_MOVIE_DETAILS_BATCH_SIZE,
            eligible_media_ids=eligible_media_ids,
        ):
            due_movie_id_chunk = list(due_languages_by_chunk)
            base_conditions = [TableMovies.radarrId.in_(due_movie_id_chunk)]
            base_conditions += exclusion_clause
            for movie in database.execute(
                _WANTED_MOVIES_SELECT.with_only_columns(TableMovies.radarrId, TableMovies.title)
                .where(reduce(operator.and_, base_conditions))
            ):
                if job.cancel_event.is_set():
                    raise JobCanceled

                due_languages = due_languages_by_chunk.get(movie.radarrId)
                if not due_languages:
                    continue

                processed_count += 1
                jobs_queue.update_job_progress(job_id=job_id, progress_value=processed_count,
                                               progress_message=movie.title)

                providers = get_providers()
                if not providers and without_providers and not searched_without_providers:
                    logging.info("BAZARR All providers are throttled: searching only with the steps that need no "
                                 "provider")
                    searched_without_providers = True
                if providers or without_providers:
                    remaining_due_languages = wanted_download_subtitles_movie(
                        movie.radarrId,
                        job_id=job_id,
                        providers_list=providers,
                        due_languages=due_languages,
                        adaptive_search_policy=adaptive_search_policy,
                        fallback_allowed=fallback_allowed,
                        defer_failed_attempts=True,
                    )
                    if remaining_due_languages:
                        pending_failed_attempts[movie.radarrId] = (remaining_due_languages, time.time())

                    # make sure to override the progress value updated by the subtitles synchronization
                    jobs_queue.update_job_progress(job_id=job_id, progress_value=processed_count,
                                                   progress_max=count_movies)
                else:
                    logging.info("BAZARR All providers are throttled")
                    throttled = True
                    break
            if not throttled:
                _record_pending_failed_movie_attempts(pending_failed_attempts)
            if throttled:
                break

    _record_pending_failed_movie_attempts(pending_failed_attempts)

    if throttled:
        outcome_msg = "All providers throttled"
    elif searched_without_providers:
        outcome_msg = "Search completed, providers throttled"
    else:
        outcome_msg = "Search completed"
    jobs_queue.update_job_progress(job_id=job_id, progress_message=outcome_msg)
    jobs_queue.update_job_name(job_id=job_id, new_job_name="Searched for missing movies subtitles")
    logging.info('BAZARR Finished searching for missing Movies Subtitles. Check History for more information.')
