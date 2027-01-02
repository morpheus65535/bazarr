# coding=utf-8
"""The default workflow built from the settings."""

import pytest

from app.config import settings
from subtitles.workflows.default import build_default_workflow
from subtitles.workflows.model import DEFAULT_WORKFLOW_ID, ScoreCondition

AUTOMATIC_ORIGINS = ["scheduled", "import_webhook", "import_sync", "manual_series", "manual_item"]
MEDIA_TYPES = ["series", "movie", "sports"]


@pytest.fixture
def configure(monkeypatch):
    """Pin every setting the default workflow reads, everything disabled. Call the result to change some."""
    def apply(**values):
        for key, value in values.items():
            section, name = key.split("__")
            monkeypatch.setattr(getattr(settings, section), name, value)

    apply(embeddedsubtitles__prefer_embedded=False,
          translator__translate_fallback_enabled=False,
          general__subzero_mods="",
          general__use_postprocessing=False,
          general__postprocessing_cmd="echo {{subtitles}}",
          general__use_postprocessing_threshold=False,
          general__postprocessing_threshold=90,
          general__use_postprocessing_threshold_movie=False,
          general__postprocessing_threshold_movie=70,
          subsync__use_subsync=False,
          subsync__use_subsync_threshold=False,
          subsync__subsync_threshold=96,
          subsync__use_subsync_movie_threshold=False,
          subsync__subsync_movie_threshold=86)
    return apply


@pytest.fixture
def everything(configure):
    """Enable every optional step and threshold."""
    configure(embeddedsubtitles__prefer_embedded=True,
              translator__translate_fallback_enabled=True,
              general__subzero_mods="remove_HI,common",
              general__use_postprocessing=True,
              general__use_postprocessing_threshold=True,
              general__use_postprocessing_threshold_movie=True,
              subsync__use_subsync=True,
              subsync__use_subsync_threshold=True,
              subsync__use_subsync_movie_threshold=True)
    return configure


def _ids(steps):
    return [step.id for step in steps]


def test_minimal_settings_give_a_single_provider_attempt(configure):
    workflow = build_default_workflow("scheduled", "series", False)

    assert workflow.id == DEFAULT_WORKFLOW_ID
    assert workflow.is_default
    assert workflow.tag is None
    assert workflow.final_steps == ()
    [attempt] = workflow.attempts
    assert (attempt.id, attempt.source, attempt.transforms) == ("providers", "providers", ())
    assert attempt.include_local_sources
    assert not attempt.whisper_last_resort


@pytest.mark.parametrize("media_type", MEDIA_TYPES)
@pytest.mark.parametrize("origin", AUTOMATIC_ORIGINS)
def test_automatic_origins_follow_the_full_flow(everything, origin, media_type):
    workflow = build_default_workflow(origin, media_type, True)

    assert [(a.id, a.source, [t.type for t in a.transforms]) for a in workflow.attempts] == [
        ("embedded", "embedded", []),
        ("providers", "providers", []),
        ("providers-translate", "providers", ["translate"]),
        ("embedded-translate", "embedded", ["translate"]),
    ]
    assert [a.whisper_last_resort for a in workflow.attempts] == [True, True, True, False]
    assert [a.include_local_sources for a in workflow.attempts] == [False, True, True, False]
    assert [a.only_if_no_source_from for a in workflow.attempts] == [None, None, None, "providers-translate"]
    for attempt in workflow.attempts:
        assert attempt.triggers == {"scheduled", "import", "manual"}
        assert attempt.languages is None
        assert attempt.missing_days == 0
    for transform in (a.translate_transform for a in workflow.attempts[2:]):
        assert transform.from_language is None
        assert transform.max_score == ScoreCondition()
    # A downloaded source is kept; an extracted embedded track is removed once translated.
    assert [a.translate_transform.keep_source for a in workflow.attempts[2:]] == [True, False]
    assert _ids(workflow.final_steps) == ["mods", "sync", "command"]


def test_fallback_not_allowed_disables_whisper_everywhere(everything):
    workflow = build_default_workflow("import_webhook", "movie", False)

    assert not any(attempt.whisper_last_resort for attempt in workflow.attempts)


def test_upgrade_never_translates(everything):
    workflow = build_default_workflow("upgrade", "series", False)

    assert _ids(workflow.attempts) == ["embedded", "providers"]
    assert _ids(workflow.final_steps) == ["mods", "sync", "command"]


def test_manual_pick_has_only_final_steps(everything):
    workflow = build_default_workflow("manual_pick", "series", False)

    assert workflow.attempts == ()
    assert workflow.final_steps == build_default_workflow("scheduled", "series", False).final_steps


def test_upload_runs_the_command_first_and_without_condition(everything):
    workflow = build_default_workflow("upload", "movie", False)

    assert workflow.attempts == ()
    assert _ids(workflow.final_steps) == ["mods", "command", "sync"]
    command, sync = workflow.final_steps[1:]
    assert (command.max_score.episode, command.max_score.movie) == (None, None)
    assert sync.max_score == ScoreCondition(episode=96, movie=86, operator="lte")


def test_final_steps_carry_thresholds_operators_and_command(everything):
    mods, sync, command = build_default_workflow("scheduled", "series", False).final_steps

    assert mods.mods is None
    assert mods.max_score == ScoreCondition()
    assert sync.max_score == ScoreCondition(episode=96, movie=86, operator="lte")
    assert command.max_score == ScoreCondition(episode=90, movie=70, operator="lt")
    assert command.command == "echo {{subtitles}}"
    assert not any(step.required for step in (mods, sync, command))


def test_disabled_thresholds_give_no_condition(everything):
    everything(general__use_postprocessing_threshold=False, subsync__use_subsync_movie_threshold=False)

    _, sync, command = build_default_workflow("scheduled", "series", False).final_steps

    assert (sync.max_score.episode, sync.max_score.movie) == (96, None)
    assert (command.max_score.episode, command.max_score.movie) == (None, 70)


@pytest.mark.parametrize("value", [None, "", "abc"])
def test_invalid_sync_threshold_counts_as_100(everything, value):
    everything(subsync__subsync_threshold=value)

    sync = build_default_workflow("scheduled", "series", False).final_steps[1]

    assert sync.max_score.episode == 100


def test_invalid_command_threshold_raises(everything):
    everything(general__postprocessing_threshold="abc")

    with pytest.raises(ValueError):
        build_default_workflow("scheduled", "series", False)
