# coding=utf-8

import logging
import os

from dataclasses import dataclass

from subliminal_patch.core import get_subtitle_path
from subzero.language import Language

from .core.translator_utils import (validate_translation_params, convert_language_codes, create_process_result,
                                    get_translation_extension)
from .services.translator_factory import TranslatorFactory
from languages.get_languages import alpha3_from_alpha2, language_from_alpha2, language_from_alpha3
from app.config import settings
from app.jobs_queue import jobs_queue, JobCanceled
from radarr.history import history_log_movie
from sonarr.history import history_log
from sportarr.history import history_log_sports
from subtitles.processing import ProcessSubtitlesResult
from utilities.helper import get_target_folder

# How the history message names the translator, after "translated to <language>". Google and Gemini add nothing.
_TRANSLATOR_WORDING = {
    'lingarr': ' using Lingarr',
    'openai_compatible': ' using OpenAI-compatible translator',
}


@dataclass(frozen=True)
class TranslatedFile:
    """A subtitles file written by a translator.

    :ivar path: path of the translated subtitles file.
    :ivar history: what the history row of the translation holds (action 6); ``None`` if the translator returned
        without writing the file (nothing to translate), which gets no history row.
    """

    path: str
    history: ProcessSubtitlesResult | None


def extract_and_translate_embedded(subtitles_id: int, media_type: str, video_path: str, from_lang: str,
                                   to_lang: str, forced: bool, hi: bool, sonarr_series_id: int | None,
                                   sonarr_episode_id: int | None, radarr_id: int | None, metadata: object | None,
                                   original_format: bool = False, job_id: int | None = None,
                                   sportarr_league_id: int | None = None, sports_event_id: int | None = None,
                                   overwrite: bool = False) -> None:
    """
    Extract an embedded subtitles track then translate the resulting external file, both inside a single job.

    Called without ``job_id``, the job is queued and nothing runs now.

    :param subtitles_id: primary key of the embedded subtitles record to extract.
    :param media_type: type of the media the subtitles belong to.
    :param video_path: path of the video the subtitles belong to.
    :param from_lang: code2 of the source language.
    :param to_lang: code2 of the target language.
    :param forced: whether the translated subtitles are forced.
    :param hi: whether the translated subtitles are for the hearing impaired.
    :param sonarr_series_id: Sonarr series ID, for episodes.
    :param sonarr_episode_id: Sonarr episode ID, for episodes.
    :param radarr_id: Radarr movie ID, for movies.
    :param metadata: media metadata used to post-process the translated file.
    :param original_format: keep the source subtitles format when the translator supports it.
    :param job_id: ID of the running job.
    :param sportarr_league_id: Sportarr league ID, for sports events.
    :param sports_event_id: Sportarr event ID, for sports events.
    :param overwrite: replace a file already at the extraction destination; otherwise the extraction fails
        and nothing is translated.
    :raises SubtitlesAlreadyExistError: a file exists at the extraction destination and ``overwrite`` is false.
    """
    # add_job_from_function must remain the first statement: it binds the caller's locals to this signature, so
    # no other local variable can exist yet.
    if not job_id:
        jobs_queue.add_job_from_function(f'Extracting and translating from {from_lang.upper()} to '
                                         f'{to_lang.upper()}', is_progress=True, is_cancellable=True)
        return

    from subtitles.embedded import extract_embedded_subtitle
    subtitles_path = extract_embedded_subtitle(subtitles_id=subtitles_id, media_type=media_type, job_id=job_id,
                                               overwrite=overwrite)
    if not subtitles_path:
        logging.error(f'BAZARR was unable to extract embedded subtitles track id {subtitles_id}, '
                      f'aborting translation')
        return

    translate_subtitles_file(video_path=video_path, source_srt_file=subtitles_path, from_lang=from_lang,
                             to_lang=to_lang, forced=forced, hi=hi, media_type=media_type,
                             sonarr_series_id=sonarr_series_id, sonarr_episode_id=sonarr_episode_id,
                             radarr_id=radarr_id, metadata=metadata, original_format=original_format,
                             job_id=job_id, sportarr_league_id=sportarr_league_id,
                             sports_event_id=sports_event_id)


def translation_history(video_path: str, dest_srt_file: str, from_lang: str, to_lang: str, forced: bool, hi: bool,
                        media_type: str, translator_type: str) -> ProcessSubtitlesResult:
    """Describe a translation for its history row and notification, as the translator services used to.

    :param video_path: path of the video the subtitles belong to.
    :param dest_srt_file: path of the translated subtitles file.
    :param from_lang: code2 of the source language.
    :param to_lang: code2 of the target language.
    :param forced: whether the translated subtitles are forced.
    :param hi: whether the translated subtitles are for the hearing impaired.
    :param media_type: ``episode``, ``movie`` or ``sports``.
    :param translator_type: translator service that wrote the file.
    :return: the result, scored ``translator.default_score`` percent of the maximum score of the media type.
    """
    message = (f"{language_from_alpha2(from_lang)} subtitles translated to "
               f"{language_from_alpha3(alpha3_from_alpha2(to_lang))}{_TRANSLATOR_WORDING.get(translator_type, '')}.")
    return create_process_result(message, video_path, to_lang, forced, hi, dest_srt_file, media_type)


def log_translation_history(media_type: str, result: ProcessSubtitlesResult, sonarr_series_id: int | None,
                            sonarr_episode_id: int | None, radarr_id: int | None,
                            sportarr_league_id: int | None = None, sports_event_id: int | None = None) -> None:
    """Write the action 6 history row of a translation that no workflow records (manual translation).

    :param media_type: ``episode``, ``movie`` or ``sports``.
    :param result: description of the translation, from :func:`translation_history`.
    :param sonarr_series_id: Sonarr series ID, for episodes.
    :param sonarr_episode_id: Sonarr episode ID, for episodes.
    :param radarr_id: Radarr movie ID, for movies.
    :param sportarr_league_id: Sportarr league ID, for sports events.
    :param sports_event_id: Sportarr event ID, for sports events.
    :return: None
    """
    if media_type == 'episode':
        history_log(action=6, sonarr_series_id=sonarr_series_id, sonarr_episode_id=sonarr_episode_id, result=result)
    elif media_type == 'sports':
        history_log_sports(action=6, sportarr_league_id=sportarr_league_id, sports_event_id=sports_event_id,
                           result=result)
    else:
        history_log_movie(action=6, radarr_id=radarr_id, result=result)


def translate_to_file(video_path: str, source_srt_file: str, from_lang: str, to_lang: str, forced: bool,
                      hi: bool, media_type: str, sonarr_series_id: int | None, sonarr_episode_id: int | None,
                      radarr_id: int | None, original_format: bool = False, job_id: int | None = None,
                      sportarr_league_id: int | None = None, sports_event_id: int | None = None) -> TranslatedFile:
    """
    Translate a subtitles file inline, within the caller's job, without writing history or post-processing.

    Nothing is queued and the job is not renamed. The translator still reports progress to ``job_id`` and honours
    its cancellation. The caller records the translation from the returned description.

    :param video_path: path of the video the subtitles belong to.
    :param source_srt_file: path of the subtitles file to translate.
    :param from_lang: code2 of the source language.
    :param to_lang: code2 of the target language.
    :param forced: whether the translated subtitles are forced.
    :param hi: whether the translated subtitles are for the hearing impaired.
    :param media_type: type of the media the subtitles belong to.
    :param sonarr_series_id: Sonarr series ID, for episodes.
    :param sonarr_episode_id: Sonarr episode ID, for episodes.
    :param radarr_id: Radarr movie ID, for movies.
    :param original_format: keep the source subtitles format when the translator supports it.
    :param job_id: ID of the running job used for progress and cancellation.
    :param sportarr_league_id: Sportarr league ID, for sports events.
    :param sports_event_id: Sportarr event ID, for sports events.
    :return: the translated file and its history description.
    :raises JobCanceled: if the job is canceled during translation.
    :raises RuntimeError: if the translator reports a failed translation.
    """
    try:
        logging.debug(f'Translation request: video={video_path}, source={source_srt_file}, from={from_lang}, to={to_lang}')

        validate_translation_params(video_path, source_srt_file, from_lang, to_lang)
        lang_obj, orig_to_lang = convert_language_codes(to_lang, forced, hi)

        logging.debug(f'BAZARR is translating in {lang_obj} this subtitles {source_srt_file}')

        translator_type = settings.translator.translator_type or 'google'

        # Preserve the source subtitle format (.ass/.vtt) when requested instead of always
        # writing .srt. Gemini only supports SRT and is handled by get_translation_extension.
        dest_extension = get_translation_extension(source_srt_file, original_format, translator_type)
        logging.debug(f'Translation destination extension: {dest_extension} '
                      f'(original_format={original_format}, translator={translator_type})')

        # get the destination path if the subtitles are alongside the video
        dest_srt_file_if_alongside_video = get_subtitle_path(
            video_path,
            language=lang_obj if isinstance(lang_obj, Language) else lang_obj.subzero_language(),
            extension=dest_extension,
            forced_tag=forced,
            hi_tag=hi,
            m49_language_tag=settings.general.use_m49_language_tag,
        )

        # get the real destination path taking into account if the user set up Bazarr to store external subtitles in
        #  a custom folder or relative folder
        dest_dir_for_srt = get_target_folder(video_path)
        if dest_dir_for_srt:
            # if the user has set up Bazarr to store external subtitles in a custom folder, we need to add the custom
            # folder to the destination path
            dest_srt_file = os.path.join(dest_dir_for_srt, os.path.basename(dest_srt_file_if_alongside_video))
        else:
            # otherwise, we just use the destination path as it is
            dest_srt_file = dest_srt_file_if_alongside_video

        logging.debug(f'Using translator type: {translator_type}')

        translator = TranslatorFactory.create_translator(
            translator_type,
            source_srt_file=source_srt_file,
            dest_srt_file=dest_srt_file,
            lang_obj=lang_obj,
            from_lang=from_lang,
            to_lang=alpha3_from_alpha2(to_lang),
            media_type=media_type,
            video_path=video_path,
            orig_to_lang=orig_to_lang,
            forced=forced,
            hi=hi,
            sonarr_series_id=sonarr_series_id,
            sonarr_episode_id=sonarr_episode_id,
            radarr_id=radarr_id,
            sportarr_league_id=sportarr_league_id,
            sports_event_id=sports_event_id
        )

        logging.debug(f'Created translator instance: {translator.__class__.__name__}')
        result = translator.translate(job_id=job_id)
        if result is False:
            raise RuntimeError(f'{translator.__class__.__name__} returned a failed translation result')
        logging.debug(f'BAZARR saved translated subtitles to {dest_srt_file}')
        # A translator returns without writing anything when there is nothing to translate: no history then.
        history = translation_history(video_path, dest_srt_file, from_lang, orig_to_lang, forced, hi, media_type,
                                      translator_type) if os.path.isfile(dest_srt_file) else None
        return TranslatedFile(path=result, history=history)

    except JobCanceled:
        logging.info(f'Translation canceled by user: {source_srt_file}')
        raise

    except Exception as e:
        logging.error(f'Translation failed: {str(e)}', exc_info=True)
        raise


def _postprocess(translated_path: str, media_type: str, metadata: object | None, sonarr_episode_id: int | None,
                 radarr_id: int | None) -> None:
    """Post-process a manually translated file (permissions, indexing, library refresh), if metadata is given.

    :param translated_path: path of the translated subtitles file.
    :param media_type: type of the media the subtitles belong to.
    :param metadata: media metadata; nothing is done without it.
    :param sonarr_episode_id: Sonarr episode ID, for episodes.
    :param radarr_id: Radarr movie ID, for movies.
    :return: None
    """
    if metadata is not None:
        from api.subtitles.subtitles import postprocess_subtitles
        # Manual API translations include metadata for library refresh; automated fallback
        # re-indexes the translated sidecar in the download workflow instead.
        postprocess_subtitles(translated_path, media_type, metadata,
                              sonarr_episode_id if media_type == 'episode' else radarr_id)


def translate_file(video_path: str, source_srt_file: str, from_lang: str, to_lang: str, forced: bool,
                   hi: bool, media_type: str, sonarr_series_id: int | None, sonarr_episode_id: int | None,
                   radarr_id: int | None, metadata: object | None, original_format: bool = False,
                   job_id: int | None = None, sportarr_league_id: int | None = None,
                   sports_event_id: int | None = None) -> str:
    """
    Translate a subtitles file inline, within the caller's job. No history is written.

    Nothing is queued and the job is not renamed. The translator still reports progress to ``job_id``
    and honours its cancellation.

    :param video_path: path of the video the subtitles belong to.
    :param source_srt_file: path of the subtitles file to translate.
    :param from_lang: code2 of the source language.
    :param to_lang: code2 of the target language.
    :param forced: whether the translated subtitles are forced.
    :param hi: whether the translated subtitles are for the hearing impaired.
    :param media_type: type of the media the subtitles belong to.
    :param sonarr_series_id: Sonarr series ID, for episodes.
    :param sonarr_episode_id: Sonarr episode ID, for episodes.
    :param radarr_id: Radarr movie ID, for movies.
    :param metadata: media metadata; when not ``None``, the result is post-processed (library refresh).
    :param original_format: keep the source subtitles format when the translator supports it.
    :param job_id: ID of the running job used for progress and cancellation.
    :param sportarr_league_id: Sportarr league ID, for sports events.
    :param sports_event_id: Sportarr event ID, for sports events.
    :return: path of the translated subtitles file.
    :raises JobCanceled: if the job is canceled during translation.
    :raises RuntimeError: if the translator reports a failed translation.
    """
    translated = translate_to_file(video_path=video_path, source_srt_file=source_srt_file, from_lang=from_lang,
                                   to_lang=to_lang, forced=forced, hi=hi, media_type=media_type,
                                   sonarr_series_id=sonarr_series_id, sonarr_episode_id=sonarr_episode_id,
                                   radarr_id=radarr_id, original_format=original_format, job_id=job_id,
                                   sportarr_league_id=sportarr_league_id, sports_event_id=sports_event_id)
    _postprocess(translated.path, media_type, metadata, sonarr_episode_id, radarr_id)
    return translated.path


def translate_subtitles_file(video_path: str, source_srt_file: str, from_lang: str, to_lang: str, forced: bool,
                             hi: bool, media_type: str, sonarr_series_id: int | None, sonarr_episode_id: int | None,
                             radarr_id: int | None, metadata: object | None, original_format: bool = False,
                             job_id: int | None = None, sportarr_league_id: int | None = None,
                             sports_event_id: int | None = None) -> str | None:
    """
    Translate a subtitles file in its own job, as the manual translation does, and write its history row.

    Called without ``job_id``, the job is queued and nothing runs now. The action 6 history row is written here, then
    the file is post-processed when ``metadata`` is given. The job is renamed once the translation ends.

    :param video_path: path of the video the subtitles belong to.
    :param source_srt_file: path of the subtitles file to translate.
    :param from_lang: code2 of the source language.
    :param to_lang: code2 of the target language.
    :param forced: whether the translated subtitles are forced.
    :param hi: whether the translated subtitles are for the hearing impaired.
    :param media_type: type of the media the subtitles belong to.
    :param sonarr_series_id: Sonarr series ID, for episodes.
    :param sonarr_episode_id: Sonarr episode ID, for episodes.
    :param radarr_id: Radarr movie ID, for movies.
    :param metadata: media metadata; when not ``None``, the result is post-processed (library refresh).
    :param original_format: keep the source subtitles format when the translator supports it.
    :param job_id: ID of the running job.
    :param sportarr_league_id: Sportarr league ID, for sports events.
    :param sports_event_id: Sportarr event ID, for sports events.
    :return: path of the translated subtitles file, or ``None`` when the job was queued.
    :raises JobCanceled: if the job is canceled during translation.
    :raises RuntimeError: if the translator reports a failed translation.
    """
    # add_job_from_function must remain the first statement: it rebuilds the call from the caller's locals.
    if not job_id:
        jobs_queue.add_job_from_function(f'Translating from {from_lang.upper()} to {to_lang.upper()} using '
                                         f'{settings.translator.translator_type.replace("_", " ").title()}',
                                         is_progress=True, is_cancellable=True)
        return

    try:
        translated = translate_to_file(video_path=video_path, source_srt_file=source_srt_file,
                                       from_lang=from_lang, to_lang=to_lang, forced=forced, hi=hi,
                                       media_type=media_type, sonarr_series_id=sonarr_series_id,
                                       sonarr_episode_id=sonarr_episode_id, radarr_id=radarr_id,
                                       original_format=original_format, job_id=job_id,
                                       sportarr_league_id=sportarr_league_id, sports_event_id=sports_event_id)
        if translated.history is not None:
            log_translation_history(media_type, translated.history, sonarr_series_id=sonarr_series_id,
                                    sonarr_episode_id=sonarr_episode_id, radarr_id=radarr_id,
                                    sportarr_league_id=sportarr_league_id, sports_event_id=sports_event_id)
        _postprocess(translated.path, media_type, metadata, sonarr_episode_id, radarr_id)
        return translated.path

    finally:
        jobs_queue.update_job_name(job_id=job_id,
                                   new_job_name=f'Translated from {from_lang.upper()} to {to_lang.upper()} using '
                                                f'{settings.translator.translator_type.replace("_", " ").title()}')
