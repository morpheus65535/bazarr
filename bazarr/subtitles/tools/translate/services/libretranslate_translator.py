# coding=utf-8

import logging
import re
import time

import pysubs2
import requests

from app.config import settings
from app.jobs_queue import jobs_queue, JobCanceled
from languages.get_languages import alpha2_from_alpha3, language_from_alpha3
from radarr.history import history_log_movie
from sonarr.history import history_log

from ..core.translator_utils import (
    add_translator_info,
    create_process_result,
    format_source_language_name,
)

logger = logging.getLogger(__name__)

DEFAULT_LIBRETRANSLATE_BATCH_SIZE = 50
DEFAULT_LIBRETRANSLATE_TIMEOUT_SECONDS = 120
DEFAULT_LANGUAGES_TIMEOUT_SECONDS = 10
MAX_LIBRETRANSLATE_RETRIES = 3

_LANG_CANDIDATES = {
    'pb': ('pb', 'pt-br', 'pt'),
    'pt': ('pt', 'pt-br', 'pb'),
    'zt': ('zt', 'zh-hant', 'zh-tw', 'zh'),
    'zh': ('zh', 'zh-hans', 'zh-cn'),
}

_DEFAULT_CODE_MAP = {
    'pb': 'pt-BR',
    'zt': 'zh-TW',
    'zh': 'zh-CN',
}

_ASS_OVERRIDE_TAG_RE = re.compile(r'(\{\\[^}]*\})')
_SEGMENT_BOUNDARY_RE = re.compile(
    r'^(?P<lead>(?:\\[Nnh]|\s)*)(?P<body>.*?)(?P<trail>(?:\\[Nnh]|\s)*)$',
    re.DOTALL,
)
_ASS_NEWLINE_RE = re.compile(r'\\[Nn]')


def _plain_to_ass_text(text):
    """Convert real line breaks back to pysubs2 ASS line-break sequences."""
    normalized = str(text or '').replace('\r\n', '\n').replace('\r', '\n')
    return normalized.replace('\n', '\\N')


def _extract_event_segments(raw_text):
    """Split subtitle text into preserved ASS tokens/boundaries and clean plain segments."""
    tokens = _ASS_OVERRIDE_TAG_RE.split(raw_text or '')
    slots = []
    for token_idx, token in enumerate(tokens):
        if not token or _ASS_OVERRIDE_TAG_RE.fullmatch(token):
            continue
        match = _SEGMENT_BOUNDARY_RE.match(token)
        if not match:
            continue
        lead = match.group('lead')
        body = match.group('body')
        trail = match.group('trail')
        if not body:
            continue
        plain_body = _ASS_NEWLINE_RE.sub('\n', body).replace('\\h', ' ')
        if plain_body.strip():
            slots.append((token_idx, lead, trail, plain_body))
    return tokens, slots


class _BatchMismatchError(ValueError):
    """Raised when LibreTranslate returns a mismatched translatedText batch."""


def normalize_libretranslate_base_url(base_url):
    """Normalize a LibreTranslate base URL, trimming trailing slashes and endpoint suffixes."""
    cleaned = str(base_url or '').strip().rstrip('/')
    if not cleaned:
        return ''
    for suffix in ('/translate', '/languages'):
        if cleaned.lower().endswith(suffix):
            cleaned = cleaned[:-len(suffix)].rstrip('/')
            break
    return cleaned


def _scrub_secret(value, api_key):
    """Ensure LibreTranslate API keys never appear in logs or exception messages."""
    text = str(value or '')
    if api_key:
        text = text.replace(api_key, '***')
    return text


def _extract_error_detail(response, api_key=''):
    """Extract a concise, secret-safe error message from a LibreTranslate HTTP response."""
    detail = ''
    try:
        payload = response.json()
        if isinstance(payload, dict):
            detail = str(payload.get('error') or payload.get('message') or '')
    except Exception:
        detail = ''

    if not detail:
        detail = str(getattr(response, 'text', '') or '').strip()[:300]

    return _scrub_secret(detail or f'HTTP {response.status_code}', api_key)


def _parse_retry_after(response, attempt):
    """Determine wait duration in seconds for HTTP 429 responses."""
    headers = getattr(response, 'headers', None) or {}
    raw_retry_after = None
    for header_key, header_val in headers.items():
        if str(header_key).lower() == 'retry-after':
            raw_retry_after = header_val
            break

    if raw_retry_after is not None:
        try:
            parsed = float(str(raw_retry_after).strip())
            clamped = max(1.0, min(60.0, parsed))
            return int(clamped) if clamped.is_integer() else clamped
        except (TypeError, ValueError):
            pass

    return 2 ** attempt


def _candidate_codes(lang_code):
    code = str(lang_code or '').strip().lower()
    if not code:
        return ()
    aliases = _LANG_CANDIDATES.get(code, (code,))
    seen = []
    for item in (code, *aliases):
        if item not in seen:
            seen.append(item)
    return tuple(seen)


def _default_normalized_code(lang_code):
    code = str(lang_code or '').strip().lower()
    if not code:
        return ''
    return _DEFAULT_CODE_MAP.get(code, code)


class LibreTranslateTranslatorService:
    """Direct LibreTranslate subtitle translation service with native batching and preflight."""

    def __init__(self, source_srt_file, dest_srt_file, lang_obj, to_lang, from_lang, media_type,
                 video_path, orig_to_lang, forced, hi, sonarr_series_id, sonarr_episode_id,
                 radarr_id, **kwargs):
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
        self.job_id = None

    @staticmethod
    def _load_config():
        raw_url = str(settings.translator.get('libretranslate_url', '') or '').strip()
        api_key = str(settings.translator.get('libretranslate_api_key', '') or '').strip()

        base_url = normalize_libretranslate_base_url(raw_url)
        if not base_url or not base_url.lower().startswith(('http://', 'https://')):
            raise RuntimeError('LibreTranslate translator requires a valid libretranslate_url.')

        try:
            raw_batch_size = int(settings.translator.get('libretranslate_batch_size', DEFAULT_LIBRETRANSLATE_BATCH_SIZE))
        except (TypeError, ValueError):
            raw_batch_size = DEFAULT_LIBRETRANSLATE_BATCH_SIZE

        return base_url, api_key, max(1, raw_batch_size)

    @staticmethod
    def _resolve_language_codes(raw_from, raw_to):
        raw_source = str(raw_from or '').strip().lower()
        source_code = 'auto' if (not raw_source or raw_source == 'auto') else raw_source

        target_code = str(raw_to or '').strip().lower()
        return source_code, target_code

    def _preflight_languages(self, base_url, api_key, raw_source, raw_target):
        """Check GET /languages without retries to fail fast on unsupported pairs."""
        fallback_source = 'auto' if raw_source == 'auto' else _default_normalized_code(raw_source)
        fallback_target = _default_normalized_code(raw_target)
        languages_url = f'{base_url}/languages'

        try:
            response = requests.get(languages_url, timeout=DEFAULT_LANGUAGES_TIMEOUT_SECONDS)
        except requests.exceptions.RequestException as exc:
            logger.debug(
                'BAZARR LibreTranslate /languages preflight unavailable (%s); deferring check to /translate.',
                _scrub_secret(exc, api_key),
            )
            return fallback_source, fallback_target

        status_code = getattr(response, 'status_code', 0)
        if status_code in (401, 403):
            detail = _extract_error_detail(response, api_key=api_key)
            raise RuntimeError(f'LibreTranslate API authentication error ({status_code}): {detail}')

        if status_code != 200:
            logger.debug(
                'BAZARR LibreTranslate /languages returned HTTP %s; deferring check to /translate.',
                status_code,
            )
            return fallback_source, fallback_target

        try:
            payload = response.json()
        except Exception:
            return fallback_source, fallback_target

        if not isinstance(payload, list) or not payload:
            return fallback_source, fallback_target

        lang_map = {}
        all_targets_map = {}
        for entry in payload:
            if not isinstance(entry, dict) or not entry.get('code'):
                continue
            exact_code = str(entry['code']).strip()
            raw_targets = entry.get('targets')
            targets = [str(item).strip() for item in raw_targets if item] if isinstance(raw_targets, list) else []
            lang_map[exact_code.lower()] = (exact_code, targets)
            for item in targets:
                all_targets_map.setdefault(item.lower(), item)

        if not lang_map:
            return fallback_source, fallback_target

        target_pool = all_targets_map or {k: v[0] for k, v in lang_map.items()}
        resolved_target = None
        for candidate in _candidate_codes(raw_target):
            if candidate in target_pool:
                resolved_target = target_pool[candidate]
                break

        if not resolved_target:
            raise RuntimeError(f"LibreTranslate does not support target language '{raw_target}'.")

        if raw_source == 'auto':
            return 'auto', resolved_target

        source_entry = None
        for candidate in _candidate_codes(raw_source):
            if candidate in lang_map:
                source_entry = lang_map[candidate]
                break

        if source_entry is None:
            raise RuntimeError(f"LibreTranslate does not support source language '{raw_source}'.")

        source_exact, source_targets = source_entry
        if source_targets:
            source_targets_map = {item.lower(): item for item in source_targets}
            pair_target = None
            for candidate in _candidate_codes(raw_target):
                if candidate in source_targets_map:
                    pair_target = source_targets_map[candidate]
                    break
            if not pair_target:
                raise RuntimeError(
                    f"LibreTranslate does not support language pair '{raw_source}->{raw_target}'."
                )
            return source_exact, pair_target

        return source_exact, resolved_target

    def _request_translate_batch(self, translate_url, api_key, source_code, target_code, texts):
        payload = {
            'q': list(texts),
            'source': source_code,
            'target': target_code,
            'format': 'text',
        }
        if api_key:
            payload['api_key'] = api_key

        headers = {'Content-Type': 'application/json'}
        last_error = None

        for attempt in range(MAX_LIBRETRANSLATE_RETRIES + 1):
            try:
                response = requests.post(
                    translate_url,
                    json=payload,
                    headers=headers,
                    timeout=DEFAULT_LIBRETRANSLATE_TIMEOUT_SECONDS,
                )
            except requests.exceptions.RequestException as exc:
                last_error = _scrub_secret(exc, api_key)
                if attempt < MAX_LIBRETRANSLATE_RETRIES:
                    delay = 2 ** attempt
                    logger.warning(
                        'BAZARR LibreTranslate request error (attempt %d/%d): %s; retrying in %ss',
                        attempt + 1,
                        MAX_LIBRETRANSLATE_RETRIES + 1,
                        last_error,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                raise RuntimeError(f'LibreTranslate API request failed: {last_error}') from None

            status_code = getattr(response, 'status_code', 0)
            if status_code == 200:
                try:
                    data = response.json()
                except Exception:
                    raise _BatchMismatchError('LibreTranslate API returned invalid JSON payload.') from None

                if not isinstance(data, dict) or 'translatedText' not in data:
                    raise _BatchMismatchError('LibreTranslate API response is missing "translatedText".')

                translated = data['translatedText']
                if isinstance(translated, str):
                    if len(texts) == 1:
                        return [translated]
                    raise _BatchMismatchError(
                        f'LibreTranslate returned scalar text for a batch of {len(texts)} lines.'
                    )

                if isinstance(translated, list):
                    if len(translated) != len(texts):
                        raise _BatchMismatchError(
                            f'LibreTranslate batch length mismatch: expected {len(texts)}, got {len(translated)}.'
                        )
                    return ['' if item is None else str(item) for item in translated]

                raise _BatchMismatchError('LibreTranslate returned unsupported "translatedText" type.')

            detail = _extract_error_detail(response, api_key=api_key)
            if status_code == 429:
                last_error = f'HTTP 429: {detail}'
                if attempt < MAX_LIBRETRANSLATE_RETRIES:
                    delay = _parse_retry_after(response, attempt)
                    logger.warning(
                        'BAZARR LibreTranslate rate limit (attempt %d/%d); retrying in %ss',
                        attempt + 1,
                        MAX_LIBRETRANSLATE_RETRIES + 1,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                raise RuntimeError(f'LibreTranslate API rate limit exceeded: {detail}')

            if status_code >= 500:
                last_error = f'HTTP {status_code}: {detail}'
                if attempt < MAX_LIBRETRANSLATE_RETRIES:
                    delay = 2 ** attempt
                    logger.warning(
                        'BAZARR LibreTranslate server error HTTP %s (attempt %d/%d); retrying in %ss',
                        status_code,
                        attempt + 1,
                        MAX_LIBRETRANSLATE_RETRIES + 1,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                raise RuntimeError(f'LibreTranslate API server error ({status_code}): {detail}')

            # Fail fast on non-retryable 4xx responses (400 unsupported language, 401/403 auth, 404, etc.).
            raise RuntimeError(f'LibreTranslate API error ({status_code}): {detail}')

        raise RuntimeError(f'LibreTranslate API request failed: {last_error}')

    def _translate_batch(self, translate_url, api_key, source_code, target_code, batch_items):
        texts = [item['text'] for item in batch_items]
        try:
            translated_texts = self._request_translate_batch(
                translate_url=translate_url,
                api_key=api_key,
                source_code=source_code,
                target_code=target_code,
                texts=texts,
            )
            return {
                item['index']: translated_text
                for item, translated_text in zip(batch_items, translated_texts)
            }
        except _BatchMismatchError as exc:
            if len(batch_items) > 1:
                mid = len(batch_items) // 2
                logger.warning(
                    'BAZARR LibreTranslate batch mismatch for %d lines (%s); bisecting into %d + %d',
                    len(batch_items),
                    exc,
                    mid,
                    len(batch_items) - mid,
                )
                merged = self._translate_batch(
                    translate_url, api_key, source_code, target_code, batch_items[:mid]
                )
                merged.update(
                    self._translate_batch(
                        translate_url, api_key, source_code, target_code, batch_items[mid:]
                    )
                )
                return merged
            raise RuntimeError(f'LibreTranslate batch translation returned invalid payload: {exc}') from None

    def translate(self, job_id):
        self.job_id = job_id
        base_url, api_key, batch_size = self._load_config()

        raw_target = self.orig_to_lang or alpha2_from_alpha3(self.to_lang)
        raw_source, resolved_raw_target = self._resolve_language_codes(self.from_lang, raw_target)
        if not resolved_raw_target:
            raise RuntimeError('LibreTranslate translator requires a target language.')

        source_code, target_code = self._preflight_languages(
            base_url=base_url,
            api_key=api_key,
            raw_source=raw_source,
            raw_target=resolved_raw_target,
        )
        translate_url = f'{base_url}/translate'

        subs = pysubs2.load(self.source_srt_file, encoding='utf-8')
        event_tokens_map = {}
        slots_metadata = {}
        translatable_items = []
        for event_idx, event in enumerate(subs):
            if event.is_comment or event.is_drawing or not (event.plaintext or '').strip():
                continue
            tokens, slots = _extract_event_segments(event.text)
            if not slots:
                continue
            event_tokens_map[event_idx] = tokens
            for token_idx, lead, trail, plain_body in slots:
                slot_idx = len(translatable_items)
                slots_metadata[slot_idx] = (event_idx, token_idx, lead, trail)
                translatable_items.append({'index': slot_idx, 'text': plain_body})
        total = len(translatable_items)

        logger.info(
            'BAZARR sending subtitle file %s to LibreTranslate %s (%s->%s, lines=%d)',
            self.source_srt_file,
            base_url,
            source_code,
            target_code,
            total,
        )

        jobs_queue.update_job_progress(
            job_id=job_id,
            progress_value=0,
            progress_max=max(1, total),
            progress_message=self.source_srt_file,
        )

        translated_map = {}
        try:
            for offset in range(0, total, batch_size):
                jobs_queue.raise_if_cancel_requested(job_id)
                chunk = translatable_items[offset:offset + batch_size]
                chunk_result = self._translate_batch(
                    translate_url=translate_url,
                    api_key=api_key,
                    source_code=source_code,
                    target_code=target_code,
                    batch_items=chunk,
                )
                translated_map.update(chunk_result)
                jobs_queue.update_job_progress(
                    job_id=job_id,
                    progress_value=min(offset + len(chunk), total),
                    progress_max=max(1, total),
                    progress_message=self.source_srt_file,
                )

            for slot_idx, translated_text in translated_map.items():
                event_idx, token_idx, lead, trail = slots_metadata[slot_idx]
                event_tokens_map[event_idx][token_idx] = f'{lead}{_plain_to_ass_text(translated_text)}{trail}'

            for event_idx, tokens in event_tokens_map.items():
                subs[event_idx].text = ''.join(tokens)

            subs.save(self.dest_srt_file, encoding='utf-8')
            if settings.translator.get('translator_info', False):
                add_translator_info(self.dest_srt_file, '# Subtitles translated with LibreTranslate # ')
        except JobCanceled:
            logger.info('BAZARR canceled LibreTranslate translation for %s', self.source_srt_file)
            jobs_queue.update_job_progress(job_id=job_id, progress_message='LibreTranslate translation canceled')
            raise
        except Exception as exc:
            safe_error = _scrub_secret(exc, api_key)
            logger.error('BAZARR encountered an error translating with LibreTranslate: %s', safe_error)
            jobs_queue.update_job_progress(
                job_id=job_id,
                progress_value=max(1, total),
                progress_max=max(1, total),
                progress_message=f'LibreTranslate translation failed: {safe_error}',
            )
            raise RuntimeError(safe_error) from None

        target_label = language_from_alpha3(self.to_lang) or target_code
        message = (
            f'{format_source_language_name(self.from_lang)} subtitles translated to '
            f'{target_label} using LibreTranslate.'
        )
        result = create_process_result(
            message,
            self.video_path,
            self.orig_to_lang,
            self.forced,
            self.hi,
            self.dest_srt_file,
            self.media_type,
            provider='libretranslate',
        )

        if self.media_type == 'episode':
            history_log(
                action=6,
                sonarr_series_id=self.sonarr_series_id,
                sonarr_episode_id=self.sonarr_episode_id,
                result=result,
            )
        else:
            history_log_movie(action=6, radarr_id=self.radarr_id, result=result)

        jobs_queue.update_job_progress(
            job_id=job_id,
            progress_value=max(1, total),
            progress_max=max(1, total),
            progress_message=self.source_srt_file,
        )
        return self.dest_srt_file
