"""Manual search must hide Subvault candidates that cannot identify the episode.

Bazarr's manual results apply the same series/season/episode requirement as the
automatic path, so the reproduced bad candidate must stay out of the manual list
too. Responses are mocked from api.subvault.tv payloads captured 2026-12-14;
this module never touches the network.
"""

from subzero.language import Language

from subliminal_patch.core import Episode
from subliminal_patch.providers.subvault import SubvaultProvider

from bazarr.subtitles.manual import _matches_series_episode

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


def _manual_candidates(requests_mock, video, episode_title):
    payload = {
        "matchingSubtitles": [dict(CANDIDATE)],
        "episode": {"season": 2, "number": 11, "title": episode_title, "show": "Black Clover"},
    }
    requests_mock.get(SHOWS_URL, json=SHOWS_PAYLOAD)
    requests_mock.get(SUBTITLES_URL, json=payload)
    with SubvaultProvider() as provider:
        return provider.list_subtitles(video, EN)


def _visible_in_manual_search(video, subtitles):
    return [sub for sub in subtitles
            if _matches_series_episode(sub, sub.get_matches(video))]


def test_confirmed_candidate_is_visible_in_manual_search(requests_mock):
    video = Episode(**BLACK_CLOVER)
    subtitles = _manual_candidates(requests_mock, video, "Partner")
    assert subtitles
    assert _visible_in_manual_search(video, subtitles) == subtitles


def test_wrong_episode_candidate_is_hidden_in_manual_search(requests_mock):
    video = Episode(**BLACK_CLOVER)
    subtitles = _manual_candidates(requests_mock, video, "N/A")
    assert subtitles
    assert _visible_in_manual_search(video, subtitles) == []


def test_conflicting_title_candidate_is_hidden_in_manual_search(requests_mock):
    video = Episode(**BLACK_CLOVER)
    subtitles = _manual_candidates(requests_mock, video, "Bettering One Another")
    assert subtitles
    assert _visible_in_manual_search(video, subtitles) == []
