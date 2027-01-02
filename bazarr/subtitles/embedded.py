# coding=utf-8

import logging
import os
import shutil
import subprocess
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Callable

from fese import container, FFprobeVideoContainer
from subzero.language import Language
from subliminal_patch.core import get_subtitle_path
from subliminal_patch.score import MAX_SCORES

from app.config import settings
from app.database import (TableShows, TableEpisodes, TableEpisodesSubtitles, TableMovies, TableMoviesSubtitles,
                          TableSportsEvents, TableSportsEventsSubtitles, TableSportsLeagues, database, select)
from app.event_handler import event_stream
from app.jobs_queue import jobs_queue
from app.notifier import send_notifications, send_notifications_movie, send_notifications_sports
from jellyfin.operations import jellyfin_refresh_item
from languages.custom_lang import CustomLanguage
from languages.get_languages import alpha3_from_alpha2, language_from_alpha2
from plex.operations import plex_refresh_item
from radarr.history import history_log_movie
from radarr.notify import notify_radarr
from sonarr.history import history_log
from sonarr.notify import notify_sonarr
from sportarr.history import history_log_sports
from sportarr.media_refresh import refresh_sports_media_servers
from subtitles.indexer.movies import store_subtitles_movie
from subtitles.indexer.series import store_subtitles
from subtitles.indexer.sports import store_subtitles_sports
from subtitles.processing import ProcessSubtitlesResult
from utilities.autopulse_webhook import call_external_webhook
from utilities.binaries import get_binary
from utilities.helper import get_target_folder
from utilities.path_mappings import path_mappings
from utilities.post_processing import set_chmod


class EmbeddedSubtitlesExtractionError(Exception):
    """Base exception raised when an embedded subtitles track cannot be extracted."""


class SubtitlesNotFoundError(EmbeddedSubtitlesExtractionError):
    """Raised when no subtitles record matches the provided id and media type."""


class NotAnEmbeddedSubtitlesError(EmbeddedSubtitlesExtractionError):
    """Raised when the subtitles record is an external file rather than an embedded track."""


class BitmapSubtitlesNotSupportedError(EmbeddedSubtitlesExtractionError):
    """Raised when the embedded track is image/bitmap based and cannot be extracted to text."""


class SubtitlesAlreadyExistError(EmbeddedSubtitlesExtractionError):
    """Raised when a file already exists at the extraction destination and replacing it was not allowed.

    :ivar path: path of the existing file.
    """

    def __init__(self, path: str) -> None:
        """Build the error for an existing destination file.

        :param path: path of the existing file.
        """
        super().__init__(f"Subtitles file already exists: {path}")
        self.path = path


# ffmpeg subtitles codec name -> external file extension, for the text-based codecs that can be extracted.
# The original format is preserved by copying the stream, except for the codecs of _CONVERTED_CODECS.
_CODEC_TO_EXTENSION = {
    "ass": "ass",
    "mov_text": "srt",
    "subrip": "srt",
    "webvtt": "vtt",
}

# Codecs without an external file format of their own (MP4 timed text): a stream copy cannot produce a
# subtitles file, so ffmpeg converts them.
_CONVERTED_CODECS = {"mov_text"}


def _language_from_alpha2(code2):
    """Build a subzero Language from a stored alpha2 code (e.g. 'en', 'pt-BR')."""
    alpha3 = alpha3_from_alpha2(code2)
    custom = CustomLanguage.from_value(alpha3, "alpha3")
    if custom is None:
        return Language(alpha3)
    return custom.subzero_language()


def _extraction_error(error: Exception, job_name: str) -> Exception:
    """Attach to an extraction exception the job name describing the failure.

    :param error: the exception about to be raised
    :param job_name: the job name a job reporting this failure should take
    :returns: the same exception, with a ``job_name`` attribute
    """
    error.job_name = job_name
    return error


def _probe_track(video_path: str, track_id: int) -> tuple[Any, str]:
    """Find an embedded subtitles track of a video file and the extension it is extracted to.

    :param video_path: local path of the video file
    :param track_id: ffprobe stream index of the subtitles track
    :returns: the ffprobe stream and the extension matching its codec (without the leading dot)
    :raises BitmapSubtitlesNotSupportedError: the track is image/bitmap based
    :raises EmbeddedSubtitlesExtractionError: the track is missing or its codec is unsupported
    :raises OSError: the media file is missing

    The exceptions raised for a known failure carry a ``job_name`` attribute describing it.
    """
    if not os.path.isfile(video_path):
        raise _extraction_error(OSError(f"Media file not found: {video_path}"),
                                f"Failed to extract embedded subtitles for video file {video_path}")

    # Read the subtitles streams from the media file and find the requested track
    container.FFPROBE_PATH = get_binary("ffprobe")
    container.FFMPEG_PATH = get_binary("ffmpeg")

    streams = FFprobeVideoContainer(video_path).get_subtitles()
    stream = next((s for s in streams if s.index == track_id), None)
    if stream is None:
        raise _extraction_error(
            EmbeddedSubtitlesExtractionError(f"Embedded track {track_id} not found in {video_path}"),
            f"Failed to extract an unknown embedded subtitles track in {video_path}")

    # Only text-based subtitles can be extracted; reject image/bitmap based tracks
    extension = _CODEC_TO_EXTENSION.get(stream.codec_name)
    if extension is None:
        if stream.type != "text":
            raise _extraction_error(
                BitmapSubtitlesNotSupportedError(
                    f"Image based ({stream.codec_name}) embedded subtitles cannot be extracted"),
                f"Failed to extract an image-based embedded subtitles track {stream.codec_name} in {video_path}")
        raise _extraction_error(
            EmbeddedSubtitlesExtractionError(f"Unsupported embedded subtitles codec: {stream.codec_name}"),
            f"Failed to extract an unsupported embedded subtitles codec {stream.codec_name}")
    return stream, extension


def _already_exists_error(subtitles_path: str) -> SubtitlesAlreadyExistError:
    """Build the error raised when an extraction would replace an existing file without being allowed to.

    :param subtitles_path: path of the existing file
    :returns: the error, with a ``job_name`` attribute
    """
    return _extraction_error(SubtitlesAlreadyExistError(subtitles_path),
                             f"Did not extract embedded subtitles: {subtitles_path} already exists")


def extract_track(video_path: str, track_id: int, build_destination: Callable[[str], str],
                  overwrite: bool = True, convert_to_srt: bool = False) -> str:
    """Extract one embedded subtitles track of a video file.

    The original format is preserved, except for ``mov_text`` tracks which are converted to SRT, and for every
    track when ``convert_to_srt`` is true.

    Only the subtitles file is written (and given the configured permissions): there is no database
    access, indexing, history, event, notification, job update, media server refresh or webhook.
    An existing file at the destination is overwritten only when ``overwrite`` is true; otherwise it is kept,
    including one created while ffmpeg starts (ffmpeg is told never to overwrite).

    :param video_path: local path of the video file
    :param track_id: ffprobe stream index of the subtitles track
    :param build_destination: called with the extension matching the track codec (without the leading
        dot), returns the path to extract the track to
    :param overwrite: replace a file already at the destination
    :param convert_to_srt: convert the track to SRT instead of keeping its format
    :returns: the path of the extracted subtitles file
    :raises BitmapSubtitlesNotSupportedError: the track is image/bitmap based
    :raises SubtitlesAlreadyExistError: a file exists at the destination and ``overwrite`` is false
    :raises EmbeddedSubtitlesExtractionError: any other extraction failure
    :raises OSError: the media file is missing or ffmpeg cannot write the output file

    The exceptions raised for a known failure carry a ``job_name`` attribute describing it.
    """
    stream, extension = _probe_track(video_path, track_id)
    convert = stream.codec_name in _CONVERTED_CODECS or (convert_to_srt and extension != "srt")
    if convert:
        extension = "srt"
    subtitles_path = build_destination(extension)
    if not overwrite and os.path.lexists(subtitles_path):
        raise _already_exists_error(subtitles_path)

    # Extract the track with ffmpeg, copying the stream to preserve its original format whenever possible
    if convert:
        stream_args = stream.convert_args(extension, subtitles_path)
    else:
        stream_args = stream.copy_args(subtitles_path)
    command = [container.FFMPEG_PATH, "-y" if overwrite else "-n", "-v", "error", "-i", video_path] + stream_args
    logging.debug(f"BAZARR extracting embedded subtitles track {stream.index} ({stream.codec_name}) "
                  f"to {subtitles_path}")
    try:
        completed = subprocess.run(command, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as error:
        stderr = error.stderr.decode(errors='ignore').strip() if error.stderr else ''
        if not overwrite and "already exists" in stderr:
            # The file appeared after the check above: ffmpeg refused to replace it.
            raise _already_exists_error(subtitles_path) from error
        raise _extraction_error(
            EmbeddedSubtitlesExtractionError(f"ffmpeg failed to extract embedded subtitles: {stderr or error}"),
            f"Failed to extract embedded subtitles {stderr or error}") from error
    # Some ffmpeg versions (7.1 at least) exit with status 0 when they refuse to overwrite.
    stderr = completed.stderr.decode(errors='ignore') if isinstance(getattr(completed, 'stderr', None), bytes) \
        else ''
    if not overwrite and "already exists" in stderr:
        raise _already_exists_error(subtitles_path)

    if not os.path.isfile(subtitles_path):
        raise _extraction_error(
            EmbeddedSubtitlesExtractionError(f"Extracted subtitles file is missing: {subtitles_path}"),
            f"Failed to extract embedded subtitles since file is missing: {subtitles_path}")

    set_chmod(subtitles_path)
    return subtitles_path


@dataclass(frozen=True)
class ExtractedTrack:
    """An embedded track extracted to a file, with what is needed to keep it under its normal name.

    :ivar path: path of the extracted file.
    :ivar media_type: ``episode``, ``movie`` or ``sports``.
    :ivar record: the subtitles record joined with its media, as :func:`_load_embedded_record` returns it.
    :ivar video_path: local path of the video file.
    :ivar media_id: Sonarr episode id, Radarr movie id or Sportarr event id.
    """

    path: str
    media_type: str
    record: Any
    video_path: str
    media_id: int


def _query_subtitles_record(subtitles_id: int, media_type: str) -> Any:
    """Read a subtitles record joined with the media it belongs to.

    :param subtitles_id: primary key of the subtitles record.
    :param media_type: ``episode``, ``movie`` or ``sports``.
    :returns: the row, or ``None`` if there is no such record.
    """
    if media_type == 'episode':
        return database.execute(
            select(TableEpisodesSubtitles.embedded_track_id,
                   TableEpisodesSubtitles.language,
                   TableEpisodesSubtitles.forced,
                   TableEpisodesSubtitles.hi,
                   TableEpisodesSubtitles.sonarrEpisodeId,
                   TableEpisodesSubtitles.sonarrSeriesId,
                   TableEpisodes.path,
                   TableShows.title.label('seriesTitle'),
                   TableShows.year,
                   TableShows.imdbId,
                   TableShows.tvdbId,
                   TableEpisodes.season,
                   TableEpisodes.episode,
                   TableEpisodes.title,
                   TableEpisodes.audio_language,)
            .join(TableEpisodes, TableEpisodes.sonarrEpisodeId == TableEpisodesSubtitles.sonarrEpisodeId)
            .join(TableShows, TableShows.sonarrSeriesId == TableEpisodes.sonarrSeriesId)
            .where(TableEpisodesSubtitles.id == subtitles_id)) \
            .first()
    if media_type == 'sports':
        return database.execute(
            select(TableSportsEventsSubtitles.embedded_track_id,
                   TableSportsEventsSubtitles.language,
                   TableSportsEventsSubtitles.forced,
                   TableSportsEventsSubtitles.hi,
                   TableSportsEventsSubtitles.sportsEventId,
                   TableSportsEventsSubtitles.sportarrLeagueId,
                   TableSportsEvents.path,
                   TableSportsLeagues.title.label('leagueTitle'),
                   TableSportsEvents.title,
                   TableSportsEvents.partName,
                   TableSportsEvents.audio_language,)
            .join(TableSportsEvents, TableSportsEvents.id == TableSportsEventsSubtitles.sportsEventId)
            .join(TableSportsLeagues, TableSportsLeagues.sportarrLeagueId == TableSportsEvents.sportarrLeagueId)
            .where(TableSportsEventsSubtitles.id == subtitles_id)) \
            .first()
    return database.execute(
        select(TableMoviesSubtitles.embedded_track_id,
               TableMoviesSubtitles.language,
               TableMoviesSubtitles.forced,
               TableMoviesSubtitles.hi,
               TableMoviesSubtitles.radarrId,
               TableMovies.path,
               TableMovies.title,
               TableMovies.year,
               TableMovies.imdbId,
               TableMovies.tmdbId,
               TableMovies.audio_language,)
        .join(TableMovies, TableMovies.radarrId == TableMoviesSubtitles.radarrId)
        .where(TableMoviesSubtitles.id == subtitles_id)) \
        .first()


def _load_embedded_record(subtitles_id: int, media_type: str, job_id: int | None) -> tuple[Any, str, int]:
    """Read an embedded subtitles record and resolve its video file, naming the job after the media.

    :param subtitles_id: primary key of the subtitles record.
    :param media_type: ``episode``, ``movie`` or ``sports``.
    :param job_id: id of the running job, renamed to describe the extraction or its failure.
    :returns: the record, the local path of the video file and the media id.
    :raises SubtitlesNotFoundError: no matching subtitles record was found.
    :raises NotAnEmbeddedSubtitlesError: the record points to an external subtitles file.
    """
    data = _query_subtitles_record(subtitles_id, media_type)
    if not data:
        jobs_queue.update_job_name(job_id=job_id, new_job_name=f"Failed to extract a non-existing subtitles record "
                                                               f"{subtitles_id}")
        raise SubtitlesNotFoundError(f"No {media_type} subtitles record found with id {subtitles_id}")

    if media_type == 'episode':
        media_title = f'{data.seriesTitle} - S{data.season:02d}E{data.episode:02d} - {data.title}'
    elif media_type == 'sports':
        part = f' - {data.partName}' if data.partName else ''
        media_title = f'{data.leagueTitle} - {data.title}{part}'
    else:
        media_title = f'{data.title} ({data.year})'
    jobs_queue.update_job_name(job_id=job_id, new_job_name=f"Extracting embedded subtitles for {media_title}")

    if data.embedded_track_id is None:
        jobs_queue.update_job_name(job_id=job_id, new_job_name=f"Failed to extract a non-embedded subtitles track "
                                                               f"{subtitles_id}")
        raise NotAnEmbeddedSubtitlesError(f"Subtitles record {subtitles_id} is not an embedded track")

    video_path, media_id = _video_path_and_media_id(data, media_type)
    return data, video_path, media_id


def _video_path_and_media_id(data: Any, media_type: str) -> tuple[str, int]:
    """Resolve the local video path and the media id of a subtitles record.

    :param data: the subtitles record joined with its media.
    :param media_type: ``episode``, ``movie`` or ``sports``.
    :returns: the local path of the video file and the media id.
    """
    if media_type == 'episode':
        return path_mappings.path_replace(data.path), data.sonarrEpisodeId
    if media_type == 'sports':
        return path_mappings.path_replace_sports(data.path), data.sportsEventId
    return path_mappings.path_replace_movie(data.path), data.radarrId


def embedded_subtitle_destination(subtitles_id: int, media_type: str) -> str:
    """Find where :func:`extract_embedded_subtitle` would write an embedded track, without extracting it.

    The video file is probed to know the extension of the track. Nothing is written and no job is renamed.

    :param subtitles_id: primary key of the subtitles record.
    :param media_type: ``episode``, ``movie`` or ``sports``.
    :returns: the path the track would be extracted to.
    :raises SubtitlesNotFoundError: no matching subtitles record was found.
    :raises NotAnEmbeddedSubtitlesError: the record points to an external subtitles file.
    :raises BitmapSubtitlesNotSupportedError: the track is image/bitmap based.
    :raises EmbeddedSubtitlesExtractionError: the track is missing or its codec is unsupported.
    :raises OSError: the media file is missing.
    """
    data = _query_subtitles_record(subtitles_id, media_type)
    if not data:
        raise SubtitlesNotFoundError(f"No {media_type} subtitles record found with id {subtitles_id}")
    if data.embedded_track_id is None:
        raise NotAnEmbeddedSubtitlesError(f"Subtitles record {subtitles_id} is not an embedded track")
    video_path, _ = _video_path_and_media_id(data, media_type)
    _, extension = _probe_track(video_path, data.embedded_track_id)
    return _subtitles_destination(video_path, data, extension)


def _subtitles_destination(video_path: str, data: Any, extension: str) -> str:
    """Build the normal path of an extracted track, following the user's subtitles location settings.

    :param video_path: local path of the video file.
    :param data: the subtitles record.
    :param extension: extension of the subtitles file, without the leading dot.
    :returns: the path of the subtitles file.
    """
    subtitles_path = get_subtitle_path(video_path,
                                       language=_language_from_alpha2(data.language),
                                       extension=f".{extension}",
                                       forced_tag=data.forced,
                                       hi_tag=data.hi,
                                       m49_language_tag=settings.general.use_m49_language_tag)
    target_folder = get_target_folder(video_path)
    if target_folder:
        subtitles_path = os.path.join(target_folder, os.path.basename(subtitles_path))
    return subtitles_path


def _extract_reporting_failure(video_path: str, track_id: int, build_destination: Callable[[str], str],
                               job_id: int | None, overwrite: bool = True) -> str:
    """Extract a track with :func:`extract_track`, naming the job after a known failure.

    :param video_path: local path of the video file.
    :param track_id: ffprobe stream index of the subtitles track.
    :param build_destination: called with the extension of the track, returns the path to extract it to.
    :param job_id: id of the running job.
    :param overwrite: replace a file already at the destination.
    :returns: the path of the extracted file.
    :raises SubtitlesAlreadyExistError: a file exists at the destination and ``overwrite`` is false.
    :raises EmbeddedSubtitlesExtractionError: the extraction failed.
    :raises OSError: the media file is missing or ffmpeg cannot write the output file.
    """
    try:
        return extract_track(video_path, track_id, build_destination, overwrite=overwrite)
    except (EmbeddedSubtitlesExtractionError, OSError) as error:
        job_name = getattr(error, 'job_name', None)
        if job_name:
            jobs_queue.update_job_name(job_id=job_id, new_job_name=job_name)
        raise


def _record_and_publish(data: Any, media_type: str, media_id: int, video_path: str, subtitles_path: str,
                        job_id: int | None, workflow_id: int | None = None,
                        workflow_attempt: str | None = None) -> None:
    """Record an extracted subtitles file (index, history, Apprise), then publish it (arr, media servers, webhook).

    The publication runs even if recording raised, so the file is never left unannounced; the recording error
    is raised afterwards.

    :param data: the subtitles record.
    :param media_type: ``episode``, ``movie`` or ``sports``.
    :param media_id: Sonarr episode id, Radarr movie id or Sportarr event id.
    :param video_path: local path of the video file.
    :param subtitles_path: path of the extracted subtitles file.
    :param job_id: id of the running job, renamed once done.
    :param workflow_id: ``workflowId`` stored in the history row, if any.
    :param workflow_attempt: attempt snapshot stored in the history row, if any.
    """
    language = _language_from_alpha2(data.language)
    modifier = " HI" if data.hi else " forced" if data.forced else ""
    if media_type == 'episode':
        reversed_video_path = path_mappings.path_replace_reverse(video_path)
        reversed_subtitles_path = path_mappings.path_replace_reverse(subtitles_path)
    elif media_type == 'sports':
        reversed_video_path = path_mappings.path_replace_reverse_sports(video_path)
        reversed_subtitles_path = path_mappings.path_replace_reverse_sports(subtitles_path)
    else:
        reversed_video_path = path_mappings.path_replace_reverse_movie(video_path)
        reversed_subtitles_path = path_mappings.path_replace_reverse_movie(subtitles_path)

    result = ProcessSubtitlesResult(
        message=f"{language_from_alpha2(data.language)}{modifier} subtitles extracted from embedded track "
                f"{data.embedded_track_id}.",
        reversed_path=reversed_video_path,
        downloaded_language_code2=data.language,
        downloaded_provider=None,
        score=None,
        forced=data.forced,
        subtitle_id=f"{video_path}_{data.embedded_track_id}",
        reversed_subtitles_path=reversed_subtitles_path,
        hearing_impaired=data.hi)
    result.workflow_id = workflow_id
    result.workflow_attempt = workflow_attempt

    try:
        # Reindex the newly created external subtitles and notify the UI
        if media_type == 'episode':
            store_subtitles(media_id)
            event_stream(type=media_type, payload=media_id)
        elif media_type == 'sports':
            store_subtitles_sports(media_id)
            event_stream(type='sports-event', payload=media_id)
        else:
            store_subtitles_movie(media_id)
            event_stream(type=media_type, payload=media_id)

        # Log the extraction to the history database (action 7 == extracted)
        if media_type == 'episode':
            history_log(7, data.sonarrSeriesId, media_id, result, fake_score=MAX_SCORES['episode'])
            event_stream(type="episode-history")
        elif media_type == 'sports':
            # A sports event is scored as an episode.
            history_log_sports(7, data.sportarrLeagueId, media_id, result, fake_score=MAX_SCORES['episode'])
            event_stream(type="sports-event-history")
        else:
            history_log_movie(7, media_id, result, fake_score=MAX_SCORES['movie'])
            event_stream(type="movie-history")

        # Notify apprise
        if media_type == 'episode':
            send_notifications(data.sonarrSeriesId, media_id, result.message)
        elif media_type == 'sports':
            send_notifications_sports(data.sportarrLeagueId, media_id, result.message)
        else:
            send_notifications_movie(media_id, result.message)
    finally:
        # Notify media downloader so they update their library so the newly extracted subtitles are picked up.
        # Sportarr does not index subtitles, so it is not notified.
        if media_type == 'episode':
            notify_sonarr(data.sonarrSeriesId)
        elif media_type != 'sports':
            notify_radarr(media_id)

        # Refresh the media servers so the newly extracted subtitles are picked up
        if media_type == 'episode':
            if settings.general.use_plex and settings.plex.update_series_library:
                plex_refresh_item(data.imdbId, is_movie=False, season=data.season, episode=data.episode)
            if settings.general.use_jellyfin and settings.jellyfin.update_series_library:
                jellyfin_refresh_item(data.imdbId, is_movie=False, season=data.season, episode=data.episode,
                                      tvdb_id=data.tvdbId)
        elif media_type == 'sports':
            refresh_sports_media_servers(video_path)
        else:
            if settings.general.use_plex and settings.plex.update_movie_library:
                plex_refresh_item(data.imdbId, is_movie=True)
            if settings.general.use_jellyfin and settings.jellyfin.update_movie_library:
                jellyfin_refresh_item(data.imdbId, is_movie=True, tmdb_id=data.tmdbId)

        # Call external webhook after all processing is complete if enabled
        call_external_webhook(
            subtitle_path=subtitles_path,
            media_path=video_path,
            language=language,
            media_type=media_type,
            action_type='add'
        )

    logging.debug(f"BAZARR extracted embedded subtitles to {subtitles_path}")
    jobs_queue.update_job_name(job_id=job_id, new_job_name=f"Extracted {subtitles_path}")


def extract_embedded_subtitle(subtitles_id: int, media_type: str, job_id: int | None = None,
                              overwrite: bool = False) -> str | bool:
    """Extract an embedded subtitles track to an external subtitles file.

    Look up the subtitles record identified by ``subtitles_id`` (the primary key of the row in
    the episodes/movies subtitles table), locate its embedded track in the media file and extract
    it with ffmpeg -- preserving the original format and extension, except ``mov_text`` which is
    converted to SRT -- saving it following the user's subtitles location settings, then record it (index,
    history, Apprise) and publish it (arr, media servers, external webhook). It is published even if recording
    it fails.

    An existing file at the destination is replaced only when ``overwrite`` is true: the file can appear
    between the caller's check and the run of the job.

    :param subtitles_id: primary key of the subtitles record to extract
    :param media_type: "episode", "movie" or "sports"
    :param job_id: the job id of the job that is extracting the subtitles
    :param overwrite: replace a file already at the destination
    :returns: the path of the extracted subtitles file; ``False`` when the extraction was queued as a job
    :raises SubtitlesNotFoundError: no matching subtitles record was found
    :raises NotAnEmbeddedSubtitlesError: the record points to an external subtitles file
    :raises BitmapSubtitlesNotSupportedError: the track is image/bitmap based
    :raises SubtitlesAlreadyExistError: a file exists at the destination and ``overwrite`` is false
    :raises EmbeddedSubtitlesExtractionError: any other extraction failure
    :raises OSError: the media file is missing or ffmpeg cannot write the output file
    """
    if not job_id:
        jobs_queue.add_job_from_function("Extracting embedded subtitles", is_progress=False)
        return False

    data, video_path, media_id = _load_embedded_record(subtitles_id, media_type, job_id)
    subtitles_path = _extract_reporting_failure(
        video_path, data.embedded_track_id,
        lambda extension: _subtitles_destination(video_path, data, extension), job_id, overwrite=overwrite)
    _record_and_publish(data, media_type, media_id, video_path, subtitles_path, job_id)
    return subtitles_path


def extract_embedded_source(subtitles_id: int, media_type: str, directory: str,
                            job_id: int | None = None) -> ExtractedTrack:
    """Extract an embedded subtitles track into a temporary folder, to be used as a translation source.

    The file gets the basename it would have next to the media, inside ``directory``. Nothing else happens:
    no indexing, history, notification, refresh or webhook. The caller removes the folder, or keeps the file
    with :func:`keep_extracted_track`.

    :param subtitles_id: primary key of the subtitles record to extract.
    :param media_type: ``episode``, ``movie`` or ``sports``.
    :param directory: existing temporary folder the track is extracted to.
    :param job_id: id of the running job, renamed to describe the extraction or its failure.
    :returns: the extracted track.
    :raises SubtitlesNotFoundError: no matching subtitles record was found.
    :raises NotAnEmbeddedSubtitlesError: the record points to an external subtitles file.
    :raises BitmapSubtitlesNotSupportedError: the track is image/bitmap based.
    :raises EmbeddedSubtitlesExtractionError: any other extraction failure.
    :raises OSError: the media file is missing or ffmpeg cannot write the output file.
    """
    data, video_path, media_id = _load_embedded_record(subtitles_id, media_type, job_id)
    path = _extract_reporting_failure(
        video_path, data.embedded_track_id,
        lambda extension: os.path.join(directory,
                                       os.path.basename(_subtitles_destination(video_path, data, extension))),
        job_id)
    return ExtractedTrack(path=path, media_type=media_type, record=data, video_path=video_path, media_id=media_id)


@dataclass(frozen=True)
class VideoTrack:
    """A text subtitles track read from the video file itself, not from the indexed subtitles.

    :ivar index: ffprobe stream index, as :func:`extract_track` expects it.
    :ivar language: subzero language of the track, with the hi and forced flags of its disposition and title.
    :ivar codec: ffmpeg codec name.
    :ivar default: the track is flagged as the default one.
    :ivar title: title tag of the track, if any.
    """

    index: int
    language: Language
    codec: str
    default: bool = False
    title: str | None = None


def read_text_tracks(video_path: str) -> list[VideoTrack]:
    """Read the extractable text subtitles tracks of a video file with ffprobe.

    Image based tracks, tracks of an unsupported codec and tracks without a language tag are left out. No
    database, setting or indexed row is read: the tracks are those of the file as it is now.

    :param video_path: local path of the video file.
    :return: the tracks, in stream order.
    :raises OSError: the media file is missing.
    :raises fese.exceptions.InvalidSource: ffprobe cannot read the file.
    """
    if not os.path.isfile(video_path):
        raise OSError(f"Media file not found: {video_path}")

    container.FFPROBE_PATH = get_binary("ffprobe")
    container.FFMPEG_PATH = get_binary("ffmpeg")

    tracks = []
    for stream in FFprobeVideoContainer(video_path).get_subtitles():
        if stream.codec_name not in _CODEC_TO_EXTENSION:
            continue
        flags = stream.disposition.language_kwargs()
        language = stream.language
        tracks.append(VideoTrack(index=stream.index,
                                 language=Language(language.alpha3, country=language.country,
                                                   script=language.script, hi=bool(flags["hi"]),
                                                   forced=bool(flags["forced"])),
                                 codec=stream.codec_name,
                                 default=bool(stream.disposition.default),
                                 title=getattr(stream.tags, "title", None)))
    return tracks


def video_track_record(media_type: str, media_id: int, track_id: int, code2: str, forced: bool,
                       hi: bool) -> Any:
    """Describe a track read from the video file as :func:`_record_and_publish` expects a subtitles record.

    :param media_type: ``episode``, ``movie`` or ``sports``.
    :param media_id: Sonarr episode id, Radarr movie id or Sportarr event id.
    :param track_id: ffprobe stream index of the track.
    :param code2: code of the track language as profiles use it (``pb``, not ``pt``).
    :param forced: the track is forced.
    :param hi: the track is for the hearing impaired.
    :return: the record, with the media fields of the database; ``None`` if the media is not in the database.
    """
    if media_type == 'episode':
        media = database.execute(
            select(TableEpisodes.sonarrSeriesId, TableEpisodes.season, TableEpisodes.episode, TableShows.imdbId,
                   TableShows.tvdbId)
            .join(TableShows, TableShows.sonarrSeriesId == TableEpisodes.sonarrSeriesId)
            .where(TableEpisodes.sonarrEpisodeId == media_id)) \
            .first()
        fields = ('sonarrSeriesId', 'season', 'episode', 'imdbId', 'tvdbId')
    elif media_type == 'sports':
        media = database.execute(
            select(TableSportsEvents.sportarrLeagueId)
            .where(TableSportsEvents.id == media_id)) \
            .first()
        fields = ('sportarrLeagueId',)
    else:
        media = database.execute(
            select(TableMovies.imdbId, TableMovies.tmdbId)
            .where(TableMovies.radarrId == media_id)) \
            .first()
        fields = ('imdbId', 'tmdbId')
    if not media:
        return None
    values = {field: getattr(media, field) for field in fields}
    return SimpleNamespace(embedded_track_id=track_id, language=code2, forced=forced, hi=hi, **values)


def extract_video_track(video_path: str, track_id: int, code2: str, forced: bool, hi: bool,
                        directory: str | None = None, convert_to_srt: bool = False) -> str:
    """Extract a track read with :func:`read_text_tracks`, never replacing an existing file.

    Only the file is written (see :func:`extract_track`): there is no indexing, history, notification, refresh or
    webhook.

    :param video_path: local path of the video file.
    :param track_id: ffprobe stream index of the track.
    :param code2: code of the track language as profiles use it (``pb``, not ``pt``).
    :param forced: name the file as forced.
    :param hi: name the file as hearing impaired.
    :param directory: existing folder the file is written to, under its normal basename; ``None`` writes it at its
        normal path, following the subtitles location settings.
    :param convert_to_srt: convert the track to SRT instead of keeping its format.
    :return: the path of the extracted file.
    :raises SubtitlesAlreadyExistError: a file exists at the destination.
    :raises EmbeddedSubtitlesExtractionError: the extraction failed.
    :raises OSError: the media file is missing or ffmpeg cannot write the output file.
    """
    naming = SimpleNamespace(language=code2, forced=forced, hi=hi)

    def _destination(extension: str) -> str:
        """Build the path of the extracted file.

        :param extension: extension of the track codec, without the leading dot.
        :return: the destination path.
        """
        path = _subtitles_destination(video_path, naming, extension)
        return os.path.join(directory, os.path.basename(path)) if directory else path

    return extract_track(video_path, track_id, _destination, overwrite=False, convert_to_srt=convert_to_srt)


def keep_extracted_track(track: ExtractedTrack, job_id: int | None = None, workflow_id: int | None = None,
                         workflow_attempt: str | None = None) -> str | None:
    """Copy a temporarily extracted track to its normal path, then record and publish it.

    An existing file at the normal path is never replaced: it is kept, and the extracted track is neither
    copied, recorded nor published. The temporary file is left for the caller to remove.

    :param track: the track extracted by :func:`extract_embedded_source`.
    :param job_id: id of the running job.
    :param workflow_id: ``workflowId`` stored in the history row, for a custom workflow.
    :param workflow_attempt: attempt snapshot stored in the history row, for a custom workflow.
    :returns: the normal path the track was kept at, or ``None`` if a file already existed there.
    :raises OSError: the file cannot be copied; a partial copy is removed.
    """
    extension = os.path.splitext(track.path)[1].lstrip('.')
    destination = _subtitles_destination(track.video_path, track.record, extension)
    try:
        # Exclusive creation: a file created meanwhile at the destination is not replaced either.
        target = open(destination, 'xb')
    except FileExistsError:
        logging.info(f"BAZARR is not keeping the extracted embedded subtitles: {destination} already exists")
        return None

    try:
        with target, open(track.path, 'rb') as source:
            shutil.copyfileobj(source, target)
    except BaseException:
        try:
            os.remove(destination)
        except OSError:
            pass
        raise

    set_chmod(destination)
    _record_and_publish(track.record, track.media_type, track.media_id, track.video_path, destination, job_id,
                        workflow_id=workflow_id, workflow_attempt=workflow_attempt)
    return destination
