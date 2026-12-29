# coding=utf-8

import logging
import re
import pysubs2

from random import randint

from subliminal_patch.providers.utils import FIRST_THOUSAND_OR_SO_USER_AGENTS as AGENT_LIST

from retry.api import retry
from ..core.translator_utils import add_translator_info, create_process_result, save_translated_subtitles
from sonarr.history import history_log
from radarr.history import history_log_movie
from sportarr.history import history_log_sports
from deep_translator import GoogleTranslator
from concurrent.futures import ThreadPoolExecutor
from app.jobs_queue import jobs_queue, JobCanceled
from deep_translator.exceptions import TooManyRequests, RequestError, TranslationNotFound
from languages.get_languages import language_from_alpha2, language_from_alpha3

logger = logging.getLogger(__name__)


class GoogleTranslatorService:

    def __init__(self, source_srt_file, dest_srt_file, lang_obj, to_lang, from_lang, media_type,
                 video_path, orig_to_lang, forced, hi, sonarr_series_id, sonarr_episode_id,
                 radarr_id, sportarr_league_id=None, sports_event_id=None):
        self.source_srt_file = source_srt_file
        self.dest_srt_file = dest_srt_file
        self.lang_obj = lang_obj
        self.to_lang = to_lang
        self.from_lang = from_lang
        self.media_type = media_type
        self.video_path = video_path
        self.orig_to_lang = orig_to_lang
        self.forced = forced
        self.hi = hi
        self.sonarr_series_id = sonarr_series_id
        self.sonarr_episode_id = sonarr_episode_id
        self.radarr_id = radarr_id
        self.sportarr_league_id = sportarr_league_id
        self.sports_event_id = sports_event_id
        self.language_code_convert_dict = {
            'he': 'iw',
            'zh': 'zh-CN',
            'zt': 'zh-TW',
        }

    def translate(self, job_id):
        try:
            subs = pysubs2.load(self.source_srt_file, encoding='utf-8')
            subs.remove_miscellaneous_events()
            source_texts = [x.text for x in subs]
            lines_list = [x.plaintext for x in subs]
            lines_list_len = len(lines_list)

            jobs_queue.update_job_progress(job_id=job_id, progress_max=lines_list_len,
                                           progress_message=self.source_srt_file)

            translated_lines = []
            logger.debug(f'starting translation for {self.source_srt_file}')

            def translate_line(line_id, subtitle_line):
                try:
                    jobs_queue.raise_if_cancel_requested(job_id)
                    translated_text = self._translate_text(subtitle_line, job_id)
                    translated_lines.append({'id': line_id, 'line': translated_text})
                except TranslationNotFound:
                    logger.debug(f'Unable to translate line {subtitle_line}')
                    translated_lines.append({'id': line_id, 'line': subtitle_line})
                finally:
                    jobs_queue.update_job_progress(job_id=job_id, progress_value=len(translated_lines))

            logger.debug(f'BAZARR is sending {lines_list_len} blocks to Google Translate')
            pool = ThreadPoolExecutor(max_workers=10)
            futures = []
            for i, line in enumerate(lines_list):
                future = pool.submit(translate_line, i, line)
                futures.append(future)
            pool.shutdown(wait=True)

            # Surface per-line failures instead of silently swallowing them. Previously, a line
            # that exhausted its retries (429/5xx/network error) was dropped, leaving its original
            # text in place and the subtitle was saved as if translation had succeeded. We now
            # collect those failures and abort so no partially-translated file is written.
            line_errors = []
            for future in futures:
                try:
                    future.result()
                except JobCanceled:
                    raise
                except Exception as e:
                    logger.error(f"Error in translation task: {e}")
                    line_errors.append(e)

            if line_errors:
                first_error = line_errors[0]
                message = (f'Google translation failed for {len(line_errors)}/{lines_list_len} line(s) '
                           f'({first_error.__class__.__name__}: {first_error}). '
                           f'Subtitle was not saved to avoid leaving partially-translated content.')
                logger.error(message)
                jobs_queue.update_job_progress(job_id=job_id, progress_message=message)
                raise RequestError(message)

            for i, line in enumerate(translated_lines):
                lines_list[line['id']] = line['line']

            logger.debug(f'BAZARR saving translated subtitles to {self.dest_srt_file}')
            for i, line in enumerate(subs):
                try:
                    if lines_list[i]:
                        line.plaintext = lines_list[i]
                    else:
                        # we assume that there was nothing to translate if Google returns None. ex.: "♪♪"
                        continue
                except IndexError:
                    logger.error(f'BAZARR is unable to translate malformed subtitles: {self.source_srt_file}')
                    jobs_queue.update_job_progress(job_id=job_id,
                                                   progress_message=f'Translation failed: Unable to translate '
                                                                    f'malformed subtitles for {self.source_srt_file}')
                    raise

            try:
                save_translated_subtitles(subs, source_texts, self.dest_srt_file)
                add_translator_info(self.dest_srt_file, f"# Subtitles translated with Google Translate # ")
            except OSError:
                logger.error(f'BAZARR is unable to save translated subtitles to {self.dest_srt_file}')
                jobs_queue.update_job_progress(job_id=job_id,
                                               progress_message=f'Translation failed: Unable to save translated '
                                                                f'subtitles to {self.dest_srt_file}')
                raise OSError

            message = f"{language_from_alpha2(self.from_lang)} subtitles translated to {language_from_alpha3(self.to_lang)}."
            result = create_process_result(message, self.video_path, self.orig_to_lang, self.forced, self.hi, self.dest_srt_file, self.media_type)

            if self.media_type == 'episode':
                history_log(action=6, sonarr_series_id=self.sonarr_series_id, sonarr_episode_id=self.sonarr_episode_id, result=result)
            elif self.media_type == 'sports':
                history_log_sports(action=6, sportarr_league_id=self.sportarr_league_id,
                                   sports_event_id=self.sports_event_id, result=result)
            else:
                history_log_movie(action=6, radarr_id=self.radarr_id, result=result)

            return self.dest_srt_file

        except JobCanceled:
            logger.info(f'BAZARR canceled Google translation for {self.source_srt_file}')
            jobs_queue.update_job_progress(job_id=job_id, progress_message='Google translation canceled')
            raise
        except Exception as e:
            logger.error(f'BAZARR encountered an error during translation: {str(e)}')
            jobs_queue.update_job_progress(job_id=job_id,
                                           progress_message=f'Google translation failed: {str(e)}')
            raise

    @retry(exceptions=(TooManyRequests, RequestError), tries=6, delay=1, backoff=2, jitter=(0, 1))
    def _translate_text(self, text, job_id):
        jobs_queue.raise_if_cancel_requested(job_id)
        try:
            translated_text = GoogleTranslator(
                source='auto',
                target=self.language_code_convert_dict.get(self.lang_obj.alpha2, self.lang_obj.alpha2),
                user_agent=AGENT_LIST[randint(0, len(AGENT_LIST) - 1)]
            ).translate(text=text)

            # The free Google endpoint occasionally answers 200 OK with an error/captcha HTML page
            # instead of a real translation. deep_translator then returns that error text (e.g.
            # "Error 500", "Too Many Requests", raw HTML) as the translation, which used to get
            # written straight into the subtitle. Detect and reject those so they are retried and,
            # if they persist, surfaced as a failure instead of being baked into the output.
            if translated_text is None or self._looks_like_error_response(translated_text):
                raise RequestError(f'Google Translate returned an invalid response: {translated_text!r}')

            return translated_text
        except (TooManyRequests, RequestError) as e:
            logger.error(f'Google Translate API error after retries: {str(e)}')
            jobs_queue.update_job_progress(job_id=job_id,
                                           progress_message=f'Google Translate API error: {str(e)}')
            raise
        except Exception as e:
            logger.error(f'Unexpected error in Google translation: {str(e)}')
            jobs_queue.update_job_progress(job_id=job_id,
                                           progress_message=f'Translation error: {str(e)}')
            raise

    @staticmethod
    def _looks_like_error_response(text: str) -> bool:
        """Heuristic guard against Google serving an error/captcha page as a translation."""
        if not text:
            return False
        # Raw HTML leaking through (error pages, captcha interstitials).
        if re.search(r'<\s*(html|body|div|br|p|DOCTYPE)[^>]*>', text, re.IGNORECASE):
            return True
        lowered = text.lower()
        error_markers = (
            'too many requests', 'server error', 'internal server error',
            'service unavailable', 'bad gateway', 'temporarily unavailable',
            'captcha', 'unusual traffic', 'rate limit',
        )
        if any(marker in lowered for marker in error_markers):
            return True
        # "Error 500", "HTTP 429", standalone "500"/"429" style leftovers.
        if re.search(r'\b(error|http)[ _-]?\d{3}\b', lowered):
            return True
        return False
