# coding=utf-8
"""Custom workflows at run time: conditions, fall-through, rollback, intermediates, hand-off and history columns."""

import json
import os
import threading
import time
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from pytest_mock import MockerFixture
from subzero.language import Language

import languages.get_languages as get_languages
from app.config import settings
from app.jobs_queue import JobCanceled
from subtitles.tools.translate.main import TranslatedFile
from subtitles.workflows import custom, engine, finalize, publishing
from subtitles.workflows.limits import translation_limiter
from subtitles.workflows.model import Artifact, Attempt, ScoreCondition, Transform, Workflow
from subtitles.workflows.steps import sync as sync_step

ENGINE = "subtitles.workflows.engine"
PUBLISHING = "subtitles.workflows.publishing"
CUSTOM = "subtitles.workflows.custom"
PROVIDERS = "subtitles.workflows.steps.providers"
TRANSLATE = "subtitles.workflows.steps.translate"
CODE2 = {"fra": "fr", "eng": "en", "deu": "de"}
NAMES = {"fra": "French", "eng": "English", "deu": "German"}
DAY = 86400


class _Video:
    """Hashable stand-in for the video object: download results are keyed by it."""

    radarrId = 42
    sonarrSeriesId = None
    sonarrEpisodeId = None
    sportarrLeagueId = None
    sportsEventId = None

    def __init__(self, path: str) -> None:
        self.original_path = path


def _subtitle(alpha3: str, sub_id: str, score: int = 90, provider: str = "prov") -> SimpleNamespace:
    """Build a provider subtitle offered by the fake pool."""
    return SimpleNamespace(language=Language(alpha3), matches=set(), format="srt", mods=None, score=score,
                           provider_name=provider, id=sub_id, storage_path=None, uploader=None, release_info=None)


def _translate(step_id: str = "t", source: str = "en", keep: bool = True, required: bool = False) -> Transform:
    return Transform(id=step_id, type="translate", max_score=ScoreCondition(), from_language=source,
                     keep_source=keep, required=required)


def _step(kind: str, step_id: str | None = None, required: bool = False, movie: int | None = None,
          operator: str = "lte", command: str | None = None) -> Transform:
    return Transform(id=step_id or kind, type=kind, required=required, command=command,
                     max_score=ScoreCondition(movie=movie, operator=operator))


def _workflow(*attempts: Attempt, final: tuple[Transform, ...] = ()) -> Workflow:
    return Workflow(id=3, name="Custom", attempts=attempts, final_steps=final)


class _Pool:
    """Provider pool whose subtitles are the harness offers, by language."""

    def __init__(self, harness: SimpleNamespace) -> None:
        self.harness = harness
        self.providers = ["prov"]

    def list_subtitles(self, video: Any, languages: set) -> list:
        language = next(iter(languages))
        if language.alpha3 in self.harness.errors:
            raise RuntimeError("provider down")
        return list(self.harness.offers.get(language.alpha3, []))


@pytest.fixture
def harness(tmp_path, mocker, monkeypatch):
    """Run a movie search through the engine with a custom workflow. Files are real, in ``tmp_path``."""
    for name in ("get_subtitles", "get_sports_subtitles"):
        mocker.patch(f"subtitles.workflows.steps.existing.{name}", return_value=[])
    for key, value in {"translator__translate_fallback_enabled": False,
                       "translator__default_score": 50,
                       "translator__translator_type": "google_translate",
                       "embeddedsubtitles__prefer_embedded": False,
                       "general__subzero_mods": "",
                       "general__utf8_encode": True,
                       "general__minimum_score": 80,
                       "general__minimum_score_movie": 70,
                       "general__chmod_enabled": False,
                       "general__enabled_providers": ["prov", "whisperai"],
                       "general__subfolder": "current",
                       "general__use_postprocessing": False,
                       "general__postprocessing_cmd": "",
                       "subsync__use_subsync": False,
                       "subsync__engine": "ffsubsync"}.items():
        section, name = key.split("__")
        monkeypatch.setattr(getattr(settings, section), name, value)
    monkeypatch.setattr(get_languages, "languages_dict",
                        [{"code3": code3, "code2": code2, "name": NAMES[code3], "code3b": code3}
                         for code3, code2 in CODE2.items()])

    video_path = str(tmp_path / "Movie.mkv")
    open(video_path, "w").close()
    video = _Video(video_path)
    h = SimpleNamespace(tmp=tmp_path, video_path=video_path, video=video, offers={}, errors=set(), events=[],
                        workflow=_workflow(), missing_since={}, translations=[], saved=[])
    h.pool = _Pool(h)

    def download(videos, languages, pool_instance, **kwargs):
        listed = pool_instance.list_subtitles(video, languages)
        best = [subtitle for subtitle in listed if subtitle.score >= kwargs["min_score"]]
        return {video: sorted(best, key=lambda subtitle: -subtitle.score)[:1]}

    def save(path, subtitles, **kwargs):
        for subtitle in subtitles:
            subtitle.storage_path = str(tmp_path / f"Movie.{CODE2[subtitle.language.alpha3]}.srt")
            with open(subtitle.storage_path, "w") as output:
                output.write(f"downloaded {subtitle.id}")
            h.saved.append((subtitle.id, list(subtitle.mods or [])))
        return subtitles

    def translate(**kwargs):
        h.translations.append((kwargs["from_lang"], kwargs["to_lang"], kwargs["source_srt_file"]))
        if h.translate_error:
            raise h.translate_error
        target = str(tmp_path / f"Movie.{kwargs['to_lang']}.srt")
        with open(target, "w") as output:
            output.write(f"translated from {open(kwargs['source_srt_file']).read()}")
        return TranslatedFile(path=target, history=SimpleNamespace(message="Translated."))

    def metadata(ctx):
        ctx.radarr_id = 42
        return SimpleNamespace(radarrId=42, imdbId="tt1", tmdbId=9)

    h.translate_error = None
    mocker.patch(f"{ENGINE}.workflow_for", side_effect=lambda *args, **kwargs: h.workflow)
    mocker.patch(f"{ENGINE}._missing_since", side_effect=lambda *args: h.missing_since)
    mocker.patch(f"{ENGINE}._get_pool", return_value=SimpleNamespace(providers=["prov"]))
    mocker.patch(f"{ENGINE}.get_video", return_value=video)
    mocker.patch(f"{ENGINE}._get_scores", return_value=(60, 120, {}))
    mocker.patch(f"{ENGINE}.get_profiles_list", return_value={"originalFormat": "1", "items": []})
    mocker.patch(f"{ENGINE}.subliminal")
    mocker.patch(f"{PUBLISHING}._media_metadata", side_effect=metadata)
    mocker.patch(f"{PUBLISHING}.event_tracker")
    mocker.patch(f"{PUBLISHING}.path_mappings", SimpleNamespace(path_replace_reverse_movie=lambda path: path))
    h.workflow_pool = mocker.patch(f"{CUSTOM}.get_workflow_pool", return_value=h.pool)
    h.whisper_pool = mocker.patch(f"{CUSTOM}.get_whisper_pool", return_value="whisper-pool")
    h.download = mocker.patch(f"{PROVIDERS}.download_best_subtitles", side_effect=download)
    mocker.patch(f"{PROVIDERS}.save_subtitles", side_effect=save)
    mocker.patch(f"{PROVIDERS}.get_target_folder", return_value=None)
    mocker.patch("subtitles.workflows.rollback.get_target_folder", return_value=None)
    mocker.patch(f"{TRANSLATE}.translate_to_file", side_effect=translate)
    mocker.patch("subtitles.workflows.finalize.publish",
                 side_effect=lambda media_type, path, metadata, **kwargs: h.events.append(
                     ("publish", os.path.basename(kwargs["subtitle_path"]))))
    mocker.patch("subtitles.workflows.finalize.announce")
    return h


def _run(h: SimpleNamespace, *alpha3: str, origin: str = "scheduled", attempted: set | None = None,
         missing: Any = None, job_id: int | None = 7) -> list:
    """Run the search, recording every result as a caller does, and return the results."""
    def parse(languages, language_items_by_object=None):
        parsed = [Language(code) for code in alpha3]
        if language_items_by_object is not None:
            for language in parsed:
                language_items_by_object[language] = (CODE2[language.alpha3], "False", "False")
        return parsed

    results = []
    for result in engine.run_download(h.video_path, [("x", "False", "False")], "English", "scene", "Movie", "movie",
                                      1, origin=origin, language_parser=parse, job_id=job_id,
                                      attempted_languages=attempted, missing_languages=missing, media_id=42):
        h.events.append(("record", os.path.basename(result.subs_path), finalize.history_action(result, 1)))
        results.append(result)
        finalize.complete(result)
    return results


def _files(h: SimpleNamespace) -> dict[str, str]:
    return {name: open(h.tmp / name).read() for name in sorted(os.listdir(h.tmp)) if name.endswith(".srt")}


# --- conditions -----------------------------------------------------------------------------------------------


def test_providers_attempt_downloads_and_records_with_the_workflow_columns(harness):
    harness.workflow = _workflow(Attempt(id="a1", source="providers"))
    harness.offers = {"fra": [_subtitle("fra", "s1")]}

    results = _run(harness, "fra")

    assert [(r.workflow_id, json.loads(r.workflow_attempt), r.provider) for r in results] == \
        [(3, {"id": "a1", "source": "providers"}, "prov")]
    assert harness.events == [("record", "Movie.fr.srt", 1), ("publish", "Movie.fr.srt")]
    # The pool of the custom workflow is used, never the default one.
    assert harness.download.call_args.kwargs["fallback_allowed"] is False


@pytest.mark.parametrize("languages, origin, missing_days, days_ago, runs", [
    (("de",), "scheduled", 0, None, False),
    (("fr",), "scheduled", 0, None, True),
    (None, "import_webhook", 0, None, False),
    (None, "manual_item", 0, None, True),
    (None, "scheduled", 3, None, False),
    (None, "scheduled", 3, 2, False),
    (None, "scheduled", 3, 4, True),
])
def test_attempt_conditions(harness, languages, origin, missing_days, days_ago, runs):
    missing_since = None if days_ago is None else time.time() - days_ago * DAY
    harness.workflow = _workflow(Attempt(id="a1", source="providers", languages=languages,
                                         triggers=frozenset({"scheduled", "manual"}), missing_days=missing_days))
    harness.offers = {"fra": [_subtitle("fra", "s1")]}
    harness.missing_since = {("fr", "False", "False"): missing_since}
    attempted: set = set()

    results = _run(harness, "fra", origin=origin, attempted=attempted)

    assert bool(results) is runs
    # A language for which no attempt ran is not a failed search.
    assert attempted == ({("fr", "False", "False")} if runs else set())


def test_score_condition_per_step(harness, mocker):
    commands = []
    mocker.patch("subtitles.workflows.steps.command.run_command",
                 side_effect=lambda **kwargs: commands.append(kwargs["command"]) or "ok")
    harness.workflow = _workflow(Attempt(id="a1", source="providers"),
                                 final=(_step("command", "low", movie=70, operator="lt", command="low"),
                                        _step("command", "high", movie=80, command="high")))
    # 90 out of 120 is 75%.
    harness.offers = {"fra": [_subtitle("fra", "s1", score=90)]}

    _run(harness, "fra")

    assert commands == ["high"]


def test_command_runs_with_post_processing_disabled(harness, mocker):
    postprocessing = mocker.patch("subtitles.workflows.steps.command.postprocessing", return_value=True)
    mocker.patch("subtitles.workflows.steps.command.set_chmod")
    harness.workflow = _workflow(Attempt(id="a1", source="providers"),
                                 final=(_step("command", command="echo {{subtitles}}"),))
    harness.offers = {"fra": [_subtitle("fra", "s1")]}

    _run(harness, "fra")

    assert postprocessing.call_count == 1
    assert str(harness.tmp / "Movie.fr.srt") in postprocessing.call_args.args[0]


def test_unavailable_attempt_is_skipped_and_not_counted(harness, monkeypatch):
    monkeypatch.setattr(settings.general, "enabled_providers", ["prov"])
    harness.workflow = _workflow(Attempt(id="w", source="whisper"))
    attempted: set = set()

    assert _run(harness, "fra", attempted=attempted) == []
    assert attempted == set()


@pytest.mark.parametrize("has_file", [True, False])
def test_without_providers_an_existing_file_is_still_translated(harness: SimpleNamespace, mocker: MockerFixture,
                                                                monkeypatch: pytest.MonkeyPatch,
                                                                has_file: bool) -> None:
    monkeypatch.setattr(settings.general, "enabled_providers", [])
    source = harness.tmp / "Movie.en.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n")
    artifact = Artifact(path=str(source), language=Language("eng"), source="existing", provider=None, score=None,
                        max_score=120, subtitle=None)
    mocker.patch.object(custom.ExistingSource, "search", return_value=artifact if has_file else None)
    harness.workflow = _workflow(Attempt(id="a1", source="providers", transforms=(_translate(),)))

    results = _run(harness, "fra")

    assert len(results) == (1 if has_file else 0)
    assert len(harness.translations) == (1 if has_file else 0)
    assert source.exists()


def test_throttled_pools_count_as_skipped(harness):
    harness.workflow = _workflow(Attempt(id="a1", source="providers"), Attempt(id="w", source="whisper"))
    harness.workflow_pool.return_value = None
    harness.whisper_pool.return_value = None
    attempted: set = set()

    assert _run(harness, "fra", attempted=attempted) == []
    assert attempted == set()


def test_a_throttled_attempt_beside_a_failed_one_is_not_a_failed_search(harness):
    harness.workflow = _workflow(Attempt(id="a1", source="providers"), Attempt(id="w", source="whisper"))
    harness.whisper_pool.return_value = None
    attempted: set = set()

    assert _run(harness, "fra", attempted=attempted) == []
    assert attempted == set()


def test_failed_attempts_count_as_searched_once(harness):
    harness.workflow = _workflow(Attempt(id="a1", source="providers"), Attempt(id="a2", source="providers"))
    attempted: set = set()

    assert _run(harness, "fra", attempted=attempted) == []
    assert attempted == {("fr", "False", "False")}


# --- fall-through and rollback --------------------------------------------------------------------------------


def test_miss_and_provider_error_fall_through_to_the_next_attempt(harness):
    harness.workflow = _workflow(Attempt(id="a1", source="providers", languages=("de",)),
                                 Attempt(id="a2", source="providers", transforms=(_translate("t", "de"),)),
                                 Attempt(id="a3", source="providers", transforms=(_translate("t2", "en"),)))
    harness.errors = {"deu"}
    harness.offers = {"eng": [_subtitle("eng", "e1")]}

    results = _run(harness, "fra")

    assert [(r.history_action, json.loads(r.workflow_attempt)["id"]) for r in results] == [(1, "a3"), (6, "a3")]


def test_required_failure_rolls_back_restores_and_excludes_the_subtitle(harness, mocker):
    (harness.tmp / "Movie.fr.srt").write_text("mine")
    statuses = iter(["failed", "ok"])
    mocker.patch.dict(publishing._TRANSFORMS, {"command": lambda ctx, artifact, transform:
                                           publishing.StepOutcome(next(statuses), artifact)})
    harness.workflow = _workflow(Attempt(id="a1", source="providers", transforms=(
                                     _step("command", required=True, command="check"),)),
                                 Attempt(id="a2", source="providers"))
    harness.offers = {"fra": [_subtitle("fra", "best", score=110), _subtitle("fra", "second", score=100)]}

    results = _run(harness, "fra")

    # The first attempt downloaded "best", its required command failed: the file was put back, then the next
    # attempt never got "best" again.
    assert [r.subs_id for r in results] == ["second"]
    assert [saved for saved, _ in harness.saved] == ["best", "second"]
    assert _files(harness) == {"Movie.fr.srt": "downloaded second"}


def test_required_final_step_failure_removes_a_created_file(harness, mocker):
    mocker.patch.dict(publishing._TRANSFORMS, {"command": lambda ctx, artifact, transform:
                                           publishing.StepOutcome("failed", artifact)})
    harness.workflow = _workflow(Attempt(id="a1", source="providers"),
                                 final=(_step("command", required=True, command="check"),))
    harness.offers = {"fra": [_subtitle("fra", "s1")]}

    assert _run(harness, "fra") == []
    assert _files(harness) == {}
    assert harness.events == []


def test_failed_translation_rolls_back_and_the_next_attempt_runs(harness):
    harness.workflow = _workflow(Attempt(id="a1", source="providers", transforms=(_translate(keep=False),)),
                                 Attempt(id="a2", source="providers", transforms=(_translate("t2", "de"),)))
    harness.offers = {"eng": [_subtitle("eng", "e1")], "deu": [_subtitle("deu", "d1")]}
    harness.translate_error = RuntimeError("translator down")

    results = _run(harness, "fra")

    assert [r.history_action for r in results] == [1]
    # Both attempts tried to translate; the downloaded English source, not kept, is removed at the end. The
    # German one was kept, so it is recorded as a download.
    assert [source for source, _, _ in harness.translations] == ["en", "de"]
    assert _files(harness) == {"Movie.de.srt": "downloaded d1"}
    assert ("record", "Movie.de.srt", 1) in harness.events


# --- intermediates and kept sources --------------------------------------------------------------------------


def test_source_not_kept_is_reused_for_the_next_language_then_removed(harness):
    harness.workflow = _workflow(Attempt(id="a1", source="providers", transforms=(_translate(keep=False),)))
    harness.offers = {"eng": [_subtitle("eng", "e1")]}

    results = _run(harness, "fra", "deu")

    assert [(r.history_action, os.path.basename(r.subs_path)) for r in results] == \
        [(6, "Movie.fr.srt"), (6, "Movie.de.srt")]
    # Downloaded once, translated twice, never recorded, removed at the end.
    assert [saved for saved, _ in harness.saved] == ["e1"]
    assert [(source, target) for source, target, _ in harness.translations] == [("en", "fr"), ("en", "de")]
    assert sorted(_files(harness)) == ["Movie.de.srt", "Movie.fr.srt"]
    assert not any(event[1] == "Movie.en.srt" for event in harness.events)


def test_kept_source_is_recorded_before_the_translation(harness):
    harness.workflow = _workflow(Attempt(id="a1", source="providers", transforms=(_translate(),)))
    harness.offers = {"eng": [_subtitle("eng", "e1")]}

    results = _run(harness, "fra")

    assert [(r.history_action, r.workflow_id) for r in results] == [(1, 3), (6, 3)]
    assert harness.events[:2] == [("record", "Movie.en.srt", 1), ("publish", "Movie.en.srt")]
    assert sorted(_files(harness)) == ["Movie.en.srt", "Movie.fr.srt"]


def test_source_not_kept_never_removes_a_file_that_existed(harness):
    (harness.tmp / "Movie.en.srt").write_text("mine")
    harness.workflow = _workflow(Attempt(id="a1", source="providers", transforms=(_translate(keep=False),)))
    harness.offers = {"eng": [_subtitle("eng", "e1")]}

    _run(harness, "fra")

    assert _files(harness)["Movie.en.srt"] == "mine"


def test_existing_source_is_translated_and_never_removed(harness, mocker):
    (harness.tmp / "Movie.en.srt").write_text("mine")
    mocker.patch("subtitles.workflows.steps.existing._indexed_files", return_value=[
        {"code2": "en", "forced": False, "hi": False, "path": str(harness.tmp / "Movie.en.srt"),
         "embedded_track_id": None}])
    mocker.patch("subtitles.embedded._language_from_alpha2", side_effect=lambda code: Language("eng"))
    # The content of the file is a marker followed through the translation, not a subtitle.
    mocker.patch("subtitles.workflows.steps.existing.read_text", return_value="mine")
    harness.workflow = _workflow(Attempt(id="x", source="existing", transforms=(_translate(keep=False),)))

    results = _run(harness, "fra")

    assert [(r.history_action, json.loads(r.workflow_attempt)) for r in results] == \
        [(6, {"id": "x", "source": "existing"})]
    assert _files(harness) == {"Movie.en.srt": "mine", "Movie.fr.srt": "translated from mine"}


HI_SUBTITLE = "1\n00:00:01,000 --> 00:00:02,000\nHello.\n\n2\n00:00:03,000 --> 00:00:04,000\n[door slams]\n"


def _remove_hi() -> Transform:
    return Transform(id="m", type="mods", max_score=ScoreCondition(), mods=("remove_HI",))


def test_source_not_kept_is_outside_the_media_folder_when_the_translation_is_recorded(harness):
    harness.workflow = _workflow(Attempt(id="a1", source="providers", transforms=(_translate(keep=False),)))
    harness.offers = {"eng": [_subtitle("eng", "e1")]}
    seen = []

    def missing(path, media_type):
        seen.append(sorted(_files(harness)))
        return [Language("fra"), Language("deu")]

    _run(harness, "fra", "deu", missing=missing)

    # Recording French indexes the media folder: the English source must not be there by then.
    assert seen == [[], ["Movie.fr.srt"]]
    assert not os.path.exists(os.path.dirname(harness.translations[0][2]))


@pytest.mark.parametrize("error", [None, RuntimeError("translator down")])
def test_steps_before_a_translation_never_change_an_existing_source(harness, mocker, error):
    existing = harness.tmp / "Movie.en.hi.srt"
    existing.write_text(HI_SUBTITLE)
    mocker.patch("subtitles.workflows.steps.existing._indexed_files", return_value=[
        {"code2": "en", "forced": False, "hi": True, "path": str(existing), "embedded_track_id": None}])
    mocker.patch("subtitles.embedded._language_from_alpha2", side_effect=lambda code: Language("eng"))
    harness.workflow = _workflow(Attempt(id="x", source="existing",
                                         transforms=(_remove_hi(), _translate(keep=False))))
    harness.translate_error = error

    _run(harness, "fra")

    files = _files(harness)
    assert existing.read_text() == HI_SUBTITLE
    assert "Movie.en.srt" not in files
    assert ("Movie.fr.srt" in files) is (error is None)
    if error is None:
        assert "door slams" not in files["Movie.fr.srt"]


def test_mods_on_an_extracted_temporary_track_never_write_next_to_the_video(harness, tracks, mocker):
    from subtitles.embedded import VideoTrack
    (harness.tmp / "Movie.en.srt").write_text("mine")
    tracks.tracks = [VideoTrack(index=4, language=Language("eng"), codec="subrip")]
    apply_mods = mocker.patch("subtitles.workflows.steps.mods.subtitles_apply_mods",
                              side_effect=lambda **kwargs: kwargs["subtitle_path"])
    harness.workflow = _workflow(Attempt(id="e", source="embedded",
                                         transforms=(_remove_hi(), _translate(keep=False))))

    _run(harness, "fra")

    assert apply_mods.call_args.kwargs["in_place"] is True
    assert _files(harness)["Movie.en.srt"] == "mine"


def test_a_rejected_translation_source_is_not_reused(harness, mocker):
    statuses = iter(["failed", "ok"])
    mocker.patch.dict(publishing._TRANSFORMS, {"command": lambda ctx, artifact, transform:
                                           publishing.StepOutcome(next(statuses), artifact)})
    harness.workflow = _workflow(
        Attempt(id="a1", source="providers",
                transforms=(_translate(keep=False), _step("command", required=True, command="check"))),
        Attempt(id="a2", source="providers",
                transforms=(_translate("t2", keep=False), _step("command", "c2", required=True, command="check"))))
    harness.offers = {"eng": [_subtitle("eng", "best", score=110), _subtitle("eng", "second", score=100)]}

    results = _run(harness, "fra")

    assert [saved for saved, _ in harness.saved] == ["best", "second"]
    assert [json.loads(r.workflow_attempt)["id"] for r in results] == ["a2"]
    assert _files(harness) == {"Movie.fr.srt": "translated from downloaded second"}


def test_kept_source_renamed_by_the_mods_is_recorded_under_its_new_name(harness, mocker):
    def rename(ctx, artifact, transform):
        path = str(harness.tmp / "Movie.en.renamed.srt")
        os.replace(artifact.path, path)
        return publishing.StepOutcome("ok", replace(artifact, path=path))

    mocker.patch.dict(publishing._TRANSFORMS, {"mods": rename})
    harness.workflow = _workflow(Attempt(id="a1", source="providers", transforms=(_remove_hi(), _translate())))
    harness.offers = {"eng": [_subtitle("eng", "e1")]}

    results = _run(harness, "fra")

    assert os.path.basename(results[0].subs_path) == "Movie.en.renamed.srt"


@pytest.mark.parametrize("code2, code3, expected", [("pb", "pob", ("por", "BR")), ("zt", "zht", ("zho", "TW"))])
def test_translating_from_a_custom_language_searches_it(mocker, code2, code3, expected):
    mocker.patch("subtitles.embedded.alpha3_from_alpha2", return_value=code3)
    attempt = Attempt(id="a", source="providers", transforms=(_translate(source=code2),))

    ctx = SimpleNamespace(language=SimpleNamespace(language=Language("fra")))
    language = custom._search_language(ctx, attempt)

    assert (language.alpha3, str(language.country)) == expected


# --- extracted tracks -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("source", ["providers", "whisper"])
def test_an_existing_source_is_translated_instead_of_a_download(mocker: MockerFixture, source: str) -> None:
    artifact = Artifact(path="/media/video.en.srt", language=Language("eng"), source="existing", provider=None,
                        score=None, max_score=360, subtitle=None)
    mocker.patch.object(custom.ExistingSource, "search", return_value=artifact)
    download = mocker.patch.object(custom, "_obtain_download")
    ctx = SimpleNamespace(intermediates={}, rejected_subtitles=set(), save_mods=(),
                          language=SimpleNamespace(language=Language("fra")))
    attempt = Attempt(id="a", source=source, transforms=(_translate(),))

    obtained = custom._obtain(ctx, attempt, None)

    assert obtained.reused is True
    assert obtained.artifacts == [artifact]
    download.assert_not_called()

    ctx.rejected_subtitles.add(("existing", artifact.path))
    assert custom._obtain(ctx, attempt, None) == "miss"
    download.assert_not_called()


@pytest.fixture
def tracks(mocker, harness):
    """Fake video tracks and extraction."""
    import subtitles.embedded as embedded
    state = SimpleNamespace(tracks=[], calls=[])

    def extract(video_path, track_id, code2, forced, hi, directory=None, convert_to_srt=False):
        state.calls.append((track_id, convert_to_srt))
        path = os.path.join(directory or str(harness.tmp), f"Movie.{code2}.srt")
        if os.path.exists(path):
            raise embedded.SubtitlesAlreadyExistError(path)
        with open(path, "w") as output:
            output.write(f"track {track_id}")
        return path

    mocker.patch.object(embedded, "read_text_tracks", side_effect=lambda path: state.tracks)
    mocker.patch.object(embedded, "extract_video_track", side_effect=extract)
    return state


def test_extracted_track_is_the_result_and_converted_without_original_format(harness, tracks, mocker):
    from subtitles.embedded import VideoTrack
    mocker.patch(f"{ENGINE}.get_profiles_list", return_value={"originalFormat": "0", "items": []})
    tracks.tracks = [VideoTrack(index=2, language=Language("fra"), codec="ass")]
    harness.workflow = _workflow(Attempt(id="e", source="embedded"))

    results = _run(harness, "fra")

    assert [(r.history_action, r.score, r.workflow_id) for r in results] == [(7, 120, 3)]
    assert tracks.calls == [(2, True)]


def test_taken_track_name_is_a_miss_and_the_next_attempt_runs(harness, tracks):
    from subtitles.embedded import VideoTrack
    (harness.tmp / "Movie.fr.srt").write_text("mine")
    tracks.tracks = [VideoTrack(index=2, language=Language("fra"), codec="subrip")]
    harness.workflow = _workflow(Attempt(id="e", source="embedded"),
                                 Attempt(id="p", source="providers", languages=("fr",)))
    harness.offers = {"fra": [_subtitle("fra", "s1")]}

    results = _run(harness, "fra")

    assert [json.loads(r.workflow_attempt)["id"] for r in results] == ["p"]
    assert tracks.calls == [(2, False)]


def test_extracted_source_not_kept_leaves_nothing(harness, tracks):
    from subtitles.embedded import VideoTrack
    tracks.tracks = [VideoTrack(index=4, language=Language("eng"), codec="subrip")]
    harness.workflow = _workflow(Attempt(id="e", source="embedded", transforms=(_translate(keep=False),)))

    results = _run(harness, "fra")

    assert [r.history_action for r in results] == [6]
    assert _files(harness) == {"Movie.fr.srt": "translated from track 4"}
    temporary = harness.translations[0][2]
    assert not os.path.exists(os.path.dirname(temporary))


# --- cutoff, hand-off, limits ---------------------------------------------------------------------------------


def test_cutoff_reached_by_the_first_language_skips_the_second(harness):
    harness.workflow = _workflow(Attempt(id="a1", source="providers"))
    harness.offers = {"fra": [_subtitle("fra", "f1")], "deu": [_subtitle("deu", "d1")]}
    calls = []

    def missing(path, media_type):
        calls.append(len(calls))
        return [Language("fra"), Language("deu")] if not calls[1:] else []

    results = _run(harness, "fra", "deu", missing=missing)

    assert [r.subs_id for r in results] == ["f1"]


def test_sync_is_handed_off_with_the_workflow_flags(harness, mocker):
    queued = []

    def sync_subtitles(**kwargs):
        queued.append(kwargs)
        harness.events.append(("sync", os.path.basename(kwargs["srt_path"])))
        kwargs["callback"]()

    mocker.patch.object(sync_step, "sync_subtitles", side_effect=sync_subtitles)
    harness.workflow = _workflow(Attempt(id="a1", source="providers"),
                                 final=(_step("sync"), _step("mods")))
    harness.offers = {"fra": [_subtitle("fra", "s1")]}

    _run(harness, "fra")

    # Global synchronization is disabled: the workflow enables it, and its job ignores the global threshold.
    assert queued[0]["enabled_by_workflow"] is True and queued[0]["apply_global_threshold"] is False
    assert harness.events == [("record", "Movie.fr.srt", 1), ("sync", "Movie.fr.srt"), ("publish", "Movie.fr.srt")]


@pytest.mark.parametrize("source", ["providers", "whisper"])
def test_a_normal_subtitle_never_replaces_the_file_for_a_hearing_impaired_language(
        harness: SimpleNamespace, mocker: MockerFixture, source: str) -> None:
    existing = harness.tmp / "Movie.fr.srt"
    existing.write_text("mine")
    harness.workflow = _workflow(Attempt(id="a1", source=source))
    harness.offers = {"fra": [_subtitle("fra", "s1")]}
    mocker.patch("subtitles.workflows.steps.whisper.get_whisper_pool", return_value="whisper-pool")
    mocker.patch("subtitles.workflows.steps.whisper.download_best_subtitles",
                 return_value={harness.video: [_subtitle("fra", "w1", provider="whisperai")]})

    def parse(languages: list, language_items_by_object: dict | None = None) -> list:
        language = Language.rebuild(Language("fra"), hi=True)
        if language_items_by_object is not None:
            language_items_by_object[language] = ("fr", "False", "True")
        return [language]

    results = list(engine.run_download(harness.video_path, [("fr", "True", "False")], "English", "scene", "Movie",
                                       "movie", 1, origin="scheduled", language_parser=parse, job_id=7, media_id=42))

    assert harness.download.called or source == "whisper"
    assert results == []
    assert existing.read_text() == "mine"


@pytest.mark.parametrize("keep", [False, True])
def test_synchronizing_a_source_which_is_not_kept_writes_no_history(harness: SimpleNamespace,
                                                                    mocker: MockerFixture, keep: bool) -> None:
    perform = mocker.patch.object(sync_step, "perform_sync", return_value="ok")
    harness.workflow = _workflow(Attempt(id="a1", source="providers",
                                         transforms=(_step("sync", required=True), _translate(keep=keep))))
    harness.offers = {"eng": [_subtitle("eng", "e1")]}

    _run(harness, "fra")

    assert [call.kwargs["record_history"] for call in perform.call_args_list] == [keep]


def test_cancel_while_waiting_for_the_translation_limiter(harness, monkeypatch, mocker):
    monkeypatch.setattr(settings.general, "concurrent_jobs", 1)
    canceled = threading.Event()
    mocker.patch("subtitles.workflows.limits.jobs_queue",
                 SimpleNamespace(raise_if_cancel_requested=lambda job_id: _raise_if(canceled)))
    harness.workflow = _workflow(Attempt(id="a1", source="providers", transforms=(_translate(keep=False),)))
    harness.offers = {"eng": [_subtitle("eng", "e1")]}
    errors = []

    with translation_limiter.acquire(None):
        worker = threading.Thread(target=lambda: _capture(errors, lambda: _run(harness, "fra")))
        worker.start()
        time.sleep(0.3)
        assert worker.is_alive()
        canceled.set()
        worker.join(5)

    assert [type(error) for error in errors] == [JobCanceled]
    assert harness.translations == []
    # The downloaded source is removed when the run ends.
    assert _files(harness) == {}


def _raise_if(event: threading.Event) -> None:
    if event.is_set():
        raise JobCanceled()


def _capture(errors: list, function) -> None:
    try:
        function()
    except BaseException as error:
        errors.append(error)


# --- default workflow fixes -----------------------------------------------------------------------------------


def test_translation_renamed_by_the_mods_is_recorded_under_its_new_name(mocker):
    renamed = Transform(id="mods", type="mods", max_score=ScoreCondition())
    ctx = publishing.final_steps_context("scheduled", "movie", "/media/Movie.mkv", "English")
    ctx.workflow = Workflow(id=65535, name="Default workflow", final_steps=(renamed,))
    ctx.language = SimpleNamespace(language=Language("fra", hi=True), code2="fr")
    mocker.patch(f"{PUBLISHING}._media_metadata", return_value=SimpleNamespace(radarrId=42))
    mocker.patch(f"{PUBLISHING}.language_from_alpha3", return_value="French")
    mocker.patch(f"{PUBLISHING}.path_mappings", SimpleNamespace(path_replace_reverse_movie=lambda path: path))
    mocker.patch("subtitles.workflows.finalize.announce")
    mocker.patch.dict(publishing._TRANSFORMS, {"mods": lambda c, artifact, transform: publishing.StepOutcome(
        "ok", engine.Artifact(path="/media/Movie.fr.srt", language=Language("fra"), source="providers",
                              provider=None, score=60, max_score=120, subtitle=None, history_action=6))})
    artifact = engine.Artifact(path="/media/Movie.fr.hi.srt", language=Language("fra", hi=True),
                               source="providers", provider=None, score=60, max_score=120, subtitle=None,
                               history_action=6, description="Translated.")

    result = engine._process_translation(ctx, Attempt(id="a", source="providers"), artifact)

    assert (result.subs_path, result.language_code) == ("/media/Movie.fr.srt", "fr")


def test_effective_workflow_drops_unavailable_steps(monkeypatch):
    monkeypatch.setattr(settings.general, "postprocessing_cmd", "")
    workflow = _workflow(Attempt(id="a", source="providers", transforms=(_step("command"), _translate())),
                         final=(_step("command"), _step("command", "c2", command="run")))

    effective = custom.effective_workflow(workflow)

    assert [step.id for step in effective.attempts[0].transforms] == ["t"]
    assert [step.id for step in effective.final_steps] == ["c2"]


# --- upgrade ---------------------------------------------------------------------------------------------------


def _upgrade(h: SimpleNamespace, alpha3: str, previous: str | None = None, minimum: int = 80) -> list:
    """Run an upgrade search for one language, recording every result as the upgrade job does."""
    def parse(languages, language_items_by_object=None):
        return [Language(alpha3)]

    results = []
    for result in engine.run_download(h.video_path, [("x", "False", "False")], "English", "scene", "Movie", "movie",
                                      1, origin="upgrade", language_parser=parse, job_id=7, media_id=42,
                                      forced_minimum_score=minimum, previous_subtitles_to_delete=previous):
        h.events.append(("record", os.path.basename(result.subs_path), finalize.history_action(result, 3)))
        results.append(result)
        finalize.complete(result)
    return results


def test_upgrade_ignores_trigger_and_missing_days_and_runs_the_transforms(harness, mocker):
    ran = []
    mocker.patch.dict(publishing._TRANSFORMS, {"command": lambda ctx, artifact, transform: ran.append(transform.id)
                                           or publishing.StepOutcome("ok", artifact)})
    harness.workflow = _workflow(
        Attempt(id="a1", source="providers", triggers=frozenset({"import"}), missing_days=30,
                transforms=(_step("command", "attempt", command="run"),)),
        final=(_step("command", "final", command="run"),))
    harness.offers = {"fra": [_subtitle("fra", "low", score=80), _subtitle("fra", "high", score=100)]}

    results = _upgrade(harness, "fra")

    assert [(r.subs_id, r.workflow_id, json.loads(r.workflow_attempt)["id"]) for r in results] == [("high", 3, "a1")]
    assert results[0].message.startswith("French subtitles upgraded from prov")
    assert harness.download.call_args.kwargs["min_score"] == 81
    assert ran == ["attempt", "final"]
    assert harness.events == [("record", "Movie.fr.srt", 3), ("publish", "Movie.fr.srt")]


def test_upgrade_without_a_providers_attempt_does_not_read_the_video(harness, mocker):
    video = mocker.patch(f"{ENGINE}.get_video", return_value=harness.video)
    harness.workflow = _workflow(Attempt(id="other", source="providers", languages=("de",)),
                                 Attempt(id="t", source="providers", transforms=(_translate(),)))
    harness.offers = {"fra": [_subtitle("fra", "s1", score=100)], "eng": [_subtitle("eng", "e1", score=100)]}

    assert _upgrade(harness, "fra") == []
    assert video.call_count == 0
    assert harness.download.call_count == 0
    assert harness.translations == []


def test_upgrade_never_translates_a_source_language_result(harness):
    # A providers attempt in the translation source language is not an upgrade of the wanted language.
    harness.workflow = _workflow(Attempt(id="t", source="providers", transforms=(_translate(),)),
                                 Attempt(id="fr", source="providers", languages=("fr",)))
    harness.offers = {"fra": [_subtitle("fra", "f1", score=100)], "eng": [_subtitle("eng", "e1", score=100)]}

    results = _upgrade(harness, "fra")

    assert [r.subs_id for r in results] == ["f1"]
    assert harness.translations == []


def test_upgrade_rollback_restores_the_replaced_subtitle(harness, mocker):
    mocker.patch.dict(publishing._TRANSFORMS, {"command": lambda ctx, artifact, transform:
                                           publishing.StepOutcome("failed", artifact)})
    previous = harness.tmp / "Movie.fr.ass"
    previous.write_text("old")
    harness.workflow = _workflow(Attempt(id="a1", source="providers"),
                                 final=(_step("command", required=True, command="run"),))
    harness.offers = {"fra": [_subtitle("fra", "s1", score=100)]}

    assert _upgrade(harness, "fra", previous=str(previous)) == []
    assert previous.read_text() == "old"
    assert _files(harness) == {}
    assert harness.events == []
