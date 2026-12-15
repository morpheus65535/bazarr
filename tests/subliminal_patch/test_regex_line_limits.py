import random
import re
import time

import pytest

from subzero.modification import SubtitleModifications
from subzero.modification.mods import MAX_LINE_LENGTH
from subzero.modification.mods.common import CommonFixes, ReverseRTL
from subzero.modification.mods.hearing_impaired import HearingImpaired
from subliminal_patch import core

# Original patterns, kept as the reference the rewritten ones must agree with.
ORIGINAL_PATTERNS = {
    "CM_non_word_only": re.compile(r'(?u)(^\W*[-_.:<>~"\']+\W*$)'),
    "CM_RTL_reverse": re.compile(r"(?u)(^([\s.!?:,'-]*)(.+?)(\s*)(-?\s*)$)"),
    "HI_music_symbols_only": re.compile(
        r'(?u)(^%(t)s[*#¶♫♪\s]*%(t)s[*#¶♫♪\s]+%(t)s[*#¶♫♪\s]*%(t)s$)' % {"t": r"(?:\s*{\\[iusb][0-1]}\s*)*"}),
}

REPLACEMENTS = {"CM_RTL_reverse": r"\5\4\3\2"}


def _processor(mod_class, name):
    return next(p for p in mod_class.processors + mod_class.last_processors if p.name == name)


def _rewritten(name):
    mod_class = {"CM_non_word_only": CommonFixes, "CM_RTL_reverse": ReverseRTL}.get(name, HearingImpaired)
    return _processor(mod_class, name).pattern


def _random_line(rng):
    alphabet = list('-_.:<>~"\' abx!#*¶♪♫\t{}\\i1b0[]()') + [" ", "\n"]
    if rng.random() < 0.5:
        return "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 14)))
    return "".join(rng.choice(alphabet) * rng.randint(1, 5) for _ in range(rng.randint(1, 6)))


@pytest.mark.parametrize("name", sorted(ORIGINAL_PATTERNS))
def test_rewritten_pattern_agrees_with_original(name):
    original = ORIGINAL_PATTERNS[name]
    rewritten = _rewritten(name)
    replacement = REPLACEMENTS.get(name, "")
    rng = random.Random(4321)
    for _ in range(5000):
        line = _random_line(rng)
        assert rewritten.sub(replacement, line) == original.sub(replacement, line), repr(line)


def test_symbols_only_pattern_removes_music_symbol_lines():
    processor = _processor(HearingImpaired, "HI_music_symbols_only")
    assert processor.process("♪ ♪ ♪") == ""
    assert processor.process("♪ ♪ speaks") == "♪ ♪ speaks"
    assert processor.process("{\\i1}♪ {\\i0}") == ""


def test_overlong_line_is_left_untouched_and_fast():
    long_line = "♪" * (MAX_LINE_LENGTH * 20) + "a"
    mods = SubtitleModifications()
    mods.load(content="1\n00:00:00,000 --> 00:00:01,000\n%s\n\n" % long_line, language=None)
    start = time.perf_counter()
    mods.modify("remove_HI")
    assert time.perf_counter() - start < 2
    assert [event.text for event in mods.f] == [long_line]


def test_overlong_rtl_line_is_left_untouched_and_fast():
    long_line = "a" + " " * (MAX_LINE_LENGTH * 20) + "b" + " " * 50 + "c"
    mods = SubtitleModifications()
    mods.load(content="1\n00:00:00,000 --> 00:00:01,000\n%s\n\n" % long_line, language=None)
    start = time.perf_counter()
    mods.modify("reverse_rtl")
    assert time.perf_counter() - start < 2
    assert [event.text for event in mods.f] == [long_line]


def test_parse_for_hi_regex_bracket_flood_is_fast():
    start = time.perf_counter()
    assert core.parse_for_hi_regex("[" * 200000, "eng") is False
    assert time.perf_counter() - start < 2


def test_parse_for_hi_regex_detects_sound_cues():
    assert core.parse_for_hi_regex("1\n00:00:01,000 --> 00:00:02,000\n[door slams]\n", "eng") is True
    assert core.parse_for_hi_regex("Hello there.\nHow are you?", "eng") is False


def test_parse_for_hi_regex_ignores_overlong_lines_only():
    overlong = "[" + "a" * MAX_LINE_LENGTH + "]"
    assert core.parse_for_hi_regex(overlong, "eng") is False
    assert core.parse_for_hi_regex("Hello.\n[door slams]\n" + overlong, "eng") is True


def test_parse_for_hi_regex_does_not_match_across_lines():
    assert core.parse_for_hi_regex("[first\nsecond]", "eng") is False
