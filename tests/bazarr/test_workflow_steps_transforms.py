# coding=utf-8
"""Tests of the sync, mods and command workflow steps."""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from subzero.language import Language

from app.config import settings
from subtitles.workflows.model import (
    DEFAULT_WORKFLOW_ID,
    Artifact,
    RunContext,
    ScoreCondition,
    Transform,
    Workflow,
)
from subtitles.workflows.steps import command as command_step
from subtitles.workflows.steps import mods as mods_step
from subtitles.workflows.steps import sync as sync_step

MEDIA_IDS = {
    "series": {"sonarr_series_id": 3, "sonarr_episode_id": 17},
    "movie": {"radarr_id": 7},
    "sports": {"sportarr_league_id": 5, "sports_event_id": 11},
}
COMMAND_IDS = {"series": ("3", "17"), "movie": (None, "7"), "sports": ("5", "11")}


def _context(media_type: str = "series", workflow_id: int = DEFAULT_WORKFLOW_ID, **kwargs: Any) -> RunContext:
    """Build a run context for one media type."""
    kwargs.setdefault("origin", "scheduled")
    return RunContext(workflow=Workflow(id=workflow_id, name="test"), media_type=media_type,
                      path="/media/video.mkv", audio_language="English", **MEDIA_IDS[media_type], **kwargs)


def _artifact(score: int = 324, provider_subtitle: bool = True, hi: bool = False) -> Artifact:
    """Build a downloaded English artifact."""
    language = Language.rebuild(Language("eng"), hi=hi)
    subtitle = SimpleNamespace(language=language, provider_name="prov", uploader="up", release_info="rel",
                               id="sub-1") if provider_subtitle else None
    return Artifact(path="/media/video.en.srt", language=language, source="providers", provider="prov",
                    score=score, max_score=360, subtitle=subtitle, created_paths=["/media/video.en.srt"])


def _transform(kind: str, **kwargs: Any) -> Transform:
    """Build a step without a score condition."""
    return Transform(id="t1", type=kind, max_score=ScoreCondition(), **kwargs)


@pytest.fixture(autouse=True)
def _languages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the database backed language lookups."""
    monkeypatch.setattr(sync_step, "alpha2_from_alpha3", lambda code: "en")
    monkeypatch.setattr(command_step, "alpha2_from_alpha3", lambda code: "en")
    monkeypatch.setattr(command_step, "language_from_alpha3", lambda code: "English")
    monkeypatch.setattr(command_step, "alpha2_from_language", lambda name: "en")
    monkeypatch.setattr(command_step, "alpha3_from_language", lambda name: "eng")
    monkeypatch.setattr(mods_step, "alpha2_from_alpha3", lambda code: "en")


@pytest.fixture
def queued(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Enable sync and record the requested sync jobs."""
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(settings.subsync, "use_subsync", True)
    monkeypatch.setattr(sync_step, "sync_checker", lambda subtitle: True)
    monkeypatch.setattr(sync_step, "sync_subtitles", lambda **kwargs: calls.append(kwargs))
    return calls


@pytest.mark.parametrize("media_type", list(MEDIA_IDS))
def test_hand_off_queues_the_same_call_as_before(queued: list[dict[str, Any]], media_type: str) -> None:
    ran: list[bool] = []

    def callback() -> None:
        ran.append(True)

    assert sync_step.hand_off(_context(media_type), _artifact(hi=True), callback) is True

    assert queued == [{"video_path": "/media/video.mkv", "srt_path": "/media/video.en.srt", "forced": False,
                       "hi": True, "srt_lang": "en", "percent_score": 90.0, "callback": callback,
                       **MEDIA_IDS[media_type]}]
    assert ran == []


@pytest.mark.parametrize("enabled,checked", [(False, True), (True, False)])
def test_hand_off_runs_the_callback_directly_without_sync(queued: list[dict[str, Any]],
                                                          monkeypatch: pytest.MonkeyPatch,
                                                          enabled: bool, checked: bool) -> None:
    monkeypatch.setattr(settings.subsync, "use_subsync", enabled)
    monkeypatch.setattr(sync_step, "sync_checker", lambda subtitle: checked)
    ran: list[bool] = []

    assert sync_step.hand_off(_context(), _artifact(), lambda: ran.append(True)) is False

    assert ran == [True]
    assert queued == []


def test_sync_checker_is_not_used_without_provider_subtitle(queued: list[dict[str, Any]],
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sync_step, "sync_checker", lambda subtitle: pytest.fail("checker called"))

    assert sync_step.hand_off(_context(), _artifact(provider_subtitle=False), lambda: None) is True


@pytest.mark.parametrize("workflow_id,custom", [(DEFAULT_WORKFLOW_ID, False), (1, True)])
def test_inline_sync_applies_the_global_threshold_to_the_default_workflow_only(
        queued: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, workflow_id: int, custom: bool) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(sync_step, "perform_sync", lambda **kwargs: calls.append(kwargs) or "failed")
    artifact = _artifact()

    outcome = sync_step.apply(_context("movie", workflow_id), artifact, _transform("sync"))

    assert (outcome.status, outcome.artifact) == ("failed", artifact)
    assert calls[0]["apply_global_threshold"] is not custom
    assert calls[0]["enabled_by_workflow"] is custom
    assert calls[0]["radarr_id"] == 7
    assert calls[0]["percent_score"] == 90.0
    assert queued == []


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    """Enable the command and record what is run."""
    calls: list[tuple] = []
    monkeypatch.setattr(settings.general, "use_postprocessing", True)
    monkeypatch.setattr(settings.general, "postprocessing_cmd", "cmd {{score}} {{series_id}} {{episode_id}}")
    monkeypatch.setattr(settings.general, "use_postprocessing_threshold", False)
    monkeypatch.setattr(settings.general, "use_postprocessing_threshold_movie", False)
    monkeypatch.setattr(command_step, "postprocessing", lambda args, path: calls.append(("run", args, path)) or True)
    monkeypatch.setattr(command_step, "set_chmod", lambda subtitles_path: calls.append(("chmod", subtitles_path)))
    return calls


@pytest.mark.parametrize("media_type", list(MEDIA_IDS))
def test_command_placeholders(commands: list[tuple], media_type: str) -> None:
    outcome = command_step.apply(_context(media_type), _artifact(), _transform("command"))

    assert outcome.status == "ok"
    ids = [value for value in COMMAND_IDS[media_type] if value]
    assert commands == [("run", ["cmd", "90.0", *ids], "/media/video.mkv"), ("chmod", "/media/video.en.srt")]


@pytest.mark.parametrize("media_type,suffix", [("series", ""), ("sports", ""), ("movie", "_movie")])
@pytest.mark.parametrize("threshold,status", [(91, "ok"), (90, "skipped")])
def test_command_global_threshold_is_exclusive(commands: list[tuple], monkeypatch: pytest.MonkeyPatch,
                                               media_type: str, suffix: str, threshold: int, status: str) -> None:
    monkeypatch.setattr(settings.general, f"use_postprocessing_threshold{suffix}", True)
    monkeypatch.setattr(settings.general, f"postprocessing_threshold{suffix}", threshold)

    assert command_step.apply(_context(media_type), _artifact(), _transform("command")).status == status
    assert bool(commands) is (status == "ok")


def test_custom_command_ignores_global_switch_and_threshold(commands: list[tuple],
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings.general, "use_postprocessing", False)
    monkeypatch.setattr(settings.general, "use_postprocessing_threshold", True)
    monkeypatch.setattr(settings.general, "postprocessing_threshold", 10)

    outcome = command_step.apply(_context(workflow_id=1), _artifact(), _transform("command", command="mine"))

    assert outcome.status == "ok"
    assert commands[0][1] == ["mine"]


def test_custom_command_can_be_the_one_of_the_settings(commands: list[tuple],
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings.general, "use_postprocessing", False)
    monkeypatch.setattr(settings.general, "postprocessing_cmd", "shared")

    outcome = command_step.apply(_context(workflow_id=1), _artifact(), _transform("command", command=None))

    assert outcome.status == "ok"
    assert commands[0][1] == ["shared"]


def test_default_command_disabled(commands: list[tuple], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings.general, "use_postprocessing", False)

    assert command_step.apply(_context(), _artifact(), _transform("command")).status == "skipped"
    assert commands == []


def test_failed_command_still_sets_permissions(commands: list[tuple], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(command_step, "postprocessing", lambda args, path: False)

    assert command_step.apply(_context(), _artifact(), _transform("command")).status == "failed"
    assert commands == [("chmod", "/media/video.en.srt")]


def test_mods_applied_while_saving_are_not_applied_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mods_step, "subtitles_apply_mods", lambda **kwargs: pytest.fail("applied again"))
    ctx = _context(save_mods=("common",))

    outcome = mods_step.apply(ctx, _artifact(), _transform("mods", mods=("common",)))

    assert outcome.status == "skipped"


def test_mods_rename_updates_the_artifact(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(mods_step, "subtitles_apply_mods",
                        lambda **kwargs: calls.append(kwargs) or "/media/video.en.new.srt")

    outcome = mods_step.apply(_context(), _artifact(provider_subtitle=False, hi=True),
                              _transform("mods", mods=("remove_HI",)))

    assert outcome.status == "ok"
    assert outcome.artifact.path == "/media/video.en.new.srt"
    assert outcome.artifact.created_paths == ["/media/video.en.new.srt"]
    assert outcome.artifact.language.hi is False
    assert calls == [{"language": "en", "subtitle_path": "/media/video.en.srt", "mods": ["remove_HI"],
                      "video_path": "/media/video.mkv", "in_place": False,
                      "keep_existing": True}]


@pytest.mark.parametrize("action", [6, 7])
def test_mods_keep_the_hi_tags_of_a_produced_hi_file(monkeypatch: pytest.MonkeyPatch, action: int) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(mods_step, "subtitles_apply_mods",
                        lambda **kwargs: calls.append(kwargs) or kwargs["subtitle_path"])
    artifact = replace(_artifact(provider_subtitle=False, hi=True), history_action=action)

    only = mods_step.apply(_context(), artifact, _transform("mods", mods=("remove_HI",)))
    others = mods_step.apply(_context(), artifact, _transform("mods", mods=("remove_HI", "common")))

    assert only.status == "skipped"
    assert others.artifact.language.hi is True
    assert [call["mods"] for call in calls] == [["common"]]


def test_mods_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mods_step, "subtitles_apply_mods", lambda **kwargs: None)

    outcome = mods_step.apply(_context(), _artifact(), _transform("mods", mods=("common",)))

    assert outcome.status == "failed"


def test_default_upload_command_has_no_threshold(commands: list[tuple], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings.general, "use_postprocessing_threshold", True)
    monkeypatch.setattr(settings.general, "postprocessing_threshold", 90)

    outcome = command_step.apply(_context(origin="upload"), _artifact(score=360, provider_subtitle=False),
                                 _transform("command"))

    assert outcome.status == "ok"


def test_uploaded_file_saved_with_mods_is_not_modified_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mods_step, "subtitles_apply_mods", lambda **kwargs: pytest.fail("applied again"))
    ctx = _context(origin="upload", save_mods=("common",))

    outcome = mods_step.apply(ctx, _artifact(provider_subtitle=False), _transform("mods", mods=("common",)))

    assert outcome.status == "skipped"
