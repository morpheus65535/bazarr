# coding=utf-8
"""Providers and embedded sources and translate step of the subtitle workflows."""
import logging
import os
from types import SimpleNamespace

import pytest
from subzero.language import Language

from app.jobs_queue import JobCanceled
from subtitles.workflows.model import (Artifact, Attempt, RunContext, ScoreCondition, Transform, WantedLanguage,
                                       Workflow)
from subtitles.workflows.steps.embedded import EmbeddedSource
from subtitles.workflows.steps.providers import ProvidersSource, save_downloaded
from subtitles.tools.translate.main import TranslatedFile
from subtitles.workflows.steps.translate import TranslateStep

PROVIDERS = "subtitles.workflows.steps.providers"
EMBEDDED = "subtitles.workflows.steps.embedded"
TRANSLATE = "subtitles.workflows.steps.translate"

TRANSLATION = Transform(id="t", type="translate", max_score=ScoreCondition(), from_language="en")


class _Video:
    """Hashable stand-in for the video object: download results are keyed by it."""

    original_path = "/media/Movie.mkv"
    radarrId = 42


def _context(**values):
    video = _Video()
    context = dict(workflow=Workflow(id=1, name="w"), origin="scheduled", media_type="movie",
                   path="/media/Movie.mkv", job_id=9, video=video, pool="pool", min_score=50, max_score=120,
                   translation_score=50, save_mods=("common",),
                   language=WantedLanguage(Language("fra"), "fr", "force HI"))
    context.update(values)
    return RunContext(**context)


def _translated(path="/media/Movie.fr.srt"):
    """Build what the translator returns: the file and its history description."""
    return TranslatedFile(path=path, history=SimpleNamespace(message="English subtitles translated to French."))


def _subtitle(alpha3="fra", path="/media/Movie.fr.srt", matches=()):
    return SimpleNamespace(language=Language(alpha3), storage_path=path, matches=set(matches), format="srt",
                           mods=None, score=90, provider_name="prov", id="1")


@pytest.fixture
def boundaries(mocker):
    mocker.patch(f"{PROVIDERS}.get_target_folder", return_value=None)
    return SimpleNamespace(
        download=mocker.patch(f"{PROVIDERS}.download_best_subtitles"),
        save=mocker.patch(f"{PROVIDERS}.save_subtitles", side_effect=lambda path, subtitles, **kwargs: subtitles),
        blacklist=mocker.patch(f"{PROVIDERS}.blacklist_subtitle"),
        translate=mocker.patch(f"{TRANSLATE}.translate_to_file", return_value=_translated()),
        index=mocker.patch("subtitles.indexer.movies.store_subtitles_movie"),
    )


def test_providers_search_and_save_with_mods(boundaries):
    ctx = _context()
    subtitle = _subtitle(matches=("hash", "title"))
    boundaries.download.return_value = {ctx.video: [subtitle]}

    artifacts = ProvidersSource().fetch(ctx, Attempt(id="p", source="providers", whisper_last_resort=True))

    boundaries.download.assert_called_once_with(videos={ctx.video}, languages={Language("fra")},
                                                pool_instance="pool", min_score=50, hearing_impaired="force HI",
                                                use_original_format=False, fallback_allowed=True)
    assert subtitle.mods == ["common"]
    assert subtitle.matches == {"hash"}
    assert [(a.path, a.provider, a.score, a.history_action) for a in artifacts] == \
        [("/media/Movie.fr.srt", "prov", 90, None)]
    assert ctx.found_sources == {"p"}


def test_providers_translating_attempt_searches_the_source_language(boundaries):
    ctx = _context()
    boundaries.download.return_value = {ctx.video: []}

    assert ProvidersSource().fetch(ctx, Attempt(id="p", source="providers", transforms=(TRANSLATION,))) == []

    assert boundaries.download.call_args.kwargs["languages"] == {Language("eng")}
    assert ctx.found_sources == set()


def test_providers_unusable_subtitle_is_blacklisted_but_found(boundaries):
    ctx = _context()
    boundaries.download.return_value = {ctx.video: [_subtitle()]}
    boundaries.save.side_effect = UnicodeError("broken")

    assert ProvidersSource().fetch(ctx, Attempt(id="p", source="providers")) == []

    boundaries.blacklist.assert_called_once()
    assert boundaries.blacklist.call_args.args[4] == Language("fra")
    assert ctx.found_sources == {"p"}


def test_providers_errors_propagate(boundaries):
    boundaries.download.side_effect = RuntimeError("provider down")

    with pytest.raises(RuntimeError):
        ProvidersSource().fetch(_context(), Attempt(id="p", source="providers"))


def test_providers_upgrade_removes_the_replaced_subtitle(boundaries, tmp_path):
    previous = tmp_path / "Movie.fr.hi.srt"
    previous.write_text("current")
    better = tmp_path / "Movie.fr.srt"
    better.write_text("better")
    ctx = _context(origin="upgrade", previous_subtitles_to_delete=str(previous))
    boundaries.download.return_value = {ctx.video: [_subtitle(path=str(better))]}

    ProvidersSource().fetch(ctx, Attempt(id="p", source="providers"))

    assert not previous.exists()
    assert better.exists()


def test_embedded_without_provider_is_a_miss(boundaries, mocker):
    mocker.patch(f"{EMBEDDED}._get_embedded_pool", return_value=None)

    assert EmbeddedSource().fetch(_context(), Attempt(id="e", source="embedded")) == []

    boundaries.download.assert_not_called()


def test_embedded_searches_the_embedded_pool(boundaries, mocker):
    mocker.patch(f"{EMBEDDED}._get_embedded_pool", return_value="embedded-pool")
    ctx = _context()
    boundaries.download.return_value = {ctx.video: [_subtitle()]}

    artifacts = EmbeddedSource().fetch(ctx, Attempt(id="e", source="embedded"))

    assert boundaries.download.call_args.kwargs["pool_instance"] == "embedded-pool"
    assert [a.source for a in artifacts] == ["embedded"]
    assert ctx.found_sources == {"e"}


def _extraction(mocker):
    """Replace the temporary extraction: the track is written to the given folder, as the extractor does."""
    track = {}

    def extract(subtitles_id, media_type, directory, job_id=None):
        path = f"{directory}/Movie.en.srt"
        with open(path, "w") as handle:
            handle.write("source")
        track["path"] = path
        return SimpleNamespace(path=path)

    return SimpleNamespace(
        track=track,
        extract=mocker.patch("subtitles.embedded.extract_embedded_source", side_effect=extract),
        keep=mocker.patch("subtitles.embedded.keep_extracted_track", return_value="/media/Movie.en.srt"))


@pytest.mark.parametrize("keep_source", [True, False])
@pytest.mark.parametrize("translator_error", [None, RuntimeError("down")])
def test_embedded_translating_attempt_extracts_then_translates(boundaries, mocker, translator_error, keep_source):
    mocker.patch(f"{EMBEDDED}.get_subtitles", return_value=[{"id": 7, "code3": "eng", "embedded_track_id": 3}])
    extraction = _extraction(mocker)
    present = []

    def translate(**kwargs):
        present.append(os.path.isfile(kwargs["source_srt_file"]))
        if translator_error:
            raise translator_error
        return _translated()

    boundaries.translate.side_effect = translate
    ctx = _context()
    translation = Transform(id="t", type="translate", max_score=ScoreCondition(), from_language="en",
                            keep_source=keep_source)

    artifacts = EmbeddedSource().fetch(ctx, Attempt(id="e", source="embedded", transforms=(translation,)))

    assert extraction.extract.call_args.kwargs["subtitles_id"] == 7
    assert extraction.extract.call_args.kwargs["media_type"] == "movie"
    assert extraction.extract.call_args.kwargs["job_id"] == 9
    source = extraction.track["path"]
    assert boundaries.translate.call_args.kwargs["source_srt_file"] == source
    # The temporary source existed while translating, and is removed afterwards, whatever the outcome.
    assert present == [True]
    assert not os.path.exists(os.path.dirname(source))
    # Kept under its normal name (before translating) only if the step keeps its source.
    assert extraction.keep.call_count == (1 if keep_source else 0)
    assert ctx.found_sources == {"e"}
    if translator_error:
        assert artifacts == []
    else:
        assert [(a.path, a.history_action, a.score, a.description) for a in artifacts] == [
            ("/media/Movie.fr.srt", 6, 60, "English subtitles translated to French.")]
        # The translate step of the attempt leaves the translated file alone.
        assert TranslateStep().apply(ctx, artifacts[0], TRANSLATION).status == "skipped"
        boundaries.translate.assert_called_once()


@pytest.mark.parametrize("source", [ProvidersSource(), EmbeddedSource()])
def test_search_does_not_save(boundaries, mocker, source):
    mocker.patch(f"{EMBEDDED}._get_embedded_pool", return_value="embedded-pool")
    ctx = _context()
    downloaded = {ctx.video: [_subtitle()]}
    boundaries.download.return_value = downloaded

    assert source.search(ctx, Attempt(id="a", source="providers")) is downloaded

    assert ctx.found_sources == {"a"}
    boundaries.save.assert_not_called()


@pytest.mark.parametrize("save, saved", [(lambda *args, **kwargs: [], True), (UnicodeError("broken"), False),
                                         (OSError("disk full"), False)])
def test_save_downloaded_tells_an_empty_save_from_a_failed_one(boundaries, save, saved):
    ctx = _context()
    boundaries.save.side_effect = save

    result = save_downloaded(ctx, Attempt(id="p", source="providers"), {ctx.video: [_subtitle()]})

    assert (result.artifacts, result.saved) == ([], saved)


@pytest.mark.parametrize("downloaded", [None, {}])
def test_save_downloaded_without_download_saves_nothing(boundaries, downloaded):
    result = save_downloaded(_context(), Attempt(id="p", source="providers"), downloaded)

    assert (result.artifacts, result.saved) == ([], False)
    boundaries.save.assert_not_called()


def _source_artifact(alpha3="eng"):
    return Artifact(path="/media/Movie.en.srt", language=Language(alpha3), source="providers", provider="prov",
                    score=90, max_score=120, subtitle=None)


def test_translate_step_translates_without_recording(boundaries):
    # Gap fix G2: the translation is indexed and recorded by the caller of the engine, as a result of its own.
    outcome = TranslateStep().apply(_context(), _source_artifact(), TRANSLATION)

    assert outcome.status == "ok"
    assert (outcome.artifact.path, outcome.artifact.history_action, outcome.artifact.provider,
            outcome.artifact.score, outcome.artifact.description) == \
        ("/media/Movie.fr.srt", 6, None, 60, "English subtitles translated to French.")
    boundaries.translate.assert_called_once_with(
        video_path="/media/Movie.mkv", source_srt_file="/media/Movie.en.srt", from_lang="en", to_lang="fr",
        forced=False, hi=False, media_type="movie", sonarr_series_id=None, sonarr_episode_id=None, radarr_id=42,
        original_format=False, job_id=9, sportarr_league_id=None, sports_event_id=None)
    boundaries.index.assert_not_called()


def test_translate_step_fails_when_the_translator_wrote_nothing(boundaries):
    boundaries.translate.return_value = TranslatedFile(path="/media/Movie.fr.srt", history=None)
    artifact = _source_artifact()

    assert TranslateStep().apply(_context(), artifact, TRANSLATION).status == "failed"


@pytest.mark.parametrize("result", [None, RuntimeError("down")])
def test_translate_step_failure_keeps_the_source(boundaries, caplog, result):
    if result is None:
        boundaries.translate.return_value = None
    else:
        boundaries.translate.side_effect = result
    artifact = _source_artifact()

    with caplog.at_level(logging.ERROR):
        outcome = TranslateStep().apply(_context(), artifact, TRANSLATION)

    assert (outcome.status, outcome.artifact) == ("failed", artifact)
    assert ("failed translating fallback subtitle" in caplog.text) == (result is not None)
    boundaries.index.assert_not_called()


def test_translate_step_lets_a_cancellation_through(boundaries, caplog):
    boundaries.translate.side_effect = JobCanceled()

    with caplog.at_level(logging.ERROR), pytest.raises(JobCanceled):
        TranslateStep().apply(_context(), _source_artifact(), TRANSLATION)

    assert "failed translating" not in caplog.text
    boundaries.index.assert_not_called()


def test_embedded_translating_attempt_lets_a_cancellation_through(boundaries, mocker, caplog):
    mocker.patch(f"{EMBEDDED}.get_subtitles", return_value=[{"id": 7, "code3": "eng", "embedded_track_id": 3}])
    extraction = _extraction(mocker)
    boundaries.translate.side_effect = JobCanceled()

    with caplog.at_level(logging.ERROR), pytest.raises(JobCanceled):
        EmbeddedSource().fetch(_context(), Attempt(id="e", source="embedded", transforms=(TRANSLATION,)))

    assert "failed translating" not in caplog.text
    assert not os.path.exists(os.path.dirname(extraction.track["path"]))


def test_embedded_translating_attempt_translates_even_if_keeping_the_source_fails(boundaries, mocker, caplog):
    mocker.patch(f"{EMBEDDED}.get_subtitles", return_value=[{"id": 7, "code3": "eng", "embedded_track_id": 3}])
    extraction = _extraction(mocker)
    extraction.keep.side_effect = RuntimeError("history down")

    with caplog.at_level(logging.ERROR):
        artifacts = EmbeddedSource().fetch(_context(), Attempt(id="e", source="embedded", transforms=(TRANSLATION,)))

    assert [a.path for a in artifacts] == ["/media/Movie.fr.srt"]
    assert "failed keeping the extracted embedded subtitle" in caplog.text
    assert not os.path.exists(os.path.dirname(extraction.track["path"]))


def test_translate_step_skips_another_language(boundaries):
    assert TranslateStep().apply(_context(), _source_artifact("fra"), TRANSLATION).status == "skipped"
    boundaries.translate.assert_not_called()
