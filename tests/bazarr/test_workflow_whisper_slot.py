# coding=utf-8
"""The Whisper provider generates one subtitle at a time, and a job waiting for it can be canceled."""

from collections.abc import Iterator
from threading import Event, Thread
from types import SimpleNamespace
from typing import Any

import pytest
from subliminal_patch.core import SZProviderPool
from subliminal_patch.providers.whisperai import WhisperAIProvider

from app.jobs_queue import JobCanceled, jobs_queue, running_job_id
from subtitles import pool
from subtitles.workflows.limits import whisper_limiter
from subtitles.workflows.whisper_slot import WhisperCanceled, whisper_slot


def _provider() -> WhisperAIProvider:
    """Build a Whisper provider limited like the one of the application.

    :return: the provider.
    """
    return WhisperAIProvider(endpoint="http://localhost:9000", response=1, timeout=1, ffmpeg_path="ffmpeg",
                             pass_video_name=False, loglevel="INFO", download_guard=whisper_slot)


def _pool(provider: WhisperAIProvider, throttled: list) -> SZProviderPool:
    """Build a provider pool holding an initialized Whisper provider.

    :param provider: the provider.
    :param throttled: receives the errors reported to the throttling.
    :return: the pool.
    """
    providers = SZProviderPool(providers=["whisperai"],
                               throttle_callback=lambda name, error, **kwargs: throttled.append(error))
    providers.initialized_providers["whisperai"] = provider
    return providers


def _subtitle() -> SimpleNamespace:
    """Build the parts of a Whisper subtitle the pool reads before the provider does.

    :return: the subtitle.
    """
    return SimpleNamespace(provider_name="whisperai", task="transcribe", language="eng")


@pytest.fixture
def running_job(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """Make the current thread run a cancellable job.

    :param monkeypatch: pytest monkeypatch.
    :return: the job.
    """
    job = SimpleNamespace(job_id=4242, is_sync=False, cancel_event=Event())
    monkeypatch.setattr(jobs_queue, "get_job", lambda job_id: job if job_id == job.job_id else None)
    token = running_job_id.set(job.job_id)
    yield job
    running_job_id.reset(token)


def test_one_generation_at_a_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """A second download starts only once the first one is done."""
    release, entered = Event(), []

    def generate(self: Any, subtitle: Any) -> None:
        entered.append(subtitle)
        assert release.wait(5)

    monkeypatch.setattr(WhisperAIProvider, "_generate", generate)
    threads = [Thread(target=_provider().download_subtitle, args=(_subtitle(),), daemon=True) for _ in range(2)]
    for thread in threads:
        thread.start()
    threads[1].join(0.2)
    assert len(entered) == 1
    release.set()
    for thread in threads:
        thread.join(5)
    assert len(entered) == 2
    assert whisper_limiter.held() == 0


def test_cancel_while_waiting_goes_through_the_pool(monkeypatch: pytest.MonkeyPatch,
                                                    running_job: SimpleNamespace) -> None:
    """The cancellation reaches the caller: no retry, throttling or discarded provider."""
    monkeypatch.setattr(WhisperAIProvider, "_generate", lambda self, subtitle: pytest.fail("must not generate"))
    throttled: list = []
    providers = _pool(_provider(), throttled)
    holding, release = Event(), Event()

    def hold() -> None:
        with whisper_limiter.acquire():
            holding.set()
            release.wait(5)

    holder = Thread(target=hold, daemon=True)
    holder.start()
    assert holding.wait(5)
    running_job.cancel_event.set()
    try:
        with pytest.raises(JobCanceled) as error:
            providers.download_subtitle(_subtitle())
    finally:
        release.set()
        holder.join(5)
    assert isinstance(error.value, WhisperCanceled)
    assert not throttled
    assert not providers.discarded_providers


def test_the_pool_gives_the_limit_to_the_whisper_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the Whisper configuration receives the guard."""
    monkeypatch.setattr(pool, "get_providers_auth", lambda: {"whisperai": {}, "subdl": {}})
    assert pool._provider_configs() == {"whisperai": {"download_guard": whisper_slot}, "subdl": {}}


def test_a_job_knows_its_id_while_it_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """The runner publishes the job id to the job function's thread, and clears it afterwards."""
    seen = []
    module = SimpleNamespace(job=lambda job_id: seen.append(running_job_id.get()))
    monkeypatch.setattr("app.jobs_queue.importlib.import_module", lambda name: module)
    monkeypatch.setattr("app.jobs_queue.event_stream", lambda **kwargs: None)
    job_id = jobs_queue.feed_jobs_pending_queue("whisper slot test", "whisper_slot_test", "job")
    job = next(job for job in jobs_queue.jobs_pending_queue if job.job_id == job_id)

    assert jobs_queue._run_job(job_instance=job)
    assert seen == [job_id]
    assert running_job_id.get() is None
    jobs_queue.jobs_completed_queue.remove(job)
