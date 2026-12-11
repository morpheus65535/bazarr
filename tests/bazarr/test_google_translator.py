import pytest

from bazarr.subtitles.tools.translate.services import google_translator
from deep_translator.exceptions import RequestError


def _build_service(tmp_path):
    return google_translator.GoogleTranslatorService(
        source_srt_file=str(tmp_path / "input.srt"),
        dest_srt_file=str(tmp_path / "output.srt"),
        lang_obj=type("L", (), {"alpha2": "fr"})(),
        to_lang="fra",
        from_lang="en",
        media_type="movie",
        video_path="/tmp/video.mkv",
        orig_to_lang="fr",
        forced=False,
        hi=False,
        sonarr_series_id=1,
        sonarr_episode_id=1,
        radarr_id=1,
    )


def test_looks_like_error_response_detects_html_and_error_text():
    assert google_translator.GoogleTranslatorService._looks_like_error_response(
        "<html><body>Error 500</body></html>")
    assert google_translator.GoogleTranslatorService._looks_like_error_response(
        "Too Many Requests")
    assert google_translator.GoogleTranslatorService._looks_like_error_response(
        "Error 500: Internal Server Error")
    assert google_translator.GoogleTranslatorService._looks_like_error_response(
        "<div class='captcha'>unusual traffic</div>")


def test_looks_like_error_response_leaves_real_translations_alone():
    assert not google_translator.GoogleTranslatorService._looks_like_error_response("Bonjour le monde")
    assert not google_translator.GoogleTranslatorService._looks_like_error_response("¿Qué hora es?")
    # An unrelated "500" inside normal text must not be flagged as an error.
    assert not google_translator.GoogleTranslatorService._looks_like_error_response(
        "The reward is 500 dollars.")


def test_translate_text_raises_on_error_response_baked_into_result(mocker, tmp_path):
    """
    Regression: the free Google endpoint can answer 200 OK with an error/captcha page, and
    deep_translator returns that error text as the translation. The translator must reject it
    (raising RequestError so @retry can retry) instead of baking "Error 500" into the subtitle.
    """
    service = _build_service(tmp_path)
    mocker.patch.object(google_translator, "GoogleTranslator")

    # Force the inner retry to give up quickly so the test stays fast.
    mocker.patch.object(
        google_translator,
        "retry",
        lambda *a, **kw: (lambda f: f),
    )

    google_translator.GoogleTranslator.return_value.translate.return_value = "Error 500: Server Error"
    mocker.patch.object(google_translator.jobs_queue, "update_job_progress")

    with pytest.raises(RequestError):
        service._translate_text("Hello world", job_id="job-1")


def test_translate_aborts_when_lines_fail_instead_of_writing_partial_file(mocker, tmp_path):
    """
    Regression: per-line failures used to be swallowed by the futures loop, the subtitle was
    saved with untranslated lines, and the job reported success. We now collect failures and
    raise so no partially-translated subtitle is written.
    """
    input_file = tmp_path / "input.srt"
    output_file = tmp_path / "output.srt"
    input_file.write_text("1\n00:00:00,000 --> 00:00:02,000\nHello world\n\n", encoding="utf-8")

    service = _build_service(tmp_path)

    # Make every line fail to translate.
    mocker.patch.object(service, "_translate_text", side_effect=RequestError("boom"))
    mocker.patch.object(google_translator.jobs_queue, "update_job_progress")
    # Guard: saving must never happen when translation failed.
    save_mock = mocker.patch("pysubs2.SSAFile.save", autospec=True)

    with pytest.raises(RequestError, match="1/1 line"):
        service.translate(job_id="job-1")

    save_mock.assert_not_called()


def test_translate_succeeds_when_all_lines_translate(mocker, tmp_path):
    """Happy path: when translation succeeds the output file is written and the path returned."""
    input_file = tmp_path / "input.srt"
    output_file = tmp_path / "output.srt"
    input_file.write_text("1\n00:00:00,000 --> 00:00:02,000\nHello world\n\n", encoding="utf-8")

    service = _build_service(tmp_path)
    mocker.patch.object(service, "_translate_text", return_value="Bonjour le monde")
    mocker.patch.object(google_translator.jobs_queue, "update_job_progress")
    mocker.patch.object(google_translator, "history_log")
    mocker.patch.object(google_translator, "history_log_movie")

    result = service.translate(job_id="job-1")

    assert result == str(output_file)
    assert output_file.exists()


def test_translate_batches_multiple_lines_into_bounded_requests(mocker, tmp_path):
    import pysubs2

    input_file = tmp_path / "input.srt"
    output_file = tmp_path / "output.srt"
    subs = pysubs2.SSAFile()
    for i in range(60):
        text = "   " if i % 10 == 0 else f"Line {i}"
        subs.events.append(pysubs2.SSAEvent(start=i * 1000, end=(i + 1) * 1000, text=text))
    subs.save(str(input_file))

    service = _build_service(tmp_path)
    sent_payloads = []

    def fake_translate_text(text, job_id=None):
        sent_payloads.append(text)
        return "\n".join(f"TR:{part}" for part in text.split("\n"))

    mocker.patch.object(service, "_translate_text", side_effect=fake_translate_text)
    mocker.patch.object(google_translator, "add_translator_info")
    mocker.patch.object(google_translator.jobs_queue, "update_job_progress")
    mocker.patch.object(google_translator, "history_log")
    mocker.patch.object(google_translator, "history_log_movie")

    out = service.translate(job_id="job-batch")

    assert out == str(output_file)
    assert 1 <= len(sent_payloads) <= 4
    sent_lines = [line for payload in sent_payloads for line in payload.split("\n")]
    assert len(sent_lines) == 54
    assert all(line.strip() for line in sent_lines)
    saved = pysubs2.load(str(output_file), encoding="utf-8")
    texts = [cue.plaintext for cue in saved]
    assert "TR:Line 1" in texts
    assert "TR:Line 59" in texts


def test_translate_splits_long_batches_respecting_char_limit(mocker, tmp_path):
    import pysubs2

    input_file = tmp_path / "input.srt"
    subs = pysubs2.SSAFile()
    for i in range(10):
        subs.events.append(pysubs2.SSAEvent(start=i * 1000, end=(i + 1) * 1000, text=("X" * 490) + f"_{i:02d}"))
    subs.save(str(input_file))

    service = _build_service(tmp_path)
    sent_payloads = []

    def fake_translate_text(text, job_id=None):
        sent_payloads.append(text)
        return "\n".join(f"T:{part}" for part in text.split("\n"))

    mocker.patch.object(service, "_translate_text", side_effect=fake_translate_text)
    mocker.patch.object(google_translator.jobs_queue, "update_job_progress")
    mocker.patch.object(google_translator, "history_log")
    mocker.patch.object(google_translator, "history_log_movie")

    service.translate(job_id="job-chars")

    assert len(sent_payloads) >= 3
    assert all(len(payload) <= google_translator.GOOGLE_MAX_BATCH_CHARS for payload in sent_payloads)


def test_translate_bisects_batch_on_line_count_mismatch_and_preserves_multiline_cues(mocker, tmp_path):
    import pysubs2

    input_file = tmp_path / "input.srt"
    output_file = tmp_path / "output.srt"
    subs = pysubs2.SSAFile()
    subs.events.append(pysubs2.SSAEvent(start=0, end=1000, text="First\\NSecond"))
    subs.events.append(pysubs2.SSAEvent(start=1000, end=2000, text="Third"))
    subs.save(str(input_file))

    service = _build_service(tmp_path)

    def fake_translate_text(text, job_id=None):
        if "\n" in text:
            return "COLLAPSED_INTO_ONE_LINE"
        return f"ES:{text}"

    mocker.patch.object(service, "_translate_text", side_effect=fake_translate_text)
    mocker.patch.object(google_translator.jobs_queue, "update_job_progress")
    mocker.patch.object(google_translator, "history_log")
    mocker.patch.object(google_translator, "history_log_movie")

    service.translate(job_id="job-bisect")

    saved = pysubs2.load(str(output_file), encoding="utf-8")
    assert saved[0].plaintext == "ES:First\nES:Second"
    assert saved[1].plaintext == "ES:Third"


def test_translate_rejects_error_response_inside_batch_and_aborts_without_saving(mocker, tmp_path):
    import pysubs2

    input_file = tmp_path / "input.srt"
    output_file = tmp_path / "output.srt"
    subs = pysubs2.SSAFile()
    for i, text in enumerate(("Hello", "World", "Bye")):
        subs.events.append(pysubs2.SSAEvent(start=i * 1000, end=(i + 1) * 1000, text=text))
    subs.save(str(input_file))

    service = _build_service(tmp_path)
    mocker.patch.object(
        service,
        "_translate_text",
        return_value="Hola\nToo Many Requests\nAdiós",
    )
    mocker.patch.object(google_translator.jobs_queue, "update_job_progress")
    save_mock = mocker.patch("pysubs2.SSAFile.save", autospec=True)

    with pytest.raises(RequestError):
        service.translate(job_id="job-err")

    save_mock.assert_not_called()
    assert not output_file.exists()


def test_rate_limiter_enforces_interval_below_5_req_per_sec_and_penalizes_429():
    now = [100.0]

    def fake_sleep(seconds):
        now[0] += seconds

    limiter = google_translator._GoogleRateLimiter(
        max_per_second=3.0,
        clock=lambda: now[0],
        sleeper=fake_sleep,
    )

    timestamps = []
    for _ in range(5):
        limiter.acquire()
        timestamps.append(now[0])

    for prev, curr in zip(timestamps, timestamps[1:]):
        assert curr - prev >= (1.0 / 3.0) - 1e-6

    assert now[0] - 100.0 >= (4.0 / 3.0) - 1e-6

    limiter.penalize(2.0)
    limiter.acquire()
    assert now[0] - timestamps[-1] >= 2.0 - 1e-6
