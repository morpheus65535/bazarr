import hashlib
import os
from pathlib import Path
import subprocess
import sys

import pytest
from subliminal import utils
from subliminal_patch import core


SIZE = 11 * 1024 * 1024
OPENSUBTITLES_HASH = '0000000000b00000'
OTHER_HASHES = {
    'thesubdb': hashlib.md5(bytes(128 * 1024)).hexdigest(),
    'napiprojekt': hashlib.md5(bytes(10 * 1024 * 1024)).hexdigest(),
    'shooter': ';'.join([hashlib.md5(bytes(4096)).hexdigest()] * 4),
}


@pytest.fixture
def video_path(tmp_path, monkeypatch):
    config_dir = tmp_path / 'config'
    config_dir.mkdir()
    monkeypatch.setenv('BAZARR_ROOT', str(config_dir))
    path = tmp_path / 'Taxi.Driver.1976.1080p.mkv'
    with path.open('wb') as video:
        video.truncate(SIZE)
    return path


def forbid_media_open(*_args, **_kwargs):
    pytest.fail('the search reopened a video whose hash was already cached')


def test_scan_reuses_hashes_for_different_providers(video_path, monkeypatch):
    scanned = core.scan_video(str(video_path), providers=['opensubtitlescom', *OTHER_HASHES])
    assert scanned.hashes == {'opensubtitlescom': OPENSUBTITLES_HASH, **OTHER_HASHES}
    monkeypatch.setattr(utils, 'open', forbid_media_open, raising=False)
    scanned = core.scan_video(str(video_path), providers=['bsplayer', 'napisy24', *OTHER_HASHES])
    assert scanned.hashes == {'bsplayer': OPENSUBTITLES_HASH, 'napisy24': OPENSUBTITLES_HASH, **OTHER_HASHES}


def test_hash_survives_process_restart(video_path):
    assert core.scan_video(str(video_path), providers=['opensubtitlescom']).hashes == {
        'opensubtitlescom': OPENSUBTITLES_HASH,
    }
    code = """
import sys
import bazarr.app.libs
from subliminal import utils
from subliminal_patch import core

def forbid_media_open(*args, **kwargs):
    raise AssertionError('the new process reopened a cached video')

utils.open = forbid_media_open
assert core.scan_video(sys.argv[1], providers=['opensubtitlescom']).hashes == {
    'opensubtitlescom': sys.argv[2],
}
"""
    subprocess.run(
        [sys.executable, '-c', code, str(video_path), OPENSUBTITLES_HASH],
        cwd=Path(__file__).resolve().parents[2], check=True,
    )


def test_replacement_with_same_size_and_mtime_is_rehashed(video_path):
    assert core.scan_video(str(video_path), providers=['opensubtitlescom']).hashes == {
        'opensubtitlescom': OPENSUBTITLES_HASH,
    }
    previous = video_path.stat()
    replacement = video_path.with_suffix('.new')
    with replacement.open('wb') as video:
        video.write(b'\x01')
        video.truncate(SIZE)
    os.utime(replacement, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    replacement.replace(video_path)
    assert core.scan_video(str(video_path), providers=['opensubtitlescom']).hashes == {
        'opensubtitlescom': '0000000000b00001',
    }


def test_skip_hashing_still_bypasses_file_reads(video_path, monkeypatch):
    monkeypatch.setattr(utils, 'open', forbid_media_open, raising=False)
    video = core.scan_video(str(video_path), providers=['opensubtitlescom'], skip_hashing=True)
    assert video.hashes == {}


def test_unusable_cache_does_not_prevent_hashing(video_path, monkeypatch):
    monkeypatch.setenv('BAZARR_ROOT', str(video_path.parent / 'missing' / 'config'))
    assert core.scan_video(str(video_path), providers=['opensubtitlescom']).hashes == {
        'opensubtitlescom': OPENSUBTITLES_HASH,
    }


def test_failed_hash_read_is_retried(video_path, monkeypatch):
    def fail_open(*_args, **_kwargs):
        raise PermissionError('temporary media read failure')

    with monkeypatch.context() as temporary:
        temporary.setattr(utils, 'open', fail_open, raising=False)
        with pytest.raises(PermissionError, match='temporary media read failure'):
            core.scan_video(str(video_path), providers=['opensubtitlescom'])
    assert core.scan_video(str(video_path), providers=['opensubtitlescom']).hashes == {
        'opensubtitlescom': OPENSUBTITLES_HASH,
    }
