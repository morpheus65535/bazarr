import pytest
from subliminal_patch.providers.subx import SubxSubtitlesProvider
from subliminal_patch.providers.subx import _title_search_item_ok

SEARCH_URL = "https://subx-api.duckdns.org/api/subtitles/search"


def item(title, *, id_="abc", season=None, episode=None, year=None, description=""):
    return {
        "id": id_,
        "page_url": f"https://subx-api.duckdns.org/sub/{id_}",
        "title": title,
        "season": season,
        "episode": episode,
        "year": year,
        "imdb_id": None,
        "description": description,
        "uploader_name": "tester",
        "video_type": "episode" if episode is not None else "movie",
        "downloads": 0,
        "posted_at": "2026-01-01T00:00:00Z",
    }


def responder(by_imdb, by_title):
    """Builds a fake search endpoint keyed on the request's imdb_id or title.

    requests_mock lowercases query values, so keys must be lowercase.
    """

    def callback(request, context):
        qs = request.qs
        if "imdb_id" in qs:
            return {"items": by_imdb(qs), "total": len(by_imdb(qs))}
        if "title" in qs:
            items = by_title(qs)
            return {"items": items, "total": len(items)}
        return {"items": [], "total": 0}

    return callback


@pytest.fixture
def provider():
    return SubxSubtitlesProvider(api_key="test-key")


@pytest.fixture(autouse=True)
def no_sleep(mocker):
    mocker.patch("subliminal_patch.providers.subx.time.sleep")


def test_movie_imdb_hit_skips_title_search(provider, movies, requests_mock):
    requests_mock.get(
        SEARCH_URL,
        json=responder(
            by_imdb=lambda qs: [item("Dune (2021)", id_="imdb1", year=2021)],
            by_title=lambda qs: pytest.fail("title search must not run after an IMDb hit"),
        ),
    )

    subs = provider.list_subtitles(movies["dune"], {"es"})

    assert [s.page_link.rsplit("/", 1)[-1] for s in subs] == ["imdb1"]
    assert len(requests_mock.request_history) == 1


def test_movie_imdb_miss_falls_back_to_validated_title(provider, movies, requests_mock):
    requests_mock.get(
        SEARCH_URL,
        json=responder(
            by_imdb=lambda qs: [],
            by_title=lambda qs: [
                item("The Antisocial Network (2024)", id_="wrong", year=2024),
                item("Dune: Part Two (2024)", id_="part2", year=2024),
                item("Dune (1984)", id_="old", year=1984),
                item("Dune (2021)", id_="right", year=2021),
            ],
        ),
    )

    subs = provider.list_subtitles(movies["dune"], {"es"})

    assert [s.page_link.rsplit("/", 1)[-1] for s in subs] == ["right"]
    title_requests = [r for r in requests_mock.request_history if "title" in r.qs]
    assert title_requests, "expected a title search after the IMDb miss"
    assert title_requests[0].qs["year"] == ["2021"]


def test_movie_title_fallback_rejects_forced_subtitles(provider, movies, requests_mock):
    requests_mock.get(
        SEARCH_URL,
        json=responder(
            by_imdb=lambda qs: [],
            by_title=lambda qs: [item("Dune (2021) FORZADO", id_="forced", year=2021)],
        ),
    )

    assert provider.list_subtitles(movies["dune"], {"es"}) == []


def test_episode_query_sends_season_and_episode(provider, episodes, requests_mock):
    requests_mock.get(SEARCH_URL, json={"items": [], "total": 0})

    provider.list_subtitles(episodes["got_s03e10"], {"es"})

    first = requests_mock.request_history[0].qs
    assert first["video_type"] == ["episode"]
    assert first["imdb_id"] == ["tt2178796"]
    assert first["season"] == ["3"]
    assert first["episode"] == ["10"]


def test_episode_season_pack_found_when_episode_query_is_empty(provider, episodes, requests_mock):
    def by_imdb(qs):
        if "episode" in qs:
            return []  # server-side episode filter excludes season packs
        return [item("Game of Thrones S03", id_="pack", season=3, episode=None)]

    requests_mock.get(SEARCH_URL, json=responder(by_imdb=by_imdb, by_title=lambda qs: []))

    subs = provider.list_subtitles(episodes["got_s03e10"], {"es"})

    assert [s.page_link.rsplit("/", 1)[-1] for s in subs] == ["pack"]
    assert subs[0].episode is None


def test_episode_imdb_miss_falls_back_to_validated_title(provider, episodes, requests_mock):
    requests_mock.get(
        SEARCH_URL,
        json=responder(
            by_imdb=lambda qs: [],
            by_title=lambda qs: [
                item("Game of Thrones: House of Cards S03E10", id_="other", season=3, episode=10),
                item("Game of Thrones S03E10", id_="right", season=3, episode=10),
            ],
        ),
    )

    subs = provider.list_subtitles(episodes["got_s03e10"], {"es"})

    assert [s.page_link.rsplit("/", 1)[-1] for s in subs] == ["right"]


def test_title_search_is_not_validated_without_imdb_id(provider, movies, requests_mock):
    video = movies["dune"]
    video.imdb_id = None
    requests_mock.get(
        SEARCH_URL,
        json=responder(
            by_imdb=lambda qs: pytest.fail("no IMDb search without an IMDb ID"),
            by_title=lambda qs: [item("The Antisocial Network (2024)", id_="loose", year=2024)],
        ),
    )

    subs = provider.list_subtitles(video, {"es"})

    assert [s.page_link.rsplit("/", 1)[-1] for s in subs] == ["loose"]


@pytest.mark.parametrize(
    "raw, year, expected",
    [
        ("Dune (2021)", 2021, True),
        ("Dune (2021) aka Dune: Part One - 4K", 2021, True),
        ("Dune: Part One (2021)", 2021, True),
        ("The Antisocial Network (2024)", 2024, False),
        ("Dune (1984)", 1984, False),
        ("Dune (2021) FORZADO", 2021, False),
    ],
)
def test_title_validator_movies(movies, raw, year, expected):
    video = movies["dune"]
    wanted = [video.title, *video.alternative_titles]

    assert _title_search_item_ok(item(raw, year=year), video, "movie", wanted) is expected


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("Game of Thrones S03E10", True),
        ("Game of Thrones S03", True),
        ("Game of Thrones (2011) S03 E01-10", True),
        ("Game of Thrones: House of Cards S03E10", False),
        ("Game of Thrones S03E10 FORZADO", False),
    ],
)
def test_title_validator_episodes(episodes, raw, expected):
    video = episodes["got_s03e10"]

    assert _title_search_item_ok(item(raw), video, "episode", [video.series]) is expected


DOWNLOAD_URL = "https://subx-api.duckdns.org/api/subtitles/abc/download"


def make_subtitle(video):
    from subzero.language import Language
    from subliminal_patch.providers.subx import SubxSubtitle

    return SubxSubtitle(
        language=Language("spa", "MX"),
        video=video,
        page_link="https://subx-api.duckdns.org/sub/abc",
        title="Dune (2021)",
        description="",
        uploader="tester",
        download_url=DOWNLOAD_URL,
    )


@pytest.mark.parametrize(
    "header, expected",
    [("45", 45), ("0", 0), (None, None), ("Wed, 21 Oct 2026 07:28:00 GMT", None), ("-5", None)],
)
def test_retry_after_seconds(header, expected):
    from requests import Response

    from subliminal_patch.providers.subx import _retry_after_seconds

    response = Response()
    if header is not None:
        response.headers["Retry-After"] = header

    assert _retry_after_seconds(response) == expected


def test_search_429_with_long_retry_after_throttles(provider, movies, requests_mock, mocker):
    from subliminal_patch.exceptions import APIThrottled

    sleep = mocker.patch("subliminal_patch.providers.subx.time.sleep")
    requests_mock.get(SEARCH_URL, status_code=429, headers={"Retry-After": "300"}, json={"detail": "x"})

    with pytest.raises(APIThrottled) as info:
        provider.list_subtitles(movies["dune"], {"es"})

    assert len(requests_mock.request_history) == 1
    sleep.assert_not_called()


def test_search_429_short_retry_after_is_waited_out(provider, movies, requests_mock, mocker):
    sleep = mocker.patch("subliminal_patch.providers.subx.time.sleep")
    responses = [
        {"status_code": 429, "headers": {"Retry-After": "5"}, "json": {"detail": "x"}},
        {"status_code": 200, "json": {"items": [item("Dune (2021)", id_="ok", year=2021)], "total": 1}},
    ]
    requests_mock.get(SEARCH_URL, responses)

    subs = provider.list_subtitles(movies["dune"], {"es"})

    assert [s.page_link.rsplit("/", 1)[-1] for s in subs] == ["ok"]
    sleep.assert_any_call(5)


def test_search_401_raises_configuration_error(provider, movies, requests_mock):
    from subliminal.exceptions import ConfigurationError

    requests_mock.get(SEARCH_URL, status_code=401, json={"detail": "x"})

    with pytest.raises(ConfigurationError):
        provider.list_subtitles(movies["dune"], {"es"})


def test_download_429_with_long_retry_after_throttles(provider, movies, requests_mock, mocker):
    from subliminal_patch.exceptions import APIThrottled

    sleep = mocker.patch("subliminal_patch.providers.subx.time.sleep")
    requests_mock.get(DOWNLOAD_URL, status_code=429, headers={"Retry-After": "120"})

    with pytest.raises(APIThrottled) as info:
        provider.download_subtitle(make_subtitle(movies["dune"]))

    assert len(requests_mock.request_history) == 1
    sleep.assert_not_called()


def test_download_429_short_retry_after_retries_once_then_throttles(provider, movies, requests_mock, mocker):
    from subliminal_patch.exceptions import APIThrottled

    sleep = mocker.patch("subliminal_patch.providers.subx.time.sleep")
    requests_mock.get(DOWNLOAD_URL, [
        {"status_code": 429, "headers": {"Retry-After": "2"}},
        {"status_code": 429, "headers": {"Retry-After": "90"}},
    ])

    with pytest.raises(APIThrottled) as info:
        provider.download_subtitle(make_subtitle(movies["dune"]))

    assert len(requests_mock.request_history) == 2
    sleep.assert_called_once_with(2)


def test_download_429_without_retry_after_throttles(provider, movies, requests_mock):
    from subliminal_patch.exceptions import APIThrottled

    requests_mock.get(DOWNLOAD_URL, status_code=429)

    with pytest.raises(APIThrottled) as info:
        provider.download_subtitle(make_subtitle(movies["dune"]))



def test_download_server_error_is_logged_and_raises_api_throttled(provider, movies, requests_mock, caplog):
    from subliminal_patch.exceptions import APIThrottled

    requests_mock.get(DOWNLOAD_URL, status_code=503)

    with pytest.raises(APIThrottled):
        provider.download_subtitle(make_subtitle(movies["dune"]))

    assert "SubX download failed with HTTP 503" in caplog.text


def test_provider_throttle_uses_subx_cooldown_for_api_throttled(monkeypatch):
    from datetime import datetime, timedelta

    from app import get_providers
    from subliminal_patch.exceptions import APIThrottled

    state = {}
    monkeypatch.setattr(get_providers, "tp", state)
    monkeypatch.setattr(get_providers, "throttled_count", lambda name: 1)
    monkeypatch.setattr(get_providers, "set_throttled_providers", lambda data: None)
    monkeypatch.setattr(get_providers, "update_throttled_provider", lambda: None)
    monkeypatch.setattr(get_providers.event_tracker, "track_throttling", lambda **kwargs: None)

    before = datetime.now()
    get_providers.provider_throttle("subx", APIThrottled("SubX rate limit exceeded"))

    _, until, description = state["subx"]
    assert description == "1 minute"
    assert timedelta(seconds=55) <= until - before <= timedelta(minutes=1, seconds=5)


@pytest.fixture(autouse=True)
def reset_pacing(monkeypatch):
    from subliminal_patch.providers import subx

    subx._RATE_STATE.clear()
    monkeypatch.setattr(subx, "_MIN_REQUEST_INTERVAL", 0.0)
    yield
    subx._RATE_STATE.clear()


def set_state(bucket, **values):
    from subliminal_patch.providers import subx

    subx._RATE_STATE.setdefault(bucket, {}).update(values)


def rate_headers(remaining, limit=100, reset_in=30):
    import time

    return {
        "X-RateLimit-Limit": str(limit),
        "X-RateLimit-Remaining": str(remaining),
        "X-RateLimit-Reset": str(int(time.time()) + reset_in),
    }


def test_record_rate_limit_stores_headers():
    from requests import Response

    from subliminal_patch.providers import subx

    response = Response()
    response.headers.update(rate_headers(remaining=99, limit=100))
    subx._record_rate_limit(response, "search")

    assert subx._RATE_STATE["search"]["limit"] == 100
    assert subx._RATE_STATE["search"]["remaining"] == 99


def test_record_rate_limit_ignores_missing_or_invalid_headers():
    from requests import Response

    from subliminal_patch.providers import subx

    response = Response()
    response.headers["X-RateLimit-Limit"] = "abc"
    subx._record_rate_limit(response, "search")

    assert "search" not in subx._RATE_STATE


def test_pacing_waits_for_reset_when_budget_is_low(mocker):
    import time

    from subliminal_patch.providers import subx

    sleep = mocker.patch("subliminal_patch.providers.subx.time.sleep")
    set_state("search", limit=100, remaining=10, reset=int(time.time()) + 30)

    subx._pace_before_request("search")

    sleep.assert_called_once()
    assert 28 <= sleep.call_args.args[0] <= 30


def test_pacing_does_not_wait_when_budget_is_healthy(mocker):
    import time

    from subliminal_patch.providers import subx

    sleep = mocker.patch("subliminal_patch.providers.subx.time.sleep")
    set_state("search", limit=100, remaining=60, reset=int(time.time()) + 30)

    subx._pace_before_request("search")

    sleep.assert_not_called()


def test_pacing_caps_the_window_wait(mocker, monkeypatch):
    import time

    from subliminal_patch.providers import subx

    sleep = mocker.patch("subliminal_patch.providers.subx.time.sleep")
    set_state("search", limit=100, remaining=1, reset=int(time.time()) + 500)

    subx._pace_before_request("search")

    assert sleep.call_args.args[0] == subx._MAX_PACE_WAIT


def test_pacing_keeps_minimum_gap_between_requests(mocker, monkeypatch):
    import time

    from subliminal_patch.providers import subx

    monkeypatch.setattr(subx, "_MIN_REQUEST_INTERVAL", 1.0)
    sleep = mocker.patch("subliminal_patch.providers.subx.time.sleep")
    set_state("search", last_request=time.time())

    subx._pace_before_request("search")

    sleep.assert_called_once()
    assert 0.5 < sleep.call_args.args[0] <= 1.0


def test_search_responses_feed_pacing_state(provider, movies, requests_mock):
    from subliminal_patch.providers import subx

    requests_mock.get(
        SEARCH_URL,
        json={"items": [], "total": 0},
        headers=rate_headers(remaining=42, limit=100),
    )

    provider.list_subtitles(movies["dune"], {"es"})

    assert subx._RATE_STATE["search"]["remaining"] == 42


def test_download_responses_feed_pacing_state(provider, movies, requests_mock):
    from subliminal_patch.providers import subx

    requests_mock.get(DOWNLOAD_URL, status_code=503, headers=rate_headers(remaining=7, limit=100))

    from subliminal_patch.exceptions import APIThrottled

    with pytest.raises(APIThrottled):
        provider.download_subtitle(make_subtitle(movies["dune"]))

    assert subx._RATE_STATE["download"]["remaining"] == 7


def test_search_response_does_not_overwrite_download_budget(provider, movies, requests_mock):
    import time

    from subliminal_patch.providers import subx

    set_state("download", limit=2, remaining=1, reset=int(time.time()) + 30)
    requests_mock.get(SEARCH_URL, json={"items": [], "total": 0}, headers=rate_headers(remaining=99, limit=100))

    provider.list_subtitles(movies["dune"], {"es"})

    assert subx._RATE_STATE["download"]["remaining"] == 1
    assert subx._RATE_STATE["search"]["remaining"] == 99


def test_download_pauses_until_reset_when_its_budget_is_exhausted(mocker):
    import time

    from subliminal_patch.providers import subx

    sleep = mocker.patch("subliminal_patch.providers.subx.time.sleep")
    set_state("download", limit=2, remaining=0, reset=int(time.time()) + 30)

    subx._pace_before_request("download")

    sleep.assert_called_once()
    assert 28 <= sleep.call_args.args[0] <= 30


def test_download_rate_limit_message_is_the_exception_argument(provider, movies, requests_mock, mocker):
    from subliminal_patch.exceptions import APIThrottled

    mocker.patch("subliminal_patch.providers.subx.time.sleep")
    requests_mock.get(DOWNLOAD_URL, status_code=429, headers={"Retry-After": "120"})

    with pytest.raises(APIThrottled) as info:
        provider.download_subtitle(make_subtitle(movies["dune"]))

    assert str(info.value) == "SubX download rate limited (HTTP 429, Retry-After: 120)"


def test_download_short_wait_logs_retry_line(provider, movies, requests_mock, mocker, caplog):
    import logging

    mocker.patch("subliminal_patch.providers.subx.time.sleep")
    caplog.set_level(logging.DEBUG, logger="subliminal_patch.providers.subx")
    requests_mock.get(DOWNLOAD_URL, [
        {"status_code": 429, "headers": {"Retry-After": "3"}},
        {"status_code": 429, "headers": {"Retry-After": "3"}},
    ])

    from subliminal_patch.exceptions import APIThrottled

    with pytest.raises(APIThrottled):
        provider.download_subtitle(make_subtitle(movies["dune"]))

    assert "waiting 3s then retrying" in caplog.text


def test_rate_limit_headers_are_logged_at_debug_only(provider, movies, requests_mock, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="subliminal_patch.providers.subx")
    requests_mock.get(DOWNLOAD_URL, status_code=503, headers=rate_headers(remaining=1, limit=2))

    from subliminal_patch.exceptions import APIThrottled

    with pytest.raises(APIThrottled):
        provider.download_subtitle(make_subtitle(movies["dune"]))

    assert "rate limit headers" not in caplog.text


def bazarr_episode(series_imdb_id):
    """An episode as Bazarr builds it: refine_from_db only sets series_imdb_id on episodes."""
    from subliminal_patch.core import Episode

    return Episode(
        "Dark.S02E06.1080p.WEB.h264-GROUP.mkv",
        "Dark",
        2,
        6,
        year=2017,
        series_imdb_id=series_imdb_id,
    )


DARK_S02E06_TITLE_RESULTS = [
    item("His Dark Materials S02E06", id_="his-dark-materials", season=2, episode=6),
    item("Home Before Dark S02E06", id_="home-before-dark", season=2, episode=6),
    item("Dark Matter S02E06", id_="dark-matter", season=2, episode=6),
    item("Dark S02E06", id_="dark", season=2, episode=6, year=2017),
]


def test_episode_with_series_imdb_id_validates_title_search(provider, requests_mock):
    video = bazarr_episode("tt5753856")
    assert video.imdb_id is None
    requests_mock.get(
        SEARCH_URL,
        json=responder(
            by_imdb=lambda qs: pytest.fail("episodes are searched by title"),
            by_title=lambda qs: DARK_S02E06_TITLE_RESULTS,
        ),
    )

    subs = provider.list_subtitles(video, {"es"})

    assert [s.page_link.rsplit("/", 1)[-1] for s in subs] == ["dark"]


def test_episode_without_any_imdb_id_is_not_validated(provider, requests_mock):
    video = bazarr_episode(None)
    requests_mock.get(
        SEARCH_URL,
        json=responder(
            by_imdb=lambda qs: pytest.fail("no IMDb search without an IMDb ID"),
            by_title=lambda qs: DARK_S02E06_TITLE_RESULTS,
        ),
    )

    subs = provider.list_subtitles(video, {"es"})

    assert len(subs) == len(DARK_S02E06_TITLE_RESULTS)
