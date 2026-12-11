# coding=utf-8

import json
import logging
import os
import sys
from types import SimpleNamespace

import pysubs2
import pytest

from app.config import settings
from subtitles.tools.translate import main as translate_main
from subtitles.tools.translate.core import translator_utils
from subtitles.tools.translate.services import (
    google_translator,
    libretranslate_translator,
    openai_compatible_translator,
)
from subtitles.tools.translate.services.libretranslate_translator import (
    LibreTranslateTranslatorService,
    normalize_libretranslate_base_url,
)
from subtitles.tools.translate.services.translator_factory import TranslatorFactory


def _make_response(status_code=200, json_data=None, text='', headers=None):
    def _json():
        if isinstance(json_data, Exception):
            raise json_data
        if json_data is None:
            raise ValueError('No JSON body')
        return json_data

    return SimpleNamespace(
        status_code=status_code,
        text=text or (json.dumps(json_data) if json_data is not None else ''),
        headers=headers or {},
        json=_json,
    )


def _service_kwargs(source_file, dest_file, video_path, from_lang='en', to_lang='spa', orig_to_lang='es'):
    return {
        'source_srt_file': str(source_file),
        'dest_srt_file': str(dest_file),
        'lang_obj': None,
        'to_lang': to_lang,
        'from_lang': from_lang,
        'media_type': 'episode',
        'video_path': str(video_path),
        'orig_to_lang': orig_to_lang,
        'forced': False,
        'hi': False,
        'sonarr_series_id': 10,
        'sonarr_episode_id': 20,
        'radarr_id': None,
    }


def test_libretranslate_config_defaults_and_factory_registration(tmp_path):
    assert settings.translator.libretranslate_url == 'http://localhost:5000'
    assert settings.translator.libretranslate_api_key == ''
    assert settings.translator.libretranslate_batch_size == 50

    assert 'libretranslate' in TranslatorFactory.SUPPORTED_TRANSLATORS
    assert TranslatorFactory.normalize_translator_type('libre_translate') == 'libretranslate'

    service = TranslatorFactory.create_translator(
        'libretranslate',
        **_service_kwargs(tmp_path / 'src.ass', tmp_path / 'dst.ass', tmp_path / 'ep.mkv'),
    )
    assert isinstance(service, LibreTranslateTranslatorService)
    assert translator_utils.format_provider_display_name('libretranslate') == 'LibreTranslate'
    assert translator_utils.get_translation_extension('/m/Ep.fr.ass', True, 'libretranslate') == '.ass'


def test_normalize_libretranslate_base_url_variants(monkeypatch, tmp_path):
    assert normalize_libretranslate_base_url('http://LibreTranslate:5000/') == 'http://LibreTranslate:5000'
    assert normalize_libretranslate_base_url('http://libretranslate:5000/translate') == 'http://libretranslate:5000'
    assert normalize_libretranslate_base_url('http://libretranslate:5000/languages/') == 'http://libretranslate:5000'
    assert normalize_libretranslate_base_url('https://lt.example.com/api/') == 'https://lt.example.com/api'

    get_calls = []
    post_calls = []
    monkeypatch.setattr(libretranslate_translator.requests, 'get', lambda *a, **kw: get_calls.append(a))
    monkeypatch.setattr(libretranslate_translator.requests, 'post', lambda *a, **kw: post_calls.append(a))

    source = tmp_path / 'ep.en.srt'
    source.write_text('1\n00:00:01,000 --> 00:00:02,000\nHello\n', encoding='utf-8')
    dest = tmp_path / 'ep.es.srt'
    video = tmp_path / 'ep.mkv'
    video.write_bytes(b'v')

    for invalid_url in ('', 'libretranslate:5000'):
        monkeypatch.setitem(settings.translator, 'libretranslate_url', invalid_url)
        svc = LibreTranslateTranslatorService(**_service_kwargs(source, dest, video))
        with pytest.raises(RuntimeError):
            svc.translate(job_id=1)

    assert get_calls == []
    assert post_calls == []
    assert not dest.exists()


def test_preflight_languages_unsupported_pair_fails_fast_without_post_or_retry(monkeypatch, tmp_path):
    video = tmp_path / 'ep.mkv'
    video.write_bytes(b'v')
    source = tmp_path / 'ep.fr.srt'
    source.write_text('1\n00:00:01,000 --> 00:00:02,000\nBonjour\n', encoding='utf-8')
    dest = tmp_path / 'ep.es.srt'

    monkeypatch.setitem(settings.translator, 'libretranslate_url', 'http://LibreTranslate:5000/')
    monkeypatch.setitem(settings.translator, 'libretranslate_api_key', '')
    monkeypatch.setitem(settings.translator, 'libretranslate_batch_size', 50)
    monkeypatch.setitem(settings.translator, 'translator_info', False)

    langs_payload = [
        {'code': 'en', 'targets': ['en', 'es']},
        {'code': 'es', 'targets': ['en', 'es']},
    ]
    post_calls = []
    sleeps = []

    monkeypatch.setattr(
        libretranslate_translator.requests,
        'get',
        lambda url, **kw: _make_response(200, langs_payload),
    )

    def _fake_post(url, json=None, headers=None, timeout=None):
        post_calls.append({'url': url, 'json': json, 'headers': headers})
        return _make_response(200, {'translatedText': ['Hola']})

    monkeypatch.setattr(libretranslate_translator.requests, 'post', _fake_post)
    monkeypatch.setattr(libretranslate_translator.time, 'sleep', lambda s: sleeps.append(s))
    monkeypatch.setattr(libretranslate_translator, 'history_log', lambda **kw: None)
    monkeypatch.setattr(libretranslate_translator.jobs_queue, 'update_job_progress', lambda **kw: None)

    svc_fr = LibreTranslateTranslatorService(
        **_service_kwargs(source, dest, video, from_lang='fr', to_lang='spa', orig_to_lang='es')
    )
    with pytest.raises(RuntimeError):
        svc_fr.translate(job_id=10)
    assert post_calls == []
    assert sleeps == []
    assert not dest.exists()

    # Auto target unsupported ('de') fails fast without POST /translate
    svc_auto_de = LibreTranslateTranslatorService(
        **_service_kwargs(source, dest, video, from_lang='auto', to_lang='deu', orig_to_lang='de')
    )
    with pytest.raises(RuntimeError):
        svc_auto_de.translate(job_id=11)
    assert post_calls == []
    assert sleeps == []

    # Auto -> supported target ('es') passes preflight and posts source='auto'
    svc_auto_es = LibreTranslateTranslatorService(
        **_service_kwargs(source, dest, video, from_lang='auto', to_lang='spa', orig_to_lang='es')
    )
    svc_auto_es.translate(job_id=12)
    assert len(post_calls) == 1
    assert post_calls[0]['url'] == 'http://LibreTranslate:5000/translate'
    assert post_calls[0]['json']['source'] == 'auto'
    assert post_calls[0]['json']['target'] == 'es'
    assert 'Hola' in dest.read_text(encoding='utf-8')


def test_translate_native_batch_ass_srt_preservation_optional_api_key_and_history(monkeypatch, tmp_path):
    video = tmp_path / 'Overgeared.S01E01.mkv'
    video.write_bytes(b'video')

    source_ass = tmp_path / 'Overgeared.S01E01.en.ass'
    subs_in = pysubs2.SSAFile()
    subs_in.styles['CustomSign'] = pysubs2.SSAStyle(fontname='Arial', fontsize=28)
    subs_in.append(pysubs2.SSAEvent(start=1000, end=2000, style='CustomSign', text='Hello team'))
    subs_in.append(pysubs2.SSAEvent(start=2100, end=2400, style='CustomSign', text='', type='Comment'))
    subs_in.append(pysubs2.SSAEvent(start=2500, end=3000, style='CustomSign', text='{\\p1}m 0 0 l 10 0{\\p0}'))
    subs_in.append(pysubs2.SSAEvent(start=3500, end=4500, style='CustomSign', text='Good luck'))
    subs_in.save(str(source_ass), encoding='utf-8')

    dest_ass = tmp_path / 'Overgeared.S01E01.es.ass'

    monkeypatch.setitem(settings.translator, 'libretranslate_url', 'http://libretranslate:5000')
    monkeypatch.setitem(settings.translator, 'libretranslate_api_key', '')
    monkeypatch.setitem(settings.translator, 'libretranslate_batch_size', 50)
    monkeypatch.setitem(settings.translator, 'translator_info', False)
    monkeypatch.setitem(settings.translator, 'default_score', 50)

    post_calls = []
    ep_history = []
    movie_history = []
    monkeypatch.setattr(libretranslate_translator, 'history_log', lambda **kw: ep_history.append(kw))
    monkeypatch.setattr(libretranslate_translator, 'history_log_movie', lambda **kw: movie_history.append(kw))
    monkeypatch.setattr(libretranslate_translator.jobs_queue, 'update_job_progress', lambda **kw: None)
    monkeypatch.setattr(
        libretranslate_translator.requests,
        'get',
        lambda *a, **kw: _make_response(200, [{'code': 'en', 'targets': ['es']}]),
    )

    def _fake_post(url, json=None, headers=None, timeout=None):
        post_calls.append(json)
        if json['q'] == ['Hello team', 'Good luck']:
            return _make_response(200, {'translatedText': ['Hola equipo', 'Buena suerte']})
        return _make_response(200, {'translatedText': ['Hola pelicula']})

    monkeypatch.setattr(libretranslate_translator.requests, 'post', _fake_post)

    svc_ep = LibreTranslateTranslatorService(
        **_service_kwargs(source_ass, dest_ass, video, from_lang='en', to_lang='spa', orig_to_lang='es')
    )
    out_ass = svc_ep.translate(job_id=20)
    assert out_ass == str(dest_ass)
    assert post_calls[0] == {
        'q': ['Hello team', 'Good luck'],
        'source': 'en',
        'target': 'es',
        'format': 'text',
    }
    assert 'api_key' not in post_calls[0]

    saved_ass = pysubs2.load(str(dest_ass), encoding='utf-8')
    assert 'CustomSign' in saved_ass.styles
    assert saved_ass[0].text == 'Hola equipo'
    assert saved_ass[1].is_comment
    assert saved_ass[2].is_drawing
    assert saved_ass[3].text == 'Buena suerte'

    assert len(ep_history) == 1
    assert ep_history[0]['result'].provider == 'libretranslate'

    # SRT movie with API key + translator_info=True
    source_srt = tmp_path / 'Movie.en.srt'
    source_srt.write_text('1\n00:00:01,000 --> 00:00:02,000\nHello movie\n', encoding='utf-8')
    dest_srt = tmp_path / 'Movie.es.srt'
    monkeypatch.setitem(settings.translator, 'libretranslate_api_key', 'lt-secret-key')
    monkeypatch.setitem(settings.translator, 'translator_info', True)

    mov_kwargs = _service_kwargs(source_srt, dest_srt, video, from_lang='en')
    mov_kwargs['media_type'] = 'movie'
    mov_kwargs['radarr_id'] = 77
    mov_kwargs['sonarr_series_id'] = None
    mov_kwargs['sonarr_episode_id'] = None

    svc_mov = LibreTranslateTranslatorService(**mov_kwargs)
    out_srt = svc_mov.translate(job_id=21)
    assert out_srt == str(dest_srt)
    assert post_calls[1]['api_key'] == 'lt-secret-key'
    srt_text = dest_srt.read_text(encoding='utf-8')
    assert 'Hola pelicula' in srt_text
    assert '# Subtitles translated with LibreTranslate #' in srt_text
    assert len(movie_history) == 1
    assert movie_history[0]['result'].provider == 'libretranslate'


def test_batch_length_mismatch_bisects_recursively_and_preserves_order(monkeypatch, tmp_path):
    video = tmp_path / 'Show.mkv'
    video.write_bytes(b'v')
    source = tmp_path / 'Show.en.srt'
    source.write_text(
        '1\n00:00:01,000 --> 00:00:02,000\nLine one\n\n'
        '2\n00:00:02,000 --> 00:00:03,000\nLine two\n\n'
        '3\n00:00:03,000 --> 00:00:04,000\nLine three\n\n'
        '4\n00:00:04,000 --> 00:00:05,000\nLine four\n',
        encoding='utf-8',
    )
    dest = tmp_path / 'Show.es.srt'

    monkeypatch.setitem(settings.translator, 'libretranslate_url', 'http://localhost:5000')
    monkeypatch.setitem(settings.translator, 'libretranslate_api_key', '')
    monkeypatch.setitem(settings.translator, 'libretranslate_batch_size', 4)
    monkeypatch.setitem(settings.translator, 'translator_info', False)
    monkeypatch.setattr(libretranslate_translator, 'history_log', lambda **kw: None)
    monkeypatch.setattr(libretranslate_translator.jobs_queue, 'update_job_progress', lambda **kw: None)
    monkeypatch.setattr(
        libretranslate_translator.requests,
        'get',
        lambda *a, **kw: _make_response(200, [{'code': 'en', 'targets': ['es']}]),
    )

    batches = []

    def _fake_post(url, json=None, headers=None, timeout=None):
        batches.append(list(json['q']))
        if len(json['q']) == 4:
            return _make_response(200, {'translatedText': ['solo-uno']})
        return _make_response(200, {'translatedText': [f'ES:{item}' for item in json['q']]})

    monkeypatch.setattr(libretranslate_translator.requests, 'post', _fake_post)

    svc = LibreTranslateTranslatorService(**_service_kwargs(source, dest, video))
    svc.translate(job_id=30)

    assert batches == [
        ['Line one', 'Line two', 'Line three', 'Line four'],
        ['Line one', 'Line two'],
        ['Line three', 'Line four'],
    ]
    text = dest.read_text(encoding='utf-8')
    for expected in ('ES:Line one', 'ES:Line two', 'ES:Line three', 'ES:Line four'):
        assert expected in text


def test_4xx_fails_fast_without_secret_leak_and_429_5xx_retry_without_partial_writes(
    monkeypatch, tmp_path, caplog
):
    video = tmp_path / 'Show.mkv'
    video.write_bytes(b'v')
    source = tmp_path / 'Show.fr.srt'
    source.write_text('1\n00:00:01,000 --> 00:00:02,000\nBonjour\n', encoding='utf-8')
    dest = tmp_path / 'Show.es.srt'

    secret_key = 'lt-secret-999'
    monkeypatch.setitem(settings.translator, 'libretranslate_url', 'http://localhost:5000')
    monkeypatch.setitem(settings.translator, 'libretranslate_api_key', secret_key)
    monkeypatch.setitem(settings.translator, 'libretranslate_batch_size', 50)
    monkeypatch.setitem(settings.translator, 'translator_info', False)
    monkeypatch.setattr(libretranslate_translator, 'history_log', lambda **kw: None)
    monkeypatch.setattr(libretranslate_translator.jobs_queue, 'update_job_progress', lambda **kw: None)

    sleeps = []
    monkeypatch.setattr(libretranslate_translator.time, 'sleep', lambda s: sleeps.append(s))
    monkeypatch.setattr(
        libretranslate_translator.requests,
        'get',
        lambda *a, **kw: _make_response(404, {'error': 'Not found'}),
    )

    for status in (400, 401):
        calls = []
        caplog.clear()
        caplog.set_level(logging.DEBUG)
        monkeypatch.setattr(
            libretranslate_translator.requests,
            'post',
            lambda *a, **kw: calls.append(1) or _make_response(
                status,
                {'error': f'fr is not supported (key {secret_key})'},
            ),
        )
        svc = LibreTranslateTranslatorService(**_service_kwargs(source, dest, video, from_lang='fr'))
        with pytest.raises(RuntimeError) as exc_info:
            svc.translate(job_id=40)

        assert len(calls) == 1
        assert sleeps == []
        assert secret_key not in str(exc_info.value)
        assert not dest.exists()
        for rec in caplog.records:
            assert secret_key not in rec.getMessage()

    # 429 retries honoring Retry-After and succeeds
    sleeps.clear()
    attempts = {'n': 0}

    def _retry_429(*a, **kw):
        attempts['n'] += 1
        if attempts['n'] == 1:
            return _make_response(429, {'error': 'Too many requests'}, headers={'Retry-After': '2'})
        return _make_response(200, {'translatedText': ['Hola']})

    monkeypatch.setattr(libretranslate_translator.requests, 'post', _retry_429)
    svc = LibreTranslateTranslatorService(**_service_kwargs(source, dest, video, from_lang='en'))
    svc.translate(job_id=41)
    assert attempts['n'] == 2
    assert sleeps == [2]
    assert 'Hola' in dest.read_text(encoding='utf-8')

    # Persistent 500 exhausts retries and leaves no partial output on disk
    dest.unlink()
    sleeps.clear()
    five_xx_calls = []
    monkeypatch.setattr(
        libretranslate_translator.requests,
        'post',
        lambda *a, **kw: five_xx_calls.append(1) or _make_response(500, {'error': 'Server error'}),
    )
    svc_500 = LibreTranslateTranslatorService(**_service_kwargs(source, dest, video, from_lang='en'))
    with pytest.raises(RuntimeError):
        svc_500.translate(job_id=42)

    assert len(five_xx_calls) == libretranslate_translator.MAX_LIBRETRANSLATE_RETRIES + 1
    assert len(sleeps) == libretranslate_translator.MAX_LIBRETRANSLATE_RETRIES
    assert not dest.exists()


def test_fallback_chain_libretranslate_google_to_openai_with_live_jobs_queue(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, 'init', SimpleNamespace(startTime=0))
    from api.subtitles import subtitles as subtitles_api

    video_path = tmp_path / 'Nia.Liston.S01E10.mkv'
    video_path.write_bytes(b'video')
    source_srt = tmp_path / 'Nia.Liston.S01E10.fr.srt'
    source_srt.write_text('1\n00:00:01,000 --> 00:00:02,000\nBonjour\n', encoding='utf-8')

    monkeypatch.setitem(settings.general, 'subfolder', 'current')
    monkeypatch.setitem(settings.translator, 'translator_type', 'libretranslate')
    monkeypatch.setitem(settings.translator, 'fallback_translators', ['google_translate', 'openai_compatible'])
    monkeypatch.setitem(settings.translator, 'libretranslate_url', 'http://libretranslate:5000')
    monkeypatch.setitem(settings.translator, 'libretranslate_api_key', '')
    monkeypatch.setitem(settings.translator, 'libretranslate_batch_size', 50)
    monkeypatch.setitem(settings.translator, 'openai_base_url', 'https://opencode.ai/inference/openai/v1')
    monkeypatch.setitem(settings.translator, 'openai_api_key', 'zen-secret')
    monkeypatch.setitem(settings.translator, 'openai_model', 'deepseek-v4.1-flash-free')
    monkeypatch.setitem(settings.translator, 'openai_batch_size', 100)
    monkeypatch.setitem(settings.translator, 'translator_info', False)
    monkeypatch.setitem(settings.translator, 'default_score', 50)

    lt_post_calls = []

    monkeypatch.setattr(
        libretranslate_translator.requests,
        'get',
        lambda url, **kw: _make_response(
            200,
            [{'code': 'en', 'targets': ['en', 'es']}, {'code': 'es', 'targets': ['en', 'es']}],
        ),
    )
    monkeypatch.setattr(
        google_translator.GoogleTranslatorService,
        '_translate_text',
        lambda self, text, job_id=None: (_ for _ in ()).throw(google_translator.RequestError('302 google sorry')),
    )

    monkeypatch.setattr(openai_compatible_translator, '_validate_endpoint_url', lambda url: None)

    def _dispatch_post(url, *a, **kw):
        if 'libretranslate' in str(url):
            lt_post_calls.append(url)
            return _make_response(400, {'error': 'should not be called'})
        resp = _make_response(
            200,
            {'choices': [{'finish_reason': 'stop', 'message': {'content': '[{"id": 1, "text": "Hola"}]'}}]},
        )
        resp.raise_for_status = lambda: None
        return resp

    monkeypatch.setattr(openai_compatible_translator.requests, 'post', _dispatch_post)

    recorded_history = []
    hook_calls = []
    postprocess_calls = []
    job_names = []
    monkeypatch.setattr(openai_compatible_translator, 'history_log', lambda **kw: recorded_history.append(kw))
    monkeypatch.setattr(translate_main, 'run_post_translation_hook', lambda **kw: hook_calls.append(kw))
    monkeypatch.setattr(subtitles_api, 'postprocess_subtitles', lambda *a: postprocess_calls.append(a))
    monkeypatch.setattr(translate_main.jobs_queue, 'update_job_name', lambda **kw: job_names.append(kw))
    monkeypatch.setattr(translate_main.jobs_queue, 'update_job_progress', lambda **kw: None)
    monkeypatch.setattr(libretranslate_translator.jobs_queue, 'update_job_progress', lambda **kw: None)
    monkeypatch.setattr(google_translator.jobs_queue, 'update_job_progress', lambda **kw: None)
    monkeypatch.setattr(openai_compatible_translator.jobs_queue, 'update_job_progress', lambda **kw: None)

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
        job_id=606,
    )

    expected_dest = str(tmp_path / 'Nia.Liston.S01E10.Translated.es.srt')
    assert dest == expected_dest
    assert lt_post_calls == []
    assert 'Hola' in (tmp_path / 'Nia.Liston.S01E10.Translated.es.srt').read_text(encoding='utf-8')
    assert [item['new_job_name'] for item in job_names] == [
        'Nia Liston - The Merciless Maiden 1:10 fr->es (LibreTranslate)',
        'Nia Liston - The Merciless Maiden 1:10 fr->es (Google Translate)',
        'Nia Liston - The Merciless Maiden 1:10 fr->es (OpenAI Compatible)',
        'Nia Liston - The Merciless Maiden 1:10 fr->es (OpenAI Compatible)',
    ]
    assert len(recorded_history) == 1
    assert recorded_history[0]['result'].provider == 'openai_compatible'
    assert len(hook_calls) == 1
    assert hook_calls[0]['translator_type'] == 'openai_compatible'
    assert len(postprocess_calls) == 1


def test_multiline_srt_normalizes_ass_newlines_without_sending_literal_backslash_n(monkeypatch, tmp_path):
    video = tmp_path / 'Candy Candy - S01E113.mkv'
    video.write_bytes(b'v')
    source_srt = tmp_path / 'Candy Candy - S01E113.en.srt'
    source_srt.write_text(
        '1\n00:00:01,000 --> 00:00:03,000\n'
        'Neil passed himself as Terry\nand lured Candy in a villa.\n\n'
        '2\n00:00:04,000 --> 00:00:06,000\n'
        'The real Terry came to Chicago and\nlooked secretly at a happy Candy.\n',
        encoding='utf-8',
    )
    dest_srt = tmp_path / 'Candy Candy - S01E113.es.srt'

    monkeypatch.setitem(settings.translator, 'libretranslate_url', 'http://libretranslate:5000')
    monkeypatch.setitem(settings.translator, 'libretranslate_api_key', '')
    monkeypatch.setitem(settings.translator, 'libretranslate_batch_size', 50)
    monkeypatch.setitem(settings.translator, 'translator_info', False)
    monkeypatch.setattr(libretranslate_translator, 'history_log', lambda **kw: None)
    monkeypatch.setattr(libretranslate_translator.jobs_queue, 'update_job_progress', lambda **kw: None)
    monkeypatch.setattr(
        libretranslate_translator.requests,
        'get',
        lambda *a, **kw: _make_response(200, [{'code': 'en', 'targets': ['es']}]),
    )

    captured_q = []

    def _fake_post(url, json=None, headers=None, timeout=None):
        captured_q.extend(json['q'])
        return _make_response(
            200,
            {
                'translatedText': [
                    'Neil se hizo pasar por Terry\ny atrajo a Candy a una villa.',
                    'El verdadero Terry vino a Chicago y\nmiro en secreto a una feliz Candy.',
                ]
            },
        )

    monkeypatch.setattr(libretranslate_translator.requests, 'post', _fake_post)

    svc = LibreTranslateTranslatorService(**_service_kwargs(source_srt, dest_srt, video))
    svc.translate(job_id=70)

    assert captured_q == [
        'Neil passed himself as Terry\nand lured Candy in a villa.',
        'The real Terry came to Chicago and\nlooked secretly at a happy Candy.',
    ]
    for sent in captured_q:
        assert '\\N' not in sent
        assert '\\n' not in sent

    raw_saved = dest_srt.read_text(encoding='utf-8')
    assert '\\N' not in raw_saved
    assert "'N" not in raw_saved
    reloaded = pysubs2.load(str(dest_srt), encoding='utf-8')
    assert reloaded[0].plaintext == 'Neil se hizo pasar por Terry\ny atrajo a Candy a una villa.'
    assert reloaded[1].plaintext == 'El verdadero Terry vino a Chicago y\nmiro en secreto a una feliz Candy.'


def test_ass_inline_override_tags_and_newlines_are_preserved_without_sending_raw_tags(monkeypatch, tmp_path):
    video = tmp_path / 'Anime.S01E01.mkv'
    video.write_bytes(b'v')
    source_ass = tmp_path / 'Anime.S01E01.en.ass'
    subs_in = pysubs2.SSAFile()
    subs_in.append(pysubs2.SSAEvent(start=1000, end=2000, text='{\\i1}Hello\\Nworld{\\i0}'))
    subs_in.append(pysubs2.SSAEvent(start=2500, end=4000, text='{\\an8}Sign\\N{\\c&H00FF00&}Subtitle'))
    subs_in.save(str(source_ass), encoding='utf-8')
    dest_ass = tmp_path / 'Anime.S01E01.es.ass'

    monkeypatch.setitem(settings.translator, 'libretranslate_url', 'http://libretranslate:5000')
    monkeypatch.setitem(settings.translator, 'libretranslate_api_key', '')
    monkeypatch.setitem(settings.translator, 'libretranslate_batch_size', 50)
    monkeypatch.setitem(settings.translator, 'translator_info', False)
    monkeypatch.setattr(libretranslate_translator, 'history_log', lambda **kw: None)
    monkeypatch.setattr(libretranslate_translator.jobs_queue, 'update_job_progress', lambda **kw: None)
    monkeypatch.setattr(
        libretranslate_translator.requests,
        'get',
        lambda *a, **kw: _make_response(200, [{'code': 'en', 'targets': ['es']}]),
    )

    captured_q = []

    def _fake_post(url, json=None, headers=None, timeout=None):
        captured_q.extend(json['q'])
        return _make_response(200, {'translatedText': ['Hola\nmundo', 'Cartel', 'Subtitulo']})

    monkeypatch.setattr(libretranslate_translator.requests, 'post', _fake_post)

    svc = LibreTranslateTranslatorService(**_service_kwargs(source_ass, dest_ass, video))
    svc.translate(job_id=71)

    assert captured_q == ['Hello\nworld', 'Sign', 'Subtitle']
    for sent in captured_q:
        assert '{\\' not in sent
        assert '\\N' not in sent

    saved = pysubs2.load(str(dest_ass), encoding='utf-8')
    assert saved[0].text == '{\\i1}Hola\\Nmundo{\\i0}'
    assert saved[1].text == '{\\an8}Cartel\\N{\\c&H00FF00&}Subtitulo'
