import pytest

MODULE = "bazarr.subtitles.tools.translate.main"


def _arguments(source, **overrides):
    arguments = dict(video_path="/movies/Foo (2020)/Foo.mkv", source_srt_file=str(source), from_lang="en",
                     to_lang="fr", forced=False, hi=False, media_type="movie", sonarr_series_id=None,
                     sonarr_episode_id=None, radarr_id=12, metadata=None, job_id=99)
    arguments.update(overrides)
    return arguments


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "Foo.en.srt"
    path.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n")
    return path


@pytest.fixture
def boundaries(mocker):
    mocker.patch(f"{MODULE}.get_target_folder", return_value=None)
    translator = mocker.patch(f"{MODULE}.TranslatorFactory.create_translator").return_value
    translator.translate.return_value = "/movies/Foo (2020)/Foo.fr.srt"
    queue = mocker.patch(f"{MODULE}.jobs_queue")
    return translator, queue


def test_translate_file_runs_inline_and_returns_the_output_path(source, boundaries):
    from bazarr.subtitles.tools.translate.main import translate_file

    translator, queue = boundaries

    assert translate_file(**_arguments(source)) == "/movies/Foo (2020)/Foo.fr.srt"
    translator.translate.assert_called_once_with(job_id=99)
    queue.add_job_from_function.assert_not_called()
    queue.update_job_name.assert_not_called()


def test_translate_file_without_job_id_does_not_queue(source, boundaries):
    from bazarr.subtitles.tools.translate.main import translate_file

    translator, queue = boundaries

    translate_file(**_arguments(source, job_id=None))

    translator.translate.assert_called_once_with(job_id=None)
    queue.add_job_from_function.assert_not_called()


def test_translate_file_raises_on_failed_translation(source, boundaries):
    from bazarr.subtitles.tools.translate.main import translate_file

    translator, queue = boundaries
    translator.translate.return_value = False

    with pytest.raises(RuntimeError):
        translate_file(**_arguments(source))
    queue.update_job_name.assert_not_called()


@pytest.mark.parametrize("failed", [False, True])
def test_translate_subtitles_file_still_renames_the_job(source, boundaries, failed):
    from bazarr.subtitles.tools.translate.main import translate_subtitles_file

    translator, queue = boundaries
    if failed:
        translator.translate.return_value = False
        with pytest.raises(RuntimeError):
            translate_subtitles_file(**_arguments(source))
    else:
        assert translate_subtitles_file(**_arguments(source)) == "/movies/Foo (2020)/Foo.fr.srt"

    queue.update_job_name.assert_called_once()
    assert queue.update_job_name.call_args.kwargs["job_id"] == 99


def _write_translation(path):
    """Make the translator write its output file."""
    def translate(job_id=None):
        with open(path, "w") as handle:
            handle.write("1\n00:00:01,000 --> 00:00:02,000\nBonjour\n")
        return str(path)
    return translate


@pytest.mark.parametrize("media_type, logger, ids", [
    ("episode", "history_log", {"sonarr_series_id": 3, "sonarr_episode_id": 12}),
    ("movie", "history_log_movie", {"radarr_id": 12}),
    ("sports", "history_log_sports", {"sportarr_league_id": 5, "sports_event_id": 12}),
])
def test_translate_subtitles_file_writes_one_history_row(source, boundaries, mocker, tmp_path, media_type, logger,
                                                         ids):
    # Gap fix G2: the translator services no longer write history; the manual translation job writes the action 6
    # row, with the content the services wrote before.
    from bazarr.subtitles.tools.translate.main import translate_subtitles_file

    translator, _ = boundaries
    mocker.patch(f"{MODULE}.get_target_folder", return_value=str(tmp_path))
    translator.translate.side_effect = _write_translation(tmp_path / "Foo.fr.srt")
    loggers = {name: mocker.patch(f"{MODULE}.{name}") for name in ("history_log", "history_log_movie",
                                                                  "history_log_sports")}
    mocker.patch(f"{MODULE}.settings.translator.default_score", 50)
    mocker.patch(f"{MODULE}.settings.translator.translator_type", "lingarr")

    translate_subtitles_file(**_arguments(source, media_type=media_type, sonarr_series_id=3, sonarr_episode_id=12,
                                          radarr_id=12, sportarr_league_id=5, sports_event_id=12))

    assert [name for name, mock in loggers.items() if mock.called] == [logger]
    call = loggers[logger].call_args.kwargs
    assert call["action"] == 6
    assert {key: call[key] for key in ids} == ids
    result = call["result"]
    assert result.message == "English subtitles translated to French using Lingarr."
    assert (result.provider, result.subs_id, result.language_code) == (None, None, "fr")
    assert result.score == (180 if media_type in ("episode", "sports") else 90)
    assert result.subs_path == str(tmp_path / "Foo.fr.srt")


def test_translate_to_file_writes_no_history(source, boundaries, mocker, tmp_path):
    from bazarr.subtitles.tools.translate.main import translate_to_file

    translator, _ = boundaries
    mocker.patch(f"{MODULE}.get_target_folder", return_value=str(tmp_path))
    translator.translate.side_effect = _write_translation(tmp_path / "Foo.fr.srt")
    loggers = [mocker.patch(f"{MODULE}.{name}") for name in ("history_log", "history_log_movie",
                                                            "history_log_sports")]
    arguments = _arguments(source)
    del arguments["metadata"]

    translated = translate_to_file(**arguments)

    assert translated.path == str(tmp_path / "Foo.fr.srt")
    assert translated.history.message == "English subtitles translated to French."
    assert not any(logger.called for logger in loggers)


def test_nothing_written_means_no_history(source, boundaries, mocker):
    from bazarr.subtitles.tools.translate.main import translate_subtitles_file

    logger = mocker.patch(f"{MODULE}.history_log_movie")

    translate_subtitles_file(**_arguments(source))

    logger.assert_not_called()
