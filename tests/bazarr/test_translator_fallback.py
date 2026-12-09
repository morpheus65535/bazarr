# coding=utf-8

import json
import logging
import os
import sys
from types import SimpleNamespace

import pytest

from app import config
from app.config import settings
from app.database import TableMovies, database, delete, insert
from subtitles.tools.translate import auto_translate, main as translate_main
from subtitles.tools.translate.core import translator_utils
from subtitles.tools.translate.services import gemini_translator, google_translator, lingarr_translator
from subtitles.tools.translate.services.translator_factory import TranslatorFactory


def test_fallback_translators_config_default_and_save_settings_preserves_list(monkeypatch):
    assert hasattr(settings.translator, 'fallback_translators')
    assert settings.translator.fallback_translators == []
    assert 'fallback_translators' in config.array_keys

    original = list(settings.translator.fallback_translators)
    monkeypatch.setattr(config, 'write_config', lambda: None)
    try:
        config.save_settings([('settings-translator-fallback_translators', ['google_translate', 'gemini'])])
        assert settings.translator.fallback_translators == ['google_translate', 'gemini']
        assert isinstance(settings.translator.fallback_translators, list)

        config.save_settings([('settings-translator-fallback_translators', [''])])
        assert settings.translator.fallback_translators == []
    finally:
        settings.translator.fallback_translators = original


def test_resolve_translator_chain_deduplicates_and_normalizes_legacy_google(monkeypatch):
    assert translate_main.resolve_translator_chain(
        primary='lingarr',
        fallbacks=['google', 'lingarr', 'gemini', 'google_translate', '', '  '],
    ) == ['lingarr', 'google_translate', 'gemini']
    assert translate_main.resolve_translator_chain(primary='', fallbacks=[]) == ['google_translate']

    monkeypatch.setitem(settings.translator, 'translator_type', 'google')
    monkeypatch.setitem(settings.translator, 'fallback_translators', [])
    assert translate_main.resolve_translator_chain() == ['google_translate']
    assert TranslatorFactory.normalize_translator_type('google') == 'google_translate'


def test_translate_subtitles_file_falls_back_from_lingarr_to_google_translate_with_logs_hook_and_history(
    monkeypatch, tmp_path, caplog
):
    monkeypatch.setitem(sys.modules, 'init', SimpleNamespace(startTime=0))
    from api.subtitles import subtitles as subtitles_api

    video_path = tmp_path / 'Episode.S01E01.mkv'
    video_path.write_bytes(b'video')
    source_srt = tmp_path / 'Episode.S01E01.en.srt'
    source_srt.write_text('1\n00:00:01,000 --> 00:00:02,000\nHello world\n', encoding='utf-8')

    monkeypatch.setitem(settings.general, 'subfolder', 'current')
    monkeypatch.setitem(settings.translator, 'translator_type', 'lingarr')
    monkeypatch.setitem(settings.translator, 'fallback_translators', ['google_translate'])
    monkeypatch.setitem(settings.translator, 'lingarr_url', 'http://lingarr:9876')
    monkeypatch.setitem(settings.translator, 'lingarr_token', '')
    monkeypatch.setitem(settings.translator, 'translator_info', False)
    monkeypatch.setitem(settings.translator, 'default_score', 50)

    monkeypatch.setattr(lingarr_translator, 'get_title', lambda **_kw: 'Episode')
    monkeypatch.setattr(
        lingarr_translator.requests,
        'post',
        lambda *a, **kw: SimpleNamespace(status_code=400, text='Unsupported language pair'),
    )
    monkeypatch.setattr(
        google_translator.GoogleTranslatorService,
        '_translate_text',
        lambda self, text, job_id=None: 'Hola mundo',
    )

    recorded_history = []
    monkeypatch.setattr(
        google_translator,
        'history_log',
        lambda **kw: recorded_history.append(kw),
    )

    hook_calls = []
    postprocess_calls = []
    job_names = []
    monkeypatch.setattr(translate_main, 'run_post_translation_hook', lambda **kw: hook_calls.append(kw))
    monkeypatch.setattr(subtitles_api, 'postprocess_subtitles', lambda *a: postprocess_calls.append(a))
    monkeypatch.setattr(translate_main.jobs_queue, 'update_job_name', lambda **kw: job_names.append(kw))
    monkeypatch.setattr(translate_main.jobs_queue, 'update_job_progress', lambda **kw: None)
    monkeypatch.setattr(lingarr_translator.jobs_queue, 'update_job_progress', lambda **kw: None)
    monkeypatch.setattr(google_translator.jobs_queue, 'update_job_progress', lambda **kw: None)

    metadata = SimpleNamespace(seriesTitle='Episode', season=1, episode=1, path=str(video_path))
    caplog.set_level(logging.INFO)
    dest = translate_main.translate_subtitles_file(
        video_path=str(video_path),
        source_srt_file=str(source_srt),
        from_lang='en',
        to_lang='es',
        forced=False,
        hi=False,
        media_type='episode',
        sonarr_series_id=10,
        sonarr_episode_id=20,
        radarr_id=None,
        metadata=metadata,
        original_format=False,
        job_id=101,
    )

    expected_dest = str(tmp_path / 'Episode.S01E01.Translated.es.srt')
    assert dest == expected_dest
    assert os.path.isfile(dest)
    assert 'Hola mundo' in (tmp_path / 'Episode.S01E01.Translated.es.srt').read_text(encoding='utf-8')

    assert len(recorded_history) == 1
    assert recorded_history[0]['result'].provider == 'google_translate'
    assert translator_utils.create_process_result(
        'msg', str(video_path), 'es', False, False, expected_dest, 'episode', provider='lingarr'
    ).provider == 'lingarr'
    assert translator_utils.create_process_result(
        'msg', str(video_path), 'es', False, False, expected_dest, 'movie', provider='gemini'
    ).provider == 'gemini'

    assert len(hook_calls) == 1
    assert hook_calls[0]['translator_type'] == 'google_translate'
    assert hook_calls[0]['dest_srt_file'] == expected_dest
    assert len(postprocess_calls) == 1
    assert any('Google Translate' in item.get('new_job_name', '') for item in job_names)
    assert any(
        rec.levelno == logging.WARNING and 'lingarr' in rec.message and 'google_translate' in rec.message
        for rec in caplog.records
    )
    assert any(
        rec.levelno == logging.INFO and 'google_translate' in rec.message
        for rec in caplog.records
    )


def test_failed_primary_cleans_up_partial_output_file_before_fallback(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, 'init', SimpleNamespace(startTime=0))
    from api.subtitles import subtitles as subtitles_api

    video_path = tmp_path / 'Movie.mkv'
    video_path.write_bytes(b'video')
    source_ass = tmp_path / 'Movie.en.ass'
    source_ass.write_text(
        '[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
        'Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,Hello\n',
        encoding='utf-8',
    )

    monkeypatch.setitem(settings.general, 'subfolder', 'current')
    monkeypatch.setitem(settings.translator, 'translator_type', 'lingarr')
    monkeypatch.setitem(settings.translator, 'fallback_translators', ['gemini'])
    monkeypatch.setattr(translate_main, 'run_post_translation_hook', lambda **_kw: None)
    monkeypatch.setattr(subtitles_api, 'postprocess_subtitles', lambda *_a: None)
    monkeypatch.setattr(translate_main.jobs_queue, 'update_job_name', lambda **_kw: None)

    class CorruptLingarr:
        def __init__(self, dest_srt_file, **_kw):
            self.dest_srt_file = dest_srt_file

        def translate(self, job_id=None):
            with open(self.dest_srt_file, 'w', encoding='utf-8') as f:
                f.write('corrupt partial output')
            raise RuntimeError('lingarr died mid-write')

    class CleanGemini:
        def __init__(self, dest_srt_file, **_kw):
            self.dest_srt_file = dest_srt_file

        def translate(self, job_id=None):
            with open(self.dest_srt_file, 'w', encoding='utf-8') as f:
                f.write('1\n00:00:01,000 --> 00:00:02,000\nHola limpio\n')
            return self.dest_srt_file

    def fake_create_translator(translator_type, **kw):
        if translator_type == 'lingarr':
            return CorruptLingarr(**kw)
        return CleanGemini(**kw)

    monkeypatch.setattr(translate_main.TranslatorFactory, 'create_translator', fake_create_translator)

    out = translate_main.translate_subtitles_file(
        video_path=str(video_path),
        source_srt_file=str(source_ass),
        from_lang='en',
        to_lang='es',
        forced=False,
        hi=False,
        media_type='movie',
        sonarr_series_id=None,
        sonarr_episode_id=None,
        radarr_id=42,
        metadata=None,
        original_format=True,
        job_id=102,
    )

    assert not (tmp_path / 'Movie.Translated.es.ass').exists()
    assert out == str(tmp_path / 'Movie.Translated.es.srt')
    assert 'Hola limpio' in (tmp_path / 'Movie.Translated.es.srt').read_text(encoding='utf-8')


def test_fallback_to_gemini_recomputes_srt_extension_and_converts_ass_input(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, 'init', SimpleNamespace(startTime=0))
    from api.subtitles import subtitles as subtitles_api

    video_path = tmp_path / 'Show.mkv'
    video_path.write_bytes(b'video')
    source_ass = tmp_path / 'Show.en.ass'
    source_ass.write_text(
        '[Script Info]\nScriptType: v4.00+\n\n[V4+ Styles]\n'
        'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, '
        'Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, '
        'Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n'
        'Style: Default,Arial,20,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,2,2,10,10,10,1\n\n'
        '[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
        'Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,Hello ASS\n',
        encoding='utf-8',
    )

    monkeypatch.setitem(settings.general, 'subfolder', 'current')
    monkeypatch.setitem(settings.translator, 'translator_type', 'lingarr')
    monkeypatch.setitem(settings.translator, 'fallback_translators', ['gemini'])
    monkeypatch.setitem(settings.translator, 'lingarr_url', 'http://lingarr:9876')
    monkeypatch.setitem(settings.translator, 'lingarr_token', '')
    monkeypatch.setitem(settings.translator, 'gemini_keys', ['gem-key-1'])
    monkeypatch.setitem(settings.translator, 'gemini_model', 'gemini-2.0-flash')
    monkeypatch.setitem(settings.translator, 'gemini_batch_size', 50)
    monkeypatch.setitem(settings.translator, 'translator_info', False)
    monkeypatch.setitem(settings.translator, 'default_score', 50)

    monkeypatch.setattr(lingarr_translator, 'get_title', lambda **_kw: 'Show')
    monkeypatch.setattr(
        lingarr_translator.requests,
        'post',
        lambda *a, **kw: SimpleNamespace(status_code=400, text='Unsupported pair'),
    )
    monkeypatch.setattr(lingarr_translator.jobs_queue, 'update_job_progress', lambda **_kw: None)
    monkeypatch.setattr(gemini_translator.jobs_queue, 'update_job_progress', lambda **_kw: None)
    monkeypatch.setattr(gemini_translator, 'get_description', lambda *a, **kw: 'Show description')

    gemini_payload = {
        'candidates': [
            {
                'content': {
                    'parts': [{'text': json.dumps([{'index': '0', 'content': 'Hola ASS'}])}]
                }
            }
        ]
    }
    monkeypatch.setattr(
        gemini_translator.requests,
        'request',
        lambda *a, **kw: SimpleNamespace(
            status_code=200,
            text=json.dumps(gemini_payload),
            raise_for_status=lambda: None,
        ),
    )

    history_calls = []
    monkeypatch.setattr(gemini_translator, 'history_log_movie', lambda **kw: history_calls.append(kw))
    monkeypatch.setattr(translate_main, 'run_post_translation_hook', lambda **_kw: None)
    monkeypatch.setattr(subtitles_api, 'postprocess_subtitles', lambda *_a: None)
    monkeypatch.setattr(translate_main.jobs_queue, 'update_job_name', lambda **_kw: None)

    out = translate_main.translate_subtitles_file(
        video_path=str(video_path),
        source_srt_file=str(source_ass),
        from_lang='en',
        to_lang='es',
        forced=False,
        hi=False,
        media_type='movie',
        sonarr_series_id=None,
        sonarr_episode_id=None,
        radarr_id=43,
        metadata=None,
        original_format=True,
        job_id=103,
    )

    assert out == str(tmp_path / 'Show.Translated.es.srt')
    assert os.path.isfile(out)
    assert 'Hola ASS' in (tmp_path / 'Show.Translated.es.srt').read_text(encoding='utf-8')
    assert len(history_calls) == 1
    assert history_calls[0]['result'].provider == 'gemini'


def test_gemini_missing_keys_and_rate_limited_raise_runtime_error_to_trigger_fallback(tmp_path, monkeypatch):
    src = tmp_path / 'ep.en.srt'
    src.write_text('1\n00:00:01,000 --> 00:00:02,000\nHello\n', encoding='utf-8')
    dest = tmp_path / 'ep.es.srt'

    monkeypatch.setitem(settings.translator, 'gemini_keys', [])
    monkeypatch.setitem(settings.translator, 'gemini_model', 'gemini-2.0-flash')
    monkeypatch.setitem(settings.translator, 'gemini_batch_size', 50)
    monkeypatch.setattr(gemini_translator.jobs_queue, 'update_job_progress', lambda **_kw: None)

    svc = gemini_translator.GeminiTranslatorService(
        source_srt_file=str(src),
        dest_srt_file=str(dest),
        to_lang='spa',
        media_type='movie',
        sonarr_series_id=None,
        sonarr_episode_id=None,
        radarr_id=1,
        forced=False,
        hi=False,
        video_path=str(tmp_path / 'ep.mkv'),
        from_lang='en',
        orig_to_lang='es',
    )
    with pytest.raises(ValueError, match='API key'):
        svc.translate(job_id=104)

    monkeypatch.setitem(settings.translator, 'gemini_keys', ['gem-key-1'])
    monkeypatch.setattr(svc, '_select_next_api_key', lambda: None)
    with pytest.raises(RuntimeError, match='rate limited'):
        svc.translate(job_id=105)


def test_translate_subtitles_file_raises_aggregated_error_when_all_providers_fail(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, 'init', SimpleNamespace(startTime=0))
    from api.subtitles import subtitles as subtitles_api

    video_path = tmp_path / 'Movie.mkv'
    video_path.write_bytes(b'video')
    source_srt = tmp_path / 'Movie.en.srt'
    source_srt.write_text('1\n00:00:01,000 --> 00:00:02,000\nHello\n', encoding='utf-8')

    monkeypatch.setitem(settings.general, 'subfolder', 'current')
    monkeypatch.setitem(settings.translator, 'translator_type', 'lingarr')
    monkeypatch.setitem(settings.translator, 'fallback_translators', ['google_translate'])

    class BrokenProvider:
        def __init__(self, name):
            self.name = name

        def translate(self, job_id=None):
            if self.name == 'lingarr':
                raise RuntimeError('boom-1')
            raise RuntimeError('boom-2')

    hook_calls = []
    postprocess_calls = []
    monkeypatch.setattr(
        translate_main.TranslatorFactory,
        'create_translator',
        lambda provider, **_kw: BrokenProvider(provider),
    )
    monkeypatch.setattr(translate_main, 'run_post_translation_hook', lambda **_kw: hook_calls.append(True))
    monkeypatch.setattr(subtitles_api, 'postprocess_subtitles', lambda *_a: postprocess_calls.append(True))
    monkeypatch.setattr(translate_main.jobs_queue, 'update_job_name', lambda **_kw: None)

    with pytest.raises(RuntimeError) as exc_info:
        translate_main.translate_subtitles_file(
            video_path=str(video_path),
            source_srt_file=str(source_srt),
            from_lang='en',
            to_lang='es',
            forced=False,
            hi=False,
            media_type='movie',
            sonarr_series_id=None,
            sonarr_episode_id=None,
            radarr_id=44,
            metadata=None,
            original_format=False,
            job_id=106,
        )

    msg = str(exc_info.value)
    assert 'lingarr' in msg and 'boom-1' in msg
    assert 'google_translate' in msg and 'boom-2' in msg
    assert hook_calls == []
    assert postprocess_calls == []


def test_auto_translate_media_inherits_translator_fallback_chain(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, 'init', SimpleNamespace(startTime=0))
    from api.subtitles import subtitles as subtitles_api
    from subtitles.tools.translate.core import post_translation

    radarr_id = 92099
    video_path = tmp_path / 'Movie (2026).mkv'
    video_path.write_bytes(b'video')
    source_srt = tmp_path / 'Movie (2026).en.srt'
    source_srt.write_text('1\n00:00:01,000 --> 00:00:02,000\nHello auto\n', encoding='utf-8')

    database.execute(delete(TableMovies).where(TableMovies.radarrId == radarr_id))
    database.execute(
        insert(TableMovies).values(
            radarrId=radarr_id,
            movie_file_id=699,
            title='Auto Fallback Movie',
            path=str(video_path),
            tmdbId=920999,
            imdbId='tt9209999',
            year='2026',
            audio_language="['English']",
        )
    )

    try:
        monkeypatch.setitem(settings.general, 'subfolder', 'current')
        monkeypatch.setitem(settings.general, 'chmod_enabled', False)
        monkeypatch.setitem(settings.translator, 'translator_type', 'lingarr')
        monkeypatch.setitem(settings.translator, 'fallback_translators', ['google_translate'])
        monkeypatch.setitem(settings.translator, 'auto_translate_pairs', ['en:es'])
        monkeypatch.setitem(settings.translator, 'auto_translate_manual_enabled', True)
        monkeypatch.setitem(settings.translator, 'auto_translate_original_format', True)
        monkeypatch.setitem(settings.translator, 'lingarr_url', 'http://lingarr:9876')
        monkeypatch.setitem(settings.translator, 'lingarr_token', '')
        monkeypatch.setitem(settings.translator, 'translator_info', False)
        monkeypatch.setitem(settings.translator, 'default_score', 50)
        monkeypatch.setitem(settings.translator, 'use_postprocessing', False)

        monkeypatch.setattr(lingarr_translator, 'get_title', lambda **_kw: 'Auto Fallback Movie')
        monkeypatch.setattr(
            lingarr_translator.requests,
            'post',
            lambda *a, **kw: SimpleNamespace(status_code=400, text='Pair not available'),
        )
        monkeypatch.setattr(
            google_translator.GoogleTranslatorService,
            '_translate_text',
            lambda self, text, job_id=None: 'Hola auto',
        )

        history_calls = []
        hook_calls = []
        monkeypatch.setattr(google_translator, 'history_log_movie', lambda **kw: history_calls.append(kw))
        monkeypatch.setattr(translate_main, 'run_post_translation_hook', lambda **kw: hook_calls.append(kw))
        monkeypatch.setattr(subtitles_api, 'postprocess_subtitles', lambda *_a: None)
        monkeypatch.setattr(translate_main.jobs_queue, 'update_job_name', lambda **_kw: None)
        monkeypatch.setattr(auto_translate.jobs_queue, 'update_job_name', lambda **_kw: None)
        monkeypatch.setattr(auto_translate.jobs_queue, 'update_job_progress', lambda **_kw: None)
        monkeypatch.setattr(lingarr_translator.jobs_queue, 'update_job_progress', lambda **_kw: None)
        monkeypatch.setattr(google_translator.jobs_queue, 'update_job_progress', lambda **_kw: None)
        monkeypatch.setattr(post_translation, 'set_chmod', lambda subtitles_path: None)
        monkeypatch.setattr(auto_translate, 'get_subtitles', lambda **_kw: [])

        produced = auto_translate.auto_translate_media(
            media_type='movie',
            media_id=radarr_id,
            trigger='manual',
            job_id=209,
        )

        expected_dest = str(tmp_path / 'Movie (2026).Translated.es.srt')
        assert produced == [expected_dest]
        assert os.path.isfile(expected_dest)
        assert len(history_calls) == 1
        assert history_calls[0]['result'].provider == 'google_translate'
        assert len(hook_calls) == 1
        assert hook_calls[0]['translator_type'] == 'google_translate'
    finally:
        database.execute(delete(TableMovies).where(TableMovies.radarrId == radarr_id))
