# coding=utf-8
"""
Host header allowlist that stops DNS rebinding attacks against Bazarr.

A rebinding page reaches Bazarr under a name it controls, so the Host header carries that name. Only the configured
host names are answered. X-Forwarded-Host is deliberately not read: a page can set it on same-origin requests, so
trusting it would let the check be bypassed.
"""

import logging
from collections.abc import Callable, Iterable

logger = logging.getLogger(__name__)

WILDCARD_HOSTS = frozenset({'*', '0.0.0.0', '::'})


def normalize_host_names(values: list[str]) -> list[str]:
    """
    Normalize configured host names for comparison with the Host header.

    :param values: Host names from the configuration, such as ``bazarr.lan`` or ``.example.lan``.
    :returns: Lowercase names without surrounding spaces, trailing dots or blank entries.
    """
    return [value.strip().lower().rstrip('.') for value in values if value and value.strip()]


def effective_allowed_hosts(configured: list[str], listen_ip: str) -> list[str]:
    """
    Build the list of host names that are answered.

    The listen address is always added when it is a specific IP, so that a user who restricts the list does not lock
    themselves out of the address Bazarr is bound to. An empty list, or a list containing ``*``, disables the check.

    :param configured: Host names from ``general.allowed_hosts``.
    :param listen_ip: Value of ``general.ip``.
    :returns: Host names to accept, or an empty list when the check is disabled.
    """
    names = normalize_host_names(configured)
    if not names or '*' in names:
        return []
    listen = listen_ip.strip().lower()
    if listen and listen not in WILDCARD_HOSTS and listen not in names:
        names.append(listen)
    return names


def _host_name(host_header: str) -> str:
    """
    Strip the port from a Host header value, keeping IPv6 literals intact.

    :param host_header: Host header value, such as ``localhost:6767``, ``[::1]:6767`` or ``::1``.
    :returns: Lowercase host name without port or brackets.
    """
    value = host_header.strip().lower()
    if value.startswith('['):
        end = value.find(']')
        return value[1:end].rstrip('.') if end != -1 else value
    if value.count(':') == 1:
        return value.split(':', 1)[0].rstrip('.')
    return value.rstrip('.')


def is_allowed_host(host_header: str | None, allowed: list[str]) -> bool:
    """
    Tell whether a request for this Host header should be answered.

    A name starting with a dot allows that domain and its subdomains. A missing Host header is accepted, because
    browsers always send one and the header cannot carry a rebinding name without it.

    :param host_header: Value of the Host header, None when absent.
    :param allowed: Normalized host names from :func:`effective_allowed_hosts`. An empty list accepts every host.
    :returns: True when the request is answered.
    """
    if not allowed or not host_header:
        return True
    name = _host_name(host_header)
    for entry in allowed:
        if entry.startswith('.'):
            if name == entry[1:] or name.endswith(entry):
                return True
        elif name == entry:
            return True
    return False


def lockout_message(configured: list[str], listen_ip: str, host_header: str | None) -> str | None:
    """
    Describe why saving a host list would refuse the browser that is saving it, if it would.

    :param configured: Host names submitted with the settings form.
    :param listen_ip: Listen address submitted with the settings form.
    :param host_header: Host header of the request that saves the settings.
    :returns: Message to show the user, or None when the saved list keeps the current host allowed.
    """
    allowed = effective_allowed_hosts(configured, listen_ip)
    if is_allowed_host(host_header, allowed):
        return None
    return (f'The allowed hosts list would refuse this address ({host_header}), so the change was not saved. '
            'Add this host name to the list, or leave the list empty.')


class HostCheckMiddleware:
    """
    WSGI middleware that answers 400 Bad Request for requests whose Host header is not allowed.

    It wraps the whole application, so it also covers the Socket.IO middleware, which answers before Flask runs.
    """

    def __init__(self, app: Callable[[dict, Callable], Iterable[bytes]],
                 allowed: Callable[[], list[str]]) -> None:
        """
        :param app: WSGI application to protect.
        :param allowed: Callable returning the normalized host names to accept. It is called on every request, so
            changes to the settings apply without a restart.
        """
        self.app = app
        self.allowed = allowed

    def __call__(self, environ: dict, start_response: Callable) -> Iterable[bytes]:
        """
        Pass allowed requests to the wrapped application and refuse the others.

        :param environ: WSGI environ.
        :param start_response: WSGI start_response callable.
        :returns: The wrapped application's response, or a 400 response.
        """
        host = environ.get('HTTP_HOST')
        if is_allowed_host(host, self.allowed()):
            return self.app(environ, start_response)
        logger.warning('Refused request for host %r, which is not in general.allowed_hosts', (host or '')[:255])
        body = b'Bad Request: host not allowed'
        start_response('400 BAD REQUEST', [('Content-Type', 'text/plain; charset=utf-8'),
                                           ('Content-Length', str(len(body)))])
        return [body]
