import pytest
import os
from subliminal_patch import Subtitle


@pytest.fixture
def test_file(data):
    return os.path.join(data, "subs_for_mods.srt")


def test_apply_mods_remove_hi(languages, test_file):
    sub = Subtitle(languages["en"], mods=["remove_HI", "OCR_fixes"])
    with open(test_file, "rb") as f:
        sub.content = f.read()

    assert sub.get_modified_content(debug=True)


@pytest.mark.parametrize(
    "text",
    ["<i>Tekstiä.</i>", "1>0", "a > b"],
)
def test_fin_ocr_whole_words_keeps_greater_than(text):
    from subzero.modification.dictionaries.data import data

    fin_words = data["fin"]["WholeWords"]
    result = fin_words["pattern"].sub(lambda m: fin_words["data"][m.group(0)], text)
    assert result == text


def _fix_uppercase(text, language, mods=("common", "fix_uppercase")):
    from subzero.modification import SubtitleModifications

    # the mod only runs on a subtitle with more than 100 uppercase letters
    filler = "THEY WILL NEVER FIND THE MONEY WE LEFT BEHIND " * 3
    content = (f"1\n00:00:01,000 --> 00:00:02,000\n{text}\n\n"
               f"2\n00:00:03,000 --> 00:00:04,000\n{filler}\n")
    submods = SubtitleModifications()
    submods.load(content=content, language=language)
    submods.modify(*mods)
    return submods.f[0].text


@pytest.mark.parametrize(
    "text,expected",
    [
        ("BUT, LUCKILY, I HAD A PLAN.", "But, luckily, I had a plan."),
        ("I THINK I'M LATE.", "I think I'm late."),
        ('"I KNOW," HE SAID.', '"I know," he said.'),
        ("HE SAID: 'I KNOW'", "He said: 'I know'"),
        ("IN HAWAI'I", "In hawai'i"),
        ("<i>WHERE AM I?</i>", "<i>Where am I?</i>"),
        ("(DOOR OPENS)", "(Door opens)"),
        ("3 DAYS LATER", "3 days later"),
    ],
)
def test_fix_uppercase_english(languages, text, expected):
    assert _fix_uppercase(text, languages["en"]) == expected


@pytest.mark.parametrize(
    "text,expected",
    [
        ("¿QUÉ HACES?", "¿Qué haces?"),
        ("¡HOLA, AMIGO!", "¡Hola, amigo!"),
        ('NO. "TAL VEZ".', 'No. "Tal vez".'),
    ],
)
def test_fix_uppercase_after_opening_punctuation(text, expected):
    from subzero.language import Language

    assert _fix_uppercase(text, Language("spa")) == expected


def test_fix_uppercase_keeps_lowercase_i_in_other_languages():
    from subzero.language import Language

    # "i" means "and" in Polish
    assert _fix_uppercase("TY I JA", Language("pol")) == "Ty i ja"
