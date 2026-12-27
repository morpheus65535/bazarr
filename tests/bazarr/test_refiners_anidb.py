# -*- coding: utf-8 -*-
import pytest

from subliminal import Episode
from subtitles.refiners import anidb

MAPPINGS = b'''<anime-list>
  <anime anidbid="12" tvdbid="72070" defaulttvdbseason="1">
    <name>Chobits</name>
    <mapping-list>
      <mapping anidbseason="0" tvdbseason="0">;1-3;2-4;</mapping>
      <mapping anidbseason="1" tvdbseason="0">;9-1;18-2;</mapping>
    </mapping-list>
  </anime>
  <anime anidbid="20" tvdbid="500" defaulttvdbseason="1">
    <name>Regular episode listed as a special</name>
    <mapping-list>
      <mapping anidbseason="0" tvdbseason="1">;1-26;</mapping>
      <mapping anidbseason="1" tvdbseason="1">;5-6+7;</mapping>
    </mapping-list>
  </anime>
</anime-list>'''


@pytest.fixture
def get_show_information(monkeypatch):
    monkeypatch.setattr(anidb.AniDBClient, 'get_series_mappings', lambda self: MAPPINGS)
    # The result is cached for a day, so it would leak between tests.
    fetch = anidb.AniDBClient.get_show_information.original
    return lambda *args: fetch(anidb.AniDBClient(), *args)


@pytest.mark.parametrize('episode', [1, 2, 3, 4])
def test_mapping_of_the_specials_does_not_renumber_regular_episodes(get_show_information, episode):
    assert get_show_information(72070, 1, episode) == (12, episode, 0)


def test_mapping_of_the_same_season_is_used(get_show_information):
    assert get_show_information(500, 1, 7) == (20, 5, 0)


def test_anidb_special_has_no_regular_episode_number(get_show_information):
    assert get_show_information(500, 1, 26) == (20, None, 0)


def test_failed_episode_id_request_keeps_the_series_id(monkeypatch):
    def fail(*args):
        raise ConnectionError

    monkeypatch.setattr(anidb.AniDBClient, 'get_show_information', lambda *args: (12, 3, 0))
    monkeypatch.setattr(anidb.AniDBClient, 'get_episode_ids', fail)
    monkeypatch.setattr(anidb.AniDBClient, 'has_api_credentials', True)
    monkeypatch.setattr(anidb.AniDBClient, 'is_throttled', False)
    monkeypatch.setattr(anidb.settings.general, 'enabled_providers', ['jimaku'])
    video = Episode('chobits.mkv', 'Chobits', 1, 3, series_tvdb_id=72070)

    anidb.refine_from_anidb('chobits.mkv', video)

    assert (video.series_anidb_id, video.series_anidb_episode_no) == (12, 3)


def test_failed_download_of_the_mappings_does_not_stop_the_search(monkeypatch):
    def fail(*args):
        raise ConnectionError

    monkeypatch.setattr(anidb.AniDBClient, 'get_show_information', fail)
    monkeypatch.setattr(anidb.settings.general, 'enabled_providers', ['jimaku'])
    video = Episode('chobits.mkv', 'Chobits', 1, 3, series_tvdb_id=72070)

    anidb.refine_from_anidb('chobits.mkv', video)

    assert video.series_anidb_id is None
