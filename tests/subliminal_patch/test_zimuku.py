import io
import os
import tempfile
import pytest
from PIL import Image
from py7zr import SevenZipFile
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
