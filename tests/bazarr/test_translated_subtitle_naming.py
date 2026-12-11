# coding=utf-8

from types import SimpleNamespace
import sys

import pytest

from app.config import settings
from languages.custom_lang import CustomLanguage
from subliminal_patch import core
from subtitles.tools.translate import main as translate_main
from subtitles.tools.translate.core.translator_utils import convert_language_codes


def _touch(path, content="1\n00:00:01,000 --> 00:00:02,000\nhi\n"):
    path.write_text(content, encoding="utf-8")


@pytest.mark.parametrize(
    "video_name,to_lang,ext,forced,hi,m49_flag,expected_name",
    [
        ("Movie.mkv", "es", ".srt", False, False, False, "Movie.Translated.es.srt"),
        ("Movie.mkv", "es", ".ass", False, False, False, "Movie.Translated.es.ass"),
        ("Movie.mkv", "es", ".srt", False, True, False, "Movie.Translated.es.hi.srt"),
        ("Movie.mkv", "es", ".srt", True, False, False, "Movie.Translated.es.forced.srt"),
        ("Movie.mkv", "ea", ".srt", False, False, True, "Movie.Translated.es-419.srt"),
        ("Movie.mkv", "ea", ".srt", False, True, True, "Movie.Translated.es-419.hi.srt"),
        ("Movie.mkv", "ea", ".srt", True, False, True, "Movie.Translated.es-419.forced.srt"),
        ("Movie", "es", ".srt", False, False, False, "Movie.Translated.es.srt"),
    ],
)
def test_resolve_dest_srt_file_inserts_translated_marker_variants(
    monkeypatch,
    tmp_path,
    video_name,
    to_lang,
    ext,
    forced,
    hi,
    m49_flag,
    expected_name,
):
    monkeypatch.setitem(settings.general, "subfolder", "current")
    monkeypatch.setitem(settings.general, "use_m49_language_tag", m49_flag)

    video_path = str(tmp_path / video_name)
    lang_obj, _ = convert_language_codes(to_lang, forced=forced, hi=hi)

    dest = translate_main._resolve_dest_srt_file(video_path, lang_obj, ext, forced, hi)

    assert dest == str(tmp_path / expected_name)


def test_resolve_dest_srt_file_respects_custom_target_folders(monkeypatch, tmp_path):
    video_dir = tmp_path / "media"
    video_dir.mkdir()
    video_path = str(video_dir / "Movie.mkv")
    lang_obj, _ = convert_language_codes("es", forced=False, hi=False)

    monkeypatch.setitem(settings.general, "use_m49_language_tag", False)
    monkeypatch.setitem(settings.general, "subfolder", "relative")
    monkeypatch.setitem(settings.general, "subfolder_custom", "subs")

    rel_dest = translate_main._resolve_dest_srt_file(video_path, lang_obj, ".srt", False, False)
    assert rel_dest == str(video_dir / "subs" / "Movie.Translated.es.srt")

    abs_dir = tmp_path / "central_subs"
    monkeypatch.setitem(settings.general, "subfolder", "absolute")
    monkeypatch.setitem(settings.general, "subfolder_custom", str(abs_dir))

    abs_dest = translate_main._resolve_dest_srt_file(video_path, lang_obj, ".srt", False, False)
    assert abs_dest == str(abs_dir / "Movie.Translated.es.srt")


def test_translate_subtitles_file_coexists_with_downloaded_target_subtitle(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "init", SimpleNamespace(startTime=0))
    from api.subtitles import subtitles as subtitles_api

    video_path = tmp_path / "Movie.mkv"
    video_path.write_bytes(b"video")
    downloaded_es = tmp_path / "Movie.es.srt"
    downloaded_es.write_text("1\n00:00:01,000 --> 00:00:02,000\nOriginal descargado\n", encoding="utf-8")
    source_en = tmp_path / "Movie.en.srt"
    source_en.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello world\n", encoding="utf-8")

    class FakeTranslator:
        def __init__(self, dest_srt_file, **_kw):
            self.dest_srt_file = dest_srt_file

        def translate(self, job_id=None):
            with open(self.dest_srt_file, "w", encoding="utf-8") as fh:
                fh.write("1\n00:00:01,000 --> 00:00:02,000\nHola traducido\n")
            return self.dest_srt_file

    monkeypatch.setitem(settings.general, "subfolder", "current")
    monkeypatch.setitem(settings.general, "use_m49_language_tag", False)
    monkeypatch.setitem(settings.translator, "translator_type", "lingarr")
    monkeypatch.setitem(settings.translator, "fallback_translators", [])
    monkeypatch.setattr(translate_main.TranslatorFactory, "create_translator", lambda _t, **kw: FakeTranslator(**kw))
    monkeypatch.setattr(translate_main.jobs_queue, "update_job_name", lambda **_kw: None)
    monkeypatch.setattr(translate_main, "run_post_translation_hook", lambda **_kw: True)
    monkeypatch.setattr(subtitles_api, "postprocess_subtitles", lambda *_a: None)

    result = translate_main.translate_subtitles_file(
        video_path=str(video_path),
        source_srt_file=str(source_en),
        from_lang="en",
        to_lang="es",
        forced=False,
        hi=False,
        media_type="movie",
        sonarr_series_id=None,
        sonarr_episode_id=None,
        radarr_id=99,
        metadata=None,
        original_format=False,
        job_id=701,
    )

    expected_dest = tmp_path / "Movie.Translated.es.srt"
    assert result == str(expected_dest)
    assert expected_dest.is_file()
    assert "Hola traducido" in expected_dest.read_text(encoding="utf-8")
    assert "Original descargado" in downloaded_es.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "filename,expected",
    [
        ("movie.Translated.es-419.srt", "ea"),
        ("movie.Translated.es-419.hi.srt", "ea:HI"),
        ("movie.Translated.es-419.forced.srt", "ea:forced"),
        ("movie.Translated.pt-BR.srt", "pb"),
        ("movie.Translated.zh-TW.srt", "zt"),
    ],
)
def test_custom_language_found_external_with_translated_marker(filename, expected):
    assert CustomLanguage.found_external(filename, filename) == expected


def test_search_external_subtitles_indexes_translated_variants_and_m49(tmp_path):
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"")
    names = (
        "Movie.Translated.es.srt",
        "Movie.Translated.es.hi.srt",
        "Movie.Translated.es.forced.srt",
        "Movie.Translated.es-419.srt",
        "Movie.Translated.es-419.hi.srt",
        "Movie.Translated.es.ass",
    )
    for name in names:
        _touch(tmp_path / name)

    found = core._search_external_subtitles(str(video), match_strictness="strict")

    assert set(found) == set(names)
    for name in names:
        assert found[name] is not None
        assert found[name].alpha3 == "spa"

    assert found["Movie.Translated.es.srt"].hi is False
    assert found["Movie.Translated.es.srt"].forced is False
    assert found["Movie.Translated.es.hi.srt"].hi is True
    assert found["Movie.Translated.es.forced.srt"].forced is True
    assert str(found["Movie.Translated.es-419.srt"].country) == "MX"
    assert found["Movie.Translated.es-419.hi.srt"].hi is True
    assert str(found["Movie.Translated.es-419.hi.srt"].country) == "MX"


@pytest.mark.parametrize("marker", ["Translated", "translated", "TRANSLATED"])
def test_search_external_subtitles_case_insensitive_translated_marker(tmp_path, marker):
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"")
    sub_name = f"Movie.{marker}.es.srt"
    _touch(tmp_path / sub_name)

    found = core._search_external_subtitles(str(video), match_strictness="strict")

    assert list(found) == [sub_name]
    assert found[sub_name].alpha3 == "spa"


def test_search_external_subtitles_coexists_downloaded_and_translated(tmp_path):
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"")
    names = (
        "Movie.es.srt",
        "Movie.Translated.es.srt",
        "Movie.es.hi.srt",
        "Movie.Translated.es.hi.srt",
    )
    for name in names:
        _touch(tmp_path / name)

    found = core._search_external_subtitles(str(video), match_strictness="strict")

    assert set(found) == set(names)
    for name in names:
        assert found[name].alpha3 == "spa"
    assert found["Movie.es.hi.srt"].hi is True
    assert found["Movie.Translated.es.hi.srt"].hi is True


def test_search_external_subtitles_rejects_malformed_and_unrelated_translated_files(tmp_path):
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"")
    for bogus in (
        "OtherMovie.Translated.es.srt",
        "Movie.Translated.srt",
        "Movie.es.Translated.srt",
    ):
        _touch(tmp_path / bogus)

    found = core._search_external_subtitles(str(video), match_strictness="strict")

    assert found == {}


def test_search_external_subtitles_video_stem_ending_with_translated(tmp_path):
    video = tmp_path / "Movie.Translated.mkv"
    video.write_bytes(b"")
    names = ("Movie.Translated.es.srt", "Movie.Translated.Translated.es.srt")
    for name in names:
        _touch(tmp_path / name)

    found = core._search_external_subtitles(str(video), match_strictness="strict")

    assert set(found) == set(names)
    assert found["Movie.Translated.es.srt"].alpha3 == "spa"
    assert found["Movie.Translated.Translated.es.srt"].alpha3 == "spa"
