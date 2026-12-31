# -*- coding: utf-8 -*-
"""Custom workflows for upgrade, manual pick and upload (task R5 of the subtitle workflows plan).

- An upgrade runs one provider search when the workflow has a providers attempt for the language, whatever its
  trigger and missing days, then the final steps of the workflow; otherwise it searches nothing.
- A manual pick and an upload run the final steps of the workflow of their media only, without ``required``.

The boundaries are those of the characterisation tests of manual pick, upload and upgrade, whose ``world`` fixture
is reused. The workflow of the media is given by replacing ``resolve_workflow``.
"""
from __future__ import annotations

from io import BytesIO
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select
from subliminal_patch.score import MAX_SCORES
from subzero.language import Language

import app.database as app_database
from app.config import settings
from subtitles import upgrade, upload
from subtitles.workflows import custom, engine
from subtitles.workflows.model import Attempt, ScoreCondition, Transform, Workflow

from test_workflow_char_manual_upgrade import (  # noqa: F401
    EPISODE_ID, PROVIDER, RADARR_ID, SUBTITLE_TEXT, UPGRADE_MATCHES, UPGRADE_NEW_SCORE,
    UPLOAD_IDS, _ProviderSubtitle, _World, _manual_pick, _published, _run_upgrade, _seed_media, _seed_upgradable,
    world)

EVENT_ID = UPLOAD_IDS["sports"]["sportsEventId"]
MEDIA_IDS = {"series": EPISODE_ID, "movie": RADARR_ID, "sports": EVENT_ID}


def _step(kind: str, step_id: str | None = None, required: bool = False, command: str | None = None,
          mods: tuple[str, ...] | None = None, threshold: int | None = None, operator: str = "lte") -> Transform:
    """Build a step whose score condition uses the same threshold for every media type."""
    return Transform(id=step_id or kind, type=kind, required=required, command=command, mods=mods,
                     max_score=ScoreCondition(episode=threshold, movie=threshold, operator=operator))


def _use(monkeypatch: pytest.MonkeyPatch, workflow: Workflow | None) -> list[tuple]:
    """Give every media the workflow, and the providers source of a custom workflow the fake provider."""
    resolved: list[tuple] = []

    def resolve(media_type: str, media_id: Any, origin: str = "scheduled", fallback_allowed: bool = False) -> Any:
        resolved.append((media_type, media_id))
        if workflow is None:
            return engine.build_default_workflow(origin, media_type, fallback_allowed)
        return workflow

    monkeypatch.setattr(settings.general, "enabled_providers", [PROVIDER])
    monkeypatch.setattr(engine, "resolve_workflow", resolve)
    monkeypatch.setattr(engine, "list_workflows", lambda: [workflow] if workflow is not None else [])
    monkeypatch.setattr(custom, "get_workflow_pool", lambda media_type, profile_id=None: SimpleNamespace(
        providers={PROVIDER}))
    return resolved


def _workflow(*final: Transform, attempts: tuple[Attempt, ...] = ()) -> Workflow:
    return Workflow(id=3, name="Custom", attempts=attempts, final_steps=final)


def _history_workflow(media_type: str) -> list[tuple]:
    table = {"series": app_database.TableHistory, "movie": app_database.TableHistoryMovie,
             "sports": app_database.TableHistorySports}[media_type]
    return [tuple(row) for row in app_database.database.execute(
        select(table.action, table.workflowId, table.workflowAttempt).order_by(table.id)).all()]


# --- helpers of the engine and the custom runner ---------------------------------------------------------------


def test_upgrade_attempt_is_the_first_providers_attempt_for_the_language_without_translation():
    translate = Transform(id="t", type="translate", max_score=ScoreCondition(), from_language="en")
    workflow = _workflow(attempts=(
        Attempt(id="other", source="providers", languages=("de",)),
        Attempt(id="translating", source="providers", transforms=(translate,)),
        Attempt(id="existing", source="existing", transforms=(translate,)),
        Attempt(id="late", source="providers", triggers=frozenset({"import"}), missing_days=30,
                transforms=(_step("command", command="run"),)),
        Attempt(id="second", source="providers")))

    attempt = custom.upgrade_attempt(workflow, "fr")

    assert (attempt, attempt.missing_days) == (workflow.attempts[3], 30)
    assert custom.upgrade_attempt(workflow, "de").id == "other"
    assert custom.upgrade_attempt(_workflow(attempts=workflow.attempts[1:3]), "fr") is None


def test_final_steps_only_drops_attempts_unavailable_steps_and_required(monkeypatch):
    monkeypatch.setattr(settings.general, "subzero_mods", "")
    monkeypatch.setattr(settings.general, "postprocessing_cmd", "")
    workflow = _workflow(_step("mods", "global-mods"), _step("command", "no-text", required=True),
                         _step("command", "run", required=True, command="run"), _step("sync", "sync", required=True),
                         attempts=(Attempt(id="a", source="providers"),))

    only = custom.final_steps_only(workflow)

    assert only.attempts == ()
    assert [(step.id, step.required) for step in only.final_steps] == [("run", False), ("sync", False)]


@pytest.mark.parametrize("steps, expected", [
    ((), ()),
    ((_step("mods", mods=("remove_tags",)), _step("sync")), ("remove_tags",)),
    ((_step("mods", mods=("remove_tags",), threshold=90),), ()),
    ((_step("sync"), _step("mods", mods=("remove_tags",))), ()),
    ((_step("mods"),), ("OCR_fixes",)),
])
def test_save_time_mods(monkeypatch, steps, expected):
    monkeypatch.setattr(settings.general, "subzero_mods", "OCR_fixes")

    assert custom.save_time_mods(steps) == expected


def test_media_final_steps_workflow(monkeypatch):
    monkeypatch.setattr(settings.general, "postprocessing_cmd", "")
    workflow = _workflow(_step("command", required=True, command="run"))
    resolved = _use(monkeypatch, workflow)

    assert engine.media_final_steps_workflow("movie", None) is None
    only = engine.media_final_steps_workflow("movie", 42)
    assert [(step.id, step.required) for step in only.final_steps] == [("command", False)]
    assert resolved == [("movie", 42)]

    _use(monkeypatch, None)
    assert engine.media_final_steps_workflow("movie", 42) is None

    def broken(*args: Any, **kwargs: Any) -> Workflow:
        raise RuntimeError("database down")

    monkeypatch.setattr(engine, "resolve_workflow", broken)
    assert engine.media_final_steps_workflow("movie", 42) is None


def test_upgrade_searches(monkeypatch):
    resolved = _use(monkeypatch, None)
    # Without any custom workflow, the media workflow is not even read.
    assert engine.upgrade_searches("movie", 42, "fr") is True
    assert resolved == []

    _use(monkeypatch, _workflow(attempts=(Attempt(id="a", source="providers", languages=("fr",)),)))
    assert engine.upgrade_searches("movie", 42, "fr") is True
    assert engine.upgrade_searches("movie", 42, "de") is False

    def broken() -> list:
        raise RuntimeError("database down")

    monkeypatch.setattr(engine, "list_workflows", broken)
    assert engine.upgrade_searches("movie", 42, "de") is True


def test_upgrade_never_runs_without_providers_for_a_custom_workflow(monkeypatch):
    monkeypatch.setattr(settings.general, "use_embedded_subs", True)
    monkeypatch.setattr(settings.translator, "translate_fallback_enabled", False)
    _use(monkeypatch, _workflow(attempts=(Attempt(id="e", source="embedded"),)))

    assert engine.can_run_without_providers("scheduled", "movie") is True
    assert engine.can_run_without_providers("upgrade", "movie") is False


# --- upgrade ---------------------------------------------------------------------------------------------------


def _better(state: _World, media_type: str) -> None:
    state.best = {"en": [_ProviderSubtitle(Language("eng"), "better", UPGRADE_MATCHES[media_type],
                                           UPGRADE_NEW_SCORE[media_type])]}


@pytest.mark.parametrize("media_type", ["series", "movie", "sports"])
def test_upgrade_searches_the_providers_once_then_runs_the_final_steps(
        world: _World, monkeypatch: pytest.MonkeyPatch, media_type: str) -> None:  # noqa: F811
    _seed_media(world, ["en"])
    # Ignored by an upgrade: the attempt's trigger and missing days; never run: the global command.
    settings.general.use_postprocessing = True
    attempt = Attempt(id="a1", source="providers", triggers=frozenset({"import"}), missing_days=30,
                      transforms=(_step("command", "attempt-command", command="attempt {{subtitles}}"),))
    _use(monkeypatch, _workflow(_step("command", command="final {{subtitles}} {{score}}"), attempts=(attempt,)))
    history_id, old = _seed_upgradable(world, media_type, "en:hi", ".en.hi.srt", score=100)
    _better(world, media_type)

    _run_upgrade(media_type)

    [call] = world.best_calls
    assert call["languages"] == ["en"] and call["fallback_allowed"] is False
    new = world.subtitle_path(media_type, ".en.srt")
    assert new.exists() and not old.exists()
    out_of = MAX_SCORES["movie" if media_type == "movie" else "episode"]
    percent = round(UPGRADE_NEW_SCORE[media_type] * 100 / out_of, 2)
    assert world.kinds("command") == [("command", ["attempt", str(new)]),
                                      ("command", ["final", str(new), str(percent)])]
    rows = world.history(media_type)
    assert [(row.action, row.upgradedFromId) for row in rows] == [(1, None), (3, history_id)]
    assert rows[-1].description.startswith("English subtitles upgraded from")
    # The upgrade keeps the workflow and the attempt in its history row.
    assert _history_workflow(media_type)[-1] == (3, 3, '{"id": "a1", "source": "providers"}')
    assert len(world.kinds("webhook")) == 1


@pytest.mark.parametrize("media_type", ["series", "movie", "sports"])
def test_upgrade_without_a_providers_attempt_for_the_language_searches_nothing(
        world: _World, monkeypatch: pytest.MonkeyPatch, media_type: str) -> None:  # noqa: F811
    _seed_media(world, ["en"])
    translate = Transform(id="t", type="translate", max_score=ScoreCondition(), from_language="fr")
    _use(monkeypatch, _workflow(attempts=(Attempt(id="fr-only", source="providers", languages=("fr",)),
                                          Attempt(id="translated", source="providers", transforms=(translate,)))))
    _, old = _seed_upgradable(world, media_type, "en", ".en.srt", score=100)
    _better(world, media_type)

    upgradable = {"series": upgrade.get_upgradable_episode_subtitles, "movie": upgrade.get_upgradable_movies_subtitles,
                  "sports": upgrade.get_upgradable_sports_subtitles}[media_type]()
    _run_upgrade(media_type)

    # Not upgradable: the history API shows no upgrade the job would never try.
    assert upgradable == {}
    assert world.best_calls == []
    assert old.exists()
    assert [row.action for row in world.history(media_type)] == [1]


@pytest.mark.parametrize("media_type", ["series", "movie", "sports"])
def test_upgrade_with_a_failed_required_final_step_puts_the_old_subtitle_back(
        world: _World, monkeypatch: pytest.MonkeyPatch, media_type: str) -> None:  # noqa: F811
    _seed_media(world, ["en"])
    monkeypatch.setattr("subtitles.workflows.steps.command.postprocessing", lambda args, path: False)
    _use(monkeypatch, _workflow(_step("command", required=True, command="check {{subtitles}}"),
                                attempts=(Attempt(id="a1", source="providers"),)))
    _, old = _seed_upgradable(world, media_type, "en:hi", ".en.hi.srt", score=100)
    _better(world, media_type)

    _run_upgrade(media_type)

    assert len(world.best_calls) == 1
    assert old.read_text() == "1\n00:00:01,000 --> 00:00:02,000\nOld\n"
    assert not world.subtitle_path(media_type, ".en.srt").exists()
    assert [row.action for row in world.history(media_type)] == [1]
    assert world.kinds("webhook") == []


# --- manual pick -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("media_type", ["series", "movie"])
def test_manual_pick_runs_the_final_steps_of_the_media_workflow(
        world: _World, monkeypatch: pytest.MonkeyPatch, media_type: str) -> None:  # noqa: F811
    _seed_media(world, ["en"])
    # The workflow's own mods are applied while saving; its command runs although the setting is off.
    settings.general.subzero_mods = ""
    workflow = _workflow(_step("mods", mods=("remove_tags",)), _step("command", command="picked {{subtitles}}"),
                         _step("sync", threshold=1))
    resolved = _use(monkeypatch, workflow)

    _manual_pick(world, media_type)

    saved = world.subtitle_path(media_type, ".en.srt")
    assert "<i>" not in saved.read_text() and "Hello there" in saved.read_text()
    assert world.kinds("command") == [("command", ["picked", str(saved)])]
    # The sync threshold of the workflow skips it.
    assert world.jobs == []
    assert (media_type, MEDIA_IDS[media_type]) in resolved
    [row] = world.history(media_type)
    assert row.action == 2
    # The workflow is stored; a manual pick has no attempt.
    assert _history_workflow(media_type) == [(2, workflow.id, None)]
    assert len(world.kinds("webhook")) == 1


@pytest.mark.parametrize("media_type", ["series", "movie"])
def test_manual_pick_keeps_the_file_when_a_required_step_fails(
        world: _World, monkeypatch: pytest.MonkeyPatch, media_type: str) -> None:  # noqa: F811
    _seed_media(world, ["en"])
    monkeypatch.setattr("subtitles.workflows.steps.command.postprocessing", lambda args, path: False)
    _use(monkeypatch, _workflow(_step("command", required=True, command="check {{subtitles}}")))

    _manual_pick(world, media_type)

    assert world.subtitle_path(media_type, ".en.srt").exists()
    assert [row.action for row in world.history(media_type)] == [2]
    assert len(world.kinds("webhook")) == 1


@pytest.mark.parametrize("media_type", ["series", "movie"])
def test_manual_pick_sync_of_a_custom_workflow_ignores_the_global_settings(
        world: _World, monkeypatch: pytest.MonkeyPatch, media_type: str) -> None:  # noqa: F811
    _seed_media(world, ["en"])
    _use(monkeypatch, _workflow(_step("sync")))

    _manual_pick(world, media_type)
    [job] = world.jobs
    assert (job["kwargs"]["enabled_by_workflow"], job["kwargs"]["apply_global_threshold"]) == (True, False)
    world.run_queued_jobs()

    assert world.kinds("sync") == [("sync", str(world.subtitle_path(media_type, ".en.srt")))]


# --- upload ----------------------------------------------------------------------------------------------------


def _upload_file(state: _World, media_type: str, hi: bool = False) -> None:
    response = upload.manual_upload_subtitle(
        path=str(state.video_path(media_type)), language="en", forced=False, hi=hi, media_type=media_type,
        subtitle=BytesIO(SUBTITLE_TEXT), filename="my upload.srt", audio_language="['English']", job_id=1,
        **UPLOAD_IDS[media_type])
    assert response == ("", 204)


@pytest.mark.parametrize("media_type", ["series", "movie", "sports"])
def test_upload_runs_the_final_steps_of_the_media_workflow_with_a_score_of_100(
        world: _World, monkeypatch: pytest.MonkeyPatch, media_type: str) -> None:  # noqa: F811
    _seed_media(world, ["en"])
    settings.general.subzero_mods = ""
    resolved = _use(monkeypatch, _workflow(
        _step("mods", mods=("remove_tags",)),
        # 100 is not below 100: skipped.
        _step("command", "below", command="below {{subtitles}}", threshold=100, operator="lt"),
        _step("command", "always", required=True, command="always {{subtitles}} {{score}} {{provider}}"),
        # 100 is above 99: skipped.
        _step("sync", threshold=99)))

    _upload_file(world, media_type)

    saved = world.subtitle_path(media_type, ".en.srt")
    assert resolved == [(media_type, MEDIA_IDS[media_type])]
    assert "<i>" not in saved.read_text()
    assert world.kinds("command") == [("command", ["always", str(saved), "100", "manual"])]
    assert world.jobs == []
    assert [row.action for row in world.history(media_type)] == [4]
    assert _history_workflow(media_type) == [(4, 3, None)]
    assert len(_published(world, media_type)) == 1
    assert world.kinds("webhook") == [("webhook", str(saved))]


@pytest.mark.parametrize("media_type", ["series", "movie", "sports"])
def test_upload_sync_of_a_custom_workflow_keeps_the_modifier_and_ignores_the_global_settings(
        world: _World, monkeypatch: pytest.MonkeyPatch, media_type: str) -> None:  # noqa: F811
    _seed_media(world, ["en"])
    _use(monkeypatch, _workflow(_step("sync", threshold=100)))

    _upload_file(world, media_type, hi=True)

    [job] = world.jobs
    kwargs = job["kwargs"]
    assert (kwargs["srt_lang"], kwargs["hi"], kwargs["percent_score"]) == ("en:hi", True, 100)
    assert (kwargs["enabled_by_workflow"], kwargs["apply_global_threshold"]) == (True, False)
    assert _published(world, media_type) == []

    world.run_queued_jobs()

    assert world.kinds("sync") == [("sync", str(world.subtitle_path(media_type, ".en.hi.srt")))]
    assert len(_published(world, media_type)) == 1


@pytest.mark.parametrize("media_type", ["series", "movie", "sports"])
def test_upload_with_the_default_workflow_keeps_the_global_mods(
        world: _World, monkeypatch: pytest.MonkeyPatch, media_type: str) -> None:  # noqa: F811
    _seed_media(world, ["en"])
    settings.general.subzero_mods = "remove_tags"
    _use(monkeypatch, None)

    _upload_file(world, media_type)

    assert "<i>" not in world.subtitle_path(media_type, ".en.srt").read_text()
    assert world.jobs == [] and world.kinds("command") == []
