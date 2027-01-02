"""Tests of the side-effect free track extraction and of the job names reported by its caller."""
import shutil
import subprocess
from types import SimpleNamespace
from unittest import mock

import pytest
from fese.stream import FFprobeSubtitleStream

import subtitles.embedded as embedded

_SIDE_EFFECTS = (
    "database", "store_subtitles", "store_subtitles_movie", "store_subtitles_sports", "event_stream",
    "history_log", "history_log_movie", "history_log_sports", "send_notifications",
    "send_notifications_movie", "send_notifications_sports", "notify_sonarr", "notify_radarr",
    "plex_refresh_item", "jellyfin_refresh_item", "refresh_sports_media_servers", "call_external_webhook",
    "jobs_queue",
)


def _stream(codec_name: str) -> FFprobeSubtitleStream:
    return FFprobeSubtitleStream({"index": 2, "codec_name": codec_name, "tags": {"language": "eng"}})


@pytest.fixture
def media(tmp_path, monkeypatch):
    """A video file with one subrip track, and fake ffprobe/ffmpeg."""
    video = tmp_path / "movie.mkv"
    video.write_bytes(b"")
    state = SimpleNamespace(video=str(video), folder=tmp_path, streams=[_stream("subrip")], writes=True,
                            error=None, commands=[], chmod=mock.Mock())

    def run(command, **kwargs):
        state.commands.append(command)
        if state.error:
            raise state.error
        if state.writes:
            with open(command[-1], "w") as output:
                output.write("subtitles")

    monkeypatch.setattr(embedded, "get_binary", lambda name: name)
    monkeypatch.setattr(embedded.container, "FFPROBE_PATH", "ffprobe")
    monkeypatch.setattr(embedded.container, "FFMPEG_PATH", "ffmpeg")
    monkeypatch.setattr(embedded, "FFprobeVideoContainer",
                        lambda path: SimpleNamespace(get_subtitles=lambda: state.streams))
    monkeypatch.setattr(embedded.subprocess, "run", run)
    monkeypatch.setattr(embedded, "set_chmod", state.chmod)
    return state


@pytest.fixture
def side_effects(monkeypatch):
    """Replace every side effect of the module by a mock recording its calls."""
    recorder = mock.Mock()
    for name in _SIDE_EFFECTS:
        monkeypatch.setattr(embedded, name, getattr(recorder, name))
    return recorder


def test_extracts_to_the_destination_without_side_effects(media, side_effects):
    extensions = []

    def destination(extension):
        extensions.append(extension)
        return str(media.folder / f"out.{extension}")

    path = embedded.extract_track(media.video, 2, destination)

    assert path == str(media.folder / "out.srt")
    assert extensions == ["srt"]
    assert media.commands == [["ffmpeg", "-y", "-v", "error", "-i", media.video,
                               "-map", "0:2", "-c:s", "copy", "-f", "srt", path]]
    media.chmod.assert_called_once_with(path)
    assert side_effects.mock_calls == []


def test_mov_text_is_converted_to_srt(media, side_effects):
    media.streams = [_stream("mov_text")]

    path = embedded.extract_track(media.video, 2, lambda extension: str(media.folder / f"out.{extension}"))

    assert path == str(media.folder / "out.srt")
    assert media.commands == [["ffmpeg", "-y", "-v", "error", "-i", media.video, "-map", "0:2", "-f", "srt", path]]
    assert side_effects.mock_calls == []


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg is not installed")
def test_mov_text_extraction_with_real_ffmpeg(tmp_path, monkeypatch):
    source = tmp_path / "source.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:02,500\nHello there\n\n", encoding="utf-8")
    video = tmp_path / "movie.mp4"
    subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-i", str(source), "-c:s", "mov_text",
                    "-metadata:s:s:0", "language=eng", str(video)],
                   check=True)
    # The extractor sets these paths on the fese module: restore them afterwards.
    monkeypatch.setattr(embedded.container, "FFPROBE_PATH", "ffprobe")
    monkeypatch.setattr(embedded.container, "FFMPEG_PATH", "ffmpeg")
    monkeypatch.setattr(embedded, "get_binary", shutil.which)
    monkeypatch.setattr(embedded, "set_chmod", mock.Mock())
    track = embedded.FFprobeVideoContainer(str(video)).get_subtitles()[0]
    assert track.codec_name == "mov_text"

    path = embedded.extract_track(str(video), track.index, lambda extension: str(tmp_path / f"out.{extension}"))

    with open(path, encoding="utf-8") as output:
        content = output.read()
    assert "00:00:01,000 --> 00:00:02,500\nHello there" in content


def _missing_video(media):
    media.video = str(media.folder / "missing.mkv")


def _unknown_track(media):
    media.streams = []


def _bitmap_track(media):
    media.streams = [_stream("hdmv_pgs_subtitle")]


def _unsupported_codec(media):
    # Every text codec fese knows can be extracted: stand in for one it may learn later.
    media.streams = [SimpleNamespace(index=2, codec_name="eia_608", type="text")]


def _ffmpeg_failure(media):
    media.error = subprocess.CalledProcessError(1, "ffmpeg", stderr=b"boom\n")


def _no_output(media):
    media.writes = False


FAILURES = [
    (_missing_video, OSError, "Failed to extract embedded subtitles for video file {video}"),
    (_unknown_track, embedded.EmbeddedSubtitlesExtractionError,
     "Failed to extract an unknown embedded subtitles track in {video}"),
    (_bitmap_track, embedded.BitmapSubtitlesNotSupportedError,
     "Failed to extract an image-based embedded subtitles track hdmv_pgs_subtitle in {video}"),
    (_unsupported_codec, embedded.EmbeddedSubtitlesExtractionError,
     "Failed to extract an unsupported embedded subtitles codec eia_608"),
    (_ffmpeg_failure, embedded.EmbeddedSubtitlesExtractionError, "Failed to extract embedded subtitles boom"),
    (_no_output, embedded.EmbeddedSubtitlesExtractionError,
     "Failed to extract embedded subtitles since file is missing: {folder}/out.srt"),
]


@pytest.mark.parametrize("break_media, exception, job_name", FAILURES)
def test_failures_raise_without_side_effects(media, side_effects, break_media, exception, job_name):
    break_media(media)

    with pytest.raises(exception) as raised:
        embedded.extract_track(media.video, 2, lambda extension: str(media.folder / f"out.{extension}"))

    assert type(raised.value) is exception
    assert side_effects.mock_calls == []


@pytest.mark.parametrize("break_media, exception, job_name", FAILURES)
def test_extract_embedded_subtitle_reports_the_failure_in_the_job_name(media, side_effects, monkeypatch,
                                                                       break_media, exception, job_name):
    break_media(media)
    record = SimpleNamespace(embedded_track_id=2, language="en", forced=False, hi=False, radarrId=7,
                             path=media.video, title="Movie", year=2000)
    side_effects.database.execute.return_value.first.return_value = record
    monkeypatch.setattr(embedded.path_mappings, "path_replace_movie", lambda path: path)
    monkeypatch.setattr(embedded, "_language_from_alpha2", lambda code2: None)
    monkeypatch.setattr(embedded, "get_subtitle_path",
                        lambda *args, **kwargs: str(media.folder / f"out{kwargs['extension']}"))
    monkeypatch.setattr(embedded, "get_target_folder", lambda path: None)

    with pytest.raises(exception):
        embedded.extract_embedded_subtitle(subtitles_id=1, media_type="movie", job_id=5)

    names = [call.kwargs["new_job_name"] for call in side_effects.jobs_queue.update_job_name.call_args_list]
    assert names == ["Extracting embedded subtitles for Movie (2000)",
                     job_name.format(video=media.video, folder=media.folder)]


@pytest.fixture
def movie_record(media, side_effects, monkeypatch):
    """A movie subtitles record of an embedded track, saved next to the video as out.<extension>."""
    record = SimpleNamespace(embedded_track_id=2, language="en", forced=False, hi=False, radarrId=7,
                             path=media.video, title="Movie", year=2000, imdbId="tt1", tmdbId=3)
    side_effects.database.execute.return_value.first.return_value = record
    for name in ("path_replace_movie", "path_replace_reverse_movie"):
        monkeypatch.setattr(embedded.path_mappings, name, lambda path: path)
    monkeypatch.setattr(embedded, "_language_from_alpha2", lambda code2: "english")
    monkeypatch.setattr(embedded, "language_from_alpha2", lambda code2: "English")
    monkeypatch.setattr(embedded, "get_subtitle_path",
                        lambda *args, **kwargs: str(media.folder / f"out{kwargs['extension']}"))
    monkeypatch.setattr(embedded, "get_target_folder", lambda path: None)
    monkeypatch.setattr(embedded.settings.general, "use_plex", False)
    monkeypatch.setattr(embedded.settings.general, "use_jellyfin", False)
    return record


def _published(side_effects):
    return [name for name, args, kwargs in side_effects.mock_calls
            if name in ("notify_radarr", "call_external_webhook")]


def _recorded(side_effects):
    return [name for name, args, kwargs in side_effects.mock_calls
            if name in ("store_subtitles_movie", "history_log_movie", "send_notifications_movie")]


def test_extract_embedded_source_writes_the_normal_name_in_the_folder_only(media, side_effects, movie_record,
                                                                           tmp_path_factory):
    directory = tmp_path_factory.mktemp("temporary")

    track = embedded.extract_embedded_source(subtitles_id=1, media_type="movie", directory=str(directory), job_id=5)

    assert track.path == str(directory / "out.srt")
    assert (directory / "out.srt").read_text() == "subtitles"
    assert not (media.folder / "out.srt").exists()
    assert (track.media_type, track.video_path, track.media_id) == ("movie", media.video, 7)
    # Only the job is renamed: nothing is indexed, recorded, notified, refreshed or published.
    assert {name.split(".")[0] for name, args, kwargs in side_effects.mock_calls} == {"database", "jobs_queue"}


def test_keep_extracted_track_copies_to_the_normal_name_then_records_and_publishes(media, side_effects,
                                                                                   movie_record,
                                                                                   tmp_path_factory):
    directory = tmp_path_factory.mktemp("temporary")
    track = embedded.extract_embedded_source(subtitles_id=1, media_type="movie", directory=str(directory), job_id=5)

    kept = embedded.keep_extracted_track(track, job_id=5)

    assert kept == str(media.folder / "out.srt")
    assert (media.folder / "out.srt").read_text() == "subtitles"
    assert _recorded(side_effects) == ["store_subtitles_movie", "history_log_movie", "send_notifications_movie"]
    assert _published(side_effects) == ["notify_radarr", "call_external_webhook"]
    assert side_effects.history_log_movie.call_args.args[0] == 7
    assert side_effects.call_external_webhook.call_args.kwargs["subtitle_path"] == kept


def test_keep_extracted_track_never_replaces_an_existing_file(media, side_effects, movie_record,
                                                              tmp_path_factory):
    (media.folder / "out.srt").write_text("existing")
    directory = tmp_path_factory.mktemp("temporary")
    track = embedded.extract_embedded_source(subtitles_id=1, media_type="movie", directory=str(directory), job_id=5)

    assert embedded.keep_extracted_track(track, job_id=5) is None

    assert (media.folder / "out.srt").read_text() == "existing"
    assert _recorded(side_effects) == []
    assert _published(side_effects) == []


@pytest.mark.parametrize("failing", ["history_log_movie", "send_notifications_movie"])
def test_extraction_is_published_even_if_recording_it_fails(media, side_effects, movie_record, failing):
    getattr(side_effects, failing).side_effect = RuntimeError("down")

    with pytest.raises(RuntimeError):
        embedded.extract_embedded_subtitle(subtitles_id=1, media_type="movie", job_id=5)

    assert (media.folder / "out.srt").exists()
    assert _published(side_effects) == ["notify_radarr", "call_external_webhook"]


def test_extract_embedded_subtitle_records_then_publishes_next_to_the_media(media, side_effects, movie_record):
    path = embedded.extract_embedded_subtitle(subtitles_id=1, media_type="movie", job_id=5)

    assert path == str(media.folder / "out.srt")
    names = [name for name, args, kwargs in side_effects.mock_calls
             if name in ("store_subtitles_movie", "history_log_movie", "send_notifications_movie",
                         "notify_radarr", "call_external_webhook")]
    assert names == ["store_subtitles_movie", "history_log_movie", "send_notifications_movie", "notify_radarr",
                     "call_external_webhook"]
    assert side_effects.jobs_queue.update_job_name.call_args.kwargs["new_job_name"] == f"Extracted {path}"


def test_extract_track_without_overwrite_keeps_an_existing_file(media, side_effects):
    existing = media.folder / "out.srt"
    existing.write_text("existing")

    with pytest.raises(embedded.SubtitlesAlreadyExistError) as raised:
        embedded.extract_track(media.video, 2, lambda extension: str(existing), overwrite=False)

    assert raised.value.path == str(existing)
    assert raised.value.job_name == f"Did not extract embedded subtitles: {existing} already exists"
    assert existing.read_text() == "existing"
    assert media.commands == []
    media.chmod.assert_not_called()


def test_extract_track_without_overwrite_tells_ffmpeg_not_to_overwrite(media, side_effects):
    path = embedded.extract_track(media.video, 2, lambda extension: str(media.folder / f"out.{extension}"),
                                  overwrite=False)

    assert media.commands == [["ffmpeg", "-n", "-v", "error", "-i", media.video,
                               "-map", "0:2", "-c:s", "copy", "-f", "srt", path]]


def test_extract_track_without_overwrite_reports_a_file_created_meanwhile(media, side_effects):
    # The file appears after the check: ffmpeg, told not to overwrite, refuses and exits.
    destination = str(media.folder / "out.srt")
    media.error = subprocess.CalledProcessError(
        1, "ffmpeg", stderr=f"File '{destination}' already exists. Exiting.\n".encode())

    with pytest.raises(embedded.SubtitlesAlreadyExistError) as raised:
        embedded.extract_track(media.video, 2, lambda extension: destination, overwrite=False)

    assert raised.value.path == destination


def test_extract_track_without_overwrite_reports_a_refusal_with_a_success_status(media, side_effects, monkeypatch):
    # ffmpeg 7.1 exits with status 0 when it refuses to overwrite.
    destination = media.folder / "out.srt"

    def run(command, **kwargs):
        destination.write_text("existing")
        return subprocess.CompletedProcess(command, 0, b"", f"File '{destination}' already exists. Exiting.\n".encode())

    monkeypatch.setattr(embedded.subprocess, "run", run)

    with pytest.raises(embedded.SubtitlesAlreadyExistError):
        embedded.extract_track(media.video, 2, lambda extension: str(destination), overwrite=False)

    media.chmod.assert_not_called()


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg is not installed")
def test_real_ffmpeg_never_replaces_a_file_created_after_the_check(tmp_path, monkeypatch):
    source = tmp_path / "source.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:02,500\nHello there\n\n", encoding="utf-8")
    video = tmp_path / "movie.mp4"
    subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-i", str(source), "-c:s", "mov_text",
                    "-metadata:s:s:0", "language=eng", str(video)],
                   check=True)
    monkeypatch.setattr(embedded.container, "FFPROBE_PATH", "ffprobe")
    monkeypatch.setattr(embedded.container, "FFMPEG_PATH", "ffmpeg")
    monkeypatch.setattr(embedded, "get_binary", shutil.which)
    monkeypatch.setattr(embedded, "set_chmod", mock.Mock())
    track = embedded.FFprobeVideoContainer(str(video)).get_subtitles()[0]
    existing = tmp_path / "out.srt"
    existing.write_text("existing")
    # Hide the file from the check, as if it was created between the check and ffmpeg.
    monkeypatch.setattr(embedded.os.path, "lexists", lambda path: False)

    with pytest.raises(embedded.SubtitlesAlreadyExistError):
        embedded.extract_track(str(video), track.index, lambda extension: str(existing), overwrite=False)

    assert existing.read_text() == "existing"


def test_extract_embedded_subtitle_never_replaces_an_existing_file_by_default(media, side_effects, movie_record):
    existing = media.folder / "out.srt"
    existing.write_text("existing")

    with pytest.raises(embedded.SubtitlesAlreadyExistError):
        embedded.extract_embedded_subtitle(subtitles_id=1, media_type="movie", job_id=5)

    assert existing.read_text() == "existing"
    assert _recorded(side_effects) == []
    assert _published(side_effects) == []
    assert side_effects.jobs_queue.update_job_name.call_args.kwargs["new_job_name"] == \
        f"Did not extract embedded subtitles: {existing} already exists"


def test_extract_embedded_subtitle_replaces_an_existing_file_when_allowed(media, side_effects, movie_record):
    existing = media.folder / "out.srt"
    existing.write_text("existing")

    path = embedded.extract_embedded_subtitle(subtitles_id=1, media_type="movie", job_id=5, overwrite=True)

    assert path == str(existing)
    assert existing.read_text() == "subtitles"
    assert media.commands[0][1] == "-y"
    assert _published(side_effects) == ["notify_radarr", "call_external_webhook"]


def test_embedded_subtitle_destination_probes_without_writing(media, side_effects, movie_record):
    media.streams = [_stream("ass")]

    assert embedded.embedded_subtitle_destination(subtitles_id=1, media_type="movie") == str(media.folder / "out.ass")
    assert media.commands == []
    assert side_effects.jobs_queue.mock_calls == []


@pytest.mark.parametrize("record, exception", [
    (None, embedded.SubtitlesNotFoundError),
    (SimpleNamespace(embedded_track_id=None), embedded.NotAnEmbeddedSubtitlesError),
])
def test_embedded_subtitle_destination_rejects_non_embedded_records(media, side_effects, record, exception):
    side_effects.database.execute.return_value.first.return_value = record

    with pytest.raises(exception):
        embedded.embedded_subtitle_destination(subtitles_id=1, media_type="movie")
