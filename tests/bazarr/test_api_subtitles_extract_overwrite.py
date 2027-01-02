# -*- coding: utf-8 -*-
"""
Tests for PATCH /api/subtitles: extracting an embedded track (alone or before translating it) never replaces an
existing subtitles file unless the client confirmed it with ``overwrite=True``.
"""
from types import SimpleNamespace
from unittest import mock

import pytest

from subtitles.embedded import EmbeddedSubtitlesExtractionError


@pytest.fixture
def movie(tmp_path):
    """Stand in for the movie metadata query, the path mappings and the queued jobs of the PATCH handler."""
    metadata = SimpleNamespace(path=str(tmp_path / "movie.mkv"), imdbId=None, tmdbId=None)
    database = mock.MagicMock()
    database.execute.return_value.first.return_value = metadata
    identity = lambda path: path
    mappings = mock.MagicMock(path_replace=identity, path_replace_movie=identity, path_replace_reverse=identity,
                              path_replace_reverse_movie=identity)
    destination = tmp_path / "movie.en.srt"
    with mock.patch("api.subtitles.subtitles.database", database), \
            mock.patch("api.subtitles.subtitles.path_mappings", mappings), \
            mock.patch("api.subtitles.subtitles.embedded_subtitle_destination",
                       return_value=str(destination)) as find_destination, \
            mock.patch("api.subtitles.subtitles.extract_embedded_subtitle") as extract, \
            mock.patch("api.subtitles.subtitles.extract_and_translate_embedded") as extract_and_translate, \
            mock.patch("api.subtitles.subtitles.get_subtitles", return_value=[]), \
            mock.patch("api.subtitles.subtitles.resolve_translation_source", return_value=("en", 3)):
        yield SimpleNamespace(destination=destination, find_destination=find_destination, extract=extract,
                              extract_and_translate=extract_and_translate)


def _patch(api_client, api_key, action, overwrite=None):
    data = {"action": action, "language": "en" if action == "extract" else "fr", "type": "movie", "id": "7",
            "subtitles_id": "3"}
    if overwrite is not None:
        data["overwrite"] = overwrite
    return api_client.patch("/api/subtitles", data=data, headers={"X-API-KEY": api_key})


def _queued(movie, action):
    return movie.extract if action == "extract" else movie.extract_and_translate


@pytest.mark.parametrize("action", ["extract", "translate"])
def test_existing_destination_is_reported_without_queuing(api_client, api_key, movie, action):
    movie.destination.write_text("existing")

    response = _patch(api_client, api_key, action)

    assert response.status_code == 412
    assert response.get_json() == {"code": "subtitles_exist", "message": "movie.en.srt already exists",
                                   "name": "movie.en.srt", "path": str(movie.destination)}
    movie.find_destination.assert_called_once_with(3, "movie")
    _queued(movie, action).assert_not_called()
    assert movie.destination.read_text() == "existing"


@pytest.mark.parametrize("action", ["extract", "translate"])
def test_overwrite_queues_the_job_allowed_to_replace(api_client, api_key, movie, action):
    movie.destination.write_text("existing")

    response = _patch(api_client, api_key, action, overwrite="True")

    assert response.status_code == 204
    movie.find_destination.assert_not_called()
    assert _queued(movie, action).call_args.kwargs["overwrite"] is True


@pytest.mark.parametrize("action", ["extract", "translate"])
def test_free_destination_queues_a_job_not_allowed_to_replace(api_client, api_key, movie, action):
    # The file can appear before the job runs: the job is still told not to replace it.
    response = _patch(api_client, api_key, action)

    assert response.status_code == 204
    assert _queued(movie, action).call_args.kwargs["overwrite"] is False


@pytest.mark.parametrize("action", ["extract", "translate"])
@pytest.mark.parametrize("error", [EmbeddedSubtitlesExtractionError("bitmap"), OSError("missing video")])
def test_unknown_destination_leaves_the_failure_to_the_job(api_client, api_key, movie, action, error):
    movie.find_destination.side_effect = error

    response = _patch(api_client, api_key, action)

    assert response.status_code == 204
    assert _queued(movie, action).call_args.kwargs["overwrite"] is False
