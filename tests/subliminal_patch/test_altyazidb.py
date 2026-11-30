# -*- coding: utf-8 -*-

import io
import zipfile

import pytest

from subliminal.exceptions import AuthenticationError, ConfigurationError
from subliminal_patch.exceptions import APIThrottled
from subliminal_patch.providers.altyazidb import AltyaziDBProvider
from subzero.language import Language


SERVER = "https://altyazidb.com/api/v1"
SEARCH_URL = f"{SERVER}/search"


def search_payload(*items):
    return {
        "success": True,
        "data": list(items),
        "pagination": {"current_page": 1, "total_pages": 1},
    }


def movie_item(sub_id, language="tr", **overrides):
    item = {
        "id": str(sub_id),
        "language": language,
        "season": None,
        "episode": None,
        "fps": "23.976",
        "version_groups": ["WEB-DL"],
        "releases": ["Dune.2021.1080p.WEBRip.DD5.1.x264-SHITBOX"],
        "versions": [],
        "translator": "sacrer",
        "uploader": "Onur",
        "downloads": 120,
        "is_package": 0,
        "hearing_impaired": 0,
        "forced": 0,
        "download_url": f"{SERVER}/download?sub_id={sub_id}",
    }
    item.update(overrides)
    return item


def episode_item(sub_id, season, episode, **overrides):
    item = {
        "id": str(sub_id),
        "language": "tr",
        "season": season,
        "episode": str(episode),
        "fps": "23.976",
        "releases": ["Game.of.Thrones.S03E10.Mhysa.720p.WEB-DL.DD5.1.H.264-NTb"],
        "hearing_impaired": 0,
        "forced": 0,
        "download_url": f"{SERVER}/download?sub_id={sub_id}",
    }
    item.update(overrides)
    return item


@pytest.fixture
def provider():
    with AltyaziDBProvider("fake-key") as provider:
        yield provider


def test_requires_api_key():
    with pytest.raises(ConfigurationError):
        AltyaziDBProvider()


def test_sends_api_key_header(provider, movies, requests_mock):
    requests_mock.get(SEARCH_URL, json=search_payload())

    provider.list_subtitles(movies["dune"], {Language("tur")})

    assert requests_mock.last_request.headers["X-API-Key"] == "fake-key"
    assert requests_mock.last_request.qs["imdb_id"] == ["tt1160419"]
    assert requests_mock.last_request.qs["lang"] == ["tr"]


def test_movie_search_by_imdb_id(provider, movies, requests_mock):
    requests_mock.get(SEARCH_URL, json=search_payload(movie_item(1)))

    subtitles = provider.list_subtitles(movies["dune"], {Language("tur")})

    assert len(subtitles) == 1
    subtitle = subtitles[0]
    assert subtitle.id == "1"
    assert subtitle.language == Language("tur")
    assert subtitle.uploader == "sacrer"
    assert subtitle.fps == 23.976

    matches = subtitle.get_matches(movies["dune"])
    assert "imdb_id" in matches
    assert "title" in matches
    assert "year" in matches
    assert "release_group" in matches
    assert "tmdb_id" not in matches


def test_movie_title_fallback(provider, movies, requests_mock):
    requests_mock.get(SEARCH_URL, json=search_payload(movie_item(2)))

    subtitles = provider.list_subtitles(movies["enders_game"], {Language("tur")})

    assert requests_mock.last_request.qs["title"] == ["ender's game"]
    assert requests_mock.last_request.qs["type"] == ["movie"]
    assert requests_mock.last_request.qs["year"] == ["2013"]
    assert "imdb_id" not in requests_mock.last_request.qs

    matches = subtitles[0].get_matches(movies["enders_game"])
    assert "title" in matches
    assert "imdb_id" not in matches


def test_requested_language_not_indexed(provider, movies, requests_mock):
    # No request must be made: the API only indexes tr and en
    assert provider.list_subtitles(movies["dune"], {Language("fra")}) == []


def test_item_language_outside_request_is_dropped(provider, movies, requests_mock):
    # Asked for tr, the item claims en: cross-check and drop
    requests_mock.get(SEARCH_URL, json=search_payload(movie_item(3, language="en")))

    assert provider.list_subtitles(movies["dune"], {Language("tur")}) == []


def test_hearing_impaired_variant(provider, movies, requests_mock):
    requests_mock.get(
        SEARCH_URL, json=search_payload(movie_item(4, hearing_impaired=1))
    )

    # A plain profile must not get the hi variant...
    assert provider.list_subtitles(movies["dune"], {Language("tur")}) == []

    # ...but an hi profile must
    subtitles = provider.list_subtitles(movies["dune"], {Language("tur", hi=True)})
    assert len(subtitles) == 1
    assert subtitles[0].language == Language("tur", hi=True)


def test_forced_variant(provider, movies, requests_mock):
    requests_mock.get(SEARCH_URL, json=search_payload(movie_item(5, forced=1)))

    assert provider.list_subtitles(movies["dune"], {Language("tur")}) == []

    subtitles = provider.list_subtitles(movies["dune"], {Language("tur", forced=True)})
    assert len(subtitles) == 1
    assert subtitles[0].language == Language("tur", forced=True)


def test_episode_search(provider, episodes, requests_mock):
    requests_mock.get(
        SEARCH_URL,
        json=search_payload(
            episode_item(10, 3, 10),
            # partial pack covering the target episode
            episode_item(11, 3, "9-12", episode_start=9, episode_end=12,
                         package_type="partial", is_package=1),
            # full season pack
            episode_item(12, 3, "PAKET", package_type="full", is_package=1),
        ),
    )

    subtitles = provider.list_subtitles(episodes["got_s03e10"], {Language("tur")})

    assert requests_mock.last_request.qs["imdb_id"] == ["tt0944947"]
    assert requests_mock.last_request.qs["season"] == ["3"]
    assert requests_mock.last_request.qs["episode"] == ["10"]

    assert len(subtitles) == 3
    by_id = {subtitle.id: subtitle for subtitle in subtitles}

    single = by_id["10"]
    assert not single.is_pack
    assert single.episode == 10

    partial = by_id["11"]
    assert partial.is_pack

    full = by_id["12"]
    assert full.is_pack

    for subtitle in subtitles:
        matches = subtitle.get_matches(episodes["got_s03e10"])
        assert "series_imdb_id" in matches
        assert "season" in matches
        assert "episode" in matches


def test_episode_out_of_scope_results_are_dropped(provider, episodes, requests_mock):
    requests_mock.get(
        SEARCH_URL,
        json=search_payload(
            # pack not covering the target episode
            episode_item(20, 3, "1-4", episode_start=1, episode_end=4),
            # another episode
            episode_item(21, 3, 9),
            # another season
            episode_item(22, 4, 10),
        ),
    )

    assert provider.list_subtitles(episodes["got_s03e10"], {Language("tur")}) == []


def test_authentication_error(provider, movies, requests_mock):
    requests_mock.get(SEARCH_URL, status_code=401, json={"success": False})

    with pytest.raises(AuthenticationError):
        provider.list_subtitles(movies["dune"], {Language("tur")})


def test_rate_limit_throttles(provider, movies, requests_mock):
    requests_mock.get(SEARCH_URL, status_code=429, json={"success": False})

    with pytest.raises(APIThrottled):
        provider.list_subtitles(movies["dune"], {Language("tur")})


def test_not_found_is_not_provider_failure(provider, movies, requests_mock):
    requests_mock.get(SEARCH_URL, status_code=404, json={"success": False})

    # A missing content id concerns this request only
    assert provider.list_subtitles(movies["dune"], {Language("tur")}) == []


def test_download_plain_subtitle(provider, movies, requests_mock):
    requests_mock.get(SEARCH_URL, json=search_payload(movie_item(30)))
    requests_mock.get(
        f"{SERVER}/download?sub_id=30", content=b"1\r\n00:00:01,000 --> 00:00:02,000\r\nHi\r\n"
    )

    subtitles = provider.list_subtitles(movies["dune"], {Language("tur")})
    provider.download_subtitle(subtitles[0])

    assert subtitles[0].content is not None
    assert b"Hi" in subtitles[0].content


def test_download_pack_archive_extracts_target_episode(provider, episodes, requests_mock):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zip_file:
        zip_file.writestr("Game.of.Thrones.S03E09.srt", "wrong episode")
        zip_file.writestr("Game.of.Thrones.S03E10.srt", "right episode")
    archive.seek(0)

    requests_mock.get(
        SEARCH_URL,
        json=search_payload(
            episode_item(40, 3, "PAKET", package_type="full", is_package=1)
        ),
    )
    requests_mock.get(f"{SERVER}/download?sub_id=40", content=archive.getvalue())

    subtitles = provider.list_subtitles(episodes["got_s03e10"], {Language("tur")})
    provider.download_subtitle(subtitles[0])

    assert b"right episode" in subtitles[0].content


def test_download_rejected_subtitle_keeps_content_none(provider, movies, requests_mock):
    requests_mock.get(SEARCH_URL, json=search_payload(movie_item(50)))
    requests_mock.get(f"{SERVER}/download?sub_id=50", status_code=404, json={"success": False})

    subtitles = provider.list_subtitles(movies["dune"], {Language("tur")})
    provider.download_subtitle(subtitles[0])

    assert subtitles[0].content is None
