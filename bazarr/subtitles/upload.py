# coding=utf-8
# fmt: off

import os
import sys
import logging

from subzero.language import Language
from subliminal_patch.core import save_subtitles
from subliminal_patch.subtitle import Subtitle
from subliminal_patch.score import MAX_SCORES
from pysubs2.formats import get_format_identifier

from languages.get_languages import language_from_alpha3, alpha2_from_alpha3, alpha3_from_alpha2
from app.config import settings, get_array_from
from utilities.helper import get_target_folder, force_unicode
from utilities.post_processing import pp_replace, set_chmod
from utilities.path_mappings import path_mappings
from radarr.history import history_log_movie
from radarr.notify import notify_radarr
from sonarr.history import history_log
from sonarr.notify import notify_sonarr
from languages.custom_lang import CustomLanguage
from app.database import (TableEpisodes, TableMovies, TableShows, TableSportsEvents, TableSportsLeagues,
                          get_profiles_list, get_audio_profile_languages, database, select)
from app.jobs_queue import jobs_queue
from app.event_handler import event_stream
from app.notifier import send_notifications
from app.notifier import send_notifications_movie
from app.notifier import send_notifications_sports
from subtitles.indexer.series import store_subtitles
from subtitles.indexer.movies import store_subtitles_movie
from subtitles.indexer.sports import store_subtitles_sports
from sportarr.history import history_log_sports
from sportarr.media_refresh import refresh_sports_media_servers
from subtitles.processing import ProcessSubtitlesResult

from .sync import sync_subtitles
from .post_processing import postprocessing
from plex.operations import plex_set_movie_added_date_now, plex_set_episode_added_date_now, plex_refresh_item
from jellyfin.operations import jellyfin_refresh_item


def _get_profile_original_format(profile_id):
    profile = get_profiles_list(profile_id)
    if not isinstance(profile, dict):
        return False

    return bool(profile.get("originalFormat", 0))


def _get_audio_language_payload(audio_languages):
    empty_audio_language = {'name': '', 'code2': '', 'code3': ''}
    if not isinstance(audio_languages, list) or not audio_languages:
        return empty_audio_language

    first_audio_language = audio_languages[0]
    if not isinstance(first_audio_language, dict):
        return empty_audio_language

    return {
        key: value if isinstance(value := first_audio_language.get(key), str) else ''
        for key in empty_audio_language
    }


def manual_upload_subtitle(path, language, forced, hi, media_type, subtitle, filename, audio_language, job_id=None,
                           sonarrSeriesId=None, sonarrEpisodeId=None, radarrId=None, sportarrLeagueId=None,
                           sportsEventId=None):
    if not job_id:
        return jobs_queue.add_job_from_function(f"Uploading {filename}", is_progress=False)

    logging.debug(f'BAZARR Manually uploading subtitles: {filename}')

    single = settings.general.single_language

    use_postprocessing = settings.general.use_postprocessing
    postprocessing_cmd = settings.general.postprocessing_cmd

    chmod = int(settings.general.chmod, 8) if not sys.platform.startswith(
        'win') and settings.general.chmod_enabled else None

    language = alpha3_from_alpha2(language)

    custom = CustomLanguage.from_value(language, "alpha3")
    if custom is None:
        lang_obj = Language(language)
    else:
        lang_obj = custom.subzero_language()

    if hi:
        lang_obj = Language.rebuild(lang_obj, hi=True)

    if forced:
        lang_obj = Language.rebuild(lang_obj, forced=True)

    if media_type == 'series':
        episode_metadata = database.execute(
            select(TableEpisodes.sonarrSeriesId,
                   TableEpisodes.sonarrEpisodeId,
                   TableEpisodes.season,
                   TableEpisodes.episode,
                   TableShows.profileId,
                   TableShows.imdbId,
                   TableShows.tvdbId)
            .select_from(TableEpisodes)
            .join(TableShows)
            .where(TableEpisodes.sonarrEpisodeId == sonarrEpisodeId)) \
            .first()

        if episode_metadata:
            use_original_format = _get_profile_original_format(episode_metadata.profileId)
        else:
            return
    elif media_type == 'sports':
        sports_metadata = database.execute(
            select(TableSportsEvents.id,
                   TableSportsEvents.sportarrLeagueId,
                   TableSportsLeagues.profileId)
            .select_from(TableSportsEvents)
            .join(TableSportsLeagues)
            .where(TableSportsEvents.id == sportsEventId)) \
            .first()

        if sports_metadata:
            use_original_format = _get_profile_original_format(sports_metadata.profileId)
        else:
            return
    else:
        movie_metadata = database.execute(
            select(TableMovies.radarrId, TableMovies.profileId,
                   TableMovies.imdbId, TableMovies.tmdbId)
            .where(TableMovies.radarrId == radarrId)) \
            .first()

        if movie_metadata:
            use_original_format = _get_profile_original_format(movie_metadata.profileId)
        else:
            return

    audio_language = _get_audio_language_payload(get_audio_profile_languages(audio_language))

    sub = Subtitle(
        lang_obj,
        mods=get_array_from(settings.general.subzero_mods),
        original_format=use_original_format
    )

    sub.content = subtitle.getvalue()
    if not sub.is_valid():
        logging.exception(f'BAZARR Invalid subtitle file: {filename}')
        sub.mods = None

    if settings.general.utf8_encode:
        sub.set_encoding("utf-8")

    try:
        sub.format = (get_format_identifier(os.path.splitext(filename)[1]),)
    except Exception:
        pass

    saved_subtitles = []
    try:
        # ensure that formats must be a tuple of strings
        sub_format = (sub.format,) if isinstance(sub.format, str) else sub.format
        saved_subtitles = save_subtitles(path,
                                         [sub],
                                         single=single,
                                         tags=None,  # fixme
                                         m49_language_tag=settings.general.use_m49_language_tag,
                                         directory=get_target_folder(path),
                                         chmod=chmod,
                                         formats=sub_format if use_original_format else ("srt",),
                                         path_decoder=force_unicode)
    except Exception as e:
        logging.exception(f'BAZARR Error saving Subtitles file to disk for this file {path}: {str(e)}')
        return

    if len(saved_subtitles) < 1:
        logging.exception(f'BAZARR Error saving Subtitles file to disk for this file: {path}')
        return

    subtitle_path = saved_subtitles[0].storage_path

    if hi:
        modifier_string = " HI"
    elif forced:
        modifier_string = " forced"
    else:
        modifier_string = ""

    if hi:
        modifier_code = ":hi"
    elif forced:
        modifier_code = ":forced"
    else:
        modifier_code = ""
    uploaded_language_code3 = language + modifier_code
    uploaded_language = language_from_alpha3(language) + modifier_string
    uploaded_language_code2 = alpha2_from_alpha3(language) + modifier_code

    if use_postprocessing:
        # A league takes the series slot and an event takes the episode slot. A
        # sports event is the equivalent of an episode.
        args = pp_replace(postprocessing_cmd, path, subtitle_path, uploaded_language, uploaded_language_code2,
                          uploaded_language_code3, audio_language['name'], audio_language['code2'],
                          audio_language['code3'], 100, "1", "manual", "user", "unknown",
                          sonarrSeriesId or sportarrLeagueId,
                          sonarrEpisodeId or sportsEventId or radarrId,)
        postprocessing(args, path)
        set_chmod(subtitles_path=subtitle_path)

    if media_type == 'series':
        # notify Sonarr once the queued sync job is done so it sees the synced file
        sync_subtitles(video_path=path, srt_path=subtitle_path, srt_lang=uploaded_language_code2, percent_score=100,
                       sonarr_series_id=episode_metadata.sonarrSeriesId, forced=forced, hi=hi,
                       sonarr_episode_id=episode_metadata.sonarrEpisodeId,
                       callback=lambda: notify_sonarr(episode_metadata.sonarrSeriesId))
        reversed_path = path_mappings.path_replace_reverse(path)
        reversed_subtitles_path = path_mappings.path_replace_reverse(subtitle_path)
        event_stream(type='series', action='update', payload=episode_metadata.sonarrSeriesId)
        event_stream(type='episode-wanted', action='delete', payload=episode_metadata.sonarrEpisodeId)
    elif media_type == 'sports':
        # Sportarr does not index subtitles. Refresh the media servers once the
        # queued sync job is done so they see the synced file.
        sync_subtitles(video_path=path, srt_path=subtitle_path, srt_lang=uploaded_language_code2, percent_score=100,
                       sportarr_league_id=sports_metadata.sportarrLeagueId, forced=forced, hi=hi,
                       sports_event_id=sports_metadata.id,
                       callback=lambda: refresh_sports_media_servers(path))
        reversed_path = path_mappings.path_replace_reverse_sports(path)
        reversed_subtitles_path = path_mappings.path_replace_reverse_sports(subtitle_path)
        event_stream(type='sports-league', action='update', payload=sports_metadata.sportarrLeagueId)
        event_stream(type='sports-event-wanted', action='delete', payload=sports_metadata.id)
    else:
        # notify Radarr once the queued sync job is done so it sees the synced file
        sync_subtitles(video_path=path, srt_path=subtitle_path, srt_lang=uploaded_language_code2, percent_score=100,
                       radarr_id=movie_metadata.radarrId, forced=forced, hi=hi,
                       callback=lambda: notify_radarr(movie_metadata.radarrId))
        reversed_path = path_mappings.path_replace_reverse_movie(path)
        reversed_subtitles_path = path_mappings.path_replace_reverse_movie(subtitle_path)
        event_stream(type='movie', action='update', payload=movie_metadata.radarrId)
        event_stream(type='movie-wanted', action='delete', payload=movie_metadata.radarrId)

    result = ProcessSubtitlesResult(message=f"{language_from_alpha3(language)}{modifier_string} Subtitles manually "
                                            "uploaded.",
                                    reversed_path=reversed_path,
                                    downloaded_language_code2=uploaded_language_code2,
                                    downloaded_provider=None,
                                    score=None,
                                    forced=None,
                                    subtitle_id=None,
                                    reversed_subtitles_path=reversed_subtitles_path,
                                    hearing_impaired=None)

    if not result:
        media_name = {'series': 'episode', 'sports': 'sports event'}.get(media_type, 'movie')
        logging.debug(f"BAZARR unable to process subtitles for this {media_name}: {path}")
    else:
        provider = "manual"
        if media_type == 'series':
            store_subtitles(sonarrEpisodeId)
            history_log(4, sonarrSeriesId, sonarrEpisodeId, result, fake_provider=provider,
                        fake_score=MAX_SCORES['episode'])
            if not settings.general.dont_notify_manual_actions:
                send_notifications(sonarrSeriesId, sonarrEpisodeId, result.message)
            if settings.general.use_plex:
                if settings.plex.update_series_library:
                    plex_refresh_item(episode_metadata.imdbId, is_movie=False,
                                      season=episode_metadata.season, episode=episode_metadata.episode)
                if settings.plex.set_episode_added:
                    plex_set_episode_added_date_now(episode_metadata)
            if settings.general.use_jellyfin and settings.jellyfin.update_series_library:
                jellyfin_refresh_item(episode_metadata.imdbId, is_movie=False,
                                      season=episode_metadata.season, episode=episode_metadata.episode,
                                      tvdb_id=episode_metadata.tvdbId)
        elif media_type == 'sports':
            store_subtitles_sports(sportsEventId)
            # A sports event is scored as an episode, so it uses the episode
            # maximum score.
            history_log_sports(4, sports_metadata.sportarrLeagueId, sportsEventId, result, fake_provider=provider,
                               fake_score=MAX_SCORES['episode'])
            if not settings.general.dont_notify_manual_actions:
                send_notifications_sports(sports_metadata.sportarrLeagueId, sportsEventId, result.message)
        else:
            store_subtitles_movie(radarrId)
            history_log_movie(4, radarrId, result, fake_provider=provider, fake_score=MAX_SCORES['movie'])
            if not settings.general.dont_notify_manual_actions:
                send_notifications_movie(radarrId, result.message)
            if settings.general.use_plex:
                if settings.plex.update_movie_library:
                    plex_refresh_item(movie_metadata.imdbId, is_movie=True,
                                      tmdb_id=movie_metadata.tmdbId)
                if settings.plex.set_movie_added:
                    plex_set_movie_added_date_now(movie_metadata)
            if settings.general.use_jellyfin and settings.jellyfin.update_movie_library:
                jellyfin_refresh_item(movie_metadata.imdbId, is_movie=True,
                                      tmdb_id=movie_metadata.tmdbId)

    return '', 204
