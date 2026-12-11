# coding=utf-8

import logging
import re
import threading
import time
import pysubs2

from random import randint

from subliminal_patch.providers.utils import FIRST_THOUSAND_OR_SO_USER_AGENTS as AGENT_LIST

from retry.api import retry
from ..core.translator_utils import add_translator_info, create_process_result, format_source_language_name
from sonarr.history import history_log
from radarr.history import history_log_movie
from deep_translator import GoogleTranslator
from app.jobs_queue import jobs_queue, JobCanceled
from deep_translator.exceptions import TooManyRequests, RequestError, TranslationNotFound
from languages.get_languages import language_from_alpha3

logger = logging.getLogger(__name__)

GOOGLE_MAX_BATCH_LINES = 25
GOOGLE_MAX_BATCH_CHARS = 1800
GOOGLE_MAX_REQUESTS_PER_SECOND = 3.0
GOOGLE_RATE_LIMIT_PENALTY_SECONDS = 2.0


class _GoogleRateLimiter:
    """Thread-safe minimum-interval limiter to stay below Google Translate's 5 req/s cap."""

    def __init__(self, max_per_second=GOOGLE_MAX_REQUESTS_PER_SECOND, clock=time.monotonic, sleeper=time.sleep):
        self._min_interval = (1.0 / max_per_second) if max_per_second > 0 else 0.0
        self._clock = clock
        self._sleeper = sleeper
        self._lock = threading.Lock()
        self._next_allowed_at = 0.0

    def acquire(self):
        while True:
            with self._lock:
                now = self._clock()
                wait_for = self._next_allowed_at - now
                if wait_for <= 0:
                    self._next_allowed_at = now + self._min_interval
                    return
            self._sleeper(wait_for)

    def penalize(self, seconds=GOOGLE_RATE_LIMIT_PENALTY_SECONDS):
        with self._lock:
            target = self._clock() + max(0.0, seconds)
            if target > self._next_allowed_at:
                self._next_allowed_at = target

    def reset(self):
        with self._lock:
            self._next_allowed_at = 0.0


_GOOGLE_RATE_LIMITER = _GoogleRateLimiter()


def _build_batches(items, max_lines=GOOGLE_MAX_BATCH_LINES, max_chars=GOOGLE_MAX_BATCH_CHARS):
    """Pack (cue_idx, sub_idx, text) items into newline-delimited batches bounded by lines and chars."""
    batches = []
    current = []
    current_chars = 0

    for item in items:
        text_len = len(item[2])
        separator_len = 1 if current else 0
        exceeds_lines = len(current) >= max_lines
        exceeds_chars = current and (current_chars + separator_len + text_len > max_chars)
        if exceeds_lines or exceeds_chars:
            batches.append(current)
            current = [item]
            current_chars = text_len
        else:
            current.append(item)
            current_chars += separator_len + text_len

    if current:
        batches.append(current)

    return batches


class GoogleTranslatorService:

    def __init__(self, source_srt_file, dest_srt_file, lang_obj, to_lang, from_lang, media_type,
                 video_path, orig_to_lang, forced, hi, sonarr_series_id, sonarr_episode_id,
                 radarr_id):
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
        self._rate_limiter = _GOOGLE_RATE_LIMITER
        self.language_code_convert_dict = {
            'he': 'iw',
            'zh': 'zh-CN',
            'zt': 'zh-TW',
        }

    def _translate_batch_items(self, batch, job_id):
        """Translate a batch of (cue_idx, sub_idx, text) entries, bisecting on line-count mismatch."""
        if not batch:
            return []

        if len(batch) == 1:
            cue_idx, sub_idx, single_text = batch[0]
            try:
                translated = self._translate_text(single_text, job_id)
            except TranslationNotFound:
                logger.debug(f'Unable to translate line {single_text}')
                translated = single_text
            if self._looks_like_error_response(translated):
                raise RequestError(f'Google Translate returned an invalid response: {translated!r}')
            return [(cue_idx, sub_idx, translated)]

        joined = '\n'.join(item[2] for item in batch)
        try:
            translated_block = self._translate_text(joined, job_id)
        except TranslationNotFound:
            mid = len(batch) // 2
            return self._translate_batch_items(batch[:mid], job_id) + self._translate_batch_items(batch[mid:], job_id)

        parts = translated_block.splitlines()
        if len(parts) != len(batch):
            logger.debug(
                f'Google batch line-count mismatch (expected {len(batch)}, got {len(parts)}); bisecting'
            )
            mid = len(batch) // 2
            return self._translate_batch_items(batch[:mid], job_id) + self._translate_batch_items(batch[mid:], job_id)

        for part in parts:
            if self._looks_like_error_response(part):
                raise RequestError(f'Google Translate returned an invalid response: {part!r}')

        return [(batch[i][0], batch[i][1], parts[i]) for i in range(len(batch))]

    def translate(self, job_id):
        try:
            subs = pysubs2.load(self.source_srt_file, encoding='utf-8')
            subs.remove_miscellaneous_events()
            lines_list = [x.plaintext for x in subs]
            lines_list_len = len(lines_list)

            jobs_queue.update_job_progress(job_id=job_id, progress_max=lines_list_len,
                                           progress_message=self.source_srt_file)

            logger.debug(f'starting translation for {self.source_srt_file}')

            cue_slots = []
            translatable_items = []
            translatable_cue_indices = set()
            for cue_idx, cue_text in enumerate(lines_list):
                sub_lines = cue_text.split('\n')
                cue_slots.append(list(sub_lines))
                for sub_idx, sub_line in enumerate(sub_lines):
                    if sub_line.strip():
                        translatable_items.append((cue_idx, sub_idx, sub_line))
                        translatable_cue_indices.add(cue_idx)

            batches = _build_batches(translatable_items)
            logger.debug(
                f'BAZARR is sending {lines_list_len} blocks ({len(translatable_items)} non-blank lines) '
                f'to Google Translate in {len(batches)} batch(es)'
            )

            completed_cues = set()
            for batch in batches:
                jobs_queue.raise_if_cancel_requested(job_id)
                try:
                    results = self._translate_batch_items(batch, job_id)
                except JobCanceled:
                    raise
                except Exception as first_error:
                    failed_count = max(1, len(translatable_cue_indices) - len(completed_cues))
                    message = (f'Google translation failed for {failed_count}/{lines_list_len} line(s) '
                               f'({first_error.__class__.__name__}: {first_error}). '
                               f'Subtitle was not saved to avoid leaving partially-translated content.')
                    logger.error(message)
                    jobs_queue.update_job_progress(job_id=job_id, progress_message=message)
                    raise RequestError(message) from first_error

                for cue_idx, sub_idx, translated_line in results:
                    cue_slots[cue_idx][sub_idx] = translated_line
                    completed_cues.add(cue_idx)

                completed_count = sum(
                    1 for idx in range(lines_list_len) if idx in completed_cues or idx not in translatable_cue_indices
                )
                jobs_queue.update_job_progress(job_id=job_id, progress_value=completed_count)

            for i in range(lines_list_len):
                lines_list[i] = '\n'.join(cue_slots[i])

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
                subs.save(self.dest_srt_file)
                add_translator_info(self.dest_srt_file, f"# Subtitles translated with Google Translate # ")
            except OSError:
                logger.error(f'BAZARR is unable to save translated subtitles to {self.dest_srt_file}')
                jobs_queue.update_job_progress(job_id=job_id,
                                               progress_message=f'Translation failed: Unable to save translated '
                                                                f'subtitles to {self.dest_srt_file}')
                raise OSError

            message = f"{format_source_language_name(self.from_lang)} subtitles translated to {language_from_alpha3(self.to_lang)}."
            result = create_process_result(message, self.video_path, self.orig_to_lang, self.forced, self.hi,
                                           self.dest_srt_file, self.media_type, provider='google_translate')

            if self.media_type == 'episode':
                history_log(action=6, sonarr_series_id=self.sonarr_series_id, sonarr_episode_id=self.sonarr_episode_id, result=result)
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

    @retry(exceptions=(TooManyRequests, RequestError), tries=4, delay=1, backoff=2, jitter=(0, 0.5))
    def _translate_text(self, text, job_id):
        jobs_queue.raise_if_cancel_requested(job_id)
        try:
            self._rate_limiter.acquire()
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
        except TooManyRequests as e:
            self._rate_limiter.penalize()
            logger.warning(f'Google Translate rate limit hit: {str(e)}')
            jobs_queue.update_job_progress(job_id=job_id,
                                           progress_message=f'Google Translate rate limit hit: {str(e)}')
            raise
        except RequestError as e:
            logger.warning(f'Google Translate request error: {str(e)}')
            jobs_queue.update_job_progress(job_id=job_id,
                                           progress_message=f'Google Translate request error: {str(e)}')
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
