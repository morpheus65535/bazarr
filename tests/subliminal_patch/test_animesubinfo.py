# -*- coding: utf-8 -*-
import pytest

from subliminal.exceptions import ServiceUnavailable
from subliminal_patch.core import Episode, Movie
from subliminal_patch.exceptions import TooManyRequests
from subliminal_patch.providers.animesubinfo import AnimesubinfoProvider
from subzero.language import Language

API_URL = 'https://animesub.info/api/v1'
POLISH = {Language('pol')}


def _entry(entry_id, episode, files):
    return {
        'id': entry_id,
        'anime_id': 5647,
        'mal_id': 52991,
        'title': "Frieren: Beyond Journey's End",
        'episode': episode,
        'is_special': episode is None,
        'author': 'Fusoku Subs',
        'is_ai': False,
        'created_at': '2023-10-01T07:18:19Z',
        'updated_at': '2023-10-01T07:18:19Z',
        'url': f'https://animesub.info/anime/frieren/napisy/{entry_id}',
        'download_url': f'{API_URL}/subtitles/{entry_id}/download',
        'fonts_url': None,
        'files': [
            {
                'id': file_id,
                'filename': filename,
                'release': release,
                'format': 'ass',
                'size': 32872,
                'download_url': f'{API_URL}/files/{file_id}/download',
            }
            for file_id, filename, release in files
        ],
    }


def _page(entries, next_cursor=None):
    return {'data': entries, 'next_cursor': next_cursor, 'truncated': False}


@pytest.fixture
def episode():
    video = Episode(
        '[SubsPlease] Sousou no Frieren - 02 (1080p).mkv',
        'Frieren',
        1,
        2,
        release_group='SubsPlease',
    )
    video.mal_id = 52991
    video.series_anidb_episode_no = 2
    return video


@pytest.fixture
def provider():
    # The listing is cached for an hour, so it would leak between tests.
    fetch = AnimesubinfoProvider._get_listing.original
    with AnimesubinfoProvider() as provider:
        provider._get_listing = lambda *args: fetch(provider, *args)
        yield provider


def test_list_subtitles_returns_every_file_of_the_episode(provider, episode, requests_mock):
    requests_mock.get(f'{API_URL}/subtitles', json=_page([
        _entry(1, 1, [(10, 'Frieren 01.ass', None)]),
        _entry(2, 2, [(20, 'Frieren 02.ass', 'SubsPlease, Erai-raws'), (21, 'Frieren 02 BD.ass', None)]),
        _entry(3, None, [(30, 'Frieren OVA.ass', None)]),
    ]))

    subtitles = provider.list_subtitles(episode, POLISH)

    assert [subtitle.id for subtitle in subtitles] == ['20', '21']
    assert subtitles[0].page_link == 'https://animesub.info/anime/frieren/napisy/2'
    assert subtitles[0].uploader == 'Fusoku Subs'
    assert subtitles[0].release_info == 'Frieren 02.ass (SubsPlease, Erai-raws)'
    assert subtitles[1].release_info == 'Frieren 02 BD.ass'
    assert all(subtitle.language == Language('pol') for subtitle in subtitles)
    assert requests_mock.last_request.qs['mal_id'] == ['52991']


def test_list_subtitles_uses_the_episode_number_within_the_anime(provider, episode, requests_mock):
    requests_mock.get(f'{API_URL}/subtitles', json=_page([
        _entry(1, 2, [(10, 'Frieren 02.ass', None)]),
        _entry(2, 14, [(20, 'Frieren 14.ass', None)]),
    ]))
    episode.episode = 14
    episode.series_anidb_episode_no = 2

    assert [subtitle.id for subtitle in provider.list_subtitles(episode, POLISH)] == ['10']


def test_list_subtitles_asks_for_the_episode_when_the_listing_is_incomplete(provider, episode, requests_mock):
    requests_mock.get(f'{API_URL}/subtitles', [
        {'json': _page([_entry(9, 900, [(90, '900.ass', None)])], next_cursor='next')},
        {'json': _page([_entry(1, 2, [(10, '2.ass', None)])])},
    ])

    assert [subtitle.id for subtitle in provider.list_subtitles(episode, POLISH)] == ['10']
    assert requests_mock.call_count == 2
    assert requests_mock.last_request.qs['episode'] == ['2']


def test_list_subtitles_sends_no_request_for_a_video_that_is_not_an_anime(provider, requests_mock):
    video = Episode('Breaking.Bad.S01E01.mkv', 'Breaking Bad', 1, 1)

    assert provider.list_subtitles(video, POLISH) == []
    assert not requests_mock.called


def test_list_subtitles_skips_an_episode_without_a_number_within_the_anime(provider, episode, requests_mock):
    episode.series_anidb_episode_no = None

    assert provider.list_subtitles(episode, POLISH) == []
    assert not requests_mock.called


def test_ai_subtitles_are_labelled(provider, episode, requests_mock):
    entry = {**_entry(1, 2, [(10, 'Frieren 02.ass', None)]), 'is_ai': True}
    requests_mock.get(f'{API_URL}/subtitles', json=_page([entry]))

    assert provider.list_subtitles(episode, POLISH)[0].release_info == 'Frieren 02.ass [AI]'


def test_movie(provider, requests_mock):
    requests_mock.get(f'{API_URL}/subtitles', json=_page([_entry(1, None, [(10, 'Kimi no Na wa.ass', None)])]))
    movie = Movie('Your.Name.2016.mkv', 'Your Name.', year=2016)
    movie.mal_id = 32281

    subtitles = provider.list_subtitles(movie, POLISH)

    assert len(subtitles) == 1
    assert {'title', 'year'} <= subtitles[0].get_matches(movie)


@pytest.mark.parametrize('release, matched', [
    ('SubsPlease', True),
    ('Erai-raws, SubsPlease', True),
    ('[SubsPlease]', True),
    ('Erai-raws', False),
    (None, False),
])
def test_get_matches(provider, episode, requests_mock, release, matched):
    requests_mock.get(f'{API_URL}/subtitles', json=_page([_entry(1, 2, [(10, 'Frieren 02.ass', release)])]))

    matches = provider.list_subtitles(episode, POLISH)[0].get_matches(episode)

    assert {'series', 'year', 'season', 'episode'} <= matches
    assert ('release_group' in matches) is matched


@pytest.mark.parametrize('status_code, exception', [(429, TooManyRequests), (503, ServiceUnavailable)])
def test_errors_reach_the_provider_throttling(provider, episode, requests_mock, status_code, exception):
    requests_mock.get(f'{API_URL}/subtitles', status_code=status_code)

    with pytest.raises(exception):
        provider.list_subtitles(episode, POLISH)


def test_download_subtitle(provider, episode, requests_mock):
    requests_mock.get(f'{API_URL}/subtitles', json=_page([_entry(1, 2, [(10, 'Frieren 02.srt', None)])]))
    requests_mock.get(f'{API_URL}/files/10/download', content=b'1\r\n00:00:01,000 --> 00:00:02,000\r\nTest\r\n')
    subtitle = provider.list_subtitles(episode, POLISH)[0]

    provider.download_subtitle(subtitle)

    assert subtitle.content == b'1\n00:00:01,000 --> 00:00:02,000\nTest\n'
    assert subtitle.is_valid()


@pytest.mark.parametrize('status_code', [403, 404])
def test_download_of_a_removed_file_does_not_fail_the_provider(provider, episode, requests_mock, status_code):
    requests_mock.get(f'{API_URL}/subtitles', json=_page([_entry(1, 2, [(10, 'Frieren 02.srt', None)])]))
    requests_mock.get(f'{API_URL}/files/10/download', status_code=status_code)
    subtitle = provider.list_subtitles(episode, POLISH)[0]

    provider.download_subtitle(subtitle)

    assert not subtitle.content


def test_requests_name_bazarr_as_the_client(provider, monkeypatch):
    monkeypatch.setenv('SZ_USER_AGENT', 'Bazarr/1.2.3')
    provider.initialize()

    assert provider.session.headers['User-Agent'] == 'Bazarr/1.2.3'
