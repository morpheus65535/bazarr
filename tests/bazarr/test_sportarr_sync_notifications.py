from types import SimpleNamespace


def test_league_removal_notifies_the_sports_view(monkeypatch):
    from sportarr.sync import leagues

    events = []
    monkeypatch.setattr(leagues, 'event_stream', lambda **data: events.append(data))
    monkeypatch.setattr(leagues.database, 'execute', lambda statement: SimpleNamespace(first=lambda: (object(),)))

    leagues.update_one_league(24, action='deleted')

    assert events == [{'type': 'sports-league', 'action': 'delete', 'payload': 24}]


def test_event_removal_notifies_the_sports_view(monkeypatch):
    from sportarr.sync import events as sports_events

    sent = []
    event = SimpleNamespace(sportarrEventId=42, partNumber=0, to_dict=lambda: {'id': 5})
    calls = []
    deleted = []

    def delete_media_and_wanted_search_state(media_type, table, id_column_name, media_ids):
        deleted.append((media_type, table, id_column_name, media_ids))
        return media_ids

    def execute(statement):
        calls.append(statement)
        if len(calls) == 1:
            # The league row exists.
            return SimpleNamespace(first=lambda: (7,))
        if len(calls) == 2:
            return SimpleNamespace(all=lambda: [(event,)])
        return SimpleNamespace(first=lambda: None)

    monkeypatch.setattr(sports_events.database, 'execute', execute)
    monkeypatch.setattr(sports_events, 'get_events_from_sportarr_api', lambda **kwargs: [])
    # The row has no subtitles or history, so the sync asks Sportarr nothing more.
    monkeypatch.setattr(sports_events, '_row_ids_with_kept_data', lambda row_ids: set())
    monkeypatch.setattr(sports_events, '_where_unlisted_events_went', lambda league_id, events: ({}, {}))
    monkeypatch.setattr(sports_events, 'event_stream', lambda **data: sent.append(data))
    monkeypatch.setattr(sports_events, 'delete_media_and_wanted_search_state', delete_media_and_wanted_search_state)
    monkeypatch.setattr(sports_events.settings.sportarr, 'sync_only_monitored_leagues', False)

    sports_events.sync_events(7)

    # The row id keys the shared search state. The view still gets the Sportarr event id.
    assert deleted == [('sports', sports_events.TableSportsEvents, 'id', [5])]
    assert sent == [{'type': 'sports-event', 'action': 'delete', 'payload': 42}]


def test_frame_for_an_unknown_resource_syncs_nothing(monkeypatch):
    from sportarr import sse_client

    calls = []
    monkeypatch.setattr(sse_client, 'update_one_league', lambda *args, **kwargs: calls.append('league'))
    monkeypatch.setattr(sse_client, 'sync_events', lambda league_id: calls.append('events'))
    monkeypatch.setattr(sse_client, 'get_event_from_sportarr_api', lambda **kwargs: calls.append('event'))

    # Sportarr sends event and file frames only. Each names its event.
    sse_client.SportarrSSEClient().dispatch('{"resourceType": "league", "action": "updated", "leagueId": 3}')

    assert calls == []
