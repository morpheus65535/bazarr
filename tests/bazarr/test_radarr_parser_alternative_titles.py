import ast
from unittest import mock

import pytest

from radarr.sync import parser


def _movie_payload(**overrides: object) -> dict:
    payload = {
        'id': 1, 'title': 'Inception', 'tmdbId': 27205, 'imdbId': 'tt1375666', 'year': 2010,
        'sortTitle': 'inception', 'monitored': True, 'overview': '', 'images': [], 'tags': [],
        'qualityProfileId': 1, 'alternateTitles': [], 'originalTitle': 'Inception',
        'movieFile': {
            'id': 10, 'path': '/movies/Inception.mkv', 'size': 1000, 'sceneName': None,
            'quality': {'quality': {'name': 'Bluray-1080p', 'resolution': 1080}},
        },
    }
    payload.update(overrides)
    return payload


@pytest.fixture
def radarr_info() -> mock.Mock:
    info = mock.Mock()
    info.is_legacy.return_value = False
    with mock.patch.object(parser, 'get_radarr_info', info), \
            mock.patch.object(parser.settings.general, 'parse_embedded_audio_track', False), \
            mock.patch.object(parser.settings.general, 'movie_tag_enabled', False):
        yield info


def _parse(movie: dict, radarr_info: mock.Mock) -> list[str]:
    parsed = parser.movieParser(movie, action='update', tags_dict=[], language_profiles=[],
                                movie_default_profile=None, audio_profiles=[])
    return ast.literal_eval(parsed['alternativeTitles'])


def test_original_title_is_prepended_to_alternate_titles(radarr_info: mock.Mock) -> None:
    movie = _movie_payload(originalTitle='Ratatouille',
                           alternateTitles=[{'title': 'Remy'}, {'title': 'Ratatui'}])

    assert _parse(movie, radarr_info) == ['Ratatouille', 'Remy', 'Ratatui']


def test_original_title_is_not_duplicated(radarr_info: mock.Mock) -> None:
    movie = _movie_payload(originalTitle='Inception',
                           alternateTitles=[{'title': 'Inception'}, {'title': 'Origen'}])

    assert _parse(movie, radarr_info) == ['Inception', 'Origen']


def test_original_title_without_alternate_titles(radarr_info: mock.Mock) -> None:
    movie = _movie_payload(originalTitle='Amélie', alternateTitles=[])

    assert _parse(movie, radarr_info) == ['Amélie']


@pytest.mark.parametrize('original_title', [None, ''])
def test_empty_original_title_keeps_alternate_titles_only(radarr_info: mock.Mock,
                                                           original_title: str | None) -> None:
    movie = _movie_payload(originalTitle=original_title, alternateTitles=[{'title': 'Origen'}])

    assert _parse(movie, radarr_info) == ['Origen']


def test_missing_original_title_key_keeps_alternate_titles_only(radarr_info: mock.Mock) -> None:
    movie = _movie_payload(alternateTitles=[{'title': 'Origen'}])
    del movie['originalTitle']

    assert _parse(movie, radarr_info) == ['Origen']


def test_no_titles_at_all_stores_empty_list(radarr_info: mock.Mock) -> None:
    movie = _movie_payload(alternateTitles=[])
    del movie['originalTitle']

    assert _parse(movie, radarr_info) == []


def test_legacy_radarr_reads_alternative_titles_key(radarr_info: mock.Mock) -> None:
    radarr_info.is_legacy.return_value = True
    movie = _movie_payload(originalTitle='Ratatouille', alternativeTitles=[{'title': 'Remy'}])
    del movie['alternateTitles']

    assert _parse(movie, radarr_info) == ['Ratatouille', 'Remy']
