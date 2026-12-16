# coding=utf-8
from __future__ import absolute_import
import json
import math
import time
from collections import OrderedDict

import certifi
import ssl
import os
import socket
import logging
import requests
import six.moves.xmlrpc_client
import dns.resolver
import ipaddress
import re
import threading
import uuid
from dataclasses import dataclass
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from http.client import responses as HTTP_REASONS
from typing import Any
from six import PY3

from requests import exceptions
from requests.cookies import cookiejar_from_dict
from requests.structures import CaseInsensitiveDict
from urllib3.util import connection
from retry.api import retry_call
from .exceptions import APIThrottled, TooManyRequests
from .global_rate_limiter import get_throttler
from dogpile.cache.api import NO_VALUE
from subliminal.cache import region
from subliminal_patch.pitcher import pitchers
from cloudscraper import CipherSuiteAdapter, CloudScraper
import six

try:
    import brotli
except:
    pass

try:
    from six.moves.urllib.parse import urlparse
except ImportError:
    from urllib.parse import urlparse

from subzero.lib.io import get_viable_encoding

logger = logging.getLogger(__name__)
pem_file = os.path.normpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", certifi.where()))
try:
    default_ssl_context = ssl.create_default_context(cafile=pem_file)
except AttributeError:
    # < Python 2.7.9
    default_ssl_context = None


class RateLimiting(object):
    """
    Intercepts every request to apply https://ietf-wg-httpapi.github.io/ratelimit-headers/draft-ietf-httpapi-ratelimit-headers.html rate-limit throttling.

    - Before each request: proactively delays when the remaining quota for the
      target domain is running low (< 25 %) or exhausted.
    - After each response: updates the per-domain window state from the
      Ratelimit / Ratelimit-Policy response headers.
    - On HTTP 429: sleeps for retry-after seconds then retries.
    """

    def request(self, method, url, *args, **kwargs):
        domain = urlparse(url).netloc
        throttler = get_throttler()

        throttler.throttle(domain)

        response = super(RateLimiting, self).request(method, url, *args, **kwargs)

        throttler.on_response(domain, response)

        if response.status_code == 429:
            retry_after = response.headers.get("retry-after") or response.headers.get("Retry-After")
            if retry_after:
                try:
                    wait = math.ceil(float(retry_after))
                    logger.warning("[%s] rate limited (429), retrying in %ds (retry-after)", domain, wait)
                    time.sleep(wait)
                    throttler.clear(domain)
                    response = super(RateLimiting, self).request(method, url, *args, **kwargs)
                    throttler.on_response(domain, response)
                except (ValueError, TypeError):
                    pass

            if response.status_code == 429:
                raise TooManyRequests()

        return response


class TimeoutSession(requests.Session):
    timeout = 10

    def __init__(self, timeout=None):
        super(TimeoutSession, self).__init__()
        self.timeout = timeout or self.timeout

    def request(self, method, url, *args, **kwargs):
        if kwargs.get('timeout') is None:
            kwargs['timeout'] = self.timeout

        return super(TimeoutSession, self).request(method, url, *args, **kwargs)


class CertifiSession(TimeoutSession):
    def __init__(self):
        super(CertifiSession, self).__init__()
        self.verify = pem_file


class NeedsCaptchaException(Exception):
    pass


class CFSession(CloudScraper):
    def __init__(self, *args, **kwargs):
        ssl_context_provided = kwargs.get("ssl_context") is not None
        super(CFSession, self).__init__(*args, **kwargs)
        if not ssl_context_provided:
            # Vendored cloudscraper's CipherSuiteAdapter calls
            # set_ecdh_curve('prime256v1') whenever ssl_context is omitted.
            # On OpenSSL 3.5+, that pins TLS 1.3 key exchange to P-256 and
            # drops OpenSSL's default groups (including X25519 and hybrid
            # post-quantum X25519MLKEM768). Rebuilding the SSLContext after
            # CloudScraper.__init__ preserves cloudscraper's User_Agent
            # cipherSuite list while skipping the ECDH curve override,
            # enforcing TLS 1.2+, leaving vendored libs/cloudscraper/
            # untouched, and keeping each session's context isolated.
            ssl_context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
            if self.cipherSuite:
                ssl_context.set_ciphers(self.cipherSuite)
            ssl_context.minimum_version = ssl.TLSVersion.TLSv1_2
            self.ssl_context = ssl_context
            self.mount(
                "https://",
                CipherSuiteAdapter(
                    cipherSuite=self.cipherSuite,
                    ssl_context=ssl_context,
                    source_address=self.source_address,
                ),
            )
        self.debug = os.environ.get("CF_DEBUG", False)

    def _request(self, method, url, *args, **kwargs):
        ourSuper = super(CloudScraper, self)
        resp = ourSuper.request(method, url, *args, **kwargs)

        if resp.headers.get('Content-Encoding') == 'br':
            if self.allow_brotli and resp._content:
                resp._content = brotli.decompress(resp.content)
            else:
                logging.warning('Brotli content detected, But option is disabled, we will not continue.')
                return resp

        # Debug request
        if self.debug:
            self.debugRequest(resp)

        # Check if Cloudflare anti-bot is on
        try:
            if self.is_Challenge_Request(resp):
                if resp.request.method != 'GET':
                    # Work around if the initial request is not a GET,
                    # Supersede with a GET then re-request the original METHOD.
                    CloudScraper.request(self, 'GET', resp.url)
                    resp = ourSuper.request(method, url, *args, **kwargs)
                else:
                    # Solve Challenge
                    resp = self.sendChallengeResponse(resp, **kwargs)

        except ValueError as e:
            if PY3:
                error = str(e)
            else:
                error = e.message
            if error == "Captcha":
                parsed_url = urlparse(url)
                domain = parsed_url.netloc
                # solve the captcha
                site_key = re.search(r'data-sitekey="(.+?)"', resp.text).group(1)
                challenge_s = re.search(r'type="hidden" name="s" value="(.+?)"', resp.text).group(1)
                challenge_ray = re.search(r'data-ray="(.+?)"', resp.text).group(1)
                if not all([site_key, challenge_s, challenge_ray]):
                    raise Exception("cf: Captcha site-key not found!")

                pitcher = pitchers.get_pitcher()("cf: %s" % domain, resp.request.url, site_key,
                                                 user_agent=self.headers["User-Agent"],
                                                 cookies=self.cookies.get_dict(),
                                                 is_invisible=True)

                parsed_url = urlparse(resp.url)
                logger.info("cf: %s: Solving captcha", domain)
                result = pitcher.throw()
                if not result:
                    raise Exception("cf: Couldn't solve captcha!")

                submit_url = '{}://{}/cdn-cgi/l/chk_captcha'.format(parsed_url.scheme, domain)
                method = resp.request.method

                cloudflare_kwargs = {
                    'allow_redirects': False,
                    'headers': {'Referer': resp.url},
                    'params': OrderedDict(
                        [
                            ('s', challenge_s),
                            ('g-recaptcha-response', result)
                        ]
                    )
                }

                return CloudScraper.request(self, method, submit_url, **cloudflare_kwargs)

        return resp

    def request(self, method, url, *args, **kwargs):
        parsed_url = urlparse(url)
        domain = parsed_url.netloc

        cache_key = "cf_data3_%s" % domain

        if not self.cookies.get("cf_clearance", "", domain=domain):
            cf_data = region.get(cache_key)
            if cf_data is not NO_VALUE:
                cf_cookies, hdrs = cf_data
                logger.debug("Trying to use old cf data for %s: %s", domain, cf_data)
                for cookie, value in six.iteritems(cf_cookies):
                    self.cookies.set(cookie, value, domain=domain)

                self.headers = hdrs

        ret = self._request(method, url, *args, **kwargs)

        try:
            cf_data = self.get_cf_live_tokens(domain)
        except:
            pass
        else:
            if cf_data and "cf_clearance" in cf_data[0] and cf_data[0]["cf_clearance"]:
                if cf_data != region.get(cache_key):
                    logger.debug("Storing cf data for %s: %s", domain, cf_data)
                    region.set(cache_key, cf_data)
                elif cf_data[0]["cf_clearance"]:
                    logger.debug("CF Live tokens not updated")

        return ret

    def get_cf_live_tokens(self, domain):
        for d in self.cookies.list_domains():
            if d.startswith(".") and d in ("." + domain):
                cookie_domain = d
                break
        else:
            raise ValueError(
                "Unable to find Cloudflare cookies. Does the site actually have "
                "Cloudflare IUAM (\"I'm Under Attack Mode\") enabled?")

        return (OrderedDict([x for x in [
                    ("__cfduid", self.cookies.get("__cfduid", "", domain=cookie_domain)),
                    ("cf_clearance", self.cookies.get("cf_clearance", "", domain=cookie_domain))
                ] if x[1]]),
                self.headers
        )


class RetryingSession(CertifiSession):
    proxied_functions = ("get", "post")

    def __init__(self):
        super(RetryingSession, self).__init__()

        proxy = os.environ.get('SZ_HTTP_PROXY')
        if proxy:
            self.proxies = {
                "http": proxy,
                "https": proxy
            }

        if os.environ.get("SZ_DISABLE_SSL_VERIFY"):
            self.verify = False

    def retry_method(self, method, *args, **kwargs):
        if self.proxies:
            # fixme: may be a little loud
            logger.debug("Using proxy %s for: %s", self.proxies["http"], args[0])

        return retry_call(getattr(super(RetryingSession, self), method), fargs=args, fkwargs=kwargs, tries=3, delay=5,
                          exceptions=(exceptions.ConnectionError,
                                      exceptions.ProxyError,
                                      exceptions.SSLError,
                                      exceptions.Timeout,
                                      exceptions.ConnectTimeout,
                                      exceptions.ReadTimeout,
                                      socket.timeout))

    def get(self, *args, **kwargs):
        if self.proxies and "timeout" in kwargs and kwargs["timeout"]:
            kwargs["timeout"] = kwargs["timeout"] * 3
        return self.retry_method("get", *args, **kwargs)

    def post(self, *args, **kwargs):
        if self.proxies and "timeout" in kwargs and kwargs["timeout"]:
            kwargs["timeout"] = kwargs["timeout"] * 3
        return self.retry_method("post", *args, **kwargs)


class RetryingCFSession(RetryingSession, CFSession):
    pass


class SubZeroRequestsTransport(six.moves.xmlrpc_client.SafeTransport):
    """
    Drop in Transport for xmlrpclib that uses Requests instead of httplib

    Based on: https://gist.github.com/chrisguitarguy/2354951#gistcomment-2388906

    """
    # change our user agent to reflect Requests
    user_agent = "Python XMLRPC with Requests (python-requests.org)"
    proxies = None

    def __init__(self, use_https=True, verify=None, user_agent=None, timeout=10, *args, **kwargs):
        self.verify = False if os.environ.get("SZ_DISABLE_SSL_VERIFY") else pem_file if verify is None else verify
        self.use_https = use_https
        self.user_agent = user_agent if user_agent is not None else self.user_agent
        self.timeout = timeout
        proxy = os.environ.get('SZ_HTTP_PROXY')
        if proxy:
            self.proxies = {
                "http": proxy,
                "https": proxy
            }

        six.moves.xmlrpc_client.SafeTransport.__init__(self, *args, **kwargs)

    def request(self, host, handler, request_body, verbose=0):
        """
        Make an xmlrpc request.
        """
        headers = {'User-Agent': self.user_agent}
        url = self._build_url(host, handler)
        try:
            resp = requests.post(url, data=request_body, headers=headers,
                                 stream=True, timeout=self.timeout, proxies=self.proxies,
                                 verify=self.verify)
        except ValueError:
            raise
        except Exception:
            raise  # something went wrong
        else:
            resp.raise_for_status()

            try:
                if 'x-ratelimit-remaining' in resp.headers and int(resp.headers['x-ratelimit-remaining']) <= 2:
                    raise APIThrottled()
            except ValueError:
                logger.info('Couldn\'t parse "x-ratelimit-remaining": %r' % resp.headers['x-ratelimit-remaining'])

            self.verbose = verbose
            try:
                return self.parse_response(resp.raw)
            except:
                logger.debug("Bad response data: %r", resp.raw)

    def _build_url(self, host, handler):
        """
        Build a url for our request based on the host, handler and use_http
        property
        """
        scheme = 'https' if self.use_https else 'http'
        handler = handler[1:] if handler and handler[0] == "/" else handler
        return '%s://%s/%s' % (scheme, host, handler)


_orig_create_connection = connection.create_connection


dns_cache = {}


_custom_resolver = None
_custom_resolver_ips = None


def patch_create_connection():
    if hasattr(connection.create_connection, "_sz_patched"):
        return

    def patched_create_connection(address, *args, **kwargs):
        """Wrap urllib3's create_connection to resolve the name elsewhere"""
        # resolve hostname to an ip address; use your own
        # resolver here, as otherwise the system resolver will be used.
        __custom_resolver_ips = os.environ.get("dns_resolvers", None)
        if not __custom_resolver_ips:
            return _orig_create_connection(address, *args, **kwargs)

        global _custom_resolver, _custom_resolver_ips, dns_cache
        host, port = address

        try:
            ipaddress.ip_address(six.text_type(host))
        except (ipaddress.AddressValueError, ValueError):
            # resolver ips changed in the meantime?
            if __custom_resolver_ips != _custom_resolver_ips:
                _custom_resolver = None
                _custom_resolver_ips = __custom_resolver_ips
                dns_cache = {}

            custom_resolver = _custom_resolver

            if not custom_resolver:
                if _custom_resolver_ips:
                    logger.debug("DNS: Trying to use custom DNS resolvers: %s", _custom_resolver_ips)
                    custom_resolver = dns.resolver.Resolver(configure=False)
                    custom_resolver.lifetime = os.environ.get("dns_resolvers_timeout", 8.0)
                    try:
                        custom_resolver.nameservers = json.loads(_custom_resolver_ips)
                    except:
                        logger.debug("DNS: Couldn't load custom DNS resolvers: %s", _custom_resolver_ips)
                    else:
                        _custom_resolver = custom_resolver

            if custom_resolver:
                if host in dns_cache:
                    ip = dns_cache[host]
                    logger.debug("DNS: Using %s=%s from cache", host, ip)
                    return _orig_create_connection((ip, port), *args, **kwargs)
                else:
                    try:
                        ip = custom_resolver.query(host)[0].address
                        logger.debug("DNS: Resolved %s to %s using %s", host, ip, custom_resolver.nameservers)
                        dns_cache[host] = ip
                        return _orig_create_connection((ip, port), *args, **kwargs)
                    except dns.exception.DNSException:
                        logger.warning("DNS: Couldn't resolve %s with DNS: %s", host, custom_resolver.nameservers)

        logger.debug("DNS: Falling back to default DNS or IP on %s", host)
        return _orig_create_connection((host, port), *args, **kwargs)

    patch_create_connection._sz_patched = True
    connection.create_connection = patched_create_connection


patch_create_connection()









# ---------------------------------------------------------------------------
# FlareSolverr routing
#
# Requests made by providers listed in SZ_FLARESOLVERR_PROVIDERS are sent through a FlareSolverr instance
# (SZ_FLARESOLVERR_URL). The provider doing the work is tracked with a context variable that the provider
# pool sets (see provider_context). Requests made outside a listed provider are not changed.
#
# Requests FlareSolverr cannot send (JSON or other bodies, other methods, Authorization) are preceded by a
# solve of the site root, and the request itself is then sent directly with the cookies from that solve.
#
# When the instance fails repeatedly, FlareSolverr is skipped for a cooldown period (circuit breaker).
# ---------------------------------------------------------------------------

FLARESOLVERR_DEFAULT_TIMEOUT = 60
FLARESOLVERR_SESSION_TTL_MINUTES = 30
# Default for the most browser sessions kept open at once, one per domain (SZ_FLARESOLVERR_MAX_SESSIONS).
# The least recently used session is closed first.
FLARESOLVERR_DEFAULT_MAX_SESSIONS = 5
# Consecutive failures to reach the instance before it is skipped, and for how long, in seconds
FLARESOLVERR_BREAKER_THRESHOLD = 3
FLARESOLVERR_BREAKER_COOLDOWN = 300
# A site that needed no cookies is not warmed again for this long, in seconds
FLARESOLVERR_NO_CHALLENGE_TTL = 600
# Cached cookies are never trusted for longer than this, in seconds, even if the cookies say otherwise
FLARESOLVERR_CACHE_MAX_AGE = 30 * 60
FLARESOLVERR_CACHE_PREFIX = "flaresolverr_data_"
FLARESOLVERR_CHALLENGE_STATUSES = (403, 503)
_FLARESOLVERR_STRIPPED_HEADERS = frozenset({"content-encoding", "content-length", "transfer-encoding"})
_FLARESOLVERR_INVALID_URL_PREFIXES = ("chrome:", "chrome-error:", "about:", "edge:")
# Request headers that FlareSolverr's browser sends itself, or can carry over (cookies are sent separately).
# Any other request header is lost when the request goes through FlareSolverr.
_FLARESOLVERR_BROWSER_HEADERS = frozenset({
    "accept", "accept-encoding", "accept-language", "connection", "content-length", "content-type",
    "cookie", "host", "user-agent",
})


@dataclass
class _FlareSession:
    """A FlareSolverr browser session kept for one domain."""

    session_id: str
    endpoint: str
    created: float
    last_used: float


_flaresolverr_provider: ContextVar[str | None] = ContextVar("flaresolverr_provider", default=None)
_flaresolverr_semaphore = threading.BoundedSemaphore(2)
# domain -> session kept open on FlareSolverr
_flaresolverr_sessions: dict[str, _FlareSession] = {}
_flaresolverr_sessions_lock = threading.Lock()
# domain -> lock that serialises solves, so providers running in parallel do not drive one browser session at once
_flaresolverr_domain_locks: dict[str, Any] = {}
_flaresolverr_domain_locks_guard = threading.Lock()
# Circuit breaker state and domains that needed no cookies (domain -> monotonic time until which they are skipped)
_flaresolverr_state_lock = threading.Lock()
_flaresolverr_outages = 0
_flaresolverr_open_until = 0.0
_flaresolverr_no_challenge: dict[str, float] = {}
# Changed on every reset, so cache entries written under an earlier configuration are ignored
_flaresolverr_generation = uuid.uuid4().hex
_orig_session_send = requests.Session.send


@contextmanager
def provider_context(name: str | None) -> Iterator[None]:
    """Track which provider is making requests for the duration of the block.

    :param name: provider name as registered in the provider registry, or None to clear it.
    :return: context manager.
    """
    token = _flaresolverr_provider.set(name.lower() if name else None)
    try:
        yield
    finally:
        _flaresolverr_provider.reset(token)


def get_flaresolverr_providers() -> frozenset[str]:
    """Return the provider names configured to use FlareSolverr.

    :return: lowercased names from SZ_FLARESOLVERR_PROVIDERS.
    """
    raw = os.environ.get("SZ_FLARESOLVERR_PROVIDERS", "")
    return frozenset(name.strip().lower() for name in raw.split(",") if name.strip())


def get_flaresolverr_endpoint() -> str | None:
    """Return the FlareSolverr API endpoint built from SZ_FLARESOLVERR_URL.

    :return: endpoint ending in ``/v1``, or None when FlareSolverr is not configured.
    """
    url = os.environ.get("SZ_FLARESOLVERR_URL", "").strip().rstrip("/")
    if not url:
        return None
    return url if url.endswith("/v1") else f"{url}/v1"


def get_flaresolverr_timeout() -> int:
    """Return the FlareSolverr solve timeout in seconds.

    :return: value of SZ_FLARESOLVERR_TIMEOUT, or the default when unset or invalid.
    """
    try:
        return max(int(float(os.environ.get("SZ_FLARESOLVERR_TIMEOUT", FLARESOLVERR_DEFAULT_TIMEOUT))), 1)
    except ValueError:
        return FLARESOLVERR_DEFAULT_TIMEOUT


def get_flaresolverr_max_sessions() -> int:
    """Return how many FlareSolverr browser sessions may be open at once.

    :return: value of SZ_FLARESOLVERR_MAX_SESSIONS (at least 1), or the default when unset or invalid.
    """
    try:
        return max(int(float(os.environ.get("SZ_FLARESOLVERR_MAX_SESSIONS", FLARESOLVERR_DEFAULT_MAX_SESSIONS))), 1)
    except ValueError:
        return FLARESOLVERR_DEFAULT_MAX_SESSIONS


def is_flaresolverr_challenge(response: requests.Response) -> bool:
    """Tell whether a response is a Cloudflare challenge page.

    :param response: response from a direct or FlareSolverr request.
    :return: True when the challenge was not solved.
    """
    if response.status_code not in FLARESOLVERR_CHALLENGE_STATUSES:
        return False
    if response.headers.get("cf-mitigated", "").lower() == "challenge":
        return True
    body = response.content
    return b"cf-chl" in body or b"Just a moment" in body


def get_custom_headers(request: requests.PreparedRequest) -> list[str]:
    """Return the request headers that FlareSolverr cannot carry over to the site.

    :param request: prepared request.
    :return: sorted names of the headers outside the set FlareSolverr supports.
    """
    return sorted(name for name in request.headers if name.lower() not in _FLARESOLVERR_BROWSER_HEADERS)


def _merge_cookie_header(existing: str | None, cookies: dict[str, str]) -> str:
    """Merge cached cookies into an existing Cookie header value.

    :param existing: current Cookie header value, if any.
    :param cookies: cookies to add, overriding values with the same name.
    :return: combined Cookie header value.
    """
    merged: dict[str, str] = {}
    for part in (existing or "").split(";"):
        name, sep, value = part.strip().partition("=")
        if sep:
            merged[name] = value
    merged.update(cookies)
    return "; ".join(f"{name}={value}" for name, value in merged.items())


def _record_flaresolverr_outage() -> None:
    """Count a failure to reach the FlareSolverr instance and open the circuit breaker at the threshold.

    :return: None
    """
    global _flaresolverr_outages, _flaresolverr_open_until
    with _flaresolverr_state_lock:
        _flaresolverr_outages += 1
        if _flaresolverr_outages >= FLARESOLVERR_BREAKER_THRESHOLD:
            _flaresolverr_outages = 0
            _flaresolverr_open_until = time.monotonic() + FLARESOLVERR_BREAKER_COOLDOWN
            logger.warning("FlareSolverr: %d consecutive failures, skipping FlareSolverr for %d seconds",
                           FLARESOLVERR_BREAKER_THRESHOLD, FLARESOLVERR_BREAKER_COOLDOWN)


def _record_flaresolverr_success() -> None:
    """Clear the count of consecutive failures after the instance answered.

    :return: None
    """
    global _flaresolverr_outages
    with _flaresolverr_state_lock:
        _flaresolverr_outages = 0


def _flaresolverr_unavailable() -> bool:
    """Tell whether the circuit breaker is open.

    :return: True while FlareSolverr is being skipped after repeated failures.
    """
    with _flaresolverr_state_lock:
        return time.monotonic() < _flaresolverr_open_until


def _send_destroy(endpoint: str, session_id: str) -> None:
    """Close a FlareSolverr session, best effort.

    :param endpoint: FlareSolverr API endpoint the session lives on.
    :param session_id: session to close.
    :return: None
    """
    _flaresolverr_command(endpoint, {"cmd": "sessions.destroy", "session": session_id}, 30)


def reset_flaresolverr_state(wait: bool = False) -> threading.Thread | None:
    """Forget FlareSolverr sessions, cached cookies and breaker state after the configuration changed.

    Cached cookies are invalidated by changing the generation token. Sessions are closed on the instance they
    were created on. By default that happens on a background thread, so saving settings does not wait for an
    unreachable instance.

    :param wait: close the sessions before returning instead of on a background thread.
    :return: the background thread closing the sessions, or None when nothing was running or ``wait`` is set.
    """
    global _flaresolverr_generation, _flaresolverr_outages, _flaresolverr_open_until
    with _flaresolverr_sessions_lock:
        stale = list(_flaresolverr_sessions.values())
        _flaresolverr_sessions.clear()
    with _flaresolverr_state_lock:
        _flaresolverr_outages = 0
        _flaresolverr_open_until = 0.0
        _flaresolverr_no_challenge.clear()
    _flaresolverr_generation = uuid.uuid4().hex

    if not stale:
        return None

    def close_all() -> None:
        for session in stale:
            _send_destroy(session.endpoint, session.session_id)

    if wait:
        close_all()
        return None
    thread = threading.Thread(target=close_all, name="flaresolverr-reset", daemon=True)
    thread.start()
    return thread


def _flaresolverr_command(endpoint: str, payload: dict[str, Any],
                          timeout: int) -> tuple[dict[str, Any] | None, bool]:
    """Send one command to the FlareSolverr API.

    :param endpoint: FlareSolverr API endpoint.
    :param payload: command body, including ``cmd``.
    :param timeout: HTTP timeout in seconds.
    :return: the decoded response (None when the command failed), and whether retrying with a new session may help.
    """
    command = payload.get("cmd")
    try:
        with _flaresolverr_semaphore:
            response = requests.post(endpoint, json=payload, timeout=timeout)
    except requests.RequestException as error:
        logger.warning("FlareSolverr: %s request to %s failed: %s", command, endpoint, error)
        _record_flaresolverr_outage()
        return None, True

    if response.status_code >= 500:
        logger.warning("FlareSolverr: %s returned HTTP %s", command, response.status_code)
        _record_flaresolverr_outage()
        return None, True

    try:
        data = response.json()
    except ValueError:
        logger.warning("FlareSolverr: response from %s is not JSON", endpoint)
        _record_flaresolverr_outage()
        return None, True

    # The instance answered, so the failure counter restarts even if the command itself failed
    _record_flaresolverr_success()
    if not isinstance(data, dict) or data.get("status") != "ok":
        message = data.get("message") if isinstance(data, dict) else None
        logger.warning("FlareSolverr: %s failed: %s", command, message)
        # Only a session problem is something a new session can fix. A failed solve would fail again.
        return None, "session" in str(message).lower()
    return data, False


def _get_flaresolverr_session(endpoint: str, domain: str, renew: bool = False) -> str | None:
    """Return a FlareSolverr browser session for a domain, creating one when needed.

    A session that FlareSolverr does not support is not an error: None is returned and the request is sent
    without a session. Callers hold the domain lock, so two sessions are never created for one domain. When
    the number of open sessions exceeds the configured maximum, the least recently used one is closed.

    :param endpoint: FlareSolverr API endpoint.
    :param domain: network location the session is used for.
    :param renew: create a new session even when a recent one is known.
    :return: session id, or None when no session could be created.
    """
    ttl = FLARESOLVERR_SESSION_TTL_MINUTES * 60
    with _flaresolverr_sessions_lock:
        known = _flaresolverr_sessions.pop(domain, None)
        if known and not renew and known.endpoint == endpoint and time.monotonic() - known.created < ttl:
            known.last_used = time.monotonic()
            _flaresolverr_sessions[domain] = known
            return known.session_id

    if known:
        # best effort: the old session would expire on its own
        _send_destroy(known.endpoint, known.session_id)

    session_id = f"sz-{uuid.uuid4().hex}"
    data, _ = _flaresolverr_command(endpoint, {"cmd": "sessions.create", "session": session_id}, 30)
    if data is None:
        return None

    now = time.monotonic()
    with _flaresolverr_sessions_lock:
        _flaresolverr_sessions[domain] = _FlareSession(session_id, endpoint, now, now)
        evicted = []
        max_sessions = get_flaresolverr_max_sessions()
        while len(_flaresolverr_sessions) > max_sessions:
            oldest = min(_flaresolverr_sessions, key=lambda name: _flaresolverr_sessions[name].last_used)
            evicted.append(_flaresolverr_sessions.pop(oldest))
    for session in evicted:
        _send_destroy(session.endpoint, session.session_id)
    return session_id


def _build_flaresolverr_payload(request: requests.PreparedRequest, timeout: int) -> dict[str, Any] | None:
    """Build the FlareSolverr command for a request.

    Only GET requests and form-encoded POST requests are supported.

    :param request: prepared request.
    :param timeout: solve timeout in seconds.
    :return: command body, or None when the request cannot be sent through FlareSolverr.
    """
    payload: dict[str, Any] = {"cmd": "request.get", "url": request.url, "maxTimeout": timeout * 1000}
    if request.method == "POST":
        body: Any = request.body or ""
        if isinstance(body, bytes):
            try:
                body = body.decode("utf-8")
            except UnicodeDecodeError:
                return None
        if body and "application/x-www-form-urlencoded" not in request.headers.get("Content-Type", ""):
            return None
        payload.update(cmd="request.post", postData=body)
    elif request.method != "GET":
        return None
    return payload


def _run_flaresolverr_solve(endpoint: str, payload: dict[str, Any],
                            timeout: int) -> tuple[dict[str, Any] | None, bool]:
    """Run a solve command and return its solution if the page is usable.

    :param endpoint: FlareSolverr API endpoint.
    :param payload: solve command body.
    :param timeout: solve timeout in seconds, used for the HTTP timeout with a margin.
    :return: the FlareSolverr ``solution`` object (None when unusable), and whether a new session may help.
    """
    data, retryable = _flaresolverr_command(endpoint, payload, timeout + 15)
    if data is None:
        return None, retryable

    solution = data.get("solution")
    if not isinstance(solution, dict):
        logger.warning("FlareSolverr: no solution returned for %s", payload.get("url"))
        return None, False

    final_url = str(solution.get("url") or "")
    if "response" not in solution or final_url.startswith(_FLARESOLVERR_INVALID_URL_PREFIXES):
        logger.warning("FlareSolverr: %s ended on %r, which is not a web page", payload.get("url"), final_url)
        return None, False
    return solution, False


def _with_session(payload: dict[str, Any], session_id: str | None) -> dict[str, Any]:
    """Return a copy of a solve command that uses a FlareSolverr session when one is available.

    :param payload: solve command body.
    :param session_id: session id, or None to send the command without a session.
    :return: command body.
    """
    result = dict(payload)
    if session_id:
        result.update(session=session_id, session_ttl_minutes=FLARESOLVERR_SESSION_TTL_MINUTES)
    return result


def _solve_payload(endpoint: str, payload: dict[str, Any], timeout: int, domain: str) -> dict[str, Any] | None:
    """Run a solve command with a browser session for the domain, and log the outcome.

    When the failure may be a session problem, a new session is created and the solve is tried once more.

    :param endpoint: FlareSolverr API endpoint.
    :param payload: solve command body.
    :param timeout: solve timeout in seconds.
    :param domain: network location of the request.
    :return: the FlareSolverr ``solution`` object, or None.
    """
    started = time.monotonic()
    session_id = _get_flaresolverr_session(endpoint, domain)
    solution, retryable = _run_flaresolverr_solve(endpoint, _with_session(payload, session_id), timeout)
    retried = False
    if solution is None and session_id is not None and retryable:
        retried = True
        session_id = _get_flaresolverr_session(endpoint, domain, renew=True)
        solution, _ = _run_flaresolverr_solve(endpoint, _with_session(payload, session_id), timeout)

    logger.debug("FlareSolverr: %s solved in %.1fs (session: %s, retried: %s, outcome: %s)", payload.get("url"),
                 time.monotonic() - started, session_id is not None, retried,
                 "ok" if solution is not None else "failed")
    return solution


def _solve_with_flaresolverr(request: requests.PreparedRequest, endpoint: str, timeout: int,
                             domain: str) -> dict[str, Any] | None:
    """Solve a request with FlareSolverr, reusing a browser session for the domain when possible.

    :param request: prepared request to solve.
    :param endpoint: FlareSolverr API endpoint.
    :param timeout: solve timeout in seconds.
    :param domain: network location of the request.
    :return: the FlareSolverr ``solution`` object, or None when it cannot be used.
    """
    payload = _build_flaresolverr_payload(request, timeout)
    if payload is None:
        return None
    return _solve_payload(endpoint, payload, timeout, domain)


def build_flaresolverr_response(request: requests.PreparedRequest, solution: dict[str, Any]) -> requests.Response:
    """Convert a FlareSolverr solution into a requests Response.

    :param request: prepared request that was solved.
    :param solution: ``solution`` object returned by FlareSolverr.
    :return: response with the FlareSolverr status, headers, body and cookies.
    """
    response = requests.Response()
    response.status_code = int(solution.get("status") or 200)
    response.reason = HTTP_REASONS.get(response.status_code, "")
    # FlareSolverr returns the decoded page text, so the body is re-encoded as UTF-8
    response._content = str(solution.get("response") or "").encode("utf-8")
    response.encoding = "utf-8"
    response.headers = CaseInsensitiveDict(
        {name: value for name, value in (solution.get("headers") or {}).items()
         if name.lower() not in _FLARESOLVERR_STRIPPED_HEADERS})
    response.url = str(solution.get("url") or request.url)
    response.request = request
    response.cookies = cookiejar_from_dict({cookie["name"]: cookie["value"]
                                            for cookie in solution.get("cookies") or []})
    return response


def _load_cached(cache_key: str) -> dict[str, Any] | None:
    """Return cached cookies for a domain if they are still valid.

    Entries from an earlier configuration, or past their validity time, are removed.

    :param cache_key: region key for the domain.
    :return: cache entry, or None.
    """
    cached = region.get(cache_key)
    if cached is NO_VALUE:
        return None
    if cached.get("generation") != _flaresolverr_generation or time.time() >= cached.get("valid_until", 0):
        region.delete(cache_key)
        return None
    return cached


def _store_solution_cookies(cache_key: str, solution: dict[str, Any]) -> bool:
    """Cache the cookies and User-Agent of a successful solve.

    Error pages are not cached, because their cookies do not let a real page through.

    :param cache_key: region key for the domain.
    :param solution: FlareSolverr ``solution`` object.
    :return: True when an entry was stored.
    """
    cookie_list = solution.get("cookies") or []
    cookies = {cookie["name"]: cookie["value"] for cookie in cookie_list}
    user_agent = solution.get("userAgent")
    if not cookies or not user_agent or int(solution.get("status") or 200) >= 400:
        return False

    now = time.time()
    valid_until = now + FLARESOLVERR_CACHE_MAX_AGE
    for cookie in cookie_list:
        expires = cookie.get("expires")
        if cookie.get("name") == "cf_clearance" and isinstance(expires, (int, float)) and expires > now:
            valid_until = min(valid_until, float(expires))

    region.set(cache_key, {"cookies": cookies, "user_agent": user_agent, "valid_until": valid_until,
                           "generation": _flaresolverr_generation})
    return True


def _apply_cached_session(request: requests.PreparedRequest, cached: dict[str, Any]) -> None:
    """Add cached cookies and User-Agent to a request.

    :param request: prepared request to update in place.
    :param cached: cache entry with ``cookies`` and ``user_agent``.
    :return: None
    """
    request.headers["Cookie"] = _merge_cookie_header(request.headers.get("Cookie"), cached["cookies"])
    if cached.get("user_agent"):
        request.headers["User-Agent"] = cached["user_agent"]


def _send_with_cache(self: requests.Session, request: requests.PreparedRequest, kwargs: dict[str, Any],
                     cache_key: str) -> tuple[requests.Response | None, requests.Response | None]:
    """Send a request directly with cached cookies, if there are valid ones.

    :param self: session sending the request.
    :param request: prepared request.
    :param kwargs: keyword arguments for the original ``send``.
    :param cache_key: region key for the domain.
    :return: the response when it is not a challenge, and the challenge response when it is one.
    """
    cached = _load_cached(cache_key)
    if cached is None:
        return None, None
    _apply_cached_session(request, cached)
    response = _orig_session_send(self, request, **kwargs)
    if not is_flaresolverr_challenge(response):
        return response, None
    logger.debug("FlareSolverr: cached cookies for %s were challenged", cache_key)
    region.delete(cache_key)
    return None, response


def _warm_origin(request: requests.PreparedRequest, endpoint: str, timeout: int, domain: str,
                 cache_key: str) -> bool:
    """Solve the site root so its cookies can be used for a request FlareSolverr cannot send.

    A site that needs no cookies is remembered for FLARESOLVERR_NO_CHALLENGE_TTL seconds, so it is not solved
    again for every request.

    :param request: request that will be sent directly afterwards.
    :param endpoint: FlareSolverr API endpoint.
    :param timeout: solve timeout in seconds.
    :param domain: network location of the request.
    :param cache_key: region key for the domain.
    :return: True when cookies were cached.
    """
    parsed = urlparse(request.url)
    root = requests.Request("GET", f"{parsed.scheme}://{parsed.netloc}/").prepare()
    solution = _solve_with_flaresolverr(root, endpoint, timeout, domain)
    if solution is None or is_flaresolverr_challenge(build_flaresolverr_response(root, solution)):
        return False
    if _store_solution_cookies(cache_key, solution):
        return True
    with _flaresolverr_state_lock:
        _flaresolverr_no_challenge[domain] = time.monotonic() + FLARESOLVERR_NO_CHALLENGE_TTL
    return False


def _warm_skipped(domain: str) -> bool:
    """Tell whether warm-up is skipped for a domain because it recently needed no cookies.

    :param domain: network location of the request.
    :return: True while the domain is remembered as needing no cookies.
    """
    with _flaresolverr_state_lock:
        return _flaresolverr_no_challenge.get(domain, 0.0) > time.monotonic()


def _domain_lock(domain: str) -> Any:
    """Return the lock that serialises FlareSolverr work for a domain.

    :param domain: network location of the request.
    :return: reentrant lock for the domain.
    """
    with _flaresolverr_domain_locks_guard:
        lock = _flaresolverr_domain_locks.get(domain)
        if lock is None:
            lock = threading.RLock()
            _flaresolverr_domain_locks[domain] = lock
        return lock


def _flaresolverr_send(self: requests.Session, request: requests.PreparedRequest,
                       **kwargs: Any) -> requests.Response:
    """Replacement for ``requests.Session.send`` that routes listed providers through FlareSolverr.

    Cached cookies are tried first, with a direct request. Otherwise the request is solved by FlareSolverr
    and its body is returned, and the cookies from a successful solve are cached. Requests FlareSolverr cannot
    send are preceded by a solve of the site root, and then sent directly with its cookies. While the circuit
    breaker is open, requests are sent directly.

    :param self: session sending the request.
    :param request: prepared request.
    :param kwargs: keyword arguments for the original ``send``.
    :return: response for the request.
    """
    provider = _flaresolverr_provider.get()
    endpoint = get_flaresolverr_endpoint()
    if provider is None or endpoint is None or provider not in get_flaresolverr_providers():
        return _orig_session_send(self, request, **kwargs)

    domain = urlparse(request.url).netloc
    cache_key = FLARESOLVERR_CACHE_PREFIX + domain
    timeout = get_flaresolverr_timeout()

    if _flaresolverr_unavailable():
        logger.debug("FlareSolverr: instance unavailable, sending %s directly", request.url)
        response, challenged = _send_with_cache(self, request, kwargs, cache_key)
        if response is not None:
            return response
        return challenged if challenged is not None else _orig_session_send(self, request, **kwargs)

    has_authorization = any(name.lower() == "authorization" for name in request.headers)
    direct_only = has_authorization or _build_flaresolverr_payload(request, timeout) is None

    response, challenged = _send_with_cache(self, request, kwargs, cache_key)
    if response is not None:
        return response

    with _domain_lock(domain):
        # another provider may have solved the domain while this one waited for the lock
        response, rechecked = _send_with_cache(self, request, kwargs, cache_key)
        if response is not None:
            return response
        challenged = challenged or rechecked

        with provider_context(None):
            if direct_only:
                if has_authorization:
                    logger.debug("FlareSolverr: %s sends Authorization, warming cookies for a direct request",
                                 provider)
                if not _warm_skipped(domain) and _warm_origin(request, endpoint, timeout, domain, cache_key):
                    response, rechecked = _send_with_cache(self, request, kwargs, cache_key)
                    if response is not None:
                        return response
                    challenged = challenged or rechecked
            else:
                solution = _solve_with_flaresolverr(request, endpoint, timeout, domain)
                if solution is not None:
                    response = build_flaresolverr_response(request, solution)
                    if not is_flaresolverr_challenge(response) and response.status_code < 500:
                        _store_solution_cookies(cache_key, solution)
                        return response
                    logger.warning("FlareSolverr: %s was not solved (status %s)", request.url, response.status_code)

                custom_headers = get_custom_headers(request)
                if custom_headers:
                    logger.error("FlareSolverr: %s sends custom headers (%s) that FlareSolverr cannot forward, so "
                                 "the challenge for %s may not be solved. Remove the headers or disable "
                                 "FlareSolverr for this provider.", provider, ", ".join(custom_headers),
                                 request.url)

    return challenged if challenged is not None else _orig_session_send(self, request, **kwargs)


if not getattr(requests.Session.send, "_sz_flaresolverr_patched", False):
    _flaresolverr_send._sz_flaresolverr_patched = True  # type: ignore[attr-defined]
    requests.Session.send = _flaresolverr_send  # type: ignore[method-assign]
