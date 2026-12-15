"""Manual search must not show a Subvault candidate for the wrong episode.

Bazarr's manual results use the same series/season/episode requirement as the
automatic path. These checks call manual_search() itself with mocked provider
responses, so the entry point is covered and not only the filter.

The payloads are captured from api.subvault.tv on 2026-12-14. No test uses the
network.
"""

from types import SimpleNamespace

import pytest
import subliminal
from dogpile.cache.exception import RegionNotConfigured
from subzero.language import Language

import subtitles.manual as manual
import subtitles.pool as subtitle_pool
from subliminal_patch.core import Episode
from subliminal_patch.providers.subvault import SubvaultProvider

EN = {Language.fromietf("en")}
SHOW_ID = "032V1sqscMHvOecw7NGcQf"
SHOWS_URL = "https://api.subvault.tv/shows/external/tvdb/331753"
SUBTITLES_URL = f"https://api.subvault.tv/subtitles/get/{SHOW_ID}/2/11/English"

SHOWS_PAYLOAD = {
    "shows": [
        {
            "id": SHOW_ID,
            "name": "Black Clover",
            "nbSeasons": 4,
            "seasons": [1, 2, 3, 4],
            "tvDbId": 331753,
            "tmdbId": 73223,
            "slug": "black-clover",
        }
    ]
}

CANDIDATE = {
    "subtitleId": "sp_032W7nJfBzvPH8MYAJFLjg_entry_032ig5dESIIgDh0YhOq3Y9",
    "version": "NF, WEB-DL",
    "completed": True,
    "hearingImpaired": False,
    "corrected": False,
    "hd": False,
    "downloadUri": "/subtitles/download/sp_032W7nJfBzvPH8MYAJFLjg_entry_032ig5dESIIgDh0YhOq3Y9",
    "language": "English",
    "discovered": "2026-02-22T01:03:43.043298Z",
    "downloadCount": 477,
    "source": "SuperSubtitles",
    "qualities": [],
    "release": "NF.WEBRip",
}

# Sonarr 2026 cut of the show: season 2 episode 11, absolute 181.
BLACK_CLOVER = dict(
    name="Black Clover - S02E11 - Partner.mkv",
    series="Black Clover",
    season=2,
    episode=11,
    title="Partner",
    year=2017,
    tvdb_id=12006285,
    series_tvdb_id=331753,
    source="Web",
)


def _no_op(*args, **kwargs):
    return None


@pytest.fixture(autouse=True)
def _memory_cache_region(monkeypatch):
    """The application configures the subliminal cache region at startup.

    A bare test process has no backend, so give it an in-memory one. The
    production file backend provides sync(), the in-memory one does not.
    """
    try:
        subliminal.region.backend
    except RegionNotConfigured:
        subliminal.region.configure("dogpile.cache.memory")

    monkeypatch.setattr(subliminal.region.backend, "sync", _no_op, raising=False)


@pytest.fixture
def manual_search_env(monkeypatch):
    """Replace the parts of manual_search that need the running application."""
    monkeypatch.setattr(subtitle_pool, "_update_pool", _no_op)
    monkeypatch.setattr(manual, "_get_pool", lambda *args, **kwargs: SimpleNamespace())
    monkeypatch.setattr(
        manual, "_get_language_obj", lambda *args, **kwargs: (set(EN), False, set())
    )
    monkeypatch.setattr(manual, "_set_forced_providers", _no_op)
    return monkeypatch


def _manual_search(requests_mock, monkeypatch, episode_title):
    video = Episode(**BLACK_CLOVER)
    payload = {
        "matchingSubtitles": [dict(CANDIDATE)],
        "episode": {"season": 2, "number": 11, "title": episode_title, "show": "Black Clover"},
    }
    requests_mock.get(SHOWS_URL, json=SHOWS_PAYLOAD)
    requests_mock.get(SUBTITLES_URL, json=payload)

    with SubvaultProvider() as provider:
        subtitles = provider.list_subtitles(video, EN)

    monkeypatch.setattr(manual, "get_video", lambda *args, **kwargs: video)
    monkeypatch.setattr(
        manual, "list_all_subtitles", lambda videos, languages, pool: {video: subtitles}
    )

    return manual.manual_search(
        "/tv/Black Clover (2017)/Black Clover - S02E11 - Partner.mkv",
        1,
        ["subvault"],
        "Black Clover S02E11 1080p WEB-DL",
        "Black Clover",
        "series",
    )


def test_manual_search_shows_the_confirmed_candidate(manual_search_env, requests_mock):
    results = _manual_search(requests_mock, manual_search_env, "Partner")
    assert len(results) == 1
    assert results[0]["provider"] == "subvault"
    assert results[0]["language"] == "en"


def test_manual_search_hides_the_unresolved_candidate(manual_search_env, requests_mock):
    results = _manual_search(requests_mock, manual_search_env, "N/A")
    assert results == []


def test_manual_search_hides_the_conflicting_candidate(manual_search_env, requests_mock):
    results = _manual_search(requests_mock, manual_search_env, "Bettering One Another")
    assert results == []
