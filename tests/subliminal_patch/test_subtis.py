import json
import logging

import pytest
from requests import ConnectionError, Response, Timeout
from subliminal.exceptions import ServiceUnavailable
from subliminal_patch.core import Episode, Movie
from subliminal_patch.providers.subtis import SubtisProvider, SubtisSubtitle
from subliminal_patch.score import DEFAULT_SCORES, ComputeScore
from subzero.language import Language

NAME = "A.Minecraft.Movie.2025.1080p.WEBRip.x265.10bit.AAC5.1-[YTS.MX].mp4"
MATCH_URL = "https://api.subt.is/v2/subtitles/match"
LINK = "https://api.subt.is/v2/torrents/94/subtitles/247/download"
MATCH = {
    "torrent_id": 94,
    "subtitle_id": 247,
    "subtitle_link": LINK,
    "matched_by": "filename",
}
SRT = b"1\n00:00:01,000 --> 00:00:02,000\nHola\n"
SPANISH = Language.fromalpha2("es")
# Bazarr's "Spanish (Latino)"
LATINO = Language("spa", "MX")

# What the provider makes of each answer of /v2/subtitles/match: the API's JSON 400 or 404 is no
# subtitle, anything else means the service is unavailable, which Bazarr throttles.
ANSWERS = [
    (200, "application/json", MATCH, "found"),
    (404, "application/json", {"message": "Subtitle not found"}, "none"),
    (400, "application/json", {"message": "Invalid query"}, "none"),
    (400, "application/json", {"success": False}, "raises"),
    (401, "application/json", {"message": "Unauthorized"}, "raises"),
    (403, "application/json", {"message": "Forbidden"}, "raises"),
    (404, "application/json", "invalid", "raises"),
    (404, "text/plain; charset=UTF-8", "404 Not Found", "raises"),
    (409, "application/json", {"message": "Conflict"}, "raises"),
    (429, "application/json", {"message": "Too Many Requests"}, "raises"),
    (500, "application/json", {"message": "Internal Server Error"}, "raises"),
    (502, "text/html", "<html>Bad Gateway</html>", "raises"),
    (200, "text/html", "<html></html>", "raises"),
    (200, "application/json", [], "raises"),
    (200, "application/json", {"message": "OK"}, "raises"),
    (200, "application/json", dict(MATCH, file_extension="ass"), "raises"),
]


def answer(status, content_type, body):
    """A response of the API, with a JSON body unless `body` is a string or bytes."""
    response = Response()
    response.status_code = status
    response.headers["Content-Type"] = content_type
    if isinstance(body, str):
        body = body.encode()
    response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return response


def movie(name=NAME, **kwargs):
    return Movie(name, "A Minecraft Movie", year=2025, **kwargs)


@pytest.fixture(autouse=True)
def logs(caplog):
    """Bazarr logs the exceptions itself, so the provider logs nothing above debug."""
    logger = "subliminal_patch.providers.subtis"
    caplog.set_level(logging.DEBUG, logger)
    yield caplog
    records = [r for r in caplog.get_records("call") if r.name == logger]
    assert [r for r in records if r.levelno > logging.DEBUG] == []


@pytest.fixture
def provider(mocker):
    with SubtisProvider() as provider:
        mocker.patch.object(provider.session, "get")
        yield provider


@pytest.mark.parametrize("status, content_type, body, outcome", ANSWERS)
def test_list_subtitles_answer(provider, status, content_type, body, outcome):
    provider.session.get.return_value = answer(status, content_type, body)
    if outcome == "raises":
        with pytest.raises(ServiceUnavailable):
            provider.list_subtitles(movie(), {SPANISH})
        return

    subtitles = provider.list_subtitles(movie(), {SPANISH})
    assert [subtitle.id for subtitle in subtitles] == (
        ["247"] if outcome == "found" else []
    )


@pytest.mark.parametrize(
    "error, raised", [(Timeout, Timeout), (ConnectionError, ServiceUnavailable)]
)
def test_list_subtitles_network_error(provider, logs, error, raised):
    provider.session.get.side_effect = error(NAME)
    with pytest.raises(raised) as caught:
        provider.list_subtitles(movie(), {SPANISH})
    assert NAME not in str(caught.value)
    assert NAME not in logs.text


@pytest.mark.parametrize(
    "status, message", [(400, "Invalid request"), (404, "Subtitle not found")]
)
def test_list_subtitles_logs_why_there_is_none(provider, logs, status, message):
    """A refused query and an unknown video are both no subtitle: the log tells them apart."""
    body = {"message": message}
    provider.session.get.return_value = answer(status, "application/json", body)
    assert provider.list_subtitles(movie(), {SPANISH}) == []
    assert f"(HTTP {status}): {message}" in logs.text


def test_list_subtitles_one_request(provider):
    """One request carries everything Bazarr knows of the video, and the API picks the match."""
    provider.session.get.return_value = answer(200, "application/json", MATCH)
    video = movie(
        f"/movies/{NAME}",
        size=123,
        imdb_id="tt3566834",
        hashes={"opensubtitlescom": "1234567890ABCDEF"},
    )

    provider.list_subtitles(video, {SPANISH})

    provider.session.get.assert_called_once()
    assert provider.session.get.call_args.args == (MATCH_URL,)
    assert provider.session.get.call_args.kwargs["params"] == {
        "filename": NAME,
        "filebytes": "123",
        "oshash": "1234567890abcdef",
        "imdb_id": "tt3566834",
        "client": "bazarr",
        "client_version": "2.0.0",
    }


@pytest.mark.parametrize(
    "match, shown",
    [
        (
            dict(MATCH, releases=["1080p WEB FLUX", "720p WEB JFF"]),
            "1080p WEB FLUX, 720p WEB JFF",
        ),
        (MATCH, None),
    ],
)
def test_release_info_is_the_releases_of_the_api(provider, match, shown):
    """It says what the subtitle was made for, never the local file's name."""
    provider.session.get.return_value = answer(200, "application/json", match)
    [subtitle] = provider.list_subtitles(movie(), {SPANISH})
    assert subtitle.release_info == shown


def test_search_without_the_hash_of_an_unreadable_file(provider, mocker, tmp_path):
    """A file that shrinks while it is read makes the hash raise struct.error."""
    video = tmp_path / NAME
    video.write_bytes(b"0" * 1000)
    mocker.patch("subliminal.utils.os.path.getsize", return_value=200_000)
    provider.session.get.return_value = answer(200, "application/json", MATCH)

    assert provider.list_subtitles(movie(str(video)), {SPANISH})

    params = provider.session.get.call_args.kwargs["params"]
    assert params["filename"] == NAME
    assert "oshash" not in params


def test_page_link_is_the_subtitle_page(provider):
    """Bazarr's manual search links it, so it must not be a link that counts a download."""
    provider.session.get.return_value = answer(200, "application/json", MATCH)
    [subtitle] = provider.list_subtitles(movie(), {SPANISH})
    assert subtitle.page_link == "https://subtis.io/subtitle/pair/94/247"
    provider.session.get.assert_called_once()


def test_list_subtitles_episode(provider):
    episode = Episode("The.Show.S01E01.mkv", "The Show", 1, 1)
    assert provider.list_subtitles(episode, {SPANISH}) == []
    provider.session.get.assert_not_called()


def test_list_subtitles_no_language(provider):
    assert provider.list_subtitles(movie(), set()) == []
    provider.session.get.assert_not_called()


@pytest.mark.parametrize(
    "wanted, label", [({LATINO}, LATINO), ({SPANISH, LATINO}, SPANISH)]
)
def test_list_subtitles_language(provider, wanted, label):
    """Both Spanish profiles query Subtis, which has one Spanish subtitle per video."""
    assert {SPANISH, LATINO} <= SubtisProvider.languages
    provider.session.get.return_value = answer(200, "application/json", MATCH)
    assert [
        subtitle.language for subtitle in provider.list_subtitles(movie(), wanted)
    ] == [label]


@pytest.mark.parametrize(
    "match, extra",
    [
        (dict(MATCH, matched_by="oshash"), {"hash"}),
        (dict(MATCH, imdb_id="tt3566834"), {"imdb_id"}),
        (dict(MATCH, imdb_id="tt0000001"), set()),
    ],
)
def test_get_matches(match, extra):
    """The API picks the subtitle for this very file: the file's own name gives the matches."""
    video = movie("/movies/A Minecraft Movie (2025).mp4", imdb_id="tt3566834")
    matches = SubtisSubtitle(SPANISH, match).get_matches(video)
    assert {"title", "year"} <= matches
    assert matches & {"hash", "imdb_id"} == extra


def test_hash_match_is_kept_for_a_renamed_file():
    """The new name lacks the codec and source Bazarr would check a verifiable hash against."""
    video = movie(
        "/movies/A Minecraft Movie (2025).mp4", video_codec="H.265", source="Web"
    )
    subtitle = SubtisSubtitle(SPANISH, dict(MATCH, matched_by="oshash"))

    matches = subtitle.get_matches(video)
    assert "hash" in matches
    assert not matches & {"video_codec", "source"}

    score, _ = ComputeScore()(matches, subtitle, video)
    assert score == DEFAULT_SCORES["movie"]["hash"]


def test_download_subtitle(provider):
    subtitle = SubtisSubtitle(SPANISH, MATCH)
    provider.session.get.return_value = answer(200, "application/x-subrip", SRT)
    provider.download_subtitle(subtitle)
    assert subtitle.content == SRT
    assert provider.session.get.call_args.args == (LINK,)


def test_download_subtitle_gone(provider):
    """A subtitle the API no longer has is skipped, without throttling the provider."""
    subtitle = SubtisSubtitle(SPANISH, MATCH)
    provider.session.get.return_value = answer(
        404, "application/json", {"message": "Gone"}
    )
    provider.download_subtitle(subtitle)
    assert subtitle.content is None


@pytest.mark.parametrize(
    "status, content_type, body",
    [
        (502, "text/html", "<html>Bad Gateway</html>"),
        (200, "application/x-subrip", "<html></html>"),
        (200, "application/x-subrip", b""),
        (200, "text/html", SRT),
        (200, "text/plain", SRT),
        (200, "application/octet-stream", SRT),
    ],
)
def test_download_subtitle_error(provider, status, content_type, body):
    provider.session.get.return_value = answer(status, content_type, body)
    with pytest.raises(ServiceUnavailable):
        provider.download_subtitle(SubtisSubtitle(SPANISH, MATCH))


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_download_subtitle_redirect(requests_mock, status):
    """The API never redirects: a 3xx is another server's, and following it could fetch anything."""
    elsewhere = "https://example.com/247.srt"
    requests_mock.get(LINK, status_code=status, headers={"Location": elsewhere})
    requests_mock.get(
        elsewhere, content=SRT, headers={"Content-Type": "application/x-subrip"}
    )
    subtitle = SubtisSubtitle(SPANISH, MATCH)
    with SubtisProvider() as provider, pytest.raises(ServiceUnavailable):
        provider.download_subtitle(subtitle)
    assert [request.url for request in requests_mock.request_history] == [LINK]
    assert subtitle.content is None
