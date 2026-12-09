# coding=utf-8

import os
import sys
from types import SimpleNamespace

from app.config import settings
from app.database import TableEpisodes, TableMovies, TableShows, database, delete, insert
from subtitles.tools.translate import auto_translate, main as translate_main
from subtitles.tools.translate.core import translator_utils
from subtitles.tools.translate.services import google_translator, lingarr_translator


def test_format_translation_job_name_episode_and_movie_and_db_lookup(tmp_path):
    show_id = 94001
    ep_id = 94002
    movie_id = 94010
    video_ep = tmp_path / 'Nia.Liston.S01E10.mkv'
    video_mov = tmp_path / 'Inception.2010.mkv'

    database.execute(delete(TableEpisodes).where(TableEpisodes.sonarrEpisodeId == ep_id))
    database.execute(delete(TableShows).where(TableShows.sonarrSeriesId == show_id))
    database.execute(delete(TableMovies).where(TableMovies.radarrId == movie_id))

    try:
        database.execute(
            insert(TableShows).values(
                sonarrSeriesId=show_id,
                title='Nia Liston - The Merciless Maiden',
                path=str(tmp_path),
                tvdbId=940001,
                imdbId='tt9400001',
                year='2026',
                audio_language="['Japanese']",
            )
        )
        database.execute(
            insert(TableEpisodes).values(
                sonarrEpisodeId=ep_id,
                sonarrSeriesId=show_id,
                episode_file_id=701,
                path=str(video_ep),
                season=1,
                episode=10,
                title='Racing Her Highness and the Dog',
                monitored='True',
            )
        )
        database.execute(
            insert(TableMovies).values(
                radarrId=movie_id,
                movie_file_id=702,
                title='Inception',
                path=str(video_mov),
                tmdbId=940010,
                imdbId='tt9400010',
                year='2010',
                audio_language="['English']",
            )
        )

        # From metadata directly
        ep_name = translator_utils.format_translation_job_name(
            media_type='episode',
            from_lang='fr',
            to_lang='es',
            provider='google_translate',
            metadata=SimpleNamespace(seriesTitle='Nia Liston - The Merciless Maiden', season=1, episode=10),
        )
        assert ep_name == 'Nia Liston - The Merciless Maiden 1:10 fr->es (Google Translate)'

        mov_name = translator_utils.format_translation_job_name(
            media_type='movie',
            from_lang='en',
            to_lang='es',
            provider='lingarr',
            metadata=SimpleNamespace(title='Inception'),
        )
        assert mov_name == 'Inception en->es (Lingarr)'

        # Missing metadata (such as api/subtitles/subtitles.py query) falls back to DB
        ep_from_db = translator_utils.format_translation_job_name(
            media_type='episode',
            from_lang='fr',
            to_lang='es',
            provider='gemini',
            metadata=SimpleNamespace(path=str(video_ep), sonarrSeriesId=show_id, season=1, episode=10),
            sonarr_series_id=show_id,
            sonarr_episode_id=ep_id,
        )
        assert ep_from_db == 'Nia Liston - The Merciless Maiden 1:10 fr->es (Gemini)'

        mov_from_db = translator_utils.format_translation_job_name(
            media_type='movie',
            from_lang='en',
            to_lang='es',
            provider='google_translate',
            metadata=SimpleNamespace(path=str(video_mov)),
            radarr_id=movie_id,
        )
        assert mov_from_db == 'Inception en->es (Google Translate)'

        # Missing metadata & missing DB falls back safely to video filename stem
        fallback_name = translator_utils.format_translation_job_name(
            media_type='movie',
            from_lang='auto',
            to_lang='es',
            provider='google_translate',
            metadata=None,
            radarr_id=9999999,
            video_path='/movies/Fallback Video.mkv',
        )
        assert fallback_name == 'Fallback Video auto->es (Google Translate)'
    finally:
        database.execute(delete(TableEpisodes).where(TableEpisodes.sonarrEpisodeId == ep_id))
        database.execute(delete(TableShows).where(TableShows.sonarrSeriesId == show_id))
        database.execute(delete(TableMovies).where(TableMovies.radarrId == movie_id))


def test_translate_subtitles_file_updates_job_name_live_across_fallback_providers(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, 'init', SimpleNamespace(startTime=0))
    from api.subtitles import subtitles as subtitles_api

    video_path = tmp_path / 'Nia.Liston.S01E10.mkv'
    video_path.write_bytes(b'video')
    source_srt = tmp_path / 'Nia.Liston.S01E10.fr.srt'
    source_srt.write_text('1\n00:00:01,000 --> 00:00:02,000\nBonjour\n', encoding='utf-8')

    monkeypatch.setitem(settings.general, 'subfolder', 'current')
    monkeypatch.setitem(settings.translator, 'translator_type', 'lingarr')
    monkeypatch.setitem(settings.translator, 'fallback_translators', ['google_translate'])

    events = []

    class RecordingLingarr:
        def __init__(self, **_kw):
            pass

        def translate(self, job_id=None):
            events.append(('run', 'lingarr'))
            raise RuntimeError('fr not supported')

    class RecordingGoogle:
        def __init__(self, dest_srt_file, **_kw):
            self.dest_srt_file = dest_srt_file

        def translate(self, job_id=None):
            events.append(('run', 'google_translate'))
            with open(self.dest_srt_file, 'w', encoding='utf-8') as f:
                f.write('1\n00:00:01,000 --> 00:00:02,000\nHola\n')
            return self.dest_srt_file

    def fake_create(provider, **kw):
        return RecordingLingarr(**kw) if provider == 'lingarr' else RecordingGoogle(**kw)

    monkeypatch.setattr(translate_main.TranslatorFactory, 'create_translator', fake_create)
    monkeypatch.setattr(
        translate_main.jobs_queue,
        'update_job_name',
        lambda job_id=None, new_job_name=None, **_kw: events.append(('name', new_job_name)),
    )
    monkeypatch.setattr(translate_main, 'run_post_translation_hook', lambda **_kw: None)
    monkeypatch.setattr(subtitles_api, 'postprocess_subtitles', lambda *_a: None)

    metadata = SimpleNamespace(seriesTitle='Nia Liston - The Merciless Maiden', season=1, episode=10)
    translate_main.translate_subtitles_file(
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
        job_id=77,
    )

    assert events == [
        ('name', 'Nia Liston - The Merciless Maiden 1:10 fr->es (Lingarr)'),
        ('run', 'lingarr'),
        ('name', 'Nia Liston - The Merciless Maiden 1:10 fr->es (Google Translate)'),
        ('run', 'google_translate'),
        ('name', 'Nia Liston - The Merciless Maiden 1:10 fr->es (Google Translate)'),
    ]


def test_translate_enqueue_has_no_extra_locals_for_add_job_from_function(monkeypatch):
    monkeypatch.setitem(settings.translator, 'translator_type', 'lingarr')

    enqueued = []
    monkeypatch.setattr(
        translate_main.jobs_queue,
        'feed_jobs_pending_queue',
        lambda **kw: enqueued.append(kw) or 1,
    )

    ep_meta = SimpleNamespace(seriesTitle='My Show', season=2, episode=5)
    translate_main.translate_subtitles_file(
        video_path='/tv/My.Show.S02E05.mkv',
        source_srt_file='/tv/My.Show.S02E05.en.srt',
        from_lang='en',
        to_lang='es',
        forced=False,
        hi=False,
        media_type='episode',
        sonarr_series_id=1,
        sonarr_episode_id=2,
        radarr_id=None,
        metadata=ep_meta,
        original_format=False,
        job_id=None,
    )
    assert enqueued[-1]['job_name'] == 'My Show 2:5 en->es (Lingarr)'

    mov_meta = SimpleNamespace(title='Dune')
    translate_main.extract_and_translate_embedded(
        subtitles_id=3,
        media_type='movie',
        video_path='/movies/Dune.mkv',
        from_lang='fr',
        to_lang='es',
        forced=False,
        hi=False,
        sonarr_series_id=None,
        sonarr_episode_id=None,
        radarr_id=9,
        metadata=mov_meta,
        original_format=False,
        job_id=None,
    )
    assert enqueued[-1]['job_name'] == 'Dune fr->es (Lingarr)'


def test_auto_translate_enqueue_import_and_fallback_keep_readable_job_names(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, 'init', SimpleNamespace(startTime=0))
    from api.subtitles import subtitles as subtitles_api
    from subtitles.tools.translate.core import post_translation

    show_id = 94101
    ep_id = 94102
    movie_id = 94110
    ep_video = tmp_path / 'Nia.Liston.S01E10.mkv'
    ep_video.write_bytes(b'video')
    ep_source = tmp_path / 'Nia.Liston.S01E10.fr.srt'
    ep_source.write_text('1\n00:00:01,000 --> 00:00:02,000\nBonjour\n', encoding='utf-8')
    mov_video = tmp_path / 'Spirited Away (2001).mkv'
    mov_video.write_bytes(b'video')

    database.execute(delete(TableEpisodes).where(TableEpisodes.sonarrEpisodeId == ep_id))
    database.execute(delete(TableShows).where(TableShows.sonarrSeriesId == show_id))
    database.execute(delete(TableMovies).where(TableMovies.radarrId == movie_id))

    try:
        database.execute(
            insert(TableShows).values(
                sonarrSeriesId=show_id,
                title='Nia Liston - The Merciless Maiden',
                path=str(tmp_path),
                tvdbId=941001,
                imdbId='tt9410001',
                year='2026',
                audio_language="['Japanese']",
            )
        )
        database.execute(
            insert(TableEpisodes).values(
                sonarrEpisodeId=ep_id,
                sonarrSeriesId=show_id,
                episode_file_id=801,
                path=str(ep_video),
                season=1,
                episode=10,
                title='Racing Her Highness',
                monitored='True',
            )
        )
        database.execute(
            insert(TableMovies).values(
                radarrId=movie_id,
                movie_file_id=802,
                title='Spirited Away',
                path=str(mov_video),
                tmdbId=941010,
                imdbId='tt9410010',
                year='2001',
                audio_language="['Japanese']",
            )
        )

        monkeypatch.setitem(settings.general, 'subfolder', 'current')
        monkeypatch.setitem(settings.general, 'chmod_enabled', False)
        monkeypatch.setitem(settings.translator, 'translator_type', 'lingarr')
        monkeypatch.setitem(settings.translator, 'fallback_translators', ['google_translate'])
        monkeypatch.setitem(settings.translator, 'auto_translate_pairs', ['auto:es'])
        monkeypatch.setitem(settings.translator, 'auto_translate_manual_enabled', True)
        monkeypatch.setitem(settings.translator, 'auto_translate_on_import', True)
        monkeypatch.setitem(settings.translator, 'lingarr_url', 'http://lingarr:9876')
        monkeypatch.setitem(settings.translator, 'lingarr_token', '')
        monkeypatch.setitem(settings.translator, 'translator_info', False)
        monkeypatch.setitem(settings.translator, 'default_score', 50)
        monkeypatch.setitem(settings.translator, 'use_postprocessing', False)

        queued = []
        monkeypatch.setattr(auto_translate.jobs_queue, 'feed_jobs_pending_queue', lambda **kw: queued.append(kw) or 1)

        # Manual enqueue & import trigger use readable episode / movie names
        auto_translate.auto_translate_media('episode', ep_id, trigger='manual', job_id=None)
        assert queued[-1]['job_name'] == 'Nia Liston - The Merciless Maiden 1:10 auto->es (Lingarr)'

        auto_translate.trigger_auto_translate_on_import('movie', movie_id)
        assert queued[-1]['job_name'] == 'Spirited Away auto->es (Lingarr)'

        # Running execution with fallback preserves final winning provider name in Jobs Queue
        job_name_updates = []
        monkeypatch.setattr(
            translate_main.jobs_queue,
            'update_job_name',
            lambda job_id=None, new_job_name=None, **_kw: job_name_updates.append(new_job_name),
        )
        monkeypatch.setattr(auto_translate.jobs_queue, 'update_job_progress', lambda **_kw: None)
        monkeypatch.setattr(lingarr_translator.jobs_queue, 'update_job_progress', lambda **_kw: None)
        monkeypatch.setattr(google_translator.jobs_queue, 'update_job_progress', lambda **_kw: None)
        monkeypatch.setattr(lingarr_translator, 'get_title', lambda **_kw: 'Nia Liston - The Merciless Maiden')
        monkeypatch.setattr(
            lingarr_translator.requests,
            'post',
            lambda *a, **kw: SimpleNamespace(status_code=500, text='fr is not supported'),
        )
        monkeypatch.setattr(
            google_translator.GoogleTranslatorService,
            '_translate_text',
            lambda self, text, job_id=None: 'Hola',
        )
        monkeypatch.setattr(google_translator, 'history_log', lambda **_kw: None)
        monkeypatch.setattr(translate_main, 'run_post_translation_hook', lambda **_kw: None)
        monkeypatch.setattr(subtitles_api, 'postprocess_subtitles', lambda *_a: None)
        monkeypatch.setattr(post_translation, 'set_chmod', lambda subtitles_path: None)
        monkeypatch.setattr(auto_translate, 'get_subtitles', lambda **_kw: [])

        produced = auto_translate.auto_translate_media('episode', ep_id, trigger='manual', job_id=888)
        assert produced == [str(tmp_path / 'Nia.Liston.S01E10.Translated.es.srt')]
        assert os.path.isfile(produced[0])
        assert job_name_updates[0] == 'Nia Liston - The Merciless Maiden 1:10 fr->es (Lingarr)'
        assert job_name_updates[-1] == 'Nia Liston - The Merciless Maiden 1:10 fr->es (Google Translate)'
    finally:
        database.execute(delete(TableEpisodes).where(TableEpisodes.sonarrEpisodeId == ep_id))
        database.execute(delete(TableShows).where(TableShows.sonarrSeriesId == show_id))
        database.execute(delete(TableMovies).where(TableMovies.radarrId == movie_id))
