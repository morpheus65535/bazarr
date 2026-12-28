"""
Test for Bazarr UI functionality including authentication decorators.
"""
import pytest
import requests
from unittest.mock import Mock, patch
from flask import Flask

from bazarr.app.ui import check_login, reject_cross_site, _proxy_image


def test_check_login_decorator_preserves_function_signature():
    """
    Test that check_login decorator preserves the original function's signature and metadata.
    """
    def original_function(arg1, arg2, kwarg1=None):
        """Test function docstring."""
        return f"{arg1}:{arg2}:{kwarg1}"

    decorated_function = check_login(original_function)

    # Check that function metadata is preserved
    assert decorated_function.__name__ == original_function.__name__
    assert decorated_function.__doc__ == original_function.__doc__


def test_check_login_decorator_can_be_applied():
    """
    Test that check_login decorator can be successfully applied to functions.
    """
    def test_function():
        return "test_result"

    # Should not raise any exceptions when applying decorator
    decorated_function = check_login(test_function)
    assert callable(decorated_function)


def test_check_login_decorator_is_wrapper():
    """
    Test that check_login returns a wrapper function that can be called.
    """
    def original_function(value):
        return value * 2

    decorated_function = check_login(original_function)

    # Verify it's a different function (wrapped)
    assert decorated_function != original_function
    assert callable(decorated_function)
    assert decorated_function.__name__ == original_function.__name__


@pytest.mark.parametrize("auth_type", [None, "external"])
def test_check_login_without_bazarr_authentication(auth_type):
    """
    Test check_login decorator when Bazarr does not authenticate requests itself.
    """
    def test_function():
        return "success_response"

    with patch('bazarr.app.ui.settings') as mock_settings:
        mock_settings.auth.type = auth_type

        decorated_function = check_login(test_function)
        result = decorated_function()

        assert result == "success_response"


def test_check_login_basic_auth_success():
    """
    Test check_login decorator with valid basic authentication.
    """
    def test_function():
        return "authenticated_response"

    # Mock Flask request context with basic auth
    app = Flask(__name__)
    with app.test_request_context(headers={'Authorization': 'Basic dGVzdDp0ZXN0'}):
        with patch('bazarr.app.ui.settings') as mock_settings, \
             patch('bazarr.app.ui.check_credentials', return_value=True):

            mock_settings.auth.type = 'basic'

            decorated_function = check_login(test_function)
            result = decorated_function()

            assert result == "authenticated_response"


def test_check_login_basic_auth_failure():
    """
    Test check_login decorator with invalid basic authentication.
    """
    def test_function():
        return "should_not_reach"

    # Mock Flask request context with invalid basic auth
    app = Flask(__name__)
    with app.test_request_context(headers={'Authorization': 'Basic aW52YWxpZA=='}):
        with patch('bazarr.app.ui.settings') as mock_settings, \
             patch('bazarr.app.ui.check_credentials', return_value=False):

            mock_settings.auth.type = 'basic'

            decorated_function = check_login(test_function)
            result = decorated_function()

            # Should return 401 tuple
            assert isinstance(result, tuple)
            assert result[1] == 401
            assert result[0] == 'Unauthorized'


def test_check_login_basic_auth_missing():
    """
    Test check_login decorator when basic auth is required but not provided.
    """
    def test_function():
        return "should_not_reach"

    # Mock Flask request context without authorization header
    app = Flask(__name__)
    with app.test_request_context():
        with patch('bazarr.app.ui.settings') as mock_settings:
            mock_settings.auth.type = 'basic'

            decorated_function = check_login(test_function)
            result = decorated_function()

            # Should return 401 tuple
            assert isinstance(result, tuple)
            assert result[1] == 401
            assert result[0] == 'Unauthorized'


def test_check_login_form_auth_success():
    """
    Test check_login decorator with valid form authentication session.
    """
    def test_function():
        return "form_authenticated_response"

    # Mock Flask request context with a live form login session
    app = Flask(__name__)
    app.secret_key = 'test_secret'

    with app.test_request_context():
        with patch('bazarr.app.ui.settings') as mock_settings, \
             patch('bazarr.app.ui.is_form_session_active', return_value=True):

            mock_settings.auth.type = 'form'

            decorated_function = check_login(test_function)
            result = decorated_function()

            assert result == "form_authenticated_response"


def test_check_login_form_auth_failure():
    """
    Test check_login decorator when form auth session is invalid.
    """
    def test_function():
        return "should_not_reach"

    app = Flask(__name__)
    with app.test_request_context():
        with patch('bazarr.app.ui.settings') as mock_settings, \
             patch('bazarr.app.ui.is_form_session_active', return_value=False), \
             patch('bazarr.app.ui.abort') as mock_abort:

            mock_settings.auth.type = 'form'
            mock_abort.return_value = ('Unauthorized', 401)

            decorated_function = check_login(test_function)
            result = decorated_function()

            # Should call abort
            mock_abort.assert_called_once_with(401)


def test_check_login_preserves_function_arguments():
    """
    Test that check_login decorator properly passes through function arguments.
    """
    def test_function(arg1, arg2, kwarg1=None):
        return f"args:{arg1},{arg2} kwargs:{kwarg1}"

    with patch('bazarr.app.ui.settings') as mock_settings:
        mock_settings.auth.type = None

        decorated_function = check_login(test_function)
        result = decorated_function("test1", "test2", kwarg1="test_kw")

        assert result == "args:test1,test2 kwargs:test_kw"


def test_check_login_preserves_function_exceptions():
    """
    Test that check_login decorator allows function exceptions to propagate.
    """
    def test_function():
        raise ValueError("Test exception")

    with patch('bazarr.app.ui.settings') as mock_settings:
        mock_settings.auth.type = None

        decorated_function = check_login(test_function)

        with pytest.raises(ValueError, match="Test exception"):
            decorated_function()


def test_check_login_with_different_return_types():
    """
    Test that check_login decorator properly handles different return types.
    """
    test_cases = [
        ("string_result", str),
        (42, int),
        ([1, 2, 3], list),
        ({"key": "value"}, dict),
        (None, type(None)),
    ]

    with patch('bazarr.app.ui.settings') as mock_settings:
        mock_settings.auth.type = None

        for expected_value, expected_type in test_cases:
            def test_function():
                return expected_value

            decorated_function = check_login(test_function)
            result = decorated_function()

            assert result == expected_value
            assert type(result) == expected_type


def test_proxy_image_returns_not_found_on_request_exception():
    """
    Test that _proxy_image returns an empty 404 when the upstream request fails.
    """
    app = Flask(__name__)
    with app.test_request_context():
        with patch('bazarr.app.ui.requests.get',
                   side_effect=requests.exceptions.ConnectionError("upstream down")):
            result = _proxy_image('http://sonarr/MediaCover/1/poster-250.jpg?apikey=key', verify_ssl=False)

            assert result == ('', 404)


def test_proxy_image_returns_not_found_on_upstream_error_status():
    """
    Test that _proxy_image returns an empty 404 when the upstream responds with an error status.
    """
    app = Flask(__name__)
    with app.test_request_context():
        mock_response = Mock()
        mock_response.status_code = 404

        with patch('bazarr.app.ui.requests.get', return_value=mock_response):
            result = _proxy_image('http://sonarr/MediaCover/1/poster-250.jpg?apikey=key', verify_ssl=False)

            assert result == ('', 404)


def test_proxy_image_streams_upstream_response_with_cache_headers():
    """
    Test that _proxy_image streams the upstream content with its content type and cache headers.
    """
    app = Flask(__name__)
    with app.test_request_context():
        mock_response = Mock()
        mock_response.status_code = 200
        mock_response.headers = {'content-type': 'image/jpeg'}
        mock_response.iter_content.return_value = iter([b'image-data'])

        with patch('bazarr.app.ui.requests.get', return_value=mock_response):
            result = _proxy_image('http://sonarr/MediaCover/1/poster-250.jpg?apikey=key', verify_ssl=False)

            assert result.status_code == 200
            assert result.content_type == 'image/jpeg'
            assert result.headers['Cache-Control'] == 'private, max-age=86400'
            assert b''.join(result.response) == b'image-data'


# --- cross-site request rejection ---

def _call_protected(headers: dict[str, str]) -> object:
    """Invoke a view wrapped by reject_cross_site inside a request carrying the given headers.

    :param headers: HTTP headers to send with the simulated request.
    :type headers: dict[str, str]
    :return: The value returned by the wrapped view, or the 403 tuple.
    :rtype: object
    """
    app = Flask(__name__)
    with app.test_request_context('/test/http/sonarr:8989/api', headers=headers):
        return reject_cross_site(lambda: 'reached')()


@pytest.mark.parametrize('headers', [
    {'Sec-Fetch-Site': 'cross-site'},
    {'Sec-Fetch-Site': 'same-site'},
    {'Sec-Fetch-Site': 'CROSS-SITE'},
    {'Origin': 'http://attacker.example'},
    {'Origin': 'null'},
])
def test_reject_cross_site_refuses_foreign_origin(headers):
    """
    Test that requests initiated from another site are refused with 403 before the view runs.
    """
    assert _call_protected(headers) == ('Forbidden', 403)


@pytest.mark.parametrize('headers', [
    {'Sec-Fetch-Site': 'same-origin'},
    {'Sec-Fetch-Site': 'none'},
    {'Origin': 'http://localhost'},
    {},
])
def test_reject_cross_site_allows_same_origin_and_non_browser_requests(headers):
    """
    Test that same-origin browser requests, direct navigation and clients sending no origin headers reach the view.
    """
    assert _call_protected(headers) == 'reached'


def _call_protected_with_hosts(headers: dict[str, str], allowed_hosts: list[str]) -> object:
    """Invoke a protected view with the given Origin headers and configured allowed hosts.

    :param headers: HTTP headers to send with the simulated request.
    :type headers: dict[str, str]
    :param allowed_hosts: Value of ``general.allowed_hosts`` to use for the check.
    :type allowed_hosts: list[str]
    :return: The value returned by the wrapped view, or the 403 tuple.
    :rtype: object
    """
    app = Flask(__name__)
    with app.test_request_context('/test/http/sonarr:8989/api', headers=headers, base_url='http://internal'):
        with patch('bazarr.app.ui.settings') as mock_settings:
            mock_settings.general.allowed_hosts = allowed_hosts
            mock_settings.general.ip = '0.0.0.0'
            return reject_cross_site(lambda: 'reached')()


def test_reject_cross_site_accepts_origin_in_allowed_hosts_behind_rewriting_proxy():
    """
    Test that an Origin whose host is in allowed_hosts is accepted when the proxy rewrote the Host header.
    """
    assert _call_protected_with_hosts({'Origin': 'https://bazarr.lan'}, ['bazarr.lan']) == 'reached'


def test_reject_cross_site_refuses_origin_outside_allowed_hosts():
    """
    Test that an Origin whose host is not in allowed_hosts is refused when the Host header differs.
    """
    assert _call_protected_with_hosts({'Origin': 'https://attacker.example'}, ['bazarr.lan']) == ('Forbidden', 403)


def test_reject_cross_site_does_not_trust_origin_when_allowlist_is_disabled():
    """
    Test that with an empty allowed_hosts list only an Origin matching the Host header is accepted.
    """
    assert _call_protected_with_hosts({'Origin': 'https://bazarr.lan'}, []) == ('Forbidden', 403)


def test_reject_cross_site_prefers_sec_fetch_site_over_origin():
    """
    Test that a cross-site Sec-Fetch-Site is refused even when Origin matches the host.
    """
    assert _call_protected({'Sec-Fetch-Site': 'cross-site', 'Origin': 'http://localhost'}) == ('Forbidden', 403)
