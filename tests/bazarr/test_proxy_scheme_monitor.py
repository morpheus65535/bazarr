# -*- coding: utf-8 -*-
"""
Tests for the detection of Socket.IO handshakes refused because the reverse proxy scheme was not applied.
"""
import pytest

from app import proxy_monitor
from app.proxy_monitor import ProxySchemeMonitorMiddleware, is_scheme_mismatch, scheme_mismatch_count


@pytest.fixture(autouse=True)
def clean_count():
    """Start every test with a zero mismatch count."""
    proxy_monitor.reset_scheme_mismatch_count()
    yield
    proxy_monitor.reset_scheme_mismatch_count()


def socket_environ(origin: str | None, host: str = 'bazarr.example.com', scheme: str = 'http',
                   path: str = '/api/socket.io/') -> dict[str, str]:
    """Build the WSGI environ fields that the monitor reads."""
    environ = {'PATH_INFO': path, 'HTTP_HOST': host, 'wsgi.url_scheme': scheme}
    if origin is not None:
        environ['HTTP_ORIGIN'] = origin
    return environ


@pytest.mark.parametrize('environ, expected', [
    (socket_environ('https://bazarr.example.com'), True),
    (socket_environ('https://BAZARR.example.com', host='bazarr.example.com'), True),
    (socket_environ('https://bazarr.example.com', scheme='https'), False),
    (socket_environ('http://bazarr.example.com', scheme='http'), False),
    (socket_environ(None), False),
    (socket_environ('https://other.example.com'), False),
    (socket_environ('null'), False),
    (socket_environ('https://bazarr.example.com', path='/api/system/status'), False),
])
def test_is_scheme_mismatch(environ, expected):
    assert is_scheme_mismatch(environ) is expected


def test_middleware_counts_only_mismatched_socket_requests():
    calls = []

    def app(environ, start_response):
        calls.append(environ)
        return [b'']

    middleware = ProxySchemeMonitorMiddleware(app)
    middleware(socket_environ('https://bazarr.example.com'), lambda *args: None)
    middleware(socket_environ('https://bazarr.example.com', scheme='https'), lambda *args: None)
    middleware(socket_environ('https://bazarr.example.com', path='/api/system/status'), lambda *args: None)

    assert scheme_mismatch_count() == 1
    assert len(calls) == 3


def test_middleware_passes_response_through():
    middleware = ProxySchemeMonitorMiddleware(lambda environ, start_response: [b'payload'])

    assert list(middleware(socket_environ(None), lambda *args: None)) == [b'payload']
