# coding=utf-8

import json
import os
import sys
from types import SimpleNamespace
from unittest import mock

import pytest

from app import config
from app.config import settings
from subtitles.post_processing import postprocessing


def test_translator_auto_translate_and_postprocessing_defaults():
    assert settings.translator.use_postprocessing is False
    assert settings.translator.postprocessing_mode == "global"
    assert settings.translator.postprocessing_cmd == ""
    assert settings.translator.auto_translate_pairs == []
    assert settings.translator.auto_translate_manual_enabled is True
    assert settings.translator.auto_translate_on_import is False
    assert settings.translator.auto_translate_original_format is True


def test_save_settings_preserves_auto_translate_pairs_list(monkeypatch):
    original_pairs = list(settings.translator.auto_translate_pairs)
    monkeypatch.setattr(config, "write_config", lambda: None)

    try:
        config.save_settings([("settings-translator-auto_translate_pairs", ["en:es"])])
        assert settings.translator.auto_translate_pairs == ["en:es"]
        assert isinstance(settings.translator.auto_translate_pairs, list)

        config.save_settings([("settings-translator-auto_translate_pairs", [""])])
        assert settings.translator.auto_translate_pairs == []

        config.save_settings([("settings-translator-auto_translate_pairs", [])])
        assert settings.translator.auto_translate_pairs == []
    finally:
        settings.translator.auto_translate_pairs = original_pairs


def test_resolve_post_translation_command_modes(monkeypatch):
    from subtitles.tools.translate.core.post_translation import resolve_post_translation_command

    monkeypatch.setitem(settings.translator, "use_postprocessing", False)
    monkeypatch.setitem(settings.translator, "postprocessing_mode", "global")
    monkeypatch.setitem(settings.translator, "postprocessing_cmd", "/usr/bin/custom {{subtitles}}")
    monkeypatch.setitem(settings.general, "use_postprocessing", False)
    monkeypatch.setitem(settings.general, "postprocessing_cmd", "/usr/bin/global {{subtitles}}")

    assert resolve_post_translation_command() is None

    monkeypatch.setitem(settings.translator, "use_postprocessing", True)
    assert resolve_post_translation_command() == "/usr/bin/global {{subtitles}}"

    monkeypatch.setitem(settings.translator, "postprocessing_mode", "custom")
    assert resolve_post_translation_command() == "/usr/bin/custom {{subtitles}}"

    monkeypatch.setitem(settings.translator, "postprocessing_cmd", "   ")
    assert resolve_post_translation_command() is None


def test_run_post_translation_hook_episode_placeholders_env_and_chmod(monkeypatch, tmp_path):
    from subtitles.tools.translate.core import post_translation

    video_path = str(tmp_path / "Show.S01E01.mkv")
    dest_srt = str(tmp_path / "Show.S01E01.es.hi.srt")
    cmd = (
        "hook {{directory}} {{episode}} {{episode_name}} {{subtitles}} "
        "{{subtitles_language}} {{subtitles_language_code2}} {{subtitles_language_code3}} "
        "{{subtitles_language_code2_dot}} {{subtitles_language_code3_dot}} "
        "{{episode_language}} {{episode_language_code2}} {{episode_language_code3}} "
        "{{score}} {{provider}} {{series_id}} {{episode_id}}"
    )

    monkeypatch.setitem(settings.translator, "use_postprocessing", True)
    monkeypatch.setitem(settings.translator, "postprocessing_mode", "custom")
    monkeypatch.setitem(settings.translator, "postprocessing_cmd", cmd)
    monkeypatch.setitem(settings.translator, "default_score", 50)

    captured = {}

    def fake_postprocessing(args, path, env=None):
        captured["args"] = args
        captured["path"] = path
        captured["env"] = env

    chmod_calls = []

    monkeypatch.setattr(post_translation, "postprocessing", fake_postprocessing)
    monkeypatch.setattr(post_translation, "set_chmod", lambda subtitles_path: chmod_calls.append(subtitles_path))

    metadata = SimpleNamespace(audio_language="['English']")

    ran = post_translation.run_post_translation_hook(
        video_path=video_path,
        dest_srt_file=dest_srt,
        from_lang="en",
        orig_to_lang="es",
        forced=False,
        hi=True,
        translator_type="lingarr",
        media_type="episode",
        sonarr_series_id=10,
        sonarr_episode_id=205,
        radarr_id=None,
        metadata=metadata,
    )

    assert ran is True
    assert captured["path"] == video_path
    assert captured["args"] == [
        "hook",
        str(tmp_path),
        video_path,
        "Show.S01E01",
        dest_srt,
        "Spanish HI",
        "es:hi",
        "spa:hi",
        "es.hi",
        "spa.hi",
        "English",
        "en",
        "eng",
        "50",
        "lingarr",
        "10",
        "205",
    ]
    assert captured["env"] == {
        "BAZARR_DIRECTORY": str(tmp_path),
        "BAZARR_EPISODE": video_path,
        "BAZARR_EPISODE_NAME": "Show.S01E01",
        "BAZARR_SUBTITLES": dest_srt,
        "BAZARR_SUBTITLES_LANGUAGE": "Spanish HI",
        "BAZARR_SUBTITLES_LANGUAGE_CODE2": "es:hi",
        "BAZARR_SUBTITLES_LANGUAGE_CODE3": "spa:hi",
        "BAZARR_EPISODE_LANGUAGE": "English",
        "BAZARR_EPISODE_LANGUAGE_CODE2": "en",
        "BAZARR_EPISODE_LANGUAGE_CODE3": "eng",
        "BAZARR_SCORE": "50",
        "BAZARR_PROVIDER": "lingarr",
        "BAZARR_SERIES_ID": "10",
        "BAZARR_EPISODE_ID": "205",
        "BAZARR_FROM_LANGUAGE": "en",
    }
    assert chmod_calls == [dest_srt]


def test_run_post_translation_hook_movie_and_forced_modifier(monkeypatch, tmp_path):
    from subtitles.tools.translate.core import post_translation

    video_path = str(tmp_path / "Movie (2024).mkv")
    dest_srt = str(tmp_path / "Movie (2024).es.forced.srt")

    monkeypatch.setitem(settings.translator, "use_postprocessing", True)
    monkeypatch.setitem(settings.translator, "postprocessing_mode", "global")
    monkeypatch.setitem(settings.general, "use_postprocessing", False)
    monkeypatch.setitem(
        settings.general,
        "postprocessing_cmd",
        "run {{subtitles_language_code2_dot}} {{series_id}} {{episode_id}}",
    )

    captured = {}
    monkeypatch.setattr(
        post_translation,
        "postprocessing",
        lambda args, path, env=None: captured.update({"args": args, "path": path, "env": env}),
    )
    monkeypatch.setattr(post_translation, "set_chmod", lambda subtitles_path: None)

    ran = post_translation.run_post_translation_hook(
        video_path=video_path,
        dest_srt_file=dest_srt,
        from_lang="en",
        orig_to_lang="es",
        forced=True,
        hi=False,
        translator_type="lingarr",
        media_type="movie",
        sonarr_series_id=None,
        sonarr_episode_id=None,
        radarr_id=99,
        metadata={"audio_language": "['Japanese']"},
    )

    assert ran is True
    # Empty series_id placeholder collapses out of pp_replace argv when value is ""
    assert captured["args"] == ["run", "es.forced", "99"]
    assert captured["env"]["BAZARR_SERIES_ID"] == ""
    assert captured["env"]["BAZARR_EPISODE_ID"] == "99"
    assert captured["env"]["BAZARR_SUBTITLES_LANGUAGE"] == "Spanish forced"
    assert captured["env"]["BAZARR_SUBTITLES_LANGUAGE_CODE2"] == "es:forced"
    assert captured["env"]["BAZARR_EPISODE_LANGUAGE_CODE3"] == "jpn"


def test_run_post_translation_hook_real_subprocess_execution(monkeypatch, tmp_path):
    from subtitles.tools.translate.core import post_translation

    video_path = str(tmp_path / "Video File (2025).mkv")
    dest_srt = str(tmp_path / "Video File (2025).es.srt")
    output_json = tmp_path / "hook_output.json"
    hook_script = tmp_path / "hook.py"
    hook_script.write_text(
        "import json, os, sys\n"
        f"open({str(output_json)!r}, 'w', encoding='utf-8').write(json.dumps({{\n"
        "    'argv': sys.argv[1:],\n"
        "    'env': {k: v for k, v in os.environ.items() if k.startswith('BAZARR_')},\n"
        "}))\n",
        encoding="utf-8",
    )
    cmd = f'"{sys.executable}" "{hook_script}" "{{{{episode}}}}" "{{{{subtitles}}}}" "{{{{subtitles_language_code2}}}}"'

    monkeypatch.setitem(settings.translator, "use_postprocessing", True)
    monkeypatch.setitem(settings.translator, "postprocessing_mode", "custom")
    monkeypatch.setitem(settings.translator, "postprocessing_cmd", cmd)
    monkeypatch.setitem(settings.translator, "default_score", 75)
    monkeypatch.setattr(post_translation, "set_chmod", lambda subtitles_path: None)

    ran = post_translation.run_post_translation_hook(
        video_path=video_path,
        dest_srt_file=dest_srt,
        from_lang="en",
        orig_to_lang="es",
        forced=False,
        hi=False,
        translator_type="lingarr",
        media_type="movie",
        sonarr_series_id=None,
        sonarr_episode_id=None,
        radarr_id=42,
        metadata=None,
    )

    assert ran is True
    payload = json.loads(output_json.read_text(encoding="utf-8"))
    assert payload["argv"] == [video_path, dest_srt, "es"]
    assert payload["env"]["BAZARR_EPISODE"] == video_path
    assert payload["env"]["BAZARR_SUBTITLES"] == dest_srt
    assert payload["env"]["BAZARR_SUBTITLES_LANGUAGE_CODE2"] == "es"
    assert payload["env"]["BAZARR_EPISODE_ID"] == "42"
    assert payload["env"]["BAZARR_SCORE"] == "75"


def test_translate_subtitles_file_runs_hook_after_success_and_before_postprocess(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "init", SimpleNamespace(startTime=0))
    from subtitles.tools.translate import main as translate_main
    from api.subtitles import subtitles as subtitles_api

    video_path = str(tmp_path / "Episode.mkv")
    source_srt = str(tmp_path / "Episode.en.srt")
    with open(video_path, "wb") as f:
        f.write(b"video")
    with open(source_srt, "w", encoding="utf-8") as f:
        f.write("1\n00:00:01,000 --> 00:00:02,000\nHello\n")

    call_order = []

    class FakeTranslator:
        def __init__(self, dest_srt_file, **_kwargs):
            self.dest_srt_file = dest_srt_file

        def translate(self, job_id=None):
            call_order.append("translate")
            with open(self.dest_srt_file, "w", encoding="utf-8") as f:
                f.write("1\n00:00:01,000 --> 00:00:02,000\nHola\n")
            return self.dest_srt_file

    monkeypatch.setitem(settings.translator, "translator_type", "lingarr")
    monkeypatch.setattr(translate_main.TranslatorFactory, "create_translator", lambda _t, **kw: FakeTranslator(**kw))
    monkeypatch.setattr(translate_main.jobs_queue, "update_job_name", lambda **_kw: None)
    monkeypatch.setattr(
        translate_main,
        "run_post_translation_hook",
        lambda **kw: call_order.append(("hook", kw["dest_srt_file"])) or True,
    )
    monkeypatch.setattr(
        subtitles_api,
        "postprocess_subtitles",
        lambda dest, *_args: call_order.append(("postprocess", dest)),
    )

    result = translate_main.translate_subtitles_file(
        video_path=video_path,
        source_srt_file=source_srt,
        from_lang="en",
        to_lang="es",
        forced=False,
        hi=False,
        media_type="episode",
        sonarr_series_id=1,
        sonarr_episode_id=2,
        radarr_id=None,
        metadata=SimpleNamespace(sonarrSeriesId=1, audio_language="['English']"),
        job_id=77,
    )

    expected_dest = os.path.join(str(tmp_path), "Episode.Translated.es.srt")
    assert result == expected_dest
    assert call_order == [
        "translate",
        ("hook", expected_dest),
        ("postprocess", expected_dest),
    ]


def test_translate_subtitles_file_skips_hook_when_translation_fails(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "init", SimpleNamespace(startTime=0))
    from subtitles.tools.translate import main as translate_main
    from api.subtitles import subtitles as subtitles_api

    video_path = str(tmp_path / "Episode.mkv")
    source_srt = str(tmp_path / "Episode.en.srt")
    with open(source_srt, "w", encoding="utf-8") as f:
        f.write("1\n00:00:01,000 --> 00:00:02,000\nHello\n")

    class FailingTranslator:
        def translate(self, job_id=None):
            return False

    hook_called = []
    postprocess_called = []

    monkeypatch.setitem(settings.translator, "translator_type", "lingarr")
    monkeypatch.setattr(translate_main.TranslatorFactory, "create_translator", lambda _t, **kw: FailingTranslator())
    monkeypatch.setattr(translate_main.jobs_queue, "update_job_name", lambda **_kw: None)
    monkeypatch.setattr(translate_main, "run_post_translation_hook", lambda **_kw: hook_called.append(True))
    monkeypatch.setattr(subtitles_api, "postprocess_subtitles", lambda *a: postprocess_called.append(True))

    with pytest.raises(RuntimeError):
        translate_main.translate_subtitles_file(
            video_path=video_path,
            source_srt_file=source_srt,
            from_lang="en",
            to_lang="es",
            forced=False,
            hi=False,
            media_type="movie",
            sonarr_series_id=None,
            sonarr_episode_id=None,
            radarr_id=5,
            metadata=None,
            job_id=88,
        )

    assert hook_called == []
    assert postprocess_called == []


def test_postprocessing_without_env_omits_env_kwarg():
    proc = mock.MagicMock()
    proc.communicate.return_value = ("ok", "")
    with mock.patch("os.name", "posix"), mock.patch("subprocess.Popen", return_value=proc) as mock_popen:
        postprocessing(["echo", "hi"], "/tmp/video.mkv")

    _, kwargs = mock_popen.call_args
    assert kwargs["shell"] is False
    assert "env" not in kwargs
