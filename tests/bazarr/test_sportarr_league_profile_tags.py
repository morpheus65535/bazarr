from collections.abc import Callable, Iterator
from contextlib import ExitStack
from unittest import mock

import pytest

from sportarr.sync import parser
from sportarr.sync.parser import get_matching_league_profile, leagueParser

TAGS_DICT = [
    {'id': 1, 'label': 'french'},
    {'id': 2, 'label': 'english'},
    {'id': 3, 'label': 'archive'},
]
LANGUAGE_PROFILES = [(7, 'French', 'french'), (8, 'English', 'english')]
DEFAULT_PROFILE = 9


def _league(tag_ids: list[int]) -> dict:
    return {'id': 5, 'name': 'League', 'path': '/sports/league', 'monitored': True, 'tags': tag_ids}


@pytest.fixture
def league_tags() -> Iterator[Callable[[bool, list[str] | None], None]]:
    with ExitStack() as stack:
        stack.enter_context(mock.patch.object(parser, 'get_matching_workflow', return_value=None))

        def configure(enabled: bool, remove_tags: list[str] | None = None) -> None:
            stack.enter_context(mock.patch.object(parser.settings.general, 'league_tag_enabled', enabled))
            stack.enter_context(
                mock.patch.object(parser.settings.general, 'remove_profile_tags', remove_tags or []))

        yield configure


def test_insert_uses_matching_tag_profile_over_default(league_tags):
    league_tags(enabled=True)

    parsed = leagueParser(_league([1]), 'insert', TAGS_DICT, LANGUAGE_PROFILES, DEFAULT_PROFILE)

    assert parsed['profileId'] == 7


def test_insert_falls_back_to_default_when_no_tag_matches(league_tags):
    league_tags(enabled=True)

    parsed = leagueParser(_league([3]), 'insert', TAGS_DICT, LANGUAGE_PROFILES, DEFAULT_PROFILE)

    assert parsed['profileId'] == DEFAULT_PROFILE


def test_insert_ignores_tags_when_sports_toggle_is_off(league_tags):
    league_tags(enabled=False)

    parsed = leagueParser(_league([1]), 'insert', TAGS_DICT, LANGUAGE_PROFILES, DEFAULT_PROFILE)

    assert parsed['profileId'] == DEFAULT_PROFILE


def test_update_applies_matching_tag_profile(league_tags):
    league_tags(enabled=True)

    parsed = leagueParser(_league([2]), 'update', TAGS_DICT, LANGUAGE_PROFILES, DEFAULT_PROFILE)

    assert parsed['profileId'] == 8


def test_update_keeps_existing_profile_when_no_tag_matches(league_tags):
    league_tags(enabled=True)

    parsed = leagueParser(_league([3]), 'update', TAGS_DICT, LANGUAGE_PROFILES, DEFAULT_PROFILE)

    assert 'profileId' not in parsed


def test_update_clears_profile_when_remove_profile_tag_is_present(league_tags):
    league_tags(enabled=True, remove_tags=['archive'])

    parsed = leagueParser(_league([1, 3]), 'update', TAGS_DICT, LANGUAGE_PROFILES, DEFAULT_PROFILE)

    assert parsed['profileId'] is None


def test_remove_profile_tags_win_over_matching_profile_tag(league_tags):
    league_tags(enabled=True, remove_tags=['french'])

    parsed = leagueParser(_league([1]), 'insert', TAGS_DICT, LANGUAGE_PROFILES, DEFAULT_PROFILE)

    assert parsed['profileId'] is None


def test_remove_profile_tags_ignored_when_sports_toggle_is_off(league_tags):
    league_tags(enabled=False, remove_tags=['archive'])

    parsed = leagueParser(_league([3]), 'update', TAGS_DICT, LANGUAGE_PROFILES, DEFAULT_PROFILE)

    assert 'profileId' not in parsed


def test_matching_helper_returns_first_profile_for_tag():
    assert get_matching_league_profile(['english'], LANGUAGE_PROFILES) == 8


def test_matching_helper_returns_none_without_tags():
    assert get_matching_league_profile([], LANGUAGE_PROFILES) is None


def test_matching_helper_returns_zero_profile_id():
    assert get_matching_league_profile(['french'], [(0, 'Zero', 'french')]) == 0
