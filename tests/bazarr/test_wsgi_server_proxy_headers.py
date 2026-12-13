# -*- coding: utf-8 -*-
"""
Tests the reverse proxy handling: the trusted proxy rules applied to the WSGI environ, the real Waitress server with
the middleware in front of it, and the Socket.IO origin check of the application behind a TLS-terminating proxy.
"""
import http.client
import json
import logging
import threading

import pytest

from app import app as app_module
from app import config
from app.proxy_headers import (ForwardedHeadersMiddleware, apply_forwarded_headers, trusted_proxy_error)
from app.wsgi_server import create_web_server

LOOPBACK = '127.0.0.1'
HANDSHAKE = '/api/socket.io/?EIO=4&transport=polling'


def make_environ(peer: str, headers: dict[str, str] | None = None) -> dict[str, str]:
    """Build the parts of a WSGI environ that the forwarded headers handling reads and writes."""
    environ = {'REMOTE_ADDR': peer, 'wsgi.url_scheme': 'http'}
    for name, value in (headers or {}).items():
        environ['HTTP_' + name.upper().replace('-', '_')] = value
    return environ


def apply(peer: str, trusted: list[str], headers: dict[str, str] | None = None) -> dict[str, str]:
    """Apply the trusted proxy list to a request from ``peer`` and return the resulting environ."""
    environ = make_environ(peer, headers)
    apply_forwarded_headers(environ, trusted)
    return environ


# Unconfigured: existing installs

def test_unconfigured_applies_forwarded_proto_from_any_peer():
    environ = apply('203.0.113.5', [], {'X-Forwarded-Proto': 'https'})

    assert environ['wsgi.url_scheme'] == 'https'


def test_unconfigured_strips_forwarded_for_and_host():
    environ = apply('203.0.113.5', [], {'X-Forwarded-Proto': 'https', 'X-Forwarded-For': '198.51.100.7',
                                        'X-Forwarded-Host': 'attacker.example'})

    assert environ['REMOTE_ADDR'] == '203.0.113.5'
    assert 'HTTP_X_FORWARDED_FOR' not in environ
    assert 'HTTP_X_FORWARDED_HOST' not in environ


@pytest.mark.parametrize('trusted', [[], ['', '  ']])
def test_blank_entries_behave_as_unconfigured(trusted):
    environ = apply('203.0.113.5', trusted, {'X-Forwarded-Proto': 'https', 'X-Forwarded-For': '198.51.100.7'})

    assert environ['wsgi.url_scheme'] == 'https'
    assert environ['REMOTE_ADDR'] == '203.0.113.5'


# Configured: IP addresses and CIDR networks

def test_trusted_cidr_network_applies_scheme_and_client():
    environ = apply('172.18.0.5', ['172.16.0.0/12'], {'X-Forwarded-Proto': 'https',
                                                       'X-Forwarded-For': '198.51.100.7'})

    assert environ['wsgi.url_scheme'] == 'https'
    assert environ['REMOTE_ADDR'] == '198.51.100.7'


def test_peer_outside_cidr_network_is_untrusted():
    environ = apply('172.32.0.1', ['172.16.0.0/12'], {'X-Forwarded-Proto': 'https',
                                                       'X-Forwarded-For': '198.51.100.7'})

    assert environ['wsgi.url_scheme'] == 'http'
    assert environ['REMOTE_ADDR'] == '172.32.0.1'
    assert 'HTTP_X_FORWARDED_FOR' not in environ


def test_single_address_trusts_only_that_host():
    trusted = apply('192.168.1.10', ['192.168.1.10'], {'X-Forwarded-Proto': 'https'})
    other = apply('192.168.1.11', ['192.168.1.10'], {'X-Forwarded-Proto': 'https'})

    assert trusted['wsgi.url_scheme'] == 'https'
    assert other['wsgi.url_scheme'] == 'http'


def test_ipv4_mapped_peer_matches_ipv4_network():
    environ = apply('::ffff:10.0.0.1', ['10.0.0.0/8'], {'X-Forwarded-Proto': 'https',
                                                         'X-Forwarded-For': '198.51.100.7'})

    assert environ['REMOTE_ADDR'] == '198.51.100.7'


def test_untrusted_peer_has_all_forwarded_headers_removed():
    environ = apply('203.0.113.5', ['10.0.0.0/8'], {'X-Forwarded-Proto': 'https', 'X-Forwarded-For': '10.9.9.9',
                                                     'X-Forwarded-Host': 'attacker.example'})

    assert environ['wsgi.url_scheme'] == 'http'
    assert environ['REMOTE_ADDR'] == '203.0.113.5'
    assert 'HTTP_X_FORWARDED_PROTO' not in environ
    assert 'HTTP_X_FORWARDED_FOR' not in environ
    assert 'HTTP_X_FORWARDED_HOST' not in environ


def test_forwarded_host_is_removed_even_from_trusted_peer():
    environ = apply('10.0.0.1', ['10.0.0.0/8'], {'X-Forwarded-Host': 'attacker.example'})

    assert 'HTTP_X_FORWARDED_HOST' not in environ


def test_client_is_rightmost_untrusted_hop_through_a_proxy_chain():
    environ = apply('10.0.0.1', ['10.0.0.0/8'], {'X-Forwarded-For': '198.51.100.7, 10.0.0.9'})

    assert environ['REMOTE_ADDR'] == '198.51.100.7'


def test_chain_of_trusted_hops_uses_leftmost_address():
    environ = apply('10.0.0.1', ['10.0.0.0/8'], {'X-Forwarded-For': '10.0.0.9'})

    assert environ['REMOTE_ADDR'] == '10.0.0.9'


def test_wildcard_trusts_any_peer():
    environ = apply('203.0.113.5', ['*'], {'X-Forwarded-Proto': 'https', 'X-Forwarded-For': '198.51.100.7'})

    assert environ['wsgi.url_scheme'] == 'https'
    assert environ['REMOTE_ADDR'] == '198.51.100.7'


def test_malformed_forwarded_for_keeps_the_peer_as_client():
    environ = apply('10.0.0.1', ['10.0.0.0/8'],
                    {'X-Forwarded-Proto': 'https', 'X-Forwarded-For': 'garbage, 198.51.100.7'})

    assert environ['wsgi.url_scheme'] == 'https'
    assert environ['REMOTE_ADDR'] == '10.0.0.1'


@pytest.mark.parametrize('proto, expected', [
    ('https', 'https'),
    ('HTTP, HTTPS', 'https'),
    ('javascript', 'http'),
    ('', 'http'),
])
def test_forwarded_proto_must_be_http_or_https(proto, expected):
    environ = apply('10.0.0.1', ['10.0.0.0/8'], {'X-Forwarded-Proto': proto})

    assert environ['wsgi.url_scheme'] == expected


@pytest.mark.parametrize('value, error', [
    ('', False),
    ('*', False),
    ('10.0.0.2', False),
    ('::1', False),
    ('172.17.0.0/16', False),
    ('192.168.1.5/24', False),
    ('10.0.0.0/33', True),
    ('bazarr.example.com', True),
    ('caddy.internal', True),
])
def test_trusted_proxy_error(value, error):
    assert (trusted_proxy_error(value) is not None) is error


# Real Waitress server with the middleware in front of an echo application

def echo_app(environ, start_response):
    """Report the WSGI environ values that the forwarded headers handling is responsible for."""
    body = json.dumps({
        'scheme': environ['wsgi.url_scheme'],
        'remote_addr': environ.get('REMOTE_ADDR'),
        'x_forwarded_for': environ.get('HTTP_X_FORWARDED_FOR'),
    }).encode()
    start_response('200 OK', [('Content-Type', 'application/json'), ('Content-Length', str(len(body)))])
    return [body]


def serve(server) -> None:
    """Run the server loop and ignore the EBADF raised when ``close()`` tears down its socket during shutdown."""
    try:
        server.run()
    except OSError:
        pass


@pytest.fixture
def start_server():
    """Start a Waitress server on a free loopback port and return a function that yields its port."""
    running = []

    def start(app, trusted=None):
        """Serve ``app``, behind the forwarded headers middleware unless ``trusted`` is None."""
        wrapped = app if trusted is None else ForwardedHeadersMiddleware(app, lambda: trusted)
        server = create_web_server(wrapped, host=LOOPBACK, port=0)
        thread = threading.Thread(target=serve, args=(server,), daemon=True)
        thread.start()
        running.append((server, thread))
        return server.effective_port

    yield start

    for server, thread in running:
        server.close()
        thread.join(timeout=5)


def send(port: int, headers: dict[str, str], path: str = '/') -> tuple[int, bytes]:
    """Send a GET request and return the status code and the raw response body."""
    connection = http.client.HTTPConnection(LOOPBACK, port, timeout=5)
    try:
        connection.request('GET', path, headers=headers)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def send_json(port: int, headers: dict[str, str]) -> dict:
    """Send a GET request to the echo application and return its decoded JSON body."""
    _, body = send(port, headers)
    return json.loads(body)


def test_waitress_passes_forwarded_headers_to_the_middleware(start_server):
    port = start_server(echo_app, [LOOPBACK])

    body = send_json(port, {'X-Forwarded-Proto': 'https', 'X-Forwarded-For': '203.0.113.9'})

    assert body['scheme'] == 'https'
    assert body['remote_addr'] == '203.0.113.9'


def test_waitress_with_cidr_trust_from_loopback(start_server):
    port = start_server(echo_app, ['127.0.0.0/8'])

    body = send_json(port, {'X-Forwarded-Proto': 'https'})

    assert body['scheme'] == 'https'


def test_waitress_with_cidr_not_matching_loopback_strips_headers(start_server):
    port = start_server(echo_app, ['10.0.0.0/8'])

    body = send_json(port, {'X-Forwarded-Proto': 'https', 'X-Forwarded-For': '203.0.113.9'})

    assert body['scheme'] == 'http'
    assert body['remote_addr'] == LOOPBACK
    assert body['x_forwarded_for'] is None


def test_waitress_unconfigured_applies_proto_only(start_server):
    port = start_server(echo_app, [])

    body = send_json(port, {'X-Forwarded-Proto': 'https', 'X-Forwarded-For': '203.0.113.9'})

    assert body['scheme'] == 'https'
    assert body['remote_addr'] == LOOPBACK
    assert body['x_forwarded_for'] is None


# Socket.IO origin check of the real application, with the trusted proxies taken from settings

@pytest.fixture
def bazarr_app():
    """Build the real Bazarr WSGI application with its forwarded headers and Socket.IO middleware."""
    from app.database import database

    database.close()
    return app_module.create_app()


@pytest.fixture
def trusted_settings(monkeypatch):
    """Return a function that sets ``general.trusted_proxy`` for the application under test."""
    def set_trusted(values):
        monkeypatch.setattr(config.settings.general, 'trusted_proxy', values)
    return set_trusted


@pytest.mark.parametrize('trusted', [[], [LOOPBACK], ['127.0.0.0/8'], ['*']])
def test_socketio_handshake_over_https_proxy_is_accepted(bazarr_app, start_server, trusted_settings, trusted):
    trusted_settings(trusted)
    port = start_server(bazarr_app, trusted=None)
    headers = {'Host': 'localhost', 'Origin': 'https://localhost', 'X-Forwarded-Proto': 'https'}

    status, _ = send(port, headers, HANDSHAKE)

    assert status == 200


def test_socketio_handshake_refused_when_proxy_scheme_is_not_applied(bazarr_app, start_server, trusted_settings):
    trusted_settings([])
    port = start_server(bazarr_app, trusted=None)
    headers = {'Host': 'localhost', 'Origin': 'https://localhost'}

    status, _ = send(port, headers, HANDSHAKE)

    assert status == 400


def test_socketio_handshake_refused_when_proxy_address_does_not_match(bazarr_app, start_server, trusted_settings):
    trusted_settings(['10.255.255.0/24'])
    port = start_server(bazarr_app, trusted=None)
    headers = {'Host': 'localhost', 'Origin': 'https://localhost', 'X-Forwarded-Proto': 'https'}

    status, _ = send(port, headers, HANDSHAKE)

    assert status == 400


def test_unconfigured_proxy_logs_warning(trusted_settings, caplog):
    trusted_settings([])

    with caplog.at_level(logging.WARNING):
        app_module.create_app()

    assert 'general.trusted_proxy is empty' in caplog.text
