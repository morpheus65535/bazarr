# -*- coding: utf-8 -*-
import logging
import threading
import time

import pytest
import requests
from dogpile.cache.api import NO_VALUE

import subliminal_patch.http as sp_http
from subliminal_patch.http import provider_context

ENDPOINT = "http://flaresolverr.test:8191"
URL = "https://yavka.test/subtitles/1"
CACHE_KEY = sp_http.FLARESOLVERR_CACHE_PREFIX + "yavka.test"


class FakeRegion:
    """In-memory stand-in for the subliminal dogpile region."""

    def __init__(self) -> None:
        self.data: dict = {}

    def get(self, key):
        return self.data.get(key, NO_VALUE)

    def set(self, key, value) -> None:
        self.data[key] = value

    def delete(self, key) -> None:
        self.data.pop(key, None)


class FakePostResponse:
    def __init__(self, payload, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


def make_solution(**overrides):
    solution = {
        "url": URL,
        "status": 200,
        "response": "<html>solved</html>",
        "headers": {"Content-Type": "text/html; charset=utf-8", "Content-Encoding": "gzip"},
        "cookies": [{"name": "cf_clearance", "value": "clearance-1", "expires": -1}],
        "userAgent": "FlareSolverr-UA",
    }
    solution.update(overrides)
    return solution


def ok_payload(**overrides):
    return {"status": "ok", "message": "", "solution": make_solution(**overrides)}


def make_direct_response(status: int = 200, body: bytes = b"direct", headers: dict | None = None):
    response = requests.Response()
    response.status_code = status
    response._content = body
    response.headers = requests.structures.CaseInsensitiveDict(headers or {})
    return response


def valid_entry(cookies: dict | None = None, user_agent: str = "FlareSolverr-UA", **overrides):
    entry = {
        "cookies": cookies or {"cf_clearance": "clearance-1"},
        "user_agent": user_agent,
        "valid_until": time.time() + 600,
        "generation": sp_http._flaresolverr_generation,
    }
    entry.update(overrides)
    return entry


@pytest.fixture
def flaresolverr_env(monkeypatch):
    monkeypatch.setenv("SZ_FLARESOLVERR_URL", ENDPOINT)
    monkeypatch.setenv("SZ_FLARESOLVERR_PROVIDERS", "yavkanet")
    monkeypatch.setenv("SZ_FLARESOLVERR_TIMEOUT", "30")


@pytest.fixture
def fake_region(monkeypatch):
    region = FakeRegion()
    monkeypatch.setattr(sp_http, "region", region)
    return region


@pytest.fixture
def direct(monkeypatch):
    """Record calls to the original send and return a configurable direct response."""
    calls = []
    state = {"response": make_direct_response()}

    def fake_send(self, request, **kwargs):
        calls.append(request)
        return state["response"]

    monkeypatch.setattr(sp_http, "_orig_session_send", fake_send)
    return calls, state


@pytest.fixture
def solver(monkeypatch):
    """Record FlareSolverr solve commands and return a configurable payload.

    Session commands are recorded in ``state["session_calls"]``. ``state["fail_solves"]`` makes that many solve
    commands fail with ``state["fail_message"]``, ``state["session_error"]`` makes ``sessions.create`` fail,
    and ``state["solve_delay"]`` slows every solve down.
    """
    calls = []
    state = {"payload": ok_payload(), "error": None, "fail_solves": 0, "fail_message": "Error solving the challenge",
             "session_error": False, "session_calls": [], "solve_delay": 0.0}

    def fake_post(endpoint, json=None, timeout=None):
        if json["cmd"].startswith("sessions."):
            state["session_calls"].append(json)
            if state["error"] is not None:
                raise state["error"]
            if json["cmd"] == "sessions.create" and state["session_error"]:
                return FakePostResponse({"status": "error", "message": "unsupported"})
            return FakePostResponse({"status": "ok", "message": "", "session": json.get("session")})

        calls.append({"endpoint": endpoint, "json": json, "timeout": timeout})
        if state["solve_delay"]:
            time.sleep(state["solve_delay"])
        if state["error"] is not None:
            raise state["error"]
        if state["fail_solves"] > 0:
            state["fail_solves"] -= 1
            return FakePostResponse({"status": "error", "message": state["fail_message"]})
        return FakePostResponse(state["payload"])

    monkeypatch.setattr(requests, "post", fake_post)
    return calls, state


@pytest.fixture(autouse=True)
def reset_module_state():
    """Forget FlareSolverr sessions, locks and breaker state between tests."""
    def clear():
        sp_http._flaresolverr_sessions.clear()
        sp_http._flaresolverr_domain_locks.clear()
        sp_http._flaresolverr_no_challenge.clear()
        sp_http._flaresolverr_outages = 0
        sp_http._flaresolverr_open_until = 0.0

    clear()
    yield
    clear()


def test_patch_is_installed_on_requests_session():
    assert getattr(requests.Session.send, "_sz_flaresolverr_patched", False)


def test_unlisted_provider_uses_direct_request(flaresolverr_env, fake_region, direct, solver):
    direct_calls, _ = direct
    solver_calls, _ = solver

    with provider_context("opensubtitles"):
        response = requests.Session().get(URL)

    assert response.content == b"direct"
    assert len(direct_calls) == 1
    assert solver_calls == []


def test_no_context_uses_direct_request(flaresolverr_env, fake_region, direct, solver):
    direct_calls, _ = direct
    solver_calls, _ = solver

    requests.Session().get(URL)

    assert len(direct_calls) == 1
    assert solver_calls == []


def test_disabled_without_url(monkeypatch, fake_region, direct, solver):
    monkeypatch.delenv("SZ_FLARESOLVERR_URL", raising=False)
    monkeypatch.setenv("SZ_FLARESOLVERR_PROVIDERS", "yavkanet")
    direct_calls, _ = direct
    solver_calls, _ = solver

    with provider_context("yavkanet"):
        requests.Session().get(URL)

    assert len(direct_calls) == 1
    assert solver_calls == []


def test_listed_provider_without_cache_returns_flaresolverr_body(flaresolverr_env, fake_region, direct, solver):
    direct_calls, _ = direct
    solver_calls, _ = solver

    with provider_context("yavkanet"):
        response = requests.Session().get(URL)

    assert direct_calls == []
    assert len(solver_calls) == 1
    assert solver_calls[0]["endpoint"] == f"{ENDPOINT}/v1"
    assert solver_calls[0]["json"]["cmd"] == "request.get"
    assert solver_calls[0]["json"]["url"] == URL
    assert solver_calls[0]["json"]["maxTimeout"] == 30000
    assert response.status_code == 200
    assert response.text == "<html>solved</html>"
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert "content-encoding" not in response.headers
    assert response.cookies.get("cf_clearance") == "clearance-1"
    assert response.url == URL


def test_solve_caches_cookies_and_user_agent(flaresolverr_env, fake_region, direct, solver):
    with provider_context("yavkanet"):
        requests.Session().get(URL)

    cached = fake_region.get(CACHE_KEY)
    assert cached["cookies"] == {"cf_clearance": "clearance-1"}
    assert cached["user_agent"] == "FlareSolverr-UA"
    assert cached["generation"] == sp_http._flaresolverr_generation
    assert cached["valid_until"] > time.time()


def test_cached_data_is_used_for_direct_request(flaresolverr_env, fake_region, direct, solver):
    direct_calls, _ = direct
    solver_calls, _ = solver
    fake_region.set(CACHE_KEY, valid_entry())

    session = requests.Session()
    session.headers["User-Agent"] = "random-provider-ua"
    with provider_context("yavkanet"):
        response = session.get(URL)

    assert response.content == b"direct"
    assert solver_calls == []
    assert len(direct_calls) == 1
    sent = direct_calls[0]
    assert sent.headers["User-Agent"] == "FlareSolverr-UA"
    assert "cf_clearance=clearance-1" in sent.headers["Cookie"]


def test_challenged_cached_request_solves_again(flaresolverr_env, fake_region, direct, solver):
    direct_calls, state = direct
    solver_calls, _ = solver
    fake_region.set(CACHE_KEY, valid_entry({"cf_clearance": "stale"}, "old-ua"))
    state["response"] = make_direct_response(403, b"<title>Just a moment...</title>")

    with provider_context("yavkanet"):
        response = requests.Session().get(URL)

    assert len(direct_calls) == 1
    assert len(solver_calls) == 1
    assert response.text == "<html>solved</html>"
    assert fake_region.get(CACHE_KEY)["cookies"] == {"cf_clearance": "clearance-1"}


def test_expired_cache_entry_is_ignored_and_removed(flaresolverr_env, fake_region, direct, solver):
    solver_calls, _ = solver
    fake_region.set(CACHE_KEY, valid_entry(valid_until=time.time() - 1))

    with provider_context("yavkanet"):
        response = requests.Session().get(URL)

    assert len(solver_calls) == 1
    assert response.text == "<html>solved</html>"


def test_cache_from_another_configuration_is_ignored(flaresolverr_env, fake_region, direct, solver):
    solver_calls, _ = solver
    fake_region.set(CACHE_KEY, valid_entry(generation="old-configuration"))

    with provider_context("yavkanet"):
        requests.Session().get(URL)

    assert len(solver_calls) == 1


def test_cookie_expiry_caps_validity(flaresolverr_env, fake_region, direct, solver):
    _, state = solver
    clearance_expiry = time.time() + 120
    state["payload"] = ok_payload(cookies=[{"name": "cf_clearance", "value": "c", "expires": clearance_expiry}])

    with provider_context("yavkanet"):
        requests.Session().get(URL)

    assert fake_region.get(CACHE_KEY)["valid_until"] == pytest.approx(clearance_expiry)


def test_reset_invalidates_cache_and_destroys_sessions(flaresolverr_env, fake_region, direct, solver):
    solver_calls, state = solver
    with provider_context("yavkanet"):
        requests.Session().get(URL)
    session_id = sp_http._flaresolverr_sessions["yavka.test"].session_id

    sp_http.reset_flaresolverr_state(wait=True)

    destroyed = [c for c in state["session_calls"] if c["cmd"] == "sessions.destroy"]
    assert [c["session"] for c in destroyed] == [session_id]
    assert sp_http._flaresolverr_sessions == {}
    assert fake_region.get(CACHE_KEY)["generation"] != sp_http._flaresolverr_generation
    assert sp_http._load_cached(CACHE_KEY) is None


def test_invalid_browser_page_falls_back_to_direct_request(flaresolverr_env, fake_region, direct, solver):
    direct_calls, _ = direct
    _, solver_state = solver
    solver_state["payload"] = ok_payload(url="chrome://new-tab-page/", response="<html>new tab</html>")

    with provider_context("yavkanet"):
        response = requests.Session().get(URL)

    assert response.content == b"direct"
    assert len(direct_calls) == 1
    assert fake_region.get(CACHE_KEY) is NO_VALUE


def test_flaresolverr_error_falls_back_to_direct_request(flaresolverr_env, fake_region, direct, solver):
    direct_calls, _ = direct
    _, solver_state = solver
    solver_state["payload"] = {"status": "error", "message": "Error solving the challenge"}

    with provider_context("yavkanet"):
        response = requests.Session().get(URL)

    assert response.content == b"direct"
    assert len(direct_calls) == 1


def test_flaresolverr_unreachable_falls_back_to_direct_request(flaresolverr_env, fake_region, direct, solver):
    direct_calls, _ = direct
    _, solver_state = solver
    solver_state["error"] = requests.ConnectionError("refused")

    with provider_context("yavkanet"):
        response = requests.Session().get(URL)

    assert response.content == b"direct"
    assert len(direct_calls) == 1


def test_form_post_uses_request_post(flaresolverr_env, fake_region, direct, solver):
    solver_calls, _ = solver

    with provider_context("yavkanet"):
        requests.Session().post(URL, data={"a": "b", "c": "d"})

    assert len(solver_calls) == 1
    assert solver_calls[0]["json"]["cmd"] == "request.post"
    assert solver_calls[0]["json"]["postData"] == "a=b&c=d"


def test_json_post_warms_cookies_from_site_root_then_sends_directly(flaresolverr_env, fake_region, direct, solver):
    direct_calls, _ = direct
    solver_calls, _ = solver

    with provider_context("yavkanet"):
        response = requests.Session().post(URL, json={"a": 1})

    assert len(solver_calls) == 1
    assert solver_calls[0]["json"]["cmd"] == "request.get"
    assert solver_calls[0]["json"]["url"] == "https://yavka.test/"
    assert len(direct_calls) == 1
    assert direct_calls[0].method == "POST"
    assert "cf_clearance=clearance-1" in direct_calls[0].headers["Cookie"]
    assert response.content == b"direct"


def test_non_get_post_methods_warm_cookies_then_send_directly(flaresolverr_env, fake_region, direct, solver):
    direct_calls, _ = direct
    solver_calls, _ = solver

    with provider_context("yavkanet"):
        requests.Session().delete(URL)

    assert [c["json"]["url"] for c in solver_calls] == ["https://yavka.test/"]
    assert len(direct_calls) == 1
    assert direct_calls[0].method == "DELETE"


def test_authorization_header_warms_cookies_and_sends_directly(flaresolverr_env, fake_region, direct, solver):
    direct_calls, _ = direct
    solver_calls, _ = solver

    session = requests.Session()
    session.headers["Authorization"] = "Bearer token"
    with provider_context("yavkanet"):
        session.get(URL)

    assert [c["json"]["url"] for c in solver_calls] == ["https://yavka.test/"]
    assert len(direct_calls) == 1
    assert "cf_clearance=clearance-1" in direct_calls[0].headers["Cookie"]
    assert direct_calls[0].headers["Authorization"] == "Bearer token"


@pytest.mark.parametrize("raw, expected", [
    ("http://fs:8191", "http://fs:8191/v1"),
    ("http://fs:8191/", "http://fs:8191/v1"),
    ("http://fs:8191/v1", "http://fs:8191/v1"),
    ("http://fs:8191/v1/", "http://fs:8191/v1"),
])
def test_endpoint_normalization(monkeypatch, raw, expected):
    monkeypatch.setenv("SZ_FLARESOLVERR_URL", raw)
    assert sp_http.get_flaresolverr_endpoint() == expected


def test_endpoint_is_none_when_unset(monkeypatch):
    monkeypatch.setenv("SZ_FLARESOLVERR_URL", "  ")
    assert sp_http.get_flaresolverr_endpoint() is None


@pytest.mark.parametrize("raw, expected", [("60", 60), ("12.5", 12), ("0", 1), ("", 60), ("abc", 60)])
def test_timeout_parsing(monkeypatch, raw, expected):
    monkeypatch.setenv("SZ_FLARESOLVERR_TIMEOUT", raw)
    assert sp_http.get_flaresolverr_timeout() == expected


@pytest.mark.parametrize("raw, expected", [("3", 3), ("0", 1), ("", 5), ("abc", 5)])
def test_max_sessions_parsing(monkeypatch, raw, expected):
    monkeypatch.setenv("SZ_FLARESOLVERR_MAX_SESSIONS", raw)
    assert sp_http.get_flaresolverr_max_sessions() == expected


def test_provider_names_are_normalized(monkeypatch):
    monkeypatch.setenv("SZ_FLARESOLVERR_PROVIDERS", " YavkaNet, ,subdl ")
    assert sp_http.get_flaresolverr_providers() == frozenset({"yavkanet", "subdl"})


def test_merge_cookie_header_overrides_by_name():
    merged = sp_http._merge_cookie_header("a=1; b=2", {"b": "3", "c": "4"})
    assert merged == "a=1; b=3; c=4"


def test_provider_context_restores_previous_value():
    with provider_context("Outer"):
        assert sp_http._flaresolverr_provider.get() == "outer"
        with provider_context(None):
            assert sp_http._flaresolverr_provider.get() is None
        assert sp_http._flaresolverr_provider.get() == "outer"
    assert sp_http._flaresolverr_provider.get() is None


def test_solution_body_is_reencoded_as_utf8(flaresolverr_env, fake_region, direct, solver):
    _, solver_state = solver
    solver_state["payload"] = ok_payload(response="<p>Titulky čšž</p>")

    with provider_context("yavkanet"):
        response = requests.Session().get(URL)

    assert response.text == "<p>Titulky čšž</p>"


def test_session_is_reused_for_the_same_domain(flaresolverr_env, fake_region, direct, solver):
    solver_calls, state = solver

    with provider_context("yavkanet"):
        requests.Session().get(URL)
        requests.Session().get(URL + "?page=2")

    creates = [c for c in state["session_calls"] if c["cmd"] == "sessions.create"]
    assert len(creates) == 1
    assert {call["json"]["session"] for call in solver_calls} == {creates[0]["session"]}
    assert solver_calls[0]["json"]["session_ttl_minutes"] == sp_http.FLARESOLVERR_SESSION_TTL_MINUTES


def test_unsupported_sessions_fall_back_to_sessionless_solve(flaresolverr_env, fake_region, direct, solver):
    solver_calls, state = solver
    state["session_error"] = True

    with provider_context("yavkanet"):
        response = requests.Session().get(URL)

    assert response.text == "<html>solved</html>"
    assert "session" not in solver_calls[0]["json"]


def test_session_problem_renews_session_and_retries(flaresolverr_env, fake_region, direct, solver):
    solver_calls, state = solver
    state["fail_solves"] = 1
    state["fail_message"] = "Session does not exist"

    with provider_context("yavkanet"):
        response = requests.Session().get(URL)

    assert response.text == "<html>solved</html>"
    assert len(solver_calls) == 2
    assert solver_calls[0]["json"]["session"] != solver_calls[1]["json"]["session"]
    assert [c["cmd"] for c in state["session_calls"]].count("sessions.create") == 2


def test_failed_solve_is_not_retried(flaresolverr_env, fake_region, direct, solver):
    solver_calls, state = solver
    state["fail_solves"] = 1

    with provider_context("yavkanet"):
        response = requests.Session().get(URL)

    assert response.content == b"direct"
    assert len(solver_calls) == 1
    assert [c["cmd"] for c in state["session_calls"]].count("sessions.create") == 1


def test_custom_header_that_cannot_be_solved_logs_error(flaresolverr_env, fake_region, direct, solver, caplog):
    direct_calls, _ = direct
    _, state = solver
    state["fail_solves"] = 1

    session = requests.Session()
    session.headers["Referer"] = "https://yavka.test/"
    with caplog.at_level(logging.ERROR, logger="subliminal_patch.http"):
        with provider_context("yavkanet"):
            response = session.get(URL)

    assert response.content == b"direct"
    assert len(direct_calls) == 1
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "Referer" in errors[0].getMessage()


def test_no_error_logged_without_custom_headers(flaresolverr_env, fake_region, direct, solver, caplog):
    _, state = solver
    state["fail_solves"] = 1

    with caplog.at_level(logging.ERROR, logger="subliminal_patch.http"):
        with provider_context("yavkanet"):
            requests.Session().get(URL)

    assert [r for r in caplog.records if r.levelno == logging.ERROR] == []


def test_solve_outcome_is_logged(flaresolverr_env, fake_region, direct, solver, caplog):
    with caplog.at_level(logging.DEBUG, logger="subliminal_patch.http"):
        with provider_context("yavkanet"):
            requests.Session().get(URL)

    messages = [r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG]
    assert any("solved in" in m and "outcome: ok" in m for m in messages)


def test_challenge_still_present_after_solve_is_not_cached(flaresolverr_env, fake_region, direct, solver):
    direct_calls, _ = direct
    _, state = solver
    state["payload"] = ok_payload(status=403, response="<title>Just a moment...</title>")

    with provider_context("yavkanet"):
        response = requests.Session().get(URL)

    assert response.content == b"direct"
    assert len(direct_calls) == 1
    assert fake_region.get(CACHE_KEY) is NO_VALUE


def test_error_status_is_returned_but_cookies_not_cached(flaresolverr_env, fake_region, direct, solver):
    _, state = solver
    state["payload"] = ok_payload(status=404, response="<html>not found</html>")

    with provider_context("yavkanet"):
        response = requests.Session().get(URL)

    assert response.status_code == 404
    assert response.text == "<html>not found</html>"
    assert fake_region.get(CACHE_KEY) is NO_VALUE


def test_server_error_after_solve_falls_back_to_direct(flaresolverr_env, fake_region, direct, solver):
    direct_calls, _ = direct
    _, state = solver
    state["payload"] = ok_payload(status=500, response="<html>error</html>")

    with provider_context("yavkanet"):
        response = requests.Session().get(URL)

    assert response.content == b"direct"
    assert len(direct_calls) == 1


def test_concurrent_requests_to_one_domain_solve_once(flaresolverr_env, fake_region, direct, solver):
    solver_calls, state = solver
    direct_calls, direct_state = direct
    state["solve_delay"] = 0.2
    # the direct request made after the solve gets the solved page's cookies, so return a non-challenge page
    results = []

    def worker():
        with provider_context("yavkanet"):
            results.append(requests.Session().get(URL + "?" + str(threading.get_ident())))

    threads = [threading.Thread(target=worker) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert len(results) == 3
    assert len(solver_calls) == 1


def test_unreachable_instance_opens_breaker_and_is_skipped(flaresolverr_env, fake_region, direct, solver):
    direct_calls, _ = direct
    solver_calls, state = solver
    state["error"] = requests.ConnectionError("refused")

    for index in range(5):
        with provider_context("yavkanet"):
            requests.Session().get(URL + f"?{index}")
        if sp_http._flaresolverr_unavailable():
            break
    assert sp_http._flaresolverr_unavailable()

    attempts = len(solver_calls)
    with provider_context("yavkanet"):
        response = requests.Session().get(URL + "?after")
    assert len(solver_calls) == attempts
    assert response.content == b"direct"


def test_breaker_closes_after_cooldown(flaresolverr_env, fake_region, direct, solver):
    sp_http._flaresolverr_open_until = sp_http.time.monotonic() - 1

    assert not sp_http._flaresolverr_unavailable()


def test_success_restarts_the_failure_count(flaresolverr_env, fake_region, direct, solver):
    sp_http._record_flaresolverr_outage()
    sp_http._record_flaresolverr_outage()
    with provider_context("yavkanet"):
        requests.Session().get(URL)
    sp_http._record_flaresolverr_outage()

    assert not sp_http._flaresolverr_unavailable()


def test_session_cap_closes_least_recently_used_session(monkeypatch, flaresolverr_env, fake_region, direct, solver):
    _, state = solver
    monkeypatch.setenv("SZ_FLARESOLVERR_MAX_SESSIONS", "2")

    for host in ("a.test", "b.test"):
        with provider_context("yavkanet"):
            requests.Session().get(f"https://{host}/page")
    oldest = sp_http._flaresolverr_sessions["a.test"].session_id
    with provider_context("yavkanet"):
        requests.Session().get("https://c.test/page")

    assert set(sp_http._flaresolverr_sessions) == {"b.test", "c.test"}
    destroyed = [c["session"] for c in state["session_calls"] if c["cmd"] == "sessions.destroy"]
    assert destroyed == [oldest]


def test_site_without_cookies_is_not_warmed_again(flaresolverr_env, fake_region, direct, solver):
    solver_calls, state = solver
    state["payload"] = ok_payload(cookies=[])

    with provider_context("yavkanet"):
        requests.Session().delete(URL)
        requests.Session().delete(URL + "?second")

    assert [c["json"]["url"] for c in solver_calls] == ["https://yavka.test/"]


def test_reset_without_wait_closes_sessions_in_background(flaresolverr_env, fake_region, direct, solver):
    _, state = solver
    with provider_context("yavkanet"):
        requests.Session().get(URL)

    thread = sp_http.reset_flaresolverr_state()
    assert thread is not None
    thread.join(timeout=5)

    assert [c["cmd"] for c in state["session_calls"]].count("sessions.destroy") == 1
    assert sp_http._flaresolverr_sessions == {}
