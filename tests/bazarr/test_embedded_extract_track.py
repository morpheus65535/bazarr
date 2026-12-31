"""Tests of the side-effect free track extraction and of the job names reported by its caller."""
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


def _missing_video(media):
    media.video = str(media.folder / "missing.mkv")


def _unknown_track(media):
    media.streams = []


def _bitmap_track(media):
    media.streams = [_stream("hdmv_pgs_subtitle")]


def _unsupported_codec(media):
    media.streams = [_stream("mov_text")]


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
     "Failed to extract an unsupported embedded subtitles codec mov_text"),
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
