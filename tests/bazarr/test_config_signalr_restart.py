# -*- coding: utf-8 -*-
"""
Tests for restarting live update clients from the settings save path in app/config.py.

The clients are fakes, so no SignalR or SSE connection is made.
"""
import logging
import threading
import time

from app.config import _restart_client_in_background


def _wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class _BlockingClient:
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.restarts = 0

    def restart(self):
        self.restarts += 1
        self.started.set()
        # stands in for a reconnect loop that keeps retrying while the arr instance is down
        assert self.release.wait(5), "test did not release the client"


class _FailingClient:
    def restart(self):
        raise RuntimeError("connection refused")


def test_restart_returns_while_client_is_still_reconnecting():
    client = _BlockingClient()

    started_at = time.monotonic()
    _restart_client_in_background(client, "Sonarr SignalR")

    # the settings request thread gets control back while restart() is still blocked
    assert time.monotonic() - started_at < 1
    assert client.started.wait(5)
    client.release.set()


def test_restart_failure_is_logged_and_not_raised(caplog):
    caplog.set_level(logging.ERROR)

    _restart_client_in_background(_FailingClient(), "Radarr SignalR")

    assert _wait_until(lambda: any("cannot restart the Radarr SignalR client" in record.getMessage()
                                   for record in caplog.records))
    record = next(record for record in caplog.records if "cannot restart the Radarr SignalR client" in record.getMessage())
    assert record.exc_info is not None
