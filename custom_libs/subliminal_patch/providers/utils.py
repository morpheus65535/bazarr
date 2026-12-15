from collections import namedtuple
from difflib import SequenceMatcher
import io
import logging
import lzma
import os
import re
import tempfile
from typing import Iterable, Union
import zipfile

from guessit import guessit
import pysubs2
import rarfile
from subliminal.exceptions import ProviderError
from subliminal.subtitle import fix_line_ending
from subliminal.utils import sanitize_release_group
from subliminal_patch.exceptions import MustGetBlacklisted
from subliminal_patch.core import Episode
from subliminal_patch.subtitle import guess_matches

from ._agent_list import FIRST_THOUSAND_OR_SO_USER_AGENTS

USER_AGENTS = FIRST_THOUSAND_OR_SO_USER_AGENTS

logger = logging.getLogger(__name__)


_MatchingSub = namedtuple("_MatchingSub", ("file", "priority", "context"))


def blacklist_on(*exc_types):
    "Raise MustGetBlacklisted if any of the exc_types are raised."

    def decorator(method):
        def wrapper(self, subtitle):
            try:
                return method(self, subtitle)
            except exc_types:
                logger.error("Sending blacklist exception", exc_info=True)
                raise MustGetBlacklisted(subtitle.id, subtitle.media_type)

        return wrapper

    return decorator


def _get_matching_sub(
    sub_names, forced=False, episode=None, episode_title=None, **kwargs
):
    guess_options = {"single_value": True}
    if episode is not None:
        guess_options["type"] = "episode"  # type: ignore

    matching_subs = []

    for sub_name in sub_names:
        if not forced and os.path.splitext(sub_name.lower())[0].endswith("forced"):
            logger.debug("Ignoring forced subtitle: %s", sub_name)
            continue

        # If it's a movie then get the first subtitle
        if episode is None and episode_title is None:
            logger.debug("Movie subtitle found: %s", sub_name)
            matching_subs.append(_MatchingSub(sub_name, 2, "Movie subtitle"))
            break

        guess = guessit(sub_name, options=guess_options)

        matched_episode_num = guess.get("episode")
        if not matched_episode_num:
            logger.debug("No episode number found in file: %s", sub_name)

        if episode_title is not None:
            from_name = _analize_sub_name(sub_name, episode_title)
            if from_name is not None:
                matching_subs.append(from_name)

        if episode == matched_episode_num:
            logger.debug("Episode matched from number: %s", sub_name)
            matching_subs.append(_MatchingSub(sub_name, 2, "Episode number matched"))

    if matching_subs:
        matching_subs.sort(key=lambda x: x.priority, reverse=True)
        logger.debug("Matches: %s", matching_subs)
        return matching_subs[0].file
    else:
        logger.debug("Nothing matched")
        return None


def _analize_sub_name(sub_name: str, title_: str):
    titles = re.split(r"[\s_\.\+]?[.-][\s_\.\+]?", os.path.splitext(sub_name)[0])

    for title in titles:
        title = title.strip()
        ratio = SequenceMatcher(None, title.lower(), title_.lower()).ratio()

        if ratio > 0.85:
            logger.debug(
                "Episode title matched: '%s' -> '%s' [%s]", title, sub_name, ratio
            )

            # Avoid false positives with short titles
            if len(title_) > 4 and ratio >= 0.98:
                return _MatchingSub(sub_name, 3, "Perfect title ratio")

            return _MatchingSub(sub_name, 1, "Normal title ratio")

    logger.debug("No episode title matched from file: %s", sub_name)
    return None


MAX_SUBTITLE_SIZE = 20 * 1024 * 1024
"""Upper bound, in bytes, for a subtitle read from an archive or a compressed payload."""

MAX_ARCHIVE_UNCOMPRESSED_SIZE = 50 * 1024 * 1024
"""
Upper bound, in bytes, for the total declared uncompressed size of a solid archive. Solid
archives must be decompressed through every preceding member to reach a target.
"""


class SubtitleTooLarge(ProviderError):
    """
    Raised when a subtitle extracted from an archive or compressed payload exceeds
    ``MAX_SUBTITLE_SIZE``.
    """


def read_archive_member(archive, name: str, max_size: int = MAX_SUBTITLE_SIZE) -> bytes | None:
    """
    Read one member of a zip or rar archive, refusing to produce more than ``max_size`` bytes.

    The member is streamed with a bounded read, so decompression stops as soon as the cap is
    exceeded and the declared size in the archive header is not trusted.

    :param archive: A ``ZipFile``, ``RarFile`` or any object exposing ``open(name)``. Objects
        without ``open`` fall back to ``read(name)``, whose output is checked after the fact.
    :param name: Member name inside the archive.
    :param max_size: Maximum number of bytes accepted.
    :return: The member content, or ``None`` when the fallback reader returns nothing.
    :raises SubtitleTooLarge: If the member decompresses to more than ``max_size`` bytes.
    """
    if not hasattr(archive, "open"):
        data = archive.read(name)
        if data is not None and len(data) > max_size:
            raise SubtitleTooLarge(f"Archive member {name!r} exceeds {max_size} bytes")
        return data

    with archive.open(name) as member:
        data = member.read(max_size + 1)

    if len(data) > max_size:
        raise SubtitleTooLarge(f"Archive member {name!r} exceeds {max_size} bytes")
    return data


def decompress_xz_capped(data: bytes, max_size: int = MAX_SUBTITLE_SIZE) -> bytes:
    """
    Decompress an xz payload, refusing to produce more than ``max_size`` bytes.

    Concatenated xz streams are accepted, matching the behaviour of ``lzma.decompress``.

    :param data: Raw xz-compressed bytes.
    :param max_size: Maximum number of decompressed bytes accepted.
    :return: The decompressed content.
    :raises SubtitleTooLarge: If the decompressed output exceeds ``max_size`` bytes.
    :raises lzma.LZMAError: If the data is not valid xz or ends before the end of a stream.
    """
    chunks: list[bytes] = []
    total = 0
    remaining = data

    while True:
        decompressor = lzma.LZMADecompressor()
        part = decompressor.decompress(remaining, max_length=max_size - total + 1)
        total += len(part)
        if total > max_size:
            raise SubtitleTooLarge(f"Decompressed xz payload exceeds {max_size} bytes")
        chunks.append(part)

        if not decompressor.eof:
            raise lzma.LZMAError("Compressed data ended before the end-of-stream marker")

        remaining = decompressor.unused_data
        if not remaining:
            break

    return b"".join(chunks)


def _open_seven_zip(data: bytes):
    """
    Open a 7z archive held in memory, importing py7zr only when a 7z archive is actually read.

    :param data: Raw 7z archive bytes.
    :return: A read-mode ``py7zr.SevenZipFile`` over ``data``.
    """
    from py7zr import SevenZipFile

    return SevenZipFile(io.BytesIO(data), mode="r")


def is_7z_archive(stream) -> bool:
    """
    Check whether a stream holds a 7z archive, importing py7zr only when called.

    :param stream: A binary file object positioned anywhere; it is rewound before checking.
    :return: ``True`` if the stream starts with a valid 7z signature.
    """
    from py7zr import is_7zfile

    stream.seek(0)
    return is_7zfile(stream)


class SevenZipArchive(object):
    """
    Read-only view over a 7z archive that bounds decompression.

    py7zr's ``readall()`` inflates every member at construction time, which an archive
    with a large declared size can use to exhaust memory. This class instead checks the
    declared sizes up front and inflates one member at a time on demand.
    """

    def __init__(self, stream_or_bytes):
        if isinstance(stream_or_bytes, (bytes, bytearray)):
            data = bytes(stream_or_bytes)
        else:
            stream_or_bytes.seek(0)
            data = stream_or_bytes.read()
        self._data = data

        with _open_seven_zip(data) as archive:
            entries = [entry for entry in archive.list() if not entry.is_directory]

        total = sum(entry.uncompressed for entry in entries)
        if total > MAX_ARCHIVE_UNCOMPRESSED_SIZE:
            raise SubtitleTooLarge(
                f"7z archive declares {total} uncompressed bytes, above {MAX_ARCHIVE_UNCOMPRESSED_SIZE}"
            )
        self._sizes = {entry.filename: entry.uncompressed for entry in entries}

    def namelist(self):
        return list(self._sizes.keys())

    def read(self, name):
        """
        Return the content of one member, or ``None`` if the member does not exist.

        :raises SubtitleTooLarge: If the member's declared or actual size exceeds the subtitle cap.
        """
        size = self._sizes.get(name)
        if size is None:
            return None
        if size > MAX_SUBTITLE_SIZE:
            raise SubtitleTooLarge(f"7z member {name!r} declares {size} bytes")

        # A fresh reader per member keeps py7zr's internal state from leaking between calls.
        with _open_seven_zip(self._data) as archive:
            extracted = archive.read([name])
        if not extracted:
            return None
        bio = next(iter(extracted.values()))
        content = bio.getvalue()
        if len(content) > MAX_SUBTITLE_SIZE:
            raise SubtitleTooLarge(f"7z member {name!r} exceeds {MAX_SUBTITLE_SIZE} bytes")
        return content

    def close(self):
        self._data = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()


def get_subtitle_from_archive(
    archive, forced=False, episode=None, get_first_subtitle=False, **kwargs
):
    "Get subtitle from Rarfile/Zipfile object. Return None if nothing is found."
    subs_in_archive = [
        name
        for name in archive.namelist()
        if name.endswith((".srt", ".sub", ".ssa", ".ass"))
    ]

    if not subs_in_archive:
        logger.info("No subtitles found in archive")
        return None

    logger.debug("Subtitles in archive: %s", subs_in_archive)

    if len(subs_in_archive) == 1 or get_first_subtitle:
        logger.debug("Getting first subtitle in archive: %s", subs_in_archive)
        return fix_line_ending(read_archive_member(archive, subs_in_archive[0]))

    matching_sub = _get_matching_sub(subs_in_archive, forced, episode, **kwargs)

    if matching_sub is not None:
        logger.info("Using %s from archive", matching_sub)
        return fix_line_ending(read_archive_member(archive, matching_sub))

    logger.debug("No subtitle found in archive")
    return None


def is_episode(content):
    return "episode" in guessit(content, {"type": "episode"})


_ENCS = ("utf-8", "ascii", "iso-8859-1", "iso-8859-2", "iso-8859-5", "cp1252")


def _zip_from_subtitle_file(content):
    with tempfile.NamedTemporaryFile(prefix="spsub", suffix=".srt") as tmp_f:
        tmp_f.write(content)
        sub = None
        for enc in _ENCS:
            try:
                logger.debug("Trying %s encoding", enc)
                sub = pysubs2.load(tmp_f.name, encoding=enc)
            except Exception as error:
                logger.debug("%s: %s", type(error).__name__, error)
                continue
            else:
                break

        if sub is not None:
            logger.debug("Identified subtitle file: %s", sub)
            zip_obj = zipfile.ZipFile(io.BytesIO(), mode="x")
            zip_obj.write(tmp_f.name, os.path.basename(tmp_f.name))
            return zip_obj

        logger.debug("Couldn't load subtitle file")
        return None


def get_archive_from_bytes(content: bytes):
    """Get RarFile/ZipFile object from bytes. A ZipFile instance will be returned
    if a subtitle-like stream is found. Return None if something else is found."""
    archive_stream = io.BytesIO(content)

    if rarfile.is_rarfile(archive_stream):
        logger.debug("Identified rar archive")
        return rarfile.RarFile(archive_stream)
    elif zipfile.is_zipfile(archive_stream):
        logger.debug("Identified zip archive")
        return zipfile.ZipFile(archive_stream)

    logger.debug("No compression format found. Trying with subtitle-like files")
    return _zip_from_subtitle_file(content)


def update_matches(
    matches,
    video,
    release_info: Union[str, Iterable[str]],
    split="\n",
    **guessit_options,
):
    """Update matches set from release info string or Iterable.

    Use the split parameter to iterate over the set delimiter; set None to avoid split.
    """

    guessit_options["type"] = "episode" if isinstance(video, Episode) else "movie"

    logger.debug("Guessit options to update matches: %s", guessit_options)

    if isinstance(release_info, str):
        release_info = release_info.split(split)

    sanitized_video_release_group = sanitize_release_group(video.release_group)

    for release in release_info:
        for release_split in release.split(split):
            sanitized_release_info = sanitize_release_group(release_split.strip())
            logger.debug("Updating matches from sanitized release info: %s", sanitized_release_info)
            matches |= guess_matches(
                video, guessit(sanitized_release_info, guessit_options)
            )
            if ("release_group" not in matches and sanitized_video_release_group and
                    re.search(f"\\b({re.escape(sanitized_video_release_group)})\\b", sanitized_release_info)):
                matches.add("release_group")
            logger.debug("New matches: %s", matches)

    return matches
