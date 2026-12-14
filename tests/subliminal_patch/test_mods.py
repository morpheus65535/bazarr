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
