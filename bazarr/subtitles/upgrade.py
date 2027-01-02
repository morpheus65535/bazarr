# coding=utf-8
# fmt: off

import logging
import operator

from datetime import datetime, timedelta
from functools import reduce
from sqlalchemy import ColumnElement, and_, or_

from app.config import settings
from constants import HI_EXCLUDED
from app.database import (get_exclusion_clause, get_audio_profile_languages, TableShows, TableEpisodes, TableMovies,
     TableHistory, TableHistoryMovie, database, select, func, get_profiles_list, TableEpisodesSubtitles,
     TableMoviesSubtitles, TableSportsLeagues, TableSportsEvents, TableHistorySports, TableSportsEventsSubtitles)
from app.jobs_queue import jobs_queue, JobCanceled
from app.get_providers import get_providers
from subliminal_patch.score import MAX_SCORES
from subtitles.workflows import finalize
from subtitles.workflows.engine import can_run_without_providers, upgrade_searches
from subtitles.workflows.model import MediaType
from utilities.path_mappings import path_mappings
from .download import generate_subtitles
from .language_utils import format_episode_part, resolve_audio_language


def upgrade_subtitles(wait_for_completion=False):
    use_sonarr = settings.general.use_sonarr
    use_radarr = settings.general.use_radarr
    use_sportarr = settings.general.use_sportarr

    if use_sonarr:
        upgrade_episodes_subtitles(wait_for_completion=wait_for_completion)

    if use_radarr:
        upgrade_movies_subtitles(wait_for_completion=wait_for_completion)

    if use_sportarr:
        upgrade_sports_subtitles(wait_for_completion=wait_for_completion)

    logging.info('BAZARR Finished searching for Subtitles to upgrade. Check History for more information.')


def upgrade_episodes_subtitles(job_id: int | None = None, wait_for_completion: bool = False) -> None:
    """Search again for episode subtitles that the history marks as upgradable, and record each upgrade.

    Without a job id, the call is queued as a job and returns. Each search runs the download step then the final
    steps through ``generate_subtitles``; each result is then indexed, logged and notified, then published, before
    the search goes on. It is logged as an upgrade unless it carries its own history action (a translation source
    or a translation).

    :param job_id: id of the running job.
    :param wait_for_completion: when queuing, wait for the job to end.
    :return: None
    :raises JobCanceled: if the job is canceled.
    """
    if not job_id:
        jobs_queue.add_job_from_function("Trying to upgrade episodes subtitles", is_progress=True,
                                         wait_for_completion=wait_for_completion, is_cancellable=True)
        return
    else:
        job = jobs_queue.get_job(job_id=job_id)

    episodes_to_upgrade = get_upgradable_episode_subtitles()
    episodes_data = [{
        'id': x.id,
        'seriesTitle': x.seriesTitle,
        'season': x.season,
        'episode': x.episode,
        'title': x.title,
        'language': x.language,
        'audio_language': x.audio_language,
        'video_path': x.video_path,
        'sceneName': x.sceneName,
        'score': x.score,
        'score_out_of': x.score_out_of,
        'sonarrEpisodeId': x.sonarrEpisodeId,
        'sonarrSeriesId': x.sonarrSeriesId,
        'subtitles_path': x.subtitles_path,
        'path': x.path,
        'profileId': x.profileId,
        'external_subtitles': x.external_subtitles,
    } for x in database.execute(
        select(TableHistory.id,
               TableShows.title.label('seriesTitle'),
               TableEpisodes.season,
               TableEpisodes.episode,
               TableEpisodes.title,
               TableHistory.language,
               TableEpisodes.audio_language,
               TableHistory.video_path,
               TableEpisodes.sceneName,
               TableHistory.score,
               TableHistory.score_out_of,
               TableHistory.sonarrEpisodeId,
               TableHistory.sonarrSeriesId,
               TableHistory.subtitles_path,
               TableEpisodes.path,
               TableShows.profileId,
               TableEpisodesSubtitles.path.label('external_subtitles'))
        .select_from(TableHistory)
        .join(TableShows, onclause=TableHistory.sonarrSeriesId == TableShows.sonarrSeriesId)
        .join(TableEpisodes, onclause=TableHistory.sonarrEpisodeId == TableEpisodes.sonarrEpisodeId)
        .join(TableEpisodesSubtitles, onclause=TableHistory.sonarrEpisodeId == TableEpisodesSubtitles.sonarrEpisodeId, isouter=True)
        .where(TableEpisodesSubtitles.path.is_not(None)))
    .all() if _language_still_desired(x.language, x.profileId) and x.video_path == x.path]

    for item in episodes_data:
        # do not consider subtitles that do not exist on disk anymore
        if item['subtitles_path'] != item['external_subtitles']:
            continue

        # Mark upgradable and get original_id
        item.update({'original_id': episodes_to_upgrade.get(item['id'])})
        item.update({'upgradable': item['id'] in episodes_to_upgrade.keys()})

        # cleanup the unused attributes
        del item['path']
        del item['external_subtitles']

    # Make sure to keep only upgradable episode subtitles
    episodes_data = [x for x in episodes_data if 'upgradable' in x and x['upgradable']]

    count_episode_to_upgrade = len(episodes_data)
    jobs_queue.update_job_progress(job_id=job_id, progress_max=count_episode_to_upgrade)

    if count_episode_to_upgrade == 0:
        jobs_queue.update_job_progress(job_id=job_id, progress_value='max')

    for i, episode in enumerate(episodes_data, start=1):
        if job.cancel_event.is_set():
            raise JobCanceled

        providers_list = get_providers()

        season_part = format_episode_part(episode["season"])
        episode_part = format_episode_part(episode["episode"])
        jobs_queue.update_job_progress(job_id=job_id, progress_value=i,
                                       progress_message=f'{episode["seriesTitle"]} - S{season_part}E'
                                                        f'{episode_part} - {episode["title"]}')

        if not providers_list and not can_run_without_providers("upgrade", 'series'):
            # The default workflow upgrades through the providers only: without one, nothing can run.
            logging.info("BAZARR All providers are throttled")
            return

        language, is_forced, is_hi = parse_language_string(episode['language'])
        if not language:
            continue
        if is_hi and not _is_hi_required(language, episode['profileId']):
            is_hi = 'False'

        audio_language = resolve_audio_language(get_audio_profile_languages(episode['audio_language']), fallback=None)

        minimum_score = _upgrade_minimum_score(
            episode['score'], settings.general.minimum_score, episode['score_out_of'] or MAX_SCORES['episode']
        )

        for result in generate_subtitles(path_mappings.path_replace(episode['video_path']),
                                         [(language, is_hi, is_forced)],
                                         audio_language,
                                         episode['sceneName'],
                                         episode['seriesTitle'],
                                         'series',
                                         episode['profileId'],
                                         media_id=episode['sonarrEpisodeId'],
                                         forced_minimum_score=minimum_score,
                                         is_upgrade=True,
                                         previous_subtitles_to_delete=path_mappings.path_replace(
                                             episode['subtitles_path']),
                                         job_id=job_id):
            # Every result is recorded, then published, before the search goes on. A result carrying its own
            # history action (translation source or translation) is not recorded as an upgrade.
            # we use or to handle None values on initial upgrade
            finalize.record('series', result, 3, episode['sonarrEpisodeId'], episode['sonarrSeriesId'],
                            upgraded_from_id=episode['original_id'] or episode['id'], follow_up="upgrade")
    jobs_queue.update_job_name(job_id=job_id, new_job_name='Tried to upgrade episodes subtitles')


def upgrade_movies_subtitles(job_id: int | None = None, wait_for_completion: bool = False) -> None:
    """Search again for movie subtitles that the history marks as upgradable, and record each upgrade.

    Without a job id, the call is queued as a job and returns. Each search runs the download step then the final
    steps through ``generate_subtitles``; each result is then indexed, logged and notified, then published, before
    the search goes on. It is logged as an upgrade unless it carries its own history action (a translation source
    or a translation).

    :param job_id: id of the running job.
    :param wait_for_completion: when queuing, wait for the job to end.
    :return: None
    :raises JobCanceled: if the job is canceled.
    """
    if not job_id:
        jobs_queue.add_job_from_function("Trying to upgrade movies subtitles", is_progress=True,
                                         wait_for_completion=wait_for_completion, is_cancellable=True)
        return
    else:
        job = jobs_queue.get_job(job_id=job_id)

    movies_to_upgrade = get_upgradable_movies_subtitles()
    movies_data = [{
        'id': x.id,
        'title': x.title,
        'language': x.language,
        'audio_language': x.audio_language,
        'video_path': x.video_path,
        'sceneName': x.sceneName,
        'score': x.score,
        'score_out_of': x.score_out_of,
        'radarrId': x.radarrId,
        'path': x.path,
        'profileId': x.profileId,
        'subtitles_path': x.subtitles_path,
        'external_subtitles': x.external_subtitles,
    } for x in database.execute(
        select(TableHistoryMovie.id,
               TableMovies.title,
               TableHistoryMovie.language,
               TableMovies.audio_language,
               TableHistoryMovie.video_path,
               TableMovies.sceneName,
               TableHistoryMovie.score,
               TableHistoryMovie.score_out_of,
               TableHistoryMovie.radarrId,
               TableHistoryMovie.subtitles_path,
               TableMovies.path,
               TableMovies.profileId,
               TableMoviesSubtitles.path.label('external_subtitles'))
        .select_from(TableHistoryMovie)
        .join(TableMovies, onclause=TableHistoryMovie.radarrId == TableMovies.radarrId)
        .join(TableMoviesSubtitles, onclause=TableHistoryMovie.radarrId == TableMoviesSubtitles.radarrId, isouter=True)
        .where(TableMoviesSubtitles.path.is_not(None)))
    .all() if _language_still_desired(x.language, x.profileId) and x.video_path == x.path]

    for item in movies_data:
        # do not consider subtitles that do not exist on disk anymore
        if item['subtitles_path'] != item['external_subtitles']:
            continue

        # Mark upgradable and get original_id
        item.update({'original_id': movies_to_upgrade.get(item['id'])})
        item.update({'upgradable': item['id'] in movies_to_upgrade.keys()})

        # cleanup the unused attributes
        del item['path']
        del item['external_subtitles']

    # Make sure to keep only upgradable movie subtitles
    movies_data = [x for x in movies_data if 'upgradable' in x and x['upgradable']]

    count_movie_to_upgrade = len(movies_data)
    jobs_queue.update_job_progress(job_id=job_id, progress_max=count_movie_to_upgrade)

    if count_movie_to_upgrade == 0:
        jobs_queue.update_job_progress(job_id=job_id, progress_value='max')

    for i, movie in enumerate(movies_data, start=1):
        if job.cancel_event.is_set():
            raise JobCanceled

        providers_list = get_providers()

        jobs_queue.update_job_progress(job_id=job_id, progress_value=i, progress_message=movie['title'])

        if not providers_list and not can_run_without_providers("upgrade", 'movie'):
            # The default workflow upgrades through the providers only: without one, nothing can run.
            logging.info("BAZARR All providers are throttled")
            return

        language, is_forced, is_hi = parse_language_string(movie['language'])
        if not language:
            continue
        if is_hi and not _is_hi_required(language, movie['profileId']):
            is_hi = 'False'

        audio_language = resolve_audio_language(get_audio_profile_languages(movie['audio_language']), fallback=None)

        minimum_score = _upgrade_minimum_score(
            movie['score'], settings.general.minimum_score_movie, movie['score_out_of'] or MAX_SCORES['movie']
        )

        for result in generate_subtitles(path_mappings.path_replace_movie(movie['video_path']),
                                         [(language, is_hi, is_forced)],
                                         audio_language,
                                         movie['sceneName'],
                                         movie['title'],
                                         'movie',
                                         movie['profileId'],
                                         media_id=movie['radarrId'],
                                         forced_minimum_score=minimum_score,
                                         is_upgrade=True,
                                         previous_subtitles_to_delete=path_mappings.path_replace_movie(
                                             movie['subtitles_path']),
                                         job_id=job_id):
            # Every result is recorded, then published, before the search goes on. A result carrying its own
            # history action (translation source or translation) is not recorded as an upgrade.
            # we use or to handle None values on initial upgrade
            finalize.record('movie', result, 3, movie['radarrId'],
                            upgraded_from_id=movie['original_id'] or movie['id'], follow_up="upgrade")
    jobs_queue.update_job_name(job_id=job_id, new_job_name='Tried to upgrade movies subtitles')


def upgrade_sports_subtitles(job_id: int | None = None, wait_for_completion: bool = False) -> None:
    """Search again for sports subtitles that the history marks as upgradable, as the episode job does.

    Without a job id, the call is queued as a job and returns. Each search runs the download step then the final
    steps through ``generate_subtitles``; each result is then indexed, logged and notified, then published, before
    the search goes on. It is logged as an upgrade unless it carries its own history action (a translation source
    or a translation).

    :param job_id: id of the running job.
    :param wait_for_completion: when queuing, wait for the job to end.
    :return: None
    :raises JobCanceled: if the job is canceled.
    """
    if not job_id:
        jobs_queue.add_job_from_function("Trying to upgrade sports events subtitles", is_progress=True,
                                         wait_for_completion=wait_for_completion, is_cancellable=True)
        return
    else:
        job = jobs_queue.get_job(job_id=job_id)

    events_to_upgrade = get_upgradable_sports_subtitles()
    events_data = [{
        'id': x.id,
        'leagueTitle': x.leagueTitle,
        'title': x.title,
        'partName': x.partName,
        'language': x.language,
        'audio_language': x.audio_language,
        'video_path': x.video_path,
        'sceneName': x.sceneName,
        'score': x.score,
        'score_out_of': x.score_out_of,
        'sportsEventId': x.sportsEventId,
        'sportarrLeagueId': x.sportarrLeagueId,
        'subtitles_path': x.subtitles_path,
        'path': x.path,
        'profileId': x.profileId,
        'external_subtitles': x.external_subtitles,
    } for x in database.execute(
        select(TableHistorySports.id,
               TableSportsLeagues.title.label('leagueTitle'),
               TableSportsEvents.title,
               TableSportsEvents.partName,
               TableHistorySports.language,
               TableSportsEvents.audio_language,
               TableHistorySports.video_path,
               TableSportsEvents.sceneName,
               TableHistorySports.score,
               TableHistorySports.score_out_of,
               TableHistorySports.sportsEventId,
               TableSportsEvents.sportarrLeagueId,
               TableHistorySports.subtitles_path,
               TableSportsEvents.path,
               TableSportsLeagues.profileId,
               TableSportsEventsSubtitles.path.label('external_subtitles'))
        .select_from(TableHistorySports)
        .join(TableSportsEvents, onclause=TableHistorySports.sportsEventId == TableSportsEvents.id)
        # The league comes from the event row, which is where the event is now.
        .join(TableSportsLeagues, onclause=TableSportsEvents.sportarrLeagueId == TableSportsLeagues.sportarrLeagueId)
        .join(TableSportsEventsSubtitles,
              onclause=TableHistorySports.sportsEventId == TableSportsEventsSubtitles.sportsEventId, isouter=True)
        .where(TableSportsEventsSubtitles.path.is_not(None)))
    .all() if _language_still_desired(x.language, x.profileId) and x.video_path == x.path]

    # Keep only upgradable subtitles that are still on disk, with the id they were first upgraded from. Two index
    # rows for one file would give the same history row twice, so each history row is searched once.
    events_data = list({x['id']: dict(x, original_id=events_to_upgrade.get(x['id'])) for x in events_data
                        if x['id'] in events_to_upgrade and x['subtitles_path'] == x['external_subtitles']}.values())

    count_event_to_upgrade = len(events_data)
    jobs_queue.update_job_progress(job_id=job_id, progress_max=count_event_to_upgrade)

    if count_event_to_upgrade == 0:
        jobs_queue.update_job_progress(job_id=job_id, progress_value='max')

    for i, event in enumerate(events_data, start=1):
        if job.cancel_event.is_set():
            raise JobCanceled

        providers_list = get_providers()

        event_title = f'{event["title"]} - {event["partName"]}' if event['partName'] else event['title']
        jobs_queue.update_job_progress(job_id=job_id, progress_value=i,
                                       progress_message=f'{event["leagueTitle"]} - {event_title}')

        if not providers_list and not can_run_without_providers("upgrade", 'sports'):
            # The default workflow upgrades through the providers only: without one, nothing can run.
            logging.info("BAZARR All providers are throttled")
            return

        language, is_forced, is_hi = parse_language_string(event['language'])
        if not language:
            continue
        if is_hi and not _is_hi_required(language, event['profileId']):
            is_hi = 'False'

        audio_language = resolve_audio_language(get_audio_profile_languages(event['audio_language']), fallback=None)

        # A sports event is scored as an episode, so the episode maximum applies.
        minimum_score = _upgrade_minimum_score(
            event['score'], settings.general.minimum_score_sports, event['score_out_of'] or MAX_SCORES['episode']
        )

        for result in generate_subtitles(path_mappings.path_replace_sports(event['video_path']),
                                         [(language, is_hi, is_forced)],
                                         audio_language,
                                         event['sceneName'] or None,
                                         event['leagueTitle'],
                                         'sports',
                                         event['profileId'],
                                         media_id=event['sportsEventId'],
                                         forced_minimum_score=minimum_score,
                                         is_upgrade=True,
                                         previous_subtitles_to_delete=path_mappings.path_replace_sports(
                                             event['subtitles_path']),
                                         job_id=job_id):
            # Every result is recorded, then published, before the search goes on. A result carrying its own
            # history action (translation source or translation) is not recorded as an upgrade.
            # history_log_sports refreshes the sports history page, so no other UI event is sent.
            finalize.record('sports', result, 3, event['sportsEventId'], event['sportarrLeagueId'],
                            upgraded_from_id=event['original_id'] or event['id'], follow_up="upgrade")
    jobs_queue.update_job_name(job_id=job_id, new_job_name='Tried to upgrade sports events subtitles')


def _upgradable_actions_condition(table: type, query_actions: list[int]) -> ColumnElement[bool]:
    """Select the history rows whose action allows an upgrade.

    A translation made by a subtitle workflow (action 6 with a ``workflowId``) stays upgradable even when manual
    actions are not upgraded. A manual translation has no ``workflowId`` and follows ``query_actions``.

    :param table: history table model.
    :param query_actions: actions allowed by the settings, from ``get_queries_condition_parameters``.
    :return: the SQL condition.
    """
    return or_(table.action.in_(query_actions), and_(table.action == 6, table.workflowId.is_not(None)))


def _superseding_condition(table: type, query_actions: list[int]) -> ColumnElement[bool]:
    """Select the history rows after which the earlier rows of the same path and language are not upgradable.

    A deletion always does, and so does a track a workflow extracted: its score is 100%. When manual actions are
    not upgraded, so does a manual replacement (manual download,
    upload, manual translation or extraction), so an upgrade never overwrites the file the user chose.

    :param table: history table model.
    :param query_actions: actions allowed by the settings, from ``get_queries_condition_parameters``.
    :return: the SQL condition.
    """
    replaced = or_(table.action == 0, and_(table.action == 7, table.workflowId.is_not(None)))
    if 2 in query_actions:
        return replaced
    # A translation or extraction made by a workflow has a ``workflowId``, a manual one does not.
    return or_(replaced, table.action.in_([2, 4]), and_(table.action.in_([6, 7]), table.workflowId.is_(None)))


def _upgrade_searches(media_type: MediaType, media_id: int | None, language: str,
                      cache: dict[tuple[int | None, str], bool]) -> bool:
    """Tell whether the upgrade job would search again for a subtitle of this media.

    A media with a custom workflow is only upgraded through a providers attempt for the language, so a subtitle
    whose workflow has none (for example a translation of an existing subtitle) is not upgradable.

    :param media_type: series, movie or sports.
    :param media_id: Sonarr episode id, Radarr movie id or sports event id of the history row.
    :param language: language of the history row, with its hi or forced modifier.
    :param cache: answers already computed during this query, by media id and language.
    :return: ``True`` if the upgrade searches.
    """
    code2 = parse_language_string(language)[0]
    key = (media_id, code2)
    if key not in cache:
        cache[key] = upgrade_searches(media_type, media_id, code2)
        if not cache[key]:
            logging.debug(f"The workflow of {media_type} {media_id} has no providers attempt to upgrade {code2}, "
                          f"so it is not upgradable.")
    return cache[key]


def get_queries_condition_parameters():
    days_to_upgrade_subs = settings.general.days_to_upgrade_subs
    minimum_timestamp = (datetime.now() - timedelta(days=int(days_to_upgrade_subs)))

    if settings.general.upgrade_manual:
        query_actions = [1, 2, 3, 4, 6]
    else:
        query_actions = [1, 3]

    return [minimum_timestamp, query_actions]


def parse_language_string(language_string):
    if not isinstance(language_string, str):
        return ['', "False", "False"]

    language_string = language_string.strip()
    if not language_string:
        return ['', "False", "False"]

    if language_string.endswith('forced'):
        language = language_string.split(':')[0]
        is_forced = "True"
        is_hi = "False"
    elif language_string.endswith('hi'):
        language = language_string.split(':')[0]
        is_forced = "False"
        is_hi = "True"
    else:
        language = language_string.split(':')[0]
        is_forced = "False"
        is_hi = "False"

    return [language, is_forced, is_hi]


def _upgrade_minimum_score(score, minimum_score, score_out_of):
    try:
        return max(int(score), int(round(minimum_score * score_out_of / 100, 0)))
    except (TypeError, ValueError):
        return None


def get_upgradable_episode_subtitles(history_id_list: list[int] | None = None) -> dict[int, int | None]:
    """Map each upgradable episode history id to the history id it was first upgraded from, or None.

    A subtitle whose media has a custom workflow without a providers attempt for its language is left out: the
    upgrade job would not search for it.

    :param history_id_list: if given, only these history ids are considered.
    :return: the upgradable history ids, with the id they were first upgraded from.
    """
    if not settings.general.upgrade_subs:
        # return an empty set of rows
        logging.debug("Subtitles upgrade is disabled so we wont go further.")
        return {}

    minimum_timestamp, query_actions = get_queries_condition_parameters()
    logging.debug(f"Minimum timestamp used for subtitles upgrade: {minimum_timestamp}")
    logging.debug(f"These actions are considered for subtitles upgrade: {query_actions}")

    logging.debug("Determining upgradable episode subtitles")
    last_since_delete_subquery = (
        select(TableHistory.video_path,
               TableHistory.language,
               func.max(TableHistory.id).label('last_delete_id'))
        .group_by(TableHistory.video_path, TableHistory.language)
        .where(_superseding_condition(TableHistory, query_actions))
        .subquery()
    )

    max_id_timestamp = select(TableHistory.video_path,
                              TableHistory.language,
                              func.max(TableHistory.timestamp).label('timestamp')) \
        .outerjoin(last_since_delete_subquery, onclause=and_(
            TableHistory.video_path == last_since_delete_subquery.c.video_path,
            TableHistory.language == last_since_delete_subquery.c.language)) \
        .group_by(TableHistory.video_path, TableHistory.language) \
        .where(and_(_upgradable_actions_condition(TableHistory, query_actions),
                    or_(last_since_delete_subquery.c.last_delete_id.is_(None),
                        TableHistory.id > last_since_delete_subquery.c.last_delete_id))) \
        .distinct() \
        .subquery()

    upgradable_episodes_conditions = [_upgradable_actions_condition(TableHistory, query_actions),
                                      (TableHistory.timestamp > minimum_timestamp),
                                      or_(and_(TableHistory.score.is_(None), TableHistory.action == 6),
                                      (TableHistory.score < TableHistory.score_out_of - 3))]
    upgradable_episodes_conditions += get_exclusion_clause('series')
    subtitles_to_upgrade = database.execute(
        select(TableHistory.id,
               TableHistory.video_path,
               TableHistory.language,
               TableHistory.upgradedFromId,
               TableHistory.sonarrEpisodeId)
        .select_from(TableHistory)
        .join(TableShows, onclause=TableHistory.sonarrSeriesId == TableShows.sonarrSeriesId)
        .join(TableEpisodes, onclause=TableHistory.sonarrEpisodeId == TableEpisodes.sonarrEpisodeId)
        .join(max_id_timestamp, onclause=and_(TableHistory.video_path == max_id_timestamp.c.video_path,
                                              TableHistory.language == max_id_timestamp.c.language,
                                              max_id_timestamp.c.timestamp == TableHistory.timestamp))
        .where(reduce(operator.and_, upgradable_episodes_conditions))
        .order_by(TableHistory.timestamp.desc())) \
        .all()
    logging.debug(f"{len(subtitles_to_upgrade)} subtitles are candidates and we've selected the latest timestamp for "
                  f"each of them.")

    upgradable_episode_subtitles = {}
    searches: dict[tuple[int | None, str], bool] = {}
    for subtitle_to_upgrade in subtitles_to_upgrade:
        # exclude subtitles that are not in history_id_list if provided
        if history_id_list and subtitle_to_upgrade.id not in history_id_list:
            continue

        # exclude subtitles with ID that as been "upgraded from" and shouldn't be considered
        if any(x.upgradedFromId == subtitle_to_upgrade.id for x in subtitles_to_upgrade):
            logging.debug(f"TableHistory ID {subtitle_to_upgrade.id} is the original subtitles event and has already "
                          f"been upgraded so we'll skip it.")
            continue

        # exclude subtitles that the workflow of their media would not search again
        if not _upgrade_searches('series', subtitle_to_upgrade.sonarrEpisodeId, subtitle_to_upgrade.language,
                                 searches):
            continue

        # check if we have the original subtitles ID in database
        if subtitle_to_upgrade.upgradedFromId:
            upgradable_episode_subtitles.update({subtitle_to_upgrade.id: subtitle_to_upgrade.upgradedFromId})
            logging.debug(f"The original subtitles ID for TableHistory ID {subtitle_to_upgrade.id} stored in DB is: "
                          f"{subtitle_to_upgrade.upgradedFromId}")
            continue
        else:
            upgradable_episode_subtitles.update({subtitle_to_upgrade.id: None})
            logging.debug(f"It seems to be the first time we've seen this TableHistory ID {subtitle_to_upgrade.id}.")
            continue

    logging.debug(f"We've found {len(upgradable_episode_subtitles)} episode subtitles IDs to be upgradable")
    return upgradable_episode_subtitles


def get_upgradable_movies_subtitles(history_id_list: list[int] | None = None) -> dict[int, int | None]:
    """Map each upgradable movie history id to the history id it was first upgraded from, or None.

    A subtitle whose media has a custom workflow without a providers attempt for its language is left out: the
    upgrade job would not search for it.

    :param history_id_list: if given, only these history ids are considered.
    :return: the upgradable history ids, with the id they were first upgraded from.
    """
    if not settings.general.upgrade_subs:
        # return an empty set of rows
        logging.debug("Subtitles upgrade is disabled so we won't go further.")
        return {}

    minimum_timestamp, query_actions = get_queries_condition_parameters()
    logging.debug(f"Minimum timestamp used for subtitles upgrade: {minimum_timestamp}")
    logging.debug(f"These actions are considered for subtitles upgrade: {query_actions}")

    logging.debug("Determining upgradable movie subtitles")
    last_since_delete_subquery = (
        select(TableHistoryMovie.video_path,
               TableHistoryMovie.language,
               func.max(TableHistoryMovie.id).label('last_delete_id'))
        .group_by(TableHistoryMovie.video_path, TableHistoryMovie.language)
        .where(_superseding_condition(TableHistoryMovie, query_actions))
        .subquery()
    )

    max_id_timestamp = select(TableHistoryMovie.video_path,
                              TableHistoryMovie.language,
                              func.max(TableHistoryMovie.timestamp).label('timestamp')) \
        .outerjoin(last_since_delete_subquery, onclause=and_(
            TableHistoryMovie.video_path == last_since_delete_subquery.c.video_path,
            TableHistoryMovie.language == last_since_delete_subquery.c.language)) \
        .group_by(TableHistoryMovie.video_path, TableHistoryMovie.language) \
        .where(and_(_upgradable_actions_condition(TableHistoryMovie, query_actions),
                    or_(last_since_delete_subquery.c.last_delete_id.is_(None),
                        TableHistoryMovie.id > last_since_delete_subquery.c.last_delete_id))) \
        .distinct() \
        .subquery()

    upgradable_movies_conditions = [_upgradable_actions_condition(TableHistoryMovie, query_actions),
                                    (TableHistoryMovie.timestamp > minimum_timestamp),
                                    or_(and_(TableHistoryMovie.score.is_(None), TableHistoryMovie.action == 6),
                                    (TableHistoryMovie.score < TableHistoryMovie.score_out_of - 3))]
    upgradable_movies_conditions += get_exclusion_clause('movie')
    subtitles_to_upgrade = database.execute(
        select(TableHistoryMovie.id,
               TableHistoryMovie.video_path,
               TableHistoryMovie.language,
               TableHistoryMovie.upgradedFromId,
               TableHistoryMovie.radarrId)
        .select_from(TableHistoryMovie)
        .join(TableMovies, onclause=TableHistoryMovie.radarrId == TableMovies.radarrId)
        .join(max_id_timestamp, onclause=and_(TableHistoryMovie.video_path == max_id_timestamp.c.video_path,
                                              TableHistoryMovie.language == max_id_timestamp.c.language,
                                              max_id_timestamp.c.timestamp == TableHistoryMovie.timestamp))
        .where(reduce(operator.and_, upgradable_movies_conditions))
        .order_by(TableHistoryMovie.timestamp.desc())) \
        .all()
    logging.debug(f"{len(subtitles_to_upgrade)} subtitles are candidates and we've selected the latest timestamp for "
                  f"each of them.")

    upgradable_movie_subtitles = {}
    searches: dict[tuple[int | None, str], bool] = {}
    for subtitle_to_upgrade in subtitles_to_upgrade:
        # exclude subtitles that are not in history_id_list if provided
        if history_id_list and subtitle_to_upgrade.id not in history_id_list:
            continue

        # exclude subtitles with ID that as been "upgraded from" and shouldn't be considered
        if any(x.upgradedFromId == subtitle_to_upgrade.id for x in subtitles_to_upgrade):
            logging.debug(f"TableHistoryMovie ID {subtitle_to_upgrade.id} is the original subtitles event and has "
                          f"already been upgraded so we'll skip it.")
            continue

        # exclude subtitles that the workflow of their media would not search again
        if not _upgrade_searches('movie', subtitle_to_upgrade.radarrId, subtitle_to_upgrade.language,
                                 searches):
            continue

        # check if we have the original subtitles ID in database
        if subtitle_to_upgrade.upgradedFromId:
            upgradable_movie_subtitles.update({subtitle_to_upgrade.id: subtitle_to_upgrade.upgradedFromId})
            logging.debug(f"The original subtitles ID for TableHistoryMovie ID {subtitle_to_upgrade.id} stored in DB "
                          f"is: {subtitle_to_upgrade.upgradedFromId}")
            continue
        else:
            upgradable_movie_subtitles.update({subtitle_to_upgrade.id: None})
            logging.debug(f"It seems to be the first time we've seen this TableHistoryMovie ID "
                          f"{subtitle_to_upgrade.id}.")
            continue

    logging.debug(f"We've found {len(upgradable_movie_subtitles)} movie subtitles IDs to be upgradable")
    return upgradable_movie_subtitles


def get_upgradable_sports_subtitles(history_id_list: list[int] | None = None) -> dict[int, int | None]:
    """Map each upgradable sports history id to the history id it was first upgraded from, or None.

    A subtitle whose media has a custom workflow without a providers attempt for its language is left out: the
    upgrade job would not search for it.

    :param history_id_list: if given, only these history ids are considered.
    :return: the upgradable history ids, with the id they were first upgraded from.
    """
    if not settings.general.upgrade_subs:
        # return an empty set of rows
        logging.debug("Subtitles upgrade is disabled so we won't go further.")
        return {}

    minimum_timestamp, query_actions = get_queries_condition_parameters()
    logging.debug(f"Minimum timestamp used for subtitles upgrade: {minimum_timestamp}")
    logging.debug(f"These actions are considered for subtitles upgrade: {query_actions}")

    logging.debug("Determining upgradable sports events subtitles")
    last_since_delete_subquery = (
        select(TableHistorySports.video_path,
               TableHistorySports.language,
               func.max(TableHistorySports.id).label('last_delete_id'))
        .group_by(TableHistorySports.video_path, TableHistorySports.language)
        .where(_superseding_condition(TableHistorySports, query_actions))
        .subquery()
    )

    max_id_timestamp = select(TableHistorySports.video_path,
                              TableHistorySports.language,
                              func.max(TableHistorySports.timestamp).label('timestamp')) \
        .outerjoin(last_since_delete_subquery, onclause=and_(
            TableHistorySports.video_path == last_since_delete_subquery.c.video_path,
            TableHistorySports.language == last_since_delete_subquery.c.language)) \
        .group_by(TableHistorySports.video_path, TableHistorySports.language) \
        .where(and_(_upgradable_actions_condition(TableHistorySports, query_actions),
                    or_(last_since_delete_subquery.c.last_delete_id.is_(None),
                        TableHistorySports.id > last_since_delete_subquery.c.last_delete_id))) \
        .distinct() \
        .subquery()

    upgradable_sports_conditions = [_upgradable_actions_condition(TableHistorySports, query_actions),
                                    (TableHistorySports.timestamp > minimum_timestamp),
                                    or_(and_(TableHistorySports.score.is_(None), TableHistorySports.action == 6),
                                    (TableHistorySports.score < TableHistorySports.score_out_of - 3))]
    upgradable_sports_conditions += get_exclusion_clause('sports')
    subtitles_to_upgrade = database.execute(
        select(TableHistorySports.id,
               TableHistorySports.video_path,
               TableHistorySports.language,
               TableHistorySports.upgradedFromId,
               TableHistorySports.sportsEventId)
        .select_from(TableHistorySports)
        .join(TableSportsEvents, onclause=TableHistorySports.sportsEventId == TableSportsEvents.id)
        .join(TableSportsLeagues, onclause=TableSportsEvents.sportarrLeagueId == TableSportsLeagues.sportarrLeagueId)
        .join(max_id_timestamp, onclause=and_(TableHistorySports.video_path == max_id_timestamp.c.video_path,
                                              TableHistorySports.language == max_id_timestamp.c.language,
                                              max_id_timestamp.c.timestamp == TableHistorySports.timestamp))
        .where(reduce(operator.and_, upgradable_sports_conditions))
        .order_by(TableHistorySports.timestamp.desc())) \
        .all()
    logging.debug(f"{len(subtitles_to_upgrade)} subtitles are candidates and we've selected the latest timestamp for "
                  f"each of them.")

    upgradable_sports_subtitles = {}
    searches: dict[tuple[int | None, str], bool] = {}
    for subtitle_to_upgrade in subtitles_to_upgrade:
        # exclude subtitles that are not in history_id_list if provided
        if history_id_list and subtitle_to_upgrade.id not in history_id_list:
            continue

        # exclude subtitles with ID that as been "upgraded from" and shouldn't be considered
        if any(x.upgradedFromId == subtitle_to_upgrade.id for x in subtitles_to_upgrade):
            logging.debug(f"TableHistorySports ID {subtitle_to_upgrade.id} is the original subtitles event and has "
                          f"already been upgraded so we'll skip it.")
            continue

        # exclude subtitles that the workflow of their media would not search again
        if not _upgrade_searches('sports', subtitle_to_upgrade.sportsEventId, subtitle_to_upgrade.language,
                                 searches):
            continue

        # the original subtitles ID is kept so every upgrade points at the first download
        upgradable_sports_subtitles.update({subtitle_to_upgrade.id: subtitle_to_upgrade.upgradedFromId})

    logging.debug(f"We've found {len(upgradable_sports_subtitles)} sports events subtitles IDs to be upgradable")
    return upgradable_sports_subtitles


def _language_still_desired(language, profile_id):
    if not profile_id:
        return False

    profile = get_profiles_list(profile_id)
    if not isinstance(profile, dict):
        return False

    if language in _language_from_items(profile.get('items', [])):
        return True
    else:
        return False


def _language_from_items(items):
    results = []
    if not isinstance(items, list):
        return results

    for item in items:
        if not isinstance(item, dict):
            continue

        language = item.get('language')
        if not isinstance(language, str) or not language.strip():
            continue

        if str(item.get('forced')) == 'True':
            results.append(f'{language}:forced')
        elif str(item.get('hi')) == 'True':
            results.append(f'{language}:hi')
        elif item.get('hi') == HI_EXCLUDED:
            results.append(language)
        else:
            results.append(language)
            results.append(f'{language}:hi')
    return results


def _is_hi_required(language, profile_id):
    profile = get_profiles_list(profile_id=profile_id)
    if not isinstance(language, str):
        return False
    if not isinstance(profile, dict):
        return False

    items = profile.get('items')
    if not isinstance(items, list):
        return False

    base_language = language.split(':')[0]
    for item in items:
        if not isinstance(item, dict):
            continue
        if base_language == item.get('language') and str(item.get('hi')) == 'True':
            return True
    return False
