# -*- coding: utf-8 -*-
"""
Checks that the client address written to the log on login attempts comes from the WSGI remote address, so a client
cannot choose the logged address by sending its own forwarded headers.
"""
import logging
from types import SimpleNamespace
from unittest.mock import patch

from bazarr.utilities import helper


def make_request(remote_addr: str, environ: dict[str, str]) -> SimpleNamespace:
    """Build the minimal request object used by ``check_credentials``."""
    return SimpleNamespace(remote_addr=remote_addr, environ=environ)


def test_failed_login_logs_remote_addr_not_spoofed_headers(caplog):
    request = make_request('10.0.0.5', {'HTTP_X_FORWARDED_FOR': '6.6.6.6', 'HTTP_X_REAL_IP': '7.7.7.7'})

    with patch.object(helper, '_verify_user_password', return_value=False), caplog.at_level(logging.INFO):
        assert helper.check_credentials('user', 'bad', request) is False

    assert 'Failed authentication from 10.0.0.5 for user user' in caplog.text
    assert '6.6.6.6' not in caplog.text
    assert '7.7.7.7' not in caplog.text


def test_successful_login_logs_remote_addr_not_spoofed_headers(caplog):
    request = make_request('10.0.0.5', {'HTTP_X_FORWARDED_FOR': '6.6.6.6'})

    with patch.object(helper, '_verify_user_password', return_value=True), caplog.at_level(logging.INFO):
        assert helper.check_credentials('user', 'good', request) is True

    assert 'Successful authentication from 10.0.0.5 for user user' in caplog.text
    assert '6.6.6.6' not in caplog.text
