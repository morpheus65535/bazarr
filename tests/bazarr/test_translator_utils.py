import pytest

from subtitles.tools.translate.core.translator_utils import validate_translation_params


def test_validate_translation_params_accepts_distinct_languages(tmp_path):
    source = tmp_path / "Movie.en.srt"
    source.write_text("1\n", encoding="utf-8")

    assert validate_translation_params("/media/Movie.mkv", str(source), "en", "fr") is True


@pytest.mark.parametrize("from_lang,to_lang", [("en", "en"), ("EN", "en"), (" en ", "en")])
def test_validate_translation_params_rejects_same_language(tmp_path, from_lang, to_lang):
    source = tmp_path / "Movie.en.srt"
    source.write_text("1\n", encoding="utf-8")

    with pytest.raises(ValueError, match="must differ"):
        validate_translation_params("/media/Movie.mkv", str(source), from_lang, to_lang)


@pytest.fixture
def fake_alpha3_from_alpha2(monkeypatch):
    """Map the alpha2 codes used in these tests to the alpha3 codes stored in the language table."""
    from subtitles.tools.translate.core import translator_utils

    codes = {"ea": "spl", "fr": "fra"}
    monkeypatch.setattr(translator_utils, "alpha3_from_alpha2", lambda lang: codes.get(lang))


def test_convert_language_codes_maps_latin_american_spanish_to_m49_tag(fake_alpha3_from_alpha2):
    from subliminal_patch.core import get_subtitle_path
    from subtitles.tools.translate.core.translator_utils import convert_language_codes

    lang_obj, orig_to_lang = convert_language_codes("ea")

    assert orig_to_lang == "ea"
    assert str(lang_obj.alpha3) == "spa"
    assert str(lang_obj.country) == "MX"
    assert get_subtitle_path("/media/Movie.mkv", language=lang_obj, m49_language_tag=True) == \
        "/media/Movie.es-419.srt"


def test_convert_language_codes_keeps_latin_american_spanish_forced_flag(fake_alpha3_from_alpha2):
    from subtitles.tools.translate.core.translator_utils import convert_language_codes

    lang_obj, _ = convert_language_codes("ea", forced=True)

    assert lang_obj.forced is True
    assert str(lang_obj.country) == "MX"


def test_convert_language_codes_standard_language_unchanged(fake_alpha3_from_alpha2):
    from subtitles.tools.translate.core.translator_utils import convert_language_codes

    lang_obj, _ = convert_language_codes("fr")

    assert str(lang_obj.alpha3) == "fra"
    assert lang_obj.country is None


@pytest.mark.parametrize("cue", [
    r"{\an8}SEATTLE, 1998",
    "{\\an8}<i>Radio</i>\n<i>storm</i>",
    r"<i>{\an8}Radio</i>",
    "<b><u>bold</u></b> <s>gone</s>",
    "{laughs} Hello",
    "{Music}",
    "{<i>Music</i>}",
    "plain { brace",
])
def test_save_translated_subtitles_writes_srt_tags_like_the_source(tmp_path, cue):
    import pysubs2
    from subtitles.tools.translate.core.translator_utils import save_translated_subtitles

    content = f"1\n00:00:01,000 --> 00:00:02,000\n{cue}\n\n"
    subs = pysubs2.SSAFile.from_string(content)
    dest = tmp_path / "out.srt"

    save_translated_subtitles(subs, [line.text for line in subs], str(dest))

    assert dest.read_text(encoding="utf-8") == content


def test_save_translated_subtitles_does_not_write_ass_tags_to_srt(tmp_path):
    import pysubs2
    from subtitles.tools.translate.core.translator_utils import save_translated_subtitles

    source = pysubs2.SSAFile()
    source.append(pysubs2.SSAEvent(start=1000, end=2000, text=r"{\an5\pos(10,20)\i1}Hello{\i0}"))
    subs = pysubs2.SSAFile.from_string(source.to_string("ass"))
    dest = tmp_path / "out.srt"

    save_translated_subtitles(subs, [line.text for line in subs], str(dest))

    assert dest.read_text(encoding="utf-8") == "1\n00:00:01,000 --> 00:00:02,000\n<i>Hello</i>\n\n"
