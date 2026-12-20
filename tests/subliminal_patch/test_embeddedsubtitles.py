# -*- coding: utf-8 -*-
import json
import os
import subprocess

from fese import FFprobeSubtitleStream
from fese import FFprobeVideoContainer
from fese import tags
from fese.exceptions import InvalidSource
from fese.exceptions import LanguageNotFound
import pytest
from subliminal_patch.core import Episode
from subliminal_patch.core import Movie
from subliminal_patch.providers.embeddedsubtitles import (
    _discard_possible_incomplete_subtitles,
)
from subliminal_patch.providers.embeddedsubtitles import _get_extra_release_info
from subliminal_patch.providers.embeddedsubtitles import _get_pretty_release_name
from subliminal_patch.providers.embeddedsubtitles import _MemoizedFFprobeVideoContainer
from subliminal_patch.providers.embeddedsubtitles import _enrich_languages_with_mediainfo
from subliminal_patch.providers.embeddedsubtitles import _rebuild_langs
from subliminal_patch.providers.embeddedsubtitles import EmbeddedSubtitle
from subliminal_patch.providers.embeddedsubtitles import EmbeddedSubtitlesProvider
from subzero.language import Language

tags.Language = Language


@pytest.fixture
def video_single_language(data):
    # Has only ASS streams in english
    return Episode(
        os.path.join(data, "file_1.mkv"),
        "Serial Experiments Lain",
        1,
        1,
        source="Web",
    )


@pytest.fixture
def video_multiple_languages(data):
    # Has SubRip streams in multiple languages
    return Movie(
        os.path.join(data, "file_2.mkv"),
        "I'm No Longer Here",
        year=2019,
        source="Web",
    )


@pytest.fixture
def config(tmpdir):
    return {
        "included_codecs": None,
        "cache_dir": tmpdir,
        "ffprobe_path": None,
        "ffmpeg_path": None,
        "hi_fallback": False,
    }


@pytest.fixture
def video_inexistent(tmpdir):
    return Movie(
        os.path.join(tmpdir, "inexistent_video.mkv"),
        "Dummy",
        year=2021,
        source="Web",
    )


def test_language_is_subzero_type():
    assert tags.Language == Language


def test_init(config):
    with EmbeddedSubtitlesProvider(**config) as provider:
        assert provider is not None


def test_init_empty_included_codecs():
    with EmbeddedSubtitlesProvider(included_codecs=[]) as provider:
        assert provider._included_codecs == {"ass", "subrip", "webvtt", "mov_text"}


def test_init_custom_included_codecs():
    with EmbeddedSubtitlesProvider(included_codecs=["ass"]) as provider:
        assert provider._included_codecs == {"ass"}


def test_inexistent_video(video_inexistent):
    with EmbeddedSubtitlesProvider() as provider:
        subtitles = provider.list_subtitles(video_inexistent, {})
        assert len(subtitles) == 0


@pytest.fixture
def fake_streams():
    return {
        "en_hi": FFprobeSubtitleStream(
            {
                "index": 3,
                "codec_name": "subrip",
                "disposition": {"default": 1, "hearing_impaired": 1},
                "tags": {"language": "eng", "title": "English"},
            }
        ),
        "en": FFprobeSubtitleStream(
            {
                "index": 3,
                "codec_name": "subrip",
                "tags": {"language": "eng", "title": "English"},
            }
        ),
        "tg": FFprobeSubtitleStream(
            {
                "index": 3,
                "codec_name": "subrip",
                "tags": {"language": "fil", "title": "Filipino"},
            }
        ),
        "es_hi": FFprobeSubtitleStream(
            {
                "index": 3,
                "codec_name": "subrip",
                "disposition": {"default": 1, "hearing_impaired": 1},
                "tags": {"language": "spa", "title": "Spanish"},
            }
        ),
        "es": FFprobeSubtitleStream(
            {
                "index": 3,
                "codec_name": "subrip",
                "tags": {"language": "spa", "title": "Spanish"},
            }
        ),
    }


@pytest.mark.parametrize("tags_", [{}, {"language": "und", "title": "Unknown"}])
def test_list_subtitles_unknown_as_fallback(mocker, tags_, video_single_language):
    with EmbeddedSubtitlesProvider(
        unknown_as_fallback=True, fallback_lang="en"
    ) as provider:
        fake = FFprobeSubtitleStream(
            {"index": 3, "codec_name": "subrip", "tags": tags_}
        )
        mocker.patch(
            "subliminal_patch.providers.embeddedsubtitles._MemoizedFFprobeVideoContainer.get_subtitles",
            return_value=[fake],
        )
        result = provider.list_subtitles(
            video_single_language, {Language.fromalpha2("en")}
        )
        assert len(result) == 1


def test_list_subtitles_unknown_as_fallback_w_real_english_subtitles(
    video_single_language, mocker
):
    with EmbeddedSubtitlesProvider(
        unknown_as_fallback=True, fallback_lang="en"
    ) as provider:
        fakes = [
            FFprobeSubtitleStream(
                {"index": 3, "codec_name": "subrip", "tags": {"language": "und"}}
            ),
            FFprobeSubtitleStream(
                {"index": 2, "codec_name": "subrip", "tags": {"language": "eng"}}
            ),
        ]
        mocker.patch(
            "subliminal_patch.providers.embeddedsubtitles._MemoizedFFprobeVideoContainer.get_subtitles",
            return_value=fakes,
        )
        result = provider.list_subtitles(
            video_single_language, {Language.fromalpha2("en")}
        )
        assert len(result) == 1


@pytest.mark.parametrize("tags_", [{}, {"language": "und", "title": "Unknown"}])
def test_list_subtitles_unknown_as_fallback_disabled(tags_):
    with EmbeddedSubtitlesProvider(unknown_as_fallback=False, fallback_lang="en"):
        with pytest.raises(LanguageNotFound):
            assert FFprobeSubtitleStream(
                {"index": 3, "codec_name": "subrip", "tags": tags_}
            )


def test_list_subtitles_hi_fallback_one_stream(
    video_single_language, fake_streams, mocker
):
    with EmbeddedSubtitlesProvider(hi_fallback=True) as provider:
        language = Language.fromalpha2("en")
        mocker.patch(
            "subliminal_patch.providers.embeddedsubtitles._MemoizedFFprobeVideoContainer.get_subtitles",
            return_value=[fake_streams["en_hi"]],
        )
        fake = _MemoizedFFprobeVideoContainer.get_subtitles("")[0]
        assert fake.disposition.hearing_impaired == True
        subs = provider.list_subtitles(video_single_language, {language})
        assert subs[0].language == Language("eng", hi=False)
        assert subs[0].hearing_impaired == False


def test_list_subtitles_custom_language_from_fese(
    video_single_language, fake_streams, mocker
):
    with EmbeddedSubtitlesProvider(hi_fallback=True) as provider:
        language = Language("tgl", "PH")
        mocker.patch(
            "subliminal_patch.providers.embeddedsubtitles._MemoizedFFprobeVideoContainer.get_subtitles",
            return_value=[fake_streams["tg"]],
        )
        assert provider.list_subtitles(video_single_language, {language})


def test_list_subtitles_hi_fallback_multiple_streams(
    video_single_language, fake_streams, mocker
):
    with EmbeddedSubtitlesProvider(hi_fallback=True) as provider:
        language = Language.fromalpha2("en")
        mocker.patch(
            # "fese.FFprobeVideoContainer.get_subtitles",
            "subliminal_patch.providers.embeddedsubtitles._MemoizedFFprobeVideoContainer.get_subtitles",
            return_value=[fake_streams["en_hi"], fake_streams["en"]],
        )
        subs = provider.list_subtitles(video_single_language, {language})
        assert len(subs) == 1
        assert subs[0].language == Language("eng", hi=False)


def test_list_subtitles_hi_fallback_multiple_language_streams(
    video_single_language, fake_streams, mocker
):
    with EmbeddedSubtitlesProvider(hi_fallback=True) as provider:
        languages = {Language.fromalpha2("en"), Language.fromalpha2("es")}
        mocker.patch(
            # "fese.FFprobeVideoContainer.get_subtitles",
            "subliminal_patch.providers.embeddedsubtitles._MemoizedFFprobeVideoContainer.get_subtitles",
            return_value=[
                fake_streams["en_hi"],
                fake_streams["es"],
                fake_streams["es_hi"],
            ],
        )
        subs = provider.list_subtitles(video_single_language, languages)
        assert len(subs) == 2
        assert subs[0].hearing_impaired == False  # English subittle
        assert subs[1].hearing_impaired == False  # Spanish subtitle


def test_list_subtitles_hi_fallback_multiple_language_streams_multiple_input_languages(
    video_single_language, fake_streams, mocker
):
    with EmbeddedSubtitlesProvider(hi_fallback=True) as provider:
        languages = {
            Language.fromalpha2("en"),
            Language.fromalpha2("es"),
            Language("spa", hi=True),
        }
        mocker.patch(
            # "fese.FFprobeVideoContainer.get_subtitles",
            "subliminal_patch.providers.embeddedsubtitles._MemoizedFFprobeVideoContainer.get_subtitles",
            return_value=[
                fake_streams["en_hi"],
                fake_streams["es"],
                fake_streams["es_hi"],
            ],
        )
        subs = provider.list_subtitles(video_single_language, languages)
        assert len(subs) == 3


def test_list_subtitles_hi_fallback_multiple_hi_streams(
    video_single_language, fake_streams, mocker
):
    with EmbeddedSubtitlesProvider(hi_fallback=True) as provider:
        language = Language.fromalpha2("en")
        mocker.patch(
            # "fese.FFprobeVideoContainer.get_subtitles",
            "subliminal_patch.providers.embeddedsubtitles._MemoizedFFprobeVideoContainer.get_subtitles",
            return_value=[fake_streams["en_hi"], fake_streams["en_hi"]],
        )
        subs = provider.list_subtitles(video_single_language, {language})
        assert len(subs) == 2
        assert subs[0].hearing_impaired == False
        assert subs[1].hearing_impaired == False


def test_list_subtitles_only_forced(video_single_language):
    with EmbeddedSubtitlesProvider() as provider:
        language = Language.fromalpha2("en")
        language = Language.rebuild(language, forced=True)
        subs = provider.list_subtitles(video_single_language, {language})
        assert len(subs) == 0


def test_list_subtitles_also_forced(video_single_language):
    with EmbeddedSubtitlesProvider() as provider:
        language_1 = Language.fromalpha2("en")
        language_2 = Language.rebuild(language_1, forced=True)
        subs = provider.list_subtitles(video_single_language, {language_1, language_2})
        assert any(language_1 == sub.language for sub in subs)
        assert any(not sub.language.forced for sub in subs)


def test_list_subtitles_single_language(video_single_language):
    with EmbeddedSubtitlesProvider() as provider:
        subs = provider.list_subtitles(
            video_single_language, {Language.fromalpha2("en")}
        )

        for sub in subs:
            assert sub.language == Language.fromalpha2("en")


def test_list_subtitles_multiple_languages(video_multiple_languages):
    with EmbeddedSubtitlesProvider() as provider:
        languages = {Language.fromalpha2(code) for code in ("en", "it", "fr", "es")} | {
            Language("por", "BR")
        }

        subs = provider.list_subtitles(video_multiple_languages, languages)
        for expected in languages:
            assert any(sub.language == expected for sub in subs)


def test_list_subtitles_wo_ass(video_single_language):
    with EmbeddedSubtitlesProvider(included_codecs=("srt",)) as provider:
        subs = provider.list_subtitles(
            video_single_language, {Language.fromalpha2("en")}
        )
        assert not subs


def test_list_subtitles_wo_srt(video_multiple_languages):
    with EmbeddedSubtitlesProvider(included_codecs=("ass",)) as provider:
        subs = provider.list_subtitles(
            video_multiple_languages, {Language.fromalpha2("en")}
        )
        assert not subs


def test_get_pretty_release_name():
    stream = FFprobeSubtitleStream(
        {
            "index": 1,
            "codec_name": "subrip",
            "tags": {"language": "eng", "title": "forced"},
        }
    )
    container = FFprobeVideoContainer("foo.mkv")
    assert _get_pretty_release_name(stream, container) == "foo.en.forced.srt"


def test_get_extra_release_info_with_duration():
    stream = FFprobeSubtitleStream(
        {
            "index": 1,
            "codec_name": "subrip",
            "duration": "6138",
            "tags": {"language": "eng"},
        }
    )
    assert _get_extra_release_info(stream) == ["Duration: 1:42:18"]


def test_get_extra_release_info_without_duration():
    stream = FFprobeSubtitleStream(
        {
            "index": 1,
            "codec_name": "subrip",
            "tags": {"language": "eng"},
        }
    )
    assert _get_extra_release_info(stream) == []


def test_get_extra_release_info_mkv_tag_duration_wins_over_container_duration():
    stream = FFprobeSubtitleStream(
        {
            "index": 1,
            "codec_name": "subrip",
            "duration": "6138",
            "tags": {"language": "eng", "DURATION": "00:05:00.000000000"},
        }
    )
    assert _get_extra_release_info(stream) == ["Duration: 0:05:00"]


def test_get_extra_release_info_mkv_language_suffixed_tag_wins_over_container_duration():
    stream = FFprobeSubtitleStream(
        {
            "index": 1,
            "codec_name": "subrip",
            "duration": "6138",
            "tags": {"language": "eng", "DURATION-eng": "00:05:00.000000000"},
        }
    )
    assert _get_extra_release_info(stream) == ["Duration: 0:05:00"]


@pytest.mark.parametrize(
    "language_ietf,title,expected_language",
    [
        ("zh-Hans", "中文（繁體）", Language("zho")),
        ("zh-Hant", "中文（简体）", Language("zho", "TW")),
    ],
)
def test_rebuild_langs_prefers_chinese_language_ietf_over_title_markers(
    language_ietf, title, expected_language
):
    stream = FFprobeSubtitleStream(
        {
            "index": 1,
            "codec_name": "subrip",
            "tags": {
                "language": "chi",
                "language_ietf": language_ietf,
                "title": title,
            },
        }
    )

    _rebuild_langs([stream])

    assert stream.language == expected_language


@pytest.mark.parametrize(
    "title,expected_language",
    [
        ("中文（简体）", Language("zho")),
        ("中文（繁體）", Language("zho", "TW")),
        ("中文（繁体）", Language("zho", "TW")),
    ],
)
def test_rebuild_langs_detects_chinese_script_from_title(title, expected_language):
    stream = FFprobeSubtitleStream(
        {
            "index": 1,
            "codec_name": "subrip",
            "tags": {"language": "chi", "title": title},
        }
    )

    _rebuild_langs([stream])

    assert stream.language == expected_language


def test_get_subtitle_path_rebuilds_chinese_streams_before_cache_extraction(
    tmpdir, mocker
):
    container = FFprobeVideoContainer("foo.mkv")
    selected_stream = FFprobeSubtitleStream(
        {
            "index": 1,
            "codec_name": "subrip",
            "tags": {"language": "chi", "title": "中文（简体）"},
        }
    )
    _rebuild_langs([selected_stream])
    subtitle = EmbeddedSubtitle(selected_stream, container, {"hash"}, "series")
    cache_streams = [
        FFprobeSubtitleStream(
            {
                "index": 1,
                "codec_name": "subrip",
                "tags": {"language": "chi", "title": "中文（简体）"},
            }
        ),
        FFprobeSubtitleStream(
            {
                "index": 2,
                "codec_name": "subrip",
                "tags": {"language": "chi", "title": "中文（繁體）"},
            }
        ),
    ]
    extracted_suffixes = {}

    def copy_subtitles(subtitles, *args, **kwargs):
        extracted_suffixes.update(
            {stream.index: stream.suffix for stream in subtitles}
        )
        return {
            stream.index: tmpdir.join(stream.suffix).strpath
            for stream in subtitles
        }

    mocker.patch.object(container, "get_subtitles", return_value=cache_streams)
    mocker.patch.object(container, "copy_subtitles", side_effect=copy_subtitles)

    with EmbeddedSubtitlesProvider(cache_dir=tmpdir) as provider:
        provider._get_subtitle_path(subtitle)

    assert extracted_suffixes[1] == "zh.srt"
    assert extracted_suffixes[2] == "zh-TW.srt"


def test_download_subtitle_multiple(video_multiple_languages):
    with EmbeddedSubtitlesProvider() as provider:
        languages = {Language.fromalpha2(code) for code in ("en", "it", "fr")} | {
            Language("por", "BR")
        }

        subs = provider.list_subtitles(video_multiple_languages, languages)
        for sub in subs:
            provider.download_subtitle(sub)
            assert sub.is_valid()


def test_download_subtitle_single(video_single_language):
    with EmbeddedSubtitlesProvider() as provider:
        subtitle = provider.list_subtitles(
            video_single_language, {Language.fromalpha2("en")}
        )[0]
        provider.download_subtitle(subtitle)
        assert subtitle.is_valid()


def test_download_subtitle_single_is_ass(video_single_language):
    with EmbeddedSubtitlesProvider() as provider:
        subtitle = provider.list_subtitles(
            video_single_language, {Language.fromalpha2("en")}
        )[0]
        provider.download_subtitle(subtitle)
        assert subtitle.is_valid()

        assert subtitle.format == "srt"

        subtitle.use_original_format = True

        assert subtitle.format == "ass"


def test_memoized(video_single_language, mocker):
    with EmbeddedSubtitlesProvider() as provider:
        provider.list_subtitles(video_single_language, {Language.fromalpha2("en")})

    with EmbeddedSubtitlesProvider() as provider:
        mocker.patch("fese.FFprobeVideoContainer.get_subtitles")
        assert (
            provider.list_subtitles(video_single_language, {Language.fromalpha2("en")})[
                0
            ]
            is not None
        )


@pytest.mark.parametrize(
    "number_of_frames,expected_len",
    [((34, 811), 1), ((0, 0), 2), ((811, 34), 1), ((900, 1000), 2), ((0, 900), 1)],
)
def test_discard_possible_incomplete_subtitles(number_of_frames, expected_len):
    subtitle_1 = FFprobeSubtitleStream(
        {
            "index": 1,
            "codec_name": "subrip",
            "codec_long_name": "SubRip subtitle",
            "disposition": {},
            "tags": {"language": "eng", "NUMBER_OF_FRAMES": number_of_frames[0]},
        }
    )
    subtitle_2 = FFprobeSubtitleStream(
        {
            "index": 2,
            "codec_name": "subrip",
            "codec_long_name": "SubRip subtitle",
            "disposition": {},
            "tags": {"language": "eng", "NUMBER_OF_FRAMES": number_of_frames[1]},
        }
    )
    new_list = _discard_possible_incomplete_subtitles([subtitle_1, subtitle_2])
    assert len(new_list) == expected_len


def _make_mkv_subtitle(
    index,
    language,
    *,
    track_duration=None,
    frames=None,
    container_seconds=None,
    forced=False,
):
    tags = {"language": language}
    if track_duration is not None:
        tags["DURATION"] = track_duration
    if frames is not None:
        tags["NUMBER_OF_FRAMES"] = frames
    data = {
        "index": index,
        "codec_name": "ass",
        "codec_long_name": "SubStation Alpha",
        "disposition": {"forced": 1} if forced else {},
        "tags": tags,
    }
    if container_seconds is not None:
        data["duration"] = str(container_seconds)
    return FFprobeSubtitleStream(data)


def test_discard_incomplete_subtitles_keeps_full_tracks_despite_frame_gap():
    # Reproduces the report where a dialogue-only Spanish track (447 entries) was
    # discarded because a same-file English signs track had 11909 entries. Both
    # tracks cover the whole episode, so both must be kept.
    container_seconds = 1421.101
    streams = [
        _make_mkv_subtitle(
            3,
            "spa",
            track_duration="00:23:35.310000000",
            frames=447,
            container_seconds=container_seconds,
        ),
        _make_mkv_subtitle(
            4,
            "spa",
            track_duration="00:23:23.900000000",
            frames=467,
            container_seconds=container_seconds,
        ),
        _make_mkv_subtitle(
            6,
            "eng",
            track_duration="00:23:24.640000000",
            frames=11909,
            container_seconds=container_seconds,
        ),
    ]

    result = _discard_possible_incomplete_subtitles(streams)

    assert [stream.index for stream in result] == [3, 4, 6]


@pytest.mark.parametrize(
    "track_seconds,expected_kept",
    [(800, True), (801, True), (799, False)],
)
def test_discard_incomplete_subtitles_duration_tolerance_boundary(
    track_seconds, expected_kept
):
    # Container is 1000 seconds, so the tolerance (0.8) boundary is 800 seconds.
    # Frame counts are equal, so only the duration check can discard the candidate.
    track_duration = f"00:{track_seconds // 60:02d}:{track_seconds % 60:02d}.000000000"
    full = _make_mkv_subtitle(
        1,
        "eng",
        track_duration="00:16:40.000000000",
        frames=500,
        container_seconds=1000,
    )
    candidate = _make_mkv_subtitle(
        2,
        "eng",
        track_duration=track_duration,
        frames=500,
        container_seconds=1000,
    )

    result = _discard_possible_incomplete_subtitles([full, candidate])

    assert (candidate in result) is expected_kept
    assert full in result


def test_discard_incomplete_subtitles_drops_truncated_track_with_matching_frames():
    # Frame counts alone cannot see that the second track stops after 10 minutes.
    container_seconds = 1421.101
    complete = _make_mkv_subtitle(
        1,
        "spa",
        track_duration="00:23:35.310000000",
        frames=900,
        container_seconds=container_seconds,
    )
    truncated = _make_mkv_subtitle(
        2,
        "spa",
        track_duration="00:10:00.000000000",
        frames=900,
        container_seconds=container_seconds,
    )

    result = _discard_possible_incomplete_subtitles([complete, truncated])

    assert [stream.index for stream in result] == [1]


def test_discard_incomplete_subtitles_uses_language_suffixed_duration_tag():
    # mkvmerge often writes the per-track tag with a language suffix.
    container_seconds = 1421.101
    complete = FFprobeSubtitleStream(
        {
            "index": 1,
            "codec_name": "ass",
            "disposition": {},
            "duration": str(container_seconds),
            "tags": {
                "language": "eng",
                "DURATION-eng": "00:23:35.310000000",
                "NUMBER_OF_FRAMES": 900,
            },
        }
    )
    truncated = FFprobeSubtitleStream(
        {
            "index": 2,
            "codec_name": "ass",
            "disposition": {},
            "duration": str(container_seconds),
            "tags": {
                "language": "eng",
                "DURATION-eng": "00:05:00.000000000",
                "NUMBER_OF_FRAMES": 900,
            },
        }
    )

    result = _discard_possible_incomplete_subtitles([complete, truncated])

    assert [stream.index for stream in result] == [1]


def test_discard_incomplete_subtitles_compares_only_same_language():
    # With no duration info, a Spanish track must not be compared against the
    # much larger English track in the same container.
    streams = [
        _make_mkv_subtitle(1, "eng", frames=11909),
        _make_mkv_subtitle(2, "spa", frames=447),
    ]

    result = _discard_possible_incomplete_subtitles(streams)

    assert [stream.index for stream in result] == [1, 2]


def test_discard_incomplete_subtitles_frame_fallback_within_language():
    streams = [
        _make_mkv_subtitle(1, "spa", frames=11909),
        _make_mkv_subtitle(2, "spa", frames=447),
        _make_mkv_subtitle(3, "eng", frames=447),
    ]

    result = _discard_possible_incomplete_subtitles(streams)

    assert [stream.index for stream in result] == [1, 3]


def test_discard_incomplete_subtitles_forced_is_kept_and_not_a_reference():
    streams = [
        _make_mkv_subtitle(1, "eng", frames=11909, forced=True),
        _make_mkv_subtitle(2, "eng", frames=1000),
    ]
    # The provider rebuilds languages from dispositions before discarding.
    _rebuild_langs(streams)

    result = _discard_possible_incomplete_subtitles(streams)

    assert [stream.index for stream in result] == [1, 2]


def test_discard_incomplete_subtitles_falls_back_to_frames_without_container_duration():
    # Track duration exists but the container duration is unknown, so the
    # duration check cannot run and frame counts decide instead.
    streams = [
        _make_mkv_subtitle(1, "eng", track_duration="00:05:00.000000000", frames=1000),
        _make_mkv_subtitle(2, "eng", track_duration="00:05:00.000000000", frames=1000),
    ]

    result = _discard_possible_incomplete_subtitles(streams)

    assert [stream.index for stream in result] == [1, 2]


@pytest.mark.parametrize(
    "language_ietf,title",
    [
        ("zh-HK", None),
        ("zh-MO", None),
        ("yue", None),
        (None, "Chinese（Hong Kong Sar China）"),
        (None, "粵語"),
        (None, "粤语"),
        (None, "Cantonese"),
    ],
)
def test_rebuild_langs_detects_cantonese_as_distinct_from_chinese(
    language_ietf, title
):
    tags = {"language": "chi"}
    if language_ietf:
        tags["language_ietf"] = language_ietf
    if title:
        tags["title"] = title
    stream = FFprobeSubtitleStream(
        {"index": 1, "codec_name": "subrip", "tags": tags}
    )

    _rebuild_langs([stream])

    assert stream.language == Language("zho", "HK")
    assert stream.language != Language("zho")
    assert stream.language != Language("zho", "TW")


def test_rebuild_langs_keeps_mandarin_track_when_cantonese_listed_first():
    cantonese = FFprobeSubtitleStream(
        {
            "index": 33,
            "codec_name": "subrip",
            "tags": {
                "language": "chi",
                "title": "Chinese（Hong Kong Sar China）",
            },
        }
    )
    mandarin = FFprobeSubtitleStream(
        {
            "index": 34,
            "codec_name": "subrip",
            "tags": {"language": "chi", "title": "中文（繁體）"},
        }
    )

    _rebuild_langs([cantonese, mandarin])

    assert cantonese.language == Language("zho", "HK")
    assert cantonese.language != Language("zho")
    assert mandarin.language == Language("zho", "TW")
    assert cantonese.language.alpha2 == "zh"
    assert cantonese.language.country == "HK"


def test_cantonese_language_is_offered_by_provider():
    assert Language("zho", "HK") in EmbeddedSubtitlesProvider.languages


def _chinese_stream(index, **tags):
    return FFprobeSubtitleStream(
        {"index": index, "codec_name": "subrip", "tags": {"language": "chi", **tags}}
    )


@pytest.mark.parametrize(
    "mediainfo_language,expected_language",
    [
        ("zh-Hans", Language("zho")),
        ("zh-Hans-CN", Language("zho")),
        ("zh-Hant", Language("zho", "TW")),
        ("zh-Hant-TW", Language("zho", "TW")),
        ("zh-HK", Language("zho", "HK")),
    ],
)
def test_mediainfo_chinese_script_tags_map_to_bazarr_languages(
    mocker, mediainfo_language, expected_language
):
    # mediainfo reports BCP-47 script subtags that ffprobe drops. Bazarr models
    # Chinese variants as zho / zho-TW / zho-HK, so the stream must end up on
    # one of those, not on zho;script=Hans/Hant which no profile can match.
    stream = _chinese_stream(40)
    mocker.patch(
        "subliminal_patch.providers.embeddedsubtitles._mediainfo_languages_by_stream_order",
        return_value={40: mediainfo_language},
    )

    _enrich_languages_with_mediainfo([stream], "video.mkv", "mediainfo")
    _rebuild_langs([stream])

    assert stream.language == expected_language
    assert stream.language.script is None


@pytest.mark.parametrize("mediainfo_language", ["zh", "en"])
def test_mediainfo_without_chinese_variant_keeps_ffprobe_language(
    mocker, mediainfo_language
):
    stream = _chinese_stream(40)
    mocker.patch(
        "subliminal_patch.providers.embeddedsubtitles._mediainfo_languages_by_stream_order",
        return_value={40: mediainfo_language},
    )

    _enrich_languages_with_mediainfo([stream], "video.mkv", "mediainfo")

    assert stream.language == Language("zho")


def test_mediainfo_still_refines_non_chinese_regions(mocker):
    stream = FFprobeSubtitleStream(
        {"index": 33, "codec_name": "subrip", "tags": {"language": "por"}}
    )
    mocker.patch(
        "subliminal_patch.providers.embeddedsubtitles._mediainfo_languages_by_stream_order",
        return_value={33: "pt-BR"},
    )

    _enrich_languages_with_mediainfo([stream], "video.mkv", "mediainfo")

    assert stream.language == Language("por", "BR")


@pytest.mark.parametrize(
    "requested,expected_index",
    [(Language("zho"), 40), (Language("zho", "TW"), 41)],
)
def test_query_with_mediainfo_returns_requested_chinese_variant(
    mocker, requested, expected_index
):
    # Real-world layout: two Chinese tracks tagged only "chi" with no title,
    # telling Simplified and Traditional apart only through LanguageIETF.
    container = mocker.MagicMock(path="video.mkv")
    container.get_subtitles.return_value = [_chinese_stream(40), _chinese_stream(41)]
    mocker.patch(
        "subliminal_patch.providers.embeddedsubtitles._get_memoized_video_container",
        return_value=container,
    )
    mocker.patch(
        "subliminal_patch.providers.embeddedsubtitles._mediainfo_languages_by_stream_order",
        return_value={40: "zh-Hans", 41: "zh-Hant"},
    )

    with EmbeddedSubtitlesProvider(mediainfo_path="mediainfo") as provider:
        subtitles = provider.query("video.mkv", {requested}, "series")

    assert [subtitle.stream.index for subtitle in subtitles] == [expected_index]


def _mediainfo_result(mocker, languages_by_order):
    tracks = [{"@type": "General"}] + [
        {"@type": "Text", "StreamOrder": str(order), "Language": language}
        for order, language in languages_by_order.items()
    ]
    return mocker.patch(
        "subliminal_patch.providers.embeddedsubtitles.subprocess.run",
        return_value=mocker.Mock(stdout=json.dumps({"media": {"track": tracks}}).encode()),
    )


def _eng_us_streams():
    return [
        FFprobeSubtitleStream(
            {
                "index": 5,
                "codec_name": "subrip",
                "disposition": {"forced": 1},
                "tags": {"language": "eng", "title": "English (United States) [Forced]"},
            }
        ),
        FFprobeSubtitleStream(
            {
                "index": 6,
                "codec_name": "subrip",
                "disposition": {"hearing_impaired": 1},
                "tags": {"language": "eng", "title": "English (United States) [SDH]"},
            }
        ),
    ]


def test_enrich_keeps_ffprobe_language_for_region_not_offered(mocker):
    streams = _eng_us_streams()
    _mediainfo_result(mocker, {5: "en-US", 6: "en-US"})

    _enrich_languages_with_mediainfo(streams, "/fake.mkv", "/usr/bin/mediainfo")
    _rebuild_langs(streams)

    for stream in streams:
        assert stream.language.alpha3 == "eng"
        assert stream.language.country is None


def test_enrich_refines_region_offered_by_provider(mocker):
    stream = FFprobeSubtitleStream(
        {
            "index": 3,
            "codec_name": "subrip",
            "tags": {"language": "por", "title": "Portuguese"},
        }
    )
    _mediainfo_result(mocker, {3: "pt-BR"})

    _enrich_languages_with_mediainfo([stream], "/fake.mkv", "/usr/bin/mediainfo")

    assert stream.language == Language("por", "BR")


def test_query_returns_en_us_track_when_mediainfo_enabled(mocker):
    mocker.patch(
        "subliminal_patch.providers.embeddedsubtitles.EmbeddedSubtitlesProvider.initialize"
    )
    provider = EmbeddedSubtitlesProvider(
        ffprobe_path="/usr/bin/ffprobe",
        mediainfo_path="/usr/bin/mediainfo",
        hi_fallback=True,
    )
    container = mocker.Mock(path="/fake/episode.mkv", info=None)
    container.get_subtitles.return_value = _eng_us_streams()
    mocker.patch(
        "subliminal_patch.providers.embeddedsubtitles._get_memoized_video_container",
        return_value=container,
    )
    _mediainfo_result(mocker, {5: "en-US", 6: "en-US"})

    subtitles = provider.query("/fake/episode.mkv", {Language("eng")}, "series")

    assert [subtitle.stream.index for subtitle in subtitles] == [6]


def _probe_result(mocker, *languages):
    streams = [
        {
            "index": index,
            "codec_type": "subtitle",
            "codec_name": "subrip",
            "tags": {"language": language, "title": language},
        }
        for index, language in enumerate(languages, start=2)
    ]
    return mocker.Mock(stdout=json.dumps({"streams": streams}).encode())


def test_memoized_container_probes_a_file_only_once(mocker, tmp_path):
    video = tmp_path / "video.mkv"
    video.write_bytes(b"x" * 100)
    run = mocker.patch(
        "fese.container.subprocess.run", return_value=_probe_result(mocker, "eng")
    )

    container = _MemoizedFFprobeVideoContainer(str(video))
    first = container.get_subtitles()
    second = container.get_subtitles()

    assert run.call_count == 1
    assert [s.index for s in first] == [s.index for s in second] == [2]
    assert first is not second  # callers get their own list


@pytest.mark.parametrize("change", ["size", "mtime"])
def test_memoized_container_probes_again_when_the_file_changes(
    mocker, tmp_path, change
):
    video = tmp_path / "video.mkv"
    video.write_bytes(b"x" * 100)
    run = mocker.patch(
        "fese.container.subprocess.run",
        side_effect=[_probe_result(mocker, "eng"), _probe_result(mocker, "eng", "spa")],
    )

    container = _MemoizedFFprobeVideoContainer(str(video))
    assert len(container.get_subtitles()) == 1

    if change == "size":
        video.write_bytes(b"x" * 101)
    else:
        stat = video.stat()
        os.utime(video, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))

    assert len(container.get_subtitles()) == 2
    assert run.call_count == 2


def test_memoized_container_does_not_remember_failed_probes(mocker, tmp_path):
    video = tmp_path / "video.mkv"
    video.write_bytes(b"x" * 100)
    run = mocker.patch(
        "fese.container.subprocess.run",
        side_effect=[
            subprocess.CalledProcessError(1, "ffprobe"),
            _probe_result(mocker, "eng"),
        ],
    )

    container = _MemoizedFFprobeVideoContainer(str(video))
    with pytest.raises(InvalidSource):
        container.get_subtitles()

    assert len(container.get_subtitles()) == 1
    assert len(container.get_subtitles()) == 1
    assert run.call_count == 2


def test_memoized_container_does_not_remember_inexistent_files(mocker, tmp_path):
    run = mocker.patch(
        "fese.container.subprocess.run", return_value=_probe_result(mocker, "eng")
    )

    container = _MemoizedFFprobeVideoContainer(str(tmp_path / "missing.mkv"))
    container.get_subtitles()
    container.get_subtitles()

    assert run.call_count == 2


def test_memoized_streams_are_not_changed_by_a_previous_search(mocker, tmp_path):
    video = tmp_path / "video.mkv"
    video.write_bytes(b"x" * 100)
    streams = [{"index": 2, "codec_type": "subtitle", "codec_name": "subrip",
                "tags": {"language": "eng", "title": "English SDH"}}]
    run = mocker.patch(
        "fese.container.subprocess.run",
        return_value=mocker.Mock(stdout=json.dumps({"streams": streams}).encode()),
    )
    provider = EmbeddedSubtitlesProvider(hi_fallback=True)
    languages = {Language.fromalpha2("en")}

    first = provider.query(str(video), languages, "movie")
    second = provider.query(str(video), languages, "movie")

    assert run.call_count == 1
    assert [(s.id, s.language, s.hearing_impaired) for s in first] == \
        [(s.id, s.language, s.hearing_impaired) for s in second]
    assert len(second) == 1
