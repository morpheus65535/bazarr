# coding=utf-8
"""
A subtitle whose text has sound cues is saved as hearing-impaired even when the provider did not flag it.

When hearing-impaired subtitles are excluded, such a subtitle must not be accepted by the download loop, otherwise it
is saved as ``.hi`` and the excluded requirement stays unmet (issue #3861).
"""

import pytest
from subzero.language import Language
from subliminal_patch.core import Episode, SZProviderPool, is_hi_by_content
from subliminal_patch.subtitle import Subtitle

EN = {Language.fromietf("en")}
CUED_TEXT = "1\n00:00:01,000 --> 00:00:02,000\n[door creaks]\nWho is there?\n"
CLEAN_TEXT = "1\n00:00:01,000 --> 00:00:02,000\nWho is there?\n"


class FakeSub(Subtitle):
    """Subtitle with a fixed text, so the content check runs without any network access."""

    provider_name = "fake"

    def __init__(self, sid, text, extra_matches=frozenset(), hi=False, forced=False, fmt="srt",
                 provider_name="fake"):
        super().__init__(Language.fromietf("en"), hearing_impaired=hi, page_link=sid)
        if hi or forced:
            self.language = Language.rebuild(self.language, hi=hi, forced=forced)
        self.sid = sid
        self._text = text
        # The patched Subtitle reports "srt" unless the original format is requested, as in production.
        self.use_original_format = fmt != "srt"
        self.format = fmt
        self.provider_name = provider_name
        self.hearing_impaired_verifiable = True
        self.hash_verifiable = False
        self.release_info = sid
        self._extra_matches = set(extra_matches)

    @property
    def id(self):
        return self.sid

    @property
    def text(self):
        return self._text

    def get_matches(self, video, hearing_impaired=False):
        return {"series", "season", "episode", "year", "source", "release_group"} | self._extra_matches


def _video():
    return Episode("Show.S01E01.mkv", "Show", 1, 1)


def _downloaded(subtitles, mode):
    """Run the download loop with the provider download stubbed out and return the accepted subtitle ids."""
    pool = SZProviderPool(providers={})
    pool.download_subtitle = lambda subtitle: True
    result = pool.download_best_subtitles(subtitles, _video(), EN, min_score=0, hearing_impaired=mode)
    return [s.sid for s in (result.get(_video(), []) if isinstance(result, dict) else result)]


def test_cued_text_is_rejected_when_hi_is_excluded():
    # The cued subtitle ranks first (extra match), but its text would be saved as HI.
    cued = FakeSub("cued", CUED_TEXT, extra_matches={"source"})
    clean = FakeSub("clean", CLEAN_TEXT)
    assert _downloaded([cued, clean], "force non-HI") == ["clean"]


def test_cued_text_is_still_accepted_when_hi_is_not_excluded():
    cued = FakeSub("cued", CUED_TEXT, extra_matches={"source"})
    clean = FakeSub("clean", CLEAN_TEXT)
    assert _downloaded([cued, clean], "don't prefer") == ["cued"]


def test_no_subtitle_is_accepted_when_every_candidate_has_cues():
    cued = FakeSub("cued", CUED_TEXT)
    assert _downloaded([cued], "force non-HI") == []


def test_clean_text_is_accepted_when_hi_is_excluded():
    assert _downloaded([FakeSub("clean", CLEAN_TEXT)], "force non-HI") == ["clean"]


@pytest.mark.parametrize("kwargs", [
    pytest.param({"hi": True}, id="already-hi"),
    pytest.param({"forced": True}, id="forced"),
    pytest.param({"fmt": "ass"}, id="not-srt"),
    pytest.param({"provider_name": "embeddedsubtitles"}, id="embedded"),
])
def test_content_check_ignores_subtitles_save_would_not_tag(kwargs):
    assert is_hi_by_content(FakeSub("cued", CUED_TEXT, **kwargs)) is False


def test_content_check_flags_cued_plain_srt():
    assert is_hi_by_content(FakeSub("cued", CUED_TEXT)) is True


def test_content_check_ignores_clean_text():
    assert is_hi_by_content(FakeSub("clean", CLEAN_TEXT)) is False
