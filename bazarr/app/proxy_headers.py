# coding=utf-8

"""
Reverse proxy header handling, with trusted proxies given as IP addresses, CIDR networks or ``*``.

Waitress is started without any header handling, so every ``X-Forwarded-*`` header reaches the application unchanged.
:class:`ForwardedHeadersMiddleware` then decides what to trust, per request, from ``general.trusted_proxy``:

- When the list is empty, which is the case for existing installs, ``X-Forwarded-Proto`` is applied from any peer, so
  HTTPS through a proxy keeps working. ``X-Forwarded-For`` is removed, so client addresses come from the TCP connection
  and login throttling is unchanged.
- When the TCP peer is inside a listed address or network, ``X-Forwarded-Proto`` sets the scheme and
  ``X-Forwarded-For`` sets the client address. The client is the rightmost hop that is not itself a trusted proxy, which
  handles chains of proxies.
- Any other peer has its forwarded headers removed.

The forwarded host is never trusted, see :mod:`app.host_check`.
"""

import ipaddress
import logging
from collections.abc import Callable, Iterable
from typing import Any

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

# Removed from every request: Bazarr never uses these and they must not influence Socket.IO or the host name.
ALWAYS_STRIPPED_HEADERS = ('HTTP_X_FORWARDED_FOR', 'HTTP_X_FORWARDED_HOST', 'HTTP_X_FORWARDED_PORT', 'HTTP_FORWARDED')
# Removed from requests whose peer is not trusted.
UNTRUSTED_STRIPPED_HEADERS = ('HTTP_X_FORWARDED_PROTO',)
SCHEMES = ('http', 'https')

logger = logging.getLogger(__name__)


def trusted_proxy_error(value: str | None) -> str | None:
    """
    Check one trusted proxy entry entered by the user.

    :param value: An IP address, a CIDR network such as ``172.17.0.0/16``, or ``*`` to trust any peer. Blank values are
        accepted and ignored.
    :returns: ``None`` when the entry is acceptable, otherwise a message describing the problem.
    """
    candidate = (value or '').strip()
    if candidate in ('', '*'):
        return None
    try:
        ipaddress.ip_network(candidate, strict=False)
    except ValueError:
        return (f'"{candidate}" is not an IP address, a CIDR network such as 172.17.0.0/16, or "*".')
    return None


def parse_trusted_proxies(values: Iterable[str]) -> tuple[bool, list[IPNetwork]]:
    """
    Turn the configured trusted proxy entries into a wildcard flag and a list of networks.

    :param values: Configured entries, see :func:`trusted_proxy_error`. Invalid entries are logged and skipped.
    :returns: A tuple of whether ``*`` is listed and the networks of all other valid entries. A single address becomes a
        network of one host.
    """
    trust_any = False
    networks: list[IPNetwork] = []
    for value in values:
        candidate = (value or '').strip()
        if not candidate:
            continue
        if candidate == '*':
            trust_any = True
            continue
        try:
            networks.append(ipaddress.ip_network(candidate, strict=False))
        except ValueError:
            logger.error(f'Ignoring invalid general.trusted_proxy entry "{candidate}"')
    return trust_any, networks


def parse_address(value: str) -> IPAddress | None:
    """
    Parse an address from ``REMOTE_ADDR`` or an ``X-Forwarded-For`` hop.

    :param value: Address text, optionally wrapped in brackets. IPv4-mapped IPv6 addresses are returned as IPv4.
    :returns: The parsed address, or ``None`` when the text is not an IP address.
    """
    try:
        address = ipaddress.ip_address(value.strip().strip('[]'))
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def is_trusted_address(address: IPAddress | None, trust_any: bool, networks: list[IPNetwork]) -> bool:
    """
    Tell whether an address belongs to the trusted proxies.

    :param address: Parsed address, ``None`` when it could not be parsed.
    :param trust_any: Whether ``*`` is configured.
    :param networks: Networks of the configured entries.
    :returns: ``True`` when the address is trusted.
    """
    if trust_any:
        return True
    if address is None:
        return False
    return any(address in network for network in networks)


def apply_forwarded_headers(environ: dict[str, Any], trusted_values: Iterable[str]) -> None:
    """
    Rewrite the WSGI environ according to the trusted proxy list, see the module documentation.

    :param environ: WSGI environ of the request, modified in place. ``REMOTE_ADDR`` and ``wsgi.url_scheme`` may change.
    :param trusted_values: Configured trusted proxy entries. An empty list selects the unconfigured behaviour.
    :returns: None
    """
    values = [value for value in trusted_values if value and value.strip()]
    trust_any, networks = parse_trusted_proxies(values)

    if not values:
        for header in ALWAYS_STRIPPED_HEADERS:
            environ.pop(header, None)
        _apply_scheme(environ, environ.get('HTTP_X_FORWARDED_PROTO'))
        return

    peer = environ.get('REMOTE_ADDR', '')
    if not is_trusted_address(parse_address(peer), trust_any, networks):
        for header in ALWAYS_STRIPPED_HEADERS + UNTRUSTED_STRIPPED_HEADERS:
            environ.pop(header, None)
        return

    for header in ALWAYS_STRIPPED_HEADERS:
        if header != 'HTTP_X_FORWARDED_FOR':
            environ.pop(header, None)

    _apply_scheme(environ, environ.get('HTTP_X_FORWARDED_PROTO'))

    hops = [hop.strip() for hop in environ.get('HTTP_X_FORWARDED_FOR', '').split(',') if hop.strip()]
    chain = [parse_address(hop) for hop in hops] + [parse_address(peer)]
    if not hops or any(address is None for address in chain):
        # Malformed or absent chain, keep the TCP peer as the client.
        return
    client = chain[0]
    for address in reversed(chain):
        if not is_trusted_address(address, trust_any, networks):
            client = address
            break
    environ['REMOTE_ADDR'] = str(client)


def _apply_scheme(environ: dict[str, Any], forwarded_proto: str | None) -> None:
    """
    Set ``wsgi.url_scheme`` from the last ``X-Forwarded-Proto`` value when it is ``http`` or ``https``.

    :param environ: WSGI environ of the request, modified in place.
    :param forwarded_proto: Raw ``X-Forwarded-Proto`` header value, or ``None``.
    :returns: None
    """
    if not forwarded_proto:
        return
    scheme = forwarded_proto.split(',')[-1].strip().lower()
    if scheme in SCHEMES:
        environ['wsgi.url_scheme'] = scheme


class ForwardedHeadersMiddleware:
    """WSGI middleware that applies the trusted proxy list to every request, reading it from settings each time."""

    def __init__(self, app: Callable[..., Iterable[bytes]], get_trusted_values: Callable[[], Iterable[str]]) -> None:
        """
        :param app: WSGI application to wrap.
        :param get_trusted_values: Callable returning the current trusted proxy entries.
        """
        self.app = app
        self.get_trusted_values = get_trusted_values

    def __call__(self, environ: dict[str, Any], start_response: Callable[..., Any]) -> Iterable[bytes]:
        """
        Apply the forwarded headers to the environ, then pass the request on.

        :param environ: WSGI environ of the incoming request.
        :param start_response: WSGI start_response callable.
        :returns: The response iterable of the wrapped application.
        """
        apply_forwarded_headers(environ, self.get_trusted_values())
        return self.app(environ, start_response)
