# coding=utf-8
"""Cancellable concurrency limits for the heavy workflow steps."""

from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from threading import Condition

from app.config import settings
from app.jobs_queue import jobs_queue


class CancellableLimiter:
    """Limit how many callers run a heavy step at once. Waiting stops when the job is canceled.

    A slot is not reentrant, and must never be held across a ``yield`` of a generator. A waiting caller keeps
    its job slot in the jobs queue.
    """

    def __init__(self, capacity: Callable[[], int], external_usage: Callable[[set[int]], int] | None = None,
                 poll_interval: float = 0.5) -> None:
        """Create a limiter.

        :param capacity: returns the current limit; read on each try so a settings change applies.
        :param external_usage: returns the number of slots used outside this limiter. It receives the ids of the
            jobs waiting for or holding a slot here, which it must not count.
        :param poll_interval: seconds between two cancellation checks while waiting.
        :return: None
        """
        self._capacity = capacity
        self._external_usage = external_usage
        self._poll_interval = poll_interval
        self._condition = Condition()
        self._held = 0
        self._jobs: Counter[int] = Counter()

    def held(self) -> int:
        """Return the number of slots currently held through this limiter.

        :return: the number of holders.
        """
        with self._condition:
            return self._held

    def usage(self, other_job_ids: Iterable[int]) -> int:
        """Return the slots held through this limiter plus the jobs of ``other_job_ids`` that do not use it.

        The jobs queue gives its running synchronization jobs, so a job whose inline synchronization holds a slot
        here is not counted twice.

        :param other_job_ids: ids of the jobs using the resource outside this limiter.
        :return: the number of slots in use.
        """
        with self._condition:
            return self._held + sum(1 for job_id in other_job_ids if job_id not in self._jobs)

    def _is_free(self) -> bool:
        """Tell whether a slot is available. The condition lock must be held.

        :return: ``True`` if a slot can be taken.
        """
        external = self._external_usage(set(self._jobs)) if self._external_usage else 0
        return self._held + external < max(1, self._capacity())

    @contextmanager
    def acquire(self, job_id: int | None = None) -> Iterator[None]:
        """Hold one slot for the duration of the ``with`` block, waiting for it if needed.

        :param job_id: id of the running job; ``None`` waits without a cancellation check.
        :return: context manager holding the slot.
        :raises JobCanceled: if cancellation of the job is requested before a slot is obtained.
        """
        with self._condition:
            if job_id is not None:
                self._jobs[job_id] += 1
            try:
                jobs_queue.raise_if_cancel_requested(job_id)
                while not self._is_free():
                    self._condition.wait(self._poll_interval)
                    jobs_queue.raise_if_cancel_requested(job_id)
            except BaseException:
                self._forget(job_id)
                raise
            self._held += 1
        try:
            yield
        finally:
            with self._condition:
                self._held -= 1
                self._forget(job_id)
                self._condition.notify_all()

    def _forget(self, job_id: int | None) -> None:
        """Drop one registration of a job. The condition lock must be held.

        :param job_id: id of the job, if any.
        :return: None
        """
        if job_id is None:
            return
        self._jobs[job_id] -= 1
        if self._jobs[job_id] <= 0:
            del self._jobs[job_id]


def _queued_syncs(excluded_job_ids: set[int]) -> int:
    """Count the running synchronization jobs of the jobs queue.

    :param excluded_job_ids: jobs using the sync limiter: their own synchronization job is past its sync
        (they run its callback), or their slot is already counted.
    :return: the number of other running synchronization jobs.
    """
    return sum(1 for job in list(jobs_queue.jobs_running_queue)
               if job.is_sync and job.job_id not in excluded_job_ids)


whisper_limiter = CancellableLimiter(capacity=lambda: 1)
translation_limiter = CancellableLimiter(capacity=lambda: settings.general.concurrent_jobs)
sync_limiter = CancellableLimiter(capacity=lambda: settings.subsync.concurrent_syncs,
                                  external_usage=_queued_syncs)
