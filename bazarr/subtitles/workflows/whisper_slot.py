# coding=utf-8
"""The Whisper concurrency limit, as given to the Whisper provider."""

from collections.abc import Iterator
from contextlib import contextmanager

from subliminal_patch.core import OperationCanceled

from app.jobs_queue import JobCanceled, running_job_id
from subtitles.workflows.limits import whisper_limiter


class WhisperCanceled(JobCanceled, OperationCanceled):
    """A job canceled while waiting for Whisper: the provider pool lets it through and the job ends as canceled."""


@contextmanager
def whisper_slot() -> Iterator[None]:
    """Hold the Whisper slot for the duration of the ``with`` block, waiting for it if needed.

    Only a slot holder contacts Whisper, and it needs no other job to finish, so waiting jobs cannot deadlock it.

    :return: context manager holding the slot.
    :raises WhisperCanceled: if the running job is canceled before the slot is obtained.
    """
    try:
        with whisper_limiter.acquire(running_job_id.get()):
            yield
    except JobCanceled as e:
        raise WhisperCanceled() from e
