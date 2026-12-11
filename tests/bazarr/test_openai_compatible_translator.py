import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from bazarr.subtitles.tools.translate.services import openai_compatible_translator


def _service():
    return openai_compatible_translator.OpenAICompatibleTranslatorService(
        source_srt_file='in.srt', dest_srt_file='out.srt', to_lang='pol', media_type='episode',
        sonarr_series_id=1, sonarr_episode_id=2, radarr_id=None, forced=False, hi=False,
        video_path='video.mkv', from_lang='en', orig_to_lang='pl')


def _settings(mocker):
    mocker.patch.dict(
        openai_compatible_translator.settings.translator,
        {
            'openai_base_url': 'http://127.0.0.1/v1',
            'openai_model': 'local-model',
            'openai_api_key': '',
            'openai_timeout': 30,
        },
    )


def _response(mocker, content, finish_reason='stop'):
    response = mocker.Mock()
    response.json.return_value = {'choices': [{'finish_reason': finish_reason,
                                               'message': {'content': content}}]}
    return response


def test_openai_compatible_request_and_validation(mocker):
    _settings(mocker)
    post = mocker.patch.object(openai_compatible_translator.requests, 'post',
                               return_value=_response(mocker, '[{"id":1,"text":"Cześć"}]'))
    assert _service()._translate_batch(['Hello']) == ['Cześć']
    assert post.call_args.args[0] == 'http://127.0.0.1/v1/chat/completions'
    payload = post.call_args.kwargs['json']
    assert payload['model'] == 'local-model'
    assert payload['chat_template_kwargs'] == {'enable_thinking': False}
    assert 'exactly 1 cue' in payload['messages'][0]['content']
    assert payload['messages'][1]['content'] == '[{"id": 1, "text": "Hello"}]'


@pytest.mark.parametrize(('base_url', 'expected_url'), [
    ('http://127.0.0.1', 'http://127.0.0.1/v1/chat/completions'),
    ('http://127.0.0.1/v1/', 'http://127.0.0.1/v1/chat/completions'),
    ('http://127.0.0.1/v1/chat/completions', 'http://127.0.0.1/v1/chat/completions'),
])
def test_chat_completions_url_supports_bare_host_version_and_full_endpoint(mocker, base_url, expected_url):
    post = mocker.patch.object(openai_compatible_translator.requests, 'post',
                               return_value=_response(mocker, '[{"id":1,"text":"Bonjour"}]'))

    openai_compatible_translator._request_translation(
        cues=['Hello'], base_url=base_url, model='local-model', api_key='', timeout=30,
        from_lang='en', to_lang='fra')

    assert post.call_args.args[0] == expected_url


def test_rejects_truncated_response(mocker):
    _settings(mocker)
    mocker.patch.object(openai_compatible_translator.requests, 'post',
                        return_value=_response(mocker, '[{"id":1,"text":"Hej"}]', finish_reason='length'))
    with pytest.raises(RuntimeError, match='incomplete'):
        _service()._translate_batch(['Hello'])


def test_mismatched_batch_is_retried_as_smaller_batches(mocker):
    _settings(mocker)
    post = mocker.patch.object(
        openai_compatible_translator.requests,
        'post',
        side_effect=[
            _response(mocker, '[{"id":1,"text":"Merged translation"}]'),
            _response(mocker, '[{"id":1,"text":"Still merged"}]'),
            _response(mocker, '[{"id":1,"text":"Premier"}]'),
            _response(mocker, '[{"id":1,"text":"Deuxième"}]'),
        ],
    )

    result = _service()._translate_batch(['First cue', 'Second cue'])

    assert result == ['Premier', 'Deuxième']
    assert post.call_count == 4
    assert 'exactly these fields' in post.call_args_list[0].kwargs['json']['messages'][0]['content']
    correction_prompt = post.call_args_list[1].kwargs['json']['messages'][0]['content']
    assert 'previous response was invalid' in correction_prompt
    assert 'missing IDs [2]' in correction_prompt


def test_translations_are_mapped_by_cue_id_not_response_order(mocker):
    _settings(mocker)
    mocker.patch.object(
        openai_compatible_translator.requests,
        'post',
        return_value=_response(mocker, '[{"id":2,"text":"Deuxième"},{"id":1,"text":"Premier"}]'),
    )

    assert _service()._translate_batch(['First cue', 'Second cue']) == ['Premier', 'Deuxième']


def test_count_mismatch_reprompts_same_batch_before_accepting_translation(mocker):
    _settings(mocker)
    post = mocker.patch.object(
        openai_compatible_translator.requests,
        'post',
        side_effect=[
            _response(mocker, '[{"id":1,"text":"Only one"}]'),
            _response(mocker, '[{"id":1,"text":"Premier"},{"id":2,"text":"Deuxième"}]'),
        ],
    )

    result = _service()._translate_batch(['First cue', 'Second cue'])

    assert result == ['Premier', 'Deuxième']
    assert post.call_count == 2
    correction_prompt = post.call_args_list[1].kwargs['json']['messages'][0]['content']
    assert 'previous response was invalid' in correction_prompt
    assert 'missing IDs [2]' in correction_prompt


def test_invalid_response_is_reprompted_before_failing(mocker):
    _settings(mocker)
    post = mocker.patch.object(
        openai_compatible_translator.requests,
        'post',
        side_effect=[
            _response(mocker, 'I will translate these cues now.'),
            _response(mocker, '[{"id":1,"text":"Bonjour"}]'),
        ],
    )

    assert _service()._translate_batch(['Hello']) == ['Bonjour']
    assert post.call_count == 2
    assert 'previous response was invalid' in post.call_args_list[1].kwargs['json']['messages'][0]['content']


def test_single_cue_count_mismatch_is_reported(mocker):
    _settings(mocker)
    post = mocker.patch.object(openai_compatible_translator.requests, 'post',
                               return_value=_response(mocker, '[]'))

    with pytest.raises(openai_compatible_translator.CueIdentityMismatchError, match=r'missing IDs \[1\]'):
        _service()._translate_batch(['Hello'])
    assert post.call_count == 2


def test_invalid_json_is_rejected(mocker):
    _settings(mocker)
    mocker.patch.object(openai_compatible_translator.requests, 'post',
                        return_value=_response(mocker, 'not json'))
    with pytest.raises(RuntimeError, match='JSON array'):
        _service()._translate_batch(['Hello'])


def test_connection_test_uses_supplied_settings(mocker):
    response = _response(mocker, '[{"id":1,"text":"Bonjour"}]')
    post = mocker.patch.object(openai_compatible_translator.requests, 'post', return_value=response)

    translation = openai_compatible_translator.test_openai_compatible_connection(
        base_url='http://127.0.0.1/v1', model='local-model', api_key='test-key', timeout=12)

    assert translation == 'Bonjour'
    assert post.call_args.args[0] == 'http://127.0.0.1/v1/chat/completions'
    assert post.call_args.kwargs['timeout'] == 12
    assert post.call_args.kwargs['headers']['Authorization'] == 'Bearer test-key'
    payload = post.call_args.kwargs['json']
    assert payload['model'] == 'local-model'
    assert payload['messages'][1]['content'] == '[{"id": 1, "text": "Hello"}]'


def test_malformed_chat_completion_envelope_is_not_split_or_reprompted(mocker):
    _settings(mocker)
    response = mocker.Mock()
    response.json.return_value = {'choices': [{'finish_reason': 'stop', 'message': None}]}
    post = mocker.patch.object(openai_compatible_translator.requests, 'post', return_value=response)

    with pytest.raises(openai_compatible_translator.ChatCompletionFormatError):
        _service()._translate_batch(['First cue', 'Second cue'])
    assert post.call_count == 1


def test_connection_test_reports_malformed_envelope(mocker):
    response = mocker.Mock()
    response.json.return_value = {'error': {'message': 'model not loaded'}}
    mocker.patch.object(openai_compatible_translator.requests, 'post', return_value=response)

    with pytest.raises(RuntimeError, match='invalid Chat Completions response'):
        openai_compatible_translator.test_openai_compatible_connection(
            base_url='http://127.0.0.1/v1', model='local-model', api_key='', timeout=12)


def test_connection_test_reports_unusable_translation(mocker):
    _settings(mocker)
    mocker.patch.object(openai_compatible_translator.requests, 'post',
                        return_value=_response(mocker, '[{"id":2,"text":"Bonjour"}]'))

    with pytest.raises(RuntimeError, match='unusable translation'):
        openai_compatible_translator.test_openai_compatible_connection(
            base_url='http://127.0.0.1/v1', model='local-model', api_key='', timeout=12)


def test_connection_test_reports_authentication_errors_without_echoing_key(mocker):
    response = mocker.Mock(status_code=401)
    error = openai_compatible_translator.requests.exceptions.HTTPError(response=response)
    mocker.patch.object(openai_compatible_translator.requests, 'post', side_effect=error)

    with pytest.raises(RuntimeError, match='Authentication failed') as raised:
        openai_compatible_translator.test_openai_compatible_connection(
            base_url='http://127.0.0.1/v1', model='local-model', api_key='secret', timeout=12)

    assert 'secret' not in str(raised.value)


@pytest.mark.parametrize('base_url', [
    'http://127.0.0.1:1234/v1',
    'http://192.168.1.10:8000/v1',
    'http://10.0.0.5/v1',
    'http://[::1]:8000/v1',
    'https://203.0.113.10/v1',
])
def test_endpoint_validation_allows_local_private_and_public_addresses(base_url):
    openai_compatible_translator._validate_endpoint_url(base_url)


@pytest.mark.parametrize('base_url', [
    'http://169.254.169.254/latest/meta-data/',
    'http://[fe80::1]/v1',
    'http://[::ffff:169.254.169.254]/v1',
    'http://[fd00:ec2::254]/v1',
    'http://0.0.0.0/v1',
    'http://224.0.0.1/v1',
    'http://[ff02::1]/v1',
    'http://100.100.100.200/v1',
    'file:///etc/passwd',
    'gopher://127.0.0.1/',
    'http://user:secret@127.0.0.1/v1',
    'http:///v1',
])
def test_endpoint_validation_rejects_unsafe_urls(base_url):
    with pytest.raises(ValueError):
        openai_compatible_translator._validate_endpoint_url(base_url)


def test_endpoint_validation_checks_every_resolved_address(mocker):
    mocker.patch.object(openai_compatible_translator.socket, 'getaddrinfo', return_value=[
        (2, 1, 6, '', ('127.0.0.1', 80)),
        (2, 1, 6, '', ('169.254.169.254', 80)),
    ])
    with pytest.raises(ValueError, match='disallowed address'):
        openai_compatible_translator._validate_endpoint_url('http://metadata.internal/v1')


def test_connection_test_rejects_disallowed_endpoint_before_sending(mocker):
    post = mocker.patch.object(openai_compatible_translator.requests, 'post')

    with pytest.raises(ValueError, match='disallowed address'):
        openai_compatible_translator.test_openai_compatible_connection(
            base_url='http://169.254.169.254/v1', model='local-model', api_key='', timeout=12)
    assert post.call_count == 0


@pytest.fixture
def serve_redirecting_endpoint():
    servers = []

    def serve(location):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                if self.path == '/v1/chat/completions':
                    self.send_response(307)
                    self.send_header('Location', location)
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                body = json.dumps({'choices': [{'finish_reason': 'stop',
                                                'message': {'content': '[{"id":1,"text":"Bonjour"}]'}}]}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f'http://127.0.0.1:{server.server_port}/v1'

    yield serve
    for server in servers:
        server.shutdown()
        server.server_close()


def test_redirect_to_allowed_address_is_followed(serve_redirecting_endpoint):
    base_url = serve_redirecting_endpoint('/other/chat/completions')

    assert openai_compatible_translator._request_translation(
        cues=['Hello'], base_url=base_url, model='local-model', api_key='', timeout=5,
        from_lang='en', to_lang='fra') == ['Bonjour']


def test_redirect_to_disallowed_address_is_refused(serve_redirecting_endpoint):
    base_url = serve_redirecting_endpoint('http://169.254.169.254/latest/meta-data/')

    with pytest.raises(ValueError, match='disallowed address'):
        openai_compatible_translator._request_translation(
            cues=['Hello'], base_url=base_url, model='local-model', api_key='', timeout=5,
            from_lang='en', to_lang='fra')


@pytest.fixture
def serve_strict_endpoint():
    """Serve a Chat Completions endpoint that rejects unknown body fields, like Groq does."""
    requests_seen = []
    servers = []

    def serve():
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests_seen.append(payload)
                if 'chat_template_kwargs' in payload:
                    status = 400
                    body = {'error': {'message': "property 'chat_template_kwargs' is unsupported",
                                      'type': 'invalid_request_error'}}
                else:
                    status = 200
                    body = {'choices': [{'finish_reason': 'stop',
                                         'message': {'content': '[{"id":1,"text":"Bonjour"}]'}}]}
                encoded = json.dumps(body).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f'http://127.0.0.1:{server.server_port}/v1'

    yield serve, requests_seen
    for server in servers:
        server.shutdown()
        server.server_close()


def test_strict_endpoint_is_retried_without_chat_template_kwargs(serve_strict_endpoint):
    serve, requests_seen = serve_strict_endpoint
    base_url = serve()

    assert openai_compatible_translator.test_openai_compatible_connection(
        base_url=base_url, model='strict-model', api_key='', timeout=5) == 'Bonjour'
    assert [('chat_template_kwargs' in payload) for payload in requests_seen] == [True, False]
    assert requests_seen[0]['messages'] == requests_seen[1]['messages']


def test_other_bad_requests_are_not_retried(mocker):
    response = mocker.Mock(status_code=400, text='{"error": {"message": "model not found"}}')
    response.raise_for_status.side_effect = openai_compatible_translator.requests.exceptions.HTTPError(
        response=response)
    post = mocker.patch.object(openai_compatible_translator.requests, 'post', return_value=response)

    with pytest.raises(RuntimeError, match='HTTP 400'):
        openai_compatible_translator.test_openai_compatible_connection(
            base_url='http://127.0.0.1/v1', model='missing-model', api_key='', timeout=5)
    assert post.call_count == 1


def test_rejected_chat_template_kwargs_is_not_resent_for_later_batches(serve_strict_endpoint, mocker):
    serve, requests_seen = serve_strict_endpoint
    base_url = serve()
    service = openai_compatible_translator.OpenAICompatibleTranslatorService(
        source_srt_file='', dest_srt_file='', to_lang='fra', media_type='episode', sonarr_series_id=None,
        sonarr_episode_id=None, radarr_id=None, forced=False, hi=False, video_path='', from_lang='en',
        orig_to_lang='en')
    settings_values = {'openai_base_url': base_url, 'openai_model': 'strict-model', 'openai_api_key': '',
                       'openai_timeout': 5}
    mocker.patch.object(openai_compatible_translator.OpenAICompatibleTranslatorService, '_setting',
                        staticmethod(lambda name, default: settings_values.get(name, default)))

    assert service._request_with_retry(['Hello']) == ['Bonjour']
    assert service._request_with_retry(['Hello']) == ['Bonjour']
    assert service._request_with_retry(['Hello']) == ['Bonjour']
    assert [('chat_template_kwargs' in payload) for payload in requests_seen] == [True, False, False, False]


def test_unescaped_subtitle_line_break_in_response_is_repaired(mocker):
    """A literal backslash-N subtitle line-break marker (SRT/ASS convention) echoed by
    the model inside its JSON strings is not a valid JSON escape; it must be repaired
    instead of rejecting an otherwise correct translation batch."""
    content = json.dumps([{'id': 1, 'text': 'line one\\Nline two'}]).replace('\\\\N', '\\N')
    with pytest.raises(json.JSONDecodeError):
        json.loads(content)

    _settings(mocker)
    mocker.patch.object(openai_compatible_translator.requests, 'post',
                        return_value=_response(mocker, content))

    assert _service()._translate_batch(['line one\\Nline two']) == ['line one\\Nline two']


@pytest.mark.parametrize('content, expected', [
    # Valid JSON escapes must survive untouched, including an escaped backslash before N.
    ('[{"id":1,"text":"a\\\\Nb"}]', 'a\\Nb'),
    ('[{"id":1,"text":"a\\nb"}]', 'a\nb'),
    ('[{"id":1,"text":"say \\"hi\\""}]', 'say "hi"'),
    ('[{"id":1,"text":"\\u00e9"}]', 'é'),
    # A lone backslash-N (invalid JSON escape) is repaired to a literal backslash-N.
    ('[{"id":1,"text":"a\\Nb"}]', 'a\\Nb'),
])
def test_json_escape_repair_keeps_valid_escapes(mocker, content, expected):
    """Valid JSON escapes are decoded as before; only lone backslashes are repaired."""
    _settings(mocker)
    mocker.patch.object(openai_compatible_translator.requests, 'post',
                        return_value=_response(mocker, content))

    assert _service()._translate_batch(['source']) == [expected]


@pytest.mark.parametrize('content, source, expected', [
    # Issue #3758: an unescaped quote in a Hebrew abbreviation, in a multi-line response with a fence.
    ('```json\n[\n  {\n    "id": 1,\n    "text": "(צוחק)\\\\N- ד"ר ברקר."\n  }\n]\n```',
     'source', '(צוחק)\\N- ד"ר ברקר.'),
    # Single-line form: the closing quote before the object brace must still close the string.
    ('[{"id": 1, "text": "(צוחק) - ד"ר ברקר."}]', 'source', '(צוחק) - ד"ר ברקר.'),
    # Several unescaped quotes in one value.
    ('[{"id": 1, "text": "עו"ד ו צה"ל"}]', 'source', 'עו"ד ו צה"ל'),
    # An interior quote followed by a space and a word is escaped, not treated as a closing quote.
    ('[{"id": 1, "text": "He said "hi" twice"}]', 'source', 'He said "hi" twice'),
])
def test_unescaped_quote_in_value_is_repaired(mocker, content, source, expected):
    """Unescaped double quotes inside a value are escaped before parsing, so the cue is translated."""
    _settings(mocker)
    mocker.patch.object(openai_compatible_translator.requests, 'post',
                        return_value=_response(mocker, content))

    assert _service()._translate_batch([source]) == [expected]


@pytest.mark.parametrize('content', [
    '[{"id":1,"text":"say \\"hi\\""}]',
    '[{"id":1,"text":"a\\\\Nb"}, {"id":2,"text":"c\\nd"}]',
    '[{"id": 1, "text": ""}]',
])
def test_escape_interior_quotes_leaves_valid_json_unchanged(content):
    """Valid JSON has every interior quote escaped already, so the pre-pass must not change it."""
    assert openai_compatible_translator._escape_interior_quotes(content) == content
    assert json.loads(content) == json.loads(openai_compatible_translator._escape_interior_quotes(content))


def test_openai_config_defaults_and_factory_registration(tmp_path):
    from app.config import settings
    from subtitles.tools.translate.core import translator_utils
    from subtitles.tools.translate.services.openai_compatible_translator import OpenAICompatibleTranslatorService
    from subtitles.tools.translate.services.translator_factory import TranslatorFactory

    assert settings.translator.openai_base_url == ''
    assert settings.translator.openai_api_key == ''
    assert settings.translator.openai_model == ''
    assert settings.translator.openai_batch_size == 12
    assert settings.translator.openai_timeout == 180

    assert 'openai_compatible' in TranslatorFactory.SUPPORTED_TRANSLATORS
    assert TranslatorFactory.normalize_translator_type('openai') == 'openai_compatible'
    assert TranslatorFactory.normalize_translator_type('deepseek') == 'openai_compatible'
    assert TranslatorFactory.normalize_translator_type('opencode') == 'openai_compatible'

    service = TranslatorFactory.create_translator(
        'openai_compatible',
        source_srt_file=str(tmp_path / 'src.ass'),
        dest_srt_file=str(tmp_path / 'dst.ass'),
        to_lang='spa',
        media_type='episode',
        sonarr_series_id=1,
        sonarr_episode_id=2,
        radarr_id=None,
        forced=False,
        hi=False,
        video_path=str(tmp_path / 'ep.mkv'),
        from_lang='auto',
        orig_to_lang='es',
    )
    assert isinstance(service, OpenAICompatibleTranslatorService)
    assert translator_utils.format_provider_display_name('openai_compatible') == 'OpenAI Compatible'
    assert translator_utils.get_translation_extension('/m/Ep.fr.ass', True, 'openai_compatible') == '.ass'


def test_translate_auto_detect_ass_preservation_4xx_fail_fast_and_429_retry(monkeypatch, tmp_path, caplog):
    import logging
    import os
    from types import SimpleNamespace
    import pysubs2
    from app.config import settings
    from subtitles.tools.translate.services import openai_compatible_translator as svc_mod

    video = tmp_path / 'Nia.Liston.S01E10.mkv'
    video.write_bytes(b'v')
    source_ass = tmp_path / 'Nia.Liston.S01E10.fr.ass'
    subs_in = pysubs2.SSAFile()
    subs_in.styles['CustomSign'] = pysubs2.SSAStyle(fontname='Arial', fontsize=28)
    subs_in.append(pysubs2.SSAEvent(start=1000, end=2000, style='CustomSign', text='Bonjour'))
    subs_in.append(pysubs2.SSAEvent(start=2100, end=2400, style='CustomSign', text='', type='Comment'))
    subs_in.append(pysubs2.SSAEvent(start=2500, end=3000, style='CustomSign', text='{\\p1}m 0 0 l 10 0{\\p0}'))
    subs_in.save(str(source_ass), encoding='utf-8')
    dest_ass = tmp_path / 'Nia.Liston.S01E10.es.ass'

    secret_key = 'sk-secret-zen-999'
    monkeypatch.setitem(settings.translator, 'openai_base_url', 'https://opencode.ai/inference/openai/v1/')
    monkeypatch.setitem(settings.translator, 'openai_api_key', secret_key)
    monkeypatch.setitem(settings.translator, 'openai_model', 'deepseek-v4.1-flash-free')
    monkeypatch.setitem(settings.translator, 'openai_batch_size', 12)
    monkeypatch.setitem(settings.translator, 'openai_timeout', 60)
    monkeypatch.setitem(settings.translator, 'translator_info', False)

    monkeypatch.setattr(svc_mod, '_validate_endpoint_url', lambda url: None)
    monkeypatch.setattr(svc_mod, 'get_description', lambda *_a: 'Light novel fantasy')
    recorded_history = []
    monkeypatch.setattr(svc_mod, 'history_log', lambda **kw: recorded_history.append(kw))
    monkeypatch.setattr(svc_mod.jobs_queue, 'update_job_progress', lambda **kw: None)

    captured_payloads = []
    sleeps = []
    monkeypatch.setattr(svc_mod.time, 'sleep', lambda sec: sleeps.append(sec))

    # 1) Auto-detect prompt + ASS style/comment/drawing preservation + history attribution
    def _post_auto(url, json=None, headers=None, timeout=None, **kwargs):
        captured_payloads.append({'url': url, 'json': json, 'headers': headers})
        return SimpleNamespace(
            status_code=200,
            json=lambda: {'choices': [{'finish_reason': 'stop', 'message': {'content': '[{"id": 1, "text": "Hola"}]'}}]},
            raise_for_status=lambda: None,
            text='ok',
        )

    monkeypatch.setattr(svc_mod.requests, 'post', _post_auto)
    svc = svc_mod.OpenAICompatibleTranslatorService(
        source_srt_file=str(source_ass),
        dest_srt_file=str(dest_ass),
        to_lang='spa',
        media_type='episode',
        sonarr_series_id=10,
        sonarr_episode_id=20,
        radarr_id=None,
        forced=False,
        hi=False,
        video_path=str(video),
        from_lang='auto',
        orig_to_lang='es',
    )
    out = svc.translate(job_id=10)
    assert out == str(dest_ass)
    assert os.path.isfile(dest_ass)
    saved = pysubs2.load(str(dest_ass), encoding='utf-8')
    assert 'CustomSign' in saved.styles
    assert saved[0].text == 'Hola'
    assert saved[1].is_comment
    assert saved[2].is_drawing
    assert 'auto-detect' in captured_payloads[0]['json']['messages'][0]['content'].lower()
    assert len(recorded_history) == 1
    assert recorded_history[0]['result'].provider == 'openai_compatible'
    assert 'Auto-detected' in recorded_history[0]['result'].message

    # 2) 401 fail-fast without secret leaks
    dest_srt = tmp_path / 'Nia.Liston.S01E10.es.srt'
    calls = []
    caplog.clear()
    caplog.set_level(logging.DEBUG)

    def _post_401(*a, **kw):
        calls.append(1)
        resp = SimpleNamespace(
            status_code=401,
            headers={},
            text=f'Invalid key {secret_key}',
            json=lambda: {'error': {'message': f'Denied {secret_key}'}},
        )
        raise svc_mod.requests.exceptions.HTTPError(response=resp)

    monkeypatch.setattr(svc_mod.requests, 'post', _post_401)
    svc_401 = svc_mod.OpenAICompatibleTranslatorService(
        source_srt_file=str(source_ass),
        dest_srt_file=str(dest_srt),
        to_lang='spa',
        media_type='episode',
        sonarr_series_id=10,
        sonarr_episode_id=20,
        radarr_id=None,
        forced=False,
        hi=False,
        video_path=str(video),
        from_lang='fr',
        orig_to_lang='es',
    )
    with pytest.raises(RuntimeError) as exc_info:
        svc_401.translate(job_id=11)
    assert len(calls) == 1
    assert sleeps == []
    assert secret_key not in str(exc_info.value)
    assert not dest_srt.exists()
    for rec in caplog.records:
        assert secret_key not in rec.getMessage()

    # 3) 429 Retry-After retry succeeds cleanly
    attempts = {'n': 0}

    def _post_429(*a, **kw):
        attempts['n'] += 1
        if attempts['n'] == 1:
            resp = SimpleNamespace(
                status_code=429,
                headers={'Retry-After': '2'},
                text='Rate limit',
                json=lambda: {'error': {'message': 'Rate limit'}},
            )
            raise svc_mod.requests.exceptions.HTTPError(response=resp)
        return SimpleNamespace(
            status_code=200,
            json=lambda: {'choices': [{'finish_reason': 'stop', 'message': {'content': '[{"id": 1, "text": "Hola"}]'}}]},
            raise_for_status=lambda: None,
            text='ok',
        )

    monkeypatch.setattr(svc_mod.requests, 'post', _post_429)
    svc_401.translate(job_id=12)
    assert attempts['n'] == 2
    assert sleeps == [2]
    assert dest_srt.exists()


def test_fallback_chain_lingarr_google_to_openai_compatible_with_live_jobs_queue(monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace
    from app.config import settings
    from subtitles.tools.translate import main as translate_main
    from subtitles.tools.translate.services import (
        google_translator,
        lingarr_translator,
        openai_compatible_translator as svc_mod,
    )

    monkeypatch.setitem(sys.modules, 'init', SimpleNamespace(startTime=0))
    from api.subtitles import subtitles as subtitles_api

    video_path = tmp_path / 'Nia.Liston.S01E10.mkv'
    video_path.write_bytes(b'video')
    source_srt = tmp_path / 'Nia.Liston.S01E10.fr.srt'
    source_srt.write_text('1\n00:00:01,000 --> 00:00:02,000\nBonjour\n', encoding='utf-8')

    monkeypatch.setitem(settings.general, 'subfolder', 'current')
    monkeypatch.setitem(settings.translator, 'translator_type', 'lingarr')
    monkeypatch.setitem(settings.translator, 'fallback_translators', ['google_translate', 'openai_compatible'])
    monkeypatch.setitem(settings.translator, 'lingarr_url', 'http://lingarr:9876')
    monkeypatch.setitem(settings.translator, 'lingarr_token', '')
    monkeypatch.setitem(settings.translator, 'openai_base_url', 'https://opencode.ai/inference/openai/v1')
    monkeypatch.setitem(settings.translator, 'openai_api_key', 'zen-secret')
    monkeypatch.setitem(settings.translator, 'openai_model', 'deepseek-v4.1-flash-free')
    monkeypatch.setitem(settings.translator, 'openai_batch_size', 12)
    monkeypatch.setitem(settings.translator, 'translator_info', False)
    monkeypatch.setitem(settings.translator, 'default_score', 50)

    monkeypatch.setattr(svc_mod, '_validate_endpoint_url', lambda url: None)
    monkeypatch.setattr(lingarr_translator, 'get_title', lambda **_kw: 'Nia Liston - The Merciless Maiden')
    monkeypatch.setattr(
        google_translator.GoogleTranslatorService,
        '_translate_text',
        lambda self, text, job_id=None: (_ for _ in ()).throw(google_translator.RequestError('302 google sorry')),
    )

    def _dispatch_post(url, *a, **kw):
        if 'lingarr' in str(url):
            return SimpleNamespace(status_code=400, text='fr not supported')
        return SimpleNamespace(
            status_code=200,
            json=lambda: {'choices': [{'finish_reason': 'stop', 'message': {'content': '[{"id": 1, "text": "Hola"}]'}}]},
            raise_for_status=lambda: None,
            text='ok',
        )

    monkeypatch.setattr(svc_mod.requests, 'post', _dispatch_post)

    recorded_history = []
    hook_calls = []
    postprocess_calls = []
    job_names = []
    monkeypatch.setattr(svc_mod, 'history_log', lambda **kw: recorded_history.append(kw))
    monkeypatch.setattr(translate_main, 'run_post_translation_hook', lambda **kw: hook_calls.append(kw))
    monkeypatch.setattr(subtitles_api, 'postprocess_subtitles', lambda *a: postprocess_calls.append(a))
    monkeypatch.setattr(translate_main.jobs_queue, 'update_job_name', lambda **kw: job_names.append(kw))
    monkeypatch.setattr(translate_main.jobs_queue, 'update_job_progress', lambda **kw: None)
    monkeypatch.setattr(lingarr_translator.jobs_queue, 'update_job_progress', lambda **kw: None)
    monkeypatch.setattr(google_translator.jobs_queue, 'update_job_progress', lambda **kw: None)
    monkeypatch.setattr(svc_mod.jobs_queue, 'update_job_progress', lambda **kw: None)

    metadata = SimpleNamespace(
        seriesTitle='Nia Liston - The Merciless Maiden',
        season=1,
        episode=10,
        sonarrSeriesId=10,
        path=str(video_path),
    )

    dest = translate_main.translate_subtitles_file(
        video_path=str(video_path),
        source_srt_file=str(source_srt),
        from_lang='fr',
        to_lang='es',
        forced=False,
        hi=False,
        media_type='episode',
        sonarr_series_id=10,
        sonarr_episode_id=20,
        radarr_id=None,
        metadata=metadata,
        original_format=False,
        job_id=505,
    )

    expected_dest = str(tmp_path / 'Nia.Liston.S01E10.Translated.es.srt')
    assert dest == expected_dest
    assert 'Hola' in (tmp_path / 'Nia.Liston.S01E10.Translated.es.srt').read_text(encoding='utf-8')
    assert [item['new_job_name'] for item in job_names] == [
        'Nia Liston - The Merciless Maiden 1:10 fr->es (Lingarr)',
        'Nia Liston - The Merciless Maiden 1:10 fr->es (Google Translate)',
        'Nia Liston - The Merciless Maiden 1:10 fr->es (OpenAI Compatible)',
        'Nia Liston - The Merciless Maiden 1:10 fr->es (OpenAI Compatible)',
    ]
    assert len(recorded_history) == 1
    assert recorded_history[0]['result'].provider == 'openai_compatible'
    assert len(hook_calls) == 1
    assert hook_calls[0]['translator_type'] == 'openai_compatible'
    assert len(postprocess_calls) == 1
