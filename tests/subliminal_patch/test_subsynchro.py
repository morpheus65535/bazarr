# -*- coding: utf-8 -*-
from unittest.mock import Mock

import pytest
from requests.exceptions import JSONDecodeError

from subliminal_patch.core import Movie
from subliminal_patch.providers import subsynchro
from subliminal_patch.providers.subsynchro import (
    SERVER_URL,
    SEARCH_URL,
    SubsynchroProvider,
)

FILM_URL = "https://www.subsynchro.com/2010/278-inception.html"
RELEASE_URL = "https://www.subsynchro.com/2010/inception/inception-2010-dvdr.html"
FILE_DOWNLOAD_URL = "https://www.subsynchro.com/telecharger-le-fichier-1-x.html"

LIST_PAGE = """
<ul>
<li class="col1"><a href="2010/278-inception.html"><img alt="Inception"/></a></li>
<li class="col2" title="Inception"><h2><a href="2010/278-inception.html">Inception</a></h2></li>
<li class="col1"><a href="2011/1-inception-remake.html"></a></li>
<li class="col2" title="Remake"><h2><a href="2011/1-inception-remake.html">Inception remake</a></h2></li>
</ul>
"""

FILM_PAGE = """
<html><head>
<meta property="og:title" content="Telechargez les sous-titres du film &laquo; Inception &raquo; sur SubSynchro" />
</head><body>
<table class="liste_release tablesorter"><tbody>
<tr id="release_1" class="ligne  fichier_1 ">
  <td class="col3"><a href="2010/inception/inception-2010-dvdr.html" title="Inception.2010.DVDR-FWD">Inception.2010.DVDR-</a><a href="team.html" title="FWD">FWD</a></td>
</tr>
<tr id="release_2" class="ligne  opacity fichier_0 ">
  <td class="col3"><a href="2010/inception/empty.html" title="Inception.2010.Empty">Inception.2010.Empty</a></td>
</tr>
</tbody></table>
</body></html>
"""

RELEASE_PAGE = f"""
<html><body>
<article id="fichier_1" class="fichier zone_2">
  <div class="content">
    <h4><a href="2010/inception/fichier-1.html">Inception.2010.DVDR-FWD.srt</a></h4>
    <a href="{FILE_DOWNLOAD_URL}" class="telecharger background_1">Telecharger</a>
  </div>
</article>
</body></html>
"""


class FakeResponse:
    """Minimal stand-in for requests.Response."""

    def __init__(self, text="", url="", status_code=200, json_data=None, json_error=False):
        self.text = text
        self.url = url
        self.status_code = status_code
        self.ok = status_code < 400
        self._json = json_data
        self._json_error = json_error
        self.content = b""

    def json(self):
        if self._json_error:
            raise JSONDecodeError("no json", "", 0)
        return self._json

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(f"HTTP {self.status_code}")


def _provider(get_routes, post_response=None):
    """Build a provider whose HTTP session is served from a route table."""
    provider = SubsynchroProvider()
    provider.initialize()

    def fake_get(url, **kwargs):
        if url not in get_routes:
            return FakeResponse(status_code=404, url=url)
        return get_routes[url]

    provider.session = Mock()
    provider.session.get.side_effect = fake_get
    provider.session.post.return_value = post_response or FakeResponse(
        text=LIST_PAGE, url=SEARCH_URL
    )
    return provider


@pytest.fixture
def video():
    return Movie("Inception.2010.1080p.BluRay.x264-SPARKS", "Inception", year=2010)


def test_api_is_used_when_available(video):
    payload = {
        "status": 200,
        "data": [
            {
                "titre": "Inception",
                "titre_original": "Inception",
                "release": "Inception.2010.DVDR-FWD",
                "filename": "Inception.2010.DVDR-FWD.srt",
                "telechargement": FILE_DOWNLOAD_URL,
            }
        ],
    }
    provider = _provider({SERVER_URL: FakeResponse(json_data=payload)})

    subtitles = provider.query({subsynchro.Language.fromalpha2("fr")}, video)

    assert len(subtitles) == 1
    assert subtitles[0].download_url == FILE_DOWNLOAD_URL
    assert {"title", "year"} <= subtitles[0].matches
    provider.session.post.assert_not_called()


def test_api_no_results_returns_empty_without_fallback(video):
    provider = _provider({SERVER_URL: FakeResponse(json_data={"status": 404})})

    assert provider.query(set(), video) == []
    provider.session.post.assert_not_called()


@pytest.mark.parametrize(
    "api_response",
    [
        FakeResponse(status_code=404),
        FakeResponse(json_error=True),
        FakeResponse(json_data=["unexpected", "list"]),
    ],
)
def test_falls_back_to_html_when_api_unusable(video, api_response):
    provider = _provider(
        {
            SERVER_URL: api_response,
            FILM_URL: FakeResponse(text=FILM_PAGE, url=FILM_URL),
            RELEASE_URL: FakeResponse(text=RELEASE_PAGE, url=RELEASE_URL),
        }
    )

    subtitles = provider.query(set(), video)

    assert [s.download_url for s in subtitles] == [FILE_DOWNLOAD_URL]
    assert subtitles[0].filename == "Inception.2010.DVDR-FWD.srt"
    assert {"title", "year"} <= subtitles[0].matches


def test_html_search_follows_list_to_film_and_release(video):
    provider = _provider(
        {
            SERVER_URL: FakeResponse(status_code=404),
            FILM_URL: FakeResponse(text=FILM_PAGE, url=FILM_URL),
            RELEASE_URL: FakeResponse(text=RELEASE_PAGE, url=RELEASE_URL),
        }
    )

    subtitles = provider._query_html(video)

    assert len(subtitles) == 1
    provider.session.post.assert_called_once()
    assert provider.session.post.call_args.kwargs["files"] == {"q": (None, "Inception")}
    requested = [c.args[0] for c in provider.session.get.call_args_list]
    assert FILM_URL in requested
    assert RELEASE_URL in requested
    # Remake (2011) is filtered out by year and never fetched
    assert "https://www.subsynchro.com/2011/1-inception-remake.html" not in requested


def test_html_redirect_to_single_film_page(video):
    redirected = FakeResponse(text=FILM_PAGE, url=FILM_URL)
    provider = _provider(
        {RELEASE_URL: FakeResponse(text=RELEASE_PAGE, url=RELEASE_URL)},
        post_response=redirected,
    )

    subtitles = provider._query_html(video)

    assert [s.download_url for s in subtitles] == [FILE_DOWNLOAD_URL]
    requested = [c.args[0] for c in provider.session.get.call_args_list]
    assert requested == [RELEASE_URL]


def test_year_mismatch_is_skipped(video):
    other_year = Movie("Inception.1972.DVDRip-X", "Inception", year=1972)
    provider = _provider({})

    assert provider._query_html(other_year) == []
    provider.session.get.assert_not_called()


def test_relative_links_resolve_against_site_root():
    assert (
        subsynchro._absolute("2010/inception/x.html")
        == "https://www.subsynchro.com/2010/inception/x.html"
    )
    assert subsynchro._absolute(FILE_DOWNLOAD_URL) == FILE_DOWNLOAD_URL


def test_get_matches_uses_filename_and_release(video):
    subtitle = subsynchro.SubsynchroSubtitle(
        subsynchro.Language.fromalpha2("fr"),
        "Inception.2010.DVDR-FWD",
        "Inception.2010.DVDR-FWD.srt",
        FILE_DOWNLOAD_URL,
        None,
    )

    matches = subtitle.get_matches(video)

    assert {"title", "year"} <= matches


@pytest.mark.parametrize(
    "video_title, candidate, expected",
    [
        ("Up", "Up", True),
        ("Up", "Upgrade", False),
        ("Up", "Up in the Air", False),
        ("It", "It", True),
        ("It", "It Follows", False),
        ("Her", "Her", True),
        ("Her", "Herself", False),
        ("Matrix", "The Matrix", True),
        ("Matrix", "The Matrix Reloaded", True),
        ("Matrix", "Matrixxx", False),
        ("Terminator", "Terminator 2: Judgment Day", True),
        ("Terminator", "Exterminator", False),
        ("Spider-Man", "Spider Man", True),
        ("Inception", "Inception", True),
        ("", "Inception", False),
        ("Inception", "", False),
    ],
)
def test_title_matches_uses_whole_words_and_exact_short_titles(
    video_title, candidate, expected
):
    assert subsynchro._title_matches(video_title, candidate) is expected


def test_short_title_does_not_match_unrelated_films_in_html_search():
    list_page = """
    <ul>
    <li class="col2" title="Upgrade"><h2><a href="2018/9999-upgrade.html">Upgrade</a></h2></li>
    <li class="col2" title="Up"><h2><a href="2009/1-up.html">Up</a></h2></li>
    </ul>
    """
    up_film = """
    <html><head><meta property="og:title" content="&laquo; Up &raquo;" /></head>
    <body><table class="liste_release"><tbody></tbody></table></body></html>
    """
    provider = _provider(
        {"https://www.subsynchro.com/2009/1-up.html": FakeResponse(text=up_film)},
        post_response=FakeResponse(text=list_page, url=SEARCH_URL),
    )
    video = Movie("Up.2009.1080p.BluRay.x264-SPARKS", "Up", year=2009)

    provider._query_html(video)

    requested = [c.args[0] for c in provider.session.get.call_args_list]
    assert requested == ["https://www.subsynchro.com/2009/1-up.html"]
