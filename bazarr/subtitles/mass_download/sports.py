# coding=utf-8
# fmt: off

import logging
import operator
import os

from functools import reduce
from typing import Any

from utilities.path_mappings import path_mappings
from subtitles.indexer.sports import store_subtitles_sports, list_missing_subtitles_sports
from sportarr.history import history_log_sports
from app.get_providers import get_providers
from app.database import (get_exclusion_clause, get_audio_profile_languages, TableSportsLeagues, TableSportsEvents,
                          TableMissingSubtitles, database, select, get_sports_subtitles)
from app.jobs_queue import jobs_queue, JobCanceled
from app.config import settings
from app.database import get_profile_id
from app.event_handler import event_stream
from app.notifier import send_notifications_sports

from subtitles.workflows import finalize
from subtitles.workflows.engine import can_run_without_providers
from subtitles.workflows.model import Origin
from ..download import generate_subtitles
from ..language_utils import has_unindexed_external_subtitle, resolve_audio_language
from ..serialization import missing_subtitle_to_language_tuple
from ..wanted_state import get_missing_languages, get_missing_languages_map, missing_subtitles_need_calculation


def _event_label(event):
    # The part identifies which file of the event this is. Most events have one
    # file and no part name.
    part = f' - {event.partName}' if event.partName else ''
    return f'{event.title} - {event.eventTitle}{part}'


def league_download_subtitles(no: int, job_id: int | None = None, job_sub_function: bool = False) -> None:
    """Search the missing subtitles of every event of a sports league, as a job.

    The search stops when no provider is enabled and unthrottled, unless steps that need no provider can run:
    it then goes on with those steps only.

    :param no: Sportarr league id.
    :param job_id: id of the running job; without one, the call is queued as a job.
    :param job_sub_function: the call runs inside another job.
    :return: None
    :raises OSError: if the league folder does not exist.
    :raises JobCanceled: if the job is canceled.
    """
    if not job_sub_function and not job_id:
        jobs_queue.add_job_from_function(f"""Downloading missing subtitles for {database.scalar(
            select(TableSportsLeagues.title).where(TableSportsLeagues.sportarrLeagueId == no))
            or 'Unknown League'}""", is_progress=True, is_cancellable=True)
        return
    else:
        job = jobs_queue.get_job(job_id=job_id)

    league_row = database.execute(
        select(TableSportsLeagues.path,
               TableSportsLeagues.title)
        .where(TableSportsLeagues.sportarrLeagueId == no))\
        .first()

    if not league_row:
        logging.debug(f"BAZARR no league with that sportarrLeagueId can be found in database: {no}")
        jobs_queue.update_job_progress(job_id=job_id, progress_message="League not found in database.")
        return

    if league_row and not os.path.exists(path_mappings.path_replace_sports(league_row.path)):
        raise OSError

    conditions = [(TableSportsEvents.sportarrLeagueId == no),
                  select(TableMissingSubtitles.id)
                  .where(TableMissingSubtitles.media_type == 'sports')
                  .where(TableMissingSubtitles.media_id == TableSportsEvents.id)
                  .exists()]
    conditions += get_exclusion_clause('sports')
    events_details = database.execute(
        select(TableSportsEvents.id,
               TableSportsLeagues.title,
               TableSportsEvents.partName,
               TableSportsEvents.title.label('eventTitle'))
        .select_from(TableSportsEvents)
        .join(TableSportsLeagues)
        .where(reduce(operator.and_, conditions))) \
        .all()
    throttled = False
    without_providers = can_run_without_providers("manual_series", 'sports')
    searched_without_providers = False
    if not events_details:
        logging.debug(f"BAZARR no sports event for that league have been found in database or they have all been "
                      f"ignored because of monitored status, sport or league tags: {no}")
    else:
        count_events_details = len(events_details)
        missing_languages_by_event = get_missing_languages_map(
            'sports',
            [event.id for event in events_details],
        )

        jobs_queue.update_job_progress(job_id=job_id, progress_max=count_events_details)
        for i, event in enumerate(events_details, start=1):
            if job.cancel_event.is_set():
                raise JobCanceled

            jobs_queue.update_job_progress(job_id=job_id, progress_value=i, progress_message=_event_label(event))

            providers_list = get_providers()
            fallback_allowed = settings.general.use_whisper_fallback and settings.general.use_whisper_fallback_series
            if not providers_list and without_providers and not searched_without_providers:
                logging.info("BAZARR All providers are throttled: searching only with the steps that need no "
                             "provider")
                searched_without_providers = True
            if providers_list or without_providers:
                sports_event_download_subtitles(no=event.id, job_id=job_id, job_sub_function=True,
                                                providers_list=providers_list, fallback_allowed=fallback_allowed,
                                                missing_languages=missing_languages_by_event[event.id],
                                                origin="manual_series")
            else:
                jobs_queue.update_job_progress(job_id=job_id, progress_value=count_events_details)
                logging.info("BAZARR All providers are throttled")
                throttled = True
                break

    if throttled:
        outcome_msg = "All providers throttled"
    elif searched_without_providers:
        outcome_msg = "Search completed, providers throttled"
    else:
        outcome_msg = "Search completed"
    jobs_queue.update_job_progress(job_id=job_id, progress_message=outcome_msg)
    jobs_queue.update_job_name(job_id=job_id, new_job_name=f"Downloaded missing subtitles for {league_row.title}")


def sports_event_download_subtitles(no: int | None, job_id: int | None = None, job_sub_function: bool = False,
                                    providers_list: list[str] | None = None, fallback_allowed: bool = False,
                                    missing_languages: list[str] | None = None, origin: Origin = "manual_item") -> None:
    """Search the missing subtitles of a sports event, refreshing its index and missing languages if needed.

    Without an enabled and unthrottled provider, the search runs only the steps that need none, when the settings
    allow one.

    :param no: Sportarr event id.
    :param job_id: id of the running job; without one, the call is queued as a job.
    :param job_sub_function: the call runs inside the job of its league.
    :param providers_list: enabled and unthrottled providers; read when empty.
    :param fallback_allowed: whether the providers may use Whisper as a last resort.
    :param missing_languages: missing languages already read by the caller.
    :param origin: what started the search.
    :return: None
    :raises OSError: if the event file does not exist.
    """
    if not job_sub_function and not job_id:
        jobs_queue.add_job_from_function(f"""Downloading missing subtitles for {database.scalar(
            select(TableSportsEvents.title).where(TableSportsEvents.id == no)) or 'Unknown Event'}""",
                                         is_progress=True)
        return

    conditions = [(TableSportsEvents.id == no)]
    conditions += get_exclusion_clause('sports')
    stmt = select(TableSportsEvents.path,
                  TableSportsEvents.missing_subtitles_calculated,
                  TableSportsEvents.monitored,
                  TableSportsEvents.id,
                  TableSportsEvents.sceneName,
                  TableSportsLeagues.tags,
                  TableSportsLeagues.title,
                  TableSportsLeagues.sportarrLeagueId,
                  TableSportsEvents.audio_language,
                  TableSportsLeagues.sport,
                  TableSportsEvents.title.label('eventTitle'),
                  TableSportsEvents.partName,
                  TableSportsLeagues.profileId) \
        .select_from(TableSportsEvents) \
        .join(TableSportsLeagues) \
        .where(reduce(operator.and_, conditions))
    event = database.execute(stmt).first()

    if not event:
        logging.debug(f"BAZARR no sports event with that id can be found in database: {no}")
        jobs_queue.update_job_progress(job_id=job_id, progress_message="Sports event not found in database.")
        return

    previously_indexed_subtitles = get_sports_subtitles(sports_event_id=event.id) or []
    if not previously_indexed_subtitles or has_unindexed_external_subtitle(previously_indexed_subtitles):
        # subtitles indexing for this event might be incomplete, we'll do it again
        store_subtitles_sports(event.id)
        missing_languages = None
        event = database.execute(stmt).first()
        if not event:
            logging.debug(f"BAZARR no sports event with that id can be found in database after subtitles "
                          f"refresh: {no}")
            jobs_queue.update_job_progress(job_id=job_id, progress_message="Sports event not found in database.")
            return
    if missing_subtitles_need_calculation(event.missing_subtitles_calculated):
        # missing subtitles calculation for this event is incomplete, we'll do it again
        list_missing_subtitles_sports(evno=no)
        missing_languages = None
        event = database.execute(stmt).first()
        if not event:
            logging.debug(f"BAZARR no sports event with that id can be found in database after missing-subtitles "
                          f"refresh: {no}")
            jobs_queue.update_job_progress(job_id=job_id, progress_message="Sports event not found in database.")
            return

    eventPath = path_mappings.path_replace_sports(event.path)

    if not os.path.exists(eventPath):
        logging.debug(f"BAZARR sports event file not found. Path mapping issue?: {eventPath}")
        jobs_queue.update_job_progress(job_id=job_id,
                                       progress_message=f"Sports event path doesn't exists: {eventPath}")
        raise OSError

    if not providers_list:
        providers_list = get_providers()

    downloaded_count = 0
    if providers_list or can_run_without_providers(origin, 'sports'):
        audio_language_list = get_audio_profile_languages(event.audio_language)
        audio_language = resolve_audio_language(audio_language_list)

        languages = []

        if not job_sub_function and job_id:
            jobs_queue.update_job_progress(job_id=job_id, progress_max=1, progress_message=_event_label(event))

        if missing_languages is None:
            missing_languages = get_missing_languages('sports', event.id)

        for language in missing_languages:
            languages.append(missing_subtitle_to_language_tuple(language))

        if languages:
            for result in generate_subtitles(eventPath,
                                             languages,
                                             audio_language,
                                             event.sceneName,
                                             event.title,
                                             'sports',
                                             event.profileId,
                                             check_if_still_required=True,
                                             job_id=job_id,
                                             fallback_allowed=fallback_allowed, media_id=event.id,
                                             origin=origin):
                if result:
                    try:
                        store_subtitles_sports(event.id)
                        history_log_sports(finalize.history_action(result, 1), event.sportarrLeagueId, event.id, result)
                        if hasattr(result, 'message'):
                            send_notifications_sports(event.sportarrLeagueId, event.id, result.message)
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

    if not job_sub_function and job_id:
        jobs_queue.update_job_progress(job_id=job_id, progress_value='max',
                                       progress_message=outcome_msg)
        jobs_queue.update_job_name(job_id=job_id, new_job_name=f"Downloaded missing subtitles for {event.title}")


def sports_event_download_specific_subtitles(sportarr_league_id: int, sports_event_id: int, language: str, hi: str,
                                             forced: str, job_id: int | None = None) -> Any:
    """Search one language of a sports event, as a job, and record every subtitle the search yields.

    Each result is recorded (indexing, history, Apprise) as soon as it is yielded, then published: a subtitle kept as
    a translation source is recorded before its translation starts, so a failed or canceled translation keeps it.

    :param sportarr_league_id: Sportarr league id.
    :param sports_event_id: Sportarr event id.
    :param language: code2 of the language to search.
    :param hi: ``"True"`` for hearing impaired subtitles.
    :param forced: ``"True"`` for forced subtitles.
    :param job_id: id of the running job; without one, the search is queued.
    :return: the queued job without ``job_id``, else an API response tuple.
    """
    if not job_id:
        return jobs_queue.add_job_from_function("Searching subtitles", progress_max=1, is_progress=False)

    eventInfo = database.execute(
        select(TableSportsEvents.path,
               TableSportsEvents.sceneName,
               TableSportsEvents.audio_language,
               TableSportsEvents.partName,
               TableSportsEvents.title.label('eventTitle'),
               TableSportsLeagues.title)
        .select_from(TableSportsEvents)
        .join(TableSportsLeagues)
        .where(TableSportsEvents.id == sports_event_id)) \
        .first()

    if not eventInfo:
        return 'Sports event not found', 404

    eventPath = path_mappings.path_replace_sports(eventInfo.path)

    if not os.path.exists(eventPath):
        return 'Sports event file not found. Path mapping issue?', 500

    sceneName = eventInfo.sceneName or "None"

    title = eventInfo.title

    event_long_title = _event_label(eventInfo)

    if hi == 'True':
        language_str = f'{language}:hi'
    elif forced == 'True':
        language_str = f'{language}:forced'
    else:
        language_str = language

    jobs_queue.update_job_name(job_id=job_id,
                               new_job_name=f"Searching {language_str.upper()} for {event_long_title}")

    audio_language_list = get_audio_profile_languages(eventInfo.audio_language)
    if len(audio_language_list) > 0:
        audio_language = audio_language_list[0]['name']
    else:
        audio_language = None

    try:
        recorded = 0
        for result in generate_subtitles(eventPath, [(language, hi, forced)], audio_language, sceneName,
                                         title, 'sports',
                                         profile_id=get_profile_id(sports_event_id=sports_event_id),
                                         job_id=job_id, media_id=sports_event_id, origin="manual_item"):
            recorded += 1
            try:
                store_subtitles_sports(sports_event_id)
                history_log_sports(finalize.history_action(result, 1), sportarr_league_id, sports_event_id, result)
                if hasattr(result, 'message'):
                    send_notifications_sports(sportarr_league_id, sports_event_id, result.message)
            finally:
                # Recorded above, before the search goes on (a translation source is yielded before it is
                # translated): run the synchronization job or the publication.
                finalize.complete(result)
        if not recorded:
            event_stream(type='sports-event', payload=sports_event_id)
            return '', 204
    except OSError:
        return 'Unable to save subtitles file. Permission or path mapping issue?', 409
    else:
        jobs_queue.update_job_name(job_id=job_id,
                                   new_job_name=f"Searched {language_str.upper()} for {event_long_title}")
        return '', 204
