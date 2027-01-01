# coding=utf-8
# fmt: off

import os
import sys
import logging
from collections.abc import Callable
from io import BytesIO
from typing import Any

from subzero.language import Language
from subliminal_patch.core import save_subtitles
from subliminal_patch.subtitle import Subtitle
from subliminal_patch.score import MAX_SCORES
from pysubs2.formats import get_format_identifier

from languages.get_languages import language_from_alpha3, alpha2_from_alpha3, alpha3_from_alpha2
from app.config import settings, get_array_from
from utilities.helper import get_target_folder, force_unicode
from utilities.path_mappings import path_mappings
from languages.custom_lang import CustomLanguage
from app.database import (TableEpisodes, TableMovies, TableShows, TableSportsEvents, TableSportsLeagues,
                          get_profiles_list, get_audio_profile_languages, database, select)
from app.jobs_queue import jobs_queue
from subtitles.processing import ProcessSubtitlesResult
from subtitles.sync import sync_subtitles
from subtitles.workflows import custom as custom_workflow, publishing
from subtitles.workflows import engine, finalize
from subtitles.workflows.model import Artifact, MediaType, RunContext, StepOutcome, Transform
from subtitles.workflows.steps import command as command_step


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


def manual_upload_subtitle(path: str, language: str, forced: bool, hi: bool, media_type: MediaType, subtitle: BytesIO,
                           filename: str, audio_language: str, job_id: int | None = None,
                           sonarrSeriesId: int | None = None, sonarrEpisodeId: int | None = None,
                           radarrId: int | None = None, sportarrLeagueId: int | None = None,
                           sportsEventId: int | None = None) -> Any:
    """Save a subtitle file uploaded by the user, run the final steps of the workflow, record it, then publish it.

    Without a job id, the call is queued as a job and returns. The modifications of the settings are applied while
    saving. The final steps run through the workflow engine with upload's own command values and no score
    condition. The command runs before the recording. The synchronization is queued after the recording, with a
    score of 100 and the language code with its hi or forced modifier; its job then notifies Sonarr or Radarr,
    refreshes Plex and Jellyfin (or refreshes the sports media servers) and calls the external webhook. Without a
    synchronization job, this publication follows the recording directly.

    With a custom workflow, its available final steps run instead, in its order, none of them required (the
    uploaded file is never removed). Their score conditions see a score of 100%. The command runs with the text of
    its step and the values of an upload. The mods of a first unconditional ``mods`` step are applied while saving.

    :param path: local path of the video file.
    :param language: two letter code of the subtitle language.
    :param forced: the subtitle is forced.
    :param hi: the subtitle is hearing impaired.
    :param media_type: series, movie or sports.
    :param subtitle: content of the uploaded file.
    :param filename: name of the uploaded file, which gives its format.
    :param audio_language: audio language of the media, as stored in the database.
    :param job_id: id of the running job.
    :param sonarrSeriesId: Sonarr series id, for an episode.
    :param sonarrEpisodeId: Sonarr episode id, for an episode.
    :param radarrId: Radarr movie id, for a movie.
    :param sportarrLeagueId: Sportarr league id, for a sports event.
    :param sportsEventId: sports event id, for a sports event.
    :return: the queued job, ``None`` if the media is unknown or the file could not be saved, else ``('', 204)``.
    """
    if not job_id:
        return jobs_queue.add_job_from_function(f"Uploading {filename}", is_progress=False)

    logging.debug(f'BAZARR Manually uploading subtitles: {filename}')

    single = settings.general.single_language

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

    workflow = engine.media_final_steps_workflow(media_type, sonarrEpisodeId if media_type == 'series'
                                                 else sportsEventId if media_type == 'sports' else radarrId)
    if workflow is None:
        save_mods = get_array_from(settings.general.subzero_mods)
    else:
        save_mods = list(custom_workflow.save_time_mods(workflow.final_steps))

    sub = Subtitle(
        lang_obj,
        mods=save_mods,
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

    ctx = publishing.final_steps_context("upload", media_type, path, audio_language['name'] or None, job_id,
                                         workflow=workflow)
    # A custom workflow enables its synchronization itself and has already checked its score condition.
    sync_flags = {'apply_global_threshold': False, 'enabled_by_workflow': True} if workflow is not None else {}
    ctx.save_mods = tuple(sub.mods) if sub.mods else ()
    if media_type == 'series':
        metadata = episode_metadata
        ctx.sonarr_series_id = episode_metadata.sonarrSeriesId
        ctx.sonarr_episode_id = episode_metadata.sonarrEpisodeId
        sync_ids = {'sonarr_series_id': episode_metadata.sonarrSeriesId,
                    'sonarr_episode_id': episode_metadata.sonarrEpisodeId}
        max_score = MAX_SCORES['episode']
    elif media_type == 'sports':
        metadata = sports_metadata
        ctx.sportarr_league_id = sports_metadata.sportarrLeagueId
        ctx.sports_event_id = sports_metadata.id
        sync_ids = {'sportarr_league_id': sports_metadata.sportarrLeagueId,
                    'sports_event_id': sports_metadata.id}
        # A sports event is scored as an episode, so it uses the episode maximum score.
        max_score = MAX_SCORES['episode']
    else:
        metadata = movie_metadata
        ctx.radarr_id = movie_metadata.radarrId
        sync_ids = {'radarr_id': movie_metadata.radarrId}
        max_score = MAX_SCORES['movie']

    artifact = Artifact(path=subtitle_path, language=lang_obj, source="upload", provider=None, score=max_score,
                        max_score=max_score, subtitle=None)

    def _run_upload_command(step_ctx: RunContext, step_artifact: Artifact, transform: Transform) -> StepOutcome:
        """Run the command of a step with the values of an upload, whatever the global score threshold.

        :param step_ctx: run state.
        :param step_artifact: uploaded file.
        :param transform: command step.
        :return: the outcome; the artifact is unchanged.
        """
        # A league takes the series slot and an event takes the episode slot. A
        # sports event is the equivalent of an episode.
        command = transform.command if transform.command is not None else settings.general.postprocessing_cmd
        status = command_step.run_command(command=command,
                                          media_type=step_ctx.media_type,
                                          path=step_ctx.path,
                                          subtitle_path=step_artifact.path,
                                          language=uploaded_language,
                                          language_code2=uploaded_language_code2,
                                          language_code3=uploaded_language_code3,
                                          audio_language=audio_language['name'],
                                          audio_language_code2=audio_language['code2'],
                                          audio_language_code3=audio_language['code3'],
                                          score=100,
                                          subtitle_id="1",
                                          provider="manual",
                                          uploader="user",
                                          release_info="unknown",
                                          series_id=sonarrSeriesId or sportarrLeagueId,
                                          episode_id=sonarrEpisodeId or sportsEventId or radarrId,
                                          apply_global_threshold=False)
        return StepOutcome(status, step_artifact)

    def _queue_upload_sync(step_ctx: RunContext, final: Artifact, callback: Callable[[], None]) -> bool:
        """Queue the synchronization of the uploaded file with a score of 100; its job then runs ``callback``.

        The language code keeps its hi or forced modifier, as upload always passed it. The job of a custom workflow
        ignores the global enable setting and score threshold.

        :param step_ctx: run state.
        :param final: uploaded file after the steps that precede the synchronization.
        :param callback: the steps after the synchronization, then the publication.
        :return: ``True``: a job was requested.
        """
        sync_subtitles(video_path=path, srt_path=final.path, srt_lang=uploaded_language_code2, percent_score=100,
                       forced=forced, hi=hi, callback=callback, **sync_ids, **sync_flags)
        return True

    def _publish_upload(final: Artifact) -> None:
        """Publish the upload: Sonarr or Radarr, Plex and Jellyfin (or the sports media servers), external webhook.

        The webhook gets the plain language name, without the hi or forced modifier, as for a download.

        :param final: uploaded file after the final steps.
        :return: None
        """
        finalize.publish(media_type, path, metadata, subtitle_path=final.path,
                         language=language_from_alpha3(language), movie_refresh_first=True)

    overrides = {"command": _run_upload_command}
    if sub.mods is None:
        # An invalid file is saved without modifications and none are applied afterwards.
        overrides["mods"] = _skip_step
    pending, final = publishing.run_final_steps_and_file(ctx, artifact, _publish_upload, overrides=overrides,
                                                         hand_off=_queue_upload_sync)
    # A step may have renamed the file.
    subtitle_path = final.path

    try:
        if media_type == 'series':
            reversed_path = path_mappings.path_replace_reverse(path)
            reversed_subtitles_path = path_mappings.path_replace_reverse(subtitle_path)
            finalize.announce('series', episode_metadata.sonarrEpisodeId, episode_metadata.sonarrSeriesId,
                              upload=True)
        elif media_type == 'sports':
            reversed_path = path_mappings.path_replace_reverse_sports(path)
            reversed_subtitles_path = path_mappings.path_replace_reverse_sports(subtitle_path)
            finalize.announce('sports', sports_metadata.id, sports_metadata.sportarrLeagueId, upload=True)
        else:
            reversed_path = path_mappings.path_replace_reverse_movie(path)
            reversed_subtitles_path = path_mappings.path_replace_reverse_movie(subtitle_path)
            finalize.announce('movie', movie_metadata.radarrId, upload=True)

        result = ProcessSubtitlesResult(message=f"{language_from_alpha3(language)}{modifier_string} Subtitles "
                                                "manually uploaded.",
                                        reversed_path=reversed_path,
                                        downloaded_language_code2=uploaded_language_code2,
                                        downloaded_provider=None,
                                        score=None,
                                        forced=None,
                                        subtitle_id=None,
                                        reversed_subtitles_path=reversed_subtitles_path,
                                        hearing_impaired=None)
    except BaseException:
        # Nothing will record the upload: publish it anyway.
        if pending is not None:
            pending.run()
        raise
    result.pending_publication = pending
    if workflow is not None:
        result.workflow_id = workflow.id

    # Recording runs the pending publication: the synchronization job, or the publication right away.
    if media_type == 'series':
        finalize.record('series', result, 4, sonarrEpisodeId, sonarrSeriesId, fake_provider="manual",
                        fake_score=max_score)
    elif media_type == 'sports':
        finalize.record('sports', result, 4, sportsEventId, sports_metadata.sportarrLeagueId, fake_provider="manual",
                        fake_score=max_score)
    else:
        finalize.record('movie', result, 4, radarrId, fake_provider="manual", fake_score=max_score)

    return '', 204


def _skip_step(ctx: RunContext, artifact: Artifact, transform: Transform) -> StepOutcome:
    """Skip a final step.

    :param ctx: run state.
    :param artifact: subtitle file.
    :param transform: skipped step.
    :return: a skipped outcome with the artifact unchanged.
    """
    return StepOutcome("skipped", artifact)
