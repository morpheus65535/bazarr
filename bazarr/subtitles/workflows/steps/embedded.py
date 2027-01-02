# coding=utf-8
"""Embedded sources of the subtitle workflows.

:class:`EmbeddedSource` is the source of the default workflow. Without a translate step, only the embedded subtitles
provider is searched. With one, an indexed track in the source language is extracted and translated in a single
operation.

:class:`DirectEmbeddedSource` is the source of a custom workflow. It reads the tracks of the video file itself, so it
needs neither the embedded subtitles provider nor ``general.use_embedded_subs``. A track kept as the result is
extracted under its normal name, never replacing an existing file. A track used as a translation source is
extracted into a temporary folder, removed once used; if the translate step keeps its source, the track is also kept
under its normal name, recorded and published.
"""

import logging
import shutil
import tempfile
from types import TracebackType
from typing import TYPE_CHECKING, Any

from subzero.language import Language

from app.database import get_sports_subtitles, get_subtitles
from app.jobs_queue import jobs_queue, JobCanceled
from languages.get_languages import alpha3_from_alpha2, language_from_alpha2
from subtitles.pool import _get_embedded_pool
from subtitles.workflows.model import Artifact, Attempt, HiMode, MediaType, RunContext, Transform
from subtitles.workflows.steps.providers import parse_language_object, save_downloaded, search_pool
from subtitles.workflows.steps.translate import (TranslateStep, profile_code2, translate_fallback_source,
                                                 translated_artifact, translation_media_type,
                                                 translation_source_language)

if TYPE_CHECKING:
    from subtitles.embedded import ExtractedTrack, VideoTrack
    from subtitles.tools.translate.main import TranslatedFile

#: History action of a subtitle extracted from the video file.
EXTRACTED_ACTION = 7


def find_embedded_fallback_source(video: Any, source_language: str, media_type: MediaType,
                                  forced: bool = False) -> dict | None:
    """Find the indexed embedded track for the translation source language.

    :param video: video object carrying the media ids.
    :param source_language: code2 of the source language.
    :param media_type: series, movie or sports.
    :param forced: whether the wanted subtitle is forced: only a track with the same flag is a source.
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
                 if subtitle['embedded_track_id'] is not None and subtitle['code3'] == source_alpha3
                 and bool(subtitle.get('forced')) == bool(forced)), None)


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
        """Extract the indexed track in the source language and translate it. Errors are logged, not
        raised, except a cancellation.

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
        embedded_source = find_embedded_fallback_source(video, source_language, ctx.media_type,
                                                        bool(ctx.language.language.forced))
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


def convert_to_srt(ctx: RunContext) -> bool:
    """Tell whether a track extracted by a custom workflow is converted to SRT.

    Kept on its own so this choice is easy to change: an extracted track keeps its format only when the languages
    profile keeps the original format of the subtitles, as provider subtitles do.

    :param ctx: run state, with the original format option of the profile.
    :return: ``True`` to convert the track to SRT.
    """
    return not ctx.original_format


def _media_id(ctx: RunContext) -> int | None:
    """Return the id of the media of the run, as the extraction tools need it.

    :param ctx: run state.
    :return: the Sonarr episode id, the Radarr movie id or the Sportarr event id; ``None`` if unknown.
    """
    video = ctx.video
    if ctx.media_type == 'series':
        return getattr(video, 'sonarrEpisodeId', None) or ctx.sonarr_episode_id
    if ctx.media_type == 'sports':
        return getattr(video, 'sportsEventId', None) or ctx.sports_event_id
    return getattr(video, 'radarrId', None) or ctx.radarr_id


def _is_commentary(track: "VideoTrack") -> bool:
    """Tell whether a track is a commentary, which is never used (the indexer ignores them too).

    :param track: track of the video file.
    :return: ``True`` for a commentary track.
    """
    return bool(track.title) and "commentary" in track.title.lower()


def wanted_tracks(tracks: list["VideoTrack"], wanted: Language, hi_mode: HiMode) -> list["VideoTrack"]:
    """Select the tracks that can be the wanted subtitle, best first.

    The language (with its country) and the forced flag must match. ``force HI`` and ``force non-HI`` require the
    hearing impaired flag; otherwise a track with the wanted flag comes first. Then the default track, then the
    stream order.

    :param tracks: tracks of the video file.
    :param wanted: wanted language, with its hi and forced flags.
    :param hi_mode: hearing impaired preference of the profile.
    :return: the usable tracks, best first.
    """
    selected = []
    for track in tracks:
        language = track.language
        if language.basename != wanted.basename or bool(language.forced) != bool(wanted.forced):
            continue
        if _is_commentary(track):
            continue
        if hi_mode == "force HI" and not language.hi:
            continue
        if hi_mode == "force non-HI" and language.hi:
            continue
        selected.append(track)
    return sorted(selected, key=lambda track: (bool(track.language.hi) != bool(wanted.hi), not track.default,
                                               track.index))


def source_tracks(tracks: list["VideoTrack"], source: Language, wanted: Language) -> list["VideoTrack"]:
    """Select the tracks that can be translated into the wanted subtitle, best first.

    A forced track holds only a few lines: it is the only source of a forced wanted subtitle, and of no other.
    A track with the hearing impaired flag of the wanted subtitle comes first, then the default track, then the
    stream order.

    :param tracks: tracks of the video file.
    :param source: language of the translation source.
    :param wanted: wanted language, with its hi and forced flags.
    :return: the usable tracks, best first.
    """
    selected = [track for track in tracks
                if track.language.basename == source.basename and not _is_commentary(track)
                and bool(track.language.forced) == bool(wanted.forced)]
    return sorted(selected, key=lambda track: (bool(track.language.hi) != bool(wanted.hi), not track.default,
                                               track.index))


def extracted_message(track: "VideoTrack") -> str:
    """Describe an extracted track for the history and the notification, as the manual extraction does.

    :param track: extracted track.
    :return: the message.
    """
    modifier = " HI" if track.language.hi else " forced" if track.language.forced else ""
    return (f"{language_from_alpha2(profile_code2(track.language))}{modifier} subtitles extracted from embedded "
            f"track {track.index}.")


class ExtractedSource:
    """A track extracted into a temporary folder to be translated. The folder is removed by :meth:`close`.

    Use it as a context manager: the folder is removed when the block ends, also on an error or a cancellation.

    :ivar artifact: the extracted file, in the language of the track. It is not in ``created_paths``: the folder
        is removed by :meth:`close`, not by a rollback.
    :ivar track: the track of the video file.
    :ivar kept_path: normal path the track was kept at by :meth:`keep`, if any.
    """

    def __init__(self, ctx: RunContext, artifact: Artifact, track: "VideoTrack", directory: str) -> None:
        """Wrap an extracted track.

        :param ctx: run state.
        :param artifact: the extracted file.
        :param track: the track of the video file.
        :param directory: temporary folder holding the file.
        :return: None
        """
        self.artifact = artifact
        self.track = track
        self.kept_path: str | None = None
        self._ctx = ctx
        self._directory = directory
        self._kept = False

    def keep(self, workflow_id: int | None = None, workflow_attempt: str | None = None) -> str | None:
        """Keep the track under its normal name, then record it (index, history action 7, notification) and publish it.

        An existing file at the normal path is never replaced: the track is then neither copied, recorded nor
        published. Errors are logged, not raised, so the translation can go on. Only the first call does anything.
        The job is renamed by the recording: the caller restores its name.

        :param workflow_id: ``workflowId`` stored in the history row, for a custom workflow run by the engine.
        :param workflow_attempt: attempt snapshot stored in the history row, with ``workflow_id``.
        :return: the normal path the track was kept at, or ``None``.
        :raises JobCanceled: if the job is canceled.
        """
        if self._kept:
            return self.kept_path
        self._kept = True

        from subtitles.embedded import ExtractedTrack, keep_extracted_track, video_track_record
        ctx = self._ctx
        media_id = _media_id(ctx)
        media_type = translation_media_type(ctx.media_type)
        language = self.track.language
        try:
            record = video_track_record(media_type, media_id, self.track.index, profile_code2(language),
                                        bool(language.forced), bool(language.hi)) if media_id else None
            if record is None:
                logging.info(f'BAZARR is not keeping the extracted embedded subtitle of {ctx.path}: the media is '
                             f'not in the database')
                return None
            # The workflow columns are passed only when given, so the call stays the same without them.
            workflow = {} if workflow_id is None else {"workflow_id": workflow_id,
                                                       "workflow_attempt": workflow_attempt}
            self.kept_path = keep_extracted_track(
                ExtractedTrack(path=self.artifact.path, media_type=media_type, record=record, video_path=ctx.path,
                               media_id=media_id),
                ctx.job_id, **workflow)
        except JobCanceled:
            raise
        except Exception:
            logging.exception(f'BAZARR failed keeping the extracted embedded subtitle {self.artifact.path}')
        return self.kept_path

    def close(self) -> None:
        """Remove the temporary folder and the extracted file in it. A kept copy stays.

        :return: None
        """
        shutil.rmtree(self._directory, ignore_errors=True)

    def __enter__(self) -> "ExtractedSource":
        """Enter the block using the extracted file.

        :return: this object.
        """
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None,
                 traceback: TracebackType | None) -> None:
        """Remove the temporary folder when the block ends.

        :param exc_type: type of the exception ending the block, if any.
        :param exc: exception ending the block, if any.
        :param traceback: its traceback.
        :return: None, so an exception propagates.
        """
        self.close()


class DirectEmbeddedSource:
    """Obtain a subtitle from the tracks of the video file, for a custom workflow.

    As for the providers, searching and saving are separate: :meth:`search` reads the tracks and writes nothing.
    A track found adds the attempt to ``ctx.found_sources``, even if extracting it then fails.

    - Attempt without translate step: :meth:`save` extracts the track under its normal name, never replacing an
      existing file, and returns it as the result (history action 7, score 100%, the file in ``created_paths``).
      Recording and publishing it is left to the engine, after the final steps.
    - Attempt with a translate step: :meth:`extract_source` extracts the track in the source language into a
      temporary folder. The engine translates :attr:`ExtractedSource.artifact`, calls
      :meth:`ExtractedSource.keep` first if the translate step keeps its source, and closes it in every case.
    """

    def search(self, ctx: RunContext, attempt: Attempt,
               excluded_tracks: frozenset[int] = frozenset()) -> "VideoTrack | None":
        """Find the best track for the wanted language, or for the source language of a translating attempt.

        :param ctx: run state.
        :param attempt: attempt being run.
        :param excluded_tracks: stream indexes of the tracks rejected earlier in the run.
        :return: the track, or ``None`` if the video file has none. Reading errors propagate.
        :raises OSError: the media file is missing.
        :raises fese.exceptions.InvalidSource: ffprobe cannot read the file.
        """
        from subtitles.embedded import _language_from_alpha2, read_text_tracks
        tracks = read_text_tracks(ctx.path)
        wanted = ctx.language.language
        transform = attempt.translate_transform
        if transform is None:
            matches = wanted_tracks(tracks, wanted, ctx.language.hi_mode)
        else:
            source_language = translation_source_language(transform)
            matches = source_tracks(tracks, _language_from_alpha2(source_language), wanted)
        matches = [track for track in matches if track.index not in excluded_tracks]
        if not matches:
            logging.debug(f'BAZARR no usable embedded track for {parse_language_object(wanted)} in {ctx.path}')
            return None
        ctx.found_sources.add(attempt.id)
        return matches[0]

    def save(self, ctx: RunContext, attempt: Attempt, track: "VideoTrack") -> list[Artifact]:
        """Extract a track under its normal name, as the result of the attempt. Errors are logged, not raised.

        :param ctx: run state.
        :param attempt: attempt that found the track; it does not translate.
        :param track: track returned by :meth:`search`.
        :return: the extracted file; empty if a file already has its name or the extraction failed.
        """
        from subtitles.embedded import SubtitlesAlreadyExistError, extract_video_track
        language = track.language
        try:
            path = extract_video_track(ctx.path, track.index, profile_code2(language), bool(language.forced),
                                       bool(language.hi), convert_to_srt=convert_to_srt(ctx))
        except SubtitlesAlreadyExistError as e:
            logging.info(f'BAZARR is not extracting the embedded subtitle: {e.path} already exists')
            return []
        except Exception:
            logging.exception(f'BAZARR failed extracting embedded track {track.index} of {ctx.path}')
            return []
        return [Artifact(path=path,
                         language=language,
                         source=attempt.source,
                         provider=None,
                         score=ctx.max_score,
                         max_score=ctx.max_score,
                         subtitle=None,
                         created_paths=[path],
                         history_action=EXTRACTED_ACTION,
                         description=extracted_message(track))]

    def extract_source(self, ctx: RunContext, attempt: Attempt, track: "VideoTrack") -> ExtractedSource | None:
        """Extract a track into a new temporary folder, to be translated. Errors are logged, not raised.

        :param ctx: run state.
        :param attempt: translating attempt that found the track.
        :param track: track returned by :meth:`search`.
        :return: the extracted source, to close once used; ``None`` if the extraction failed (nothing is left).
        """
        from subtitles.embedded import extract_video_track
        language = track.language
        directory = tempfile.mkdtemp(prefix='bazarr_extract_')
        try:
            path = extract_video_track(ctx.path, track.index, profile_code2(language), bool(language.forced),
                                       bool(language.hi), directory=directory, convert_to_srt=convert_to_srt(ctx))
        except Exception:
            shutil.rmtree(directory, ignore_errors=True)
            logging.exception(f'BAZARR failed extracting embedded track {track.index} of {ctx.path}')
            return None
        except BaseException:
            shutil.rmtree(directory, ignore_errors=True)
            raise
        artifact = Artifact(path=path,
                            language=language,
                            source=attempt.source,
                            provider=None,
                            score=ctx.max_score,
                            max_score=ctx.max_score,
                            subtitle=None,
                            temporary=True)
        return ExtractedSource(ctx, artifact, track, directory)

    def fetch(self, ctx: RunContext, attempt: Attempt) -> list[Artifact]:
        """Search, then extract, translating the track for a translating attempt.

        For a translating attempt, the track is kept first if the translate step keeps its source, then translated
        with :class:`TranslateStep`; the temporary file is removed in every case. Only the translate step runs here:
        an engine that applies other transforms, limiters or job state handling uses :meth:`search`,
        :meth:`save` and :meth:`extract_source` instead.

        :param ctx: run state.
        :param attempt: attempt being run.
        :return: the extracted file, or the translation; empty on a miss or a failure.
        :raises JobCanceled: if the job is canceled during the translation.
        """
        track = self.search(ctx, attempt)
        if track is None:
            return []
        transform = attempt.translate_transform
        if transform is None:
            return self.save(ctx, attempt, track)

        extracted = self.extract_source(ctx, attempt, track)
        if extracted is None:
            return []
        with extracted:
            if transform.keep_source:
                extracted.keep()
            outcome = TranslateStep().apply(ctx, extracted.artifact, transform)
        return [outcome.artifact] if outcome.status == "ok" else []
