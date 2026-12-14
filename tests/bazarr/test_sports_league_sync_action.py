"""
The manual sync of one league waits briefly for the other writer, and answers busy instead of holding the request.
"""
import threading
import time

from tests.bazarr.test_sportarr_sync_safety import held_writer  # noqa: F401


def test_manual_league_sync_answers_busy_while_another_sync_holds_the_rows(api_client, api_key, monkeypatch,
                                                                           held_writer):  # noqa: F811
    from api.sports import leagues as leagues_api

    monkeypatch.setattr(leagues_api.sync_state, 'STREAM_WRITE_WAIT', 0.1)
    monkeypatch.setattr(leagues_api, 'get_leagues_from_sportarr_api', lambda **kwargs: [{'id': 5}])
    monkeypatch.setattr(leagues_api, 'read_league_events', lambda league_id: ([], {}, {}))
    monkeypatch.setattr(leagues_api, 'get_tags', lambda: [])
    updated = []
    monkeypatch.setattr(leagues_api, 'update_one_league', lambda *args, **kwargs: updated.append(args))
    started = time.monotonic()

    response = api_client.patch('/api/sports/leagues', query_string={'leagueid': 5, 'action': 'sync'},
                                headers={'X-API-KEY': api_key})

    assert response.status_code == 409
    assert updated == []
    assert time.monotonic() - started < 5


def test_manual_league_sync_writes_the_league_then_syncs_its_events(api_client, api_key, monkeypatch):
    from api.sports import leagues as leagues_api

    calls = []
    # The league is read from Sportarr before the rows are taken.
    monkeypatch.setattr(leagues_api, 'get_leagues_from_sportarr_api',
                        lambda **kwargs: calls.append(('read', kwargs['sportarr_league_id'])) or [{'id': 5}])
    monkeypatch.setattr(leagues_api, 'update_one_league',
                        lambda league_id, action, **kwargs: calls.append(('league', league_id, kwargs)))
    monkeypatch.setattr(leagues_api, 'league_in_bazarr', lambda league_id: True)
    monkeypatch.setattr(leagues_api, 'get_tags', lambda: [])
    monkeypatch.setattr(leagues_api, 'read_league_events',
                        lambda league_id: calls.append(('read events', league_id)) or ([], {}, {}))
    monkeypatch.setattr(leagues_api, 'write_league_events',
                        lambda league_id, read: calls.append(('write events', league_id)))

    response = api_client.patch('/api/sports/leagues', query_string={'leagueid': 5, 'action': 'sync'},
                                headers={'X-API-KEY': api_key})

    assert response.status_code == 204
    assert calls == [('read', 5), ('read events', 5),
                     ('league', 5, {'sync_events_after_update': False, 'league_data': [{'id': 5}], 'tagsDict': []}),
                     ('write events', 5)]


def test_manual_league_sync_reads_sportarr_with_the_rows_free_and_writes_them_in_one_hold(api_client, api_key,
                                                                                     monkeypatch):
    from api.sports import leagues as leagues_api

    def held():
        # The lock is reentrant, so only another thread can tell whether it is held.
        seen = []
        checker = threading.Thread(target=lambda: seen.append(leagues_api.sync_state.busy()))
        checker.start()
        checker.join(5)
        return seen[0]

    reads, writes = [], []
    monkeypatch.setattr(leagues_api, 'get_leagues_from_sportarr_api',
                        lambda **kwargs: reads.append(held()) or [{'id': 5}])
    monkeypatch.setattr(leagues_api, 'read_league_events', lambda league_id: reads.append(held()) or ([], {}, {}))
    monkeypatch.setattr(leagues_api, 'get_tags', lambda: reads.append(held()) or [])
    monkeypatch.setattr(leagues_api, 'league_in_bazarr', lambda league_id: True)
    monkeypatch.setattr(leagues_api, 'update_one_league', lambda *args, **kwargs: writes.append(held()))
    monkeypatch.setattr(leagues_api, 'write_league_events', lambda league_id, read: writes.append(held()))

    response = api_client.patch('/api/sports/leagues', query_string={'leagueid': 5, 'action': 'sync'},
                                headers={'X-API-KEY': api_key})

    assert response.status_code == 204
    assert (reads, writes) == ([False, False, False], [True, True])
