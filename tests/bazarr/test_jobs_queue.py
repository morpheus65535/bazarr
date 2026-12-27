import threading
import time

import pytest

from app import jobs_queue as jobs_queue_module
from app.jobs_queue import JobsQueue


@pytest.fixture
def queue(monkeypatch):
    monkeypatch.setattr(jobs_queue_module, "event_stream", lambda **kwargs: None)
    monkeypatch.setattr(jobs_queue_module.settings.general, "concurrent_jobs", 3)
    monkeypatch.setattr(jobs_queue_module.settings.subsync, "concurrent_syncs", 1)
    return JobsQueue()


def _add_sync(queue, srt_path):
    return queue.feed_jobs_pending_queue(job_name=f"Syncing {srt_path}", module="bazarr.subtitles.sync",
                                         func="sync_subtitles", kwargs={"srt_path": srt_path}, is_progress=True)


def _add_other(queue, name):
    return queue.feed_jobs_pending_queue(job_name=name, module="sonarr.sync.series", func="update_series",
                                         kwargs={"name": name})


def test_job_is_sync(queue):
    _add_sync(queue, "a.srt")
    _add_other(queue, "series")
    sync_job, other_job = queue.jobs_pending_queue
    assert sync_job.is_sync is True
    assert other_job.is_sync is False


def test_reserve_respects_concurrent_syncs(queue):
    first_sync = _add_sync(queue, "a.srt")
    second_sync = _add_sync(queue, "b.srt")
    other = _add_other(queue, "series")

    reserved = [queue._reserve_next_runnable_job() for _ in range(3)]

    # the second sync is skipped because of concurrent_syncs=1, the job behind it can still start
    assert [job.job_id if job else None for job in reserved] == [first_sync, other, None]
    assert [job.job_id for job in queue.jobs_pending_queue] == [second_sync]
    assert all(job.status == "running" for job in queue.jobs_running_queue)


def test_reserve_starts_next_sync_when_slot_frees(queue, monkeypatch):
    monkeypatch.setattr(jobs_queue_module.settings.subsync, "concurrent_syncs", 2)
    first_sync = _add_sync(queue, "a.srt")
    second_sync = _add_sync(queue, "b.srt")
    third_sync = _add_sync(queue, "c.srt")

    assert queue._reserve_next_runnable_job().job_id == first_sync
    assert queue._reserve_next_runnable_job().job_id == second_sync
    assert queue._reserve_next_runnable_job() is None

    queue.jobs_running_queue.popleft()
    assert queue._reserve_next_runnable_job().job_id == third_sync


def test_reserve_respects_concurrent_jobs(queue, monkeypatch):
    monkeypatch.setattr(jobs_queue_module.settings.general, "concurrent_jobs", 1)
    first = _add_other(queue, "one")
    _add_other(queue, "two")

    assert queue._reserve_next_runnable_job().job_id == first
    assert queue._reserve_next_runnable_job() is None
    assert len(queue.jobs_running_queue) == 1


def test_run_reserved_job_does_not_duplicate_running_entry(queue, monkeypatch):
    calls = []
    monkeypatch.setattr(jobs_queue_module.importlib, "import_module",
                        lambda name: type("M", (), {"update_series": staticmethod(
                            lambda **kwargs: calls.append(len(queue.jobs_running_queue)))}))
    job_id = _add_other(queue, "series")
    job = queue._reserve_next_runnable_job()

    assert queue._run_job(job_instance=job, reserved=True) is True
    # the job was in the running queue exactly once while running, then moved to completed
    assert calls == [1]
    assert len(queue.jobs_running_queue) == 0
    assert queue.jobs_completed_queue[-1].job_id == job_id


def test_run_job_moves_job_to_failed_queue_when_job_failed_is_raised(queue, monkeypatch):
    def fail(**kwargs):
        raise jobs_queue_module.JobFailed("download failed")

    monkeypatch.setattr(jobs_queue_module.importlib, "import_module",
                        lambda name: type("M", (), {"update_series": staticmethod(fail)}))
    job_id = _add_other(queue, "series")
    job = queue._reserve_next_runnable_job()

    assert queue._run_job(job_instance=job, reserved=True) is False
    assert len(queue.jobs_running_queue) == 0
    assert queue.jobs_failed_queue[-1].job_id == job_id
    assert queue.jobs_failed_queue[-1].status == "failed"


def _cancel(queue, job_id):
    job = next(job for job in queue.jobs_pending_queue if job.job_id == job_id)
    queue.jobs_pending_queue.remove(job)
    job.kwargs["job_id"] = job.job_id
    job.status = "canceled"
    queue.jobs_canceled_queue.append(job)
    return job


def _run_threads_inline(monkeypatch):
    class InlineThread:
        def __init__(self, target, daemon=None):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(jobs_queue_module, "Thread", InlineThread)


def _add_sync_with_callback(queue, srt_path, calls):
    return queue.feed_jobs_pending_queue(job_name=f"Syncing {srt_path}", module="bazarr.subtitles.sync",
                                         func="sync_subtitles",
                                         kwargs={"srt_path": srt_path, "callback": lambda: calls.append(srt_path)},
                                         is_progress=True)


def test_removing_pending_job_runs_its_callback(queue, monkeypatch):
    _run_threads_inline(monkeypatch)
    calls = []
    job_id = _add_sync_with_callback(queue, "a.srt", calls)
    _add_sync_with_callback(queue, "b.srt", calls)

    assert queue.remove_job_from_pending_queue(job_id) is True
    assert calls == ["a.srt"]
    assert len(queue.jobs_pending_queue) == 1


def test_emptying_pending_queue_runs_callbacks(queue, monkeypatch):
    _run_threads_inline(monkeypatch)
    calls = []
    _add_sync_with_callback(queue, "a.srt", calls)
    _add_other(queue, "series")

    def failing_callback():
        raise RuntimeError("boom")

    queue.feed_jobs_pending_queue(job_name="failing", module="bazarr.subtitles.sync", func="sync_subtitles",
                                  kwargs={"srt_path": "c.srt", "callback": failing_callback})
    _add_sync_with_callback(queue, "b.srt", calls)

    assert queue.empty_jobs_queue("pending") is True
    # a failing callback doesn't prevent the next ones from running
    assert calls == ["a.srt", "b.srt"]
    assert list(queue.jobs_pending_queue) == []


def test_emptying_other_queues_does_not_run_callbacks(queue, monkeypatch):
    _run_threads_inline(monkeypatch)
    calls = []
    job_id = _add_sync_with_callback(queue, "a.srt", calls)
    _cancel(queue, job_id)

    assert queue.empty_jobs_queue("canceled") is True
    assert calls == []


def _wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def _blocking_job_module(release, started):
    def update_series(**kwargs):
        started.set()
        assert release.wait(5), "test did not release the job"

    return type("M", (), {"update_series": staticmethod(update_series)})


def test_force_start_returns_before_job_finishes(queue, monkeypatch):
    release, started = threading.Event(), threading.Event()
    monkeypatch.setattr(jobs_queue_module.importlib, "import_module",
                        lambda name: _blocking_job_module(release, started))
    job_id = _add_other(queue, "series")

    assert queue.force_start_pending_job(job_id=job_id) is True
    # the caller got control back while the job is still blocked on its own thread
    assert started.wait(5)
    assert [job.job_id for job in queue.jobs_running_queue] == [job_id]
    assert len(queue.jobs_pending_queue) == 0

    release.set()
    assert _wait_until(lambda: any(job.job_id == job_id for job in queue.jobs_completed_queue))
    assert len(queue.jobs_running_queue) == 0


def test_force_start_ignores_concurrent_jobs_limit(queue, monkeypatch):
    monkeypatch.setattr(jobs_queue_module.settings.general, "concurrent_jobs", 1)
    release, started = threading.Event(), threading.Event()
    monkeypatch.setattr(jobs_queue_module.importlib, "import_module",
                        lambda name: _blocking_job_module(release, started))
    running_id = _add_other(queue, "running series")
    forced_id = _add_other(queue, "forced series")
    queue._reserve_next_runnable_job()
    assert [job.job_id for job in queue.jobs_running_queue] == [running_id]

    assert queue.force_start_pending_job(job_id=forced_id) is True
    # both jobs are running at once, even though concurrent_jobs is 1
    assert _wait_until(lambda: len(queue.jobs_running_queue) == 2)

    release.set()
    assert _wait_until(lambda: any(job.job_id == forced_id for job in queue.jobs_completed_queue))
    # the reserved job was never handed to a thread, so it stays in the running queue
    assert [job.job_id for job in queue.jobs_running_queue] == [running_id]


def test_force_start_returns_false_for_unknown_or_non_pending_job(queue, monkeypatch):
    job_id = _add_other(queue, "series")
    job = queue._reserve_next_runnable_job()

    assert queue.force_start_pending_job(job_id=job.job_id) is False
    assert queue.force_start_pending_job(job_id=job_id + 100) is False


def test_list_jobs_filters_by_status(queue):
    pending_id = _add_other(queue, "pending series")
    running_id = _add_other(queue, "running series")
    queue._reserve_next_runnable_job()  # moves the first job to running

    assert [job["job_id"] for job in queue.list_jobs_from_queue(status="running")] == [running_id - 1]
    assert [job["job_id"] for job in queue.list_jobs_from_queue(status="pending")] == [running_id]
    # the unfiltered listing shows pending jobs before running ones
    assert [job["job_id"] for job in queue.list_jobs_from_queue()] == [running_id, pending_id]
    assert queue.list_jobs_from_queue(status="unknown") == []


def test_move_with_invalid_destination_keeps_job_in_pending_queue(queue):
    first_id = _add_other(queue, "first")
    second_id = _add_other(queue, "second")

    assert queue.move_job_in_pending_queue(job_id=second_id, move_destination="middle") is False
    assert [job.job_id for job in queue.jobs_pending_queue] == [first_id, second_id]


def test_move_job_to_top_and_bottom(queue):
    first_id = _add_other(queue, "first")
    second_id = _add_other(queue, "second")

    assert queue.move_job_in_pending_queue(job_id=second_id, move_destination="top") is True
    assert [job.job_id for job in queue.jobs_pending_queue] == [second_id, first_id]
    assert queue.move_job_in_pending_queue(job_id=second_id, move_destination="bottom") is True
    assert [job.job_id for job in queue.jobs_pending_queue] == [first_id, second_id]


def test_listing_and_reordering_pending_queue_while_jobs_are_added(queue):
    # Readers iterate and reorder the pending queue while a writer appends to it. Iterating the live deque
    # in that situation raises "deque mutated during iteration".
    for index in range(1500):
        _add_other(queue, f"initial {index}")
    errors = []
    writer_done = threading.Event()

    def writer():
        try:
            for index in range(1500):
                _add_other(queue, f"added {index}")
        except Exception as error:  # pragma: no cover - reported through the assertion below
            errors.append(error)
        finally:
            writer_done.set()

    def reader():
        try:
            while not writer_done.is_set():
                listed = queue.list_jobs_from_queue(status="pending")
                queue.move_job_in_pending_queue(job_id=listed[-1]["job_id"], move_destination="top")
                queue.remove_job_from_pending_queue(job_id=listed[0]["job_id"])
        except Exception as error:  # pragma: no cover - reported through the assertion below
            errors.append(error)

    threads = [threading.Thread(target=writer), threading.Thread(target=reader)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == []
