from threading import Event, Thread
from types import SimpleNamespace

import pytest

from app.jobs_queue import JobCanceled
from subtitles.workflows import limits
from subtitles.workflows.limits import CancellableLimiter


def _running_job(job_id, is_sync=True):
    """A minimal entry of the jobs running queue."""
    return SimpleNamespace(job_id=job_id, is_sync=is_sync, cancel_event=Event())


def _start_waiter(limiter, job_id=None):
    """Acquire a slot in another thread; return the thread, its acquired event and the errors it raised."""
    acquired = Event()
    errors = []

    def run():
        try:
            with limiter.acquire(job_id):
                acquired.set()
        except JobCanceled as error:
            errors.append(error)

    thread = Thread(target=run, daemon=True)
    thread.start()
    return thread, acquired, errors


def test_waits_for_a_free_slot():
    limiter = CancellableLimiter(capacity=lambda: 1, poll_interval=0.01)
    with limiter.acquire():
        thread, acquired, _ = _start_waiter(limiter)
        assert not acquired.wait(0.1)
    assert acquired.wait(2)
    thread.join(2)
    assert limiter.held() == 0


def test_cancellation_while_waiting(monkeypatch):
    cancel = Event()

    def raise_if_cancel_requested(job_id):
        if job_id == 2 and cancel.is_set():
            raise JobCanceled()

    monkeypatch.setattr(limits.jobs_queue, "raise_if_cancel_requested", raise_if_cancel_requested)
    limiter = CancellableLimiter(capacity=lambda: 1, poll_interval=0.01)
    with limiter.acquire(1):
        thread, acquired, errors = _start_waiter(limiter, 2)
        assert not acquired.wait(0.05)
        cancel.set()
        thread.join(2)
        assert errors and not acquired.is_set()
        assert limiter.held() == 1
    assert limiter.held() == 0


def test_slot_released_after_an_error():
    limiter = CancellableLimiter(capacity=lambda: 1)
    with pytest.raises(RuntimeError):
        with limiter.acquire():
            raise RuntimeError("step failed")
    assert limiter.held() == 0


def test_configured_capacities(monkeypatch):
    monkeypatch.setattr(limits, "settings", SimpleNamespace(general=SimpleNamespace(concurrent_jobs=3),
                                                            subsync=SimpleNamespace(concurrent_syncs=2)))
    assert limits.whisper_limiter._capacity() == 1
    assert limits.translation_limiter._capacity() == 3
    assert limits.sync_limiter._capacity() == 2


def test_queued_sync_jobs_count_against_inline_syncs(monkeypatch):
    queued = [_running_job(1), _running_job(2, is_sync=False)]
    monkeypatch.setattr(limits.jobs_queue, "jobs_running_queue", queued)
    limiter = CancellableLimiter(capacity=lambda: 1, external_usage=limits._queued_syncs, poll_interval=0.01)

    thread, acquired, _ = _start_waiter(limiter, 2)
    assert not acquired.wait(0.1)
    queued.pop(0)
    assert acquired.wait(2)
    thread.join(2)


def test_sync_job_callback_does_not_wait_on_itself(monkeypatch):
    monkeypatch.setattr(limits.jobs_queue, "jobs_running_queue", [_running_job(1)])
    limiter = CancellableLimiter(capacity=lambda: 1, external_usage=limits._queued_syncs, poll_interval=0.01)

    thread, acquired, _ = _start_waiter(limiter, 1)
    assert acquired.wait(2)
    thread.join(2)
