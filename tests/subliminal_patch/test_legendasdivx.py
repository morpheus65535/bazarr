# -*- coding: utf-8 -*-
from unittest.mock import Mock, patch

import pytest
from requests.cookies import RequestsCookieJar
from subliminal.exceptions import AuthenticationError, ServiceUnavailable

from subliminal_patch.providers import legendasdivx
from subliminal_patch.providers.legendasdivx import LegendasdivxProvider

LOGIN_PAGE = b'<html><form><input type="hidden" name="sid" value="abc"/>' \
             b'<input type="submit" name="login" value="Ligue-se"/></form></html>'


class FakeSession:
    """Minimal stand-in for RetryingCFSession that replays a scripted login POST."""

    def __init__(self, post_cookies: dict[str, str]) -> None:
        self.cookies = RequestsCookieJar()
        self.headers = {}
        self._post_cookies = post_cookies

    def get(self, url: str, **kwargs) -> Mock:
        # Anonymous guest cookies, as the live login page sets them today (no PHPSESSID).
        self.cookies.set("phpbb3_2z8zs_sid", "abc", domain=".legendasdivx.pt", path="/")
        self.cookies.set("phpbb3_2z8zs_u", "1", domain=".legendasdivx.pt", path="/")
        self.cookies.set("phpbb3_2z8zs_k", "", domain=".legendasdivx.pt", path="/")
        return Mock(content=LOGIN_PAGE, status_code=200, raise_for_status=lambda: None)

    def post(self, url: str, data: dict) -> Mock:
        for name, value in self._post_cookies.items():
            self.cookies.set(name, value, domain=".legendasdivx.pt", path="/")
        return Mock(content=b"", status_code=200, raise_for_status=lambda: None)

    def close(self) -> None:
        pass


def _provider_with(post_cookies: dict[str, str]) -> tuple[LegendasdivxProvider, Mock]:
    provider = LegendasdivxProvider("user", "pass")
    provider.session = FakeSession(post_cookies)
    region = Mock()
    return provider, region


def test_login_succeeds_with_phpbb_user_id_and_no_phpsessid():
    provider, region = _provider_with({"phpbb3_2z8zs_u": "12345", "phpbb3_2z8zs_sid": "newsid"})
    with patch.object(legendasdivx, "sleep"), patch.object(legendasdivx, "region", region):
        provider.login()

    region.set.assert_called_once()
    key, cookies = region.set.call_args[0]
    assert key == "legendasdivx_cookies2"
    assert cookies.get_dict()["phpbb3_2z8zs_u"] == "12345"


def test_login_rejected_when_user_id_stays_anonymous():
    provider, region = _provider_with({})
    with patch.object(legendasdivx, "sleep"), patch.object(legendasdivx, "region", region):
        with pytest.raises(AuthenticationError, match="Login rejected"):
            provider.login()

    region.set.assert_not_called()


def test_login_rejected_when_user_id_cookie_missing():
    provider, region = _provider_with({})


    def get_without_user_id(url, **kwargs):
        provider.session.cookies.set("phpbb3_2z8zs_sid", "abc", domain=".legendasdivx.pt", path="/")
        return Mock(content=LOGIN_PAGE, status_code=200, raise_for_status=lambda: None)

    provider.session.get = get_without_user_id
    with patch.object(legendasdivx, "sleep"), patch.object(legendasdivx, "region", region):
        with pytest.raises(AuthenticationError):
            provider.login()

    region.set.assert_not_called()


def test_unexpected_keyerror_is_not_reported_as_credentials_error():
    provider, region = _provider_with({"phpbb3_2z8zs_u": "12345"})
    provider.session.get = Mock(side_effect=KeyError("boom"))
    with patch.object(legendasdivx, "sleep"), patch.object(legendasdivx, "region", region):
        with pytest.raises(ServiceUnavailable):
            provider.login()


def test_login_succeeds_with_any_phpbb_cookie_prefix():
    provider, region = _provider_with({"phpbb3_otherpfx_u": "777"})
    with patch.object(legendasdivx, "sleep"), patch.object(legendasdivx, "region", region):
        provider.login()

    region.set.assert_called_once()


def test_session_id_cookie_alone_does_not_count_as_logged_in():
    # phpbb3_*_sid carries a non-anonymous value even for guests; only the *_u cookie signals a login.
    provider, region = _provider_with({"phpbb3_2z8zs_sid": "newsid"})
    with patch.object(legendasdivx, "sleep"), patch.object(legendasdivx, "region", region):
        with pytest.raises(AuthenticationError):
            provider.login()

    region.set.assert_not_called()
