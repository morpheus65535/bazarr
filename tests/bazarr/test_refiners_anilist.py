# -*- coding: utf-8 -*-
import pytest

from subliminal import Episode, Movie
from subtitles.refiners import anilist

MAPPINGS = [
    {'anidb_id': 17617, 'anilist_id': 154587, 'mal_id': 52991, 'imdb_id': ['tt22248376']},
    {'anidb_id': 11829, 'anilist_id': 21519, 'mal_id': 32281, 'imdb_id': ['tt0000001', 'tt5311514']},
    {'anidb_id': 4182, 'anilist_id': 2, 'mal_id': 6970, 'imdb_id': ['tt27994756'], 'type': 'TV'},
    {'anidb_id': 13000, 'anilist_id': 3, 'mal_id': 33048, 'imdb_id': ['tt27994756'], 'type': 'MOVIE'},
    {'anidb_id': 1, 'mal_id': 290, 'imdb_id': None},
]


@pytest.fixture(autouse=True)
def mappings(monkeypatch):
    monkeypatch.setattr(anilist.AniListClient, 'get_series_mappings', lambda self: MAPPINGS)


def test_episode_gets_both_ids_from_its_anidb_id():
    video = Episode('frieren.mkv', 'Frieren', 1, 1, series_anidb_id=17617)

    anilist.refine_anilist_ids(video)

    assert (video.anilist_id, video.mal_id) == (154587, 52991)


def test_movie_is_found_by_any_of_its_imdb_ids():
    video = Movie('your.name.mkv', 'Your Name.', imdb_id='tt5311514')

    anilist.refine_anilist_ids(video)

    assert (video.anilist_id, video.mal_id) == (21519, 32281)


def test_movie_is_preferred_over_a_series_with_the_same_imdb_id():
    video = Movie('zegapain.adp.mkv', 'Zegapain ADP', imdb_id='tt27994756')

    anilist.refine_anilist_ids(video)

    assert video.mal_id == 33048


def test_failed_download_of_the_list_does_not_stop_the_search(monkeypatch):
    def fail(self):
        raise ConnectionError

    monkeypatch.setattr(anilist.AniListClient, 'get_series_mappings', fail)
    monkeypatch.setattr(anilist.settings.general, 'enabled_providers', ['jimaku'])

    anilist.refine_from_anilist('dune.mkv', Movie('dune.mkv', 'Dune', imdb_id='tt1160419'))


def test_entry_without_anilist_id_still_gives_mal_id():
    video = Episode('crest.mkv', 'Crest of the Stars', 1, 1, series_anidb_id=1)

    anilist.refine_anilist_ids(video)

    assert (video.anilist_id, video.mal_id) == (None, 290)


def test_unknown_video_is_left_untouched():
    video = Movie('dune.mkv', 'Dune', imdb_id='tt1160419')

    anilist.refine_anilist_ids(video)

    assert video.anilist_id is None
    assert not hasattr(video, 'mal_id')
