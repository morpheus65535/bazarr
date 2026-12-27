# -*- coding: utf-8 -*-
"""
Tests for the verified download of external binaries in utilities/binaries.py.

requests.get is replaced with a fake response, and every destination lives in tmp_path, so
no network access is needed and the repository bin directory is never touched.
"""
import hashlib
import os
import stat
import sys
from unittest import mock

import pytest
import requests

from utilities import binaries

CONTENT = b'fake-ffprobe-binary-content'
CONTENT_MD5 = hashlib.md5(CONTENT).hexdigest()


class _FakeResponse:
    def __init__(self, body: bytes, status_code: int = 200):
        self._body = body
        self.status_code = status_code

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f'{self.status_code} Error')

    def iter_content(self, chunk_size=1):
        for start in range(0, len(self._body), chunk_size):
            yield self._body[start:start + chunk_size]


def _patch_get(monkeypatch, response=None, error=None):
    get = mock.Mock(return_value=response, side_effect=error)
    monkeypatch.setattr(binaries.requests, 'get', get)
    return get


def _leftover_files(directory) -> list[str]:
    return [name for name in os.listdir(directory) if name.endswith('.part')]


def test_verified_download_is_installed_with_timeout(tmp_path, monkeypatch):
    get = _patch_get(monkeypatch, _FakeResponse(CONTENT))
    destination = str(tmp_path / 'ffprobe')

    binaries._download_binary('https://example.test/ffprobe', destination, CONTENT_MD5, make_executable=True)

    with open(destination, 'rb') as installed:
        assert installed.read() == CONTENT
    get.assert_called_once_with('https://example.test/ffprobe', stream=True, timeout=binaries.BINARY_DOWNLOAD_TIMEOUT)
    assert _leftover_files(tmp_path) == []


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX permissions only')
def test_executable_bit_is_set_only_when_requested(tmp_path, monkeypatch):
    _patch_get(monkeypatch, _FakeResponse(CONTENT))
    executable = str(tmp_path / 'executable')
    data_file = str(tmp_path / 'data')

    binaries._download_binary('https://example.test/a', executable, CONTENT_MD5, make_executable=True)
    _patch_get(monkeypatch, _FakeResponse(CONTENT))
    binaries._download_binary('https://example.test/b', data_file, CONTENT_MD5, make_executable=False)

    assert os.stat(executable).st_mode & stat.S_IXUSR
    assert not os.stat(data_file).st_mode & stat.S_IXUSR


def test_http_error_page_is_never_saved_as_binary(tmp_path, monkeypatch):
    _patch_get(monkeypatch, _FakeResponse(b'<html>Not Found</html>', status_code=404))
    destination = str(tmp_path / 'ffprobe')

    with pytest.raises(requests.HTTPError):
        binaries._download_binary('https://example.test/missing', destination, CONTENT_MD5, make_executable=True)

    assert not os.path.exists(destination)
    assert _leftover_files(tmp_path) == []


def test_checksum_mismatch_is_rejected_and_existing_binary_kept(tmp_path, monkeypatch):
    destination = tmp_path / 'ffprobe'
    destination.write_bytes(b'previous-good-binary')
    _patch_get(monkeypatch, _FakeResponse(b'tampered-payload'))

    with pytest.raises(ValueError, match='checksum mismatch'):
        binaries._download_binary('https://example.test/ffprobe', str(destination), CONTENT_MD5,
                                  make_executable=True)

    assert destination.read_bytes() == b'previous-good-binary'
    assert _leftover_files(tmp_path) == []


def test_connection_failure_removes_temporary_file(tmp_path, monkeypatch):
    _patch_get(monkeypatch, error=requests.ConnectionError('connection reset'))
    destination = str(tmp_path / 'ffprobe')

    with pytest.raises(requests.ConnectionError):
        binaries._download_binary('https://example.test/ffprobe', destination, CONTENT_MD5, make_executable=True)

    assert not os.path.exists(destination)
    assert _leftover_files(tmp_path) == []


def test_cached_digest_is_refreshed_after_replacement(tmp_path, monkeypatch):
    destination = tmp_path / 'ffprobe'
    destination.write_bytes(b'old-binary')
    # Populate the digest cache with the old file, as get_binary does on its existence check.
    assert binaries._md5(str(destination)) == hashlib.md5(b'old-binary').hexdigest()
    _patch_get(monkeypatch, _FakeResponse(CONTENT))

    binaries._download_binary('https://example.test/ffprobe', str(destination), CONTENT_MD5,
                              make_executable=True)

    assert binaries._md5(str(destination)) == CONTENT_MD5
