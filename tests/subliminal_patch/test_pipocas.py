from unittest.mock import Mock

import pytest
from subzero.language import Language
from subliminal import Movie
from subliminal.exceptions import AuthenticationError
from subliminal_patch.providers.pipocas import (
    LOGIN_URL,
    SEARCH_URL,
    PipocasProvider,
)


@pytest.mark.parametrize("retry_url", [SEARCH_URL, LOGIN_URL])
def test_search_renews_lost_session_once(monkeypatch, retry_url):
    monkeypatch.setattr(PipocasProvider, "SEARCH_DELAY", 0)
    provider = PipocasProvider()
    login_page = Mock(url=LOGIN_URL, text="<form>Cria uma conta</form>")
    retry_page = login_page if retry_url == LOGIN_URL else Mock(url=retry_url, text="<html></html>")
    provider.session = Mock()
    provider.session.get.side_effect = [login_page, retry_page]
    login = Mock()
    monkeypatch.setattr(provider, "_login", login)

    movie = Movie("Example.2026.mkv", "Example", year=2026)
    languages = {Language("por", "BR")}
    if retry_url == LOGIN_URL:
        with pytest.raises(AuthenticationError, match="not authenticated during search"):
            provider.list_subtitles(movie, languages)
    else:
        assert provider.list_subtitles(movie, languages) == []

    login.assert_called_once_with()
    first_search, retry_search = provider.session.get.call_args_list
    assert first_search.args == (SEARCH_URL,)
    assert retry_search == first_search
