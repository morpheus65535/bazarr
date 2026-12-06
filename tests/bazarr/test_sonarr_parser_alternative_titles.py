import ast
from unittest import mock

import pytest

from sonarr.sync import parser


def _series_payload(**overrides: object) -> dict:
    payload = {
        'title': 'Dark', 'path': '/tv/dark', 'tvdbId': 1, 'id': 1, 'overview': '', 'images': [],
        'alternateTitles': [], 'tags': [], 'sortTitle': 'dark', 'year': 2017, 'seriesType': 'standard',
        'monitored': True, 'originalTitle': 'Dark',
    }
    payload.update(overrides)
    return payload


@pytest.fixture
def sonarr_info() -> mock.Mock:
    info = mock.Mock()
    info.is_legacy.return_value = False
    with mock.patch.object(parser, 'get_sonarr_info', info):
        yield info


def _parse(show: dict) -> list[str]:
    parsed = parser.seriesParser(show, action='update', tags_dict=[], language_profiles=[],
                                 serie_default_profile=None, audio_profiles=[])
    return ast.literal_eval(parsed['alternativeTitles'])


def test_original_title_is_prepended_to_alternate_titles(sonarr_info: mock.Mock) -> None:
    show = _series_payload(title='Money Heist', originalTitle='La casa de papel',
                           alternateTitles=[{'title': 'Money Heist'}, {'title': 'Paper House'}])

    assert _parse(show) == ['La casa de papel', 'Paper House']


def test_original_title_is_not_duplicated(sonarr_info: mock.Mock) -> None:
    show = _series_payload(title='Money Heist', originalTitle='Paper House',
                           alternateTitles=[{'title': 'Paper House'}, {'title': 'Money Heist'}])

    assert _parse(show) == ['Paper House']


def test_original_title_equal_to_show_title_is_not_added(sonarr_info: mock.Mock) -> None:
    show = _series_payload(title='Dark', originalTitle='Dark', alternateTitles=[{'title': 'Dunkel'}])

    assert _parse(show) == ['Dunkel']


def test_original_title_without_alternate_titles(sonarr_info: mock.Mock) -> None:
    show = _series_payload(title='Money Heist', originalTitle='La casa de papel', alternateTitles=[])

    assert _parse(show) == ['La casa de papel']


@pytest.mark.parametrize('original_title', [None, ''])
def test_empty_original_title_keeps_alternate_titles_only(sonarr_info: mock.Mock,
                                                           original_title: str | None) -> None:
    show = _series_payload(title='Money Heist', originalTitle=original_title,
                           alternateTitles=[{'title': 'Paper House'}])

    assert _parse(show) == ['Paper House']


def test_missing_original_title_key_keeps_alternate_titles_only(sonarr_info: mock.Mock) -> None:
    show = _series_payload(title='Money Heist', alternateTitles=[{'title': 'Paper House'}])
    del show['originalTitle']

    assert _parse(show) == ['Paper House']
