"""
The Sportarr event stream client syncs only the event a frame names, and keeps its cursor across restarts.
Every change the stream skips leaves a saved full sync debt.
"""
import json
import logging
from contextlib import ExitStack
import threading
import time
from threading import Event

import pytest
from requests.exceptions import ConnectionError as RequestsConnectionError
from sqlalchemy.exc import OperationalError

from app import database as db
from sportarr import sse_client
from sportarr.sync import leagues as sync_leagues
from sportarr.sync import events as sync_events_module
from tests.bazarr.test_sportarr_sync_safety import (  # noqa: F401
    add_event, add_league, counts, held_writer, sports_db, sportarr_event, sportarr_league)


class FakeResponse:
    def __init__(self, lines):
        self.lines = lines

    def raise_for_status(self):
        pass

    def iter_lines(self, decode_unicode=True):
        yield from self.lines

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeSession:
    """Answer each stream request with the next script entry: a list of lines or an exception."""
    scripts = []
    urls = []
    on_empty = None

    def __init__(self):
        self.verify = True
        self.headers = {}

    def get(self, url, **kwargs):
        FakeSession.urls.append(url)
        if not FakeSession.scripts and FakeSession.on_empty:
            FakeSession.on_empty()
        script = FakeSession.scripts.pop(0)
        if isinstance(script, Exception):
            raise script
        return FakeResponse(script)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def frame(frame_id, payload, name=None):
    lines = [f'id: {frame_id}'] if frame_id is not None else []
    if name:
        lines.append(f'event: {name}')
    return lines + [f'data: {json.dumps(payload)}', '']


def file_frame(frame_id, event_id, action='imported', **extra):
    return frame(frame_id, {'resourceType': 'file', 'action': action, 'eventId': event_id, **extra})


def saved(cursor_file):
    return json.loads(cursor_file.read_text())


@pytest.fixture
def stream(tmp_path, monkeypatch, memory_session):
    """A client with its cursor file in tmp_path and no real Sportarr behind it."""
    calls = []
    # The client reads rows, for example of held events. A session of its own
    # keeps those reads out of the shared session, which init_db() begins
    # when a later test imports the API.
    monkeypatch.setattr(sse_client, 'database', memory_session)
    cursor_file = tmp_path / 'sportarr_stream.json'
    monkeypatch.setattr(sse_client, 'cursor_file_path', lambda: str(cursor_file))
    monkeypatch.setattr(sse_client, 'url_sportarr', lambda: 'http://sportarr:1867')
    monkeypatch.setattr(sse_client.settings.general, 'use_sportarr', True)
    monkeypatch.setattr(sse_client.settings.sportarr, 'apikey', 'key-1')
    monkeypatch.setattr(sse_client.args, 'no_signalr', False)
    monkeypatch.setattr(sse_client, 'Session', FakeSession)
    # A full sync in an earlier test must not cover a debt in this one.
    monkeypatch.setattr(sse_client.sync_state, 'last_complete_sync_started_at', 0.0)
    monkeypatch.setattr(sse_client.sync_state, 'last_sync_started_at', 0.0)
    monkeypatch.setattr(sse_client.sync_state, 'last_incomplete_sync_reason', None)
    monkeypatch.setattr(sse_client, 'event_stream', lambda **kwargs: calls.append(('badge', kwargs['type'])))
    monkeypatch.setattr(sse_client, 'queue_full_sync', lambda: calls.append(('full sync',)))
    monkeypatch.setattr(sse_client, 'full_sync_queued_or_running', lambda: False)
    monkeypatch.setattr(sse_client, 'sync_events', lambda league_id: calls.append(('league sync', league_id)))
    monkeypatch.setattr(sse_client, 'update_one_league',
                        lambda league_id, action, **kwargs: calls.append(('league insert', league_id)))
    monkeypatch.setattr(sse_client, 'league_in_bazarr', lambda league_id: True)
    monkeypatch.setattr(sse_client, 'league_left_unmonitored', lambda league_id: False)
    monkeypatch.setattr(sse_client, 'get_league_from_sportarr_api',
                        lambda **kwargs: calls.append(('read league', kwargs['league_id'])) or
                        {'id': kwargs['league_id'], 'path': f"/sports/{kwargs['league_id']}"})
    monkeypatch.setattr(sse_client, 'get_event_from_sportarr_api',
                        lambda **kwargs: calls.append(('read event', kwargs['event_id'])) or
                        sportarr_event(kwargs['event_id'], 1))
    monkeypatch.setattr(sse_client, 'sync_one_event', lambda event: calls.append(('event sync', event['id'])))
    monkeypatch.setattr(sse_client, 'delete_event_rows', lambda event_id: calls.append(('delete event', event_id)))
    monkeypatch.setattr(sse_client, 'get_tags', lambda: calls.append(('read tags',)) or [])
    FakeSession.scripts = []
    FakeSession.urls = []
    FakeSession.on_empty = None
    client = sse_client.SportarrSSEClient()
    return client, calls, cursor_file


def begin(client, cursor=None):
    """Make a current run, as start() does, without its reconnect loop."""
    run = sse_client._Run()
    client.load_cursor(run)
    if cursor is not None:
        run.last_event_id = cursor
        run.current_at = time.time()
    client._run = run
    return run


def calls_of(calls, *kinds):
    return [call for call in calls if call[0] in kinds]


class InstantEvent(Event):
    """Record each reconnect delay instead of waiting it out."""
    waits = []

    def wait(self, timeout=None):
        InstantEvent.waits.append(timeout)
        return self.is_set()


def run_cycles(client, monkeypatch, scripts):
    """Run start() through the given connections, then stop."""
    InstantEvent.waits = []
    monkeypatch.setattr(sse_client, 'Event', InstantEvent)
    FakeSession.scripts = list(scripts)

    def stop():
        client._run.stop.set()
        FakeSession.scripts.append(RequestsConnectionError('script ended'))

    FakeSession.on_empty = stop
    client.start()


def test_frame_syncs_only_the_event_it_names(stream):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    FakeSession.scripts = [file_frame(41, 17)]

    client.connect(run)

    assert calls_of(calls, 'read event', 'read league', 'event sync', 'league sync') == [
        ('read event', 17), ('event sync', 17)]
    assert run.last_event_id == 41


def test_cursor_survives_a_restart(stream):
    client, calls, cursor_file = stream
    run = begin(client)
    FakeSession.scripts = [file_frame(41, 17)]
    client.connect(run)
    # The first connection had no cursor, and no full sync has completed since.
    assert (saved(cursor_file)['lastEventId'], saved(cursor_file)['fullSyncOwed']) == (41, True)
    calls.clear()

    restarted = begin(client)
    FakeSession.scripts = [[]]
    client.connect(restarted)

    assert FakeSession.urls[-1].endswith('&since=41')
    # The restart resumes from the cursor and still asks for the owed sync.
    assert calls.count(('full sync',)) == 1


def test_settings_save_keeps_the_cursor_of_the_same_sportarr(stream, monkeypatch):
    client, calls, _ = stream
    started = []
    monkeypatch.setattr(sse_client, 'Thread', lambda target, daemon: type('T', (), {
        'start': lambda self: started.append(target)})())
    run = begin(client, cursor=41)
    client.save_cursor(run)

    client.restart()

    assert len(started) == 1
    assert client.load_cursor(sse_client._Run())


def test_new_api_key_drops_the_cursor(stream, monkeypatch):
    client, calls, _ = stream
    client.save_cursor(begin(client, cursor=41))
    monkeypatch.setattr(sse_client.settings.sportarr, 'apikey', 'key-2')

    run = sse_client._Run()

    assert not client.load_cursor(run)
    assert run.last_event_id is None


def test_each_connection_without_a_cursor_syncs_every_league(stream):
    client, calls, _ = stream
    run = begin(client)
    FakeSession.scripts = [[], []]

    client.connect(run)
    client.connect(run)

    # Sportarr replays nothing without a cursor, so each connection owes a full sync.
    assert calls.count(('full sync',)) == 2
    assert '&since=' not in FakeSession.urls[0]


def test_cursor_older_than_the_stream_window_syncs_every_league(stream):
    client, calls, cursor_file = stream
    client.save_cursor(begin(client, cursor=41))
    stale = saved(cursor_file)
    stale['savedAt'] = time.time() - 8 * 24 * 60 * 60
    cursor_file.write_text(json.dumps(stale))
    run = begin(client)
    FakeSession.scripts = [[]]

    client.connect(run)

    assert ('full sync',) in calls
    assert '&since=' not in FakeSession.urls[0]


def test_resync_takes_its_last_id_as_the_cursor(stream):
    client, calls, cursor_file = stream
    run = begin(client, cursor=41)
    client.queue_league_sync(run, 3)
    FakeSession.scripts = [frame(None, {'reason': 'too far behind', 'lastId': 90}, name='stream.resync'), []]

    client.connect(run)

    # The owed full sync covers what Sportarr did not replay, and the waiting league with it.
    assert ('full sync',) in calls
    assert run.pending == {}
    assert (saved(cursor_file)['lastEventId'], saved(cursor_file)['fullSyncOwed']) == (90, True)
    client.connect(run)
    assert FakeSession.urls[-1].endswith('&since=90')


def test_unreachable_sportarr_does_not_advance_the_cursor(stream, monkeypatch):
    client, calls, _ = stream
    run = begin(client, cursor=40)

    def unreachable(**kwargs):
        raise RequestsConnectionError('Sportarr is down')

    monkeypatch.setattr(sse_client, 'get_event_from_sportarr_api', unreachable)
    FakeSession.scripts = [file_frame(41, 17)]

    with pytest.raises(RequestsConnectionError):
        client.connect(run)

    assert run.last_event_id == 40


def test_frame_that_cannot_be_applied_is_skipped_with_a_debt(stream, monkeypatch, caplog):
    client, calls, cursor_file = stream
    run = begin(client, cursor=40)

    def locked(event):
        raise RuntimeError('database is locked')

    monkeypatch.setattr(sse_client, 'sync_one_event', locked)
    FakeSession.scripts = [file_frame(41, 17) + file_frame(42, 18)]

    client.connect(run)

    assert run.last_event_id == 42
    assert 'could not apply Sportarr stream frame 41' in caplog.text
    # The skipped change is owed to a full sync, and the debt is saved with the cursor.
    assert ('full sync',) in calls
    assert saved(cursor_file)['fullSyncOwed'] is True


def test_league_sync_that_fails_unexpectedly_leaves_a_debt(stream, monkeypatch):
    client, calls, cursor_file = stream
    run = begin(client, cursor=40)

    def locked(league_id):
        raise RuntimeError('database is locked')

    monkeypatch.setattr(sse_client, 'sync_events', locked)
    client.queue_league_sync(run, 1)

    client.flush_league_syncs(run)

    assert run.pending == {}
    assert ('full sync',) in calls
    assert saved(cursor_file)['fullSyncOwed'] is True


def test_removed_event_is_deleted_without_a_league_sync(stream, monkeypatch):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    monkeypatch.setattr(sse_client, 'get_event_from_sportarr_api',
                        lambda **kwargs: calls.append(('read event', kwargs['event_id'])))
    FakeSession.scripts = [file_frame(41, 17, action='removed', leagueId=1)]

    client.connect(run)

    assert calls_of(calls, 'read event', 'read league', 'delete event', 'league sync') == [
        ('read event', 17), ('read league', 1), ('delete event', 17)]


def test_league_delete_reads_the_league_once(stream, monkeypatch):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    monkeypatch.setattr(sse_client, 'get_event_from_sportarr_api', lambda **kwargs: None)
    monkeypatch.setattr(sse_client, 'get_league_from_sportarr_api',
                        lambda **kwargs: calls.append(('read league', kwargs['league_id'])))
    removals = []
    for frame_id, event_id in ((41, 17), (42, 18), (43, 19)):
        removals += frame(frame_id, {'resourceType': 'event', 'action': 'removed', 'eventId': event_id,
                                     'leagueId': 1})
    FakeSession.scripts = [removals]

    client.connect(run)

    # The rows wait for the league sync, which keeps them when Sportarr adds the league again.
    assert calls_of(calls, 'read league', 'delete event') == [('read league', 1)]


def test_burst_for_a_new_league_syncs_it_once(stream, monkeypatch):
    client, calls, cursor_file = stream
    run = begin(client, cursor=40)
    monkeypatch.setattr(sse_client, 'league_in_bazarr', lambda league_id: False)
    monkeypatch.setattr(sse_client, 'get_event_from_sportarr_api',
                        lambda **kwargs: calls.append(('read event', kwargs['event_id'])) or
                        sportarr_event(kwargs['event_id'], 5))
    monkeypatch.setattr(sse_client, 'sync_one_event', lambda event: sync_events_module.EVENT_NEEDS_LEAGUE_SYNC)
    saved_cursors = []
    save_cursor = client.save_cursor

    def record_save(this_run, final=False):
        save_cursor(this_run, final)
        if cursor_file.exists():
            saved_cursors.append(saved(cursor_file)['lastEventId'])

    monkeypatch.setattr(client, 'save_cursor', record_save)
    burst = []
    for frame_id, event_id in ((41, 17), (42, 18), (43, 19)):
        burst += frame(frame_id, {'resourceType': 'event', 'action': 'added', 'eventId': event_id, 'leagueId': 5})
    # The keepalive comment marks the end of the burst.
    FakeSession.scripts = [burst + [': keepalive']]

    client.connect(run)

    assert calls_of(calls, 'read event', 'read league', 'league insert') == [
        ('read event', 17), ('read league', 5), ('league insert', 5)]
    # Until the league sync runs, the saved cursor stays before the first frame that waits for it.
    assert saved_cursors[0] == 40
    assert saved_cursors[-1] == 43


def test_repeated_frames_of_a_fileless_event_wait_for_one_league_sync(stream, monkeypatch):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    monkeypatch.setattr(sse_client, 'sync_one_event',
                        lambda event: calls.append(('event sync', event['id'])) or
                        sync_events_module.EVENT_NEEDS_LEAGUE_SYNC)
    FakeSession.scripts = [file_frame(41, 17) + file_frame(42, 17) + [': keepalive']]

    client.connect(run)

    assert calls_of(calls, 'event sync', 'league sync') == [('event sync', 17), ('league sync', 1)]


def test_frame_after_league_folders_are_turned_on_is_applied(stream, monkeypatch):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    folders = {'path': None}
    monkeypatch.setattr(sse_client, 'get_league_from_sportarr_api', lambda **kwargs: {'id': 1, **folders})
    FakeSession.scripts = [file_frame(41, 17)]
    client.connect(run)
    folders['path'] = '/sports/1'
    FakeSession.scripts = [file_frame(42, 18)]

    client.connect(run)

    assert calls_of(calls, 'event sync') == [('event sync', 17), ('event sync', 18)]


def test_replayed_frame_dates_the_cursor_by_its_change(stream):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    FakeSession.scripts = [file_frame(41, 17, timestamp='2026-08-10T23:30:45.1234567Z')]

    client.connect(run)

    assert run.current_at == 1786404645


def test_reconnects_back_off_and_log_once(stream, caplog):
    client, calls, _ = stream

    assert [sse_client.reconnect_delay(failures) for failures in range(1, 10)] == [
        5, 10, 20, 40, 80, 160, 300, 300, 300]


def test_frame_that_keeps_failing_is_owed_to_a_full_sync(stream, monkeypatch, caplog):
    client, calls, cursor_file = stream
    client.save_cursor(begin(client, cursor=40))
    client._run = None

    def get_event(**kwargs):
        if kwargs['event_id'] == 17:
            raise RequestsConnectionError('Sportarr returns 500 for this event')
        calls.append(('read event', kwargs['event_id']))
        return sportarr_event(kwargs['event_id'], 1)

    monkeypatch.setattr(sse_client, 'get_event_from_sportarr_api', get_event)
    replay = file_frame(41, 17, leagueId=3) + file_frame(42, 18)

    with caplog.at_level(logging.INFO):
        run_cycles(client, monkeypatch, [replay] * 3 + [[]])

    # The later frame is applied once the failing frame is given up.
    assert ('event sync', 18) in calls
    assert (saved(cursor_file)['lastEventId'], saved(cursor_file)['fullSyncOwed']) == (42, True)
    # The retries back off instead of reconnecting every 5 seconds.
    assert InstantEvent.waits[:2] == [5, 10]
    assert len([record for record in caplog.records
                if record.levelno == logging.INFO and 'cannot reach' in record.getMessage()]) == 1


def test_failing_frame_does_not_refresh_the_cursor_age(stream, monkeypatch):
    client, calls, cursor_file = stream
    client.save_cursor(begin(client, cursor=40))
    old = saved(cursor_file)
    old['savedAt'] -= 1000
    cursor_file.write_text(json.dumps(old))
    client._run = None

    def get_event(**kwargs):
        raise RequestsConnectionError('Sportarr returns 500 for this event')

    monkeypatch.setattr(sse_client, 'get_event_from_sportarr_api', get_event)

    run_cycles(client, monkeypatch, [file_frame(41, 17)])

    assert saved(cursor_file)['savedAt'] == old['savedAt']


@pytest.mark.parametrize('league_known', [True, False], ids=['known-league', 'new-league'])
def test_failed_league_sync_keeps_the_league_waiting(stream, monkeypatch, league_known):
    client, calls, cursor_file = stream
    run = begin(client, cursor=40)
    inserted = []
    monkeypatch.setattr(sse_client, 'league_in_bazarr', lambda league_id: league_known or bool(inserted))
    monkeypatch.setattr(sse_client, 'update_one_league', lambda league_id, action, **kwargs: inserted.append(1))
    monkeypatch.setattr(sse_client, 'sync_one_event', lambda event: sync_events_module.EVENT_NEEDS_LEAGUE_SYNC)
    # Sportarr does not answer the event pages of the league.
    monkeypatch.setattr(sse_client, 'sync_events', lambda league_id: False)
    FakeSession.scripts = [frame(41, {'resourceType': 'event', 'action': 'added', 'eventId': 17}) + [': keepalive']]

    client.connect(run)

    assert 1 in run.pending
    assert saved(cursor_file)['lastEventId'] == 40


def test_league_sync_that_keeps_failing_is_owed_to_a_full_sync(stream, monkeypatch):
    client, calls, cursor_file = stream
    run = begin(client, cursor=40)
    synced = []
    monkeypatch.setattr(sse_client, 'sync_events', lambda league_id: synced.append(league_id) and False)
    client.queue_league_sync(run, 1)
    run.last_event_id = 45

    for _ in range(sse_client.MAX_ATTEMPTS):
        run.flush_due_at = 0
        client.flush_league_syncs(run)

    assert synced == [1, 1, 1]
    assert run.pending == {}
    client.save_cursor(run)
    # The cursor moves past the league only because the debt is saved with it.
    assert (saved(cursor_file)['lastEventId'], saved(cursor_file)['fullSyncOwed']) == (45, True)


def test_failed_league_sync_waits_before_it_runs_again(stream, monkeypatch):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    now = [1000.0]
    monkeypatch.setattr(sse_client.time, 'time', lambda: now[0])
    synced = []
    monkeypatch.setattr(sse_client, 'sync_events', lambda league_id: synced.append(league_id) and False)
    client.queue_league_sync(run, 1)

    client.flush_league_syncs(run)
    client.flush_league_syncs(run)
    assert synced == [1]

    now[0] += sse_client.LEAGUE_RETRY_DELAY + 1
    client.flush_league_syncs(run)
    assert synced == [1, 1]


@pytest.mark.parametrize('league', [{'id': 1, 'path': None}, {'id': 1, 'path': '/sports/1', 'unmonitored': 1}],
                         ids=['no-folder', 'unmonitored'])
def test_league_sync_from_the_stream_leaves_a_league_the_full_sync_skips(stream, monkeypatch, league):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    monkeypatch.setattr(sse_client, 'get_league_from_sportarr_api', lambda **kwargs: league)
    monkeypatch.setattr(sse_client, 'league_left_unmonitored', lambda league_id: 'unmonitored' in league)
    client.queue_league_sync(run, 1)

    client.flush_league_syncs(run)

    assert ('league sync', 1) not in calls
    assert run.pending == {}


def test_full_sync_request_matches_the_scheduled_one(monkeypatch):
    started = []
    monkeypatch.setattr(sync_leagues, 'Thread', lambda target, kwargs, daemon: type('T', (), {
        'start': lambda self: started.append((target, kwargs))})())

    sync_leagues.queue_full_sync()

    # The jobs queue drops a request whose arguments match a queued or running job.
    assert started == [(sync_leagues.update_leagues, {'wait_for_completion': True})]


def test_keepalive_queues_nothing_while_a_full_sync_runs(stream, monkeypatch):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    run.owed_at = time.monotonic()
    monkeypatch.setattr(sse_client, 'full_sync_queued_or_running', lambda: True)
    FakeSession.scripts = [[': keepalive'] * 5]

    client.connect(run)

    assert ('full sync',) not in calls


def test_full_sync_that_cannot_complete_is_left_to_the_scheduler(stream, monkeypatch, caplog):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    monkeypatch.setattr(sse_client.sync_state, 'last_incomplete_sync_reason',
                        'Sportarr did not return the events of UFC.')
    with caplog.at_level(logging.INFO):
        client.owe_full_sync(run)
        # The queued sync ran after the debt and could not read every league.
        monkeypatch.setattr(sse_client.sync_state, 'last_sync_started_at', time.monotonic())
        for _ in range(3):
            client.settle_full_sync(run)

    assert calls.count(('full sync',)) == 1
    assert run.owed_at is not None
    assert [record.getMessage() for record in caplog.records if 'cannot finish' in record.getMessage()] == [
        'BAZARR cannot finish a full league sync. Sportarr did not return the events of UFC. '
        'The scheduled sync tries again.']


def test_full_sync_debt_survives_a_restart_until_a_later_sync_completes(stream, monkeypatch):
    client, calls, cursor_file = stream
    client.owe_full_sync(begin(client, cursor=40))
    assert saved(cursor_file)['fullSyncOwed'] is True

    run = begin(client)
    debt = run.owed_at
    assert debt is not None
    # A sync that started before the debt does not cover it.
    monkeypatch.setattr(sse_client.sync_state, 'last_complete_sync_started_at', debt - 1)
    client.settle_full_sync(run)
    assert saved(cursor_file)['fullSyncOwed'] is True

    monkeypatch.setattr(sse_client.sync_state, 'last_complete_sync_started_at', debt + 1)
    client.settle_full_sync(run)
    assert saved(cursor_file)['fullSyncOwed'] is False


def test_saved_debt_starts_on_the_clock_of_the_new_run(stream, monkeypatch):
    client, calls, _ = stream
    client.owe_full_sync(begin(client, cursor=41))
    monkeypatch.setattr(sse_client.time, 'monotonic', lambda: 50.0)

    assert begin(client).owed_at == 50.0


def test_settled_debt_is_written_even_without_a_cursor(stream, monkeypatch):
    client, calls, cursor_file = stream
    run = begin(client)
    client.owe_full_sync(run)
    monkeypatch.setattr(sse_client.sync_state, 'last_complete_sync_started_at', time.monotonic() + 1)

    client.settle_full_sync(run)

    assert saved(cursor_file)['fullSyncOwed'] is False


def test_newer_need_moves_the_debt_forward(stream, monkeypatch):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    clock = [100.0]
    monkeypatch.setattr(sse_client.time, 'monotonic', lambda: clock[0])
    client.owe_full_sync(run)
    clock[0] = 200.0
    monkeypatch.setattr(sse_client, 'league_in_bazarr', lambda league_id: False)
    monkeypatch.setattr(sse_client, 'update_one_league',
                        lambda league_id, action, **kwargs: kwargs['request_full_sync']())

    client.sync_league(run, 7)

    # A sync that started at 150 read the league list before the new league existed.
    assert run.owed_at == 200.0


def test_cursor_writes_use_their_own_temporary_file(stream, monkeypatch):
    client, calls, _ = stream
    run = begin(client, cursor=41)
    sources = []
    replace = sse_client.os.replace
    monkeypatch.setattr(sse_client.os, 'replace', lambda source, target: sources.append(source) or
                        replace(source, target))

    client.save_cursor(run)
    client.save_cursor(run)

    assert len(set(sources)) == 2


def test_old_reader_cannot_write_the_cursor_after_a_restart(stream, monkeypatch):
    client, calls, cursor_file = stream
    old = begin(client, cursor=40)
    client.save_cursor(old)

    def restart_during_dispatch(event):
        # A settings save restarts the client while this frame is applied.
        begin(client, cursor=40)

    monkeypatch.setattr(sse_client, 'sync_one_event', restart_during_dispatch)
    FakeSession.scripts = [file_frame(41, 17) + [': keepalive']]

    client.connect(old)

    assert saved(cursor_file)['lastEventId'] == 40
    assert client._run.last_event_id == 40


def test_stop_after_a_new_api_key_saves_under_the_old_connection(stream, monkeypatch):
    client, calls, _ = stream
    begin(client, cursor=41)
    client.connected = True
    # The settings save writes the new key before it restarts the client.
    monkeypatch.setattr(sse_client.settings.sportarr, 'apikey', 'key-2')

    client.stop()

    assert not client.load_cursor(sse_client._Run())


def test_connect_and_disconnect_update_the_badge(stream):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    FakeSession.scripts = [[]]

    client.connect(run)

    assert calls_of(calls, 'badge') == [('badge', 'badges'), ('badge', 'badges')]
    assert not client.connected


def test_no_signalr_keeps_the_stream_off(stream, monkeypatch):
    client, calls, _ = stream
    started = []
    monkeypatch.setattr(sse_client.args, 'no_signalr', True)
    monkeypatch.setattr(sse_client, 'Thread', lambda target, daemon: type('T', (), {
        'start': lambda self: started.append(target)})())

    client.start()
    client.restart()

    assert FakeSession.urls == []
    assert started == []


def test_badge_reports_off_under_no_signalr(api_client, api_key, monkeypatch):
    from api.badges import badges

    monkeypatch.setattr(badges.args, 'no_signalr', True)

    response = api_client.get('/api/badges', headers={'X-API-KEY': api_key})

    assert response.json['sportarr_sse'] == response.json['sonarr_signalr'] == 'OFF'


def test_stream_frame_writes_the_event_rows(sports_db, stream, monkeypatch):  # noqa: F811
    client, calls, _ = stream
    monkeypatch.setattr(sse_client, 'sync_one_event', sync_events_module.sync_one_event)
    add_league(sports_db, 1)
    monkeypatch.setattr(sse_client, 'get_event_from_sportarr_api', lambda **kwargs: sportarr_event(17, 1, (1, 2)))
    run = begin(client, cursor=40)
    FakeSession.scripts = [file_frame(41, 17)]

    client.connect(run)

    assert sports_db.execute(db.select(db.TableSportsEvents.sportarrEventId, db.TableSportsEvents.partNumber)
                             .order_by(db.TableSportsEvents.partNumber)).all() == [(17, 1), (17, 2)]
    assert not calls_of(calls, 'league sync')


def test_stream_frame_removes_a_part_that_lost_its_file(sports_db, stream, monkeypatch):  # noqa: F811
    client, calls, _ = stream
    monkeypatch.setattr(sse_client, 'sync_one_event', sync_events_module.sync_one_event)
    monkeypatch.setattr(sse_client, 'delete_event_rows', sync_events_module.delete_event_rows)
    monkeypatch.setattr(sse_client, 'database', sports_db)
    add_league(sports_db, 1)
    add_event(sports_db, 1, 1, 17, part_number=1)
    add_event(sports_db, 2, 1, 17, part_number=2)
    add_event(sports_db, 3, 1, 18)
    monkeypatch.setattr(sse_client, 'get_event_from_sportarr_api',
                        lambda **kwargs: sportarr_event(17, 1, (1,)) if kwargs['event_id'] == 17 else None)
    run = begin(client, cursor=40)
    FakeSession.scripts = [file_frame(41, 17, action='removed')
                           + frame(42, {'resourceType': 'event', 'action': 'removed', 'eventId': 18})]

    client.connect(run)

    assert counts(sports_db)['events'] == [1]
    assert not calls_of(calls, 'league sync')


def test_league_monitored_again_in_sportarr_is_synced_from_the_stream(stream, monkeypatch):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    # Bazarr still holds the league as unmonitored, and Sportarr monitors it now.
    monkeypatch.setattr(sse_client, 'league_left_unmonitored', lambda league_id: True)
    monkeypatch.setattr(sse_client, 'get_league_from_sportarr_api',
                        lambda **kwargs: {'id': 1, 'path': '/sports/1', 'monitored': True})
    client.queue_league_sync(run, 1)

    client.flush_league_syncs(run)

    assert ('league sync', 1) in calls


def test_burst_of_skipped_frames_writes_and_logs_the_debt_once(stream, monkeypatch, caplog):
    client, calls, cursor_file = stream
    run = begin(client, cursor=40)
    writes = []
    replace = sse_client.os.replace
    monkeypatch.setattr(sse_client.os, 'replace', lambda source, target: writes.append(target) or
                        replace(source, target))

    def locked(event):
        raise RuntimeError('database is locked')

    monkeypatch.setattr(sse_client, 'sync_one_event', locked)
    FakeSession.scripts = [file_frame(41, 17) + file_frame(42, 18) + file_frame(43, 19)]

    with caplog.at_level(logging.INFO):
        client.connect(run)

    assert len([record for record in caplog.records if record.levelno == logging.INFO and
                'keeps a full league sync owed' in record.getMessage()]) == 1
    # One traceback for the burst, not one for each frame.
    assert len([record for record in caplog.records if record.levelno >= logging.ERROR and record.exc_info]) == 1
    # The debt is written once, and the cursor once more as the connection ends.
    assert len(writes) == 2
    assert saved(cursor_file)['fullSyncOwed'] is True
    assert run.last_event_id == 43


def test_failure_after_a_good_frame_shows_its_traceback_while_a_debt_is_owed(stream, monkeypatch, caplog):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    # A debt from an earlier run must not hide new failures.
    run.owed_at = sse_client.time.monotonic()

    def apply(event):
        if event['id'] in (17, 19):
            raise RuntimeError('database is locked')
        return sync_events_module.EVENT_SYNCED

    monkeypatch.setattr(sse_client, 'sync_one_event', apply)
    FakeSession.scripts = [file_frame(41, 17) + file_frame(42, 18) + file_frame(43, 19)]

    with caplog.at_level(logging.INFO):
        client.connect(run)

    # Frame 42 applies, so the failure of frame 43 is new and shows its traceback.
    assert len([record for record in caplog.records if record.levelno >= logging.ERROR and record.exc_info]) == 2
    assert run.last_event_id == 43


def test_stream_league_sync_stores_the_monitored_flag_from_sportarr(sports_db, stream, monkeypatch):  # noqa: F811
    client, calls, _ = stream
    add_league(sports_db, 1)
    sports_db.execute(db.update(db.TableSportsLeagues).values(monitored='False'))
    monkeypatch.setattr(sse_client.settings.sportarr, 'sync_only_monitored_leagues', True)
    monkeypatch.setattr(sse_client, 'league_in_bazarr', sync_events_module.league_in_bazarr)
    monkeypatch.setattr(sse_client, 'league_left_unmonitored', sync_events_module.league_left_unmonitored)
    monkeypatch.setattr(sse_client, 'update_one_league', sync_leagues.update_one_league)
    # The user monitors the league again in Sportarr.
    monkeypatch.setattr(sse_client, 'get_league_from_sportarr_api',
                        lambda **kwargs: sportarr_league(1, external_id=None))
    run = begin(client, cursor=40)
    client.queue_league_sync(run, 1)

    client.flush_league_syncs(run)

    # The row follows Sportarr, so later frames are not handed to a league sync again.
    assert sports_db.execute(db.select(db.TableSportsLeagues.monitored)).scalar_one() == 'True'
    assert ('league sync', 1) in calls


@pytest.mark.parametrize('change', ['stop', 'sportarr off'])
def test_stop_while_start_reads_the_cursor_keeps_the_client_stopped(stream, monkeypatch, change):
    client, calls, _ = stream
    read_cursor = client.load_cursor

    def load_cursor_then_change(run):
        read_cursor(run)
        if change == 'stop':
            client.stop()
        else:
            monkeypatch.setattr(sse_client.settings.general, 'use_sportarr', False)

    monkeypatch.setattr(client, 'load_cursor', load_cursor_then_change)

    # A start that ran anyway would connect, and this script would end it.
    run_cycles(client, monkeypatch, [[]])

    assert FakeSession.urls == []
    assert client._run is None


@pytest.mark.parametrize('data', [
    pytest.param('not json', id='invalid JSON'),
    pytest.param('[17]', id='not an object'),
    pytest.param(json.dumps({'resourceType': 'file', 'action': 'imported', 'eventId': '17'}), id='no event id'),
])
def test_unreadable_frame_is_owed_to_a_full_sync(stream, data, caplog):
    client, calls, cursor_file = stream
    run = begin(client, cursor=40)
    FakeSession.scripts = [['id: 41', 'event: file.imported', f'data: {data}', '']]

    client.connect(run)

    # The stream cannot send the change again, so the cursor moves on and the debt covers it.
    assert run.last_event_id == 41
    assert calls_of(calls, 'read event', 'event sync') == []
    assert ('full sync',) in calls
    assert saved(cursor_file)['fullSyncOwed'] is True
    assert 'could not read Sportarr stream frame 41' in caplog.text


def test_frame_of_another_resource_moves_the_cursor_without_a_debt(stream):
    client, calls, cursor_file = stream
    run = begin(client, cursor=40)
    FakeSession.scripts = [frame(41, {'resourceType': 'league', 'action': 'updated', 'leagueId': 3})]

    client.connect(run)

    assert run.last_event_id == 41
    assert ('full sync',) not in calls
    assert saved(cursor_file)['fullSyncOwed'] is False


@pytest.mark.parametrize('reason', ['cursor ahead', 'too far behind', 'a reason Sportarr adds later'])
def test_resync_takes_a_lower_last_id_and_owes_a_full_sync_for_any_reason(stream, caplog, reason):
    client, calls, cursor_file = stream
    run = begin(client, cursor=500)
    FakeSession.scripts = [frame(None, {'reason': reason, 'lastId': 12}, name='stream.resync'), []]

    with caplog.at_level(logging.INFO):
        client.connect(run)

    # Sportarr goes live after lastId, even when its ids went back, so a higher cursor would never hear a change.
    assert (saved(cursor_file)['lastEventId'], saved(cursor_file)['fullSyncOwed']) == (12, True)
    assert ('full sync',) in calls
    assert reason in caplog.text
    client.connect(run)
    assert FakeSession.urls[-1].endswith('&since=12')


def test_resync_to_zero_reconnects_without_a_cursor(stream):
    client, calls, cursor_file = stream
    run = begin(client, cursor=500)
    FakeSession.scripts = [frame(None, {'reason': 'cursor ahead', 'lastId': 0}, name='stream.resync'), []]

    client.connect(run)
    client.connect(run)

    assert run.last_event_id is None
    assert '&since=' not in FakeSession.urls[-1]


def test_failed_cursor_save_warns_once_and_keeps_trying(stream, monkeypatch, tmp_path, caplog):
    client, calls, cursor_file = stream
    run = begin(client, cursor=41)
    monkeypatch.setattr(sse_client, 'cursor_file_path', lambda: str(tmp_path / 'missing' / 'sportarr_stream.json'))

    with caplog.at_level(logging.DEBUG):
        client.save_cursor(run)
        client.save_cursor(run)

    assert [record.levelno for record in caplog.records if 'could not save' in record.getMessage()] == [
        logging.WARNING, logging.DEBUG]
    # The next keepalive writes it again.
    assert run.dirty is True

    caplog.clear()
    monkeypatch.setattr(sse_client, 'cursor_file_path', lambda: str(cursor_file))
    with caplog.at_level(logging.INFO):
        client.save_cursor(run)

    assert saved(cursor_file)['lastEventId'] == 41
    assert 'saved the Sportarr event stream cursor again' in caplog.text


def test_event_skipped_while_its_old_league_waits_syncs_after_that_league_sync(stream, monkeypatch,
                                                                              sports_db):  # noqa: F811
    client, calls, _ = stream
    monkeypatch.setattr(sse_client, 'database', sports_db)
    add_league(sports_db, 1)
    add_league(sports_db, 2)
    add_event(sports_db, 1, 2, 17)
    monkeypatch.setattr(sse_client, 'sync_events', lambda league_id: calls.append(('league sync', league_id)) or True)
    # Sportarr moved event 17 to league 2. The frame still names league 1, which waits for a sync.
    monkeypatch.setattr(sse_client, 'get_event_from_sportarr_api',
                        lambda **kwargs: calls.append(('read event', kwargs['event_id'])) or sportarr_event(17, 2))
    run = begin(client, cursor=40)
    client.queue_league_sync(run, 1)
    client.handle_frame(run, '41', None, json.dumps(
        {'resourceType': 'event', 'action': 'updated', 'eventId': 17, 'leagueId': 1}))
    assert calls_of(calls, 'event sync') == []

    run.pending[1]['queued'] = 0
    client.flush_league_syncs(run)

    assert calls_of(calls, 'league sync', 'event sync') == [('league sync', 1), ('event sync', 17)]
    assert run.pending == {}


def test_frame_waits_for_a_league_sync_while_the_full_sync_holds_the_rows(stream, monkeypatch, held_writer):
    client, calls, _ = stream
    monkeypatch.setattr(sse_client.sync_state, 'STREAM_WRITE_WAIT', 0.1)
    run = begin(client, cursor=40)

    client.handle_frame(run, '41', None, json.dumps({'resourceType': 'file', 'action': 'imported', 'eventId': 17}))

    # The league sync that waits covers the event, and the saved cursor stays before the frame.
    assert calls_of(calls, 'event sync') == []
    assert list(run.pending) == [1]
    assert run.pending_cursor == 40


def wait_until_free():
    deadline = time.monotonic() + 5
    while sse_client.sync_state.busy() and time.monotonic() < deadline:
        time.sleep(0.01)


def test_delete_held_back_by_the_full_sync_runs_after_the_league_sync(stream, monkeypatch, held_writer):
    client, calls, _ = stream
    monkeypatch.setattr(sse_client.sync_state, 'STREAM_WRITE_WAIT', 0.1)
    monkeypatch.setattr(sse_client, 'get_event_from_sportarr_api',
                        lambda **kwargs: calls.append(('read event', kwargs['event_id'])))
    monkeypatch.setattr(client, 'events_with_rows', lambda event_ids: set(event_ids))
    # The stream leaves the league alone, as the full sync does for an unmonitored league.
    monkeypatch.setattr(sse_client, 'league_left_unmonitored', lambda league_id: True)
    monkeypatch.setattr(sse_client, 'get_league_from_sportarr_api',
                        lambda **kwargs: {'id': kwargs['league_id'], 'path': '/sports/1', 'monitored': False})
    run = begin(client, cursor=40)

    client.handle_frame(run, '41', None, json.dumps(
        {'resourceType': 'event', 'action': 'removed', 'eventId': 17, 'leagueId': 1}))
    assert calls_of(calls, 'delete event') == []
    held_writer.set()
    wait_until_free()
    run.pending[1]['queued'] = 0
    client.flush_league_syncs(run)

    assert calls_of(calls, 'delete event') == [('delete event', 17)]
    assert run.pending == {}


def test_league_sync_waits_while_the_full_sync_holds_the_rows_without_using_an_attempt(stream, held_writer):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    client.queue_league_sync(run, 1)
    run.pending[1]['queued'] = 0

    client.flush_league_syncs(run)

    assert calls_of(calls, 'league sync') == []
    assert run.pending[1]['attempts'] == 0
    assert ('full sync',) not in calls


def test_held_back_event_waits_for_a_league_sync_while_the_rows_are_held(stream, monkeypatch, held_writer):
    client, calls, _ = stream
    monkeypatch.setattr(sse_client.sync_state, 'STREAM_WRITE_WAIT', 0.1)
    monkeypatch.setattr(sse_client, 'get_event_from_sportarr_api', lambda **kwargs: sportarr_event(17, 2))
    monkeypatch.setattr(client, 'events_with_rows', lambda event_ids: set(event_ids))
    run = begin(client, cursor=40)

    assert client.sync_held_back_events(run, 1, {17}) == ({2: {17}}, set())
    assert calls_of(calls, 'event sync') == []
    assert ('full sync',) not in calls


def test_failed_read_after_a_league_sync_owes_a_full_sync(stream, monkeypatch):
    client, calls, cursor_file = stream
    monkeypatch.setattr(sse_client, 'sync_events', lambda league_id: True)

    def locked(event_ids):
        raise OperationalError('SELECT', {}, Exception('database is locked'))

    monkeypatch.setattr(client, 'events_with_rows', locked)
    run = begin(client, cursor=40)
    client.queue_league_sync(run, 1)
    run.pending[1]['events'].add(17)
    run.last_event_id = 41
    run.pending[1]['queued'] = 0

    client.flush_league_syncs(run)

    assert ('full sync',) in calls
    assert saved(cursor_file)['fullSyncOwed'] is True


def test_stop_during_a_flush_saves_the_cursor_before_the_held_frames(stream, monkeypatch):
    client, calls, cursor_file = stream
    monkeypatch.setattr(sse_client, 'sync_events', lambda league_id: True)
    run = begin(client, cursor=40)
    client.queue_league_sync(run, 1)
    run.last_event_id = 41

    def stop_now(this_run, league_id, event_ids):
        # stop() saves the cursor from another thread while the flush runs.
        client.save_cursor(this_run, final=True)
        return {}, set()

    monkeypatch.setattr(client, 'sync_held_back_events', stop_now)
    run.pending[1]['queued'] = 0

    client.flush_league_syncs(run)

    assert saved(cursor_file)['lastEventId'] == 40


def test_resync_records_the_debt_before_it_moves_the_cursor(stream, monkeypatch):
    client, calls, _ = stream
    run = begin(client, cursor=500)
    cursors = []
    owe_full_sync = client.owe_full_sync
    monkeypatch.setattr(client, 'owe_full_sync', lambda this_run, reason=None: cursors.append(
        this_run.last_event_id) or owe_full_sync(this_run, reason))

    client.handle_resync(run, json.dumps({'reason': 'too far behind', 'lastId': 12}))

    assert cursors == [500]
    assert run.last_event_id == 12


def test_keepalive_keeps_the_cursor_age_while_frames_wait(stream):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    client.queue_league_sync(run, 1)
    run.flush_due_at = time.time() + 600
    an_hour_ago = time.time() - 3600
    run.current_at = an_hour_ago

    client.read_frames(FakeResponse([': keepalive']), run)

    # The frames that wait are not handled yet, so the cursor is as old as before.
    assert run.current_at == an_hour_ago


def test_full_sync_and_stream_league_sync_never_write_at_once(stream, monkeypatch, sports_db):  # noqa: F811
    client, calls, _ = stream
    guard = threading.Lock()
    writing_now = []
    most_at_once = []
    written = []

    def write(league_id, *args):
        with guard:
            writing_now.append(league_id)
            most_at_once.append(len(writing_now))
        time.sleep(0.05)
        with guard:
            writing_now.remove(league_id)
            written.append(league_id)
        return True

    # The test session belongs to the main thread, so neither thread reads the database.
    monkeypatch.setattr(sync_leagues, 'database', type('NoRows', (), {
        'execute': staticmethod(lambda *args, **kwargs: type('Rows', (), {'all': staticmethod(lambda: [])})())})())
    monkeypatch.setattr(sync_leagues, 'repair_stranded_child_rows', lambda: None)
    monkeypatch.setattr(sync_events_module, '_write_league_events', write)
    monkeypatch.setattr(sync_events_module, '_where_unlisted_events_went', lambda league_id, events: ({}, {}))
    monkeypatch.setattr(sync_events_module, 'get_events_from_sportarr_api', lambda **kwargs: [])
    monkeypatch.setattr(sync_events_module, 'league_in_bazarr', lambda league_id: True)
    monkeypatch.setattr(sync_leagues, 'league_in_bazarr', lambda league_id: True)
    monkeypatch.setattr(sync_leagues, 'update_one_league', lambda *args, **kwargs: None)
    monkeypatch.setattr(sync_leagues, 'sync_events', sync_events_module.sync_events)
    monkeypatch.setattr(sync_leagues, 'get_leagues_from_sportarr_api',
                        lambda **kwargs: [sportarr_league(1), sportarr_league(2)])
    monkeypatch.setattr(sse_client, 'sync_events', sync_events_module.sync_events)
    run = begin(client, cursor=40)
    for league_id in (3, 4):
        client.queue_league_sync(run, league_id)
        run.pending[league_id]['queued'] = 0

    def stream_side():
        deadline = time.monotonic() + 10
        while run.pending and time.monotonic() < deadline:
            run.flush_due_at = 0
            client.flush_league_syncs(run)
            time.sleep(0.01)

    threads = [threading.Thread(target=sync_leagues.update_leagues, kwargs={'job_id': 1}),
               threading.Thread(target=stream_side)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(15)

    assert not any(thread.is_alive() for thread in threads)
    assert sorted(written) == [1, 2, 3, 4]
    assert max(most_at_once) == 1


def test_cursor_stays_unset_while_frames_wait_on_a_run_without_one(stream):
    client, calls, cursor_file = stream
    run = begin(client)
    client.queue_league_sync(run, 1)
    run.last_event_id = 41
    client.queue_league_sync(run, 2)
    run.dirty = True

    client.save_cursor(run)

    # The frames that wait came before any saved cursor, so none is saved.
    assert saved(cursor_file)['lastEventId'] is None


@pytest.mark.parametrize('frame_league', [1, None], ids=['event-frame', 'file-frame'])
def test_frame_for_a_league_that_a_sync_reads_waits_for_that_sync_to_end(stream, monkeypatch, frame_league):
    client, calls, _ = stream
    monkeypatch.setattr(sse_client, 'sync_events', lambda league_id: calls.append(('league sync', league_id)) or True)
    run = begin(client, cursor=40)
    payload = {'resourceType': 'event', 'action': 'updated', 'eventId': 17}
    if frame_league:
        payload['leagueId'] = frame_league

    with sse_client.sync_state.syncing_league(1):
        client.handle_frame(run, '41', None, json.dumps(payload))
        run.pending[1]['queued'] = 0
        client.flush_league_syncs(run)
        # The sync writes what it read before the frame, so the frame waits.
        assert calls_of(calls, 'event sync', 'league sync') == []

    client.flush_league_syncs(run)

    # The change is read again after the sync, so the newest state wins. The sync covered the rest of the league.
    assert calls_of(calls, 'event sync', 'league sync') == [('event sync', 17)]
    assert run.pending == {}
    assert run.pending_cursor is None


def test_every_change_to_a_league_that_a_sync_reads_is_synced_after_it(stream):
    client, calls, _ = stream
    run = begin(client, cursor=40)

    with sse_client.sync_state.syncing_league(1):
        for frame_id, payload in ((41, {'resourceType': 'event', 'action': 'updated', 'eventId': 17, 'leagueId': 1}),
                                  (42, {'resourceType': 'event', 'action': 'updated', 'eventId': 18, 'leagueId': 1}),
                                  (43, {'resourceType': 'file', 'action': 'imported', 'eventId': 19})):
            client.handle_frame(run, str(frame_id), None, json.dumps(payload))
        assert calls_of(calls, 'event sync') == []
    run.pending[1]['queued'] = 0
    client.flush_league_syncs(run)

    assert sorted(calls_of(calls, 'event sync')) == [('event sync', 17), ('event sync', 18), ('event sync', 19)]
    assert run.pending == {}


def test_held_change_waits_again_when_its_event_moved_to_a_league_a_sync_reads(stream, monkeypatch):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    client.hold_for_league_sync(run, 1, 17)
    monkeypatch.setattr(sse_client, 'get_event_from_sportarr_api', lambda **kwargs: sportarr_event(17, 2))

    with sse_client.sync_state.syncing_league(2):
        run.pending[1]['queued'] = 0
        client.flush_league_syncs(run)

        assert calls_of(calls, 'event sync') == []
        assert run.pending[2]['resync'] == {17}
        assert run.pending_cursor == 40


def test_change_held_again_during_a_flush_stays_held(stream, monkeypatch):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    client.hold_for_league_sync(run, 1, 17)
    run.last_event_id = 45

    def read(**kwargs):
        if kwargs['event_id'] == 17:
            # Another sync of league 1 starts while the flush reads, and a change to event 99 is held.
            client.hold_for_league_sync(run, 1, 99)
        return sportarr_event(kwargs['event_id'], 1)

    monkeypatch.setattr(sse_client, 'get_event_from_sportarr_api', read)
    run.pending[1]['queued'] = 0

    client.flush_league_syncs(run)

    assert calls_of(calls, 'event sync') == [('event sync', 17)]
    assert run.pending[1]['resync'] == {99}
    assert run.pending_cursor == 40


def test_requeue_keeps_the_attempts_so_a_full_sync_takes_over(stream, monkeypatch):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    client.hold_for_league_sync(run, 1, 17)
    run.pending[1]['hops'] = sse_client.MAX_ATTEMPTS - 1
    monkeypatch.setattr(sse_client, 'get_event_from_sportarr_api', lambda **kwargs: sportarr_event(17, 2))
    monkeypatch.setattr(sse_client, 'sync_one_event', lambda event: sync_events_module.EVENT_NEEDS_LEAGUE_SYNC)
    run.pending[1]['queued'] = 0

    client.flush_league_syncs(run)

    assert run.pending == {}
    assert ('full sync',) in calls


def test_frame_does_not_refresh_the_cursor_age_while_frames_wait(stream):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    client.queue_league_sync(run, 5)
    an_hour_ago = time.time() - 3600
    run.current_at = an_hour_ago

    client.handle_frame(run, '41', None, json.dumps({'resourceType': 'file', 'action': 'imported', 'eventId': 17}))

    assert calls_of(calls, 'event sync') == [('event sync', 17)]
    assert run.current_at == an_hour_ago


def test_stopped_run_writes_no_more_held_changes(stream, monkeypatch):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    for event_id in (17, 18):
        client.hold_for_league_sync(run, 1, event_id)

    def read(**kwargs):
        # restart() stops this run while it reads.
        run.stop.set()
        return sportarr_event(kwargs['event_id'], 1)

    monkeypatch.setattr(sse_client, 'get_event_from_sportarr_api', read)
    run.pending[1]['queued'] = 0

    client.flush_league_syncs(run)

    assert calls_of(calls, 'event sync') == []
    assert run.pending[1]['resync'] == {17, 18}


def test_league_sync_that_starts_after_the_check_reads_the_new_change(stream, monkeypatch):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    league_that_syncs = client.league_that_syncs
    markers = ExitStack()

    def check_then_sync_starts(*args):
        result = league_that_syncs(*args)
        # The sync starts after the frame arrived, so its read already holds the change.
        markers.enter_context(sse_client.sync_state.syncing_league(1))
        return result

    monkeypatch.setattr(client, 'league_that_syncs', check_then_sync_starts)
    try:
        client.handle_frame(run, '41', None, json.dumps({'resourceType': 'file', 'action': 'imported', 'eventId': 17}))
    finally:
        markers.close()

    assert calls_of(calls, 'event sync') == [('event sync', 17)]


def test_change_held_again_in_the_same_league_during_a_flush_stays_held(stream, monkeypatch):
    client, calls, _ = stream
    run = begin(client, cursor=40)
    client.hold_for_league_sync(run, 1, 17)
    markers = ExitStack()

    def read(**kwargs):
        # Another sync of league 1 starts while the flush reads event 17.
        markers.enter_context(sse_client.sync_state.syncing_league(1))
        return sportarr_event(kwargs['event_id'], 1)

    monkeypatch.setattr(sse_client, 'get_event_from_sportarr_api', read)
    run.pending[1]['queued'] = 0
    try:
        client.flush_league_syncs(run)
    finally:
        markers.close()

    assert calls_of(calls, 'event sync') == []
    assert run.pending[1]['resync'] == {17}
    assert run.pending_cursor == 40


def test_league_sync_retries_do_not_count_as_hops(stream, monkeypatch):
    client, calls, _ = stream
    monkeypatch.setattr(sse_client, 'sync_events', lambda league_id: True)
    monkeypatch.setattr(sse_client, 'get_event_from_sportarr_api', lambda **kwargs: sportarr_event(17, 2))
    monkeypatch.setattr(sse_client, 'sync_one_event', lambda event: sync_events_module.EVENT_NEEDS_LEAGUE_SYNC)
    monkeypatch.setattr(client, 'events_with_rows', lambda event_ids: set(event_ids))
    run = begin(client, cursor=40)
    client.queue_league_sync(run, 1)
    run.pending[1]['events'].add(17)
    # Two earlier tries of league 1 failed, and this one works.
    run.pending[1]['attempts'] = sse_client.MAX_ATTEMPTS - 1
    run.pending[1]['queued'] = 0

    client.flush_league_syncs(run)

    assert ('full sync',) not in calls
    assert run.pending[2]['events'] == {17}


def test_stopped_run_writes_nothing_after_it_waited_for_the_rows(stream, monkeypatch):
    client, calls, _ = stream
    monkeypatch.setattr(sse_client.sync_state, 'STREAM_WRITE_WAIT', 10)
    run = begin(client, cursor=40)
    holding, release = threading.Event(), threading.Event()

    def hold():
        with sse_client.sync_state.writing():
            holding.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    assert holding.wait(5)
    FakeSession.scripts = [file_frame(41, 17)]
    reader = threading.Thread(target=client.connect, args=(run,))
    reader.start()
    deadline = time.monotonic() + 5
    while ('read event', 17) not in calls and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.1)

    # A restart stops this run while it waits for the rows.
    client.stop()
    release.set()
    holder.join(5)
    reader.join(15)

    assert not holder.is_alive() and not reader.is_alive()
    assert calls_of(calls, 'event sync') == []


def test_league_handed_to_a_full_sync_releases_its_held_events(stream, monkeypatch):
    client, calls, _ = stream
    monkeypatch.setattr(sse_client.sync_state, '_held_by_stream', {})
    monkeypatch.setattr(client, 'sync_league', lambda run, league_id: False)
    run = begin(client, cursor=40)
    client.hold_for_league_sync(run, 1, 17)
    client.queue_league_sync(run, 1)
    run.pending[1]['attempts'] = sse_client.MAX_ATTEMPTS - 1
    run.pending[1]['queued'] = 0

    client.flush_league_syncs(run)

    # The full sync that pays the debt may delete the rows of event 17 again.
    assert ('full sync',) in calls
    assert sse_client.sync_state.stream_held_events(1) == set()


def test_stopped_run_holds_no_change_for_the_league_syncs(stream, monkeypatch):
    client, calls, _ = stream
    monkeypatch.setattr(sse_client.sync_state, '_held_by_stream', {})
    run = begin(client, cursor=40)
    client.stop()

    client.hold_for_league_sync(run, 1, 17)

    assert sse_client.sync_state.stream_held_events(1) == set()


def test_stopped_run_still_keeps_the_saved_cursor_before_a_change_it_could_not_hold(stream):
    client, calls, cursor_file = stream
    run = begin(client, cursor=40)
    client.stop()

    client.hold_for_league_sync(run, 1, 17)
    run.last_event_id = 41
    client.save_cursor(run, final=True)

    assert saved(cursor_file)['lastEventId'] == 40


def test_stopped_run_leaves_the_holds_of_the_next_run_alone(stream, monkeypatch):
    client, calls, _ = stream
    monkeypatch.setattr(sse_client.sync_state, '_held_by_stream', {})
    run = begin(client, cursor=40)
    client.hold_for_league_sync(run, 1, 17)
    client.queue_league_sync(run, 1)
    run.pending[1]['attempts'] = sse_client.MAX_ATTEMPTS - 1
    run.pending[1]['queued'] = 0

    def stopped_during_the_sync(this_run, league_id):
        client.stop()
        # The next run holds a change to event 17 too.
        sse_client.sync_state.hold_stream_event(1, 17)
        return False

    monkeypatch.setattr(client, 'sync_league', stopped_during_the_sync)

    client.flush_league_syncs(run)

    assert sse_client.sync_state.stream_held_events(1) == {17}


def test_change_added_to_a_held_league_is_kept_from_league_sync_deletes(stream, monkeypatch):
    client, calls, _ = stream
    monkeypatch.setattr(sse_client.sync_state, '_held_by_stream', {})
    run = begin(client, cursor=40)
    client.hold_for_league_sync(run, 1, 17)

    client.handle_frame(run, '41', None, json.dumps(
        {'resourceType': 'event', 'action': 'updated', 'eventId': 18, 'leagueId': 1}))

    assert sse_client.sync_state.stream_held_events(1) == {17, 18}


def test_stream_league_sync_reads_the_tags_before_it_holds_the_rows(stream, monkeypatch):
    client, calls, _ = stream
    held = []
    monkeypatch.setattr(sse_client, 'get_tags', lambda: held.append(sse_client.sync_state.busy()) or [])
    monkeypatch.setattr(sse_client, 'update_one_league', lambda league_id, action, **kwargs: calls.append(
        ('league insert', league_id, 'tagsDict' in kwargs)))
    monkeypatch.setattr(sse_client, 'sync_events', lambda league_id: True)
    run = begin(client, cursor=40)

    assert client.sync_league(run, 3) is True

    assert held == [False]
    assert calls_of(calls, 'league insert') == [('league insert', 3, True)]


def test_stopped_run_registers_no_hold_for_a_frame_of_a_held_league(stream, monkeypatch):
    client, calls, _ = stream
    monkeypatch.setattr(sse_client.sync_state, '_held_by_stream', {})
    run = begin(client, cursor=40)
    client.hold_for_league_sync(run, 1, 17)
    client.stop()

    client.handle_frame(run, '41', None, json.dumps(
        {'resourceType': 'event', 'action': 'updated', 'eventId': 18, 'leagueId': 1}))

    assert sse_client.sync_state.stream_held_events(1) == set()


def test_resync_of_a_stopped_run_leaves_the_holds_of_the_next_run_alone(stream, monkeypatch):
    client, calls, _ = stream
    monkeypatch.setattr(sse_client.sync_state, '_held_by_stream', {})
    run = begin(client, cursor=40)
    client.stop()
    # The next run holds a change to event 99.
    sse_client.sync_state.hold_stream_event(1, 99)

    client.handle_resync(run, json.dumps({'reason': 'too far behind', 'lastId': 12}))

    assert sse_client.sync_state.stream_held_events(1) == {99}


def test_start_lets_go_of_the_holds_of_the_run_it_replaces(stream, monkeypatch):
    client, calls, _ = stream
    monkeypatch.setattr(sse_client.sync_state, '_held_by_stream', {})
    run = begin(client, cursor=40)
    client.hold_for_league_sync(run, 1, 17)
    held_when_the_new_run_connects = []

    def connect(new_run):
        held_when_the_new_run_connects.append(sse_client.sync_state.stream_held_events(1))
        new_run.stop.set()

    monkeypatch.setattr(client, 'connect', connect)

    client.start()

    assert run.stop.is_set()
    assert held_when_the_new_run_connects == [set()]


@pytest.mark.parametrize('path', ['finished', 'handed-to-full-sync'])
def test_holds_are_released_under_the_client_lock(stream, monkeypatch, path):
    client, calls, _ = stream
    monkeypatch.setattr(sse_client.sync_state, '_held_by_stream', {})
    release = sse_client.sync_state.release_stream_events
    under_lock = []

    def release_and_record(league_id, event_ids):
        # A stop takes this lock too, so the run cannot stop between its check and the release.
        under_lock.append(client._lock._is_owned())
        release(league_id, event_ids)

    monkeypatch.setattr(sse_client.sync_state, 'release_stream_events', release_and_record)
    run = begin(client, cursor=40)
    client.hold_for_league_sync(run, 1, 17)
    if path == 'handed-to-full-sync':
        client.queue_league_sync(run, 1)
        run.pending[1]['attempts'] = sse_client.MAX_ATTEMPTS - 1
        monkeypatch.setattr(client, 'sync_league', lambda this_run, league_id: False)
    run.pending[1]['queued'] = 0

    client.flush_league_syncs(run)

    assert under_lock == [True]
    assert sse_client.sync_state.stream_held_events(1) == set()
