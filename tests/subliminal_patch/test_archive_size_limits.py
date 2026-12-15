# -*- coding: utf-8 -*-

import io
import lzma
import zipfile

import pytest

from subliminal_patch.providers.utils import (
    MAX_SUBTITLE_SIZE,
    SubtitleTooLarge,
    decompress_xz_capped,
    get_subtitle_from_archive,
    read_archive_member,
)


def _zip_with(name: str, content: bytes) -> zipfile.ZipFile:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(name, content)
    buf.seek(0)
    return zipfile.ZipFile(buf)


def _zip_bomb(name: str, size: int) -> zipfile.ZipFile:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        with zf.open(name, "w", force_zip64=True) as member:
            chunk = b"\0" * (1 << 20)
            for _ in range(size >> 20):
                member.write(chunk)
    buf.seek(0)
    return zipfile.ZipFile(buf)


def _xz_bomb(size: int) -> bytes:
    compressor = lzma.LZMACompressor(format=lzma.FORMAT_XZ, preset=9)
    chunk = b"\0" * (1 << 20)
    parts = [compressor.compress(chunk) for _ in range(size >> 20)]
    parts.append(compressor.flush())
    return b"".join(parts)


def test_read_archive_member_returns_small_content():
    archive = _zip_with("sub.srt", b"1\n00:00:01,000 --> 00:00:02,000\nhello\n")
    assert read_archive_member(archive, "sub.srt") == (
        b"1\n00:00:01,000 --> 00:00:02,000\nhello\n"
    )


def test_read_archive_member_rejects_zip_bomb_member():
    archive = _zip_bomb("bomb.srt", 30 * 1024 * 1024)
    with pytest.raises(SubtitleTooLarge):
        read_archive_member(archive, "bomb.srt")


def test_read_archive_member_accepts_content_at_the_cap():
    archive = _zip_with("edge.srt", b"x" * 100)
    assert read_archive_member(archive, "edge.srt", max_size=100) == b"x" * 100


def test_read_archive_member_rejects_content_over_custom_cap():
    archive = _zip_with("edge.srt", b"x" * 101)
    with pytest.raises(SubtitleTooLarge):
        read_archive_member(archive, "edge.srt", max_size=100)


def test_read_archive_member_fallback_for_reader_without_open():
    class ReadOnlyArchive:
        def __init__(self, payload: bytes):
            self.payload = payload

        def read(self, name: str) -> bytes:
            return self.payload

    assert read_archive_member(ReadOnlyArchive(b"ok"), "a.srt") == b"ok"

    with pytest.raises(SubtitleTooLarge):
        read_archive_member(ReadOnlyArchive(b"x" * 11), "a.srt", max_size=10)


def test_get_subtitle_from_archive_rejects_zip_bomb():
    archive = _zip_bomb("bomb.srt", 30 * 1024 * 1024)
    with pytest.raises(SubtitleTooLarge):
        get_subtitle_from_archive(archive)


def test_decompress_xz_capped_round_trip():
    payload = b"1\n00:00:01,000 --> 00:00:02,000\nhello\n"
    assert decompress_xz_capped(lzma.compress(payload, format=lzma.FORMAT_XZ)) == payload


def test_decompress_xz_capped_accepts_concatenated_streams():
    first = lzma.compress(b"part one ", format=lzma.FORMAT_XZ)
    second = lzma.compress(b"part two", format=lzma.FORMAT_XZ)
    assert decompress_xz_capped(first + second) == b"part one part two"


def test_decompress_xz_capped_rejects_bomb():
    bomb = _xz_bomb(30 * 1024 * 1024)
    assert len(bomb) < 1024 * 1024
    with pytest.raises(SubtitleTooLarge):
        decompress_xz_capped(bomb)


def test_decompress_xz_capped_rejects_truncated_stream():
    data = lzma.compress(b"hello world" * 100, format=lzma.FORMAT_XZ)
    with pytest.raises(lzma.LZMAError):
        decompress_xz_capped(data[: len(data) // 2])


def test_default_cap_is_bounded():
    assert 0 < MAX_SUBTITLE_SIZE <= 64 * 1024 * 1024
