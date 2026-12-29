import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from bazarr.subtitles.tools.translate.services import openai_compatible_translator


@pytest.fixture(autouse=True)
def clear_endpoint_capabilities_cache():
    # Learned field adjustments are shared process-wide, so each test starts empty.
    with openai_compatible_translator._endpoint_capabilities_lock:
        openai_compatible_translator._endpoint_capabilities_cache.clear()
    yield
    with openai_compatible_translator._endpoint_capabilities_lock:
        openai_compatible_translator._endpoint_capabilities_cache.clear()


def _service():
    return openai_compatible_translator.OpenAICompatibleTranslatorService(
        source_srt_file='in.srt', dest_srt_file='out.srt', to_lang='pol', media_type='episode',
        sonarr_series_id=1, sonarr_episode_id=2, radarr_id=None, forced=False, hi=False,
        video_path='video.mkv', from_lang='en', orig_to_lang='pl')


def _settings(mocker):
    for name, value in {'openai_base_url': 'http://127.0.0.1/v1', 'openai_model': 'local-model',
                        'openai_api_key': '', 'openai_timeout': 30}.items():
        mocker.patch.object(openai_compatible_translator.settings.translator, name, value, create=True)


def _response(mocker, content, finish_reason='stop'):
    response = mocker.Mock()
    response.json.return_value = {'choices': [{'finish_reason': finish_reason,
                                               'message': {'content': content}}]}
    return response


@pytest.mark.parametrize(('source', 'bad', 'good'), [
    ('Your daughter\nStudies here?', r'Con gái bạn\Học ở đây à?', r'Con gái bạn\NHọc ở đây à?'),
    ('<i>Hello</i>', r'{\i1}Xin chào\i0}', r'{\i1}Xin chào{\i0}'),
])
def test_corrupted_ass_response_is_retried_before_srt_save(mocker, tmp_path, source, bad, good):
    _settings(mocker)
    service = _service()
    service.source_srt_file = str(tmp_path / 'in.srt')
    service.dest_srt_file = str(tmp_path / 'out.srt')
    (tmp_path / 'in.srt').write_text('1\n00:00:01,000 --> 00:00:03,000\n' + source + '\n', encoding='utf-8')
    post = mocker.patch.object(openai_compatible_translator.requests, 'post', side_effect=[
        _response(mocker, json.dumps([{'id': 1, 'text': bad}], ensure_ascii=False)),
        _response(mocker, json.dumps([{'id': 1, 'text': good}], ensure_ascii=False)),
    ])
    mocker.patch.object(openai_compatible_translator, 'jobs_queue')
    mocker.patch.object(openai_compatible_translator, 'add_translator_info')
    mocker.patch.object(openai_compatible_translator, 'create_process_result')
    mocker.patch.object(openai_compatible_translator, 'history_log')

    service.translate()

    saved = (tmp_path / 'out.srt').read_text(encoding='utf-8')
    assert post.call_count == 2, f'corrupted response was saved: {saved!r}'
    assert bad not in saved
    assert ('Con gái bạn\nHọc ở đây à?' if '\n' in source else '<i>Xin chào</i>') in saved


@pytest.mark.parametrize('translated', [
    r'{\an8}{\i1}Radio: Sturmwarnung.{\i0}',
    r'{\an8\i1}Radio: Sturmwarnung.{\i0}',
])
def test_position_tag_is_kept_in_saved_srt(mocker, tmp_path, translated):
    _settings(mocker)
    service = _service()
    service.source_srt_file = str(tmp_path / 'in.srt')
    service.dest_srt_file = str(tmp_path / 'out.srt')
    (tmp_path / 'in.srt').write_text(
        '1\n00:00:01,000 --> 00:00:03,000\n{\\an8}<i>Radio: storm warning.</i>\n', encoding='utf-8')
    mocker.patch.object(openai_compatible_translator.requests, 'post', return_value=_response(
        mocker, json.dumps([{'id': 1, 'text': translated}])))
    for name in ('jobs_queue', 'add_translator_info', 'create_process_result', 'history_log'):
        mocker.patch.object(openai_compatible_translator, name)

    service.translate()

    assert (tmp_path / 'out.srt').read_text(encoding='utf-8') == (
        '1\n00:00:01,000 --> 00:00:03,000\n{\\an8}<i>Radio: Sturmwarnung.</i>\n\n')


@pytest.mark.parametrize(('source', 'translated', 'valid'), [
    (r'first\Nsecond', r'premier\Ndeuxième', True),
    (r'first\Nsecond', 'premier deuxième', False),
    ('first', r'premier\oops', False),
    ('first', r'premier\Ndeuxième', True),
    (r'{\i1}hello{\i0}', r'{\i1}bonjour{\i0}', True),
    (r'{\i1}a b{\i0}', r'{\i1}a{\i0}\N{\i1}b{\i0}', True),
    (r'{\i1}{\b1}hello{\b0}{\i0}', r'{\b1}{\i1}bonjour{\i0}{\b0}', True),
    (r'{\i1}hello{\i0}', r'{\i1}bonjour{\i0}{\i1}', False),
    (r'{\i1}hello{\i0}', r'{\i1}bon{\i0}\N{\i1}jour{\i0}', True),
    (r'{\i1}hello{\i0}', r'{\i1}bonjour', False),
    (r'{\i1}hello{\i0}', r'{\i1}bonjour{\i0}{\b1}', False),
    (r'first\Nsecond\Nthird', r'premier\Ndeuxième', True),
    (r'first\Nsecond', 'premier\ndeuxième\ntroisième', True),
    (r'first\Nsecond', r'premier\Ndeuxième\Ntroisième', True),
    (r'first\Nsecond', 'premier deuxième', False),
    (r'path C:\files', r'chemin C:\files\oops', False),
    (r'{\i1}hello{\i0}', r'{\i1}bonjour\i0}', False),
    (r'path C:\\files', r'chemin C:\\files', True),
    (r'path \\Name', r'chemin \\Dossier', True),
    (r'first\Nsecond', r'premier\ndeuxième', True),
    (r'first\nsecond', r'premier\Ndeuxième', True),
    (r'first\nsecond', r'premier\ndeuxième', True),
    (r'first\nsecond', 'premier\ndeuxième', True),
    (r'first\nsecond', 'premier deuxième', False),
    (r'first\Nsecond', r'premier \\Name', False),
    (r'{\i1}hello{\i0}', r'{\i1}{\i0}bonjour', False),
    (r'{\i1}hello{\i0}', r'{\i1}\N \n\h {\i0}bonjour', False),
    (r'{\i1}one{\i0} and {\i1}two{\i0}', r'{\i1}un et deux{\i0}', True),
    (r'{\i1\b1}hello{\b0\i0}', r'{\b1}{\i1}bonjour{\i0}{\b0}', True),
    (r'{\i1\b1}hello{\b0\i0}', r'{\b1}{\b0}{\i1}bonjour{\i0}', False),
    (r'{\i1\b1}hello{\b0\i0}', r'{\b1\i1}bonjour{\i0\b0}', True),
    (r'{\i1\b1}hello{\b0\i0}', r'{\i1}{\b1}bonjour{\b0}{\i0}', True),
    (r'{\pos(10,20)\fs20\c&HFFFFFF&}hello', r'{\fs20\c&HFFFFFF&\pos(10,20)}bonjour', True),
    (r'{\r\i1}hello{\i0}', r'{\i1\r}bonjour{\i0}', False),
    (r'{\rStyle\i1}hello{\i0}', r'{\i1\rStyle}bonjour{\i0}', False),
    (r'{\i1}hello{\r}world{\i0}', r'{\i1}bonjour{\r}monde{\i0}', True),
    (r'{\t(0,100,\fs20)}hello', r'{\fs20)\t(0,100,}bonjour', False),
    (r'{\t(0,100,\fs20)\i1}hello{\i0}', r'{\i1\t(0,100,\fs20)}bonjour{\i0}', True),
    (r'{\i1}hello{\i0}', '{\\i1}\u200b{\\i0}bonjour', False),
    (r'{\i1}hello{\i0}', r'{\i1}...{\i0}bonjour', True),
    (r'{\i1}hello{\i0}', r'{\i1}bonjour{\i0', False),
    (r'path C:\files', r'chemin \oops', False),
    (r'path C:\files', r'chemin C:\files \files', False),
    ('end\\', 'fin\\', True),
    ('end', 'fin\\', False),
])
def test_ass_response_validation_controls(mocker, source, translated, valid):
    _settings(mocker)
    mocker.patch.object(openai_compatible_translator.requests, 'post', return_value=_response(
        mocker, json.dumps([{'id': 1, 'text': translated}], ensure_ascii=False)))
    if valid:
        assert _service()._translate_batch([source]) == [translated]
    else:
        with pytest.raises(openai_compatible_translator.InvalidTranslationResponseError):
            _service()._translate_batch([source])


@pytest.mark.parametrize('style', 'ibus')
def test_styled_text_cannot_be_empty(mocker, style):
    source = r'{\%s1}hello{\%s0}' % (style, style)
    translated = r'{\%s1}{\%s0}bonjour' % (style, style)
    _settings(mocker)
    mocker.patch.object(openai_compatible_translator.requests, 'post', return_value=_response(
        mocker, json.dumps([{'id': 1, 'text': translated}])))
    with pytest.raises(openai_compatible_translator.InvalidTranslationResponseError):
        _service()._translate_batch([source])


@pytest.mark.parametrize(('source', 'bad', 'good'), [
    (r"I don't understand. Your daughter\Ngoes here? I see older kids.",
     r'Tôi không hiểu. Con gái bạn\Học ở đây à? Tôi thấy mấy đứa lớn hơn.',
     r'Tôi không hiểu. Con gái bạn\NHọc ở đây à? Tôi thấy mấy đứa lớn hơn.'),
    (r"It's K-12,\Nthe whole thing.", r'Đây là K-12,\Toàn bộ hệ thống luôn.',
     r'Đây là K-12,\NToàn bộ hệ thống luôn.'),
    (r'Oh, oh dear,\Naw, look at that.', r'Ôi, trời ơi,\Không, nhìn kìa.',
     r'Ôi, trời ơi,\NKhông, nhìn kìa.'),
])
def test_issue_3833_examples(mocker, source, bad, good):
    _settings(mocker)
    post = mocker.patch.object(openai_compatible_translator.requests, 'post', side_effect=[
        _response(mocker, json.dumps([{'id': 1, 'text': bad}], ensure_ascii=False)),
        _response(mocker, json.dumps([{'id': 1, 'text': good}], ensure_ascii=False)),
    ])
    assert _service()._translate_batch([source]) == [good]
    assert post.call_count == 2
    assert 'previous response was invalid' in post.call_args_list[1].kwargs['json']['messages'][0]['content']


def test_raw_invalid_json_escape_is_repaired_then_rejected(mocker):
    content = r'[{"id":1,"text":"Con gái bạn\Học ở đây à?"}]'
    with pytest.raises(json.JSONDecodeError):
        json.loads(content)
    assert openai_compatible_translator.repair_loads(content)[0]['text'] == r'Con gái bạn\Học ở đây à?'
    _settings(mocker)
    mocker.patch.object(openai_compatible_translator.requests, 'post', return_value=_response(mocker, content))
    with pytest.raises(openai_compatible_translator.InvalidTranslationResponseError):
        _service()._translate_batch([r'Your daughter\Nstudies here?'])


def test_raw_valid_json_escaped_ass_break_is_accepted(mocker):
    content = r'[{"id":1,"text":"Con gái bạn\\NHọc ở đây à?"}]'
    expected = r'Con gái bạn\NHọc ở đây à?'
    assert json.loads(content)[0]['text'] == expected
    assert openai_compatible_translator.repair_loads(content)[0]['text'] == expected
    _settings(mocker)
    mocker.patch.object(openai_compatible_translator.requests, 'post', return_value=_response(mocker, content))
    assert _service()._translate_batch([r'Your daughter\Nstudies here?']) == [expected]


def test_corrupted_batch_retries_then_splits(mocker):
    _settings(mocker)
    bad = r'[{"id":1,"text":"Con gái bạn\\Học ở đây à?"},{"id":2,"text":"Bonjour"}]'
    post = mocker.patch.object(openai_compatible_translator.requests, 'post', side_effect=[
        _response(mocker, bad), _response(mocker, bad),
        _response(mocker, r'[{"id":1,"text":"Con gái bạn\\NHọc ở đây à?"}]'),
        _response(mocker, r'[{"id":1,"text":"Bonjour"}]'),
    ])
    result = _service()._translate_batch([r'Your daughter\Nstudies here?', 'Hello'])
    assert result == [r'Con gái bạn\NHọc ở đây à?', 'Bonjour']
    assert post.call_count == 4
    payloads = [call.kwargs['json']['messages'] for call in post.call_args_list]
    assert [len(json.loads(messages[1]['content'])) for messages in payloads] == [2, 2, 1, 1]
    assert 'previous response was invalid' in payloads[1][0]['content']


def test_openai_compatible_request_and_validation(mocker):
    _settings(mocker)
    post = mocker.patch.object(openai_compatible_translator.requests, 'post',
                               return_value=_response(mocker, '[{"id":1,"text":"Cześć"}]'))
    assert _service()._translate_batch(['Hello']) == ['Cześć']
    assert post.call_args.args[0] == 'http://127.0.0.1/v1/chat/completions'
    payload = post.call_args.kwargs['json']
    assert payload['model'] == 'local-model'
    assert payload['chat_template_kwargs'] == {'enable_thinking': False}
    assert payload['temperature'] == 0.1
    assert payload['max_tokens'] == 512
    assert 'max_completion_tokens' not in payload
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

    def serve(rejection_status=400):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests_seen.append(payload)
                if 'chat_template_kwargs' in payload:
                    status = rejection_status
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


@pytest.mark.parametrize('rejection_status', [400, 422])
def test_strict_endpoint_is_retried_without_chat_template_kwargs(serve_strict_endpoint, rejection_status):
    serve, requests_seen = serve_strict_endpoint
    base_url = serve(rejection_status)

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


@pytest.fixture
def serve_reasoning_endpoint():
    """Serve an endpoint with newer OpenAI model validation (issue #3844).

    Rejects chat_template_kwargs, then max_tokens (naming max_completion_tokens as the
    replacement), then a non-default temperature, one field per response like OpenAI does.
    """
    requests_seen = []
    servers = []

    def serve(rejection_status=400, legacy=False):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests_seen.append(payload)
                reasoning = not legacy and payload.get('model', '').startswith(('gpt-5', 'gpt-6'))
                if reasoning and 'chat_template_kwargs' in payload:
                    status = rejection_status
                    body = {'error': {'message': 'Unrecognized request argument supplied: chat_template_kwargs',
                                      'type': 'invalid_request_error', 'param': 'chat_template_kwargs',
                                      'code': 'unsupported_parameter'}}
                elif reasoning and 'max_tokens' in payload:
                    status = rejection_status
                    body = {'error': {'message': "Unsupported parameter: 'max_tokens' is not supported with "
                                                 "this model. Use 'max_completion_tokens' instead.",
                                      'type': 'invalid_request_error', 'param': 'max_tokens',
                                      'code': 'unsupported_parameter'}}
                elif reasoning and payload.get('temperature') not in (None, 1):
                    status = rejection_status
                    body = {'error': {'message': "Unsupported value: 'temperature' does not support "
                                                 f"{payload['temperature']} with this model. Only the default "
                                                 "(1) value is supported.",
                                      'type': 'invalid_request_error', 'param': 'temperature',
                                      'code': 'unsupported_value'}}
                elif not reasoning and 'max_completion_tokens' in payload:
                    status = rejection_status
                    body = {'error': {'message': "Unsupported parameter: 'max_completion_tokens' is not "
                                                 "supported with this model. Use 'max_tokens' instead.",
                                      'type': 'invalid_request_error', 'param': 'max_completion_tokens',
                                      'code': 'unsupported_parameter'}}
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


@pytest.mark.parametrize('rejection_status', [400, 422])
def test_reasoning_endpoint_is_retried_with_supported_fields(serve_reasoning_endpoint, rejection_status):
    serve, requests_seen = serve_reasoning_endpoint
    base_url = serve(rejection_status)

    assert openai_compatible_translator.test_openai_compatible_connection(
        base_url=base_url, model='gpt-6-luna', api_key='', timeout=5) == 'Bonjour'
    assert [('chat_template_kwargs' in payload, 'max_tokens' in payload,
             'max_completion_tokens' in payload, 'temperature' in payload) for payload in requests_seen] == [
        (True, True, False, True),
        (False, True, False, True),
        (False, False, True, True),
        (False, False, True, False),
    ]
    # The token limit survives the rename and the prompt is resent unchanged.
    assert requests_seen[-1]['max_completion_tokens'] == 512
    assert all(payload['messages'] == requests_seen[0]['messages'] for payload in requests_seen)
    # The connection test shares the learned cache, so it goes straight to the
    # adjusted payload. The API key is not part of the cache key.
    assert openai_compatible_translator.test_openai_compatible_connection(
        base_url=base_url, model='gpt-6-luna', api_key='another-key', timeout=5) == 'Bonjour'
    assert len(requests_seen) == 5
    assert requests_seen[4] == requests_seen[3]


def test_rejected_reasoning_fields_are_not_resent_for_later_batches(serve_reasoning_endpoint, mocker):
    serve, requests_seen = serve_reasoning_endpoint
    base_url = serve()
    service = openai_compatible_translator.OpenAICompatibleTranslatorService(
        source_srt_file='', dest_srt_file='', to_lang='fra', media_type='episode', sonarr_series_id=None,
        sonarr_episode_id=None, radarr_id=None, forced=False, hi=False, video_path='', from_lang='en',
        orig_to_lang='en')
    settings_values = {'openai_base_url': base_url, 'openai_model': 'gpt-6-luna', 'openai_api_key': '',
                       'openai_timeout': 5}
    mocker.patch.object(openai_compatible_translator.OpenAICompatibleTranslatorService, '_setting',
                        staticmethod(lambda name, default: settings_values.get(name, default)))

    assert service._request_with_retry(['Hello']) == ['Bonjour']
    assert service._request_with_retry(['Hello']) == ['Bonjour']
    assert service._request_with_retry(['Hello']) == ['Bonjour']
    # Four requests to learn the endpoint's fields, then one clean request per batch.
    assert len(requests_seen) == 6
    for payload in requests_seen[3:]:
        assert 'chat_template_kwargs' not in payload
        assert 'max_tokens' not in payload
        assert 'temperature' not in payload
        assert payload['max_completion_tokens'] == 512

    # A new service instance is a new job, but the cache is shared process-wide,
    # so the next job also sends one clean request per batch.
    next_job = openai_compatible_translator.OpenAICompatibleTranslatorService(
        source_srt_file='', dest_srt_file='', to_lang='fra', media_type='episode', sonarr_series_id=None,
        sonarr_episode_id=None, radarr_id=None, forced=False, hi=False, video_path='', from_lang='en',
        orig_to_lang='en')
    assert next_job._request_with_retry(['Hello']) == ['Bonjour']
    assert next_job._request_with_retry(['Hello']) == ['Bonjour']
    assert len(requests_seen) == 8
    assert requests_seen[6:] == [requests_seen[3], requests_seen[3]]


def _reasoning_service(mocker, settings_values):
    service = openai_compatible_translator.OpenAICompatibleTranslatorService(
        source_srt_file='', dest_srt_file='', to_lang='fra', media_type='episode', sonarr_series_id=None,
        sonarr_episode_id=None, radarr_id=None, forced=False, hi=False, video_path='', from_lang='en',
        orig_to_lang='en')
    mocker.patch.object(openai_compatible_translator.OpenAICompatibleTranslatorService, '_setting',
                        staticmethod(lambda name, default: settings_values.get(name, default)))
    return service


def test_model_change_uses_a_separate_cache_entry(serve_reasoning_endpoint, mocker):
    serve, requests_seen = serve_reasoning_endpoint
    settings_values = {'openai_base_url': serve(), 'openai_model': 'gpt-6-luna', 'openai_api_key': '',
                       'openai_timeout': 5}
    service = _reasoning_service(mocker, settings_values)

    assert service._request_with_retry(['Hello']) == ['Bonjour']
    assert len(requests_seen) == 4

    # The legacy model gets the original payload again, not the reasoning model's adjustments.
    settings_values['openai_model'] = 'gpt-4o'
    assert service._request_with_retry(['Hello']) == ['Bonjour']
    assert len(requests_seen) == 5
    assert requests_seen[-1]['chat_template_kwargs'] == {'enable_thinking': False}
    assert requests_seen[-1]['max_tokens'] == 512
    assert 'max_completion_tokens' not in requests_seen[-1]
    assert requests_seen[-1]['temperature'] == 0.1

    # Switching back reuses the entry learned for that model, in one clean request.
    settings_values['openai_model'] = 'gpt-6-luna'
    assert service._request_with_retry(['Hello']) == ['Bonjour']
    assert len(requests_seen) == 6
    assert requests_seen[5] == requests_seen[3]


def test_base_url_change_uses_a_separate_cache_entry(serve_reasoning_endpoint, mocker):
    serve, requests_seen = serve_reasoning_endpoint
    reasoning_url = serve()
    legacy_url = serve(legacy=True)
    settings_values = {'openai_base_url': reasoning_url, 'openai_model': 'gpt-6-luna',
                       'openai_api_key': '', 'openai_timeout': 5}
    service = _reasoning_service(mocker, settings_values)

    assert service._request_with_retry(['Hello']) == ['Bonjour']
    assert len(requests_seen) == 4

    # The same endpoint written in full is the same identity, so no re-probe.
    settings_values['openai_base_url'] = f'{reasoning_url}/chat/completions'
    assert service._request_with_retry(['Hello']) == ['Bonjour']
    assert len(requests_seen) == 5
    assert requests_seen[-1] == requests_seen[3]

    # A different endpoint gets the original payload again.
    settings_values['openai_base_url'] = legacy_url
    assert service._request_with_retry(['Hello']) == ['Bonjour']
    assert len(requests_seen) == 6
    assert requests_seen[-1]['chat_template_kwargs'] == {'enable_thinking': False}
    assert requests_seen[-1]['max_tokens'] == 512
    assert 'max_completion_tokens' not in requests_seen[-1]
    assert requests_seen[-1]['temperature'] == 0.1

    # Switching back reuses the entry learned for that endpoint.
    settings_values['openai_base_url'] = reasoning_url
    assert service._request_with_retry(['Hello']) == ['Bonjour']
    assert len(requests_seen) == 7
    assert requests_seen[6] == requests_seen[3]


def test_combined_field_rejection_is_retried_once(mocker):
    rejected = mocker.Mock(status_code=400, text=(
        "Unsupported parameter: chat_template_kwargs; "
        "'max_tokens' is not supported with this model. Use 'max_completion_tokens' instead. "
        "Unsupported value: 'temperature' does not support 0.1 with this model."))
    accepted = _response(mocker, '[{"id":1,"text":"Bonjour"}]')
    accepted.status_code = 200
    post = mocker.patch.object(openai_compatible_translator.requests, 'post',
                               side_effect=[rejected, accepted])

    assert openai_compatible_translator.test_openai_compatible_connection(
        base_url='http://127.0.0.1/v1', model='gpt-6-luna', api_key='', timeout=5) == 'Bonjour'
    assert post.call_count == 2
    payload = post.call_args.kwargs['json']
    assert 'chat_template_kwargs' not in payload
    assert 'max_tokens' not in payload
    assert 'temperature' not in payload
    assert payload['max_completion_tokens'] == 512


def test_max_completion_tokens_mention_alone_does_not_trigger_rename(mocker):
    response = mocker.Mock(status_code=400, text=(
        '{"error": {"message": "max_completion_tokens must be at most 4096 for this model"}}'))
    response.raise_for_status.side_effect = openai_compatible_translator.requests.exceptions.HTTPError(
        response=response)
    post = mocker.patch.object(openai_compatible_translator.requests, 'post', return_value=response)

    with pytest.raises(RuntimeError, match='HTTP 400'):
        openai_compatible_translator.test_openai_compatible_connection(
            base_url='http://127.0.0.1/v1', model='some-model', api_key='', timeout=5)
    assert post.call_count == 1


def test_unsupported_other_field_does_not_drop_temperature(mocker):
    rejected = mocker.Mock(status_code=400, text=(
        'Unsupported parameter: chat_template_kwargs. Request echo: model=some-model, '
        'messages=[...], temperature=0.1, max_tokens=512'))
    accepted = _response(mocker, '[{"id":1,"text":"Bonjour"}]')
    accepted.status_code = 200
    post = mocker.patch.object(openai_compatible_translator.requests, 'post',
                               side_effect=[rejected, accepted])

    assert openai_compatible_translator.test_openai_compatible_connection(
        base_url='http://127.0.0.1/v1', model='some-model', api_key='', timeout=5) == 'Bonjour'
    assert post.call_count == 2
    payload = post.call_args.kwargs['json']
    assert 'chat_template_kwargs' not in payload
    assert payload['temperature'] == 0.1
    assert payload['max_tokens'] == 512


def test_failed_retry_does_not_poison_capabilities(mocker):
    rejected = mocker.Mock(status_code=400, text=(
        "Unsupported parameter: 'max_tokens' is not supported with this model. "
        "Use 'max_completion_tokens' instead."))
    still_rejected = mocker.Mock(status_code=400, text='{"error": {"message": "model not found"}}')
    still_rejected.raise_for_status.side_effect = (
        openai_compatible_translator.requests.exceptions.HTTPError(response=still_rejected))
    mocker.patch.object(openai_compatible_translator.requests, 'post',
                        side_effect=[rejected, still_rejected])
    with pytest.raises(openai_compatible_translator.requests.exceptions.HTTPError):
        openai_compatible_translator._request_translation(
            cues=['Hello'], base_url='http://127.0.0.1/v1', model='gpt-6-luna', api_key='',
            timeout=5, from_lang='en', to_lang='fra')
    assert openai_compatible_translator._endpoint_capabilities_cache == {}


def test_token_limit_above_floor_survives_rename(mocker):
    rejected = mocker.Mock(status_code=400, text=(
        "Unsupported parameter: 'max_tokens' is not supported with this model. "
        "Use 'max_completion_tokens' instead."))
    accepted = _response(mocker, json.dumps([{'id': i, 'text': 'Bonjour'} for i in range(1, 9)]))
    accepted.status_code = 200
    post = mocker.patch.object(openai_compatible_translator.requests, 'post',
                               side_effect=[rejected, accepted])

    result = openai_compatible_translator._request_translation(
        cues=['Hello'] * 8, base_url='http://127.0.0.1/v1', model='gpt-6-luna', api_key='',
        timeout=5, from_lang='en', to_lang='fra')
    assert result == ['Bonjour'] * 8
    assert post.call_args.kwargs['json']['max_completion_tokens'] == 1024


@pytest.mark.parametrize('error_text', [
    "Unsupported parameter: 'chat_template_kwargs', allowed are temperature, max_tokens",
    "Unsupported parameter: 'max_tokens' is not supported, use 'max_completion_tokens'; try adjusting temperature",
])
def test_same_sentence_field_echo_does_not_drop_temperature(mocker, error_text):
    rejected = mocker.Mock(status_code=400, text=error_text)
    rejected.json.side_effect = ValueError('not json')
    accepted = _response(mocker, '[{"id":1,"text":"Bonjour"}]')
    accepted.status_code = 200
    post = mocker.patch.object(openai_compatible_translator.requests, 'post',
                               side_effect=[rejected, accepted])

    assert openai_compatible_translator.test_openai_compatible_connection(
        base_url='http://127.0.0.1/v1', model='some-model', api_key='', timeout=5) == 'Bonjour'
    assert post.call_args.kwargs['json']['temperature'] == 0.1


def test_server_error_after_adjustment_does_not_poison_capabilities(mocker):
    rejected = mocker.Mock(status_code=400, text=(
        "Unsupported parameter: 'max_tokens' is not supported with this model. "
        "Use 'max_completion_tokens' instead."))
    rejected.json.side_effect = ValueError('not json')
    server_error = mocker.Mock(status_code=500, ok=False, text='upstream error')
    server_error.raise_for_status.side_effect = (
        openai_compatible_translator.requests.exceptions.HTTPError(response=server_error))
    mocker.patch.object(openai_compatible_translator.requests, 'post',
                        side_effect=[rejected, server_error])
    with pytest.raises(openai_compatible_translator.requests.exceptions.HTTPError):
        openai_compatible_translator._request_translation(
            cues=['Hello'], base_url='http://127.0.0.1/v1', model='gpt-6-luna', api_key='',
            timeout=5, from_lang='en', to_lang='fra')
    assert openai_compatible_translator._endpoint_capabilities_cache == {}



def test_structured_param_naming_another_field_does_not_strip_fields(mocker):
    rejected = mocker.Mock(status_code=400)
    rejected.json.return_value = {'error': {
        'message': 'Unsupported parameter: other_field. Request echo: chat_template_kwargs, '
                   'max_tokens, max_completion_tokens, temperature',
        'param': 'other_field'}}
    rejected.raise_for_status.side_effect = (
        openai_compatible_translator.requests.exceptions.HTTPError(response=rejected))
    post = mocker.patch.object(openai_compatible_translator.requests, 'post', return_value=rejected)

    with pytest.raises(RuntimeError, match='HTTP 400'):
        openai_compatible_translator.test_openai_compatible_connection(
            base_url='http://127.0.0.1/v1', model='some-model', api_key='', timeout=5)
    assert post.call_count == 1
    assert openai_compatible_translator._endpoint_capabilities_cache == {}


def test_persistent_field_rejection_stops_at_four_attempts(mocker):
    messages = [
        "Unrecognized request argument supplied: chat_template_kwargs",
        "Unsupported parameter: 'max_tokens' is not supported. Use 'max_completion_tokens' instead.",
        "Unsupported value: 'temperature' does not support 0.1. Only the default (1) is supported.",
        "Unsupported parameter: 'max_completion_tokens' is not supported either.",
    ]
    responses = []
    for message in messages:
        response = mocker.Mock(status_code=400, text=message)
        response.json.side_effect = ValueError('not json')
        response.raise_for_status.side_effect = (
            openai_compatible_translator.requests.exceptions.HTTPError(response=response))
        responses.append(response)
    post = mocker.patch.object(openai_compatible_translator.requests, 'post', side_effect=responses)
    settings_values = {'openai_base_url': 'http://127.0.0.1/v1', 'openai_model': 'gpt-6-luna',
                       'openai_api_key': '', 'openai_timeout': 5}
    service = _reasoning_service(mocker, settings_values)

    # Through the service, so the outer network retry must not replay the probe:
    # a deterministic 400 is not a transient network failure.
    with pytest.raises(openai_compatible_translator.requests.exceptions.HTTPError):
        service._request_with_retry(['Hello'])
    assert post.call_count == 4
    assert openai_compatible_translator._endpoint_capabilities_cache == {}


def test_http_200_error_body_does_not_poison_capabilities(mocker):
    rejected = mocker.Mock(status_code=400, text=(
        "Unsupported parameter: 'max_tokens' is not supported. Use 'max_completion_tokens' instead."))
    rejected.json.side_effect = ValueError('not json')
    error_body = mocker.Mock(status_code=200)
    error_body.json.return_value = {'error': {'message': 'upstream exploded'}}
    mocker.patch.object(openai_compatible_translator.requests, 'post',
                        side_effect=[rejected, error_body])

    with pytest.raises(RuntimeError, match='invalid Chat Completions'):
        openai_compatible_translator.test_openai_compatible_connection(
            base_url='http://127.0.0.1/v1', model='gpt-6-luna', api_key='', timeout=5)
    assert openai_compatible_translator._endpoint_capabilities_cache == {}


def test_malformed_completion_body_does_not_poison_capabilities(mocker):
    rejected = mocker.Mock(status_code=400, text=(
        "Unsupported parameter: 'max_tokens' is not supported. Use 'max_completion_tokens' instead."))
    rejected.json.side_effect = ValueError('not json')
    malformed = _response(mocker, '[{"id":2,"text":"Bonjour"}]')
    malformed.status_code = 200
    mocker.patch.object(openai_compatible_translator.requests, 'post',
                        side_effect=[rejected, malformed])

    with pytest.raises(openai_compatible_translator.InvalidTranslationResponseError):
        openai_compatible_translator._request_translation(
            cues=['Hello'], base_url='http://127.0.0.1/v1', model='gpt-6-luna', api_key='',
            timeout=5, from_lang='en', to_lang='fra')
    assert openai_compatible_translator._endpoint_capabilities_cache == {}


@pytest.mark.parametrize('status_code', [429, 503])
def test_transient_http_error_is_retried(mocker, status_code):
    transient = mocker.Mock(status_code=status_code, text='try again later')
    transient.json.side_effect = ValueError('not json')
    transient.raise_for_status.side_effect = (
        openai_compatible_translator.requests.exceptions.HTTPError(response=transient))
    accepted = _response(mocker, '[{"id":1,"text":"Bonjour"}]')
    accepted.status_code = 200
    post = mocker.patch.object(openai_compatible_translator.requests, 'post',
                               side_effect=[transient, accepted])
    settings_values = {'openai_base_url': 'http://127.0.0.1/v1', 'openai_model': 'some-model',
                       'openai_api_key': '', 'openai_timeout': 5}
    service = _reasoning_service(mocker, settings_values)

    assert service._request_with_retry(['Hello']) == ['Bonjour']
    assert post.call_count == 2


@pytest.mark.parametrize('status_code', [401, 403, 422])
def test_deterministic_http_error_is_not_retried(mocker, status_code):
    rejected = mocker.Mock(status_code=status_code, text='nope')
    rejected.json.side_effect = ValueError('not json')
    rejected.raise_for_status.side_effect = (
        openai_compatible_translator.requests.exceptions.HTTPError(response=rejected))
    post = mocker.patch.object(openai_compatible_translator.requests, 'post', return_value=rejected)
    settings_values = {'openai_base_url': 'http://127.0.0.1/v1', 'openai_model': 'some-model',
                       'openai_api_key': '', 'openai_timeout': 5}
    service = _reasoning_service(mocker, settings_values)

    with pytest.raises(openai_compatible_translator.requests.exceptions.HTTPError):
        service._request_with_retry(['Hello'])
    assert post.call_count == 1


def test_connection_test_warms_cache_for_translation_jobs(serve_reasoning_endpoint, mocker):
    serve, requests_seen = serve_reasoning_endpoint
    base_url = serve()
    assert openai_compatible_translator.test_openai_compatible_connection(
        base_url=base_url, model='gpt-6-luna', api_key='', timeout=5) == 'Bonjour'
    assert len(requests_seen) == 4

    settings_values = {'openai_base_url': base_url, 'openai_model': 'gpt-6-luna',
                       'openai_api_key': '', 'openai_timeout': 5}
    service = _reasoning_service(mocker, settings_values)
    assert service._request_with_retry(['Hello']) == ['Bonjour']
    assert len(requests_seen) == 5
    assert requests_seen[4] == requests_seen[3]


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
