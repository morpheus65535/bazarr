# coding=utf-8
# fmt: off

from typing import cast

import logging
import operator
import time

from functools import reduce

from sqlalchemy import bindparam, func

from utilities.path_mappings import path_mappings
from subtitles.indexer.series import store_subtitles
from subtitles.indexer.series import list_missing_subtitles
from sonarr.history import history_log
from app.notifier import send_notifications
from app.get_providers import get_providers
from app.database import (
    get_exclusion_clause, get_audio_profile_languages, TableMissingSubtitles, TableShows, TableEpisodes,
    TableEpisodesSubtitles, database, select, get_subtitles,
)
from app.event_handler import event_stream
from app.jobs_queue import jobs_queue, JobCanceled
from app.config import settings

from ..adaptive_searching import AdaptiveSearchPolicy, get_adaptive_search_policy
from subtitles.workflows import finalize
from ..download import generate_subtitles
from ..language_utils import format_episode_part, has_unindexed_external_subtitle, resolve_audio_language
from subtitles.wanted_state import (
    due_missing_languages_statement,
    get_due_missing_languages_map,
    get_due_missing_languages_for_media,
    get_missing_languages,
    iter_due_missing_languages_maps,
    record_failed_subtitle_attempts,
    record_failed_subtitle_attempts_map,
)
from .utils import WantedEpisode, get_language_search_items


_WANTED_EPISODE_DETAILS_SELECT = select(TableEpisodes.path,
                                        TableEpisodes.missing_subtitles_calculated,
                                        TableEpisodes.sonarrEpisodeId,
                                        TableEpisodes.sonarrSeriesId,
                                        TableEpisodes.audio_language,
                                        TableEpisodes.sceneName,
                                        TableShows.title,
                                        TableShows.profileId,
                                        TableEpisodes.season,
                                        TableEpisodes.episode,
                                        TableEpisodes.title.label('episodeTitle'),
                                        select(TableEpisodesSubtitles.id)
                                        .where(TableEpisodesSubtitles.sonarrEpisodeId == TableEpisodes.sonarrEpisodeId)
                                        .limit(1)
                                        .exists()
                                        .label("has_indexed_subtitles"),
                                        select(TableEpisodesSubtitles.id)
                                        .where(TableEpisodesSubtitles.sonarrEpisodeId == TableEpisodes.sonarrEpisodeId)
                                        .where(TableEpisodesSubtitles.path.is_(None))
                                        .where(TableEpisodesSubtitles.embedded_track_id.is_(None))
                                        .limit(1)
                                        .exists()
                                        .label("has_incomplete_embedded_subtitles")) \
    .select_from(TableEpisodes) \
    .join(TableShows)
_WANTED_EPISODE_DETAILS_STMT = _WANTED_EPISODE_DETAILS_SELECT \
    .where(TableEpisodes.sonarrEpisodeId == bindparam("wanted_sonarr_episode_id"))
_DUE_EPISODE_DETAILS_BATCH_SIZE = 300


def _count_searchable_due_episodes(adaptive_search_policy, exclusion_clause):
    statement = (
        due_missing_languages_statement('series', adaptive_search_policy)
        .join(TableEpisodes, TableEpisodes.sonarrEpisodeId == TableMissingSubtitles.media_id)
        .join(TableShows, TableShows.sonarrSeriesId == TableEpisodes.sonarrSeriesId)
        .where(*exclusion_clause)
        .with_only_columns(func.count(func.distinct(TableMissingSubtitles.media_id)))
        .order_by(None)
    )
    return database.execute(statement).scalar() or 0


def _episode_needs_wanted_lookup_refresh(episode: WantedEpisode) -> bool:
    return (
        not episode.missing_subtitles_calculated or
        not getattr(episode, "has_indexed_subtitles", True) or
        getattr(episode, "has_incomplete_embedded_subtitles", False)
    )


def _wanted_episode(episode, providers_list, due_languages=None, job_id=None, adaptive_search_policy=None,
                    fallback_allowed=None, defer_failed_attempts=False):
    audio_language_list = get_audio_profile_languages(episode.audio_language)
    audio_language = resolve_audio_language(audio_language_list)

    due_missing_languages = due_languages
    if due_missing_languages is None:
        due_missing_languages = get_due_missing_languages_for_media(
            'series',
            episode.sonarrEpisodeId,
            adaptive_search_policy=adaptive_search_policy,
        )
    else:
        current_due_languages = get_due_missing_languages_map(
            'series',
            [episode.sonarrEpisodeId],
            adaptive_search_policy=adaptive_search_policy,
        ).get(episode.sonarrEpisodeId, [])
        current_due_languages = set(current_due_languages)
        due_missing_languages = [language for language in due_missing_languages if language in current_due_languages]
    if not due_missing_languages:
        return
    if not episode.path:
        logging.debug("BAZARR wanted episode search skipped because episode path is missing: %s", episode.sonarrEpisodeId)
        return

    if fallback_allowed is None:
        fallback_allowed = settings.general.use_whisper_fallback

    languages = get_language_search_items(due_missing_languages)
    attempted_languages = set() if defer_failed_attempts else None

    found_any = False
    for result in generate_subtitles(path_mappings.path_replace(episode.path),
                                     languages,
                                     audio_language,
                                     episode.sceneName or None,
                                     episode.title,
                                     'series',
                                     episode.profileId,
                                     check_if_still_required=True,
                                     job_id=job_id,
                                     fallback_allowed=fallback_allowed,
                                     attempted_languages=attempted_languages, media_id=episode.sonarrEpisodeId):
        if result:
            found_any = True
            try:
                store_subtitles(episode.sonarrEpisodeId)
                history_log(1, episode.sonarrSeriesId, episode.sonarrEpisodeId, result)
                if hasattr(result, 'message'):
                    send_notifications(episode.sonarrSeriesId, episode.sonarrEpisodeId, result.message)
                event_stream(type='series', action='update', payload=episode.sonarrSeriesId)
                event_stream(type='episode-wanted', action='delete', payload=episode.sonarrEpisodeId)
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

    if providers_list:
        if found_any:
            refreshed_episode = database.execute(
                _WANTED_EPISODE_DETAILS_STMT,
                {"wanted_sonarr_episode_id": episode.sonarrEpisodeId},
            ).first()
            if not refreshed_episode:
                return

            current_missing_languages = set(get_missing_languages('series', episode.sonarrEpisodeId))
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

        record_failed_subtitle_attempts('series', episode.sonarrEpisodeId, remaining_due_languages)


def wanted_download_subtitles(
    sonarr_episode_id: int,
    job_id: int | None = None,
    providers_list: list[str] | None = None,
    episode_details: WantedEpisode | None = None,
    due_languages: list[str] | None = None,
    adaptive_search_policy: AdaptiveSearchPolicy | None = None,
    fallback_allowed: bool | None = None,
    defer_failed_attempts: bool = False,
) -> list[str] | None:
    stmt_params = {"wanted_sonarr_episode_id": sonarr_episode_id}

    if episode_details is not None and due_languages is not None and not _episode_needs_wanted_lookup_refresh(episode_details):
        if providers_list is None:
            providers_list = get_providers()
        if adaptive_search_policy is None:
            adaptive_search_policy = get_adaptive_search_policy()
        if providers_list:
            return _wanted_episode(
                episode_details,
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

    if episode_details is None:
        episode_details = cast(WantedEpisode | None, database.execute(_WANTED_EPISODE_DETAILS_STMT, stmt_params).first())

    if not episode_details:
        logging.debug(f"BAZARR no episode with that sonarrId can be found in database: {sonarr_episode_id}")
        return
    if _episode_needs_wanted_lookup_refresh(episode_details):
        rebuilt_wanted_state = False
        previously_indexed_subtitles = get_subtitles(sonarr_episode_id=sonarr_episode_id) or []
        if not previously_indexed_subtitles or has_unindexed_external_subtitle(previously_indexed_subtitles):
            # subtitles indexing for this episode might be incomplete, we'll do it again
            store_subtitles(sonarr_episode_id)
            episode_details = cast(WantedEpisode | None, database.execute(_WANTED_EPISODE_DETAILS_STMT, stmt_params).first())
            if not episode_details:
                logging.debug(f"BAZARR no episode with that sonarrId can be found in database after subtitles refresh: {sonarr_episode_id}")
                return
            rebuilt_wanted_state = True
        if not episode_details.missing_subtitles_calculated:
            # missing subtitles calculation for this episode is incomplete, we'll do it again
            list_missing_subtitles(epno=sonarr_episode_id)
            rebuilt_wanted_state = True
        if rebuilt_wanted_state:
            episode_details = cast(WantedEpisode | None, database.execute(_WANTED_EPISODE_DETAILS_STMT, stmt_params).first())
            if not episode_details:
                logging.debug(f"BAZARR no episode with that sonarrId can be found in database after missing-subtitles refresh: {sonarr_episode_id}")
                return
            due_languages = None
            providers_list = None

    if providers_list is None:
        providers_list = get_providers()
    if adaptive_search_policy is None:
        adaptive_search_policy = get_adaptive_search_policy()

    if providers_list:
        return _wanted_episode(
            episode_details,
            providers_list,
            due_languages=due_languages,
            job_id=job_id,
            adaptive_search_policy=adaptive_search_policy,
            fallback_allowed=fallback_allowed,
            defer_failed_attempts=defer_failed_attempts,
        )
    else:
        logging.info("BAZARR All providers are throttled")


def _record_failed_episode_attempts(failed_attempt_languages, attempted_at_by_media_id=None):
    return record_failed_subtitle_attempts_map(
        'series',
        failed_attempt_languages,
        attempted_at_by_media_id=attempted_at_by_media_id,
    )


def _record_pending_failed_episode_attempts(pending_failed_attempts):
    if not pending_failed_attempts:
        return
    languages_by_media_id = {}
    attempted_at_by_media_id = {}
    for media_id, (languages, attempted_at) in pending_failed_attempts.items():
        languages_by_media_id[media_id] = languages
        attempted_at_by_media_id[media_id] = attempted_at
    _record_failed_episode_attempts(languages_by_media_id, attempted_at_by_media_id)
    pending_failed_attempts.clear()


def wanted_search_missing_subtitles_series(job_id=None, wait_for_completion=False):
    if not job_id:
        jobs_queue.add_job_from_function("Searching for missing series subtitles", is_progress=True,
                                         wait_for_completion=wait_for_completion, is_cancellable=True)
        return
    pending_failed_attempts = {}
    try:
        _run_wanted_search_missing_subtitles_series(job_id, pending_failed_attempts)
    except Exception:
        try:
            _record_pending_failed_episode_attempts(pending_failed_attempts)
        except Exception:
            logging.exception("BAZARR failed to save completed series search attempts after a search error")
        raise


def _run_wanted_search_missing_subtitles_series(job_id, pending_failed_attempts):
    job = jobs_queue.get_job(job_id=job_id)
    adaptive_search_policy = get_adaptive_search_policy()
    exclusion_clause = get_exclusion_clause('series')
    count_episodes = _count_searchable_due_episodes(adaptive_search_policy, exclusion_clause)
    jobs_queue.update_job_progress(job_id=job_id, progress_max=count_episodes)

    if count_episodes == 0:
        jobs_queue.update_job_progress(job_id=job_id, progress_value='max')
        throttled = False
    else:
        throttled = False

    fallback_allowed = settings.general.use_whisper_fallback
    processed_count = 0
    if count_episodes:
        eligible_media_ids = (
            select(TableEpisodes.sonarrEpisodeId)
            .join(TableShows, TableShows.sonarrSeriesId == TableEpisodes.sonarrSeriesId)
            .where(*exclusion_clause)
        )
        for due_languages_by_chunk in iter_due_missing_languages_maps(
            'series',
            adaptive_search_policy=adaptive_search_policy,
            batch_size=_DUE_EPISODE_DETAILS_BATCH_SIZE,
            eligible_media_ids=eligible_media_ids,
        ):
            due_episode_id_chunk = list(due_languages_by_chunk)
            base_conditions = [TableEpisodes.sonarrEpisodeId.in_(due_episode_id_chunk)]
            base_conditions += exclusion_clause
            for episode in database.execute(
                _WANTED_EPISODE_DETAILS_SELECT
                .with_only_columns(
                    TableEpisodes.sonarrEpisodeId,
                    TableEpisodes.season,
                    TableEpisodes.episode,
                    TableShows.title,
                    TableEpisodes.title.label('episodeTitle'),
                )
                .where(reduce(operator.and_, base_conditions))
            ):
                if job.cancel_event.is_set():
                    raise JobCanceled

                due_languages = due_languages_by_chunk.get(episode.sonarrEpisodeId)
                if not due_languages:
                    continue

                processed_count += 1
                season_part = format_episode_part(episode.season)
                episode_part = format_episode_part(episode.episode)
                jobs_queue.update_job_progress(
                    job_id=job_id,
                    progress_value=processed_count,
                    progress_message=f'{episode.title} - S{season_part}E{episode_part}'
                                     f' - {episode.episodeTitle}',
                )

                providers = get_providers()
                if providers:
                    remaining_due_languages = wanted_download_subtitles(
                        episode.sonarrEpisodeId,
                        job_id=job_id,
                        providers_list=providers,
                        due_languages=due_languages,
                        adaptive_search_policy=adaptive_search_policy,
                        fallback_allowed=fallback_allowed,
                        defer_failed_attempts=True,
                    )
                    if remaining_due_languages:
                        pending_failed_attempts[episode.sonarrEpisodeId] = (remaining_due_languages, time.time())

                    # make sure to override the progress value updated by the subtitles synchronization
                    jobs_queue.update_job_progress(job_id=job_id, progress_value=processed_count,
                                                   progress_max=count_episodes)
                else:
                    logging.info("BAZARR All providers are throttled")
                    throttled = True
                    break
            if not throttled:
                _record_pending_failed_episode_attempts(pending_failed_attempts)
            if throttled:
                break

    _record_pending_failed_episode_attempts(pending_failed_attempts)

    outcome_msg = ("All providers throttled" if throttled
                   else "Search completed")
    jobs_queue.update_job_progress(job_id=job_id, progress_message=outcome_msg)
    jobs_queue.update_job_name(job_id=job_id, new_job_name="Searched for missing series subtitles")
    logging.info('BAZARR Finished searching for missing Series Subtitles. Check History for more information.')
