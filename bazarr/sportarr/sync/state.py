# coding=utf-8

"""State that the full league sync job writes and the event stream reads.

The jobs queue imports a job by its file path, as bazarr.sportarr.sync.leagues,
while the rest of Bazarr imports sportarr.sync.leagues. Those are two module
objects with their own globals. This module is always imported by its absolute
name, sportarr.sync.state, so both copies of the job share one state. Never
import it relatively.
"""

from contextlib import contextmanager
from threading import Lock, RLock, local

# How long, in seconds, a writer waits for the other one before it gives up.
# The full league sync runs in the background, so it waits long. The stream
# waits briefly, so it keeps reading, and hands the change to a league sync.
# A manual league sync waits briefly too, so it does not hold a request.
WRITE_WAIT = 300
STREAM_WRITE_WAIT = 10

# When the last full league sync that read every league and every event list
# started, on the monotonic clock. A change that was skipped before this time
# is covered.
last_complete_sync_started_at = 0.0
# When the last full league sync started, complete or not.
last_sync_started_at = 0.0
# Why the last full league sync did not read everything, or None.
last_incomplete_sync_reason = None

# The event stream and the full league sync write the sports rows from two
# threads. This lock lets one of them write at a time. It is the only lock
# that a writer waits for, so a deadlock cannot form. A thread can take it
# again while it holds it.
_write_lock = RLock()


# The longest wait that writing() uses in this thread, when one is set.
_thread_wait = local()


class WriterBusy(Exception):
    """The other writer held the sports rows for longer than the wait."""


class WriterStopped(WriterBusy):
    """The thread got the sports rows after its run had stopped, so it does not write."""


@contextmanager
def writer_alive_while(check):
    """Make writing() in this thread give up the rows when check() is False once it has them."""
    previous = getattr(_thread_wait, 'alive', None)
    _thread_wait.alive = check
    try:
        yield
    finally:
        _thread_wait.alive = previous


@contextmanager
def wait_limit(seconds):
    """Make writing() in this thread wait at most this long, also in the functions that the block calls."""
    previous = getattr(_thread_wait, 'seconds', None)
    _thread_wait.seconds = seconds
    try:
        yield
    finally:
        _thread_wait.seconds = previous


def busy():
    """True when another thread holds the sports rows now."""
    if _write_lock.acquire(blocking=False):
        _write_lock.release()
        return False
    return True


@contextmanager
def writing(timeout=None):
    """Hold the sports rows while the block writes them. Raises WriterBusy when the wait runs out."""
    if timeout is None:
        timeout = getattr(_thread_wait, 'seconds', None)
    if not _write_lock.acquire(timeout=WRITE_WAIT if timeout is None else timeout):
        raise WriterBusy()
    depth = getattr(_thread_wait, 'depth', 0)
    alive = getattr(_thread_wait, 'alive', None)
    if depth == 0 and alive is not None and not alive():
        # A restart stopped the run while it waited. A newer run writes
        # instead. A nested hold goes on, so a write is never half done.
        _write_lock.release()
        raise WriterStopped()
    _thread_wait.depth = depth + 1
    try:
        yield
    finally:
        _thread_wait.depth = depth
        _write_lock.release()


# The leagues that a league sync reads or writes now, with the number of
# syncs of each. A sync writes what it read at its start, so the stream holds
# back a change to such a league until the sync ends, and the newest state
# wins. The marker holds no lock during the read.
_syncing_leagues: dict[int, int] = {}
_syncing_guard = Lock()


@contextmanager
def syncing_league(league_id):
    """Mark the league as syncing while the block reads and writes its events."""
    with _syncing_guard:
        _syncing_leagues[league_id] = _syncing_leagues.get(league_id, 0) + 1
    try:
        yield
    finally:
        with _syncing_guard:
            if _syncing_leagues.get(league_id, 0) > 1:
                _syncing_leagues[league_id] -= 1
            else:
                _syncing_leagues.pop(league_id, None)


def league_syncing(league_id):
    """True while a league sync reads or writes the events of the league."""
    with _syncing_guard:
        return league_id in _syncing_leagues


def syncing_leagues():
    """The leagues that a league sync reads or writes now."""
    with _syncing_guard:
        return set(_syncing_leagues)


# The events whose changes the stream holds back, by league. A league sync
# does not delete their rows, because the stream reads them again after it.
_held_by_stream: dict[int, set[int]] = {}


def hold_stream_event(league_id, event_id):
    with _syncing_guard:
        _held_by_stream.setdefault(league_id, set()).add(event_id)


def release_stream_events(league_id, event_ids):
    with _syncing_guard:
        held = _held_by_stream.get(league_id, set()) - set(event_ids)
        if held:
            _held_by_stream[league_id] = held
        else:
            _held_by_stream.pop(league_id, None)


def release_all_stream_events():
    with _syncing_guard:
        _held_by_stream.clear()


def stream_held_events(league_id):
    """The events of the league whose changes the stream holds back now."""
    with _syncing_guard:
        return set(_held_by_stream.get(league_id, set()))
