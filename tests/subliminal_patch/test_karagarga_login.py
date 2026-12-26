import pytest
from subliminal.exceptions import AuthenticationError
from subliminal_patch.providers.karagarga import KaragargaProvider

_LOGIN_PAGE = (
    b'<form name="login" method="post">'
    b'<input type="hidden" id="login__token" name="login[_token]" value="csrf-token" />'
    b"</form>"
)


class _FakeResponse:
    content = _LOGIN_PAGE

    def raise_for_status(self):
        return None


class _FakeSession:
    def __init__(self, set_pass_cookie=True):
        self.calls = []
        self.cookies = {}
        self._set_pass_cookie = set_pass_cookie

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return _FakeResponse()

    def post(self, url, data=None, headers=None, **kwargs):
        self.calls.append(("POST", url, {"data": data, "headers": headers, **kwargs}))
        if self._set_pass_cookie:
            self.cookies["pass"] = "cookie"
        return _FakeResponse()


def test_login_main_uses_new_login_form():
    provider = KaragargaProvider("user", "password")
    provider._session = _FakeSession()

    provider._login_main()

    assert [call[0] for call in provider._session.calls] == ["GET", "POST"]
    assert provider._session.calls[0][1] == "https://karagarga.in/login.php"

    _, url, request = provider._session.calls[1]
    assert url == "https://karagarga.in/login.php"
    assert request["data"] == {
        "login[username]": "user",
        "login[password]": "password",
        "login[_token]": "csrf-token",
        "login[submit]": "Log in!",
    }
    assert request["headers"] == {
        "Origin": "https://karagarga.in",
        "Referer": "https://karagarga.in/login.php",
    }


def test_login_main_raises_without_pass_cookie():
    provider = KaragargaProvider("user", "password")
    provider._session = _FakeSession(set_pass_cookie=False)

    with pytest.raises(AuthenticationError, match="Invalid username/password"):
        provider._login_main()
