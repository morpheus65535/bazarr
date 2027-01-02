# coding=utf-8
"""Synchronization of custom workflows: queued job flags, cancel in a callback, and the sync slots of the queue."""

import json
from types import SimpleNamespace

import pytest

from app import jobs_queue as jobs_queue_module
from app.jobs_queue import JobCanceled, JobsQueue
from subtitles import sync as sync_module
from subtitles.workflows import engine
from subtitles.workflows.limits import sync_limiter
from subtitles.workflows.model import Attempt, ScoreCondition, Transform, Workflow


class _Syncer:
    """Synchronizer that always succeeds."""

    calls: list = []
    sync_result = {"sync_was_successful": True}

    def sync(self, **kwargs):
        self.calls.append(kwargs)


@pytest.fixture
def syncing(monkeypatch):
    monkeypatch.setattr(sync_module, "_create_subsyncer", _Syncer)
    monkeypatch.setattr(sync_module.jobs_queue, "update_job_name", lambda **kwargs: None)
    monkeypatch.setattr(sync_module.jobs_queue, "update_job_progress", lambda **kwargs: None)
    monkeypatch.setattr(sync_module.settings.subsync, "use_subsync", False)
    monkeypatch.setattr(sync_module.settings.subsync, "use_subsync_movie_threshold", True)
    monkeypatch.setattr(sync_module.settings.subsync, "subsync_movie_threshold", 50)
    _Syncer.calls = []


def _sync(**kwargs):
    arguments = dict(video_path="/media/movie.mkv", srt_path="/media/movie.en.srt", srt_lang="en", forced=False,
                     hi=False, percent_score=90, radarr_id=1, job_id=3)
    arguments.update(kwargs)
    return sync_module.sync_subtitles(**arguments)


def test_queued_sync_of_a_custom_workflow_ignores_the_global_settings(syncing):
    calls = []

    assert _sync(apply_global_threshold=False, enabled_by_workflow=True, callback=lambda: calls.append(1)) is True
    assert len(_Syncer.calls) == 1
    assert calls == [1]


def test_queued_sync_of_the_default_workflow_follows_the_global_settings(syncing):
    calls = []

    assert _sync(callback=lambda: calls.append(1)) is False
    assert _Syncer.calls == []
    assert calls == [1]


def test_queued_job_keeps_the_workflow_flags(syncing, monkeypatch):
    queued = []

    def add_job(job_name, is_progress, is_cancellable):
        import inspect
        frame = inspect.currentframe().f_back
        queued.append({name: frame.f_locals[name] for name in ("apply_global_threshold", "enabled_by_workflow")})

    monkeypatch.setattr(sync_module.jobs_queue, "add_job_from_function", add_job)

    assert _sync(job_id=None, apply_global_threshold=False, enabled_by_workflow=True) is False
    assert queued == [{"apply_global_threshold": False, "enabled_by_workflow": True}]


def test_a_cancel_raised_by_the_callback_ends_the_job_as_canceled(syncing, monkeypatch):
    monkeypatch.setattr(sync_module.settings.subsync, "use_subsync", True)

    def callback():
        raise JobCanceled()

    with pytest.raises(JobCanceled):
        _sync(percent_score=10, callback=callback)


def test_other_callback_errors_are_logged(syncing, monkeypatch):
    monkeypatch.setattr(sync_module.settings.subsync, "use_subsync", True)

    def callback():
        raise RuntimeError("boom")

    assert _sync(percent_score=10, callback=callback) is True


@pytest.fixture
def queue(monkeypatch):
    monkeypatch.setattr(jobs_queue_module, "event_stream", lambda **kwargs: None)
    monkeypatch.setattr(jobs_queue_module.settings.general, "concurrent_jobs", 3)
    monkeypatch.setattr(jobs_queue_module.settings.subsync, "concurrent_syncs", 1)
    return JobsQueue()


def test_queue_waits_for_a_sync_slot_held_by_an_inline_sync(queue):
    queue.feed_jobs_pending_queue(job_name="Syncing a.srt", module="bazarr.subtitles.sync", func="sync_subtitles",
                                  kwargs={"srt_path": "a.srt"}, is_progress=True)

    with sync_limiter.acquire(None):
        assert queue._reserve_next_runnable_job() is None
    assert queue._reserve_next_runnable_job().func == "sync_subtitles"


def test_sync_job_running_its_own_callback_sync_is_counted_once(queue):
    job_id = queue.feed_jobs_pending_queue(job_name="Syncing a.srt", module="bazarr.subtitles.sync",
                                           func="sync_subtitles", kwargs={"srt_path": "a.srt"}, is_progress=True)
    queue._reserve_next_runnable_job()

    assert queue._running_syncs() == 1
    # The limiter counts the job's own inline sync; the running job is then not counted again.
    sync_limiter._jobs[job_id] += 1
    sync_limiter._held += 1
    try:
        assert queue._running_syncs() == 1
    finally:
        sync_limiter._held -= 1
        sync_limiter._forget(job_id)


def test_uses_media_workflow_only_for_searches():
    assert engine.uses_media_workflow("scheduled") and engine.uses_media_workflow("import_sync")
    assert engine.uses_media_workflow("upgrade")
    assert not any(engine.uses_media_workflow(origin) for origin in ("manual_pick", "upload"))


def test_workflow_for_resolves_the_media_workflow(mocker):
    custom = Workflow(id=3, name="Custom")
    resolve = mocker.patch("subtitles.workflows.engine.resolve_workflow", return_value=custom)

    assert engine.workflow_for("manual_item", "movie", 42, False) is custom
    assert engine.uses_custom_workflow("movie", 42) is True
    assert engine.workflow_for("upgrade", "movie", 42, False) is custom
    assert engine.workflow_for("manual_pick", "movie", 42, False).is_default
    assert engine.workflow_for("scheduled", "movie", None, False).is_default
    assert [call.args[:2] for call in resolve.call_args_list] == [("movie", 42)] * 3


def test_workflow_for_falls_back_to_the_default_on_error(mocker):
    mocker.patch("subtitles.workflows.engine.resolve_workflow", side_effect=RuntimeError("database down"))

    assert engine.workflow_for("scheduled", "series", 1, False).is_default


def test_custom_embedded_attempt_can_run_without_providers(mocker, monkeypatch):
    monkeypatch.setattr(engine.settings.general, "use_embedded_subs", False)
    monkeypatch.setattr(engine.settings.translator, "translate_fallback_enabled", False)
    workflows = mocker.patch("subtitles.workflows.engine.list_workflows", return_value=[])

    assert engine.can_run_without_providers("scheduled", "movie") is False
    workflows.return_value = [Workflow(id=3, name="Custom", attempts=(Attempt(id="e", source="embedded"),))]
    assert engine.can_run_without_providers("scheduled", "movie") is True
    # An upgrade of a custom workflow only searches the providers.
    assert engine.can_run_without_providers("upgrade", "movie") is False


def test_missing_since_is_read_by_language_item(mocker):
    rows = [SimpleNamespace(language="fr", missingSince=10.0), SimpleNamespace(language="en:hi", missingSince=None)]
    database = mocker.patch("subtitles.workflows.engine.database")
    database.execute.return_value.all.return_value = rows

    assert engine._missing_since("movie", 42) == {("fr", "False", "False"): 10.0, ("en", "True", "False"): None}
    assert engine._missing_since("movie", None) == {}


def test_attempt_snapshot_is_stored_as_json():
    attempt = Attempt(id="a1", source="providers",
                      transforms=(Transform(id="t", type="translate", max_score=ScoreCondition()),))
    assert json.loads(attempt.snapshot()) == {"id": "a1", "source": "providers"}


@pytest.mark.parametrize("custom, expected", [(True, [["fr"]]), (False, [["fr", "de"]])])
def test_wanted_search_records_only_the_searched_languages_of_a_custom_workflow(monkeypatch, custom, expected):
    import subtitles.wanted.series as wanted
    episode = SimpleNamespace(audio_language=None, sonarrEpisodeId=5, path="/tv/e.mkv", sceneName=None, title="T",
                              profileId=1, sonarrSeriesId=2)
    monkeypatch.setattr(wanted, "get_audio_profile_languages", lambda value: [])
    monkeypatch.setattr(wanted, "resolve_audio_language", lambda value: None)
    monkeypatch.setattr(wanted, "get_due_missing_languages_map", lambda *args, **kwargs: {5: ["fr", "de"]})
    monkeypatch.setattr(wanted.path_mappings, "path_replace", lambda path: path)
    monkeypatch.setattr(wanted, "uses_custom_workflow", lambda media_type, media_id: custom)

    def generate(*args, attempted_languages=None, **kwargs):
        if attempted_languages is not None:
            attempted_languages.add(("fr", "False", "False"))
        return iter(())

    monkeypatch.setattr(wanted, "generate_subtitles", generate)
    recorded = []
    monkeypatch.setattr(wanted, "record_failed_subtitle_attempts",
                        lambda media_type, media_id, languages: recorded.append(languages))

    wanted._wanted_episode(episode, ["prov"], due_languages=["fr", "de"])

    assert recorded == expected
