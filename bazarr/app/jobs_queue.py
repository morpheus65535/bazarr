# coding=utf-8

import logging
import importlib
import inspect
import os
import time

from time import sleep
from datetime import datetime, timezone
from collections import deque
from contextvars import ContextVar
from typing import Union
from threading import Thread, Lock, RLock, Event

from app.event_handler import event_stream
from app.config import settings
from app.database import database

bazarr_dir = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))

# Id of the job run by the current thread, for code that no job_id argument reaches (subtitle providers).
running_job_id: ContextVar[int | None] = ContextVar("running_job_id", default=None)


class Job:
    """
    Represents a job with details necessary for its identification and execution.

    This class encapsulates information about a job, including its unique identifier,
    name, and the module or function it executes. It can also include optional
    arguments and keyword arguments for job execution. The status of the job is also
    tracked.

    :ivar job_id: Unique identifier of the job.
    :type job_id: int
    :ivar job_name: Descriptive name of the job.
    :type job_name: str
    :ivar module: Name of the module where the job function resides.
    :type module: str
    :ivar func: The name of the function to execute the job.
    :type func: str
    :ivar args: Positional arguments for the function, it defaults to None.
    :type args: list, optional
    :ivar kwargs: Keyword arguments for the function, it defaults to None.
    :type kwargs: dict, optional
    :ivar status: Current status of the job, initialized to 'pending'.
    :type status: str
    :ivar last_run_time: Last time the job was run, initialized to None.
    :type last_run_time: str
    :ivar is_progress: Indicates whether the job is a progress job, defaults to False.
    :type is_progress: bool
    :ivar is_signalr: Indicates whether the job as been initiated by a SignalR event, defaults to False.
    :type is_signalr: bool
    :ivar progress_value: Actual value of the job's progress, initialized to 0.
    :type progress_value: int
    :ivar progress_max: Maximum value of the job's progress, initialized to 0.
    :type progress_max: int
    :ivar progress_message: Message shown for this job's progress, initialized to an empty string.
    :type progress_message: str
    :ivar job_returned_value: Value returned by the job function, initialized to None.
    :type job_returned_value: Any
    :ivar is_cancellable: Indicates whether the job is cancellable, defaults to False.
    :type is_cancellable: bool
    :ivar duration: Indicates how long the job was executed in seconds, initialized to 0.
    :type duration: int
    :ivar cancel_event: Event to cancel this job, initialized to None.
    :type cancel_event: Event
    """
    def __init__(self, job_id: int, job_name: str, module: str, func: str, args: list = None, kwargs: dict = None,
                 is_progress: bool = False, is_signalr: bool = False, progress_max: int = 0, job_returned_value=None, is_cancellable: bool = False,):
        self.job_id = job_id
        self.job_name = job_name
        self.module = module
        self.func = func
        self.args = args
        self.kwargs = kwargs
        self.status = 'pending'
        self.last_run_time = datetime.now(timezone.utc).isoformat()
        self.is_progress = is_progress
        self.is_signalr = is_signalr
        self.progress_value = 0
        self.progress_max = progress_max
        self.progress_message = ""
        self.job_returned_value = job_returned_value
        self.is_cancellable = is_cancellable
        self.cancel_event = Event()
        self.duration = 0

    def __eq__(self, other):
        """
        Custom equality check for job objects to compare only based on job_id when trying to remove existing jobs from
        queues.
        """
        return self.job_id == other.job_id

    @property
    def is_sync(self) -> bool:
        """
        Indicates whether this job is a subtitles synchronization job. Those are limited separately by the
        subsync.concurrent_syncs setting because they are CPU intensive.
        """
        return self.func == 'sync_subtitles' and self.module.endswith('subtitles.sync')


class JobCanceled(Exception):
    pass


class JobFailed(Exception):
    """Raised by a job function to mark the job as failed without an unexpected error traceback."""


class JobsQueue:
    """
    Manages a queue of jobs, tracks their states, and processes them.

    This class is designed to handle a queue of jobs, enabling submission, tracking,
    and execution of tasks. Jobs are categorized into different queues (`pending`,
    `running`, `failed`, `canceled`, and `completed`) based on their current status. It provides
    methods to add, list, remove, and consume jobs in a controlled manner.

    :ivar jobs_pending_queue: Queue containing jobs that are pending execution.
    :type jobs_pending_queue: deque
    :ivar jobs_running_queue: Queue containing jobs that are currently being executed.
    :type jobs_running_queue: deque
    :ivar jobs_failed_queue: Queue containing jobs that failed during execution. It maintains a
        maximum size of 10 entries.
    :type jobs_failed_queue: deque
    :ivar jobs_canceled_queue: Queue containing jobs that were canceled. It maintains a
        maximum size of 10 entries.
    :type jobs_canceled_queue: deque
    :ivar jobs_completed_queue: Queue containing jobs that were executed successfully. It maintains
        a maximum size of 10 entries.
    :type jobs_completed_queue: deque
    :ivar current_job_id: Identifier of the latest job, incremented with each new job added to the queue.
    :type current_job_id: int
    """
    def __init__(self):
        self.jobs_pending_queue = deque()
        self.jobs_running_queue = deque()
        self.jobs_failed_queue = deque(maxlen=10)
        self.jobs_canceled_queue = deque(maxlen=10)
        self.jobs_completed_queue = deque(maxlen=10)
        self.current_job_id = 0
        
        # Add locks for thread safety
        self._queue_lock = RLock()  # Reentrant lock for nested operations
        self._job_id_lock = Lock()  # Separate lock for ID generation
        self._import_lock = Lock()  # Lock for module imports

    def feed_jobs_pending_queue(self, job_name, module, func, args: list = None, kwargs: dict = None,
                                is_progress=False, is_signalr=False, progress_max: int = 0, is_cancellable=False,):
        """
        Adds a new job to the pending jobs queue with specified details and triggers an event
        to notify about the queue update. Each job is uniquely identified by a job ID,
        which is automatically incremented for each new job. Logging is performed to
        record the job addition.

        :param job_name: Name of the job to be added to the queue.
        :type job_name: str
        :param module: Module under which the job's function resides (ex: sonarr.sync.series).
        :type module: str
        :param func: Function name that represents the job (ex: update_series).
        :type func: str
        :param args: List of positional arguments to be passed to the function.
        :type args: list
        :param kwargs: Dictionary of keyword arguments to be passed to the function.
        :type kwargs: dict
        :param is_progress: Indicates whether the job is a progress job, defaults to False.
        :type is_progress: bool
        :param is_signalr: Indicates whether the job as been initiated by a SignalR event, defaults to False.
        :type is_signalr: bool
        :param progress_max: Maximum value of the job's progress, initialized to 0.
        :type progress_max: int
        :param is_cancellable: Indicates whether the job is cancelable, defaults to False.
        :type is_cancellable: bool
        :return: The unique job ID assigned to the newly queued job.
        :rtype: int | bool
        """
        if args is None:
            args = []
        if kwargs is None:
            kwargs = {}

        with self._queue_lock:
            if self._is_an_existing_job(module, func, args, kwargs):
                logging.debug(f"Task {job_name} already exists in pending and running queue")
                return False

            with self._job_id_lock:
                new_job_id = self.current_job_id = self.current_job_id + 1

            self.jobs_pending_queue.append(
                Job(job_id=new_job_id,
                    job_name=job_name,
                    module=module,
                    func=func,
                    args=args,
                    kwargs=kwargs,
                    is_progress=is_progress,
                    is_signalr=is_signalr,
                    progress_max=progress_max,
                    is_cancellable=is_cancellable,)
            )

        logging.debug(f"Task {job_name} ({new_job_id}) added to queue")
        event_stream(type='jobs', action='update', payload={"job_id": new_job_id, "progress_value": None,
                                                            "status": "pending"})
        return new_job_id

    def list_jobs_from_queue(self, job_id: int = None, status: str = None):
        """
        List jobs from a specific queue or all queues based on filters.

        This method retrieves job details from various job queues based on provided
        criteria. It can filter jobs by their `job_id` and/or their `status`. If no
        `job_id` or `status` is provided, it returns details of all jobs across
        all queues.

        :param job_id: Optional; The unique ID of the job to filter the results.
        :type job_id: int
        :param status: Optional; The status of jobs to filter the results. Expected
            values are 'pending', 'running', 'failed', 'canceled', or 'completed'.
        :type status: str
        :return: A list of dictionaries with job details that match the given filters.
            If no matches are found, an empty list is returned.
        :rtype: list[dict]
        """
        with self._queue_lock:
            if status:
                queue = self._queues_by_status().get(status)
                if queue is None:
                    return []
                queues = list(queue)
            else:
                queues = [job for queue in self._queues_by_status().values() for job in queue]

        if job_id:
            return [vars(job) for job in queues if job.job_id == job_id]
        else:
            return [vars(job) for job in queues]

    def _queues_by_status(self) -> dict[str, deque]:
        """
        Map each job status to the queue that holds jobs with that status.

        The keys are the values accepted by the ``status`` filter of ``list_jobs_from_queue``.
        Callers that iterate the returned queues must hold ``_queue_lock``.

        :return: A dictionary from status name to the matching queue, in display order.
        :rtype: dict[str, deque]
        """
        return {
            'pending': self.jobs_pending_queue,
            'running': self.jobs_running_queue,
            'failed': self.jobs_failed_queue,
            'canceled': self.jobs_canceled_queue,
            'completed': self.jobs_completed_queue,
        }

    def get_job_status(self, job_id: int):
        """
        Retrieves the status of a job by its ID from a queue. If the job exists and has a
        status field, it returns its value. Otherwise, it returns "Unknown job".

        :param job_id: ID of the job to retrieve status for
        :type job_id: int
        :return: The status of the job if available, otherwise "Unknown job"
        :rtype: str
        """
        job = self.list_jobs_from_queue(job_id=job_id)
        if job and 'status' in job[0]:
            return job[0]['status']
        else:
            return "Unknown job"

    def update_job_name(self, job_id: int | None, new_job_name: str) -> bool:
        """
        Updates the name of a job present in one of the job queues. The job is searched by its unique
        identifier (`job_id`) in all available queues, and if found, the job's name is updated to
        `new_job_name`. After updating, it triggers an event to notify the frontend about the job update.

        :param job_id: The unique identifier of the job to be updated.
        :param new_job_name: The new name to assign to the job.
        :return: A boolean indicating whether the job name was successfully updated (True) or the job
                 was not found in any of the queues (False).
        """
        queues = self.jobs_pending_queue + self.jobs_running_queue + self.jobs_failed_queue + self.jobs_canceled_queue + self.jobs_completed_queue

        for job in queues:
            if job.job_id == job_id:
                job.job_name = new_job_name
                event_stream(type='jobs', action='update', payload={"job_id": job.job_id})
                return True
        return False

    def get_job_returned_value(self, job_id: int):
        """
        Fetches the returned value of a job from the queue provided its unique identifier.

        This function retrieves the job details from the queue using the provided job
        identifier. If the job exists and contains a 'job_returned_value' key, the
        function returns the corresponding value. Otherwise, it defaults to returning
        None.

        :param job_id: The unique identifier of the job to fetch the returned value for.
        :type job_id: int
        :return: The returned value of the job if it exists, otherwise None.
        :rtype: Any
        """
        job = self.list_jobs_from_queue(job_id=job_id)
        if job and 'job_returned_value' in job[0]:
            return job[0]['job_returned_value']
        else:
            return None

    def update_job_progress(self, job_id: int | None, progress_value: Union[int, str, None] = None,
                            progress_max: Union[int, None] = None, progress_message: str = "") -> bool:
        """
        Updates the progress value and message for a specific job within the running jobs queue. The function
        iterates through a queue of running jobs, identifies the matching job by its ID, and updates its progress
        value and message. Afterward, triggers an event stream for the updated job.

        :param job_id: The unique identifier of the job to be updated.
        :type job_id: int
        :param progress_value: The new progress value to be set for the job. If 'max' is provided, progress_value will
        equal progress_max.
        :type progress_value: int or str or None
        :param progress_max: Maximum value of the job's progress.
        :type progress_max: int or None
        :param progress_message: An optional message providing additional details about the current progress.
        :type progress_message: str
        :return: Returns True if the job's progress was successfully updated, otherwise False.
        :rtype: bool
        """
        for job in list(self.jobs_running_queue):
            if job.job_id == job_id:
                payload = self._build_progress_payload(job, progress_value, progress_max, progress_message)
                event_stream(type='jobs', action='update', payload=payload)
                return True
        return False

    @staticmethod
    def _build_progress_payload(job, progress_value: Union[int, str, None],
                                progress_max: Union[int, None], progress_message: str):
        """
        Builds the payload dictionary for job progress updates and updates job attributes.

        :param job: The job instance to update.
        :param progress_value: The new progress value to be set for the job.
        :type progress_value: int or str or None
        :param progress_max: Maximum value of the job's progress.
        :type progress_max: int or None
        :param progress_message: An optional message providing additional details about the current progress.
        :type progress_message: str
        :return: Dictionary containing the payload for the event stream.
        :rtype: dict
        """
        payload = {"job_id": job.job_id, "status": job.status}
        progress_max_updated = False

        if progress_value:
            if progress_value == 'max':
                progress_value = job.progress_max or 1
                job.progress_value = job.progress_max = progress_value
                progress_max_updated = True
            else:
                job.progress_value = progress_value
        payload["progress_value"] = job.progress_value

        if progress_max and not progress_max_updated:
            job.progress_max = progress_max
        payload["progress_max"] = job.progress_max

        if progress_message:
            job.progress_message = progress_message
        payload["progress_message"] = job.progress_message

        return payload

    def update_job_progress_status(self, job_id: int, is_progress: bool = False) -> bool:
        """
        Updates the is_progress attribute for a specific job.

        :param job_id: The unique identifier of the job to be updated.
        :type job_id: int
        :param is_progress: The new value for is_progress attribute.
        :type is_progress: bool
        :return: Returns True if the job's progress status was successfully updated, otherwise False.
        :rtype: bool
        """
        for job in list(self.jobs_running_queue):
            if job.job_id == job_id:
                job.is_progress = is_progress
                event_stream(type='jobs', action='update', payload={"job_id": job.job_id})
                return True
        return False

    def add_job_from_function(self, job_name: str, is_progress: bool, progress_max: int = 0, is_cancellable: bool = False,
                              wait_for_completion: bool = False) -> int | bool:
        """
        Adds a job to the pending queue using the details of the calling function. The job is then executed.

        :param job_name: Name of the job to be added.
        :type job_name: str
        :param is_progress: Flag indicating whether the progress of the job should be tracked.
        :type is_progress: bool
        :param progress_max: Maximum progress value for the job, default is 0.
        :type progress_max: int
        :param is_cancellable: Flag indicating whether the job should be canceled.
        :type is_cancellable: bool
        :param wait_for_completion: Flag indicating whether to wait for the job to complete before returning.
        :type wait_for_completion: bool
        :return: ID of the added job.
        :rtype: int | bool
        """
        # Get the current frame
        current_frame = inspect.currentframe()

        # Get the frame of the caller (parent function)
        # The caller's frame is at index 1 in the stack
        caller_frame = current_frame.f_back

        # Get the code object of the caller
        caller_code = caller_frame.f_code

        # Get the name of the parent function
        parent_function_name = caller_code.co_name

        # Get the file path of the parent function
        relative_parent_function_path = os.path.relpath(caller_code.co_filename, start=bazarr_dir)
        parent_function_path = os.path.splitext(relative_parent_function_path)[0].replace(os.sep, '.')

        # Get the function signature of the caller
        caller_signature = inspect.signature(inspect.getmodule(caller_code).__dict__[caller_code.co_name])
        # Get the local variables within the caller's frame
        caller_locals = caller_frame.f_locals

        bound_arguments = caller_signature.bind(**caller_locals)
        arguments = bound_arguments.arguments

        # Clean up the frame objects to prevent reference cycles
        del current_frame, caller_frame, caller_code, caller_signature, caller_locals, bound_arguments

        # Feed the job to the pending queue
        job_id = self.feed_jobs_pending_queue(job_name=job_name, module=parent_function_path, func=parent_function_name,
                                              kwargs=arguments, is_progress=is_progress, progress_max=progress_max,
                                              is_cancellable=is_cancellable)

        if not job_id:
            return False

        if wait_for_completion:
            time.sleep(1)
            while jobs_queue.get_job_status(job_id) in ['pending', 'running']:
                time.sleep(1)

        return job_id

    def remove_job_from_pending_queue(self, job_id: int):
        """
        Removes a job from the pending queue based on the provided job ID.

        This method iterates over the jobs in the pending queue and identifies the
        job that matches the given job ID. If the job exists in the queue, it is
        removed, and a debug message is logged. Additionally, an event is streamed
        to indicate the deletion action. If the job is not found, the method returns
        False.

        :param job_id: The ID of the job to be removed.
        :type job_id: int
        :return: A boolean indicating whether the removal was successful. Returns
                 True if the job was removed, otherwise False.
        :rtype: bool
        """
        with self._queue_lock:
            job = next((job for job in self.jobs_pending_queue
                        if job.job_id == job_id and job.status == 'pending'), None)
            if job is None:
                return False
            self.jobs_pending_queue.remove(job)

        logging.debug(f"Task {job.job_name} ({job.job_id}) removed from queue")
        event_stream(type='jobs', action='delete', payload={"job_id": job.job_id})
        self._run_callbacks_of_removed_jobs([job])
        return True

    def move_job_in_pending_queue(self, job_id: int, move_destination: str) -> bool:
        """
        Moves a job within the pending queue to a specified location.

        This method attempts to move a job in the pending queue to either the
        top or bottom of the queue. It identifies the job by its ID and ensures
        that its status is 'pending' before performing the operation.

        :param job_id: The unique identifier of the job to move.
        :type job_id: int
        :param move_destination: Specifies where to move the job in the pending
            queue. Accepted values are 'top' and 'bottom'.
        :type move_destination: str
        :return: A boolean indicating whether the operation was successful.
        :rtype: bool
        """
        if move_destination not in ('top', 'bottom'):
            # Validated before touching the queue so an invalid value cannot remove the job.
            logging.error(f"Invalid move destination: {move_destination}. Accepted values are 'top' and 'bottom'")
            return False

        with self._queue_lock:
            job = next((job for job in self.jobs_pending_queue
                        if job.job_id == job_id and job.status == 'pending'), None)
            if job is None:
                return False
            self.jobs_pending_queue.remove(job)
            if move_destination == 'top':
                self.jobs_pending_queue.appendleft(job)
            else:
                self.jobs_pending_queue.append(job)

        logging.debug(f"Task {job.job_name} ({job.job_id}) moved to {move_destination} of the pending queue")
        event_stream(type='jobs', action='update', payload={"job_id": job.job_id})
        return True

    def force_start_pending_job(self, job_id: int) -> bool:
        """
        Forces the execution of a job currently in the pending queue. Only jobs with
        a status of 'pending' will be processed. The job is moved to the running queue
        and executed on its own thread, so the caller is not blocked for the duration of
        the job. The concurrent jobs and concurrent syncs limits do not apply to a forced
        job. If a matching job is found and successfully initiated, the function returns
        True. Otherwise, it returns False.

        :param job_id: Identifier of the job to be forcefully started.
        :type job_id: int
        :return: A boolean value indicating whether the job was successfully initiated.
        :rtype: bool
        """
        with self._queue_lock:
            job = next((job for job in self.jobs_pending_queue
                        if job.job_id == job_id and job.status == 'pending'), None)
            if job is None:
                return False
            self.jobs_pending_queue.remove(job)
            job.status = 'running'
            self.jobs_running_queue.append(job)

        Thread(target=self._run_job, kwargs={'job_instance': job, 'reserved': True}, daemon=True).start()
        return True

    def empty_jobs_queue(self, queue_name: str):
        """
        Empties the jobs queue for a specified queue name if it exists among the predefined
        queue categories ('pending', 'failed', 'canceled', 'completed'). Clears all elements within the
        specified queue and indicates success or failure for the operation.

        :param queue_name: The name of the queue to be emptied ('pending', 'failed', 'canceled', or 'completed').
        :type queue_name: str

        :return: A boolean value indicating whether the specified queue was successfully emptied.
        :rtype: bool
        """
        if queue_name in ['pending', 'failed', 'canceled', 'completed']:
            logging.debug(f"Emptying jobs queue for {queue_name} jobs")
            queue = getattr(self, f'jobs_{queue_name}_queue')
            with self._queue_lock:
                removed_jobs = list(queue)
                queue.clear()
            if queue_name == 'pending':
                # other queues hold jobs that already ran, including their callback
                self._run_callbacks_of_removed_jobs(removed_jobs)
            return True
        return False

    @staticmethod
    def _run_callbacks_of_removed_jobs(jobs):
        """
        Some jobs get a callback that must run once they're done, ex: post-processing and notifications after a
        subtitles sync. Runs those callbacks for jobs removed from the pending queue before running, so they aren't
        lost. They run in a separate thread to not block the caller (ex: an API request).

        :param jobs: Jobs removed from the pending queue.
        :type jobs: list[Job]
        """
        callbacks = [(job, job.kwargs['callback']) for job in jobs
                     if job.kwargs and callable(job.kwargs.get('callback'))]
        if not callbacks:
            return

        def run_callbacks():
            try:
                for job, callback in callbacks:
                    logging.debug(f"Running the callback of removed job {job.job_name} ({job.job_id})")
                    try:
                        callback()
                    except Exception:
                        logging.exception(f"Exception raised while running the callback of removed job "
                                          f"{job.job_name} ({job.job_id})")
            finally:
                database.remove()  # close this thread scoped_session

        Thread(target=run_callbacks, daemon=True).start()

    def cancel_running_job(self, job_id: int) -> bool:
        """
        Cancels a currently running job by its identifier.

        Searches for the job in the running queue and, if found, sets its
        cancellation event, removes it from the running queue, and moves it to
        the completed queue. The method handles potential removal errors and
        logs appropriate messages during the cancellation process.

        :param job_id: The unique identifier of the job to be canceled.
        :type: int

        :return: A boolean value indicating whether the job was successfully canceled.
        :rtype: bool

        :raises JobCanceled: If the job was canceled by a user
        """
        # Iterate a snapshot: the job runner appends and removes running jobs from other threads, and
        # iterating the live deque while it changes raises RuntimeError.
        for job in list(self.jobs_running_queue):
            if job.job_id == job_id:
                if not job.is_cancellable:
                    logging.debug(f"Job {job.job_name} ({job.job_id}) does not support cancellation")
                    return False
                job.cancel_event.set()
                logging.debug(f"Cancellation requested for job {job.job_name} ({job.job_id})")
                return True
        return False

    def is_cancel_requested(self, job_id: int | None) -> bool:
        """
        Reports whether a user has requested cancellation of a running job.

        :param job_id: The identifier of the running job, or None when the work is not part of a queued job.
        :type job_id: int | None
        :return: True if the job is in the running queue and its cancel event is set, otherwise False.
        :rtype: bool
        """
        if job_id is None:
            return False
        job = self.get_job(job_id)
        return job is not None and job.cancel_event.is_set()

    def raise_if_cancel_requested(self, job_id: int | None) -> None:
        """
        Raises JobCanceled when a user has requested cancellation of a running job.

        Long-running work calls this at safe points (between batches or requests) so that a cancelled job
        stops without writing partial output.

        :param job_id: The identifier of the running job, or None when the work is not part of a queued job.
        :type job_id: int | None
        :raises JobCanceled: If cancellation was requested for the job.
        :rtype: None
        """
        if self.is_cancel_requested(job_id):
            raise JobCanceled()

    def get_job(self, job_id: int | None) -> Job | None:
        """
        Retrieves a job from the running queue by its ID.

        Searches through the jobs currently in the running queue to find a job
        matching the specified job ID. Returns the first matching job found, or
        None if no job with the given ID exists in the queue.

        :param job_id: The unique identifier of the job to retrieve.
        :type: int

        :return: The job object if found in the running queue, None otherwise.
        :rtype: Job | None
        """
        # Iterate a snapshot so concurrent appends and removals from the job runner cannot break the lookup.
        for job in list(self.jobs_running_queue):
            if job.job_id == job_id:
                return job
        return None

    def consume_jobs_pending_queue(self):
        """
        Continuously consumes jobs from the pending jobs queue and processes them by starting a new thread
        for each job, subject to the limit of concurrent jobs allowed in the running queue.

        The function will terminate in response to a KeyboardInterrupt or SystemExit exception.

        :raises KeyboardInterrupt: If the execution is interrupted manually.
        :raises SystemExit: If the execution is interrupted by a system exit event.
        """
        while True:
            try:
                job = self._reserve_next_runnable_job() if self.jobs_pending_queue else None
                if job:
                    job_thread = Thread(target=self._run_job, kwargs={'job_instance': job, 'reserved': True})
                    job_thread.daemon = True
                    job_thread.start()
                else:
                    sleep(0.5)
            except (KeyboardInterrupt, SystemExit):
                break

    def _reserve_next_runnable_job(self):
        """
        Picks the first pending job allowed to run given the concurrent jobs limit and the concurrent syncs limit,
        then moves it to the running queue. Doing both under the same lock prevents starting more jobs than allowed.

        :return: The reserved job, or None if no job can be started right now.
        :rtype: Job | None
        """
        with self._queue_lock:
            if len(self.jobs_running_queue) >= settings.general.concurrent_jobs:
                return None

            can_run_sync = self._running_syncs() < settings.subsync.concurrent_syncs

            for job in self.jobs_pending_queue:
                if job.is_sync and not can_run_sync:
                    continue
                self.jobs_pending_queue.remove(job)
                job.status = 'running'
                self.jobs_running_queue.append(job)
                return job
            return None

    def _running_syncs(self) -> int:
        """
        Counts the synchronizations running now: the running synchronization jobs, plus the synchronizations that
        workflows run inline in other jobs (they hold a slot of the sync limiter). A synchronization job whose own
        callback holds a slot is counted once.

        :return: The number of synchronizations in progress.
        :rtype: int
        """
        # Imported here: the limiter module imports this one.
        from subtitles.workflows.limits import sync_limiter
        return sync_limiter.usage([job.job_id for job in list(self.jobs_running_queue) if job.is_sync])

    def _run_job(self, job_instance=None, reserved=False) -> bool:
        """
        Handles the execution of a job from the pending jobs queue or an explicitly provided
        job instance. Manages job state transitions including updating job status, generating
        event streams for job status updates, and handling job results or exceptions.

        :param job_instance: Optional; Specific job instance to execute. If not provided,
            a job will be dequeued from the pending jobs queue.
        :type job_instance: Optional[Job]
        :param reserved: True if job_instance has already been moved from the pending queue to the running queue.
        :type reserved: bool
        :return: A boolean indicating the success or failure of the job execution. Returns
            True if the job was successfully completed, otherwise False.
        :rtype: bool
        """
        with self._queue_lock:
            if job_instance and reserved:
                job = job_instance
            elif job_instance:
                job = job_instance
                self.jobs_pending_queue.remove(job)
            else:
                if not self.jobs_pending_queue:
                    return False
                job = self.jobs_pending_queue.popleft()
    
        if not job:
            sleep(0.1)
            return False
        try:
            job.status = 'running'
            job.last_run_time = datetime.now(timezone.utc).isoformat()
            if 'job_id' not in job.kwargs or not job.kwargs['job_id']:
                job.kwargs['job_id'] = job.job_id
            if not reserved:
                with self._queue_lock:
                    self.jobs_running_queue.append(job)

            # sending event to update the status of progress jobs
            payload = {"job_id": job.job_id, "status": job.status}
            if job.is_progress:
                payload["progress_value"] = None
                payload["progress_max"] = job.progress_max
                payload["progress_message"] = job.progress_message
            event_stream(type='jobs', action='update', payload=payload)

            logging.debug(f"Running job {job.job_name} (id {job.job_id}): "
                          f"{job.module}.{job.func}({job.args}, {job.kwargs})")
            
            # Use import lock to prevent deadlocks
            with self._import_lock:
                module = importlib.import_module(job.module)
            
            token = running_job_id.set(job.job_id)
            try:
                job.job_returned_value = getattr(module, job.func)(*job.args, **job.kwargs)
            finally:
                running_job_id.reset(token)
        except JobCanceled:
            logging.debug(f"Job {job.job_name} ({job.job_id}) canceled by user")
            job.status = 'canceled'
            self.jobs_running_queue.remove(job)
            self.jobs_canceled_queue.append(job)
            return True
        except JobFailed as e:
            logging.error(f"Job {job.job_name} ({job.job_id}) failed: {e}")
            job.status = 'failed'
            self.jobs_running_queue.remove(job)
            self.jobs_failed_queue.append(job)
            return False
        except Exception as e:
            logging.exception(f"Exception raised while running function: {e}")
            job.status = 'failed'
            self.jobs_running_queue.remove(job)
            self.jobs_failed_queue.append(job)
            return False
        else:
            job.status = 'completed'
            self.jobs_running_queue.remove(job)
            self.jobs_completed_queue.append(job)
            return True
        finally:
            database.remove()  # close this specific thread scoped_session to prevent connection exhaustion on PostgreSQL
            job.duration = (datetime.now(timezone.utc) - datetime.fromisoformat(job.last_run_time)).total_seconds()
            try:
                # Send a complete event payload with status and progress_value
                # progress_value being None forces frontend to fetch a full job payload
                payload = {
                    "job_id": job.job_id,
                    "status": job.status,  # 'completed', 'canceled' or 'failed'
                    "progress_value": None  # Trigger frontend API call to update the whole job payload
                }
                event_stream(type='jobs', action='update', payload=payload)
            except Exception as e:
                logging.exception(f"Exception raised while sending event: {e}")

    def _is_an_existing_job(self, module, func, args, kwargs):
        """
        Checks if a job with matching attributes already exists in pending or running queues.

        :param module: Module name of the job to check.
        :type module: str
        :param func: Function name of the job to check.
        :type func: str
        :param args: Positional arguments of the job to check.
        :type args: list
        :param kwargs: Keyword arguments of the job to check.
        :type kwargs: dict
        :return: True if a matching job exists in pending or running queues, False otherwise.
        :rtype: bool
        """
        cleaned_kwargs = kwargs.copy()
        cleaned_kwargs.pop('job_id', None)
        with (self._queue_lock):
            queues_to_check = list(self.jobs_pending_queue) + list(self.jobs_running_queue)

            for job in queues_to_check:
                cleaned_job_kwargs = job.kwargs.copy()
                cleaned_job_kwargs.pop('job_id', None)
                if (job.module == module and
                        job.func == func and
                        job.args == args and
                        cleaned_job_kwargs == cleaned_kwargs):
                    return True
            return False


jobs_queue = JobsQueue()
