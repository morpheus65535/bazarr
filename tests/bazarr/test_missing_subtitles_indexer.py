# -*- coding: utf-8 -*-
"""
Tests for missing subtitles calculation in series, movies and sports indexers.

This module tests the custom alpha2 code resolution fix for languages like
Spanish (Latino) with custom code "ea" that should map to standard Spanish.
"""
import ast
from types import SimpleNamespace

import pytest
from subliminal_patch import core

import app.database as app_database
from app.profile_migration import convert_basic_profile
from bazarr.languages.custom_lang import LatinAmericanSpanish, CustomLanguage
from subtitles.indexer import movies as movies_indexer
from subtitles.indexer import series as series_indexer
from subtitles.indexer import sports as sports_indexer


def test_custom_language_from_value_alpha2():
    """Test that CustomLanguage.from_value correctly finds custom languages by alpha2 code."""
    # Test Spanish (Latino) with alpha2 code 'ea'
    custom = CustomLanguage.from_value('ea', attr='alpha2')
    assert custom is not None
    assert custom.alpha2 == 'ea'
    assert custom.official_alpha3 == 'spa'  # Maps to Spanish

    # Test that from_value returns None for unknown codes
    custom = CustomLanguage.from_value('xx', attr='alpha2')
    assert custom is None


def test_custom_language_subzero_language():
    """Test that CustomLanguage.subzero_language() returns proper Language object."""
    custom = LatinAmericanSpanish()
    lang = custom.subzero_language()

    # Should return a Language object for Spanish
    assert lang.alpha3 == 'spa'
    assert 'es' in str(lang).lower() or 'spa' in str(lang).lower()


def test_language_parsing_with_custom_alpha2():
    """Test the language parsing logic that would be used in list_missing_subtitles."""
    # Test that we can find Spanish (Latino) by custom alpha2 code
    lang_code = 'ea'

    # This is the logic from the fixed code:
    custom = CustomLanguage.from_value(lang_code, "alpha2")
    if custom:
        lang_obj = custom.subzero_language()
        # Should get Spanish Language object
        assert lang_obj.alpha3 == 'spa'
    else:
        # Should not happen for 'ea'
        pytest.fail("Should have found LatinAmericanSpanish custom language")


def test_language_expansion_preserves_flags():
    """Test that forced and hi flags are preserved during language expansion."""
    # Test with Spanish (Latino) with forced flag
    lang_code = 'ea'
    forced = True
    hi = False

    custom = CustomLanguage.from_value(lang_code, "alpha2")
    assert custom is not None

    lang_obj = custom.subzero_language()
    # Assign flags (as done in the code)
    lang_obj.forced = forced
    lang_obj.hi = hi

    # Verify flags are preserved
    assert lang_obj.forced is True
    assert lang_obj.hi is False


def test_invalid_language_code_fallback():
    """Test that invalid language codes don't crash the system."""
    # Test with a code that's not recognized as custom
    lang_code = 'zz'

    custom = CustomLanguage.from_value(lang_code, "alpha2")
    # Should not find a custom language
    assert custom is None


def test_language_comparison_with_custom_alpha2():
    """Test that custom language expansion properly resolves to standard language alpha2."""
    # Simulate the actual comparison logic from list_missing_subtitles
    # When we have 'ea' (Spanish Latino), it should expand to 'es' (Spanish)

    lang_code = 'ea'
    custom = CustomLanguage.from_value(lang_code, "alpha2")
    assert custom is not None

    lang_obj = custom.subzero_language()
    assert lang_obj.alpha2 == 'es'  # Should resolve to standard Spanish


def test_custom_language_alpha2_resolution_in_conversion():
    """Test that custom alpha2 codes are converted back to proper alpha2 for comparison."""
    # This simulates the fix: when expanding actual subtitles with custom alpha2 codes
    # the code should resolve them to their standard alpha2 equivalents

    expanded_actual_subtitles_list = []

    # Simulate having a custom language 'ea' in the expanded set
    custom = CustomLanguage.from_value('ea', "alpha2")
    if custom:
        lang_obj = custom.subzero_language()
        lang_obj.forced = False
        lang_obj.hi = False

        # This is the fixed logic - use custom.alpha2 if custom else lang_obj.alpha2
        expanded_actual_subtitles_list.append({
            'language': custom.alpha2 if custom else lang_obj.alpha2,
            'forced': 'False',
            'hi': 'False'
        })

    # Verify the result
    assert len(expanded_actual_subtitles_list) == 1
    assert expanded_actual_subtitles_list[0]['language'] == 'ea'  # Still 'ea' as stored


def test_ietf_fallback_for_standard_languages():
    """Test that standard IETF language codes still work correctly."""
    # Test that 'es' (standard Spanish) still works
    lang_code = 'es'

    custom = CustomLanguage.from_value(lang_code, "alpha2")
    # Should not find a custom language for standard codes
    assert custom is None

    # Should parse with IETF
    lang_obj = core.Language.fromietf(lang_code)
    assert lang_obj.alpha2 == 'es'
    assert lang_obj.alpha3 == 'spa'


# Indexer tests below run the real list_missing_subtitles functions. Only database access is faked.

INDEXERS = [
    pytest.param(series_indexer, id='series'),
    pytest.param(movies_indexer, id='movies'),
    pytest.param(sports_indexer, id='sports'),
]

ANY_CUTOFF = 65535

# Profile item types the UI can produce: the subtitle type selector maps to exactly these (forced, hi) pairs.
SUBTITLE_TYPES = {
    'normal': ('False', 'False'),
    'hi': ('False', 'True'),
    'non_hi': ('False', 'Excluded'),
    'forced': ('True', 'False'),
}

ACTUAL = {
    'none': [],
    'normal': [{'path': '/media/en.srt', 'code2': 'en', 'forced': False, 'hi': False}],
    'hi': [{'path': '/media/en.hi.srt', 'code2': 'en', 'forced': False, 'hi': True}],
    'forced': [{'path': '/media/en.forced.srt', 'code2': 'en', 'forced': True, 'hi': False}],
    'forced_hi': [{'path': '/media/en.forced.hi.srt', 'code2': 'en', 'forced': True, 'hi': True}],
}


def _profile_item(item_id, subtitle_type, language='en'):
    forced, hi = SUBTITLE_TYPES[subtitle_type]
    return {'id': item_id, 'language': language, 'forced': forced, 'hi': hi,
            'audio_exclude': 'False', 'audio_only_include': 'False'}


def _profile(items, cutoff=None):
    # Build the profile the way the startup conversion stores it, so the indexers see enhanced groups.
    groups_object, new_cutoff = convert_basic_profile(items, cutoff)
    groups = groups_object['groups']
    return {'profileId': 1, 'name': 'test', 'cutoff': new_cutoff, 'profileType': 'enhanced',
            'items': [item for group in groups for item in group['items']], 'groups': groups,
            'mustContain': [], 'mustNotContain': [], 'originalFormat': False, 'tag': None}


JOB_ID = 1


class _FakeResult:
    """Mimics the SQLAlchemy result object returned by database.execute() for the indexer query."""

    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)


class _FakeDatabase:
    """Returns the single media row to the indexer and records the missing_subtitles value it writes."""

    def __init__(self, row):
        self.row = row
        self.missing = None
        self.executed = False

    def execute(self, statement):
        self.executed = True
        return _FakeResult([self.row])

    def store_missing_subtitles(self, table, id_column_name, media_type, media_id, missing_subtitles):
        self.missing = ast.literal_eval(missing_subtitles)


class _FakeJobsQueue:
    """Records the job manager calls made by the indexer."""

    def __init__(self):
        self.added = []
        self.progress = []
        self.names = []

    def add_job_from_function(self, job_name, is_progress, **kwargs):
        self.added.append((job_name, is_progress, kwargs))
        return JOB_ID

    def update_job_progress(self, job_id, progress_value=None, progress_max=None, progress_message=""):
        self.progress.append((job_id, progress_value, progress_max, progress_message))

    def update_job_name(self, job_id, new_job_name):
        self.names.append((job_id, new_job_name))


def _setup(monkeypatch, indexer, profile, subtitles, audio_language='[]', use_embedded_subs=True,
             language_equals=()):
    """Patch the indexer's dependencies and return the indexer entry point, fake database and fake job queue."""
    if indexer is series_indexer:
        row = SimpleNamespace(sonarrSeriesId=1, sonarrEpisodeId=1, profileId=1, audio_language=audio_language,
                              title='Show', season=1, episode=1, episodeTitle='Pilot')
        run = indexer.list_missing_subtitles
    elif indexer is sports_indexer:
        row = SimpleNamespace(sportarrLeagueId=1, title='League', sportsEventId=1, eventTitle='Event',
                              profileId=1, audio_language=audio_language)
        run = indexer.list_missing_subtitles_sports
    else:
        row = SimpleNamespace(radarrId=1, profileId=1, audio_language=audio_language, title='Movie')
        run = indexer.list_missing_subtitles_movies

    fake_database = _FakeDatabase(row)
    fake_jobs_queue = _FakeJobsQueue()
    monkeypatch.setattr(app_database, 'update_profile_id_list', lambda: [profile])
    monkeypatch.setattr(indexer, 'database', fake_database)
    monkeypatch.setattr(indexer, 'jobs_queue', fake_jobs_queue)
    monkeypatch.setattr(indexer, 'store_missing_subtitles', fake_database.store_missing_subtitles)
    subtitles_getter = 'get_sports_subtitles' if indexer is sports_indexer else 'get_subtitles'
    monkeypatch.setattr(indexer, subtitles_getter, lambda *args, **kwargs: [dict(x) for x in subtitles])
    monkeypatch.setattr(indexer, 'get_audio_profile_languages',
                        lambda audio: [{'name': 'English', 'code2': 'en', 'code3': 'eng'}]
                        if audio == "['en']"
                        else [{'name': 'Polish', 'code2': 'pl', 'code3': 'pol'}] if audio == "['pl']" else [])
    monkeypatch.setattr(indexer, 'settings',
                        SimpleNamespace(general=SimpleNamespace(use_embedded_subs=use_embedded_subs)))
    monkeypatch.setattr(indexer, 'get_language_equals', lambda: list(language_equals))
    monkeypatch.setattr(indexer, 'event_stream', lambda **kwargs: None)
    return run, fake_database, fake_jobs_queue


def _missing(monkeypatch, indexer, profile, subtitles, audio_language='[]', use_embedded_subs=True):
    """Run the indexer for one media item as a job and return the sorted missing list it stored."""
    run, fake_database, _ = _setup(monkeypatch, indexer, profile, subtitles, audio_language, use_embedded_subs)
    run(job_id=JOB_ID)
    return sorted(fake_database.missing)


# One profile item, no cutoff. Expected values are the missing list the profile should produce.
SINGLE_ITEM_CASES = [
    ('normal', 'none', ['en']),
    ('normal', 'normal', []),
    ('normal', 'hi', []),
    ('normal', 'forced', ['en']),
    ('normal', 'forced_hi', ['en']),
    ('hi', 'none', ['en:hi']),
    ('hi', 'normal', ['en:hi']),
    ('hi', 'hi', []),
    ('hi', 'forced', ['en:hi']),
    ('hi', 'forced_hi', ['en:hi']),
    ('non_hi', 'none', ['en']),
    ('non_hi', 'normal', []),
    ('non_hi', 'hi', ['en']),
    ('non_hi', 'forced', ['en']),
    ('non_hi', 'forced_hi', ['en']),
    ('forced', 'none', ['en:forced']),
    ('forced', 'normal', ['en:forced']),
    ('forced', 'hi', ['en:forced']),
    ('forced', 'forced', []),
    ('forced', 'forced_hi', ['en:forced']),
]
SINGLE_ITEM_IDS = [f'{item_type}-{actual}' for item_type, actual, _ in SINGLE_ITEM_CASES]


@pytest.mark.parametrize('indexer', INDEXERS)
@pytest.mark.parametrize('item_type, actual, expected', SINGLE_ITEM_CASES, ids=SINGLE_ITEM_IDS)
def test_single_item_profile_without_cutoff(monkeypatch, indexer, item_type, actual, expected):
    profile = _profile([_profile_item(1, item_type)])

    assert _missing(monkeypatch, indexer, profile, ACTUAL[actual]) == sorted(expected)


@pytest.mark.parametrize('indexer', INDEXERS)
@pytest.mark.parametrize('cutoff', ['item', 'any'])
@pytest.mark.parametrize('item_type, actual, expected', SINGLE_ITEM_CASES, ids=SINGLE_ITEM_IDS)
def test_single_item_profile_with_cutoff(monkeypatch, indexer, cutoff, item_type, actual, expected):
    # A cutoff on the only profile item is met exactly when that item is satisfied, so the result
    # must equal the no-cutoff result.
    profile = _profile([_profile_item(1, item_type)], cutoff=1 if cutoff == 'item' else ANY_CUTOFF)

    assert _missing(monkeypatch, indexer, profile, ACTUAL[actual]) == sorted(expected)


MIXED_PROFILE = [
    _profile_item(1, 'normal'),
    _profile_item(2, 'hi'),
    _profile_item(3, 'normal', language='pl'),
]


@pytest.mark.parametrize('indexer', INDEXERS)
@pytest.mark.parametrize('cutoff, expected', [
    (None, ['en:hi', 'pl']),
    (1, []),
    (2, ['en:hi', 'pl']),
    (3, ['en:hi', 'pl']),
    (ANY_CUTOFF, []),
], ids=['no-cutoff', 'normal-item-cutoff-met', 'hi-item-cutoff-not-met',
        'other-language-cutoff-not-met', 'any-cutoff-met'])
def test_multi_item_profile_with_cutoff(monkeypatch, indexer, cutoff, expected):
    profile = _profile(MIXED_PROFILE, cutoff=cutoff)

    assert _missing(monkeypatch, indexer, profile, ACTUAL['normal']) == sorted(expected)


# A normal item and a non-HI item for the same language. While non-HI is requested, an HI subtitle does
# not satisfy the normal item, and the cutoff must agree with the missing list.
NON_HI_PAIR_PROFILE = [_profile_item(1, 'normal'), _profile_item(2, 'non_hi')]
NON_HI_PAIR_CUTOFF_CASES = [
    (None, 'hi', ['en', 'en']),
    (1, 'hi', ['en', 'en']),
    (2, 'hi', ['en', 'en']),
    (ANY_CUTOFF, 'hi', ['en', 'en']),
    (None, 'normal', []),
    (1, 'normal', []),
    (2, 'normal', []),
    (ANY_CUTOFF, 'normal', []),
]


@pytest.mark.parametrize('indexer', INDEXERS)
@pytest.mark.parametrize('cutoff, actual, expected', NON_HI_PAIR_CUTOFF_CASES,
                         ids=[f'{cutoff}-{actual}' for cutoff, actual, _ in NON_HI_PAIR_CUTOFF_CASES])
def test_normal_and_non_hi_pair_with_cutoff(monkeypatch, indexer, cutoff, actual, expected):
    profile = _profile(NON_HI_PAIR_PROFILE, cutoff=cutoff)

    assert _missing(monkeypatch, indexer, profile, ACTUAL[actual]) == sorted(expected)


# Two profile items for the same language. Each unordered pair is tested in both profile orders:
# the result must not depend on which item comes first.
PAIR_CASES = {
    ('normal', 'hi'): {'none': ['en', 'en:hi'], 'normal': ['en:hi'], 'hi': [], 'forced': ['en', 'en:hi'],
                       'forced_hi': ['en', 'en:hi']},
    ('non_hi', 'hi'): {'none': ['en', 'en:hi'], 'normal': ['en:hi'], 'hi': ['en'], 'forced': ['en', 'en:hi'],
                       'forced_hi': ['en', 'en:hi']},
    ('normal', 'non_hi'): {'none': ['en', 'en'], 'normal': [], 'hi': ['en', 'en'], 'forced': ['en', 'en'],
                           'forced_hi': ['en', 'en']},
    ('normal', 'forced'): {'none': ['en', 'en:forced'], 'normal': ['en:forced'], 'hi': ['en:forced'],
                           'forced': ['en'], 'forced_hi': ['en', 'en:forced']},
    ('non_hi', 'forced'): {'none': ['en', 'en:forced'], 'normal': ['en:forced'], 'hi': ['en', 'en:forced'],
                           'forced': ['en'], 'forced_hi': ['en', 'en:forced']},
    ('hi', 'forced'): {'none': ['en:hi', 'en:forced'], 'normal': ['en:hi', 'en:forced'], 'hi': ['en:forced'],
                       'forced': ['en:hi'], 'forced_hi': ['en:hi', 'en:forced']},
}
PAIR_PARAMS = [
    pytest.param(order, actual, expected, id=f'{order[0]}-{order[1]}-{actual}')
    for (first, second), outcomes in PAIR_CASES.items()
    for order in [(first, second), (second, first)]
    for actual, expected in outcomes.items()
]


@pytest.mark.parametrize('indexer', INDEXERS)
@pytest.mark.parametrize('order, actual, expected', PAIR_PARAMS)
def test_same_language_pair_is_independent_of_profile_order(monkeypatch, indexer, order, actual, expected):
    profile = _profile([_profile_item(1, order[0]), _profile_item(2, order[1])])

    assert _missing(monkeypatch, indexer, profile, ACTUAL[actual]) == sorted(expected)


@pytest.mark.parametrize('indexer', INDEXERS)
def test_issue_3647_reproduction(monkeypatch, indexer):
    # Profile from the issue. The English normal subtitle exists, so only en:hi and pl should be missing.
    # The issue text expects ['pl'], but the English HI item is also unmet by a normal subtitle, as in
    # the single-item ('hi', 'normal') case.
    profile = _profile([
        _profile_item(1, 'non_hi'),
        _profile_item(2, 'hi'),
        _profile_item(3, 'non_hi', language='pl'),
    ])

    assert _missing(monkeypatch, indexer, profile, ACTUAL['normal']) == sorted(['en:hi', 'pl'])


# Audio-track options on basic profile items. The audio track is English ("['en']") or Polish ("['pl']").

def _audio_item(item_id, language='en', audio_exclude='False', audio_only_include='False'):
    return {'id': item_id, 'language': language, 'forced': 'False', 'hi': 'False',
            'audio_exclude': audio_exclude, 'audio_only_include': audio_only_include}


AUDIO_CASES = [
    # (item, audio track, expected missing)
    pytest.param(_audio_item(1, audio_exclude='True'), "['en']", [], id='exclude-when-audio-matches'),
    pytest.param(_audio_item(1, audio_exclude='True'), "['pl']", ['en'], id='exclude-when-audio-differs'),
    pytest.param(_audio_item(1, audio_only_include='True'), "['en']", ['en'], id='only-include-when-audio-matches'),
    pytest.param(_audio_item(1, audio_only_include='True'), "['pl']", [], id='only-include-when-audio-differs'),
]


@pytest.mark.parametrize('indexer', INDEXERS)
@pytest.mark.parametrize('item, audio_language, expected', AUDIO_CASES)
def test_audio_option_on_profile_item(monkeypatch, indexer, item, audio_language, expected):
    profile = _profile([item])

    assert _missing(monkeypatch, indexer, profile, [], audio_language=audio_language) == sorted(expected)


@pytest.mark.parametrize('indexer', INDEXERS)
@pytest.mark.parametrize('audio_language, expected', [("['en']", []), ("['pl']", ['en'])],
                         ids=['audio-matches', 'audio-differs'])
def test_audio_exclude_item_meets_cutoff_only_when_audio_matches(monkeypatch, indexer, audio_language, expected):
    profile = _profile([_audio_item(1, audio_exclude='True')], cutoff=1)

    assert _missing(monkeypatch, indexer, profile, [], audio_language=audio_language) == sorted(expected)


@pytest.mark.parametrize('indexer', INDEXERS)
def test_embedded_subtitles_without_path_are_ignored_when_embedded_disabled(monkeypatch, indexer):
    profile = _profile([_profile_item(1, 'normal')])
    no_path = [{'path': None, 'code2': 'en', 'forced': False, 'hi': False}]

    assert _missing(monkeypatch, indexer, profile, no_path, use_embedded_subs=False) == ['en']
    assert _missing(monkeypatch, indexer, profile, no_path, use_embedded_subs=True) == []


JOB_NAMES = {
    'series': 'Computing missing episodes subtitles',
    'movies': 'Computing missing movies subtitles',
    'sports': 'Computing missing sports events subtitles',
}

COMPUTED_NAMES = {
    'series': 'Computed missing episodes subtitles',
    'movies': 'Computed missing movies subtitles',
    'sports': 'Computed missing sports events subtitles',
}


def _indexer_key(indexer) -> str:
    """Return the JOB_NAMES key for the indexer module under test."""
    if indexer is series_indexer:
        return 'series'
    if indexer is sports_indexer:
        return 'sports'
    return 'movies'


@pytest.mark.parametrize('indexer', INDEXERS)
def test_calling_without_arguments_adds_a_progress_job(monkeypatch, indexer):
    """Calling the indexer without a media id or job id must enqueue a progress job and not index inline."""
    run, fake_database, fake_jobs_queue = _setup(monkeypatch, indexer, _profile([_profile_item(1, 'normal')]),
                                                 ACTUAL['none'])
    run()

    assert fake_jobs_queue.added == [(JOB_NAMES[_indexer_key(indexer)], True, {})]
    assert fake_database.executed is False
    assert fake_database.missing is None


@pytest.mark.parametrize('indexer', INDEXERS)
def test_job_reports_progress_for_each_media_item(monkeypatch, indexer):
    """A job run must report the item total and then the processed position with a message."""
    run, _, fake_jobs_queue = _setup(monkeypatch, indexer, _profile([_profile_item(1, 'normal')]), ACTUAL['none'])
    run(job_id=JOB_ID)

    assert fake_jobs_queue.progress[0] == (JOB_ID, None, 1, 'Indexing')
    assert fake_jobs_queue.progress[1][:3] == (JOB_ID, 1, None)
    assert fake_jobs_queue.names == [(JOB_ID, COMPUTED_NAMES[_indexer_key(indexer)])]


@pytest.mark.parametrize('indexer', INDEXERS)
def test_calling_without_job_id_does_not_touch_the_job_queue(monkeypatch, indexer):
    """A direct call with a media id runs inline and must not report progress to the job queue."""
    run, fake_database, fake_jobs_queue = _setup(monkeypatch, indexer, _profile([_profile_item(1, 'normal')]),
                                                 ACTUAL['none'])
    if indexer is series_indexer:
        run(epno=1)
    else:
        run(no=1)

    assert fake_database.missing == ['en']
    assert fake_jobs_queue.added == []
    assert fake_jobs_queue.progress == []
    assert fake_jobs_queue.names == []
