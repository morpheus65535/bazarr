# -*- coding: utf-8 -*-
import pytest

from subliminal_patch.core import Episode, Movie
from subliminal_patch.providers.opensubtitlescom import OpenSubtitlesComProvider


@pytest.fixture
def movie():
    return Movie(name='April.mkv', title='April', year=2025, imdb_id='tt31350080')


@pytest.fixture
def episode():
    return Episode(name='Show.S01E02.mkv', series='Show', season=1, episode=2,
                   series_imdb_id='tt2560140', imdb_id='tt0000001')


def test_movie_matches_on_imdb_id(movie):
    details = {'imdb_id': 31350080, 'parent_imdb_id': None}
    assert OpenSubtitlesComProvider.imdb_ids_match(details, movie) is True


def test_movie_does_not_match_different_imdb_id(movie):
    details = {'imdb_id': 1234567, 'parent_imdb_id': None}
    assert OpenSubtitlesComProvider.imdb_ids_match(details, movie) is False


def test_movie_without_parent_imdb_id_key_does_not_raise(movie):
    details = {'imdb_id': 31350080}
    assert OpenSubtitlesComProvider.imdb_ids_match(details, movie) is True


def test_movie_without_imdb_id_never_matches():
    movie = Movie(name='April.mkv', title='April', year=2025)
    details = {'imdb_id': 31350080, 'parent_imdb_id': 31350080}
    assert OpenSubtitlesComProvider.imdb_ids_match(details, movie) is False


def test_episode_matches_on_parent_series_imdb_id(episode):
    details = {'parent_imdb_id': 2560140, 'imdb_id': 9999999}
    assert OpenSubtitlesComProvider.imdb_ids_match(details, episode) is True


def test_episode_matches_on_own_imdb_id_when_parent_differs(episode):
    details = {'parent_imdb_id': 1111111, 'imdb_id': 1}
    assert OpenSubtitlesComProvider.imdb_ids_match(details, episode) is True


def test_episode_without_series_imdb_id_falls_back_to_own_id():
    episode = Episode(name='Show.S01E02.mkv', series='Show', season=1, episode=2, imdb_id='tt0000001')
    details = {'parent_imdb_id': None, 'imdb_id': 1}
    assert OpenSubtitlesComProvider.imdb_ids_match(details, episode) is True


def test_episode_no_ids_on_video_never_matches():
    episode = Episode(name='Show.S01E02.mkv', series='Show', season=1, episode=2)
    details = {'parent_imdb_id': None, 'imdb_id': None}
    assert OpenSubtitlesComProvider.imdb_ids_match(details, episode) is False


def test_missing_keys_in_details_do_not_match_unset_video_id():
    episode = Episode(name='Show.S01E02.mkv', series='Show', season=1, episode=2)
    assert OpenSubtitlesComProvider.imdb_ids_match({}, episode) is False
