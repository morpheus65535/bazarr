import logging
from types import SimpleNamespace

import pytest
from subzero.language import Language

from subtitles.download import (
    _extract_and_translate_embedded_fallback,
    _profile_code2,
    _find_embedded_fallback_source,
    generate_subtitles,
)


def test_find_embedded_fallback_source_selects_matching_indexed_embedded_track(mocker):
    video = SimpleNamespace(sonarrEpisodeId=99)
    get_subtitles = mocker.patch(
        "subtitles.workflows.steps.embedded.get_subtitles",
        return_value=[
            {"id": 1, "code3": "eng", "embedded_track_id": None},
            {"id": 2, "code3": "fra", "embedded_track_id": 4},
            {"id": 3, "code3": "eng", "embedded_track_id": 7},
        ],
    )

    result = _find_embedded_fallback_source(video, "en", "series")

    assert result["id"] == 3
    get_subtitles.assert_called_once_with(sonarr_episode_id=99)


def test_find_embedded_fallback_source_uses_movie_id(mocker):
    video = SimpleNamespace(radarrId=42)
    get_subtitles = mocker.patch(
        "subtitles.workflows.steps.embedded.get_subtitles",
        return_value=[{"id": 5, "code3": "eng", "embedded_track_id": 8}],
    )

    result = _find_embedded_fallback_source(video, "en", "movie")

    assert result["id"] == 5
    get_subtitles.assert_called_once_with(radarr_id=42)


def test_find_embedded_fallback_source_ignores_unindexed_or_other_language_tracks(mocker):
    video = SimpleNamespace(radarrId=42)
    mocker.patch(
        "subtitles.workflows.steps.embedded.get_subtitles",
        return_value=[
            {"id": 1, "code3": "eng", "embedded_track_id": None},
            {"id": 2, "code3": "fra", "embedded_track_id": 7},
        ],
    )

    assert _find_embedded_fallback_source(video, "en", "movie") is None


def test_embedded_fallback_uses_shared_extractor_then_translates(mocker):
    extracted = {}

    def extract_source(subtitles_id, media_type, directory, job_id=None):
        extracted["path"] = f"{directory}/movie.en.srt"
        return SimpleNamespace(path=extracted["path"])

    extract = mocker.patch("subtitles.embedded.extract_embedded_source", side_effect=extract_source)
    keep = mocker.patch("subtitles.embedded.keep_extracted_track")
    translate = mocker.patch(
        "subtitles.workflows.steps.embedded.translate_fallback_source",
        return_value="/media/movie.fr.srt",
    )

    result = _extract_and_translate_embedded_fallback(
        subtitles_id=7,
        video_path="/media/movie.mkv",
        from_lang="en",
        to_lang="fr",
        forced=False,
        hi=False,
        media_type="movie",
        sonarr_series_id=None,
        sonarr_episode_id=None,
        radarr_id=42,
        sportarr_league_id=None,
        sports_event_id=None,
        original_format=False,
        job_id=123,
        keep_source=False,
    )

    assert result == "/media/movie.fr.srt"
    assert extract.call_count == 1
    assert (extract.call_args.kwargs["subtitles_id"], extract.call_args.kwargs["media_type"],
            extract.call_args.kwargs["job_id"]) == (7, "movie", 123)
    keep.assert_not_called()
    translate.assert_called_once_with(
        video_path="/media/movie.mkv",
        source_srt_file=extracted["path"],
        from_lang="en",
        to_lang="fr",
        forced=False,
        hi=False,
        media_type="movie",
        sonarr_series_id=None,
        sonarr_episode_id=None,
        radarr_id=42,
        sportarr_league_id=None,
        sports_event_id=None,
        original_format=False,
        job_id=123,
    )


def test_embedded_fallback_without_job_id_queues_combined_operation(mocker):
    enqueue = mocker.patch("subtitles.workflows.steps.embedded.jobs_queue.add_job_from_function", return_value=1)
    extract = mocker.patch("subtitles.embedded.extract_embedded_source")
    translate = mocker.patch("subtitles.workflows.steps.embedded.translate_fallback_source")

    result = _extract_and_translate_embedded_fallback(
        subtitles_id=7,
        video_path="/media/movie.mkv",
        from_lang="en",
        to_lang="fr",
        forced=False,
        hi=False,
        media_type="movie",
        sonarr_series_id=None,
        sonarr_episode_id=None,
        radarr_id=42,
        original_format=False,
    )

    assert result is True
    enqueue.assert_called_once()
    extract.assert_not_called()
    translate.assert_not_called()


def _fallback_search(mocker):
    class Video:
        original_path = "/media/Movie.mkv"
        radarrId = 42
        sonarrEpisodeId = None
        sonarrSeriesId = None

    video = Video()
    pool = SimpleNamespace(providers=["test-provider"])
    settings = mocker.MagicMock()
    settings.general.utf8_encode = False
    settings.general.minimum_score = 90
    settings.general.minimum_score_movie = 70
    settings.general.subzero_mods = ""
    settings.general.chmod_enabled = False
    settings.translator.translate_fallback_enabled = True
    settings.translator.translate_fallback_source_language = "en"
    settings.embeddedsubtitles.prefer_embedded = False

    mocker.patch("subtitles.pool._update_pool", return_value=False)
    mocker.patch("subtitles.workflows.engine.settings", settings)
    mocker.patch("subtitles.workflows.default.settings", settings)
    mocker.patch("subtitles.workflows.steps.providers.settings", settings)
    mocker.patch("subtitles.workflows.steps.translate.settings", settings)
    mocker.patch("subtitles.workflows.engine.get_array_from", return_value=[])
    mocker.patch("subtitles.workflows.engine.get_profiles_list", return_value={"originalFormat": False, "items": []})
    mocker.patch("subtitles.workflows.engine._get_pool", return_value=pool)
    mocker.patch("subtitles.download._get_language_obj", return_value={Language("fra")})
    mocker.patch("subtitles.workflows.engine._set_forced_providers")
    mocker.patch("subtitles.workflows.engine._get_scores", return_value=(0, 100, {}))
    mocker.patch("subtitles.workflows.engine.get_video", return_value=video)
    mocker.patch("subtitles.workflows.steps.providers.get_target_folder", return_value=None)
    download = mocker.patch("subtitles.workflows.steps.providers.download_best_subtitles")
    find_source = mocker.patch("subtitles.workflows.steps.embedded.find_embedded_fallback_source", return_value=None)
    extract = mocker.patch("subtitles.workflows.steps.embedded.extract_and_translate_embedded_fallback")
    translate = mocker.patch("subtitles.workflows.steps.translate.translate_fallback_source")
    save = mocker.patch("subtitles.workflows.steps.providers.save_subtitles", return_value=[])
    process = mocker.patch("subtitles.processing.process_subtitle")
    # Gap fix G2: a translation source and a translation are processed and yielded without process_subtitle.
    process_source = mocker.patch("subtitles.workflows.engine.process_artifact",
                                  side_effect=lambda ctx, artifact, final_steps=True: SimpleNamespace(
                                      name=f"source:{artifact.path}"))
    process_translation = mocker.patch("subtitles.workflows.engine._process_translation",
                                       side_effect=lambda ctx, attempt, artifact: f"translation:{artifact.path}")
    mocker.patch("subtitles.workflows.engine.subliminal")

    return SimpleNamespace(
        video=video,
        settings=settings,
        download=download,
        find_source=find_source,
        extract=extract,
        translate=translate,
        save=save,
        process=process,
        process_source=process_source,
        process_translation=process_translation,
    )


def _translated(path):
    """Build what the translator returns: the file and its history description."""
    from subtitles.tools.translate.main import TranslatedFile
    return TranslatedFile(path=path, history=SimpleNamespace(message="translated"))


def _run_fallback_search(job_id=99, target="fr", **kwargs):
    return list(generate_subtitles(
        path="/media/Movie.mkv",
        languages=[(target, "False", "False")],
        audio_language="English",
        sceneName=None,
        title="Movie",
        media_type="movie",
        profile_id=1,
        job_id=job_id,
        **kwargs,
    ))


def test_generate_subtitles_uses_embedded_fallback_when_providers_miss(mocker):
    ctx = _fallback_search(mocker)
    ctx.download.side_effect = [{ctx.video: []}, {ctx.video: []}]
    ctx.find_source.return_value = {"id": 7, "code3": "eng", "embedded_track_id": 3}
    ctx.extract.return_value = _translated("/media/Movie.fr.srt")

    _run_fallback_search()

    ctx.find_source.assert_called_once_with(ctx.video, "en", "movie", False)
    ctx.extract.assert_called_once_with(
        subtitles_id=7,
        video_path="/media/Movie.mkv",
        from_lang="en",
        to_lang="fr",
        forced=False,
        hi=False,
        media_type="movie",
        sonarr_series_id=None,
        sonarr_episode_id=None,
        radarr_id=42,
        sportarr_league_id=None,
        sports_event_id=None,
        original_format=False,
        job_id=99,
        # The default workflow does not keep the extracted track (gap fix G9).
        keep_source=False,
    )


def test_generate_subtitles_translates_downloaded_source_fallback(mocker):
    ctx = _fallback_search(mocker)
    ctx.download.side_effect = [
        {ctx.video: []},
        {ctx.video: [SimpleNamespace(format="srt", mods=None)]},
    ]
    ctx.save.return_value = [
        SimpleNamespace(language=Language("eng"), storage_path="/media/Movie.en.srt", matches=set()),
    ]
    ctx.translate.return_value = _translated("/media/Movie.fr.srt")

    _run_fallback_search()

    ctx.find_source.assert_not_called()
    ctx.save.assert_called_once()
    ctx.translate.assert_called_once_with(
        video_path="/media/Movie.mkv",
        source_srt_file="/media/Movie.en.srt",
        from_lang="en",
        to_lang="fr",
        forced=False,
        hi=False,
        media_type="movie",
        sonarr_series_id=None,
        sonarr_episode_id=None,
        radarr_id=42,
        sportarr_league_id=None,
        sports_event_id=None,
        original_format=False,
        job_id=99,
    )
    ctx.process.assert_not_called()


def test_generate_subtitles_skips_fallback_when_disabled(mocker):
    ctx = _fallback_search(mocker)
    ctx.settings.translator.translate_fallback_enabled = False
    ctx.download.side_effect = [{ctx.video: []}]

    _run_fallback_search()

    assert ctx.download.call_count == 1
    ctx.find_source.assert_not_called()
    ctx.translate.assert_not_called()


def test_generate_subtitles_skips_fallback_when_no_source_is_available(mocker):
    ctx = _fallback_search(mocker)
    ctx.download.side_effect = [{ctx.video: []}, {ctx.video: []}]

    _run_fallback_search()

    ctx.find_source.assert_called_once_with(ctx.video, "en", "movie", False)
    ctx.extract.assert_not_called()
    ctx.save.assert_not_called()
    ctx.translate.assert_not_called()


def test_upgrade_skips_downloaded_source_fallback_and_keeps_previous_subtitle(mocker, tmp_path):
    # Saving the fallback source during an upgrade used to delete the subtitle being upgraded.
    ctx = _fallback_search(mocker)
    previous = tmp_path / "Movie.fr.srt"
    previous.write_text("current")
    ctx.download.side_effect = [
        {ctx.video: []},
        {ctx.video: [SimpleNamespace(format="srt", mods=None)]},
    ]
    ctx.save.return_value = [
        SimpleNamespace(language=Language("eng"), storage_path=str(tmp_path / "Movie.en.srt"), matches=set()),
    ]

    assert _run_fallback_search(is_upgrade=True, previous_subtitles_to_delete=str(previous)) == []

    assert previous.read_text() == "current"
    assert ctx.download.call_count == 1
    ctx.save.assert_not_called()
    ctx.translate.assert_not_called()


def test_upgrade_skips_embedded_source_fallback(mocker, tmp_path):
    ctx = _fallback_search(mocker)
    previous = tmp_path / "Movie.fr.srt"
    previous.write_text("current")
    ctx.download.side_effect = [{ctx.video: []}, {ctx.video: []}]
    ctx.find_source.return_value = {"id": 7, "code3": "eng", "embedded_track_id": 3}

    assert _run_fallback_search(is_upgrade=True, previous_subtitles_to_delete=str(previous)) == []

    assert ctx.download.call_count == 1
    ctx.find_source.assert_not_called()
    ctx.extract.assert_not_called()
    ctx.translate.assert_not_called()
    assert previous.read_text() == "current"


def test_upgrade_still_replaces_previous_subtitle_with_a_better_provider_subtitle(mocker, tmp_path):
    ctx = _fallback_search(mocker)
    previous = tmp_path / "Movie.fr.hi.srt"
    previous.write_text("current")
    better = tmp_path / "Movie.fr.srt"
    better.write_text("better")
    subtitle = SimpleNamespace(language=Language("fra"), storage_path=str(better), matches=set())
    ctx.download.side_effect = [{ctx.video: [SimpleNamespace(format="srt", mods=None)]}]
    ctx.save.return_value = [subtitle]

    _run_fallback_search(is_upgrade=True, previous_subtitles_to_delete=str(previous))

    ctx.translate.assert_not_called()
    ctx.process.assert_called_once()
    assert ctx.process.call_args.kwargs["subtitle"] is subtitle
    assert ctx.process.call_args.kwargs["is_upgrade"] is True
    assert not previous.exists()
    assert better.read_text() == "better"


def test_upgrade_keeps_previous_subtitle_when_the_saved_subtitle_is_another_language(mocker, tmp_path):
    # Only a subtitle in the language being upgraded replaces the previous one.
    ctx = _fallback_search(mocker)
    ctx.settings.translator.translate_fallback_enabled = False
    previous = tmp_path / "Movie.fr.srt"
    previous.write_text("current")
    ctx.download.side_effect = [{ctx.video: [SimpleNamespace(format="srt", mods=None)]}]
    ctx.save.return_value = [
        SimpleNamespace(language=Language("eng"), storage_path=str(tmp_path / "Movie.en.srt"), matches=set()),
    ]

    _run_fallback_search(is_upgrade=True, previous_subtitles_to_delete=str(previous))

    ctx.save.assert_called_once()
    assert previous.read_text() == "current"


def test_upgrade_keeps_previous_forced_subtitle_when_a_normal_subtitle_is_saved(mocker, tmp_path):
    # A forced file is never replaced by a normal subtitle, or the missing search would fetch the forced one again.
    ctx = _fallback_search(mocker)
    previous = tmp_path / "Movie.fr.forced.srt"
    previous.write_text("current")
    ctx.download.side_effect = [{ctx.video: [SimpleNamespace(format="srt", mods=None)]}]
    ctx.save.return_value = [
        SimpleNamespace(language=Language("fra"), storage_path=str(tmp_path / "Movie.fr.srt"), matches=set()),
    ]

    _run_fallback_search(is_upgrade=True, previous_subtitles_to_delete=str(previous))

    ctx.save.assert_called_once()
    assert previous.read_text() == "current"


def test_upgrade_replaces_previous_forced_subtitle_with_a_forced_subtitle(mocker, tmp_path):
    ctx = _fallback_search(mocker)
    mocker.patch("subtitles.download._get_language_obj", return_value={Language("fra", forced=True)})
    previous = tmp_path / "Movie.fr.forced.srt"
    previous.write_text("current")
    better = tmp_path / "Movie.fr.new.forced.srt"
    better.write_text("better")
    subtitle = SimpleNamespace(language=Language("fra", forced=True), storage_path=str(better), matches=set())
    ctx.download.side_effect = [{ctx.video: [SimpleNamespace(format="srt", mods=None)]}]
    ctx.save.return_value = [subtitle]

    _run_fallback_search(is_upgrade=True, previous_subtitles_to_delete=str(previous))

    assert not previous.exists()
    assert better.read_text() == "better"


def test_upgrade_replaces_previous_hi_subtitle_with_a_normal_subtitle(mocker, tmp_path):
    # HI and normal variants share a basename, so a normal subtitle replaces the previous HI one.
    ctx = _fallback_search(mocker)
    previous = tmp_path / "Movie.fr.hi.srt"
    previous.write_text("current")
    better = tmp_path / "Movie.fr.srt"
    better.write_text("better")
    subtitle = SimpleNamespace(language=Language("fra"), storage_path=str(better), matches=set())
    ctx.download.side_effect = [{ctx.video: [SimpleNamespace(format="srt", mods=None)]}]
    ctx.save.return_value = [subtitle]

    _run_fallback_search(is_upgrade=True, previous_subtitles_to_delete=str(previous))

    assert not previous.exists()
    assert better.read_text() == "better"


def test_generate_subtitles_keeps_downloaded_source_when_translation_fails(mocker, caplog):
    ctx = _fallback_search(mocker)
    ctx.download.side_effect = [
        {ctx.video: []},
        {ctx.video: [SimpleNamespace(format="srt", mods=None)]},
    ]
    ctx.save.return_value = [
        SimpleNamespace(language=Language("eng"), storage_path="/media/Movie.en.srt", matches=set()),
    ]
    ctx.translate.side_effect = RuntimeError("translation failed")

    with caplog.at_level(logging.ERROR):
        results = _run_fallback_search()

    # Gap fix G2: the kept source is still yielded, to be recorded and published.
    assert [result.name for result in results] == ["source:/media/Movie.en.srt"]
    ctx.translate.assert_called_once()
    ctx.process.assert_not_called()
    ctx.process_translation.assert_not_called()
    assert "failed translating fallback subtitle" in caplog.text


def test_generate_subtitles_skips_fallback_when_target_is_source_language(mocker):
    ctx = _fallback_search(mocker)
    mocker.patch("subtitles.download._get_language_obj", return_value={Language("eng")})
    ctx.download.side_effect = [{ctx.video: []}]

    _run_fallback_search(target="en")

    assert ctx.download.call_count == 1
    ctx.find_source.assert_not_called()
    ctx.extract.assert_not_called()
    ctx.translate.assert_not_called()


def test_generate_subtitles_saves_same_language_provider_subtitle_without_translating(mocker):
    ctx = _fallback_search(mocker)
    mocker.patch("subtitles.download._get_language_obj", return_value={Language("eng")})
    subtitle = SimpleNamespace(language=Language("eng"), storage_path="/media/Movie.en.srt", matches=set())
    ctx.download.side_effect = [{ctx.video: [SimpleNamespace(format="srt", mods=None)]}]
    ctx.save.return_value = [subtitle]

    _run_fallback_search(target="en")

    ctx.translate.assert_not_called()
    ctx.process.assert_called_once()
    assert ctx.process.call_args.kwargs["subtitle"] is subtitle


@pytest.mark.parametrize("language, code2", [
    (Language("por", "BR"), "pb"),
    (Language.rebuild(Language("por", "BR"), forced=True), "pb"),
    (Language("zho", "TW"), "zt"),
    (Language("por"), "pt"),
    (Language("eng"), "en"),
])
def test_profile_code2_keeps_the_custom_language(language, code2):
    assert _profile_code2(language) == code2


@pytest.mark.parametrize("items, hi_mode", [
    # the pb HI item applies to a pt-BR HI search
    ([{"language": "pb", "hi": "True", "forced": "False"}], "force HI"),
    # the pt HI item must not apply to a pt-BR HI search, only the pb item does
    ([{"language": "pt", "hi": "True", "forced": "False"},
      {"language": "pb", "hi": "False", "forced": "False"}], "don't prefer"),
    # the forced pb HI item applies to a forced pt-BR HI search
    ([{"language": "pb", "hi": "True", "forced": "True"}], "force HI"),
])
def test_generate_subtitles_hi_mode_uses_custom_language_profile_item(mocker, items, hi_mode):
    ctx = _fallback_search(mocker)
    forced = any(item["forced"] == "True" for item in items)
    mocker.patch("subtitles.workflows.engine.get_profiles_list", return_value={"originalFormat": False, "items": items})
    mocker.patch("subtitles.download._get_language_obj",
                 return_value=[Language.rebuild(Language("por", "BR"), hi=True, forced=forced)])
    ctx.download.side_effect = [{ctx.video: []}]

    _run_fallback_search(target="pb")

    assert ctx.download.call_args_list[0].kwargs["hearing_impaired"] == hi_mode


def test_generate_subtitles_translates_downloaded_source_to_custom_language(mocker, caplog):
    ctx = _fallback_search(mocker)
    mocker.patch("subtitles.download._get_language_obj", return_value=[Language("por", "BR")])
    ctx.download.side_effect = [
        {ctx.video: []},
        {ctx.video: [SimpleNamespace(format="srt", mods=None)]},
    ]
    ctx.save.return_value = [
        SimpleNamespace(language=Language("eng"), storage_path="/media/Movie.en.srt", matches=set()),
    ]

    with caplog.at_level(logging.INFO):
        _run_fallback_search(target="pb")

    ctx.translate.assert_called_once()
    assert ctx.translate.call_args.kwargs["to_lang"] == "pb"
    assert "translating fallback subtitle en to pb" in caplog.text


def test_generate_subtitles_translates_embedded_source_to_custom_language(mocker):
    ctx = _fallback_search(mocker)
    mocker.patch("subtitles.download._get_language_obj", return_value=[Language("por", "BR")])
    ctx.download.side_effect = [{ctx.video: []}, {ctx.video: []}]
    ctx.find_source.return_value = {"id": 7, "code3": "eng", "embedded_track_id": 3}
    ctx.extract.return_value = _translated("/media/Movie.pt-BR.srt")

    _run_fallback_search(target="pb")

    ctx.extract.assert_called_once()
    assert ctx.extract.call_args.kwargs["to_lang"] == "pb"


def test_generate_subtitles_keeps_provider_custom_language_subtitle_when_source_is_its_base(mocker):
    # With "pt" as the fallback source, a real pt-BR provider subtitle must be saved as is, not translated again.
    ctx = _fallback_search(mocker)
    ctx.settings.translator.translate_fallback_source_language = "pt"
    mocker.patch("subtitles.download._get_language_obj", return_value=[Language("por", "BR")])
    subtitle = SimpleNamespace(language=Language("por", "BR"), storage_path="/media/Movie.pt-BR.srt", matches=set())
    ctx.download.side_effect = [{ctx.video: [SimpleNamespace(format="srt", mods=None)]}]
    ctx.save.return_value = [subtitle]

    _run_fallback_search(target="pb")

    ctx.translate.assert_not_called()
    ctx.process.assert_called_once()
    assert ctx.process.call_args.kwargs["subtitle"] is subtitle
