# -*- coding: utf-8 -*-
import os
from unittest import mock

import pytest
from dogpile.cache import make_region
from dogpile.cache.api import NO_VALUE
from dogpile.cache.region import register_backend as register_cache_backend

from subliminal.cache import sha1_key_mangler
from subliminal_patch.providers import whisperai
from subliminal_patch.providers.whisperai import WhisperAIProvider


def _configure(app_cache_dir):
    register_cache_backend("subzero.cache.file", "subzero.cache_backends.file", "SZFileBackend")
    return make_region(key_mangler=sha1_key_mangler).configure(
        "subzero.cache.file",
        expiration_time=30 * 24 * 3600,
        arguments={"appname": "sz_cache", "app_cache_dir": str(app_cache_dir)},
        replace_existing_backend=True,
    )


@pytest.fixture
def region(tmp_path, monkeypatch):
    """A real subzero file region in a temporary directory, used in place of the global one."""
    configured = _configure(tmp_path)
    monkeypatch.setattr(whisperai, "subliminal_cache_region", configured)
    return configured


def _provider():
    provider = WhisperAIProvider(
        endpoint="http://localhost:9000",
        response=1,
        timeout=1,
        ffmpeg_path=os.path.join("opt", "bazarr", "bin", "ffmpeg"),
        ffprobe_path=os.path.join("opt", "bazarr", "bin", "ffprobe"),
        pass_video_name=False,
        loglevel="INFO",
    )
    provider.session = mock.Mock()
    return provider


def _response(language_code, detected_language):
    response = mock.Mock()
    response.json.return_value = {"language_code": language_code, "detected_language": detected_language}
    return response


@pytest.fixture
def media(tmp_path):
    path = tmp_path / "Show.S01E01.mkv"
    path.write_bytes(b"first version")
    return str(path)


def test_detection_is_stored_and_reused_by_a_new_instance(region, media):
    first = _provider()
    first.session.post.return_value = _response("en", "English")

    with mock.patch.object(first, "encode_audio_stream", return_value=b"audio") as encode:
        assert first.detect_language(media).alpha3 == "eng"

    assert encode.call_count == 1

    # A new provider instance, as after a pool is rebuilt or Bazarr restarts.
    second = _provider()
    with mock.patch.object(second, "encode_audio_stream", return_value=b"audio") as encode:
        assert second.detect_language(media).alpha3 == "eng"

    encode.assert_not_called()
    second.session.post.assert_not_called()


def test_detection_survives_a_fresh_region_on_the_same_directory(region, media, tmp_path):
    provider = _provider()
    provider.session.post.return_value = _response("en", "English")
    with mock.patch.object(provider, "encode_audio_stream", return_value=b"audio"):
        provider.detect_language(media)

    # Reopen the region from disk, as a restarted process would.
    restarted = _configure(tmp_path)
    key = WhisperAIProvider._detection_key(media)
    assert restarted.get(key) is not NO_VALUE


def test_changed_file_is_detected_again(region, media):
    provider = _provider()
    provider.session.post.return_value = _response("en", "English")
    with mock.patch.object(provider, "encode_audio_stream", return_value=b"audio"):
        provider.detect_language(media)

    with open(media, "wb") as handle:
        handle.write(b"a second, longer version of the file")

    provider.session.post.return_value = _response("pl", "Polish")
    with mock.patch.object(provider, "encode_audio_stream", return_value=b"audio") as encode:
        assert provider.detect_language(media).alpha3 == "pol"

    encode.assert_called_once()


def test_undetermined_language_is_not_stored(region, media):
    provider = _provider()
    provider.session.post.return_value = _response("und", "Undefined")
    with mock.patch.object(provider, "encode_audio_stream", return_value=b"audio"):
        assert provider.detect_language(media) is None

    assert region.get(WhisperAIProvider._detection_key(media)) is NO_VALUE


def test_failed_encoding_is_not_stored(region, media):
    provider = _provider()
    with mock.patch.object(provider, "encode_audio_stream", return_value=None):
        assert provider.detect_language(media) is None

    provider.session.post.assert_not_called()
    assert region.get(WhisperAIProvider._detection_key(media)) is NO_VALUE


def test_remote_path_bypasses_the_region(region):
    provider = _provider()
    provider.session.post.return_value = _response("en", "English")
    url = "https://example.invalid/stream.mkv"

    with mock.patch.object(provider, "encode_audio_stream", return_value=b"audio"):
        assert provider.detect_language(url).alpha3 == "eng"

    assert region.get(WhisperAIProvider._detection_key(url)) is NO_VALUE


def test_unreadable_stored_detection_is_detected_again(region, media):
    provider = _provider()
    provider.session.post.return_value = _response("en", "English")
    with mock.patch.object(provider, "encode_audio_stream", return_value=b"audio"):
        provider.detect_language(media)

    # Damage the stored element on disk. The backend drops it, and detection runs again.
    backend = region.backend
    element = backend._cache._key_to_filename(backend._cache._encode_key(
        sha1_key_mangler(WhisperAIProvider._detection_key(media))))
    with open(element, "wb") as handle:
        handle.write(b"\x80\x63.")

    with mock.patch.object(provider, "encode_audio_stream", return_value=b"audio") as encode:
        assert provider.detect_language(media).alpha3 == "eng"

    encode.assert_called_once()
