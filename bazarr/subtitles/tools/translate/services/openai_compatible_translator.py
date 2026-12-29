# coding=utf-8

import json
import logging
import os
import re
import socket
import threading
from collections import Counter
from ipaddress import ip_address, ip_network
from urllib.parse import urljoin, urlsplit, urlunsplit

import pysubs2
import requests
from json_repair import loads as repair_loads
from retry.api import retry

from app.config import settings
from app.jobs_queue import jobs_queue, JobCanceled
from languages.get_languages import language_from_alpha2, language_from_alpha3
from radarr.history import history_log_movie
from sonarr.history import history_log
from sportarr.history import history_log_sports
from ..core.translator_utils import add_translator_info, create_process_result, save_translated_subtitles

logger = logging.getLogger(__name__)

def _matches_named_field(field, replacement, rejected_param, rejected_message):
    return rejected_param == field or field in rejected_message


def _matches_unsupported_field(field, replacement, rejected_param, rejected_message):
    # Only drop the field when the endpoint says it is unsupported, not when an
    # error about another field merely echoes the request payload.
    return rejected_param == field or bool(re.search(
        rf'unsupported[^.,;\n]{{0,60}}{re.escape(field)}|'
        rf'{re.escape(field)}[^.,;\n]{{0,60}}(unsupported|not supported)',
        rejected_message, re.IGNORECASE))


def _matches_renamed_field(field, replacement, rejected_param, rejected_message):
    # Only rename when the endpoint names the replacement, so third-party
    # endpoints that only know the original field keep the current behavior.
    return replacement in rejected_message and _matches_named_field(
        field, replacement, rejected_param, rejected_message)


# Request fields some endpoints reject, what to do when the endpoint names one in a
# 400/422 response, and how to recognize that rejection: remove the field, or rename
# it to the replacement the endpoint asks for. Adding a rejected field means adding
# one entry here. chat_template_kwargs is a vLLM/Ollama extension that
# schema-validating endpoints (Groq, Mistral, OpenAI) reject; newer OpenAI models
# reject max_tokens in favour of max_completion_tokens and only accept the default
# temperature.
_REJECTED_FIELD_RULES = (
    ('chat_template_kwargs', 'remove', None, _matches_named_field),
    ('temperature', 'remove', None, _matches_unsupported_field),
    ('max_tokens', 'rename', 'max_completion_tokens', _matches_renamed_field),
)
_MAX_FIELD_REJECTION_ATTEMPTS = 4

# Adjustments learned from rejected fields, shared by every translation job and the
# connection test so each endpoint/model pair is only probed once per process. The key
# is the normalized chat completions URL plus the model; the API key is deliberately
# not part of it. An entry is only written after an adjusted request succeeds, so a
# failed or unrelated 400 cannot poison later requests. Changing the base URL or the
# model selects a different entry, and restarting Bazarr clears everything.
_endpoint_capabilities_cache: dict[tuple[str, str], dict[str, bool]] = {}
_endpoint_capabilities_lock = threading.Lock()

# Blocked even where ipaddress classifies them as private: "this network", link-local (cloud metadata
# on IPv4 and IPv6), and the AWS IPv6 metadata range.
_BLOCKED_NETWORKS = tuple(ip_network(network) for network in (
    '0.0.0.0/8', '169.254.0.0/16', 'fe80::/10', 'fd00:ec2::/32'))


def _escape_interior_quotes(text: str) -> str:
    """Escape double quotes that appear inside a JSON string value without closing it.

    Translator models sometimes write an unescaped quote inside a string value, such as the Hebrew
    abbreviation ``ד"ר``. A quote closes the string only when the next non-whitespace character is
    ``,``, ``}``, ``]``, or ``:``, or when the text ends. Any other quote seen inside a string is
    escaped. Valid JSON is returned unchanged, because every interior quote in valid JSON is already
    escaped. Existing backslash escapes are copied as a unit and left for ``json_repair`` to handle.

    Known limitation: an interior quote directly followed by ``,`` or ``:`` still closes the string.

    TEMPORARY WORKAROUND: delete this function, its call in ``_request_translation``, and the
    ``test_unescaped_quote_in_value_is_repaired`` and ``test_escape_interior_quotes_leaves_valid_json_unchanged``
    tests in ``tests/bazarr/test_openai_compatible_translator.py`` once ``json_repair`` parses unescaped
    interior quotes without corrupting the value.

    :param text: Raw JSON array text extracted from the translator response.
    :return: The text with interior quotes escaped.
    """
    out: list[str] = []
    in_string = False
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if not in_string:
            if char == '"':
                in_string = True
            out.append(char)
        elif char == '\\':
            out.append(text[index:index + 2])
            index += 2
            continue
        elif char == '"':
            next_index = index + 1
            while next_index < length and text[next_index] in ' \t\r\n':
                next_index += 1
            if next_index >= length or text[next_index] in ',}]:':
                in_string = False
                out.append(char)
            else:
                out.append('\\"')
        else:
            out.append(char)
        index += 1
    return ''.join(out)


class InvalidTranslationResponseError(RuntimeError):
    pass


class _TransientHTTPError(requests.exceptions.HTTPError):
    # 429/5xx responses worth retrying; deterministic 4xx keep raising HTTPError.
    pass


class ChatCompletionFormatError(RuntimeError):
    # Not a subclass of InvalidTranslationResponseError: a malformed envelope is not fixed by splitting the batch.
    pass


class CueIdentityMismatchError(InvalidTranslationResponseError):
    def __init__(self, expected_ids, actual_ids, duplicate_ids):
        missing = sorted(expected_ids - actual_ids)
        unexpected = sorted(actual_ids - expected_ids)
        details = []
        if missing:
            details.append(f'missing IDs {missing}')
        if unexpected:
            details.append(f'unexpected IDs {unexpected}')
        if duplicate_ids:
            details.append(f'duplicate IDs {sorted(duplicate_ids)}')
        super().__init__('Translator returned an invalid cue mapping: ' + ', '.join(details))


def _chat_completions_url(base_url):
    parsed_url = urlsplit(base_url.strip())
    path = parsed_url.path.rstrip('/')
    if path.endswith('/chat/completions'):
        endpoint_path = path
    elif not path:
        endpoint_path = '/v1/chat/completions'
    else:
        endpoint_path = f'{path}/chat/completions'
    return urlunsplit(parsed_url._replace(path=endpoint_path))


def _is_allowed_address(address: str) -> bool:
    """Return whether a resolved IP address may be used as a translator endpoint.

    Loopback and private addresses are allowed because self-hosted models usually run on the LAN.
    Link-local, multicast, unspecified, and carrier-grade NAT addresses are not.

    :param address: IP address string as returned by ``socket.getaddrinfo``.
    :return: ``True`` if the address is allowed.
    """
    ip = ip_address(address)
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_multicast or any(ip in network for network in _BLOCKED_NETWORKS):
        return False
    return ip.is_loopback or ip.is_private or ip.is_global


def _validate_endpoint_url(url: str) -> None:
    """Ensure an endpoint URL uses http(s) and that every address its host resolves to is allowed.

    Hostnames and IP literals are both accepted; ``socket.getaddrinfo`` resolves either one.

    :param url: Absolute URL to validate.
    :raises ValueError: If the URL is unsupported or resolves to a disallowed address.
    """
    parsed_url = urlsplit(url)
    if parsed_url.scheme not in ('http', 'https'):
        raise ValueError('API base URL must start with http:// or https://')
    if not parsed_url.hostname:
        raise ValueError('API base URL must include a host')
    if parsed_url.username is not None or parsed_url.password is not None:
        raise ValueError('API base URL must not include credentials')

    port = parsed_url.port or (443 if parsed_url.scheme == 'https' else 80)
    try:
        addresses = socket.getaddrinfo(parsed_url.hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise ValueError('Could not resolve the API host') from None
    for *_, sockaddr in addresses:
        if not _is_allowed_address(sockaddr[0]):
            raise ValueError('API host resolves to a disallowed address')


def _validate_redirect(response: requests.Response, **kwargs: object) -> requests.Response:
    """Validate the target of a redirect before requests follows it.

    :param response: Response delivered for each hop of the request.
    :return: The unchanged response.
    """
    if response.is_redirect:
        _validate_endpoint_url(urljoin(response.url, response.headers['Location']))
    return response


def _rejected_field(response):
    """Return ``(param, message)`` describing a rejected request field, for retry decisions.

    Prefers the structured ``error.param``/``error.message`` of an OpenAI-style error body so a
    proxy echoing the request cannot trigger an adjustment for a field nobody rejected. Falls
    back to a bounded slice of the raw body for endpoints that return plain text errors.
    """
    try:
        error = response.json().get('error')
    except (ValueError, AttributeError):
        error = None
    if isinstance(error, dict):
        param = error.get('param')
        message = error.get('message')
        return (param if isinstance(param, str) else '',
                message if isinstance(message, str) else '')
    return '', response.text[:4000]


def _field_rejection_matches(rule, rejected_param, rejected_message):
    field, _action, replacement, matcher = rule
    if rejected_param and rejected_param != field:
        # The endpoint named a different field; mentions of this one in the message
        # are an echo, not a rejection.
        return False
    return matcher(field, replacement, rejected_param, rejected_message)


def _cached_capabilities(url, model):
    with _endpoint_capabilities_lock:
        return dict(_endpoint_capabilities_cache.get((url, model), {}))


def _remember_capabilities(url, model, learned):
    if not learned:
        return
    with _endpoint_capabilities_lock:
        _endpoint_capabilities_cache.setdefault((url, model), {}).update(learned)


def _request_translation(cues, base_url, model, api_key, timeout, from_lang, to_lang, retry_instruction=None):
    base_url = base_url.strip()
    model = model.strip()
    if not base_url or not model:
        raise ValueError('OpenAI-compatible translator requires a base URL and model')
    url = _chat_completions_url(base_url)
    _validate_endpoint_url(url)

    target = language_from_alpha3(to_lang)
    if not target:
        raise ValueError(f'Unknown target language code: {to_lang}')
    cue_count = len(cues)
    cue_label = 'cue' if cue_count == 1 else 'cues'
    expected_ids = set(range(1, cue_count + 1))
    system_prompt = (
        f'Translate each subtitle cue from {language_from_alpha2(from_lang)} to {target} independently. '
        f'The input contains exactly {cue_count} {cue_label}, each with a numeric ID. Return only a JSON array '
        'of objects with exactly these fields: "id" (the unchanged input ID) and "text" (the translation). '
        'Return every input ID exactly once; do not combine, split, omit, duplicate, or reorder cues. '
        'Preserve meaning, names, line breaks and ASS formatting tags within each cue. Return no commentary.'
    )
    if retry_instruction:
        system_prompt += f' {retry_instruction}'
    cue_payload = [{'id': index, 'text': cue} for index, cue in enumerate(cues, start=1)]
    capabilities = _cached_capabilities(url, model)
    payload = {
        'model': model,
        'messages': [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': json.dumps(cue_payload, ensure_ascii=False)},
        ],
    }
    if capabilities.get('temperature', True):
        payload['temperature'] = 0.1
    token_limit = max(512, len(cues) * 128)
    if capabilities.get('max_completion_tokens'):
        payload['max_completion_tokens'] = token_limit
    else:
        payload['max_tokens'] = token_limit
    if capabilities.get('chat_template_kwargs', True):
        payload['chat_template_kwargs'] = {'enable_thinking': False}
    headers = {'Content-Type': 'application/json'}
    token = (api_key or '').strip()
    if token:
        headers['Authorization'] = f'Bearer {token}'
    learned = {}
    for _attempt in range(_MAX_FIELD_REJECTION_ATTEMPTS):
        response = requests.post(url, json=payload, headers=headers, timeout=int(timeout),
                                 hooks={'response': [_validate_redirect]})
        if response.status_code not in [400, 422] or _attempt == _MAX_FIELD_REJECTION_ATTEMPTS - 1:
            break
        # Adjust exactly the fields the endpoint named, then send the request again.
        # Adjustments live in ``learned`` until a response succeeds; only then are
        # they written to the shared cache. Every pass removes or renames at least
        # one field and the attempts are capped, so this cannot retry indefinitely,
        # and endpoints that accept the original payload never see a second request.
        rejected_param, rejected_message = _rejected_field(response)
        changed = False
        for rule in _REJECTED_FIELD_RULES:
            field, action, replacement, _matcher = rule
            if field not in payload or not _field_rejection_matches(
                    rule, rejected_param, rejected_message):
                continue
            if action == 'rename':
                logger.debug('Translator endpoint rejected %s; retrying with %s', field, replacement)
                payload[replacement] = payload.pop(field)
                learned[replacement] = True
            else:
                logger.debug('Translator endpoint rejected %s; retrying without it', field)
                del payload[field]
                learned[field] = False
            changed = True
        if not changed:
            break
    try:
        response.raise_for_status()
    except requests.exceptions.HTTPError as error:
        if response.status_code == 429 or response.status_code >= 500:
            raise _TransientHTTPError(str(error), response=response) from error
        raise
    try:
        choice = response.json()['choices'][0]
        finish_reason = choice.get('finish_reason')
        content = choice['message']['content']
    except (KeyError, IndexError, TypeError, AttributeError, ValueError) as error:
        raise ChatCompletionFormatError('Translator response is not a Chat Completions choice') from error
    if finish_reason != 'stop' or not isinstance(content, str) or not content:
        raise InvalidTranslationResponseError('Translator returned an incomplete response')
    match = re.search(r'\[[\s\S]*\]', content)
    if not match:
        raise InvalidTranslationResponseError('Translator response did not contain a JSON array')
    # Models routinely echo subtitle line-break markers (`\N` in SRT/ASS cues) and unescaped quotes
    # (for example `ד"ר`) inside their JSON strings. _escape_interior_quotes (temporary, see its
    # docstring) escapes the quotes first; json_repair then parses valid JSON unchanged and only
    # repairs what is malformed.
    try:
        translated = repair_loads(_escape_interior_quotes(match.group()))
    except Exception as error:
        raise InvalidTranslationResponseError('Translator response contained invalid JSON') from error
    if not isinstance(translated, list):
        raise InvalidTranslationResponseError('Translator response must be a JSON array')

    translations_by_id = {}
    duplicate_ids = []
    for item in translated:
        if not isinstance(item, dict) or type(item.get('id')) is not int or not isinstance(item.get('text'), str):
            raise InvalidTranslationResponseError('Each translated cue must contain an integer id and string text')
        cue_id = item['id']
        if cue_id in translations_by_id:
            duplicate_ids.append(cue_id)
        else:
            translations_by_id[cue_id] = item['text']

    actual_ids = set(translations_by_id)
    if actual_ids != expected_ids or duplicate_ids:
        raise CueIdentityMismatchError(expected_ids, actual_ids, duplicate_ids)
    for index, source in enumerate(cues, start=1):
        text = translations_by_id[index]
        tags = r'\{\\[^{}]*\}'
        def split_codes(block):
            start, depth = None, 0
            for position, char in enumerate(block):
                if char == '\\' and depth == 0:
                    if start is not None:
                        yield block[start:position]
                    start = position
                elif char == '(':
                    depth += 1
                elif char == ')':
                    depth = max(0, depth - 1)
            if start is not None:
                yield block[start:]

        source_tags = [code for block in re.findall(tags, source) for code in split_codes(block[1:-1])]
        translated_tags = [code for block in re.findall(tags, text) for code in split_codes(block[1:-1])]
        # Repeated per-line tags are valid, but the last toggle must match the source.
        def toggles(codes):
            return {code[1]: code[2] for code in codes if re.fullmatch(r'\\[ibus][01]', code)}

        def styled_text(cue):
            active, present = set(), set()
            for part in re.findall(tags + r'|\\[\s\S]?|[^\\{]+|[\s\S]', cue):
                if re.fullmatch(tags, part):
                    for code in split_codes(part[1:-1]):
                        if code.startswith('\\r'):
                            active.clear()
                        elif re.fullmatch(r'\\[ibus][01]', code):
                            if code[2] == '1':
                                active.add(code[1])
                            else:
                                active.discard(code[1])
                elif part not in ('\\N', '\\n', '\\h') and any(ch.isprintable() and not ch.isspace() for ch in part):
                    present.update(active)
            return present

        if (set(source_tags) != set(translated_tags) or toggles(source_tags) != toggles(translated_tags)
                or not styled_text(source) <= styled_text(text)):
            raise InvalidTranslationResponseError(f'Cue {index} changed ASS formatting tags')
        source_text = re.sub(tags, '', source)
        translated_text = re.sub(tags, '', text)
        # Consume escaped slashes as a pair, for line breaks and stray backslashes alike.
        source_pairs = re.findall(r'\\[\s\S]?', source_text)
        translated_pairs = re.findall(r'\\[\s\S]?', translated_text)
        if (any(part in ('\\N', '\\n') for part in source_pairs)
                and not any(part in ('\\N', '\\n') for part in translated_pairs) and '\n' not in translated_text):
            raise InvalidTranslationResponseError(f'Cue {index} changed subtitle line breaks')
        source_slashes = Counter(part for part in source_pairs if part not in ('\\N', '\\n', '\\h'))
        translated_slashes = Counter(part for part in translated_pairs if part not in ('\\N', '\\n', '\\h'))
        if translated_slashes - source_slashes:
            raise InvalidTranslationResponseError(f'Cue {index} contains a stray backslash')
    # The endpoint accepted the adjusted fields and the response passed every
    # validation above, so the adjustments are safe to remember. Writing only
    # here keeps an HTTP 200 error body or a malformed completion from a proxy
    # from poisoning the cache.
    _remember_capabilities(url, model, learned)
    return [translations_by_id[index] for index in range(1, cue_count + 1)]


def test_openai_compatible_connection(base_url, model, api_key='', timeout=30):
    """Send one small translation request to verify the configured endpoint and model."""
    if not base_url or not base_url.strip():
        raise ValueError('Enter an API base URL before testing the connection')
    if not model or not model.strip():
        raise ValueError('Enter a model name before testing the connection')

    try:
        result = _request_translation(
            cues=['Hello'],
            base_url=base_url,
            model=model,
            api_key=api_key,
            timeout=timeout,
            from_lang='en',
            to_lang='fra')
    except requests.exceptions.HTTPError as error:
        status_code = error.response.status_code if error.response is not None else None
        if status_code in (401, 403):
            raise RuntimeError('Authentication failed; check the API key') from None
        if status_code is not None:
            raise RuntimeError(f'The endpoint returned HTTP {status_code}') from None
        raise RuntimeError('The endpoint rejected the test request') from None
    except ChatCompletionFormatError:
        raise RuntimeError('The endpoint returned an invalid Chat Completions response') from None
    except InvalidTranslationResponseError as error:
        raise RuntimeError(f'The endpoint returned an unusable translation: {error}') from None
    except requests.exceptions.RequestException:
        raise RuntimeError('Could not reach the endpoint; check its URL and timeout') from None

    return result[0]


class OpenAICompatibleTranslatorService:
    """Translate subtitle cues through an OpenAI Chat Completions-compatible endpoint."""

    def __init__(self, source_srt_file, dest_srt_file, to_lang, media_type, sonarr_series_id,
                 sonarr_episode_id, radarr_id, forced, hi, video_path, from_lang, orig_to_lang,
                 sportarr_league_id=None, sports_event_id=None, **kwargs):
        self.source_srt_file = source_srt_file
        self.dest_srt_file = dest_srt_file
        self.to_lang = to_lang
        self.media_type = media_type
        self.sonarr_series_id = sonarr_series_id
        self.sonarr_episode_id = sonarr_episode_id
        self.radarr_id = radarr_id
        self.sportarr_league_id = sportarr_league_id
        self.sports_event_id = sports_event_id
        self.forced = forced
        self.hi = hi
        self.video_path = video_path
        self.from_lang = from_lang
        self.orig_to_lang = orig_to_lang

    @staticmethod
    def _setting(name, default):
        return getattr(settings.translator, name, default)

    @retry(exceptions=(requests.exceptions.ConnectionError, requests.exceptions.Timeout,
                       _TransientHTTPError),
           tries=3, delay=1, backoff=2, jitter=(0, 1))
    def _request_with_retry(self, cues: list[str], retry_instruction: str | None = None) -> list[str]:
        """Send one translation request, retrying only transient failures.

        Connection errors, timeouts, and 429/5xx responses are retried;
        deterministic 400/401/403/422 responses are not.

        :param cues: Subtitle texts to translate, in order.
        :param retry_instruction: Optional correction appended to the system prompt.
        :return: Translated texts in the same order as ``cues``.
        """
        return _request_translation(
            cues=cues,
            base_url=self._setting('openai_base_url', ''),
            model=self._setting('openai_model', ''),
            api_key=self._setting('openai_api_key', ''),
            timeout=self._setting('openai_timeout', 180),
            from_lang=self.from_lang,
            to_lang=self.to_lang,
            retry_instruction=retry_instruction,
        )

    def _translate_batch(self, cues: list[str]) -> list[str]:
        """Translate a batch, requesting a correction and then splitting it if the response is invalid.

        Network retries live in ``_request_with_retry`` so that recursive splits do not multiply them.

        :param cues: Subtitle texts to translate, in order.
        :return: Translated texts in the same order as ``cues``.
        """
        try:
            return self._request_with_retry(cues)
        except InvalidTranslationResponseError as error:
            retry_instruction = (
                f'Your previous response was invalid: {error}. Retry the entire input and return only a JSON array '
                'of objects with the original integer IDs and translated text, with every input ID represented '
                'exactly once.'
            )
        logger.warning(
            'Translator returned an invalid response for a batch of %d cues; requesting a correction',
            len(cues),
        )
        try:
            return self._request_with_retry(cues, retry_instruction=retry_instruction)
        except InvalidTranslationResponseError:
            if len(cues) <= 1:
                raise

        midpoint = len(cues) // 2
        logger.warning('Translator still returned an invalid response; retrying as smaller batches')
        return self._translate_batch(cues[:midpoint]) + self._translate_batch(cues[midpoint:])

    def translate(self, job_id=None):
        try:
            subs = pysubs2.load(self.source_srt_file, encoding='utf-8')
            cues = [line.text for line in subs]
            batch_size = max(1, int(self._setting('openai_batch_size', 12)))
            lines = [i for i, cue in enumerate(cues) if cue.strip()]
            jobs_queue.update_job_progress(job_id=job_id, progress_max=len(lines) or 1,
                                           progress_message=self.source_srt_file)
            for start in range(0, len(lines), batch_size):
                jobs_queue.raise_if_cancel_requested(job_id)
                indices = lines[start:start + batch_size]
                translated = self._translate_batch([cues[i] for i in indices])
                for index, text in zip(indices, translated):
                    subs[index].text = text
                jobs_queue.update_job_progress(job_id=job_id, progress_value=start + len(indices))
            os.makedirs(os.path.dirname(self.dest_srt_file) or '.', exist_ok=True)
            save_translated_subtitles(subs, cues, self.dest_srt_file)
            add_translator_info(self.dest_srt_file,
                                f'# Subtitles translated with '
                                f'{self._setting("openai_model", "OpenAI-compatible model")} # ')
            message = (f'{language_from_alpha2(self.from_lang)} subtitles translated to '
                       f'{language_from_alpha3(self.to_lang)} using OpenAI-compatible translator.')
            result = create_process_result(message, self.video_path, self.orig_to_lang, self.forced, self.hi,
                                           self.dest_srt_file, self.media_type)
            if self.media_type == 'episode':
                history_log(action=6, sonarr_series_id=self.sonarr_series_id,
                            sonarr_episode_id=self.sonarr_episode_id, result=result)
            elif self.media_type == 'sports':
                history_log_sports(action=6, sportarr_league_id=self.sportarr_league_id,
                                   sports_event_id=self.sports_event_id, result=result)
            else:
                history_log_movie(action=6, radarr_id=self.radarr_id, result=result)
            jobs_queue.update_job_progress(job_id=job_id, progress_value='max')
            return self.dest_srt_file
        except JobCanceled:
            logger.info(f'BAZARR canceled OpenAI-compatible translation for {self.source_srt_file}')
            jobs_queue.update_job_progress(job_id=job_id, progress_message='OpenAI-compatible translation canceled')
            raise
        except Exception as e:
            logger.error(f'BAZARR encountered an error during OpenAI-compatible translation for '
                         f'{self.source_srt_file}: {str(e)}')
            jobs_queue.update_job_progress(job_id=job_id,
                                           progress_message=f'OpenAI-compatible translation failed: {str(e)}')
            raise
