# coding=utf-8
"""Embedded source of the subtitle workflows, as the default workflow uses it.

Without a translate step, only the embedded subtitles provider is searched. With one, an indexed track in the
source language is extracted and translated in a single operation.
"""

import logging
import tempfile
from typing import TYPE_CHECKING, Any

from app.database import get_sports_subtitles, get_subtitles
from app.jobs_queue import jobs_queue, JobCanceled
from languages.get_languages import alpha3_from_alpha2
from subtitles.pool import _get_embedded_pool
from subtitles.workflows.model import Artifact, Attempt, MediaType, RunContext, Transform
from subtitles.workflows.steps.providers import parse_language_object, save_downloaded, search_pool
from subtitles.workflows.steps.translate import (translate_fallback_source, translated_artifact,
                                                 translation_media_type, translation_source_language)

if TYPE_CHECKING:
    from subtitles.embedded import ExtractedTrack
    from subtitles.tools.translate.main import TranslatedFile


def find_embedded_fallback_source(video: Any, source_language: str, media_type: MediaType) -> dict | None:
    """Find the indexed embedded track for the translation source language.

    :param video: video object carrying the media ids.
    :param source_language: code2 of the source language.
    :param media_type: series, movie or sports.
    :return: the indexed subtitles record, or ``None``.
    """
    source_alpha3 = alpha3_from_alpha2(source_language)
    if not source_alpha3:
        return None

    if media_type == 'series':
        episode_id = getattr(video, 'sonarrEpisodeId', None)
        if not episode_id:
            return None
        subtitles = get_subtitles(sonarr_episode_id=episode_id)
    elif media_type == 'sports':
        sports_event_id = getattr(video, 'sportsEventId', None)
        if not sports_event_id:
            return None
        subtitles = get_sports_subtitles(sports_event_id=sports_event_id)
    else:
        radarr_id = getattr(video, 'radarrId', None)
        if not radarr_id:
            return None
        subtitles = get_subtitles(radarr_id=radarr_id)

    return next((subtitle for subtitle in subtitles
                 if subtitle['embedded_track_id'] is not None and subtitle['code3'] == source_alpha3), None)


def extract_and_translate_embedded_fallback(subtitles_id: int, video_path: str, from_lang: str, to_lang: str,
                                            forced: bool, hi: bool, media_type: str,
                                            sonarr_series_id: int | None, sonarr_episode_id: int | None,
                                            radarr_id: int | None, original_format: bool,
                                            job_id: int | None = None, sportarr_league_id: int | None = None,
                                            sports_event_id: int | None = None,
                                            keep_source: bool = True) -> "TranslatedFile | bool | None":
    """Extract an indexed embedded track into a temporary folder, then translate it.

    The temporary folder is removed afterwards, also when the translation fails or the job is canceled, so no
    extracted file is left next to the media. With ``keep_source``, the track is first kept under its normal
    name, recorded and published, unless a file already has that name (it is then left alone). Without it, the
    extracted track gets no database row, indexing, history, notification, refresh or webhook.

    Without a job id, the whole operation is queued as a job instead.

    :param subtitles_id: id of the indexed subtitles record.
    :param video_path: path of the video file.
    :param from_lang: code2 of the source language.
    :param to_lang: code2 of the target language.
    :param forced: whether the wanted subtitle is forced.
    :param hi: whether the wanted subtitle is for the hearing impaired.
    :param media_type: ``episode``, ``movie`` or ``sports``.
    :param sonarr_series_id: Sonarr series id, for an episode.
    :param sonarr_episode_id: Sonarr episode id, for an episode.
    :param radarr_id: Radarr movie id, for a movie.
    :param original_format: keep the source subtitle format.
    :param job_id: id of the running job.
    :param sportarr_league_id: Sportarr league id, for a sports event.
    :param sports_event_id: Sportarr event id, for a sports event.
    :param keep_source: keep the extracted track as a subtitle of its own.
    :return: the translated subtitle with its history description, ``True`` if queued, or a false value if
        nothing was written. The translation is not recorded here.
    :raises JobCanceled: if the job is canceled.
    """
    # add_job_from_function rebuilds the call from the locals: it must stay the first statement.
    if not job_id:
        jobs_queue.add_job_from_function(
            f'Extracting and translating fallback subtitles from {from_lang.upper()} to {to_lang.upper()}',
            is_progress=True)
        return True

    from subtitles.embedded import extract_embedded_source
    with tempfile.TemporaryDirectory(prefix='bazarr_extract_', ignore_cleanup_errors=True) as directory:
        track = extract_embedded_source(subtitles_id=subtitles_id, media_type=media_type, directory=directory,
                                        job_id=job_id)
        if keep_source:
            _keep_extracted_source(track, job_id)

        # The translation is written next to the media: its path comes from the video, not from the source.
        return translate_fallback_source(video_path=video_path,
                                         source_srt_file=track.path,
                                         from_lang=from_lang,
                                         to_lang=to_lang,
                                         forced=forced,
                                         hi=hi,
                                         media_type=media_type,
                                         sonarr_series_id=sonarr_series_id,
                                         sonarr_episode_id=sonarr_episode_id,
                                         radarr_id=radarr_id,
                                         original_format=original_format,
                                         job_id=job_id,
                                         sportarr_league_id=sportarr_league_id,
                                         sports_event_id=sports_event_id)


def _keep_extracted_source(track: "ExtractedTrack", job_id: int | None) -> None:
    """Keep an extracted translation source under its normal name. A failure is logged: the translation goes on.

    :param track: the temporarily extracted track.
    :param job_id: id of the running job.
    :raises JobCanceled: if the job is canceled.
    """
    from subtitles.embedded import keep_extracted_track
    try:
        keep_extracted_track(track, job_id)
    except JobCanceled:
        raise
    except Exception:
        logging.exception(f'BAZARR failed keeping the extracted embedded subtitle {track.path}')


class EmbeddedSource:
    """Obtain a subtitle from the tracks of the video file."""

    def search(self, ctx: RunContext, attempt: Attempt) -> dict | None:
        """Search the embedded subtitles provider, without saving. Only for an attempt that does not translate.

        A translating attempt has no separate search: :meth:`fetch` extracts and translates in one operation.
        A found subtitle adds the attempt to ``ctx.found_sources``.

        :param ctx: run state.
        :param attempt: attempt being run.
        :return: subtitles by video, to give to ``save_downloaded``; ``None`` if the embedded provider is not
            enabled. Provider errors propagate.
        """
        pool = _get_embedded_pool(ctx.media_type, ctx.profile_id)
        if pool is None:
            return None

        downloaded = search_pool(ctx, attempt, pool, ctx.language.language)
        if downloaded and any(downloaded.values()):
            ctx.found_sources.add(attempt.id)
            logging.debug(f"BAZARR found an embedded subtitle for "
                          f"{parse_language_object(ctx.language.language)}; skipping external providers.")
        return downloaded

    def fetch(self, ctx: RunContext, attempt: Attempt) -> list[Artifact]:
        """Search the embedded provider and save, or extract and translate a track for a translating attempt.

        :param ctx: run state.
        :param attempt: attempt being run.
        :return: the saved subtitle, already translated for a translating attempt; empty on a miss.
        """
        transform = attempt.translate_transform
        if transform is not None:
            return self._fetch_translated(ctx, attempt, transform)

        return save_downloaded(ctx, attempt, self.search(ctx, attempt)).artifacts

    def _fetch_translated(self, ctx: RunContext, attempt: Attempt, transform: Transform) -> list[Artifact]:
        """Extract the indexed track in the source language and translate it. Errors are logged, not raised, except a cancellation.

        The track is extracted to a temporary folder and removed after use. If the translate step keeps its
        source, the track is also kept under its normal name, recorded and published, but it is not returned
        as an artifact.

        :param ctx: run state.
        :param attempt: attempt being run.
        :param transform: translate step of the attempt.
        :return: the translated subtitle, or an empty list.
        :raises JobCanceled: if the job is canceled during the translation.
        """
        source_language = translation_source_language(transform)
        video = ctx.video
        embedded_source = find_embedded_fallback_source(video, source_language, ctx.media_type)
        if not embedded_source:
            logging.info(f'BAZARR no indexed embedded {source_language} subtitle found for {ctx.path}')
            return []

        ctx.found_sources.add(attempt.id)
        to_language = ctx.language.code2
        try:
            translated = extract_and_translate_embedded_fallback(
                subtitles_id=embedded_source['id'],
                video_path=ctx.path,
                from_lang=source_language,
                to_lang=to_language,
                forced=ctx.language.language.forced,
                hi=ctx.language.language.hi,
                media_type=translation_media_type(ctx.media_type),
                sonarr_series_id=getattr(video, 'sonarrSeriesId', None),
                sonarr_episode_id=getattr(video, 'sonarrEpisodeId', None),
                radarr_id=getattr(video, 'radarrId', None),
                sportarr_league_id=getattr(video, 'sportarrLeagueId', None),
                sports_event_id=getattr(video, 'sportsEventId', None),
                original_format=ctx.original_format,
                job_id=ctx.job_id,
                keep_source=transform.keep_source)
            if translated and translated is not True:
                logging.info(f'BAZARR translating embedded fallback subtitle {source_language} to {to_language}')
                return [translated_artifact(ctx, translated, attempt.source)]
        except JobCanceled:
            raise
        except Exception:
            logging.exception('BAZARR failed translating embedded fallback subtitle')
        return []
