# coding=utf-8

"""
Detection of Socket.IO handshakes refused because the reverse proxy scheme was not applied.

Behind a TLS-terminating proxy, the browser sends ``Origin: https://host`` while Bazarr sees ``http`` unless the
proxy headers are trusted. Engineio then refuses the handshake with a 400. This module counts those requests so that
the health check can report the misconfiguration instead of leaving the user with a generic connection error.
"""

import threading
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urlsplit

_lock = threading.Lock()
_scheme_mismatches = 0


def is_scheme_mismatch(environ: dict[str, Any]) -> bool:
    """
    Tell whether a Socket.IO request has an ``Origin`` on the same host with a different scheme than the request.

    :param environ: WSGI environ of the incoming request, after the WSGI server applied any trusted proxy headers.
    :returns: ``True`` for a Socket.IO request whose ``Origin`` host equals ``Host`` but whose scheme differs from
        ``wsgi.url_scheme``, ``False`` otherwise.
    """
    if '/socket.io' not in environ.get('PATH_INFO', ''):
        return False
    origin = environ.get('HTTP_ORIGIN')
    if not origin:
        return False
    parsed = urlsplit(origin)
    if parsed.scheme not in ('http', 'https'):
        return False
    if parsed.netloc.lower() != environ.get('HTTP_HOST', '').lower():
        return False
    return parsed.scheme != environ.get('wsgi.url_scheme')


def scheme_mismatch_count() -> int:
    """
    Return how many Socket.IO handshakes were refused with a scheme mismatch since startup.

    :returns: The number of recorded mismatches.
    """
    with _lock:
        return _scheme_mismatches


def reset_scheme_mismatch_count() -> None:
    """
    Clear the recorded mismatch count.

    :returns: None
    """
    global _scheme_mismatches
    with _lock:
        _scheme_mismatches = 0


class ProxySchemeMonitorMiddleware:
    """WSGI middleware that counts Socket.IO requests whose ``Origin`` scheme does not match the request scheme."""

    def __init__(self, app: Callable[..., Iterable[bytes]]) -> None:
        """
        :param app: WSGI application to wrap.
        """
        self.app = app

    def __call__(self, environ: dict[str, Any], start_response: Callable[..., Any]) -> Iterable[bytes]:
        """
        Record a scheme mismatch if the request has one, then pass the request on.

        :param environ: WSGI environ of the incoming request.
        :param start_response: WSGI start_response callable.
        :returns: The response iterable of the wrapped application.
        """
        global _scheme_mismatches
        if is_scheme_mismatch(environ):
            with _lock:
                _scheme_mismatches += 1
        return self.app(environ, start_response)
