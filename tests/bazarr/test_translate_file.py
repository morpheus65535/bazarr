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
