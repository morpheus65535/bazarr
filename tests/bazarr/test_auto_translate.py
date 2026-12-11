# coding=utf-8

import json
import os
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from app.config import settings
from app.database import TableEpisodes, TableMovies, TableShows, database, delete, insert


def _make_mkv_with_subtitle(ffmpeg_bin, output_mkv, sub_content, sub_ext, lang_alpha3="eng", codec="srt"):
    sub_file = output_mkv.parent / f"mux_input.{sub_ext}"
    sub_file.write_text(sub_content, encoding="utf-8")
    cmd = [
        ffmpeg_bin,
        "-y",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=16x16:d=2:r=1",
        "-i",
        str(sub_file),
        "-map",
        "0:v",
        "-map",
        "1:s",
        "-c:v",
        "mpeg4",
        "-t",
        "2",
        "-c:s",
        codec,
        "-metadata:s:s:0",
        f"language={lang_alpha3}",
        str(output_mkv),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    sub_file.unlink()


@pytest.fixture
def temp_episode_record(tmp_path):
    series_id = 91001
    episode_id = 91002
    video_path = tmp_path / "Series.S01E01.mkv"
    video_path.write_bytes(b"placeholder")

    database.execute(delete(TableEpisodes).where(TableEpisodes.sonarrEpisodeId == episode_id))
    database.execute(delete(TableShows).where(TableShows.sonarrSeriesId == series_id))
    database.execute(
        insert(TableShows).values(
            sonarrSeriesId=series_id,
            title="Test Series",
            path=str(tmp_path),
            tvdbId=910001,
            imdbId="tt9100001",
            year="2025",
            audio_language="['English']",
        )
    )
    database.execute(
        insert(TableEpisodes).values(
            sonarrEpisodeId=episode_id,
            sonarrSeriesId=series_id,
            episode_file_id=501,
            path=str(video_path),
            season=1,
            episode=1,
            title="Pilot",
            monitored="True",
            sceneName="Series.S01E01",
            audio_language="['English']",
        )
    )
    yield {"series_id": series_id, "episode_id": episode_id, "video_path": video_path}
    database.execute(delete(TableEpisodes).where(TableEpisodes.sonarrEpisodeId == episode_id))
    database.execute(delete(TableShows).where(TableShows.sonarrSeriesId == series_id))


@pytest.fixture
def temp_movie_record(tmp_path):
    radarr_id = 92001
    video_path = tmp_path / "Movie (2025).mkv"
    video_path.write_bytes(b"placeholder")

    database.execute(delete(TableMovies).where(TableMovies.radarrId == radarr_id))
    database.execute(
        insert(TableMovies).values(
            radarrId=radarr_id,
            movie_file_id=601,
            title="Test Movie",
            path=str(video_path),
            tmdbId=920001,
            imdbId="tt9200001",
            year="2025",
            monitored="True",
            sceneName="Movie.2025",
            audio_language="['English']",
        )
    )
    yield {"radarr_id": radarr_id, "video_path": video_path}
    database.execute(delete(TableMovies).where(TableMovies.radarrId == radarr_id))


def test_parse_auto_translate_pairs_normalizes_and_filters():
    from subtitles.tools.translate.auto_translate import parse_auto_translate_pairs

    pairs = parse_auto_translate_pairs([
        " EN : ES ",
        "en:es",
        "ja:es",
        "en:en",
        "english:es",
        "zz:es",
        "malformed",
        "a:b:c",
        "",
    ])
    assert pairs == [("en", "es"), ("ja", "es")]


def test_trigger_independence_manual_vs_import(monkeypatch):
    from subtitles.tools.translate import auto_translate

    monkeypatch.setitem(settings.translator, "auto_translate_pairs", ["en:es"])

    queued = []
    monkeypatch.setattr(
        auto_translate.jobs_queue,
        "feed_jobs_pending_queue",
        lambda **kw: queued.append(kw) or 1,
    )

    # 1. manual=False, on_import=False -> neither runs
    monkeypatch.setitem(settings.translator, "auto_translate_manual_enabled", False)
    monkeypatch.setitem(settings.translator, "auto_translate_on_import", False)
    assert auto_translate.trigger_auto_translate_on_import("episode", 10) is False
    with pytest.raises(auto_translate.AutoTranslationDisabledError):
        auto_translate.auto_translate_media("episode", 10, trigger="manual")
    assert queued == []

    # 2. manual=False, on_import=True -> import queues, manual blocked
    monkeypatch.setitem(settings.translator, "auto_translate_on_import", True)
    assert auto_translate.trigger_auto_translate_on_import("episode", 10, is_signalr=True) is True
    assert len(queued) == 1
    assert queued[0]["kwargs"]["trigger"] == "import"
    with pytest.raises(auto_translate.AutoTranslationDisabledError):
        auto_translate.auto_translate_media("episode", 10, trigger="manual")

    # 3. manual=True, on_import=False -> manual queues, import skipped
    queued.clear()
    monkeypatch.setitem(settings.translator, "auto_translate_manual_enabled", True)
    monkeypatch.setitem(settings.translator, "auto_translate_on_import", False)
    assert auto_translate.trigger_auto_translate_on_import("movie", 20) is False
    auto_translate.auto_translate_media("movie", 20, trigger="manual")
    assert len(queued) == 1
    assert queued[0]["kwargs"]["trigger"] == "manual"

    # 4. manual=True, on_import=True -> both active
    queued.clear()
    monkeypatch.setitem(settings.translator, "auto_translate_on_import", True)
    assert auto_translate.trigger_auto_translate_on_import("movie", 20) is True
    auto_translate.auto_translate_media("movie", 20, trigger="manual")
    assert len(queued) == 2


def test_external_source_preferred_over_embedded_and_skips_when_target_exists(monkeypatch, temp_episode_record):
    from subtitles.tools.translate import auto_translate

    video_path = temp_episode_record["video_path"]
    source_ass = video_path.with_suffix(".en.ass")
    source_ass.write_text("[Script Info]\nTitle: Test\n", encoding="utf-8")

    monkeypatch.setitem(settings.translator, "auto_translate_pairs", ["en:es"])
    monkeypatch.setitem(settings.translator, "auto_translate_manual_enabled", True)
    monkeypatch.setitem(settings.translator, "auto_translate_original_format", True)
    monkeypatch.setitem(settings.general, "subfolder", "current")
    monkeypatch.setattr(auto_translate.jobs_queue, "update_job_name", lambda **_kw: None)
    monkeypatch.setattr(auto_translate, "get_subtitles", lambda **_kw: [])

    probe_calls = []
    monkeypatch.setattr(auto_translate, "probe_embedded_subtitles", lambda p: probe_calls.append(p) or [])

    translated_calls = []

    def fake_translate(**kw):
        translated_calls.append(kw)
        dest = str(video_path.with_suffix(".es.ass"))
        with open(dest, "w", encoding="utf-8") as f:
            f.write("[Script Info]\nTitle: Translated\n")
        return dest

    monkeypatch.setattr(auto_translate, "translate_subtitles_file", fake_translate)

    produced = auto_translate.auto_translate_media(
        media_type="episode",
        media_id=temp_episode_record["episode_id"],
        trigger="manual",
        job_id=101,
    )

    assert probe_calls == []
    assert len(translated_calls) == 1
    assert translated_calls[0]["source_srt_file"] == str(source_ass)
    assert translated_calls[0]["original_format"] is True
    assert produced == [str(video_path.with_suffix(".es.ass"))]

    # Second run sees target subtitle exists on disk and skips translation
    translated_calls.clear()
    produced_second = auto_translate.auto_translate_media(
        media_type="episode",
        media_id=temp_episode_record["episode_id"],
        trigger="manual",
        job_id=102,
    )
    assert produced_second == []
    assert translated_calls == []


def test_forced_target_does_not_block_full_translation_and_cascade_skips_second_pair(
    monkeypatch, temp_movie_record
):
    from subtitles.tools.translate import auto_translate

    video_path = temp_movie_record["video_path"]
    (video_path.parent / f"{video_path.stem}.en.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n", encoding="utf-8")
    (video_path.parent / f"{video_path.stem}.fr.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nSalut\n", encoding="utf-8")
    forced_es = video_path.parent / f"{video_path.stem}.es.forced.srt"
    forced_es.write_text("1\n00:00:01,000 --> 00:00:02,000\nSolo forzado\n", encoding="utf-8")

    monkeypatch.setitem(settings.translator, "auto_translate_pairs", ["en:es", "fr:es"])
    monkeypatch.setitem(settings.translator, "auto_translate_manual_enabled", True)
    monkeypatch.setitem(settings.translator, "auto_translate_original_format", False)
    monkeypatch.setitem(settings.general, "subfolder", "current")
    monkeypatch.setattr(auto_translate.jobs_queue, "update_job_name", lambda **_kw: None)
    monkeypatch.setattr(
        auto_translate,
        "get_subtitles",
        lambda **_kw: [
            {"path": str(forced_es), "code2": "es", "forced": True, "hi": False, "embedded_track_id": None}
        ],
    )

    translated_from = []

    def fake_translate(**kw):
        translated_from.append(kw["from_lang"])
        dest = str(video_path.parent / f"{video_path.stem}.{kw['to_lang']}.srt")
        with open(dest, "w", encoding="utf-8") as f:
            f.write("1\n00:00:01,000 --> 00:00:02,000\nHola\n")
        return dest

    monkeypatch.setattr(auto_translate, "translate_subtitles_file", fake_translate)

    produced = auto_translate.auto_translate_media(
        media_type="movie",
        media_id=temp_movie_record["radarr_id"],
        trigger="manual",
        job_id=201,
    )

    assert translated_from == ["en"]
    assert produced == [str(video_path.parent / f"{video_path.stem}.es.srt")]


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg/ffprobe required")
def test_real_embedded_srt_end_to_end_lingarr_and_post_translation_hook(monkeypatch, temp_movie_record, tmp_path):
    from subtitles.tools.translate import auto_translate, main as translate_main
    from subtitles.tools.translate.core import post_translation
    from subtitles.tools.translate.services import lingarr_translator

    video_path = temp_movie_record["video_path"]
    srt_content = "1\n00:00:00,100 --> 00:00:01,500\nHello world\n"
    _make_mkv_with_subtitle(shutil.which("ffmpeg"), video_path, srt_content, "srt", lang_alpha3="eng", codec="srt")

    hook_json = tmp_path / "post_translation_hook.json"
    hook_script = tmp_path / "capture_hook.py"
    hook_script.write_text(
        "import json, os, sys\n"
        f"open({str(hook_json)!r}, 'w', encoding='utf-8').write(json.dumps({{\n"
        "    'argv': sys.argv[1:],\n"
        "    'env': {k: v for k, v in os.environ.items() if k.startswith('BAZARR_')},\n"
        "}))\n",
        encoding="utf-8",
    )
    hook_cmd = (
        f'"{sys.executable}" "{hook_script}" '
        '"{{episode}}" "{{subtitles}}" "{{subtitles_language_code2}}"'
    )

    monkeypatch.setitem(sys.modules, "init", SimpleNamespace(startTime=0))
    monkeypatch.setitem(settings.translator, "translator_type", "lingarr")
    monkeypatch.setitem(settings.translator, "translator_info", False)
    monkeypatch.setitem(settings.translator, "auto_translate_pairs", ["en:es"])
    monkeypatch.setitem(settings.translator, "auto_translate_on_import", True)
    monkeypatch.setitem(settings.translator, "auto_translate_original_format", True)
    monkeypatch.setitem(settings.translator, "use_postprocessing", True)
    monkeypatch.setitem(settings.translator, "postprocessing_mode", "custom")
    monkeypatch.setitem(settings.translator, "postprocessing_cmd", hook_cmd)
    monkeypatch.setitem(settings.general, "subfolder", "current")
    monkeypatch.setitem(settings.general, "chmod_enabled", False)

    # Mock Lingarr HTTP POST and DB history/postprocess side effects
    lingarr_response = SimpleNamespace(
        status_code=200,
        json=lambda: [{"position": 0, "line": "Hola mundo"}],
    )
    monkeypatch.setattr(lingarr_translator.requests, "post", lambda *a, **kw: lingarr_response)
    monkeypatch.setattr(lingarr_translator, "history_log_movie", lambda **_kw: None)
    monkeypatch.setattr(auto_translate.jobs_queue, "update_job_name", lambda **_kw: None)
    monkeypatch.setattr(auto_translate.jobs_queue, "update_job_progress", lambda **_kw: None)
    monkeypatch.setattr(post_translation, "set_chmod", lambda subtitles_path: None)

    from api.subtitles import subtitles as subtitles_api
    monkeypatch.setattr(subtitles_api, "postprocess_subtitles", lambda *_a, **_kw: None)
    monkeypatch.setattr(translate_main.jobs_queue, "update_job_name", lambda **_kw: None)

    created_temp_dirs = []
    real_tempdir = auto_translate.tempfile.TemporaryDirectory

    class SpyTempDir:
        def __init__(self, *args, **kwargs):
            self._inner = real_tempdir(*args, **kwargs)
            created_temp_dirs.append(self._inner.name)

        def __enter__(self):
            return self._inner.__enter__()

        def __exit__(self, exc_type, exc, tb):
            return self._inner.__exit__(exc_type, exc, tb)

    monkeypatch.setattr(auto_translate.tempfile, "TemporaryDirectory", SpyTempDir)

    produced = auto_translate.auto_translate_media(
        media_type="movie",
        media_id=temp_movie_record["radarr_id"],
        trigger="import",
        job_id=301,
    )

    expected_dest = str(video_path.parent / f"{video_path.stem}.Translated.es.srt")
    assert produced == [expected_dest]
    assert os.path.isfile(expected_dest)
    assert "Hola mundo" in open(expected_dest, encoding="utf-8").read()

    # Temporary extracted file directory must be cleaned up, and video dir must only contain video + .Translated.es.srt
    assert len(created_temp_dirs) == 1
    assert not os.path.exists(created_temp_dirs[0])
    assert not (video_path.parent / f"{video_path.stem}.en.srt").exists()

    # Verify post-translation hook received exact video and translated subtitle paths
    hook_data = json.loads(hook_json.read_text(encoding="utf-8"))
    assert hook_data["argv"] == [str(video_path), expected_dest, "es"]
    assert hook_data["env"]["BAZARR_EPISODE"] == str(video_path)
    assert hook_data["env"]["BAZARR_SUBTITLES"] == expected_dest
    assert hook_data["env"]["BAZARR_SUBTITLES_LANGUAGE_CODE2"] == "es"
    assert hook_data["env"]["BAZARR_FROM_LANGUAGE"] == "en"


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg/ffprobe required")
def test_real_embedded_ass_preserves_or_converts_format_and_skips_non_matching_lang(
    monkeypatch, temp_episode_record
):
    from subtitles.tools.translate import auto_translate

    video_path = temp_episode_record["video_path"]
    ass_content = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,2,2,10,10,10,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:00.10,0:00:01.50,Default,,0,0,0,,Hello ASS world\n"
    )
    _make_mkv_with_subtitle(shutil.which("ffmpeg"), video_path, ass_content, "ass", lang_alpha3="eng", codec="ass")

    monkeypatch.setitem(settings.translator, "auto_translate_manual_enabled", True)
    monkeypatch.setitem(settings.general, "subfolder", "current")
    monkeypatch.setattr(auto_translate.jobs_queue, "update_job_name", lambda **_kw: None)
    monkeypatch.setattr(auto_translate, "get_subtitles", lambda **_kw: [])

    # 1. Non-matching pair (fr:es) skips cleanly
    monkeypatch.setitem(settings.translator, "auto_translate_pairs", ["fr:es"])
    called = []
    monkeypatch.setattr(auto_translate, "translate_subtitles_file", lambda **kw: called.append(kw))
    assert (
        auto_translate.auto_translate_media("episode", temp_episode_record["episode_id"], trigger="manual", job_id=401)
        == []
    )
    assert called == []

    # 2. Matching pair (en:es) with original_format=True passes extracted .ass path
    monkeypatch.setitem(settings.translator, "auto_translate_pairs", ["en:es"])
    monkeypatch.setitem(settings.translator, "auto_translate_original_format", True)

    captured_sources = []

    def fake_translate(**kw):
        captured_sources.append((kw["source_srt_file"], kw["original_format"], os.path.isfile(kw["source_srt_file"])))
        dest = str(video_path.with_suffix(".es.ass"))
        open(dest, "w", encoding="utf-8").write("translated ass")
        return dest

    monkeypatch.setattr(auto_translate, "translate_subtitles_file", fake_translate)
    produced = auto_translate.auto_translate_media(
        "episode", temp_episode_record["episode_id"], trigger="manual", job_id=402
    )
    assert produced == [str(video_path.with_suffix(".es.ass"))]
    assert len(captured_sources) == 1
    assert captured_sources[0][0].endswith(".ass")
    assert captured_sources[0][1] is True
    assert captured_sources[0][2] is True


def test_incompatible_bitmap_embedded_codec_is_skipped(monkeypatch, temp_movie_record):
    from subtitles.tools.translate import auto_translate

    monkeypatch.setitem(settings.translator, "auto_translate_pairs", ["en:es"])
    monkeypatch.setitem(settings.translator, "auto_translate_manual_enabled", True)
    monkeypatch.setitem(settings.general, "subfolder", "current")
    monkeypatch.setattr(auto_translate.jobs_queue, "update_job_name", lambda **_kw: None)
    monkeypatch.setattr(auto_translate, "get_subtitles", lambda **_kw: [])
    monkeypatch.setattr(auto_translate, "get_binary", lambda name: "/usr/bin/ffprobe")

    ffprobe_payload = {
        "streams": [
            {
                "index": 2,
                "codec_type": "subtitle",
                "codec_name": "hdmv_pgs_subtitle",
                "tags": {"language": "eng"},
                "disposition": {"forced": 0, "hearing_impaired": 0},
            },
            {
                "index": 3,
                "codec_type": "subtitle",
                "codec_name": "dvd_subtitle",
                "tags": {"language": "eng"},
                "disposition": {"forced": 0, "hearing_impaired": 0},
            },
        ]
    }
    monkeypatch.setattr(
        auto_translate.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(stdout=json.dumps(ffprobe_payload).encode("utf-8")),
    )

    called = []
    monkeypatch.setattr(auto_translate, "translate_subtitles_file", lambda **kw: called.append(kw))

    assert (
        auto_translate.auto_translate_media("movie", temp_movie_record["radarr_id"], trigger="manual", job_id=501)
        == []
    )
    assert called == []


def test_en_hi_subtitle_not_mistaken_for_hindi_target(tmp_path):
    from subtitles.tools.translate.auto_translate import find_external_source_subtitle, has_target_subtitle

    video_path = tmp_path / "Show.S01E01.mkv"
    video_path.write_bytes(b"video")
    en_hi_srt = tmp_path / "Show.S01E01.en.hi.srt"
    en_hi_srt.write_text("1\n00:00:01,000 --> 00:00:02,000\n[MUSIC]\n", encoding="utf-8")

    assert has_target_subtitle(str(video_path), "hi") is False
    found_en = find_external_source_subtitle(str(video_path), "en")
    assert found_en is not None
    assert found_en.path == str(en_hi_srt)
    assert found_en.hi is True



def test_parse_auto_translate_pairs_accepts_auto_source_and_rejects_auto_target():
    from subtitles.tools.translate.auto_translate import parse_auto_translate_pairs

    assert parse_auto_translate_pairs(['en:es', 'AUTO:es', 'auto:es', 'en:auto', 'auto:auto']) == [
        ('en', 'es'),
        ('auto', 'es'),
    ]


def test_auto_source_prefers_tagged_external_skips_target_and_accepts_untagged(monkeypatch, temp_movie_record):
    from subtitles.tools.translate import auto_translate

    video_path = temp_movie_record['video_path']
    forced_es = video_path.parent / f'{video_path.stem}.es.forced.srt'
    forced_es.write_text('1\n00:00:01,000 --> 00:00:02,000\nForzado\n', encoding='utf-8')
    untagged_srt = video_path.parent / f'{video_path.stem}.srt'
    untagged_srt.write_text('1\n00:00:01,000 --> 00:00:02,000\nUnknown lang text\n', encoding='utf-8')
    tagged_fr = video_path.parent / f'{video_path.stem}.fr.srt'
    tagged_fr.write_text('1\n00:00:01,000 --> 00:00:02,000\nBonjour\n', encoding='utf-8')

    monkeypatch.setitem(settings.translator, 'auto_translate_pairs', ['auto:es'])
    monkeypatch.setitem(settings.translator, 'auto_translate_manual_enabled', True)
    monkeypatch.setitem(settings.translator, 'auto_translate_original_format', False)
    monkeypatch.setitem(settings.general, 'subfolder', 'current')
    monkeypatch.setattr(auto_translate.jobs_queue, 'update_job_name', lambda **_kw: None)
    monkeypatch.setattr(auto_translate, 'get_subtitles', lambda **_kw: [])

    calls = []

    def fake_translate(**kw):
        calls.append((kw['source_srt_file'], kw['from_lang'], kw['to_lang']))
        dest = str(video_path.parent / f"{video_path.stem}.{kw['to_lang']}.srt")
        with open(dest, 'w', encoding='utf-8') as f:
            f.write('1\n00:00:01,000 --> 00:00:02,000\nHola\n')
        return dest

    monkeypatch.setattr(auto_translate, 'translate_subtitles_file', fake_translate)

    # 1. Tagged external non-target (fr) is preferred over untagged (.srt) and ignores forced es
    produced = auto_translate.auto_translate_media('movie', temp_movie_record['radarr_id'], trigger='manual', job_id=601)
    dest_es = video_path.parent / f'{video_path.stem}.es.srt'
    assert produced == [str(dest_es)]
    assert calls == [(str(tagged_fr), 'fr', 'es')]

    # 2. If target already exists on disk, auto:es skips translation
    calls.clear()
    produced = auto_translate.auto_translate_media('movie', temp_movie_record['radarr_id'], trigger='manual', job_id=602)
    assert produced == []
    assert calls == []

    # 3. With only untagged external subtitle, auto:es uses from_lang='auto'
    dest_es.unlink()
    tagged_fr.unlink()
    calls.clear()
    produced = auto_translate.auto_translate_media('movie', temp_movie_record['radarr_id'], trigger='manual', job_id=603)
    assert produced == [str(dest_es)]
    assert calls == [(str(untagged_srt), 'auto', 'es')]


@pytest.mark.skipif(not shutil.which('ffmpeg') or not shutil.which('ffprobe'), reason='ffmpeg/ffprobe required')
def test_auto_source_embedded_untagged_falls_back_from_lingarr_to_google_translate(
    monkeypatch, temp_movie_record
):
    from subtitles.tools.translate import auto_translate, main as translate_main
    from subtitles.tools.translate.core import post_translation
    from subtitles.tools.translate.services import google_translator, lingarr_translator
    from api.subtitles import subtitles as subtitles_api

    video_path = temp_movie_record['video_path']
    _make_mkv_with_subtitle(
        shutil.which('ffmpeg'),
        video_path,
        '1\n00:00:00,100 --> 00:00:01,500\nBonjour tout le monde\n',
        'srt',
        lang_alpha3='und',
        codec='srt',
    )

    monkeypatch.setitem(sys.modules, 'init', SimpleNamespace(startTime=0))
    monkeypatch.setitem(settings.general, 'subfolder', 'current')
    monkeypatch.setitem(settings.general, 'chmod_enabled', False)
    monkeypatch.setitem(settings.general, 'default_und_embedded_subtitles_lang', '')
    monkeypatch.setitem(settings.translator, 'translator_type', 'lingarr')
    monkeypatch.setitem(settings.translator, 'fallback_translators', ['google_translate'])
    monkeypatch.setitem(settings.translator, 'translator_info', False)
    monkeypatch.setitem(settings.translator, 'default_score', 50)
    monkeypatch.setitem(settings.translator, 'auto_translate_pairs', ['auto:es'])
    monkeypatch.setitem(settings.translator, 'auto_translate_manual_enabled', True)
    monkeypatch.setitem(settings.translator, 'auto_translate_original_format', True)
    monkeypatch.setitem(settings.translator, 'use_postprocessing', False)

    lingarr_posts = []
    monkeypatch.setattr(lingarr_translator.requests, 'post', lambda *a, **kw: lingarr_posts.append(a))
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
    monkeypatch.setattr(post_translation, 'set_chmod', lambda subtitles_path: None)
    monkeypatch.setattr(auto_translate, 'get_subtitles', lambda **_kw: [])
    monkeypatch.setattr(auto_translate.jobs_queue, 'update_job_name', lambda **_kw: None)
    monkeypatch.setattr(auto_translate.jobs_queue, 'update_job_progress', lambda **_kw: None)
    monkeypatch.setattr(translate_main.jobs_queue, 'update_job_name', lambda **_kw: None)
    monkeypatch.setattr(lingarr_translator.jobs_queue, 'update_job_progress', lambda **_kw: None)
    monkeypatch.setattr(google_translator.jobs_queue, 'update_job_progress', lambda **_kw: None)

    produced = auto_translate.auto_translate_media('movie', temp_movie_record['radarr_id'], trigger='manual', job_id=604)

    expected_dest = str(video_path.parent / f'{video_path.stem}.Translated.es.srt')
    assert produced == [expected_dest]
    assert os.path.isfile(expected_dest)
    assert 'Hola auto' in open(expected_dest, encoding='utf-8').read()
    assert lingarr_posts == []
    assert len(history_calls) == 1
    assert history_calls[0]['result'].provider == 'google_translate'
    assert 'Auto-detected' in history_calls[0]['result'].message
    assert len(hook_calls) == 1
    assert hook_calls[0]['translator_type'] == 'google_translate'
    assert hook_calls[0]['from_lang'] == 'auto'


@pytest.mark.skipif(not shutil.which('ffmpeg') or not shutil.which('ffprobe'), reason='ffmpeg/ffprobe required')
def test_auto_source_embedded_passes_detected_tag_to_lingarr_and_skips_target_track(
    monkeypatch, temp_movie_record
):
    from subtitles.tools.translate import auto_translate, main as translate_main
    from subtitles.tools.translate.core import post_translation
    from subtitles.tools.translate.services import lingarr_translator
    from api.subtitles import subtitles as subtitles_api

    video_path = temp_movie_record['video_path']
    _make_mkv_with_subtitle(
        shutil.which('ffmpeg'),
        video_path,
        '1\n00:00:00,100 --> 00:00:01,500\nBonjour\n',
        'srt',
        lang_alpha3='fra',
        codec='srt',
    )

    monkeypatch.setitem(sys.modules, 'init', SimpleNamespace(startTime=0))
    monkeypatch.setitem(settings.general, 'subfolder', 'current')
    monkeypatch.setitem(settings.general, 'chmod_enabled', False)
    monkeypatch.setitem(settings.translator, 'translator_type', 'lingarr')
    monkeypatch.setitem(settings.translator, 'fallback_translators', ['google_translate'])
    monkeypatch.setitem(settings.translator, 'lingarr_url', 'http://lingarr:9876')
    monkeypatch.setitem(settings.translator, 'lingarr_token', '')
    monkeypatch.setitem(settings.translator, 'translator_info', False)
    monkeypatch.setitem(settings.translator, 'default_score', 50)
    monkeypatch.setitem(settings.translator, 'auto_translate_pairs', ['auto:es'])
    monkeypatch.setitem(settings.translator, 'auto_translate_manual_enabled', True)
    monkeypatch.setitem(settings.translator, 'use_postprocessing', False)

    sent_payloads = []

    def fake_post(url, json=None, headers=None, timeout=None):
        sent_payloads.append(json)
        return SimpleNamespace(status_code=200, json=lambda: [{'position': 0, 'line': 'Hola'}], text='ok')

    monkeypatch.setattr(lingarr_translator.requests, 'post', fake_post)
    monkeypatch.setattr(lingarr_translator, 'get_title', lambda **_kw: 'Test Movie')
    monkeypatch.setattr(lingarr_translator, 'history_log_movie', lambda **_kw: None)
    monkeypatch.setattr(translate_main, 'run_post_translation_hook', lambda **_kw: None)
    monkeypatch.setattr(subtitles_api, 'postprocess_subtitles', lambda *_a: None)
    monkeypatch.setattr(post_translation, 'set_chmod', lambda subtitles_path: None)
    monkeypatch.setattr(auto_translate, 'get_subtitles', lambda **_kw: [])
    monkeypatch.setattr(auto_translate.jobs_queue, 'update_job_name', lambda **_kw: None)
    monkeypatch.setattr(auto_translate.jobs_queue, 'update_job_progress', lambda **_kw: None)
    monkeypatch.setattr(translate_main.jobs_queue, 'update_job_name', lambda **_kw: None)
    monkeypatch.setattr(lingarr_translator.jobs_queue, 'update_job_progress', lambda **_kw: None)

    produced = auto_translate.auto_translate_media('movie', temp_movie_record['radarr_id'], trigger='manual', job_id=605)
    expected_dest = str(video_path.parent / f'{video_path.stem}.Translated.es.srt')
    assert produced == [expected_dest]
    assert len(sent_payloads) == 1
    assert sent_payloads[0]['sourceLanguage'] == 'fr'

    # Now overwrite MKV with only a Spanish (spa) embedded track; auto:es must skip it
    os.remove(expected_dest)
    _make_mkv_with_subtitle(
        shutil.which('ffmpeg'),
        video_path,
        '1\n00:00:00,100 --> 00:00:01,500\nYa en español\n',
        'srt',
        lang_alpha3='spa',
        codec='srt',
    )
    sent_payloads.clear()
    produced_spa = auto_translate.auto_translate_media(
        'movie', temp_movie_record['radarr_id'], trigger='manual', job_id=606
    )
    assert produced_spa == []
    assert sent_payloads == []


def test_has_target_subtitle_recognizes_translated_variants_and_m49(monkeypatch, tmp_path):
    from subtitles.tools.translate.auto_translate import has_target_subtitle

    monkeypatch.setitem(settings.general, "subfolder", "current")
    monkeypatch.setitem(settings.general, "use_m49_language_tag", False)

    for idx, sub_name in enumerate(
        [
            "Movie.Translated.es.srt",
            "Movie.Translated.es.hi.srt",
            "Movie.Translated.es.ass",
            "Movie.translated.es.srt",
        ]
    ):
        case_dir = tmp_path / f"case_{idx}"
        case_dir.mkdir()
        video = case_dir / "Movie.mkv"
        video.write_bytes(b"video")
        (case_dir / sub_name).write_text("1\n00:00:01,000 --> 00:00:02,000\nHola\n", encoding="utf-8")
        assert has_target_subtitle(str(video), "es") is True

    m49_dir = tmp_path / "m49"
    m49_dir.mkdir()
    m49_video = m49_dir / "Movie.mkv"
    m49_video.write_bytes(b"video")
    (m49_dir / "Movie.Translated.es-419.srt").write_text("1\n", encoding="utf-8")
    assert has_target_subtitle(str(m49_video), "ea") is True

    neg_dir = tmp_path / "negative"
    neg_dir.mkdir()
    neg_video = neg_dir / "Movie.mkv"
    neg_video.write_bytes(b"video")
    (neg_dir / "Movie.Translated.es.forced.srt").write_text("1\n", encoding="utf-8")
    (neg_dir / "Movie.Translated.srt").write_text("1\n", encoding="utf-8")
    (neg_dir / "Movie.Translated.en.hi.srt").write_text("1\n", encoding="utf-8")
    assert has_target_subtitle(str(neg_video), "es") is False
    assert has_target_subtitle(str(neg_video), "hi") is False


def test_auto_translate_no_loop_when_translated_target_exists(monkeypatch, temp_movie_record):
    from subtitles.tools.translate import auto_translate

    video_path = temp_movie_record["video_path"]
    source_en = video_path.parent / f"{video_path.stem}.en.srt"
    source_en.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    expected_dest = video_path.parent / f"{video_path.stem}.Translated.es.srt"

    monkeypatch.setitem(settings.translator, "auto_translate_pairs", ["auto:es", "en:es"])
    monkeypatch.setitem(settings.translator, "auto_translate_manual_enabled", True)
    monkeypatch.setitem(settings.translator, "auto_translate_original_format", False)
    monkeypatch.setitem(settings.general, "subfolder", "current")
    monkeypatch.setattr(auto_translate.jobs_queue, "update_job_name", lambda **_kw: None)

    indexed_rows = []
    monkeypatch.setattr(auto_translate, "get_subtitles", lambda **_kw: list(indexed_rows))

    calls = []

    def fake_translate(**kw):
        calls.append(kw["source_srt_file"])
        expected_dest.write_text("1\n00:00:01,000 --> 00:00:02,000\nHola\n", encoding="utf-8")
        return str(expected_dest)

    monkeypatch.setattr(auto_translate, "translate_subtitles_file", fake_translate)

    produced_first = auto_translate.auto_translate_media(
        media_type="movie",
        media_id=temp_movie_record["radarr_id"],
        trigger="manual",
        job_id=901,
    )
    assert produced_first == [str(expected_dest)]
    assert calls == [str(source_en)]

    # Second run without DB row yet must still detect Movie.Translated.es.srt on disk and skip
    calls.clear()
    assert (
        auto_translate.auto_translate_media(
            media_type="movie",
            media_id=temp_movie_record["radarr_id"],
            trigger="manual",
            job_id=902,
        )
        == []
    )
    assert calls == []

    # Third run after DB indexer records Movie.Translated.es.srt must also skip
    indexed_rows.append(
        {"path": str(expected_dest), "code2": "es", "forced": False, "hi": False, "embedded_track_id": None}
    )
    assert (
        auto_translate.auto_translate_media(
            media_type="movie",
            media_id=temp_movie_record["radarr_id"],
            trigger="manual",
            job_id=903,
        )
        == []
    )
    assert calls == []


def test_find_external_source_subtitle_auto_handles_translated_marker_and_prefers_original(monkeypatch, tmp_path):
    from subtitles.tools.translate.auto_translate import find_external_source_subtitle

    monkeypatch.setitem(settings.general, "subfolder", "current")

    video = tmp_path / "Show.mkv"
    video.write_bytes(b"video")
    target_es = tmp_path / "Show.Translated.es.srt"
    target_es_hi = tmp_path / "Show.Translated.es.hi.srt"
    bogus_translated = tmp_path / "Show.Translated.srt"
    target_es.write_text("1\n", encoding="utf-8")
    target_es_hi.write_text("1\n", encoding="utf-8")
    bogus_translated.write_text("1\n", encoding="utf-8")

    # Never pick Movie.Translated.es.srt, Movie.Translated.es.hi.srt, or Movie.Translated.srt as auto source
    assert find_external_source_subtitle(str(video), "auto", exclude_code2="es") is None

    # Even when indexed with missing code2, Movie.Translated.es.srt and Movie.Translated.srt must be skipped
    assert (
        find_external_source_subtitle(
            str(video),
            "auto",
            existing_subtitles=[
                {"path": str(target_es), "code2": None, "forced": False, "hi": False},
                {"path": str(bogus_translated), "code2": None, "forced": False, "hi": False},
            ],
            exclude_code2="es",
        )
        is None
    )

    # Non-target translated subtitle is parsed with its real language code
    translated_fr = tmp_path / "Show.Translated.fr.srt"
    translated_fr.write_text("1\n", encoding="utf-8")
    found_fr = find_external_source_subtitle(str(video), "auto", exclude_code2="es")
    assert found_fr is not None
    assert found_fr.path == str(translated_fr)
    assert found_fr.language_code2 == "fr"
    assert found_fr.is_translated is True

    # When both original and .Translated source exist, prefer original
    original_fr = tmp_path / "Show.fr.srt"
    original_fr.write_text("1\n", encoding="utf-8")
    preferred = find_external_source_subtitle(str(video), "auto", exclude_code2="es")
    assert preferred is not None
    assert preferred.path == str(original_fr)
    assert preferred.language_code2 == "fr"
    assert preferred.is_translated is False
