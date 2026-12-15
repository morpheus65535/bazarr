import io
import os
import tempfile
import pytest
from PIL import Image
from py7zr import SevenZipFile
from subzero.language import Language
from subliminal_patch.providers.zimuku import (
    SevenZipArchive,
    _CAPTCHA_SLOT_WIDTH,
    _DIGIT_TEMPLATES,
    _get_subtitle_from_archive,
    solve_bmp_captcha,
)


def _make_7z(entries):
    """Build a 7z archive from an ordered list of (archive name, content) pairs."""
    buf = io.BytesIO()
    with tempfile.TemporaryDirectory() as tmp_dir:
        paths = []
        for index, (arcname, content) in enumerate(entries):
            # TemporaryDirectory keeps this working on Windows, where an open
            # NamedTemporaryFile cannot be reopened for reading.
            path = os.path.join(tmp_dir, "entry{}".format(index))
            with open(path, "wb") as f:
                f.write(content)
            paths.append((path, arcname))

        with SevenZipFile(buf, "w") as z:
            for path, arcname in paths:
                z.write(path, arcname)

    return buf.getvalue()


@pytest.fixture
def sample_7z_bytes():
    return _make_7z([
        ("Test.Show.S01E01.1080p.简英.srt",
         b"1\n00:00:01,000 --> 00:00:04,000\nHello Simplified\n"),
        ("Test.Show.S01E01.1080p.繁体.ass",
         b"[Script Info]\nTitle: Traditional\n"),
        ("readme.txt", b"Visit zimuku.org for more subtitles\n"),
    ])


def test_seven_zip_archive_namelist_and_read(sample_7z_bytes):
    with SevenZipArchive(sample_7z_bytes) as archive:
        names = archive.namelist()
        assert len(names) == 3
        assert "Test.Show.S01E01.1080p.简英.srt" in names
        assert "Test.Show.S01E01.1080p.繁体.ass" in names
        assert "readme.txt" in names

        chs_content = archive.read("Test.Show.S01E01.1080p.简英.srt")
        assert chs_content is not None
        assert b"Hello Simplified" in chs_content

        cht_content = archive.read("Test.Show.S01E01.1080p.繁体.ass")
        assert cht_content is not None
        assert b"Title: Traditional" in cht_content

        assert archive.read("nonexistent.srt") is None


_TXT_INSTRUCTIONS = (
    "ass为特效字幕\n"
    "本字幕由 XX 字幕组制作，仅供学习交流，禁止商用。\n"
    "更多字幕请访问 zimuku.org\n"
).encode("utf-8")

_VALID_SRT = b"1\n00:00:01,000 --> 00:00:04,000\nGenuine subtitle\n"

_VALID_ASS = (
    "[Script Info]\n"
    "ScriptType: v4.00+\n"
    "\n"
    "[Events]\n"
    "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,Genuine ASS subtitle\n"
).encode("utf-8")


def test_get_subtitle_from_7z_archive(sample_7z_bytes):
    with SevenZipArchive(sample_7z_bytes) as archive:
        content = _get_subtitle_from_archive(archive)
        assert content is not None
        # Should prefer bilingual '简英' (score 4) over '繁体' (score 2)
        assert b"Hello Simplified" in content


def test_get_subtitle_from_7z_archive_prefers_subtitles_over_txt_instructions():
    archive_bytes = _make_7z([
        ("ass为特效字幕.txt", _TXT_INSTRUCTIONS),
        ("srt无特效.txt", _TXT_INSTRUCTIONS),
        ("Test.Movie.2026.2160p.zh-en.srt", _VALID_SRT),
        ("Test.Movie.2026.2160p.typeset.ass", _VALID_ASS),
    ])

    with SevenZipArchive(archive_bytes) as archive:
        content = _get_subtitle_from_archive(archive)

    assert content == _VALID_SRT


def test_get_subtitle_from_7z_archive_prefers_bilingual_release_suffix():
    plain = b"1\n00:00:01,000 --> 00:00:04,000\nPlain\n"
    bilingual = b"1\n00:00:01,000 --> 00:00:04,000\nBilingual\n"
    archive_bytes = _make_7z([
        ("Test.Movie.2026.1080p.srt", plain),
        ("Test.Movie.2026.1080p.zh-en.srt", bilingual),
    ])

    with SevenZipArchive(archive_bytes) as archive:
        content = _get_subtitle_from_archive(archive)

    assert content == bilingual


def test_get_subtitle_from_7z_archive_falls_back_to_next_valid_candidate():
    archive_bytes = _make_7z([
        ("empty.srt", b""),
        ("instructions.ass", _TXT_INSTRUCTIONS),
        ("valid.ass", _VALID_ASS),
    ])

    with SevenZipArchive(archive_bytes) as archive:
        content = _get_subtitle_from_archive(archive)

    assert content == _VALID_ASS


def test_get_subtitle_from_7z_archive_keeps_valid_txt_subtitles():
    archive_bytes = _make_7z([
        ("instructions.txt", _TXT_INSTRUCTIONS),
        ("subtitle.txt", _VALID_SRT),
    ])

    with SevenZipArchive(archive_bytes) as archive:
        content = _get_subtitle_from_archive(archive)

    assert content == _VALID_SRT


def test_seven_zip_archive_from_stream(sample_7z_bytes):
    stream = io.BytesIO(sample_7z_bytes)
    with SevenZipArchive(stream) as archive:
        names = archive.namelist()
        assert len(names) == 3
        content = archive.read("Test.Show.S01E01.1080p.简英.srt")
        assert b"Hello Simplified" in content


def _make_test_captcha(code):
    img = Image.new("RGB", (100, 30), color=(255, 255, 255))
    pixels = img.load()
    for d_idx, char in enumerate(code):
        w, rows = _DIGIT_TEMPLATES[char]
        start_x = d_idx * _CAPTCHA_SLOT_WIDTH + 5
        start_y = 8
        for y, row_bits in enumerate(rows):
            for x in range(w):
                if (row_bits >> (w - 1 - x)) & 1:
                    pixels[start_x + x, start_y + y] = (10, 180, 20)
    buf = io.BytesIO()
    img.save(buf, format="BMP")
    return buf.getvalue()


def test_solve_bmp_captcha():
    assert solve_bmp_captcha(_make_test_captcha("58219")) == "58219"
    assert solve_bmp_captcha(_make_test_captcha("01234")) == "01234"
    assert solve_bmp_captcha(_make_test_captcha("96780")) == "96780"


def test_solve_bmp_captcha_invalid():
    assert solve_bmp_captcha(b"") is None
    assert solve_bmp_captcha(b"not an image") is None
    blank = Image.new("RGB", (100, 30), color=(255, 255, 255))
    buf = io.BytesIO()
    blank.save(buf, format="BMP")
    assert solve_bmp_captcha(buf.getvalue()) is None



class _FakeResponse:
    def __init__(self, status_code, text, url):
        self.status_code = status_code
        self.text = text
        self.url = url
        self.content = text.encode("utf-8")


class _FakeSession:
    def __init__(self, response):
        from requests.cookies import RequestsCookieJar
        self.response = response
        self.cookies = RequestsCookieJar()
        self.calls = 0

    def get(self, url, *args, **kwargs):
        self.calls += 1
        return self.response


def _challenge_html():
    import base64
    buf = io.BytesIO()
    # Blank image: the local solver finds no strokes and returns None.
    Image.new("RGB", (100, 30), (0, 0, 0)).save(buf, "BMP")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f'<html><img src="data:image/bmp;base64,{b64}"></html>'


def _install_paid_stub(monkeypatch, results):
    """Replace the DBC pitcher with a real Pitcher subclass returning ``results`` in order."""
    import subliminal_patch.pitcher as pitcher_module
    import subliminal_patch.providers.zimuku as zimuku

    class FakePitcher(pitcher_module.Pitcher):
        name = "DeathByCaptchaImageToText"
        instances = []
        decodes = 0

        def __init__(self, website_name, image_fp, tries=3, *args, **kwargs):
            self.website_name = website_name
            self.tries = tries
            self.solve_time = None
            FakePitcher.instances.append(self)

        def _throw(self):
            FakePitcher.decodes += 1
            return results.pop(0) if results else None

    class FakeRegistry:
        def get_pitcher(self, name):
            assert name == "DeathByCaptchaImageToText"
            return FakePitcher

    monkeypatch.setenv("ANTICAPTCHA_CLASS", "DeathByCaptchaProxyLess")
    monkeypatch.setattr(zimuku, "pitchers", FakeRegistry())
    monkeypatch.setattr(pitcher_module, "_solve_cooldowns", {})
    return FakePitcher


def test_yunsuo_bypass_makes_at_most_one_paid_attempt_per_call(monkeypatch):
    import subliminal_patch.providers.zimuku as zimuku
    FakePitcher = _install_paid_stub(monkeypatch, [None])

    provider = zimuku.ZimukuProvider()
    provider.session = _FakeSession(_FakeResponse(404, _challenge_html(), "https://zimuku.org/x"))
    provider.yunsuo_bypass("https://zimuku.org/x")

    # Six challenge attempts were served, but only one paid decode was made, with no internal retries.
    assert provider.session.calls == zimuku._MAX_YUNSUO_RETRIES
    assert FakePitcher.decodes == 1
    assert FakePitcher.instances[0].tries == 1


def test_rejected_paid_answer_pauses_paid_solving(monkeypatch):
    import subliminal_patch.providers.zimuku as zimuku
    # The paid service returns an answer, but the server keeps serving the challenge.
    FakePitcher = _install_paid_stub(monkeypatch, ["11111", "22222"])

    provider = zimuku.ZimukuProvider()
    provider.session = _FakeSession(_FakeResponse(404, _challenge_html(), "https://zimuku.org/x"))
    provider.yunsuo_bypass("https://zimuku.org/x")
    assert FakePitcher.decodes == 1

    # The next call must not pay again while the rejected answer's cooldown is active.
    provider.yunsuo_bypass("https://zimuku.org/x")
    assert FakePitcher.decodes == 1


def test_accepted_paid_answer_does_not_pause_paid_solving(monkeypatch):
    import subliminal_patch.providers.zimuku as zimuku
    FakePitcher = _install_paid_stub(monkeypatch, ["11111"])

    challenge = (_challenge_html()[:-len("</html>")]
                 + "<script>self.location = \"/verify?\" + stringToHex(</script></html>")
    provider = zimuku.ZimukuProvider()
    responses = [_FakeResponse(404, challenge, "https://zimuku.org/x"),
                 _FakeResponse(200, "<html>ok</html>", "https://zimuku.org/x")]

    class SeqSession(_FakeSession):
        def get(self, url, *args, **kwargs):
            self.calls += 1
            return responses.pop(0) if len(responses) > 1 else responses[0]

    provider.session = SeqSession(responses[0])
    provider.yunsuo_bypass("https://zimuku.org/x")
    assert FakePitcher.decodes == 1
    assert zimuku.get_solve_cooldown("DeathByCaptchaImageToText").is_available() is True


# The requested Chinese variant must take precedence over archive order,
# bilingual bonuses and file extension preferences.
_CHS_SRT = "1\n00:00:01,000 --> 00:00:04,000\n这是一段简体中文字幕。\n".encode("utf-8")
_CHT_SRT = "1\n00:00:01,000 --> 00:00:04,000\n這是一段繁體中文字幕。\n".encode("utf-8")


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("country,expected", [(None, _CHS_SRT), ("TW", _CHT_SRT)])
def test_archive_selection_respects_requested_chinese_variant(reverse, country, expected):
    entries = [("Movie.chs.srt", _CHS_SRT), ("Movie.cht.srt", _CHT_SRT)]
    if reverse:
        entries.reverse()
    with SevenZipArchive(_make_7z(entries)) as archive:
        assert _get_subtitle_from_archive(archive, Language("zho", country)) == expected


@pytest.mark.parametrize("name", ["Movie.chs.eng.srt", "Movie.简英.srt", "Movie.zh-Hans.srt"])
def test_archive_never_substitutes_known_simplified_for_traditional(name):
    with SevenZipArchive(_make_7z([(name, _CHS_SRT)])) as archive:
        assert _get_subtitle_from_archive(archive, Language("zho", "TW")) is None


def test_archive_requested_variant_wins_over_bilingual_bonus():
    with SevenZipArchive(_make_7z([
        ("Movie.简英.srt", _CHS_SRT),
        ("Movie.繁體.srt", _CHT_SRT),
    ])) as archive:
        assert _get_subtitle_from_archive(archive, Language("zho", "TW")) == _CHT_SRT


def test_archive_does_not_fallback_to_wrong_variant_when_matching_file_invalid():
    with SevenZipArchive(_make_7z([
        ("Movie.cht.ass", b""),
        ("Movie.chs.srt", _CHS_SRT),
    ])) as archive:
        assert _get_subtitle_from_archive(archive, Language("zho", "TW")) is None


@pytest.mark.parametrize("name", [
    "Movie.CHT.srt", "Movie.zh-Hant.srt", "Movie.zh-TW.srt",
    "Movie.BIG5.srt", "Movie.繁體.srt", "Movie.繁英.srt",
    "繁中/Movie.srt", "Movie." + "繁体".encode("gbk").decode("cp437") + ".srt",
])
def test_archive_recognizes_traditional_release_labels(name):
    with SevenZipArchive(_make_7z([
        ("Movie.CHS.srt", _CHS_SRT), (name, _CHT_SRT),
    ])) as archive:
        assert _get_subtitle_from_archive(archive, Language("zho", "TW")) == _CHT_SRT


@pytest.mark.parametrize("name", ["Movie.CHS.srt", "Movie.zh-Hans.srt", "Movie.GB2312.srt",
                                 "Movie.簡體.srt", "简中/Movie.srt"])
def test_archive_recognizes_simplified_release_labels(name):
    with SevenZipArchive(_make_7z([
        ("Movie.CHT.srt", _CHT_SRT), (name, _CHS_SRT),
    ])) as archive:
        assert _get_subtitle_from_archive(archive, Language("zho")) == _CHS_SRT


@pytest.mark.parametrize("mixed_chinese", [False, True])
def test_archive_unlabelled_members_keep_single_variant_compatibility(mixed_chinese):
    with SevenZipArchive(_make_7z([("Movie.zh-en.srt", _CHT_SRT)])) as archive:
        result = _get_subtitle_from_archive(archive, Language("zho", "TW"),
                                           mixed_chinese=mixed_chinese)
        assert result == (None if mixed_chinese else _CHT_SRT)


def test_archive_unlabelled_member_is_ambiguous_next_to_explicit_opposite():
    with SevenZipArchive(_make_7z([
        ("Movie.chs.srt", _CHS_SRT),
        ("Movie.zh-en.srt", _CHT_SRT),
    ])) as archive:
        assert _get_subtitle_from_archive(archive, Language("zho", "TW")) is None


def test_archive_conflicting_labels_are_ambiguous():
    with SevenZipArchive(_make_7z([("Movie.chs.cht.srt", _CHS_SRT)])) as archive:
        assert _get_subtitle_from_archive(archive, Language("zho", "TW")) is None


def test_archive_fallback_remains_within_requested_variant():
    with SevenZipArchive(_make_7z([
        ("Movie.cht.eng.srt", b""),
        ("Movie.chs.eng.srt", _CHS_SRT),
        ("Movie.cht.srt", _CHT_SRT),
    ])) as archive:
        assert _get_subtitle_from_archive(archive, Language("zho", "TW")) == _CHT_SRT


def test_archive_does_not_match_language_code_inside_word():
    with SevenZipArchive(_make_7z([
        ("Movie.Licht.srt", _CHS_SRT),
        ("Movie.cht.srt", _CHT_SRT),
    ])) as archive:
        assert _get_subtitle_from_archive(archive, Language("zho", "TW")) == _CHT_SRT


@pytest.mark.parametrize("archive_format", ["zip", "7z"])
@pytest.mark.parametrize("reverse", [False, True])
def test_provider_download_uses_requested_variant_from_search(monkeypatch, archive_format, reverse):
    import zipfile
    from requests import Session, Response
    from subliminal.subtitle import fix_line_ending
    from subliminal_patch.providers.zimuku import ZimukuProvider

    entries = [("Movie.chs.srt", _CHS_SRT), ("Movie.cht.srt", _CHT_SRT)]
    if reverse:
        entries.reverse()
    if archive_format == "zip":
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            for name, content in entries:
                archive.writestr(name, content)
        archive_bytes = stream.getvalue()
    else:
        archive_bytes = _make_7z(entries)

    base = "https://zimuku.org"
    pages = {
        base + "/movie": (
            '<table><tbody><tr><td><a href="/detail/1.html">Movie.2026.zip</a></td>'
            '<td class="tac lang"><img src="/china.png"><img src="/hongkong.png"></td>'
            '</tr></tbody></table>'
        ).encode(),
        base + "/detail/1.html": b'<a id="down1" href="/down/1">Download</a>',
        base + "/down/1": b'<a rel="nofollow" href="/file">Download</a>',
        base + "/file": archive_bytes,
    }

    def fetch(url, *args, **kwargs):
        response = Response()
        response.status_code = 200
        response.url = url
        response._content = pages[url]
        response.headers["Content-Disposition"] = 'attachment; filename="movie.' + archive_format + '"'
        return response

    provider = ZimukuProvider()
    provider.session = Session()
    monkeypatch.setattr(provider, "yunsuo_bypass", fetch)
    subtitles = provider._parse_episode_page(base + "/movie", 2026)
    assert len(subtitles) == 2
    assert {str(subtitle.language) for subtitle in subtitles} == {"zh", "zh-TW"}
    for subtitle in subtitles:
        provider.download_subtitle(subtitle)
    assert {str(subtitle.language): subtitle.content for subtitle in subtitles} == {
        "zh": fix_line_ending(_CHS_SRT),
        "zh-TW": fix_line_ending(_CHT_SRT),
    }
    assert all(subtitle.mixed_chinese for subtitle in subtitles)


# Anime is listed on Zimuku under Chinese/Japanese titles and released as season packs.
from subliminal_patch.providers.zimuku import _episodes_in_name, _season_from_title  # noqa: E402


@pytest.mark.parametrize("title,season", [
    ("示例番剧 第三季 サンプル番組 3 (2024)", 3),
    ("示例番剧 第二季 サンプル番組 2期 (2022)", 2),
    ("示例番剧 第十二季 (2020)", 12),
    ("示例番剧 サンプル番組 2期 (2022)", 2),
    ("示例番剧 第四季 サンプル番組 Season 4 (2025)", 4),
    ("示例番剧 Ⅲ サンプル番組 III (2022)", 3),
    ("示例番剧 サンプル番組 (2016)", 1),
    ("示例番剧 OVA2 サンプル番組 (2019)", 1),
    ("示例剧 第六季 Example Show Season 6 (2022)", 6),
])
def test_season_from_result_title(title, season):
    assert _season_from_title(title) == season


@pytest.mark.parametrize("name,episodes", [
    ("[Group][示例番剧 第三季][01-11TV全集+特典映像][1080P][BDRip][HEVC-10bit][简繁中文字幕]", set(range(1, 12))),
    ("示例番剧第四季特效字幕[Group] Sample Bangumi S4 [01-12][WebRip 1080p HEVC-10bit AAC].zip", set(range(1, 13))),
    ("[Group][示例番剧][11][1080P][BDRip].sc.ass", {11}),
    ("[Group] Example Show 100 III - 05 [WebRip 1080p].ass", {5}),
    ("Example.Show.S03E04.1080p.srt", {4}),
    ("示例番剧 第05集.ass", {5}),
    ("[Group] Example Show 100 Special [1080p].ass", set()),
    ("Example.Show.2016-2018.x264-5.1.srt", set()),
])
def test_episodes_in_name(name, episodes):
    assert _episodes_in_name(name) == episodes


def _sc(text):
    return "1\n00:00:01,000 --> 00:00:04,000\n{}\n".format(text).encode("utf-8")


def _anime_pack_zip():
    import zipfile
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for episode in (10, 11):
            archive.writestr("[Group][示例番剧][{:02d}][1080P].sc.ass".format(episode), _sc("简体 第{}集".format(episode)))
            archive.writestr("[Group][示例番剧][{:02d}][1080P].tc.ass".format(episode), _sc("繁體 第{}集".format(episode)))
    return stream.getvalue()


def _anime_site(searches):
    """Fake Zimuku: search results by query, one season page, and a season pack."""
    from requests import Response

    base = "https://zimuku.org"

    def result(href, title):
        return '<div class="item"><p class="tt clearfix"><a href="{}"><b>{}</b></a></p></div>'.format(href, title)

    pages = {
        base + "/search?q=Example Show": result("/subs/2", "示例番剧 第二季 サンプル番組 2期 (2018)"),
        base + "/search?q=サンプル番組": (
            result("/subs/1", "示例番剧 サンプル番組 (2016)")
            + result("/subs/3", "示例番剧 第三季 サンプル番組 3 (2024)")
        ),
        base + "/subs/3": (
            '<table><tbody><tr><td><a href="/detail/3.html">'
            '[Group][示例番剧 第三季][01-12][1080P][简繁中文字幕].zip</a></td>'
            '<td class="tac lang"><img src="/china.png"><img src="/hongkong.png"></td>'
            '</tr><tr><td><a href="/detail/4.html">[Group] 示例番剧 特别篇 [1080P].ass</a></td>'
            '<td class="tac lang"><img src="/china.png"></td></tr></tbody></table>'
        ),
        base + "/detail/3.html": '<a id="down1" href="/down/3">Download</a>',
        base + "/down/3": '<a rel="nofollow" href="/file/3">Download</a>',
    }

    def fetch(url, *args, **kwargs):
        if "/search?q=" in url:
            searches.append(url.split("=", 1)[1])
        response = Response()
        response.status_code = 200
        response.url = url
        response._content = _anime_pack_zip() if url.endswith("/file/3") else pages.get(url, "<html></html>").encode()
        response.headers["Content-Disposition"] = 'attachment; filename="pack.zip"'
        return response

    return fetch


def test_anime_season_pack_found_through_alternative_title(monkeypatch):
    from requests import Session
    from subliminal.subtitle import fix_line_ending
    from subliminal_patch.core import Episode
    from subliminal_patch.providers.zimuku import ZimukuProvider

    searches = []
    provider = ZimukuProvider()
    provider.session = Session()
    monkeypatch.setattr(provider, "yunsuo_bypass", _anime_site(searches))
    video = Episode("Example.Show.S03E11.mkv", "Example Show", 3, 11,
                    alternative_series=["サンプル番組", "Unused Alias"])

    subtitles = provider.list_subtitles(video, {Language("zho"), Language("zho", "TW")})

    # ".S03" finds nothing for either title, the bare titles are retried, and the
    # search stops at the first title whose results are listed under the show.
    assert searches == ["Example Show.S03", "Example Show", "サンプル番組.S03", "サンプル番組"]
    pack = [s for s in subtitles if "01-12" in s.raw_name]
    assert {str(s.language) for s in pack} == {"zh", "zh-TW"}
    for subtitle in pack:
        assert {"series", "season", "episode"} <= subtitle.get_matches(video)

    special = [s for s in subtitles if "特别篇" in s.raw_name]
    assert special and "episode" not in special[0].get_matches(video)

    for subtitle in pack:
        provider.download_subtitle(subtitle)
    assert {str(s.language): s.content for s in pack} == {
        "zh": fix_line_ending(_sc("简体 第11集")),
        "zh-TW": fix_line_ending(_sc("繁體 第11集")),
    }


def test_season_pack_without_requested_episode_yields_nothing():
    import zipfile
    with zipfile.ZipFile(io.BytesIO(_anime_pack_zip())) as archive:
        assert _get_subtitle_from_archive(archive, Language("zho"), episode=12) is None
        assert _get_subtitle_from_archive(archive, Language("zho"), episode=10) == _sc("简体 第10集")


def test_single_unnumbered_member_is_kept_for_episode_search():
    with SevenZipArchive(_make_7z([("Example.Show.chs.srt", _CHS_SRT)])) as archive:
        assert _get_subtitle_from_archive(archive, Language("zho"), episode=4) == _CHS_SRT


def test_seven_zip_member_over_subtitle_cap_is_rejected(monkeypatch):
    import subliminal_patch.providers.utils as utils_module
    from subliminal_patch.providers.utils import SubtitleTooLarge

    monkeypatch.setattr(utils_module, "MAX_SUBTITLE_SIZE", 1000)
    archive = SevenZipArchive(_make_7z([("big.srt", b"0" * 2000)]))
    with pytest.raises(SubtitleTooLarge):
        archive.read("big.srt")


def test_seven_zip_member_at_subtitle_cap_is_accepted(monkeypatch):
    import subliminal_patch.providers.utils as utils_module

    monkeypatch.setattr(utils_module, "MAX_SUBTITLE_SIZE", 1000)
    with SevenZipArchive(_make_7z([("edge.srt", b"0" * 1000)])) as archive:
        assert archive.read("edge.srt") == b"0" * 1000


def test_seven_zip_total_declared_size_over_archive_cap_is_rejected(monkeypatch):
    import subliminal_patch.providers.utils as utils_module
    from subliminal_patch.providers.utils import SubtitleTooLarge

    monkeypatch.setattr(utils_module, "MAX_ARCHIVE_UNCOMPRESSED_SIZE", 1500)
    archive_bytes = _make_7z([("a.srt", b"0" * 1000), ("b.srt", b"0" * 1000)])
    with pytest.raises(SubtitleTooLarge):
        SevenZipArchive(archive_bytes)


def test_seven_zip_read_returns_none_for_unknown_member():
    with SevenZipArchive(_make_7z([("a.srt", b"hello")])) as archive:
        assert archive.read("missing.srt") is None
