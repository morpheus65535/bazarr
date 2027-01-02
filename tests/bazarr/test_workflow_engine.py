# coding=utf-8
"""Engine of the subtitle workflows, running the default workflow."""

import logging
from types import SimpleNamespace
from typing import Any

import pytest
from pytest_mock import MockerFixture
from subzero.language import Language

from app.config import settings
from app.jobs_queue import JobCanceled
from constants import HI_EXCLUDED
from subtitles.tools.translate.main import TranslatedFile
from subtitles.workflows import engine, finalize, publishing
from subtitles.workflows.model import (DEFAULT_WORKFLOW_ID, Artifact, Attempt, RunContext, ScoreCondition, Transform,
                                       Workflow)
from subtitles.workflows.steps import sync as sync_step

ENGINE = "subtitles.workflows.engine"
PUBLISHING = "subtitles.workflows.publishing"
PROVIDERS = "subtitles.workflows.steps.providers"
EMBEDDED = "subtitles.workflows.steps.embedded"
TRANSLATE = "subtitles.workflows.steps.translate"
CODE2 = {"fra": "fr", "eng": "en", "deu": "de"}
CODE3 = {value: key for key, value in CODE2.items()}


class _Video:
    """Hashable stand-in for the video object: download results are keyed by it."""

    original_path = "/media/Movie.mkv"
    radarrId = 42
    sonarrSeriesId = None
    sonarrEpisodeId = None
    sportarrLeagueId = None
    sportsEventId = None


def _translated(path: str = "/media/Movie.fr.srt") -> TranslatedFile:
    """Build what the translator returns: the file and its history description."""
    return TranslatedFile(path=path, history=SimpleNamespace(message="English subtitles translated to French."))


def _subtitle(alpha3: str = "fra") -> SimpleNamespace:
    """Build a downloaded provider subtitle."""
    return SimpleNamespace(language=Language(alpha3), storage_path=f"/media/Movie.{CODE2[alpha3]}.srt",
                           matches=set(), format="srt", mods=None, score=90, provider_name="prov", id="s1")


@pytest.fixture
def run(mocker, monkeypatch):
    """Replace the boundaries of a download run. ``run.search`` returns the given downloads in turn."""
    for key, value in {"embeddedsubtitles__prefer_embedded": False,
                       "translator__translate_fallback_enabled": True,
                       "translator__translate_fallback_source_language": "en",
                       "translator__default_score": 50,
                       "general__subzero_mods": "",
                       "general__utf8_encode": True,
                       "general__minimum_score": 80,
                       "general__minimum_score_movie": 70,
                       "general__chmod_enabled": False,
                       "general__use_postprocessing": False,
                       "subsync__use_subsync": False}.items():
        section, name = key.split("__")
        monkeypatch.setattr(getattr(settings, section), name, value)

    video = _Video()
    pool = SimpleNamespace(providers=["prov"])
    mocker.patch(f"{PROVIDERS}._language_from_alpha2", side_effect=lambda code: Language(CODE3[code]))
    mocker.patch(f"{TRANSLATE}.alpha2_from_alpha3", side_effect=lambda code: CODE2[code])
    mocker.patch(f"{EMBEDDED}.alpha3_from_alpha2", side_effect=lambda code: CODE3[code])
    mocker.patch(f"{ENGINE}._get_pool", return_value=pool)
    mocker.patch(f"{ENGINE}._set_forced_providers")
    mocker.patch(f"{ENGINE}._get_scores", return_value=(60, 120, {}))
    mocker.patch(f"{PROVIDERS}.get_target_folder", return_value=None)
    mocker.patch("subtitles.indexer.movies.store_subtitles_movie")
    saved: list[Any] = []

    def save(path: str, subtitles: list, **kwargs: Any) -> list:
        saved.extend(subtitles)
        return subtitles

    harness = SimpleNamespace(
        video=video,
        pool=pool,
        saved=saved,
        profile=mocker.patch(f"{ENGINE}.get_profiles_list", return_value={"originalFormat": "1", "items": []}),
        get_video=mocker.patch(f"{ENGINE}.get_video", return_value=video),
        region=mocker.patch(f"{ENGINE}.subliminal"),
        embedded_pool=mocker.patch(f"{EMBEDDED}._get_embedded_pool", return_value="embedded-pool"),
        download=mocker.patch(f"{PROVIDERS}.download_best_subtitles", return_value={video: []}),
        save=mocker.patch(f"{PROVIDERS}.save_subtitles", side_effect=save),
        blacklist=mocker.patch(f"{PROVIDERS}.blacklist_subtitle"),
        translate=mocker.patch(f"{TRANSLATE}.translate_to_file", return_value=_translated()),
        existing=mocker.patch.object(engine.ExistingSource, "search", return_value=None),
        find_source=mocker.patch(f"{EMBEDDED}.find_embedded_fallback_source", return_value=None),
        extract=mocker.patch(f"{EMBEDDED}.extract_and_translate_embedded_fallback", return_value=_translated()),
        process=mocker.patch("subtitles.processing.process_subtitle",
                             side_effect=lambda subtitle, **kwargs: f"result:{subtitle.id}"),
        # A translation source and a translation are processed without process_subtitle (gap fix G2).
        process_source=mocker.patch(f"{ENGINE}.process_artifact",
                                    side_effect=lambda ctx, artifact, final_steps=True: SimpleNamespace(
                                        name=f"source:{artifact.path}", final_steps=final_steps)),
        process_translation=mocker.patch(f"{ENGINE}._process_translation",
                                         side_effect=lambda ctx, attempt, artifact: f"translation:{artifact.path}"
                                         f":{attempt.id}:{artifact.score}"),
    )
    return harness


def _languages(*alpha3: str):
    """Build a language parser returning these languages and filling the item mapping."""
    def parse(languages: Any, language_items_by_object: dict | None = None) -> list[Language]:
        parsed = [Language(code) for code in alpha3]
        if language_items_by_object is not None:
            for language in parsed:
                language_items_by_object[language] = (CODE2[language.alpha3], "False", "False")
        return parsed
    return parse


def _run(alpha3: tuple[str, ...] = ("fra",), origin: str = "scheduled", **kwargs: Any) -> list:
    """Run a download through the engine and collect what it yields."""
    return list(engine.run_download("/media/Movie.mkv", [("x", "False", "False")], "English", "scene", "Movie",
                                    "movie", 1, origin=origin, language_parser=_languages(*alpha3), job_id=7,
                                    **kwargs))


def _searched(harness: SimpleNamespace) -> list[tuple[Any, str]]:
    """List the pool and language of each provider download."""
    return [(call.kwargs["pool_instance"], next(iter(call.kwargs["languages"])).alpha3)
            for call in harness.download.call_args_list]


def test_resolve_origin():
    assert engine.resolve_origin(None, False) == "scheduled"
    assert engine.resolve_origin("import_sync", False) == "import_sync"
    assert engine.resolve_origin("manual_item", True) == "upgrade"


def test_empty_languages_do_nothing(run):
    assert list(engine.run_download("/media/Movie.mkv", [], None, None, None, "movie", 1, origin="scheduled",
                                    language_parser=_languages("fra"))) == []
    run.profile.assert_not_called()


def test_provider_result_is_processed_and_yielded_with_the_context_of_today(run, monkeypatch):
    monkeypatch.setattr(settings.general, "subzero_mods", "common")
    subtitle = _subtitle()
    run.download.return_value = {run.video: [subtitle]}

    assert _run(forced_minimum_score=100, fallback_allowed=True) == ["result:s1"]

    run.download.assert_called_once_with(videos={run.video}, languages={Language("fra")}, pool_instance=run.pool,
                                         min_score=101, hearing_impaired="don't prefer", use_original_format=True,
                                         fallback_allowed=True)
    assert subtitle.mods == ["common"]
    run.process.assert_called_once_with(subtitle=subtitle, media_type="movie", audio_language="English",
                                        is_upgrade=False, is_manual=False, path="/media/Movie.mkv", max_score=120,
                                        job_id=7)
    run.get_video.assert_called_once_with("/media/Movie.mkv", "Movie", "scene", providers=["prov"],
                                          media_type="movie", media_id=None)
    run.region.region.backend.sync.assert_called_once()
    run.translate.assert_not_called()


@pytest.mark.parametrize("item_hi, hi, expected", [
    ("True", True, "force HI"),
    (HI_EXCLUDED, False, "force non-HI"),
    ("False", False, "don't prefer"),
])
def test_hi_mode_comes_from_the_profile_item(run, item_hi, hi, expected):
    run.profile.return_value = {"originalFormat": False, "items": [{"language": "fr", "forced": "False",
                                                                     "hi": item_hi}]}

    list(engine.run_download("/media/Movie.mkv", [("fr", str(hi), "False")], None, None, None, "movie", 1,
                             origin="scheduled",
                             language_parser=lambda languages, language_items_by_object=None:
                             [Language.rebuild(Language("fra"), hi=hi)]))

    assert run.download.call_args_list[0].kwargs["hearing_impaired"] == expected
    assert run.download.call_args_list[0].kwargs["use_original_format"] is False


def test_prefer_embedded_found_skips_providers_even_if_saving_fails(run, monkeypatch):
    monkeypatch.setattr(settings.embeddedsubtitles, "prefer_embedded", True)
    run.download.return_value = {run.video: [_subtitle()]}
    run.save.side_effect = OSError("disk full")

    assert _run() == []

    assert _searched(run) == [("embedded-pool", "fra")]
    run.process.assert_not_called()


def test_prefer_embedded_miss_falls_back_to_providers(run, monkeypatch):
    monkeypatch.setattr(settings.embeddedsubtitles, "prefer_embedded", True)
    run.download.side_effect = [{run.video: []}, {run.video: [_subtitle()]}]

    assert _run() == ["result:s1"]

    assert _searched(run) == [("embedded-pool", "fra"), (run.pool, "fra")]


def test_successful_save_without_file_counts_as_saved(run, caplog):
    # save_subtitles skips a subtitle without content and succeeds with an empty list: today this is a save.
    run.download.return_value = {run.video: [_subtitle()]}
    run.save.side_effect = lambda path, subtitles, **kwargs: []

    with caplog.at_level(logging.DEBUG):
        assert _run() == []

    run.process.assert_not_called()
    run.find_source.assert_not_called()
    assert "No Subtitles were found" not in caplog.text
    run.region.region.backend.sync.assert_called_once()


def test_provider_found_but_not_saved_does_not_translate(run):
    run.download.return_value = {run.video: [_subtitle()]}
    run.save.side_effect = OSError("disk full")

    assert _run() == []

    assert _searched(run) == [(run.pool, "fra")]
    run.find_source.assert_not_called()


def test_search_error_ends_the_whole_run(run, caplog):
    run.download.side_effect = RuntimeError("provider down")

    with caplog.at_level(logging.ERROR):
        assert _run(alpha3=("fra", "deu")) == []

    assert run.download.call_count == 1
    assert "BAZARR Error downloading Subtitles for this file /media/Movie.mkv: provider down" in caplog.text
    run.region.region.backend.sync.assert_not_called()


@pytest.mark.parametrize("canceled_at", ["search", "translate", "embedded"])
def test_cancellation_is_not_swallowed(run, caplog, canceled_at):
    if canceled_at == "search":
        run.download.side_effect = JobCanceled()
    elif canceled_at == "translate":
        run.download.side_effect = [{run.video: []}, {run.video: [_subtitle("eng")]}]
        run.translate.side_effect = JobCanceled()
    else:
        run.download.side_effect = [{run.video: []}, {run.video: []}]
        run.find_source.return_value = {"id": 5}
        run.extract.side_effect = JobCanceled()

    with caplog.at_level(logging.ERROR), pytest.raises(JobCanceled):
        _run(alpha3=("fra", "deu"))

    # The next language is not searched.
    assert run.download.call_count == (1 if canceled_at == "search" else 2)
    assert caplog.text == ""


def test_blacklist_error_is_not_caught(run):
    run.download.return_value = {run.video: [_subtitle()]}
    run.save.side_effect = UnicodeDecodeError("utf-8", b"x", 0, 1, "bad")
    run.blacklist.side_effect = RuntimeError("database locked")

    with pytest.raises(RuntimeError, match="database locked"):
        _run()


def _names(results: list) -> list:
    """Name each yielded result: a processed translation source is a namespace, the others are strings."""
    return [getattr(result, "name", result) for result in results]


def test_downloaded_translation_source_is_yielded_then_its_translation(run, caplog):
    # Gap fix G2: the kept source is yielded first (history action 1, no final steps), then the translation
    # (final steps, history action 6), scored translator.default_score.
    run.download.side_effect = [{run.video: []}, {run.video: [_subtitle("eng")]}]

    with caplog.at_level(logging.INFO):
        results = _run()

    assert _names(results) == ["source:/media/Movie.en.srt", "translation:/media/Movie.fr.srt:providers-translate:60"]
    assert results[0].final_steps is False
    assert results[0].history_action == 1

    assert _searched(run) == [(run.pool, "fra"), (run.pool, "eng")]
    run.translate.assert_called_once()
    assert run.translate.call_args.kwargs["source_srt_file"] == "/media/Movie.en.srt"
    assert run.translate.call_args.kwargs["to_lang"] == "fr"
    run.process.assert_not_called()
    run.find_source.assert_not_called()
    assert "BAZARR translating fallback subtitle en to fr" in caplog.text
    # The source counts as saved: the run ends normally.
    run.region.region.backend.sync.assert_called_once()


@pytest.mark.parametrize("fails", [False, True], ids=["translated", "translation fails"])
def test_an_existing_source_is_translated_instead_of_a_download(run: SimpleNamespace, fails: bool) -> None:
    artifact = Artifact(path="/media/Movie.en.srt", language=Language("eng"), source="existing", provider=None,
                        score=None, max_score=120, subtitle=None)

    def find(ctx: RunContext, attempt: Attempt) -> Artifact:
        ctx.found_sources.add(attempt.id)
        return artifact

    run.existing.side_effect = find
    if fails:
        run.translate.side_effect = RuntimeError("quota")

    assert _names(_run()) == ([] if fails else ["translation:/media/Movie.fr.srt:providers-translate:60"])

    # Only the wanted language is searched: neither the source nor its embedded track is obtained again.
    assert _searched(run) == [(run.pool, "fra")]
    run.save.assert_not_called()
    run.find_source.assert_not_called()
    assert run.translate.call_args.kwargs["source_srt_file"] == "/media/Movie.en.srt"


@pytest.mark.parametrize("error", [RuntimeError("quota"), None], ids=["raised", "nothing written"])
def test_failed_translation_keeps_the_source_and_does_not_try_the_embedded_source(run, caplog, error):
    # Gap fix G2: the kept source is still yielded, to be recorded and published.
    run.download.side_effect = [{run.video: []}, {run.video: [_subtitle("eng")]}]
    if error is None:
        run.translate.return_value = TranslatedFile(path="/media/Movie.fr.srt", history=None)
    else:
        run.translate.side_effect = error

    with caplog.at_level(logging.ERROR):
        assert _names(_run()) == ["source:/media/Movie.en.srt"]

    assert len(run.saved) == 1
    run.process.assert_not_called()
    run.find_source.assert_not_called()
    assert ("failed translating fallback subtitle; keeping downloaded source subtitle" in caplog.text) == \
        (error is not None)
    run.process_translation.assert_not_called()


def test_canceled_translation_keeps_the_yielded_source(run):
    run.download.side_effect = [{run.video: []}, {run.video: [_subtitle("eng")]}]
    run.translate.side_effect = JobCanceled()
    generator = engine.run_download("/media/Movie.mkv", [("x", "False", "False")], "English", "scene", "Movie",
                                    "movie", 1, origin="scheduled", language_parser=_languages("fra"), job_id=7)

    # The source is yielded before the translation starts, so the caller records it before the cancellation.
    assert next(generator).name == "source:/media/Movie.en.srt"
    run.translate.assert_not_called()
    with pytest.raises(JobCanceled):
        next(generator)


def test_source_in_another_language_is_processed_as_a_download(run):
    run.download.side_effect = [{run.video: []}, {run.video: [_subtitle("deu")]}]

    assert _run() == ["result:s1"]

    run.translate.assert_not_called()


def test_embedded_translation_runs_when_no_source_was_found_online(run, caplog):
    run.download.side_effect = [{run.video: []}, {run.video: []}]
    run.find_source.return_value = {"id": 5}

    with caplog.at_level(logging.DEBUG):
        # Gap fix G2: the translation is yielded; the extracted track is not a result.
        assert _run() == ["translation:/media/Movie.fr.srt:embedded-translate:60"]

    run.find_source.assert_called_once_with(run.video, "en", "movie", False)
    assert run.extract.call_args.kwargs["subtitles_id"] == 5
    assert run.extract.call_args.kwargs["to_lang"] == "fr"
    run.save.assert_not_called()
    run.process.assert_not_called()
    # The translated file counts as saved.
    assert "No Subtitles were found" not in caplog.text
    run.region.region.backend.sync.assert_called_once()


def test_embedded_source_lookup_error_ends_the_run(run, caplog):
    run.download.side_effect = [{run.video: []}, {run.video: []}]
    run.find_source.side_effect = RuntimeError("database locked")

    with caplog.at_level(logging.ERROR):
        assert _run() == []

    assert "BAZARR Error downloading Subtitles" in caplog.text
    run.region.region.backend.sync.assert_not_called()


def test_nothing_found_logs_and_skips_the_cache_sync(run, caplog):
    with caplog.at_level(logging.DEBUG):
        assert _run() == []

    run.find_source.assert_called_once()
    assert "BAZARR No Subtitles were found for this file: /media/Movie.mkv" in caplog.text
    run.region.region.backend.sync.assert_not_called()


def test_no_translation_when_the_wanted_language_is_the_source(run):
    assert _run(alpha3=("eng",)) == []

    assert _searched(run) == [(run.pool, "eng")]
    run.find_source.assert_not_called()


def test_upgrade_never_searches_the_translation_source(run):
    assert _run(origin="upgrade") == []

    assert _searched(run) == [(run.pool, "fra")]
    run.find_source.assert_not_called()


def test_upgrade_still_translates_a_saved_subtitle_in_the_source_language(run):
    # As before the workflows: the translation of a saved source language subtitle does not check the upgrade.
    run.download.return_value = {run.video: [_subtitle("eng")]}

    assert _names(_run(origin="upgrade")) == ["source:/media/Movie.en.srt",
                                              "translation:/media/Movie.fr.srt:providers:60"]

    run.translate.assert_called_once()
    run.process.assert_not_called()


def test_upgrade_result_is_processed_as_an_upgrade(run, tmp_path):
    previous = tmp_path / "Movie.fr.hi.srt"
    previous.write_text("old")
    run.download.return_value = {run.video: [_subtitle()]}

    assert _run(origin="upgrade", previous_subtitles_to_delete=str(previous)) == ["result:s1"]

    assert run.process.call_args.kwargs["is_upgrade"] is True
    assert not previous.exists()


@pytest.mark.parametrize("setting, value", [
    ("translator__translate_fallback_enabled", False),
    ("general__use_embedded_subs", False),
])
def test_without_providers_and_nothing_else_to_run_the_video_is_not_read(run, monkeypatch, caplog, setting,
                                                                       value):
    section, name = setting.split("__")
    monkeypatch.setattr(getattr(settings, section), name, value)
    run.pool.providers = []
    attempted: set = set()

    with caplog.at_level(logging.DEBUG):
        assert _run(attempted_languages=attempted) == []

    run.download.assert_not_called()
    run.get_video.assert_not_called()
    run.find_source.assert_not_called()
    assert attempted == set()
    assert "BAZARR All providers are throttled" in caplog.text


@pytest.mark.parametrize("prefer_embedded", [False, True])
def test_without_providers_only_the_embedded_translation_runs(run, monkeypatch, caplog, prefer_embedded):
    # G5: no enabled or unthrottled provider only skips the provider attempts.
    monkeypatch.setattr(settings.embeddedsubtitles, "prefer_embedded", prefer_embedded)
    monkeypatch.setattr(settings.general, "use_embedded_subs", True)
    run.pool.providers = []
    run.find_source.return_value = {"id": 5}
    attempted: set = set()

    with caplog.at_level(logging.DEBUG):
        # Gap fix G2: the translation is yielded.
        assert _run(fallback_allowed=True, attempted_languages=attempted) == [
            "translation:/media/Movie.fr.srt:embedded-translate:60"]

    run.download.assert_not_called()
    run.embedded_pool.assert_not_called()
    run.get_video.assert_called_once_with("/media/Movie.mkv", "Movie", "scene", providers=[], media_type="movie",
                                          media_id=None)
    run.find_source.assert_called_once_with(run.video, "en", "movie", False)
    assert run.extract.call_args.kwargs["to_lang"] == "fr"
    assert "skipped: no enabled or unthrottled provider" in caplog.text
    # The provider attempts were not tried: the language must not count as a failed search.
    assert attempted == set()
    run.region.region.backend.sync.assert_called_once()


@pytest.mark.parametrize("has_file", [True, False])
def test_without_providers_an_existing_file_is_translated(run: SimpleNamespace, mocker: MockerFixture,
                                                          monkeypatch: pytest.MonkeyPatch, has_file: bool) -> None:
    monkeypatch.setattr(settings.general, "use_embedded_subs", False)
    run.pool.providers = []
    mocker.patch.object(engine, "has_source_file", return_value=has_file)
    artifact = Artifact(path="/media/Movie.en.srt", language=Language("eng"), source="existing", provider=None,
                        score=None, max_score=120, subtitle=None)

    def find(ctx: RunContext, attempt: Attempt) -> Artifact | None:
        return artifact if has_file and attempt.source == "providers" else None

    run.existing.side_effect = find

    assert _names(_run()) == (["translation:/media/Movie.fr.srt:providers-translate:60"] if has_file else [])
    assert run.get_video.call_count == (1 if has_file else 0)
    run.download.assert_not_called()


def test_without_providers_an_upgrade_does_nothing(run, monkeypatch):
    monkeypatch.setattr(settings.embeddedsubtitles, "prefer_embedded", True)
    run.pool.providers = []

    assert _run(origin="upgrade") == []

    run.get_video.assert_not_called()
    run.find_source.assert_not_called()


@pytest.mark.parametrize("origin, fallback, use_embedded_subs, expected", [
    ("scheduled", True, True, True),
    ("manual_series", True, True, True),
    ("scheduled", False, True, False),
    ("scheduled", True, False, True),
    ("upgrade", True, True, False),
    ("manual_pick", True, True, False),
])
def test_can_run_without_providers(run, monkeypatch, origin, fallback, use_embedded_subs, expected):
    monkeypatch.setattr(settings.translator, "translate_fallback_enabled", fallback)
    monkeypatch.setattr(settings.general, "use_embedded_subs", use_embedded_subs)
    monkeypatch.setattr(settings.embeddedsubtitles, "prefer_embedded", True)

    assert engine.can_run_without_providers(origin, "movie") is expected


def test_a_language_whose_search_raised_counts_as_attempted(run):
    attempted: set = set()
    run.download.side_effect = RuntimeError("provider down")

    assert _run(attempted_languages=attempted) == []

    assert attempted == {("fr", "False", "False")}


def test_missing_profile_stops_before_the_video(run, caplog):
    run.profile.return_value = None

    with caplog.at_level(logging.WARNING):
        assert _run() == []

    run.get_video.assert_not_called()
    assert "unable to get subtitle profile (profile_id=1)" in caplog.text


def test_cutoff_and_attempted_languages(run):
    attempted: set = set()
    run.download.side_effect = lambda **kwargs: {run.video: [_subtitle()]} \
        if next(iter(kwargs["languages"])) == Language("fra") else {run.video: []}
    reloads = []

    def missing(path: str, media_type: str) -> list[Language]:
        reloads.append((path, media_type))
        return [Language("fra")] if len(reloads) == 1 else []

    assert _run(alpha3=("fra", "deu"), missing_languages=missing, attempted_languages=attempted) == ["result:s1"]

    assert reloads == [("/media/Movie.mkv", "movie")] * 2
    assert attempted == {("fr", "False", "False")}
    assert _searched(run) == [(run.pool, "fra")]


def test_generator_yields_before_searching_the_next_language(run):
    run.download.side_effect = lambda **kwargs: {run.video: [_subtitle(next(iter(kwargs["languages"])).alpha3)]}
    generator = engine.run_download("/media/Movie.mkv", [("x", "False", "False")], None, None, None, "movie", 1,
                                    origin="scheduled", language_parser=_languages("fra", "deu"))

    assert next(generator) == "result:s1"
    assert run.download.call_count == 1
    assert list(generator) == ["result:s1"]
    assert run.download.call_count == 2


def _pending_result(name: str, published: list) -> SimpleNamespace:
    """Build a processed result whose pending publication appends its name."""
    return SimpleNamespace(name=name,
                           pending_publication=finalize.PendingPublication(lambda: published.append(name)))


def test_generator_closed_early_completes_what_it_yielded(run):
    published: list = []
    run.process.side_effect = lambda subtitle, **kwargs: _pending_result(subtitle.language.alpha3, published)
    run.download.side_effect = lambda **kwargs: {run.video: [_subtitle(next(iter(kwargs["languages"])).alpha3)]}

    generator = engine.run_download("/media/Movie.mkv", [("x", "False", "False")], "English", "scene", "Movie",
                                    "movie", 1, origin="scheduled", language_parser=_languages("fra", "deu"),
                                    job_id=7)
    first = next(generator)
    assert published == []
    generator.close()

    assert first.name == "fra"
    assert published == ["fra"]
    assert run.download.call_count == 1


def test_run_ending_with_an_error_completes_what_it_yielded(run):
    published: list = []

    def process(subtitle, **kwargs):
        if subtitle.language.alpha3 == "deu":
            raise OSError("disk full")
        return _pending_result(subtitle.language.alpha3, published)

    run.process.side_effect = process
    run.download.side_effect = lambda **kwargs: {run.video: [_subtitle(next(iter(kwargs["languages"])).alpha3)]}

    with pytest.raises(OSError, match="disk full"):
        _run(("fra", "deu"))

    # list() lost the first result, so the generator published it.
    assert published == ["fra"]


def test_completed_result_is_not_published_again_by_the_generator(run):
    published: list = []
    run.process.side_effect = lambda subtitle, **kwargs: _pending_result(subtitle.language.alpha3, published)
    run.download.side_effect = lambda **kwargs: {run.video: [_subtitle(next(iter(kwargs["languages"])).alpha3)]}

    generator = engine.run_download("/media/Movie.mkv", [("x", "False", "False")], "English", "scene", "Movie",
                                    "movie", 1, origin="scheduled", language_parser=_languages("fra", "deu"),
                                    job_id=7)
    for result in generator:
        finalize.complete(result)
        break
    generator.close()

    assert published == ["fra"]


# ---------------------------------------------------------------------------------------------------------------
# Final steps
# ---------------------------------------------------------------------------------------------------------------

def _steps(*kinds: str, required: tuple[str, ...] = ()) -> tuple[Transform, ...]:
    return tuple(Transform(id=kind, type=kind, max_score=ScoreCondition(), required=kind in required)
                 for kind in kinds)


def _final_context(*kinds: str, workflow_id: int = DEFAULT_WORKFLOW_ID, required: tuple[str, ...] = ()):
    return RunContext(workflow=Workflow(id=workflow_id, name="w", final_steps=_steps(*kinds, required=required)),
                      origin="scheduled", media_type="movie", path="/media/Movie.mkv", job_id=7, radarr_id=42)


def _artifact(score: int = 60) -> Artifact:
    subtitle = _subtitle()
    return Artifact(path=subtitle.storage_path, language=subtitle.language, source="providers", provider="prov",
                    score=score, max_score=120, subtitle=subtitle)


@pytest.fixture
def steps(mocker):
    """Record the step calls in order."""
    calls: list[str] = []

    def runner(kind: str):
        def run_step(ctx, artifact, transform):
            calls.append(kind)
            return publishing.StepOutcome("ok", artifact)
        return run_step

    mocker.patch.dict(publishing._TRANSFORMS, {kind: runner(kind) for kind in ("mods", "command", "sync")})
    handed_off: list = []

    def hand_off(ctx, artifact, callback):
        calls.append("hand_off")
        handed_off.append(callback)
        return True

    mocker.patch.object(sync_step, "hand_off", side_effect=hand_off)
    will_hand_off = mocker.patch.object(sync_step, "will_hand_off", return_value=True)
    return SimpleNamespace(calls=calls, handed_off=handed_off, will_hand_off=will_hand_off)


def test_sync_is_handed_off_after_the_recording_with_the_remaining_steps_and_publish(steps):
    published: list = []

    pending = publishing.run_final_steps(_final_context("mods", "sync", "command"), _artifact(),
                                     lambda artifact: published.append(artifact.path))

    # Before the recording: only the steps that precede the synchronization.
    assert steps.calls == ["mods"]
    pending.run()
    assert steps.calls == ["mods", "hand_off"]
    assert published == []
    steps.handed_off[0]()
    assert steps.calls == ["mods", "hand_off", "command"]
    assert published == ["/media/Movie.fr.srt"]


def test_pending_publication_runs_once(steps):
    published: list = []

    pending = publishing.run_final_steps(_final_context("mods", "sync", "command"), _artifact(), published.append)
    pending.run()
    pending.run()
    steps.handed_off[0]()
    steps.handed_off[0]()

    assert steps.calls == ["mods", "hand_off", "command"]
    assert len(published) == 1


def test_sync_that_will_not_be_queued_lets_the_following_steps_run_before_the_recording(steps):
    steps.will_hand_off.return_value = False
    published: list = []

    pending = publishing.run_final_steps(_final_context("mods", "sync", "command"), _artifact(), published.append)

    assert steps.calls == ["mods", "command"]
    assert published == []
    pending.run()
    assert steps.calls == ["mods", "command"]
    assert len(published) == 1


def test_hand_off_override_queues_the_synchronization(steps):
    queued: list = []

    def queue(ctx, artifact, callback):
        queued.append(artifact.path)
        callback()
        return True

    published: list = []
    pending = publishing.run_final_steps(_final_context("sync", "command"), _artifact(), published.append,
                                     hand_off=queue)
    pending.run()

    assert queued == ["/media/Movie.fr.srt"]
    assert "hand_off" not in steps.calls
    assert steps.calls == ["command"]
    assert len(published) == 1


def test_failing_hand_off_still_runs_the_remaining_steps_and_publishes(steps, caplog):
    def queue(ctx, artifact, callback):
        raise RuntimeError("queue down")

    published: list = []
    pending = publishing.run_final_steps(_final_context("sync", "command"), _artifact(), published.append,
                                     hand_off=queue)
    with caplog.at_level(logging.ERROR):
        pending.run()

    assert steps.calls == ["command"]
    assert len(published) == 1
    assert "Unable to queue the synchronization" in caplog.text


def test_default_sync_is_handed_off_whatever_the_score(steps):
    ctx = _final_context("sync")
    ctx.workflow = Workflow(id=DEFAULT_WORKFLOW_ID, name="w", final_steps=(
        Transform(id="sync", type="sync", max_score=ScoreCondition(episode=10, movie=10)),))

    publishing.run_final_steps(ctx, _artifact(score=120), lambda artifact: None).run()

    assert steps.calls == ["hand_off"]


def test_without_sync_publish_follows_the_steps_even_if_one_raises(steps, mocker):
    published: list = []
    mocker.patch.dict(publishing._TRANSFORMS, {"command": mocker.Mock(side_effect=RuntimeError("boom"))})

    with pytest.raises(RuntimeError, match="boom"):
        publishing.run_final_steps(_final_context("mods", "command"), _artifact(), published.append)

    assert steps.calls == ["mods"]
    assert len(published) == 1


def test_override_replaces_a_step(steps):
    calls: list[str] = []

    pending = publishing.run_final_steps(_final_context("command"), _artifact(), lambda artifact: calls.append("publish"),
                                     overrides={"command": lambda ctx, artifact, transform: (
                                         calls.append("upload command") or publishing.StepOutcome("ok", artifact))})

    assert calls == ["upload command"]
    pending.run()
    assert calls == ["upload command", "publish"]
    assert steps.calls == []


def test_custom_required_sync_runs_inline_and_restores_the_job(steps, mocker):
    job = SimpleNamespace(job_name="Searching", progress_value=3, progress_max=9, progress_message="Movie")
    jobs = mocker.patch(f"{PUBLISHING}.jobs_queue")
    jobs.get_job.return_value = job
    published: list = []

    pending = publishing.run_final_steps(_final_context("sync", "command", workflow_id=1, required=("sync",)),
                                     _artifact(), published.append)

    assert steps.calls == ["sync", "command"]
    jobs.update_job_name.assert_called_once_with(job_id=7, new_job_name="Searching")
    jobs.update_job_progress.assert_called_once_with(job_id=7, progress_value=3, progress_max=9,
                                                     progress_message="Movie")
    assert published == []
    pending.run()
    assert len(published) == 1


def test_custom_required_failure_publishes_nothing(steps, mocker):
    mocker.patch(f"{PUBLISHING}.jobs_queue").get_job.return_value = None
    mocker.patch.dict(publishing._TRANSFORMS, {"command": lambda ctx, artifact, transform:
                                           publishing.StepOutcome("failed", artifact)})
    published: list = []

    assert publishing.run_final_steps(_final_context("command", workflow_id=1, required=("command",)), _artifact(),
                                  published.append) is None
    assert published == []


def test_custom_score_condition_skips_a_step(steps):
    ctx = _final_context(workflow_id=1)
    ctx.workflow = Workflow(id=1, name="w", final_steps=(
        Transform(id="command", type="command", max_score=ScoreCondition(movie=40, operator="lt")),))

    publishing.run_final_steps(ctx, _artifact(score=60), lambda artifact: None)

    assert steps.calls == []


# ---------------------------------------------------------------------------------------------------------------
# Processing of a downloaded subtitle
# ---------------------------------------------------------------------------------------------------------------

@pytest.fixture
def process(mocker, monkeypatch):
    """Replace the boundaries of the processing of a movie subtitle."""
    monkeypatch.setattr(settings.general, "subzero_mods", "")
    monkeypatch.setattr(settings.general, "use_postprocessing", False)
    monkeypatch.setattr(settings.subsync, "use_subsync", False)
    mocker.patch(f"{PUBLISHING}.language_from_alpha3", return_value="French")
    mocker.patch(f"{PUBLISHING}.alpha2_from_alpha3", return_value="fr")
    mocker.patch(f"{PUBLISHING}._get_scores", return_value=(0, 120, {"title": 1, "year": 1}))
    mocker.patch(f"{PUBLISHING}.path_mappings", SimpleNamespace(path_replace_reverse_movie=lambda path: f"r{path}"))
    database = mocker.patch(f"{PUBLISHING}.database")
    database.execute.return_value.first.return_value = SimpleNamespace(radarrId=42, imdbId="tt1", tmdbId=9)
    events: list = []
    mocker.patch("subtitles.workflows.finalize.publish",
                 side_effect=lambda *args, **kwargs: events.append(("publish", args, kwargs)))
    mocker.patch("subtitles.workflows.finalize.announce",
                 side_effect=lambda *args, **kwargs: events.append(("announce", args)))
    mocker.patch(f"{PUBLISHING}.event_tracker").track_subtitles.side_effect = \
        lambda **kwargs: events.append(("track", kwargs))
    return SimpleNamespace(database=database, events=events)


def _process(origin: str = "scheduled"):
    ctx = publishing.final_steps_context(origin, "movie", "/media/Movie.mkv", "English", job_id=7)
    subtitle = _subtitle()
    subtitle.matches = {"title"}
    return ctx, engine.process_artifact(ctx, publishing.subtitle_artifact(subtitle, 120))


def test_process_announces_returns_the_result_and_publishes_once_it_is_completed(process):
    ctx, result = _process()

    assert ctx.radarr_id == 42
    assert [event[0] for event in process.events] == ["announce", "track"]
    assert process.events[0][1] == ("movie", 42)
    assert process.events[1][1] == {"provider": "prov", "action": "downloaded", "language": "French"}

    finalize.complete(result)
    finalize.complete(result)

    assert [event[0] for event in process.events] == ["announce", "track", "publish"]
    publish_args, publish_kwargs = process.events[2][1], process.events[2][2]
    assert publish_args[:2] == ("movie", "/media/Movie.mkv")
    assert publish_args[2].radarrId == 42
    assert publish_kwargs == {"subtitle_path": "/media/Movie.fr.srt", "language": "French"}
    assert result.message == "French subtitles downloaded from prov with a score of 75.0%."
    assert (result.path, result.subs_path, result.language_code, result.score) == \
        ("r/media/Movie.mkv", "r/media/Movie.fr.srt", "fr", 90)
    assert result.matched == ["title"]
    assert result.not_matched == ["year"]


@pytest.mark.parametrize("origin, action", [("upgrade", "upgraded"), ("manual_pick", "manually downloaded")])
def test_process_action_wording(process, origin, action):
    _, result = _process(origin)

    assert result.message == f"French subtitles {action} from prov with a score of 75.0%."


def test_process_publishes_if_building_the_result_raises(process, mocker):
    mocker.patch(f"{PUBLISHING}.event_tracker").track_subtitles.side_effect = RuntimeError("tracker down")

    with pytest.raises(RuntimeError, match="tracker down"):
        _process()

    assert [event[0] for event in process.events] == ["announce", "publish"]


def test_process_without_media_row_does_nothing(process):
    process.database.execute.return_value.first.return_value = None

    _, result = _process()

    assert result is None
    assert process.events == []


def test_process_does_not_apply_the_save_time_mods_again(process, monkeypatch, mocker):
    monkeypatch.setattr(settings.general, "subzero_mods", "common")
    apply_mods = mocker.patch("subtitles.workflows.steps.mods.subtitles_apply_mods")

    _, result = _process()

    assert result is not None
    apply_mods.assert_not_called()
