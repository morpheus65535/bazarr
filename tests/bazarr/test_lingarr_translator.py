import pytest

from bazarr.subtitles.tools.translate.services import lingarr_translator


def _build_service(tmp_path, media_type="movie", sonarr_series_id=1, sonarr_episode_id=1):
    return lingarr_translator.LingarrTranslatorService(
        source_srt_file=str(tmp_path / "input.srt"),
        dest_srt_file=str(tmp_path / "output.srt"),
        lang_obj=type("L", (), {"alpha2": "fr"})(),
        to_lang="fra",
        from_lang="en",
        media_type=media_type,
        video_path="/tmp/video.mkv",
        orig_to_lang="fr",
        forced=False,
        hi=False,
        sonarr_series_id=sonarr_series_id,
        sonarr_episode_id=sonarr_episode_id,
        radarr_id=1,
    )


def _patch_lingarr(mocker, response_json):
    mocker.patch.object(lingarr_translator, "get_title", return_value="Synthetic title")
    mocker.patch.dict(
        lingarr_translator.settings.translator,
        {"lingarr_url": "http://lingarr:9876", "lingarr_token": ""},
    )

    response = mocker.Mock()
    response.status_code = 200
    response.json.return_value = response_json

    return mocker.patch.object(
        lingarr_translator.requests,
        "post",
        return_value=response,
    )


def test_lingarr_request_skips_blank_lines_and_preserves_positions(mocker, tmp_path):
    """Blank lines are skipped while original positions are preserved."""
    service = _build_service(tmp_path)
    translated = [
        {"position": 0, "line": "Bonjour"},
        {"position": 3, "line": "Au revoir"},
    ]
    post = _patch_lingarr(mocker, translated)

    result = service._translate_content(
        ["Hello", "", "   ", "Goodbye"],
        job_id="job-1",
    )

    assert result == translated
    assert post.call_args.kwargs["json"]["lines"] == [
        {"position": 0, "line": "Hello"},
        {"position": 3, "line": "Goodbye"},
    ]


def test_lingarr_request_sends_sonarr_episode_id_for_episodes(mocker, tmp_path):
    """Lingarr resolves arrMediaId as a Sonarr episode id, so episodes must send the episode id."""
    service = _build_service(tmp_path, media_type="episode", sonarr_series_id=7, sonarr_episode_id=42)
    post = _patch_lingarr(mocker, [{"position": 0, "line": "Bonjour"}])

    service._translate_content(["Hello"], job_id="job-1")

    payload = post.call_args.kwargs["json"]
    assert payload["mediaType"] == "Episode"
    assert payload["arrMediaId"] == 42


def _patch_lingarr_responses(mocker, responses):
    """Patch the Lingarr POST to return or raise each item in order and disable retry sleeps."""
    mocker.patch.object(lingarr_translator, "get_title", return_value="Synthetic title")
    mocker.patch.dict(
        lingarr_translator.settings.translator,
        {"lingarr_url": "http://lingarr:9876", "lingarr_token": ""},
    )
    mocker.patch("time.sleep")
    return mocker.patch.object(lingarr_translator.requests, "post", side_effect=responses)


def _response(status_code, json_body=None):
    response = type("R", (), {})()
    response.status_code = status_code
    response.text = ""
    response.json = lambda: json_body
    return response


def test_lingarr_server_error_is_not_resubmitted(mocker, tmp_path):
    """A 5xx after a long run must fail once instead of re-sending the whole file."""
    from deep_translator.exceptions import RequestError

    service = _build_service(tmp_path)
    post = _patch_lingarr_responses(mocker, [_response(500)] * 3)

    with pytest.raises(RequestError):
        service._translate_content(["Hello", "Goodbye"], job_id="job-1")

    assert post.call_count == 1


def test_lingarr_timeout_is_not_resubmitted(mocker, tmp_path):
    """A read timeout must fail once instead of re-sending the whole file."""
    from deep_translator.exceptions import RequestError

    service = _build_service(tmp_path)
    post = _patch_lingarr_responses(mocker, [lingarr_translator.requests.exceptions.ReadTimeout()] * 3)

    with pytest.raises(RequestError):
        service._translate_content(["Hello"], job_id="job-1")

    assert post.call_count == 1


def test_lingarr_connection_error_is_retried(mocker, tmp_path):
    """A connection error means the request never reached Lingarr, so it is retried."""
    service = _build_service(tmp_path)
    translated = [{"position": 0, "line": "Bonjour"}]
    post = _patch_lingarr_responses(
        mocker,
        [lingarr_translator.requests.exceptions.ConnectionError(), _response(200, translated)],
    )

    assert service._translate_content(["Hello"], job_id="job-1") == translated
    assert post.call_count == 2


def test_lingarr_rate_limit_is_retried(mocker, tmp_path):
    """A 429 means Lingarr rejected the request without processing it, so it is retried."""
    service = _build_service(tmp_path)
    translated = [{"position": 0, "line": "Bonjour"}]
    post = _patch_lingarr_responses(mocker, [_response(429), _response(200, translated)])

    assert service._translate_content(["Hello"], job_id="job-1") == translated
    assert post.call_count == 2


def test_lingarr_request_uses_configured_timeout(mocker, tmp_path):
    """The content POST must use the timeout from settings instead of a hard-coded value."""
    service = _build_service(tmp_path)
    post = _patch_lingarr_responses(mocker, [_response(200, [{"position": 0, "line": "Bonjour"}])])
    mocker.patch.dict(lingarr_translator.settings.translator, {"lingarr_timeout": 600})

    service._translate_content(["Hello"], job_id="job-1")

    assert post.call_args.kwargs["timeout"] == 600


def test_lingarr_episode_sends_sonarr_episode_id_as_arr_media_id(tmp_path, monkeypatch):
    from types import SimpleNamespace

    src = tmp_path / 'episode.en.srt'
    src.write_text('1\n00:00:01,000 --> 00:00:02,000\nHello world\n', encoding='utf-8')
    dest = tmp_path / 'episode.es.srt'

    monkeypatch.setitem(lingarr_translator.settings.translator, 'lingarr_url', 'http://lingarr:9876')
    monkeypatch.setitem(lingarr_translator.settings.translator, 'lingarr_token', '')
    monkeypatch.setitem(lingarr_translator.settings.translator, 'translator_info', False)
    monkeypatch.setitem(lingarr_translator.settings.translator, 'default_score', 50)
    monkeypatch.setattr(lingarr_translator, 'get_title', lambda **kwargs: 'Episode Title')
    monkeypatch.setattr(lingarr_translator, 'history_log', lambda **kwargs: None)
    monkeypatch.setattr(lingarr_translator, 'create_process_result', lambda *args, **kwargs: SimpleNamespace())
    monkeypatch.setattr(lingarr_translator.jobs_queue, 'update_job_progress', lambda **kwargs: None)

    captured = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        captured['url'] = url
        captured['json'] = json
        return SimpleNamespace(
            status_code=200,
            json=lambda: [{'position': 0, 'line': 'Hola mundo'}],
            text='ok',
        )

    monkeypatch.setattr(lingarr_translator.requests, 'post', fake_post)

    lang_obj = SimpleNamespace(alpha2='es', alpha3='spa', name='Spanish')
    service = lingarr_translator.LingarrTranslatorService(
        source_srt_file=str(src),
        dest_srt_file=str(dest),
        lang_obj=lang_obj,
        to_lang='es',
        from_lang='en',
        media_type='episode',
        video_path=str(tmp_path / 'episode.mkv'),
        orig_to_lang='es',
        forced=False,
        hi=False,
        sonarr_series_id=187,
        sonarr_episode_id=4567,
        radarr_id=None,
    )

    out = service.translate(job_id=None)

    assert out == str(dest)
    assert captured['json']['mediaType'] == 'Episode'
    assert captured['json']['arrMediaId'] == 4567
    assert dest.exists()


def test_lingarr_movie_sends_radarr_id_as_arr_media_id(tmp_path, monkeypatch):
    from types import SimpleNamespace

    src = tmp_path / 'movie.en.srt'
    src.write_text('1\n00:00:01,000 --> 00:00:02,000\nHello world\n', encoding='utf-8')
    dest = tmp_path / 'movie.es.srt'

    monkeypatch.setitem(lingarr_translator.settings.translator, 'lingarr_url', 'http://lingarr:9876')
    monkeypatch.setitem(lingarr_translator.settings.translator, 'lingarr_token', '')
    monkeypatch.setitem(lingarr_translator.settings.translator, 'translator_info', False)
    monkeypatch.setitem(lingarr_translator.settings.translator, 'default_score', 50)
    monkeypatch.setattr(lingarr_translator, 'get_title', lambda **kwargs: 'Movie Title')
    monkeypatch.setattr(lingarr_translator, 'history_log_movie', lambda **kwargs: None)
    monkeypatch.setattr(lingarr_translator, 'create_process_result', lambda *args, **kwargs: SimpleNamespace())
    monkeypatch.setattr(lingarr_translator.jobs_queue, 'update_job_progress', lambda **kwargs: None)

    captured = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        captured['json'] = json
        return SimpleNamespace(
            status_code=200,
            json=lambda: [{'position': 0, 'line': 'Hola mundo'}],
            text='ok',
        )

    monkeypatch.setattr(lingarr_translator.requests, 'post', fake_post)

    lang_obj = SimpleNamespace(alpha2='es', alpha3='spa', name='Spanish')
    service = lingarr_translator.LingarrTranslatorService(
        source_srt_file=str(src),
        dest_srt_file=str(dest),
        lang_obj=lang_obj,
        to_lang='es',
        from_lang='en',
        media_type='movie',
        video_path=str(tmp_path / 'movie.mkv'),
        orig_to_lang='es',
        forced=False,
        hi=False,
        sonarr_series_id=None,
        sonarr_episode_id=None,
        radarr_id=890,
    )

    out = service.translate(job_id=None)

    assert out == str(dest)
    assert captured['json']['mediaType'] == 'Movie'
    assert captured['json']['arrMediaId'] == 890


def test_lingarr_4xx_fails_fast_without_retry_delays(tmp_path, monkeypatch):
    import pytest
    import time
    from types import SimpleNamespace

    src = tmp_path / 'episode.en.srt'
    src.write_text('1\n00:00:01,000 --> 00:00:02,000\nHello world\n', encoding='utf-8')
    dest = tmp_path / 'episode.es.srt'

    monkeypatch.setitem(lingarr_translator.settings.translator, 'lingarr_url', 'http://lingarr:9876')
    monkeypatch.setitem(lingarr_translator.settings.translator, 'lingarr_token', '')
    monkeypatch.setattr(lingarr_translator, 'get_title', lambda **kwargs: 'Episode Title')
    monkeypatch.setattr(lingarr_translator.jobs_queue, 'update_job_progress', lambda **kwargs: None)

    post_calls = []
    sleep_calls = []
    monkeypatch.setattr(time, 'sleep', lambda secs: sleep_calls.append(secs))

    def fake_post(url, json=None, headers=None, timeout=None):
        post_calls.append(url)
        return SimpleNamespace(status_code=400, text='Unsupported language pair')

    monkeypatch.setattr(lingarr_translator.requests, 'post', fake_post)

    lang_obj = SimpleNamespace(alpha2='es', alpha3='spa', name='Spanish')
    service = lingarr_translator.LingarrTranslatorService(
        source_srt_file=str(src),
        dest_srt_file=str(dest),
        lang_obj=lang_obj,
        to_lang='es',
        from_lang='en',
        media_type='episode',
        video_path=str(tmp_path / 'episode.mkv'),
        orig_to_lang='es',
        forced=False,
        hi=False,
        sonarr_series_id=187,
        sonarr_episode_id=4567,
        radarr_id=None,
    )

    with pytest.raises(RuntimeError, match='400'):
        service.translate(job_id=None)

    assert len(post_calls) == 1
    assert sleep_calls == []
    assert not dest.exists()


def test_lingarr_empty_translations_for_non_blank_lines_raises(tmp_path, monkeypatch):
    import pytest
    from types import SimpleNamespace

    src = tmp_path / 'episode.en.srt'
    src.write_text('1\n00:00:01,000 --> 00:00:02,000\nHello world\n', encoding='utf-8')
    dest = tmp_path / 'episode.es.srt'

    monkeypatch.setitem(lingarr_translator.settings.translator, 'lingarr_url', 'http://lingarr:9876')
    monkeypatch.setitem(lingarr_translator.settings.translator, 'lingarr_token', '')
    monkeypatch.setattr(lingarr_translator, 'get_title', lambda **kwargs: 'Episode Title')
    monkeypatch.setattr(lingarr_translator.jobs_queue, 'update_job_progress', lambda **kwargs: None)

    monkeypatch.setattr(
        lingarr_translator.requests,
        'post',
        lambda *args, **kwargs: SimpleNamespace(status_code=200, json=lambda: [], text='[]'),
    )

    lang_obj = SimpleNamespace(alpha2='es', alpha3='spa', name='Spanish')
    service = lingarr_translator.LingarrTranslatorService(
        source_srt_file=str(src),
        dest_srt_file=str(dest),
        lang_obj=lang_obj,
        to_lang='es',
        from_lang='en',
        media_type='episode',
        video_path=str(tmp_path / 'episode.mkv'),
        orig_to_lang='es',
        forced=False,
        hi=False,
        sonarr_series_id=187,
        sonarr_episode_id=4567,
        radarr_id=None,
    )

    with pytest.raises(RuntimeError, match='empty translations'):
        service.translate(job_id=None)

    assert not dest.exists()
