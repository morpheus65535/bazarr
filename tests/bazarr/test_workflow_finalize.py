# coding=utf-8
"""Tests of ``subtitles.workflows.finalize``: the calls, their order and the differences between callers."""

from types import SimpleNamespace
from typing import Any, Callable

import pytest

from subtitles.workflows import finalize

RESULT = SimpleNamespace(message="English subtitles downloaded from fakeprov with a score of 90.0%.")

EPISODE = SimpleNamespace(sonarrSeriesId=3, sonarrEpisodeId=17, imdbId="tt1", tvdbId=101, season=1, episode=2)
MOVIE = SimpleNamespace(radarrId=7, imdbId="tt7", tmdbId=707)

FUNCTIONS = ("store_subtitles", "store_subtitles_movie", "store_subtitles_sports", "history_log",
             "history_log_movie", "history_log_sports", "send_notifications", "send_notifications_movie",
             "send_notifications_sports", "notify_sonarr", "notify_radarr", "plex_refresh_item",
             "plex_set_episode_added_date_now", "plex_set_movie_added_date_now", "jellyfin_refresh_item",
             "refresh_sports_media_servers", "call_external_webhook", "event_stream")


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    """Replace every boundary of the module and return the list the calls are recorded in."""
    recorded: list[tuple] = []

    def recorder(name: str) -> Callable[..., None]:
        def record_call(*args: Any, **kwargs: Any) -> None:
            recorded.append((name, args, kwargs))
        return record_call

    for name in FUNCTIONS:
        monkeypatch.setattr(finalize, name, recorder(name))
    monkeypatch.setattr(finalize.settings.general, "dont_notify_manual_actions", False)
    for section, key in (("general", "use_plex"), ("general", "use_jellyfin"), ("plex", "update_series_library"),
                         ("plex", "update_movie_library"), ("plex", "set_episode_added"),
                         ("plex", "set_movie_added"), ("jellyfin", "update_series_library"),
                         ("jellyfin", "update_movie_library")):
        monkeypatch.setattr(getattr(finalize.settings, section), key, True)
    return recorded


def _event(event_type: str, **kwargs: Any) -> tuple:
    return "event_stream", (), {"type": event_type, **kwargs}


def _names(calls: list[tuple]) -> list[str]:
    return [name for name, _, _ in calls]


@pytest.mark.parametrize("media_type, upload, expected", [
    ("series", False, [_event("series", action="update", payload=3), _event("episode-history"),
                       _event("episode-wanted", action="delete", payload=17)]),
    ("series", True, [_event("series", action="update", payload=3),
                      _event("episode-wanted", action="delete", payload=17)]),
    ("movie", False, [_event("movie-history"), _event("movie-wanted", action="delete", payload=17)]),
    ("movie", True, [_event("movie", action="update", payload=17),
                     _event("movie-wanted", action="delete", payload=17)]),
    ("sports", False, [_event("sports-event-history"),
                       _event("sports-event-wanted", action="delete", payload=17)]),
    ("sports", True, [_event("sports-league", action="update", payload=3),
                      _event("sports-event-wanted", action="delete", payload=17)]),
])
def test_announce(calls: list[tuple], media_type: str, upload: bool, expected: list[tuple]) -> None:
    finalize.announce(media_type, 17, parent_id=3, upload=upload)

    assert calls == expected


@pytest.mark.parametrize("media_type, parent_id, store, history, notify, ids", [
    ("series", 3, "store_subtitles", "history_log", "send_notifications", (3, 17)),
    ("movie", None, "store_subtitles_movie", "history_log_movie", "send_notifications_movie", (17,)),
    ("sports", 3, "store_subtitles_sports", "history_log_sports", "send_notifications_sports", (3, 17)),
])
def test_record_indexes_then_writes_history_then_notifies(calls: list[tuple], media_type: str,
                                                          parent_id: int | None, store: str, history: str,
                                                          notify: str, ids: tuple) -> None:
    finalize.record(media_type, RESULT, 1, 17, parent_id=parent_id)

    assert calls == [(store, (17,), {}), (history, (1, *ids, RESULT), {}), (notify, (*ids, RESULT.message), {})]


@pytest.mark.parametrize("media_type, follow_up, expected", [
    ("series", "wanted", [_event("series", action="update", payload=3),
                          _event("episode-wanted", action="delete", payload=17)]),
    ("series", "upgrade", [_event("episode-history")]),
    ("movie", "wanted", [_event("movie-wanted", action="delete", payload=17)]),
    ("movie", "upgrade", [_event("movie-history")]),
    ("sports", "wanted", [_event("sports-league", action="update", payload=3),
                          _event("sports-event-wanted", action="delete", payload=17)]),
    ("sports", "upgrade", []),
])
def test_record_follow_up_events(calls: list[tuple], media_type: str, follow_up: str,
                                 expected: list[tuple]) -> None:
    finalize.record(media_type, RESULT, 1, 17, parent_id=3, follow_up=follow_up)

    assert calls[3:] == expected


def test_record_passes_history_options(calls: list[tuple]) -> None:
    finalize.record("series", RESULT, 4, 17, parent_id=3, fake_provider="manual", fake_score=360)
    finalize.record("movie", RESULT, 3, 7, upgraded_from_id=12)

    assert [kwargs for name, _, kwargs in calls if name.startswith("history_log")] == [
        {"fake_provider": "manual", "fake_score": 360}, {"upgraded_from_id": 12}]


@pytest.mark.parametrize("own_action", [1, 6])
def test_record_uses_the_action_of_the_result_and_drops_the_upgrade_link(calls: list[tuple], own_action: int) -> None:
    # Gap fix G2: a translation source (1) or a translation (6) found by an upgrade is not an upgrade.
    result = SimpleNamespace(message="English subtitles translated to French.", history_action=own_action)

    finalize.record("movie", result, 3, 7, upgraded_from_id=12)

    assert [(args[0], kwargs) for name, args, kwargs in calls if name == "history_log_movie"] == [(own_action, {})]


def test_history_action_defaults_to_the_caller() -> None:
    assert finalize.history_action(RESULT, 1) == 1
    assert finalize.history_action(SimpleNamespace(history_action=None), 3) == 3
    assert finalize.history_action(SimpleNamespace(history_action=6), 1) == 6


@pytest.mark.parametrize("action, notified", [(1, True), (2, False), (3, True), (4, False)])
def test_record_silences_only_manual_actions(calls: list[tuple], monkeypatch: pytest.MonkeyPatch, action: int,
                                             notified: bool) -> None:
    monkeypatch.setattr(finalize.settings.general, "dont_notify_manual_actions", True)

    finalize.record("movie", RESULT, action, 7)

    assert ("send_notifications_movie" in _names(calls)) is notified


def test_record_without_message_does_not_notify(calls: list[tuple]) -> None:
    finalize.record("movie", SimpleNamespace(), 1, 7)

    assert _names(calls) == ["store_subtitles_movie", "history_log_movie"]


def _pending(calls: list[tuple], name: str = "publish", error: Exception | None = None) -> SimpleNamespace:
    """Build a result whose pending publication records a call, then raises ``error`` if given."""
    def action() -> None:
        calls.append((name, (), {}))
        if error is not None:
            raise error
    return SimpleNamespace(message="done", pending_publication=finalize.PendingPublication(action))


def test_record_publishes_after_recording(calls: list[tuple]) -> None:
    result = _pending(calls)

    finalize.record("movie", result, 1, 7)
    finalize.record("movie", result, 1, 7)

    # Published once, after the first recording.
    recorded = ["store_subtitles_movie", "history_log_movie", "send_notifications_movie"]
    assert _names(calls) == recorded + ["publish"] + recorded


def test_record_publishes_even_if_recording_raises(calls: list[tuple], monkeypatch: pytest.MonkeyPatch) -> None:
    def failing_history(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("database locked")

    monkeypatch.setattr(finalize, "history_log_movie", failing_history)
    result = _pending(calls)

    with pytest.raises(RuntimeError, match="database locked"):
        finalize.record("movie", result, 1, 7)

    assert _names(calls) == ["store_subtitles_movie", "publish"]
    assert result.pending_publication.done


def test_complete_runs_every_result_then_raises_the_first_error(calls: list[tuple]) -> None:
    results = [_pending(calls, "first", RuntimeError("one")), None, SimpleNamespace(),
               _pending(calls, "second", RuntimeError("two")), _pending(calls, "third")]

    with pytest.raises(RuntimeError, match="one"):
        finalize.complete(*results)
    finalize.complete(*results)

    assert _names(calls) == ["first", "second", "third"]


@pytest.mark.parametrize("media_type, metadata, expected", [
    ("series", EPISODE, ["notify_sonarr", "plex_refresh_item", "plex_set_episode_added_date_now",
                         "jellyfin_refresh_item", "call_external_webhook"]),
    ("movie", MOVIE, ["notify_radarr", "plex_set_movie_added_date_now", "plex_refresh_item",
                      "jellyfin_refresh_item", "call_external_webhook"]),
    ("sports", None, ["refresh_sports_media_servers", "call_external_webhook"]),
])
def test_publish_order(calls: list[tuple], media_type: str, metadata: Any, expected: list[str]) -> None:
    finalize.publish(media_type, "/video.mkv", metadata, subtitle_path="/video.en.srt", language="English")

    assert _names(calls) == expected
    assert calls[-1] == ("call_external_webhook", (), {"subtitle_path": "/video.en.srt", "media_path": "/video.mkv",
                                                       "language": "English", "media_type": media_type,
                                                       "action_type": "add"})


def test_publish_media_server_arguments(calls: list[tuple]) -> None:
    finalize.publish("series", "/video.mkv", EPISODE, external_webhook=False)
    finalize.publish("movie", "/movie.mkv", MOVIE, external_webhook=False)

    assert calls == [
        ("notify_sonarr", (3,), {}),
        ("plex_refresh_item", ("tt1",), {"is_movie": False, "season": 1, "episode": 2}),
        ("plex_set_episode_added_date_now", (EPISODE,), {}),
        ("jellyfin_refresh_item", ("tt1",), {"is_movie": False, "season": 1, "episode": 2, "tvdb_id": 101}),
        ("notify_radarr", (7,), {}),
        ("plex_set_movie_added_date_now", (MOVIE,), {}),
        ("plex_refresh_item", ("tt7",), {"is_movie": True}),
        ("jellyfin_refresh_item", ("tt7",), {"is_movie": True, "tmdb_id": 707}),
    ]


@pytest.mark.parametrize("media_type, metadata, first, second", [
    ("series", EPISODE, ["notify_sonarr"],
     ["plex_refresh_item", "plex_set_episode_added_date_now", "jellyfin_refresh_item"]),
    ("movie", MOVIE, ["notify_radarr"],
     ["plex_refresh_item", "plex_set_movie_added_date_now", "jellyfin_refresh_item"]),
    ("sports", None, ["refresh_sports_media_servers"], []),
])
def test_publish_in_the_two_parts_of_upload(calls: list[tuple], media_type: str, metadata: Any, first: list[str],
                                            second: list[str]) -> None:
    finalize.publish(media_type, "/video.mkv", metadata, media_servers=False, external_webhook=False)
    assert _names(calls) == first

    calls.clear()
    finalize.publish(media_type, "/video.mkv", metadata, arr=False, external_webhook=False, movie_refresh_first=True)
    assert _names(calls) == second


@pytest.mark.parametrize("media_type, metadata, manager", [
    ("series", EPISODE, "notify_sonarr"), ("movie", MOVIE, "notify_radarr")])
def test_publish_follows_the_media_server_settings(calls: list[tuple], monkeypatch: pytest.MonkeyPatch,
                                                   media_type: str, metadata: Any, manager: str) -> None:
    monkeypatch.setattr(finalize.settings.general, "use_plex", False)
    monkeypatch.setattr(finalize.settings.general, "use_jellyfin", False)

    finalize.publish(media_type, "/video.mkv", metadata, external_webhook=False)

    assert _names(calls) == [manager]
