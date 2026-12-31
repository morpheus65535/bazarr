# coding=utf-8
# fmt: off


import logging
import operator
import os

from functools import reduce
from typing import Any

from utilities.path_mappings import path_mappings
from subtitles.indexer.movies import store_subtitles_movie, list_missing_subtitles_movies
from radarr.history import history_log_movie
from app.notifier import send_notifications_movie
from app.get_providers import get_providers
from app.database import (get_exclusion_clause, get_audio_profile_languages, TableMovies, database, select,
                          get_profile_id, get_subtitles)
from app.jobs_queue import jobs_queue
from app.event_handler import event_stream

from subtitles.workflows import finalize
from subtitles.workflows.engine import can_run_without_providers
from subtitles.workflows.model import Origin
from ..download import generate_subtitles
from ..language_utils import has_unindexed_external_subtitle, resolve_audio_language
from ..serialization import missing_subtitle_to_language_tuple
from ..wanted_state import get_missing_languages, missing_subtitles_need_calculation


def movies_download_subtitles(no: int | None, job_id: int | None = None, job_sub_function: bool = False,
                               fallback_allowed: bool = False, origin: Origin = "manual_item") -> None:
    """Search the missing subtitles of a movie, refreshing its index and missing languages if needed.

    Without an enabled and unthrottled provider, the search runs only the steps that need none, when the settings
    allow one.

    :param no: Radarr movie id.
    :param job_id: id of the running job; without one, the call is queued as a job.
    :param job_sub_function: the call runs inside another job.
    :param fallback_allowed: whether the providers may use Whisper as a last resort.
    :param origin: what started the search.
    :return: None
    :raises OSError: if the movie file does not exist.
    """
    if not job_sub_function and not job_id:
        jobs_queue.add_job_from_function(f"""Downloading missing subtitles for """
                                         f"""{database.scalar(select(TableMovies.title)
                                                              .where(TableMovies.radarrId == no))}"""
                                         f""" ({database.scalar(select(TableMovies.year)
                                                                .where(TableMovies.radarrId == no))})""",
                                         is_progress=True)
        return

    conditions = [(TableMovies.radarrId == no)]
    conditions += get_exclusion_clause('movie')
    stmt = select(TableMovies.path,
                  TableMovies.missing_subtitles_calculated,
                  TableMovies.audio_language,
                  TableMovies.radarrId,
                  TableMovies.sceneName,
                  TableMovies.title,
                  TableMovies.year,
                  TableMovies.tags,
                  TableMovies.monitored,
                  TableMovies.profileId) \
        .where(reduce(operator.and_, conditions))
    movie = database.execute(stmt).first()

    if not movie:
        logging.debug(f"BAZARR no movie with that radarrId can be found in database: {no}")
        jobs_queue.update_job_progress(job_id=job_id, progress_message="Movie not found in database.")
        return

    previously_indexed_subtitles = get_subtitles(radarr_id=movie.radarrId) or []
    if not previously_indexed_subtitles or has_unindexed_external_subtitle(previously_indexed_subtitles):
        # subtitles indexing for this movie might be incomplete, we'll do it again
        store_subtitles_movie(no)
        movie = database.execute(stmt).first()
        if not movie:
            logging.debug(f"BAZARR no movie with that radarrId can be found in database after subtitles refresh: {no}")
            jobs_queue.update_job_progress(job_id=job_id, progress_message="Movie not found in database.")
            return
    if missing_subtitles_need_calculation(movie.missing_subtitles_calculated):
        # missing subtitles calculation for this movie is incomplete, we'll do it again
        list_missing_subtitles_movies(no=no)
        movie = database.execute(stmt).first()
        if not movie:
            logging.debug(f"BAZARR no movie with that radarrId can be found in database after missing-subtitles refresh: {no}")
            jobs_queue.update_job_progress(job_id=job_id, progress_message="Movie not found in database.")
            return

    moviePath = path_mappings.path_replace_movie(movie.path)

    if not os.path.exists(moviePath):
        logging.debug(f"BAZARR movie file not found. Path mapping issue?: {moviePath}")
        jobs_queue.update_job_progress(job_id=job_id, progress_message=f"Movie path doesn't exists: {moviePath}")
        raise OSError

    missing_languages = get_missing_languages('movie', movie.radarrId)
    count_movie = len(missing_languages)

    audio_language_list = get_audio_profile_languages(movie.audio_language)
    audio_language = resolve_audio_language(audio_language_list)

    languages = []

    jobs_queue.update_job_progress(job_id=job_id, progress_max=count_movie, progress_message=movie.title)

    providers_list = get_providers()

    downloaded_count = 0
    if providers_list or can_run_without_providers(origin, 'movie'):
        for language in missing_languages:
            languages.append(missing_subtitle_to_language_tuple(language))

        if languages:
            for result in generate_subtitles(moviePath,
                                             languages,
                                             audio_language,
                                             str(movie.sceneName),
                                             movie.title,
                                             'movie',
                                             movie.profileId,
                                             check_if_still_required=True,
                                             job_id=job_id,
                                             fallback_allowed=fallback_allowed, media_id=movie.radarrId,
                                             origin=origin):
                if result:
                    try:
                        store_subtitles_movie(no)
                        history_log_movie(finalize.history_action(result, 1), no, result)
                        if hasattr(result, 'message'):
                            send_notifications_movie(no, result.message)
                        downloaded_count += 1
                    finally:
                        # Recorded above: run the synchronization job or the publication.
                        finalize.complete(result)
        if downloaded_count:
            outcome_msg = f"{downloaded_count} subtitle(s) downloaded"
        elif providers_list:
            outcome_msg = "No subtitles found"
        else:
            outcome_msg = "No subtitles found, providers throttled"
    else:
        logging.info("BAZARR All providers are throttled")
        outcome_msg = "All providers throttled"

    jobs_queue.update_job_progress(job_id=job_id, progress_value="max",
                                   progress_message=outcome_msg)
    jobs_queue.update_job_name(job_id=job_id, new_job_name=f"Downloaded missing subtitles for {movie.title} ({movie.year})")


def movie_download_specific_subtitles(radarr_id: int, language: str, hi: str, forced: str,
                                      job_id: int | None = None) -> Any:
    """Search one language of a movie, as a job, and record every subtitle the search yields.

    Each result is recorded (indexing, history, Apprise) as soon as it is yielded, then published: a subtitle kept as
    a translation source is recorded before its translation starts, so a failed or canceled translation keeps it.

    :param radarr_id: Radarr movie id.
    :param language: code2 of the language to search.
    :param hi: ``"True"`` for hearing impaired subtitles.
    :param forced: ``"True"`` for forced subtitles.
    :param job_id: id of the running job; without one, the search is queued.
    :return: the queued job without ``job_id``, else an API response tuple.
    """
    if not job_id:
        return jobs_queue.add_job_from_function("Searching subtitles", progress_max=1, is_progress=False)

    movieInfo = database.execute(
        select(
            TableMovies.title,
            TableMovies.path,
            TableMovies.sceneName,
            TableMovies.audio_language)
        .where(TableMovies.radarrId == radarr_id)) \
        .first()

    if not movieInfo:
        return 'Movie not found', 404

    moviePath = path_mappings.path_replace_movie(movieInfo.path)

    if not os.path.exists(moviePath):
        return 'Movie file not found. Path mapping issue?', 500

    sceneName = movieInfo.sceneName or 'None'

    title = movieInfo.title

    if hi == 'True':
        language_str = f'{language}:hi'
    elif forced == 'True':
        language_str = f'{language}:forced'
    else:
        language_str = language

    jobs_queue.update_job_name(job_id=job_id, new_job_name=f"Searching {language_str.upper()} for {title}")

    audio_language = resolve_audio_language(get_audio_profile_languages(movieInfo.audio_language), fallback=None)

    try:
        recorded = 0
        for result in generate_subtitles(moviePath, [(language, hi, forced)], audio_language,
                                         sceneName, title, 'movie', profile_id=get_profile_id(movie_id=radarr_id),
                                         job_id=job_id, media_id=radarr_id, origin="manual_item"):
            recorded += 1
            try:
                store_subtitles_movie(radarr_id)
                history_log_movie(finalize.history_action(result, 1), radarr_id, result)
                if hasattr(result, 'message'):
                    send_notifications_movie(radarr_id, result.message)
            finally:
                # Recorded above, before the search goes on (a translation source is yielded before it is
                # translated): run the synchronization job or the publication.
                finalize.complete(result)
        if not recorded:
            event_stream(type='movie', payload=radarr_id)
            return '', 204
    except OSError:
        return 'Unable to save subtitles file. Permission or path mapping issue?', 409
    else:
        jobs_queue.update_job_name(job_id=job_id, new_job_name=f"Searched {language_str.upper()} for {title}")
        return '', 204
