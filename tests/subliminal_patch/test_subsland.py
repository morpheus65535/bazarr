import io
import logging
import os
import zipfile

import pytest
from requests.cookies import RequestsCookieJar
from subliminal.exceptions import AuthenticationError
from subliminal.exceptions import ConfigurationError
from subliminal_patch.core import Episode
from subzero.language import Language

from subliminal_patch.providers.subsland import SubslandProvider
from subliminal_patch.providers.subsland import SubslandSubtitle


_DATA = os.path.join(os.path.dirname(__file__), "data")


def _read(name):
    with open(os.path.join(_DATA, name), "rb") as f:
        return f.read()


class Response:
    def __init__(self, content=b"", headers=None, status_code=200, set_cookies=None):
        self.content = content
        self.headers = headers or {"Content-Type": "text/html; charset=windows-1251"}
        self.status_code = status_code
        # (name, value, domain) the server sets, as requests stores them
        self.set_cookies = set_cookies or []

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class Session:
    """Serves search pages by page number, any other GET gets `default`."""

    def __init__(self, pages=None, default=None):
        self.pages = pages or {}
        self.default = default
        self.headers = {}
        self.cookies = RequestsCookieJar()
        self.calls = []

    def get(self, url, params=None, **kwargs):
        self.calls.append((url, dict(params or {}), kwargs))
        response = self.pages[params.get("page", 0)] if params is not None else self.default
        for name, value, domain in response.set_cookies:
            self.cookies.set(name, value, domain=domain)
        return response

    def close(self):
        pass


def make_zip(names):
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        for name in names:
            archive.writestr(name, b"1\r\n00:00:01,000 --> 00:00:02,000\r\nHello\r\n")
    return payload.getvalue()


def make_provider(session):
    provider = SubslandProvider(cookies="uid=1; pass=abc")
    provider.session = session
    return provider


@pytest.fixture
def tulsa_king():
    return Episode(
        "Tulsa.King.S04E08.1080p.WEB.H264-CAKES.mkv",
        "Tulsa King",
        4,
        8,
        year=2022,
        source="Web",
        release_group="CAKES",
        resolution="1080p",
        video_codec="H.264",
    )


@pytest.fixture
def dune_prophecy():
    return Episode(
        "Dune.Prophecy.S01E03.1080p.WEB.x265-JAX.mkv",
        "Dune: Prophecy",
        1,
        3,
        year=2024,
        release_group="JAX",
        resolution="1080p",
    )


@pytest.mark.parametrize("cookies", ["", "   ", None])
def test_cookies_are_required(cookies):
    with pytest.raises(ConfigurationError):
        SubslandProvider(cookies=cookies)


# the shape of a real browser "Cookie" header of subsland.com, with fake values
_BROWSER_COOKIES = (
    "sl_consent=1.f; sl_hv=1797856310.0123456789abcdef01234567; "
    "37039=Frisco.King.S01E02.1080p.HEVC.x265-MeGusta.%28subsland.com%29.zip; "
    "cf_clearance=Abc_Def-123.456-7890; uid=27; "
    "pass=0123456789abcdef0123456789abcdef; sl_prev=0; sl_last=1797859045"
)


@pytest.mark.parametrize(
    "cookies",
    [
        # a value broken by a space or a line break while copying
        "uid=1; pass=a b; PHPSESSID=x",
        "uid=1; pass=abc\ndef",
        "uid=1; pass=",
        "uid=x1; pass=abc",
        # session cookies missing: copied while logged out, or only part of it
        "just some text",
        "uid=1; garbage",
        "sl_consent=1.f; sl_hv=1.abc; cf_clearance=xyz",
        "pass=abc",
        " ; ; ",
    ],
)
def test_invalid_cookies(cookies):
    with pytest.raises(ConfigurationError):
        SubslandProvider(cookies=cookies)


def test_invalid_cookies_error_does_not_leak_values():
    with pytest.raises(ConfigurationError) as error:
        SubslandProvider(cookies="uid=1; pass=secret value123")

    assert "secret" not in str(error.value)
    assert "pass" in str(error.value)


@pytest.mark.parametrize(
    "cookies",
    [
        "uid=1; pass=abc",
        "Cookie: uid=1; pass=abc",
        "  uid=1;pass=abc  ",
        'uid="1"; pass="abc"',
        # other cookies are ignored, even ones SimpleCookie cannot parse
        'consent={"ads": false}; uid=1; ba[d=2; pass=abc; garbage',
    ],
)
def test_valid_cookies(cookies):
    provider = SubslandProvider(cookies=cookies)
    assert provider.cookies == {"uid": "1", "pass": "abc"}


def test_only_session_cookies_are_kept_from_browser_header():
    provider = SubslandProvider(cookies=_BROWSER_COOKIES)
    assert provider.cookies == {
        "uid": "27",
        "pass": "0123456789abcdef0123456789abcdef",
    }


def test_initialize_rejects_expired_cookies(monkeypatch):
    import subliminal_patch.providers.subsland as subsland

    monkeypatch.setattr(
        subsland, "Session", lambda: Session(default=Response(b'<a href="/login">Login</a>'))
    )
    provider = SubslandProvider(cookies="uid=1; pass=abc")
    with pytest.raises(AuthenticationError):
        provider.initialize()


def test_initialize_loads_cookies(monkeypatch):
    import subliminal_patch.providers.subsland as subsland

    session = Session(default=Response(b'<a href="/logout">Logout</a>'))
    monkeypatch.setattr(subsland, "Session", lambda: session)

    provider = SubslandProvider(cookies="uid=1; pass=abc")
    provider.initialize()

    assert session.cookies.get("uid") == "1"
    assert session.cookies.get("pass") == "abc"


def test_list_subtitles_movie_filters_title_year_and_follows_pager(movies):
    session = Session(
        pages={
            0: Response(_read("subsland_search_dune.html")),
            # the second page has no "next" link, so the search stops there
            1: Response(_read("subsland_search_tulsa_king.html")),
        }
    )
    provider = make_provider(session)

    subtitles = provider.list_subtitles(movies["dune"], {Language("bul")})

    assert [call[1] for call in session.calls] == [
        {"s": "Dune", "w": "name", "category": 0},
        {"s": "Dune", "w": "name", "category": 0, "page": 1},
    ]
    ids = {subtitle.id for subtitle in subtitles}
    # Dune (2021) and old releases without a year; not Part Two, Prophecy or
    # other titles that only contain "dune"
    assert {"34866", "32715", "7858", "7857"} <= ids
    assert not ids & {"35103", "35421", "35420", "28531", "5599"}

    subtitle = next(s for s in subtitles if s.id == "32715")
    assert subtitle.fps == 25.0
    assert subtitle.year == 2021
    assert subtitle.page_link.startswith("https://subsland.com/subtitles/")
    assert subtitle.download_link.startswith("https://subsland.com/downloadsubtitles/")


def test_list_subtitles_filters_language(movies):
    session = Session(pages={0: Response(_read("subsland_search_tulsa_king.html"))})
    provider = make_provider(session)

    assert provider.list_subtitles(movies["dune"], {Language("eng")}) == []


def test_list_subtitles_episode(tulsa_king):
    session = Session(pages={0: Response(_read("subsland_search_tulsa_king.html"))})
    provider = make_provider(session)

    subtitles = provider.list_subtitles(tulsa_king, {Language("bul")})

    assert session.calls[0][1]["s"] == "Tulsa King"
    assert [subtitle.id for subtitle in subtitles] == ["36989"]
    # the page link has a Cyrillic title and is sent as the Referer header
    assert subtitles[0].page_link.isascii()
    assert subtitles[0].page_link.endswith("-36989.html")
    subtitles[0].page_link.encode("latin-1")
    assert subtitles[0].release_names == [
        "Tulsa.King.S04E08.1080p.WEB.H264-CAKES",
        "Tulsa.King.S04E08.1080p.HEVC.x265-MeGusta",
    ]

    matches = subtitles[0].get_matches(tulsa_king)
    assert {"series", "season", "episode", "release_group", "resolution"} <= matches


def test_list_subtitles_episode_includes_season_pack(dune_prophecy):
    session = Session(
        pages={
            0: Response(_read("subsland_search_dune.html")),
            1: Response(_read("subsland_search_tulsa_king.html")),
        }
    )
    provider = make_provider(session)

    subtitles = provider.list_subtitles(dune_prophecy, {Language("bul")})

    assert {subtitle.id for subtitle in subtitles} == {"35421", "35392"}
    pack = next(s for s in subtitles if s.id == "35421")
    assert pack.episode is None


def _subtitle(video, episode=None):
    return SubslandSubtitle(
        language=Language("bul"),
        page_link="https://subsland.com/subtitles/x-1.html",
        download_link="https://subsland.com/downloadsubtitles/x.zip",
        subtitle_id="1",
        title="Tulsa King",
        release_names=[],
        season=4,
        episode=episode,
        video=video,
    )


def test_download_subtitle_picks_episode_from_season_pack(tulsa_king):
    archive = make_zip(
        [
            "Tulsa.King.S04E07.1080p.WEB.H264-CAKES.srt",
            "Tulsa.King.S04E08.1080p.WEB.H264-CAKES.srt",
        ]
    )
    session = Session(
        default=Response(archive, headers={"Content-Type": "application/zip"})
    )
    provider = make_provider(session)
    subtitle = _subtitle(tulsa_king)

    provider.download_subtitle(subtitle)

    assert subtitle.content
    assert session.calls[0][2]["headers"]["Referer"] == subtitle.page_link


def test_download_subtitle_bot_check_raises(tulsa_king):
    session = Session(
        default=Response(
            '<div class="cf-turnstile"></div>'.encode("cp1251"), status_code=403
        )
    )
    provider = make_provider(session)

    with pytest.raises(AuthenticationError):
        provider.download_subtitle(_subtitle(tulsa_king, episode=8))


_SECRET = "s3cr3tvalue0123456789"


def _response_leaking_cookie(content):
    return Response(
        content,
        headers={
            "Content-Type": "application/octet-stream",
            "Set-Cookie": "pass=%s; path=/" % _SECRET,
        },
    )


@pytest.mark.parametrize(
    "content",
    [
        # not an archive
        b"not an archive",
        # an archive without a subtitle
        make_zip(["readme.txt"]),
    ],
    ids=["not_archive", "no_subtitle"],
)
def test_download_subtitle_errors_do_not_log_headers(tulsa_king, caplog, content):
    session = Session(default=_response_leaking_cookie(content))
    provider = make_provider(session)
    subtitle = _subtitle(tulsa_king, episode=8)

    with caplog.at_level(logging.DEBUG, logger="subliminal_patch.providers.subsland"):
        provider.download_subtitle(subtitle)

    assert not subtitle.content
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "status 200" in errors[0]
    assert "application/octet-stream" in errors[0]
    assert _SECRET not in caplog.text
    assert "Set-Cookie" not in caplog.text


@pytest.mark.parametrize(
    "name, value",
    [
        ("uid", "12a"),
        ("uid", ""),
        ("pass", "abc def"),
        ("pass", ""),
    ],
)
def test_invalid_cookie_from_response_is_dropped(tulsa_king, caplog, name, value):
    archive = make_zip(["Tulsa.King.S04E08.1080p.WEB.H264-CAKES.srt"])
    session = Session(
        default=Response(
            archive,
            headers={"Content-Type": "application/zip"},
            set_cookies=[(name, value, ".subsland.com")],
        )
    )
    provider = make_provider(session)
    session.cookies.set("uid", "1", domain="subsland.com")
    session.cookies.set("pass", "abc", domain="subsland.com")

    with caplog.at_level(logging.DEBUG, logger="subliminal_patch.providers.subsland"):
        provider.download_subtitle(_subtitle(tulsa_king, episode=8))

    assert provider.cookies == {"uid": "1", "pass": "abc"}
    assert session.cookies.get_dict() == {"uid": "1", "pass": "abc"}
    assert name in caplog.text
    if value:
        assert value not in caplog.text


def test_invalid_cookie_replacing_the_only_one_is_restored(tulsa_king):
    """The server overwrites our cookie on the same domain with a bad value."""
    session = Session(
        default=Response(
            make_zip(["Tulsa.King.S04E08.1080p.WEB.H264-CAKES.srt"]),
            headers={"Content-Type": "application/zip"},
            set_cookies=[("pass", "bad value", "subsland.com")],
        )
    )
    provider = make_provider(session)
    session.cookies.set("uid", "1", domain="subsland.com")
    session.cookies.set("pass", "abc", domain="subsland.com")

    provider.download_subtitle(_subtitle(tulsa_king, episode=8))

    assert session.cookies.get("pass") == "abc"


def test_valid_cookie_from_response_is_kept(monkeypatch):
    import subliminal_patch.providers.subsland as subsland

    session = Session(
        default=Response(
            b'<a href="/logout">Logout</a>',
            set_cookies=[("pass", "fedcba9876543210", "subsland.com")],
        )
    )
    monkeypatch.setattr(subsland, "Session", lambda: session)

    provider = SubslandProvider(cookies="uid=1; pass=abc")
    provider.initialize()

    assert provider.cookies == {"uid": "1", "pass": "fedcba9876543210"}
    assert session.cookies.get("pass") == "fedcba9876543210"


def test_valid_cookie_on_another_domain_is_kept(tulsa_king):
    """'.subsland.com' sorts before 'subsland.com' in the jar: the new value wins."""
    session = Session(
        default=Response(
            make_zip(["Tulsa.King.S04E08.1080p.WEB.H264-CAKES.srt"]),
            headers={"Content-Type": "application/zip"},
            set_cookies=[("pass", "fedcba9876543210", ".subsland.com")],
        )
    )
    provider = make_provider(session)
    session.cookies.set("uid", "1", domain="subsland.com")
    session.cookies.set("pass", "abc", domain="subsland.com")

    provider.download_subtitle(_subtitle(tulsa_king, episode=8))

    assert provider.cookies == {"uid": "1", "pass": "fedcba9876543210"}
