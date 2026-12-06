# -*- coding: utf-8 -*-
"""
Tests for the Host header allowlist in ``app.host_check`` and its wiring in ``create_app()``.
"""
import pytest

from app.host_check import (HostCheckMiddleware, effective_allowed_hosts, is_allowed_host, lockout_message,
                            normalize_host_names)

HANDSHAKE = '/api/socket.io/?EIO=4&transport=polling'
ALLOWED = ['localhost', '127.0.0.1', '::1', 'bazarr.lan', '.example.lan']


@pytest.mark.parametrize('host, expected', [
    ('localhost', True),
    ('localhost:6767', True),
    ('LOCALHOST:6767', True),
    ('127.0.0.1:6767', True),
    ('[::1]:6767', True),
    ('::1', True),
    ('bazarr.lan:6767', True),
    ('bazarr.lan.', True),
    ('rebind-test.example:6767', False),
    ('localhost.evil.example:6767', False),
    ('bazarr.lan.evil.example', False),
    ('127.0.0.2', False),
    ('192.168.1.10:6767', False),
    ('example.lan', True),
    ('sub.example.lan', True),
    ('a.b.example.lan:8080', True),
    ('', True),
    (None, True),
])
def test_is_allowed_host(host, expected):
    assert is_allowed_host(host, ALLOWED) is expected


def test_empty_allow_list_accepts_any_host():
    assert is_allowed_host('rebind-test.example:6767', [])


def test_normalize_host_names():
    assert normalize_host_names([' Bazarr.LAN. ', '', '  ', '.Example.lan']) == ['bazarr.lan', '.example.lan']


@pytest.mark.parametrize('configured, listen_ip, expected', [
    (['localhost'], '*', ['localhost']),
    (['localhost'], '192.168.1.10', ['localhost', '192.168.1.10']),
    (['localhost', '192.168.1.10'], '192.168.1.10', ['localhost', '192.168.1.10']),
    ([], '192.168.1.10', []),
    ([], '*', []),
    (['localhost', '*'], '*', []),
    (['localhost'], '0.0.0.0', ['localhost']),
])
def test_effective_allowed_hosts(configured, listen_ip, expected):
    assert effective_allowed_hosts(configured, listen_ip) == expected


def _ok_app(environ, start_response):
    start_response('200 OK', [('Content-Type', 'text/plain')])
    return [b'ok']


def _call(app, host):
    captured = {}

    def start_response(status, headers):
        captured['status'] = status

    environ = {'REQUEST_METHOD': 'GET', 'PATH_INFO': '/', 'wsgi.url_scheme': 'http'}
    if host is not None:
        environ['HTTP_HOST'] = host
    body = b''.join(app(environ, start_response))
    return captured['status'], body


def test_middleware_refuses_unlisted_host_and_passes_listed_host():
    app = HostCheckMiddleware(_ok_app, lambda: ['localhost'])
    assert _call(app, 'rebind-test.example:6767')[0] == '400 BAD REQUEST'
    assert _call(app, 'localhost:6767') == ('200 OK', b'ok')


def test_middleware_ignores_forwarded_host():
    app = HostCheckMiddleware(_ok_app, lambda: ['localhost'])
    status, _ = _call(app, 'rebind-test.example:6767')
    assert status == '400 BAD REQUEST'


@pytest.fixture
def make_client(monkeypatch):
    """Build the real application with the host settings set by the test and return its test client."""
    from app import app as app_module, config
    from app.database import database
    from api import api_bp

    def build(allowed_hosts: list[str], listen_ip: str = '*'):
        database.close()
        monkeypatch.setattr(config.settings.general, 'allowed_hosts', allowed_hosts)
        monkeypatch.setattr(config.settings.general, 'ip', listen_ip)
        monkeypatch.setattr(config.settings.cors, 'enabled', False)
        app = app_module.create_app()
        app.register_blueprint(api_bp, url_prefix='/api')
        return app.test_client()

    return build


def test_app_refuses_rebinding_host_for_http(make_client):
    client = make_client(['localhost'])
    assert client.get('/api/system/ping', headers={'Host': 'rebind-test.example:6767'}).status_code == 400
    assert client.get('/api/system/ping', headers={'Host': 'localhost:6767'}).status_code == 200


def test_app_refuses_rebinding_host_for_socketio(make_client):
    client = make_client(['localhost'])
    assert client.get(HANDSHAKE, headers={'Host': 'rebind-test.example:6767',
                                          'Origin': 'http://rebind-test.example:6767'}).status_code == 400
    assert client.get(HANDSHAKE, headers={'Host': 'localhost:6767',
                                          'Origin': 'http://localhost:6767'}).status_code == 200


def test_app_keeps_listen_address_when_list_is_restricted(make_client):
    client = make_client(['localhost'], listen_ip='192.168.1.10')
    assert client.get('/api/system/ping', headers={'Host': '192.168.1.10:6767'}).status_code == 200
    assert client.get('/api/system/ping', headers={'Host': '192.168.1.11:6767'}).status_code == 400


def test_app_accepts_any_host_when_list_is_empty(make_client):
    client = make_client([])
    assert client.get('/api/system/ping', headers={'Host': 'rebind-test.example:6767'}).status_code == 200


def test_middleware_applies_changes_without_restart():
    allowed = ['localhost']
    app = HostCheckMiddleware(_ok_app, lambda: allowed)
    assert _call(app, 'bazarr.lan:6767')[0] == '400 BAD REQUEST'
    allowed.append('bazarr.lan')
    assert _call(app, 'bazarr.lan:6767') == ('200 OK', b'ok')


@pytest.mark.parametrize('configured, listen_ip, host, expected_refused', [
    (['bazarr.lan'], '*', 'localhost:6767', True),
    (['bazarr.lan', 'localhost'], '*', 'localhost:6767', False),
    (['bazarr.lan'], '192.168.1.10', '192.168.1.10:6767', False),
    ([], '*', 'localhost:6767', False),
    (['bazarr.lan'], '*', None, False),
])
def test_lockout_message(configured, listen_ip, host, expected_refused):
    message = lockout_message(configured, listen_ip, host)
    assert (message is not None) is expected_refused
    if message is not None:
        assert host in message
