"""Episode identity checks for the Subvault provider.

The provider answers every episode number of a show with the same subtitle when
it has no episode record for that slot, and reports the episode title as "N/A".
Bazarr used to award season, episode, title and tvdb_id matches anyway, so a
subtitle for a different cut of the show scored 93.6% against a 90% minimum and
was installed for the wrong episode.

Every response below is mocked from a payload captured off api.subvault.tv on
2026-12-14. This module never touches the network.

Run with: pytest tests/bazarr/test_subvault_episode_identity.py
"""

import pytest
from subzero.language import Language

from subliminal_patch.core import Episode, SZProviderPool
from subliminal_patch.providers.subvault import SubvaultProvider, _normalize_title
from subliminal_patch.score import MAX_SCORES, compute_score

EN = {Language.fromietf("en")}
THRESHOLD = 90.0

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

FULL_RELEASE = "Black.Clover.S02E11.1080p.WEB-DL.AAC2.0.H.264-GROUP"


def _episode_payload(title, version="NF, WEB-DL"):
    return {
        "matchingSubtitles": [dict(CANDIDATE, version=version)],
        "episode": {"season": 2, "number": 11, "title": title, "show": "Black Clover"},
    }


def _list_subtitles(requests_mock, video, title, version="NF, WEB-DL"):
    requests_mock.get(SHOWS_URL, json=SHOWS_PAYLOAD)
    requests_mock.get(SUBTITLES_URL, json=_episode_payload(title, version))
    with SubvaultProvider() as provider:
        return provider.list_subtitles(video, EN)


def _score_percent(video, subtitle):
    matches = subtitle.get_matches(video)
    score, _ = compute_score(matches, subtitle, video, subtitle.hearing_impaired)
    return 100.0 * score / MAX_SCORES["episode"], matches


def _is_eligible(video, subtitles, min_score=0):
    """Run Bazarr's automatic download decision with the score gate opened."""
    pool = SZProviderPool(providers={})
    pool.download_subtitle = lambda subtitle: True
    downloaded = pool.download_best_subtitles(
        subtitles, video, EN, min_score=min_score, hearing_impaired="don't prefer"
    )
    return bool(downloaded)


def test_unresolved_episode_is_not_eligible(requests_mock):
    video = Episode(**BLACK_CLOVER)
    subtitles = _list_subtitles(requests_mock, video, "N/A")
    assert subtitles

    percent, matches = _score_percent(video, subtitles[0])
    assert "season" not in matches
    assert "episode" not in matches
    assert percent < THRESHOLD
    assert _is_eligible(video, subtitles) is False


def test_release_name_cannot_supply_identity(requests_mock):
    video = Episode(**BLACK_CLOVER)
    subtitles = _list_subtitles(requests_mock, video, "N/A", version=FULL_RELEASE)
    assert subtitles
    assert _is_eligible(video, subtitles) is False


def test_conflicting_title_is_not_eligible(requests_mock):
    video = Episode(**BLACK_CLOVER)
    subtitles = _list_subtitles(
        requests_mock, video, "Bettering One Another", version=FULL_RELEASE
    )
    assert subtitles

    percent, matches = _score_percent(video, subtitles[0])
    # compute_score adds hearing_impaired to the set it is given, so assert on
    # the identity fields rather than on an empty set.
    assert matches & {"title", "season", "episode", "tvdb_id"} == set()
    assert percent < 1.0
    assert _is_eligible(video, subtitles) is False


def test_matching_title_is_eligible(requests_mock):
    video = Episode(**BLACK_CLOVER)
    subtitles = _list_subtitles(requests_mock, video, "Partner")
    assert subtitles

    percent, _ = _score_percent(video, subtitles[0])
    assert percent >= THRESHOLD
    assert _is_eligible(video, subtitles) is True


def test_provider_record_never_supplies_tvdb_id(requests_mock):
    video = Episode(**BLACK_CLOVER)
    subtitles = _list_subtitles(requests_mock, video, "Partner")
    assert subtitles
    assert "tvdb_id" not in subtitles[0].get_matches(video)


def test_non_latin_titles_do_not_collapse():
    left = _normalize_title("パートナー")
    right = _normalize_title("仲間")
    assert left
    assert right
    assert left != right


def test_non_latin_title_confirms_identity(requests_mock):
    video = Episode(**{**BLACK_CLOVER, "title": "パートナー"})
    subtitles = _list_subtitles(requests_mock, video, "パートナー")
    assert subtitles
    assert {"title", "season", "episode"} <= subtitles[0].get_matches(video)


def test_voicing_marks_are_not_dropped():
    assert _normalize_title("かき") != _normalize_title("かぎ")
    assert _normalize_title("パートナー") != _normalize_title("ハートナー")


def test_indic_vowel_signs_are_not_dropped():
    assert _normalize_title("दिन") != _normalize_title("देन")


def test_composed_and_decomposed_titles_are_equal():
    assert _normalize_title("Café") == _normalize_title("Cafe\u0301")
