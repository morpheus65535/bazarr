# coding=utf-8

import os

import pytest
from subzero.language import Language

from subliminal_patch.core import save_subtitles
from subtitles.download import _remove_superseded_subtitle

_HI_TEXT = '1\n00:00:01,262 --> 00:00:03,090\n[sports game on TV]\n\n'
_CLEAN_TEXT = '1\n00:00:01,262 --> 00:00:03,090\nWhere were you last night?\n\n'


class _Subtitle:
    def __init__(self, provider_name='embeddedsubtitles', text=_HI_TEXT, language=None):
        self.id = 's'
        self.provider_name = provider_name
        self.text = text
        self.content = text.encode('utf-8')
        self.format = 'srt'
        self.language = language if language is not None else Language('eng')
        self.mods = None
        self.storage_path = None

    def get_modified_content(self, format='srt', debug=False):
        return self.content


@pytest.fixture(autouse=True)
def _default_hi_extension(monkeypatch):
    # save_subtitles reads the HI suffix from the environment, which settings can change to "sdh" or "cc".
    monkeypatch.setenv('SZ_HI_EXTENSION', 'hi')


def _save(tmp_path, subtitle):
    saved = save_subtitles(str(tmp_path / 'video.mkv'), [subtitle], directory=str(tmp_path))
    return [os.path.basename(s.storage_path) for s in saved]


# ──────────────────────────────────────────────────────────────────────────────
# Embedded tracks are named by the container flag, never by their text
# ──────────────────────────────────────────────────────────────────────────────
def test_unflagged_embedded_track_with_hi_cues_is_not_renamed_to_hi(tmp_path):
    assert _save(tmp_path, _Subtitle()) == ['video.en.srt']


def test_flagged_embedded_track_keeps_the_hi_suffix(tmp_path):
    hi_language = Language.rebuild(Language('eng'), hi=True)
    assert _save(tmp_path, _Subtitle(language=hi_language)) == ['video.en.hi.srt']


def test_other_providers_still_get_content_based_hi_tagging(tmp_path):
    assert _save(tmp_path, _Subtitle(provider_name='opensubtitles')) == ['video.en.hi.srt']


def test_clean_text_is_saved_as_non_hi(tmp_path):
    assert _save(tmp_path, _Subtitle(text=_CLEAN_TEXT)) == ['video.en.srt']


# ──────────────────────────────────────────────────────────────────────────────
# Conditional removal: never delete what was just written
# ──────────────────────────────────────────────────────────────────────────────
def _saved(path):
    subtitle = _Subtitle()
    subtitle.storage_path = path
    return [subtitle]


def test_superseded_file_with_a_different_name_is_removed(tmp_path):
    previous = tmp_path / 'video.en.srt'
    new = tmp_path / 'video.en.hi.srt'
    previous.write_text('old')
    new.write_text('new')
    _remove_superseded_subtitle(str(previous), _saved(str(new)), {'srt'})
    assert not previous.exists()
    assert new.exists()


def test_superseded_file_at_the_same_path_is_kept(tmp_path):
    same = tmp_path / 'video.en.srt'
    same.write_text('new')
    _remove_superseded_subtitle(str(same), _saved(str(same)), {'srt'})
    assert same.read_text() == 'new'


def test_superseded_file_matching_a_secondary_format_is_kept(tmp_path):
    previous = tmp_path / 'video.en.srt'
    previous.write_text('new srt written as a secondary format')
    _remove_superseded_subtitle(str(previous), _saved(str(tmp_path / 'video.en.ass')), {'srt', 'ass'})
    assert previous.exists()


def test_superseded_file_matched_with_different_case_is_kept(tmp_path):
    # Same file on a case-insensitive filesystem (macOS default, Windows): a string comparison would
    # miss it and delete the subtitle that was just written.
    previous = tmp_path / 'video.en.srt'
    previous.write_text('new')
    if not (tmp_path / 'VIDEO.EN.SRT').exists():
        pytest.skip('filesystem is case-sensitive')
    _remove_superseded_subtitle(str(tmp_path / 'VIDEO.EN.SRT'), _saved(str(previous)), {'srt'})
    assert previous.read_text() == 'new'


def test_different_files_differing_only_in_case_are_not_conflated(tmp_path):
    # On a case-sensitive filesystem these are two files, so the superseded one must still go.
    lower = tmp_path / 'video.en.srt'
    upper = tmp_path / 'VIDEO.EN.SRT'
    lower.write_text('old')
    upper.write_text('new')
    if os.path.samefile(str(lower), str(upper)):
        pytest.skip('filesystem is case-insensitive')
    _remove_superseded_subtitle(str(lower), _saved(str(upper)), {'srt'})
    assert not lower.exists()
    assert upper.read_text() == 'new'


def test_missing_previous_file_is_ignored(tmp_path):
    _remove_superseded_subtitle(str(tmp_path / 'gone.srt'), _saved(str(tmp_path / 'new.srt')), {'srt'})


# ──────────────────────────────────────────────────────────────────────────────
# Forced subtitles are never tagged HI and never replaced by a normal subtitle
# ──────────────────────────────────────────────────────────────────────────────
def test_forced_subtitle_with_hi_looking_text_is_not_flagged_hi(tmp_path):
    # The hi flag is what history records as "en:hi"; the upgrade job then searches for a normal subtitle.
    forced_language = Language.rebuild(Language('eng'), forced=True)
    subtitle = _Subtitle(provider_name='opensubtitles', language=forced_language)
    saved = save_subtitles(str(tmp_path / 'video.mkv'), [subtitle], directory=str(tmp_path))
    assert saved[0].language.forced is True
    assert saved[0].language.hi is False
    assert os.path.basename(saved[0].storage_path) == 'video.en.forced.srt'


def test_forced_file_is_not_replaced_by_a_normal_subtitle(tmp_path):
    forced = tmp_path / 'video.en.forced.srt'
    normal = tmp_path / 'video.en.srt'
    forced.write_text('forced')
    normal.write_text('normal')
    _remove_superseded_subtitle(str(forced), _saved(str(normal)), {'srt'})
    assert forced.read_text() == 'forced'
    assert normal.read_text() == 'normal'
