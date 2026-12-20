# -*- coding: utf-8 -*-

import copy
import functools
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from datetime import timedelta
from typing import List

from babelfish import language_converters
from fese import container
from fese import FFprobeSubtitleStream
from fese import FFprobeVideoContainer
from fese import tags
from fese.exceptions import ExtractionError
from fese.exceptions import InvalidSource, LanguageNotFound, UnsupportedCodec
from subliminal_patch.core import Episode
from subliminal_patch.core import Movie
from subliminal_patch.providers import Provider
from subliminal_patch.providers.utils import blacklist_on
from subliminal_patch.subtitle import Subtitle
from subzero.language import Language

logger = logging.getLogger(__name__)

# Replace Babelfish's Language with Subzero's Language
tags.Language = Language

# A subtitle track is considered complete when its last timestamp covers at least
# this fraction of the container duration.
_SUBTITLE_DURATION_TOLERANCE = 0.8


class EmbeddedSubtitle(Subtitle):
    provider_name = "embeddedsubtitles"
    hash_verifiable = False
    hearing_impaired_verifiable = True

    def __init__(self, stream, container, matches, media_type):
        super().__init__(stream.language, stream.disposition.hearing_impaired)
        if stream.disposition.forced:
            self.language = Language.rebuild(stream.language, forced=True)

        self.stream: FFprobeSubtitleStream = stream
        self.container: FFprobeVideoContainer = container
        self.forced = stream.disposition.forced
        self.page_link = self.container.path
        self.release_info = _get_pretty_release_name(stream, container)
        self.extra_release_info = _get_extra_release_info(stream)
        self.media_type = media_type
        self.matches = matches or set()

    def get_matches(self, video):
        if self.language.hi:
            self.matches.add("hearing_impaired")

        self.matches.add("hash")

        return self.matches

    @property
    def id(self):
        return f"{self.container.path}_{self.stream.index}"


_ALLOWED_CODECS = ("ass", "subrip", "webvtt", "mov_text")
_CHINESE_CANTONESE = Language("zho", "HK")
_CHINESE_CANTONESE_IETF_MARKERS = ("zh-hk", "zh-mo", "yue")
_CHINESE_TRADITIONAL_IETF_MARKERS = ("zh-hant", "zh-tw", "hant")
_CHINESE_SIMPLIFIED_IETF_MARKERS = ("zh-hans", "zh-cn", "zh-sg", "hans")
_CHINESE_CANTONESE_TITLE_MARKERS = (
    "hong kong",
    "cantonese",
    "粵",
    "粤",
)
_CHINESE_TRADITIONAL_TITLE_MARKERS = (
    "zh-tw",
    "zht",
    "zh-hant",
    "zhhant",
    "hant",
    "big5",
    "traditional",
    "繁體",
    "繁体",
)
_CHINESE_SIMPLIFIED_TITLE_MARKERS = (
    "zh-cn",
    "zhs",
    "zh-hans",
    "zhhans",
    "hans",
    "simplified",
    "簡體",
    "简体",
)


class EmbeddedSubtitlesProvider(Provider):
    provider_name = "embeddedsubtitles"

    languages = {
        Language("por", "BR"),
        Language("spa", "MX"),
        Language("zho", "TW"),
        _CHINESE_CANTONESE,
    } | {
        Language.fromalpha2(l) for l in language_converters["alpha2"].codes
    }
    languages.update(set(Language.rebuild(lang, hi=True) for lang in languages))
    languages.update(set(Language.rebuild(lang, forced=True) for lang in languages))

    video_types = (Episode, Movie)
    subtitle_class = EmbeddedSubtitle
    _blacklist = set()

    def __init__(
        self,
        included_codecs=None,
        cache_dir=None,
        ffprobe_path=None,
        ffmpeg_path=None,
        hi_fallback=False,
        timeout=600,
        unknown_as_fallback=False,
        fallback_lang="en",
        mediainfo_path=None,
    ):
        self._included_codecs = set(included_codecs or _ALLOWED_CODECS)

        for codec in self._included_codecs:
            if codec not in _ALLOWED_CODECS:
                logger.warning("Unallowed codec: %s", codec)

        self._cache_dir = os.path.join(
            cache_dir or tempfile.gettempdir(), self.__class__.__name__.lower()
        )
        self._hi_fallback = hi_fallback
        self._unknown_as_fallback = unknown_as_fallback
        self._fallback_lang = fallback_lang
        self._cached_paths = {}
        self._timeout = int(timeout)
        self._mediainfo_path = mediainfo_path

        container.FFPROBE_PATH = ffprobe_path or container.FFPROBE_PATH
        container.FFMPEG_PATH = ffmpeg_path or container.FFMPEG_PATH

        if logger.getEffectiveLevel() == logging.DEBUG:
            container.FF_LOG_LEVEL = "warning"
        else:
            # Default is True
            container.FFMPEG_STATS = False

        tags.LANGUAGE_FALLBACK = (
            self._fallback_lang
            if self._unknown_as_fallback and self._fallback_lang
            else None
        )
        logger.debug("Language fallback set: %s", tags.LANGUAGE_FALLBACK)

    def initialize(self):
        os.makedirs(self._cache_dir, exist_ok=True)

    def terminate(self):
        # Remove leftovers
        shutil.rmtree(self._cache_dir, ignore_errors=True)

    def query(self, path: str, languages, media_type, indexed=None):
        video = _from_index(path, indexed) or _get_memoized_video_container(path)

        try:
            streams = list(_filter_subtitles(video.get_subtitles()))
        except InvalidSource as error:
            logger.error("Error trying to get subtitles for %s: %s", video, error)

            self._blacklist.add(path)
            streams = []

        if self._mediainfo_path:
            _enrich_languages_with_mediainfo(streams, path, self._mediainfo_path)

        _rebuild_langs(streams)

        streams = _discard_possible_incomplete_subtitles(streams)

        if not streams:
            logger.debug("No subtitles found for container: %s", video)

        if self._hi_fallback:
            _check_hi_fallback(streams, languages)

        only_forced = all(lang.forced for lang in languages)
        also_forced = any(lang.forced for lang in languages)

        allowed_streams = []

        for stream in streams:
            if stream.codec_name not in self._included_codecs:
                logger.debug("Ignoring codec %s [%s]", stream, self._included_codecs)
                continue

            if stream.language not in languages:
                logger.debug("%r not in %r", stream.language, languages)
                continue

            disposition = stream.disposition

            if only_forced and not disposition.forced:
                continue

            if (
                disposition.generic
                or disposition.hearing_impaired
                or (disposition.forced and also_forced)
            ):
                logger.debug("Appending subtitle: %s", stream)
                allowed_streams.append(stream)
            else:
                logger.debug("Ignoring unwanted subtitle: %s", stream)

        logger.debug("Cache info: %s", _get_memoized_video_container.cache_info())

        return [
            EmbeddedSubtitle(stream, video, {"hash"}, media_type)
            for stream in allowed_streams
        ]

    def list_subtitles(self, video, languages):
        if not self._is_path_valid(video.original_path):
            logger.debug("Ignoring video: %s", video)
            return []

        return self.query(
            video.original_path,
            languages,
            "series" if isinstance(video, Episode) else "movie",
            getattr(video, "indexed_subtitles", None),
        )

    @blacklist_on(ExtractionError)
    def download_subtitle(self, subtitle: EmbeddedSubtitle):
        try:
            path = self._get_subtitle_path(subtitle)
        except KeyError:  # TODO: add MustGetBlacklisted support
            logger.error("Couldn't get subtitle path")
            return None

        if os.path.exists(path):
            with open(path, "rb") as sub:
                subtitle.content = sub.read()
        else:
            logger.error("%s not found in filesystem", path)

    def _get_subtitle_path(self, subtitle: EmbeddedSubtitle):
        container = subtitle.container

        # Check if the container is not already in the instance
        if container.path not in self._cached_paths:
            # Extract all subittle streams to avoid reading the entire
            # container over and over
            subs = list(_filter_subtitles(container.get_subtitles()))
            _rebuild_langs(subs)

            extracted = container.copy_subtitles(
                subs,
                self._cache_dir,
                timeout=self._timeout,
                fallback_to_convert=True,
                basename_callback=_make_unique_basename_callback(),
                progress_callback=lambda d: logger.debug("Progress: %s", d),
            )
            # Add the extracted paths to the containter path key
            self._cached_paths[container.path] = extracted

        cached_path = self._cached_paths[container.path]
        # Get the subtitle file by index
        return cached_path[subtitle.stream.index]

    def _is_path_valid(self, path):
        if path in self._blacklist:
            logger.debug("Blacklisted path: %s", path)
            return False

        if not os.path.isfile(path):
            logger.debug("Inexistent file: %s", path)
            return False

        return True


class _MemoizedFFprobeVideoContainer(FFprobeVideoContainer):
    """Run ffprobe once per file instead of on every search.

    ``_get_memoized_video_container`` only keeps this *object* alive between
    searches; without remembering the probe result as well, every "search for
    missing subtitles" run executed ffprobe again for each wanted item, which
    reads (and spins up the disk holding) the whole video's stream index. The
    result is reused until the file's size or modification time changes, so a
    replaced file is probed again. Failed probes are never remembered.
    Each call gets its own copies, because a search refines languages and
    dispositions in place.
    """

    def __init__(self, path: str):
        super().__init__(path)
        self._memo = None  # (signature, subtitles) of the last successful probe

    def _signature(self):
        try:
            stat = os.stat(self.path)
        except OSError:
            return None  # let ffprobe report the real problem

        return stat.st_size, stat.st_mtime_ns

    def get_subtitles(self, *args, **kwargs):
        signature = self._signature()
        if signature is not None and self._memo and self._memo[0] == signature:
            return copy.deepcopy(self._memo[1])

        subtitles = super().get_subtitles(*args, **kwargs)
        if signature is not None:
            self._memo = (signature, subtitles)
            return copy.deepcopy(subtitles)

        return subtitles


def _from_index(path, indexed):
    """Seed a container with the subtitle tracks Bazarr stored while indexing.

    get_subtitles() still compares the stored signature with the file, so a
    changed file is probed again.
    """
    if indexed is None:
        return None
    try:
        size, mtime, tracks = indexed
        if not isinstance(tracks, list):
            return None
        subtitles = []
        for track in tracks:
            try:
                subtitles.append(FFprobeSubtitleStream(track))
            except (LanguageNotFound, UnsupportedCodec):
                continue  # Same exclusions as FFprobeVideoContainer.get_subtitles.
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        logger.debug("Invalid indexed streams, falling back to ffprobe", exc_info=True)
        return None
    video = _MemoizedFFprobeVideoContainer(path)
    video._memo = ((size, mtime), subtitles)
    return video


@functools.lru_cache(maxsize=8096)
def _get_memoized_video_container(path: str):
    return _MemoizedFFprobeVideoContainer(path)


def _filter_subtitles(subtitles: List[FFprobeSubtitleStream]):
    for subtitle in subtitles:
        if subtitle.codec_name not in _ALLOWED_CODECS:
            logger.debug("Unallowed codec: %s", subtitle)
            continue

        if subtitle.tags.language_fallback is True and any(
            (subtitle.language == sub.language and subtitle.disposition == sub.disposition) and (subtitle.index != sub.index)
            for sub in subtitles
        ):
            logger.info(f"Not using language fallback. Language already found: {subtitle.language} (disposition: {subtitle.disposition})")
            continue

        yield subtitle


def _check_hi_fallback(streams, languages):
    for language in languages:
        logger.debug("Checking HI fallback for '%r' language", language)

        streams_ = [
            stream for stream in streams if stream.language.alpha3 == language.alpha3 and stream.language.forced == language.forced
        ]
        if len(streams_) == 1 and streams_[0].disposition.hearing_impaired:
            stream_ = streams_[0]
            logger.debug(
                "HI fallback: updating %s HI to False (only subtitle found is HI)",
                stream_,
            )
            stream_.disposition.hearing_impaired = False
            stream_.disposition.generic = True
            stream_.language.hi = False

        elif all(stream.disposition.hearing_impaired for stream in streams_):
            for stream in streams_:
                logger.debug(
                    "HI fallback: updating %s HI to False (all subtitles are HI)",
                    stream,
                )
                stream.disposition.hearing_impaired = False
                stream.disposition.generic = True
                stream.language.hi = False

        elif any(stream.disposition.hearing_impaired for stream in streams_):
            logger.debug(
                "HI fallback not needed: %r (There's already one non-hi stream)",
                streams_,
            )
        else:
            logger.debug("Unknown use-case: %r. Not doing anything.", streams_)


def _rebuild_langs(streams):
    for stream in streams:
        kwargs = stream.disposition.language_kwargs()
        language = _get_chinese_language_from_tags(stream) or stream.language
        stream.language = Language.rebuild(language, **kwargs)

        logger.debug("Rebuild language: %r", stream.language)


def _mediainfo_languages_by_stream_order(path, mediainfo_path):
    """Map stream order (== ffmpeg absolute index) to the BCP-47 language
    mediainfo reports for each text track, including region/script sub-tags
    (e.g. pt-BR) that ffprobe frequently omits."""
    try:
        output = subprocess.run(
            [mediainfo_path, "--Output=JSON", path],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ).stdout
    except (subprocess.CalledProcessError, OSError) as error:
        logger.warning("mediainfo failed to analyze %s: %s", path, error)
        return {}

    try:
        data = json.loads(output or b"{}")
        tracks = data["media"]["track"]
    except (ValueError, KeyError, TypeError) as error:
        logger.warning("Could not parse mediainfo output for %s: %s", path, error)
        return {}

    languages = {}
    for track in tracks:
        if track.get("@type") != "Text":
            continue
        stream_order = track.get("StreamOrder")
        language = track.get("Language")
        if stream_order is None or not language:
            continue
        try:
            languages[int(stream_order)] = language
        except (TypeError, ValueError):
            continue

    return languages


def _is_offered_region_or_script(language: Language) -> bool:
    """Return whether the provider offers ``language`` as a distinct entry.

    Only the base language, country and script are compared; the hi and forced
    flags are ignored. A region or script that Bazarr does not model (for
    example ``en-US``) returns False, so a refinement to it would produce a
    language no profile can request.

    :param language: The language to check, typically a mediainfo refinement.
    :return: True if the provider's ``languages`` contains a matching entry.
    """
    return any(
        offered.alpha3 == language.alpha3
        and offered.country == language.country
        and offered.script == language.script
        for offered in EmbeddedSubtitlesProvider.languages
    )


def _enrich_languages_with_mediainfo(
    streams: list[FFprobeSubtitleStream], path: str, mediainfo_path: str
) -> None:
    """Refine each stream language with mediainfo.

    A refinement is applied only when it adds region/script detail to the same
    base language ffprobe already found, and only when the provider offers the
    refined language as a distinct entry. Otherwise the ffprobe language is
    kept, so a mismatch never downgrades, replaces, or hides the track.

    :param streams: Subtitle streams whose ``language`` may be updated in place.
    :param path: Path of the media file to analyze with mediainfo.
    :param mediainfo_path: Path to the mediainfo binary.
    :return: None.
    """
    if not streams:
        return

    languages = _mediainfo_languages_by_stream_order(path, mediainfo_path)
    if not languages:
        return

    for stream in streams:
        mediainfo_lang = languages.get(stream.index)
        if not mediainfo_lang:
            continue

        current = stream.language
        if current.alpha3 == "zho":
            # Bazarr tells Chinese variants apart by country (zho, zho-TW,
            # zho-HK), never by script. Taken as-is, zh-Hans/zh-Hant would become
            # zho;script=Hans/Hant, which no Chinese profile asks for, so the
            # track would be dropped. Map the tag the same way ffprobe tags are.
            refined = _get_chinese_language_from_ietf(mediainfo_lang)
            if refined is None:
                continue
        else:
            try:
                refined = Language.fromietf(mediainfo_lang)
            except Exception:
                logger.debug("mediainfo language %r not recognized", mediainfo_lang)
                continue

            if refined.alpha3 != current.alpha3:
                continue
        if not _is_offered_region_or_script(refined):
            logger.debug(
                "mediainfo language %r is not offered by the provider, keeping %r",
                mediainfo_lang,
                current,
            )
            continue
        if refined.country == current.country and refined.script == current.script:
            continue
        if current.country is not None and refined.country is None:
            continue

        logger.debug(
            "mediainfo refined stream %s language: %r -> %r",
            stream.index,
            current,
            refined,
        )
        stream.language = refined


def _get_chinese_language_from_ietf(language_ietf):
    """Map a Chinese BCP-47 tag to the language Bazarr uses for that variant:
    zho (Simplified), zho-TW (Traditional) or zho-HK (Cantonese). Returns None
    when the tag carries no recognised variant marker."""
    if not language_ietf:
        return None

    language_ietf = language_ietf.lower().replace("_", "-")
    if any(marker in language_ietf for marker in _CHINESE_CANTONESE_IETF_MARKERS):
        return _CHINESE_CANTONESE
    if any(marker in language_ietf for marker in _CHINESE_TRADITIONAL_IETF_MARKERS):
        return Language("zho", "TW")
    if any(marker in language_ietf for marker in _CHINESE_SIMPLIFIED_IETF_MARKERS):
        return Language("zho")

    return None


def _get_chinese_language_from_tags(stream):
    if stream.language.alpha3 != "zho":
        return None

    data = getattr(stream.tags, "_data", {}) or {}
    language = _get_chinese_language_from_ietf(data.get("language_ietf"))
    if language is not None:
        return language

    title = data.get("title", "").lower()
    if any(marker in title for marker in _CHINESE_CANTONESE_TITLE_MARKERS):
        return _CHINESE_CANTONESE
    if any(marker in title for marker in _CHINESE_TRADITIONAL_TITLE_MARKERS):
        return Language("zho", "TW")
    if any(marker in title for marker in _CHINESE_SIMPLIFIED_TITLE_MARKERS):
        return Language("zho")

    return None


def _discard_possible_incomplete_subtitles(
    streams: list[FFprobeSubtitleStream],
) -> list[FFprobeSubtitleStream]:
    """Discard subtitle streams that appear to be incomplete.

    Streams are only compared with streams of the same language, and forced
    streams are never discarded nor used as a reference.

    When both the track duration and the container duration are known, a
    stream is kept if its track duration covers at least
    ``_SUBTITLE_DURATION_TOLERANCE`` of the container duration. Otherwise, the
    stream falls back to its frame count, which is kept if it is at least a
    third of the largest frame count among same-language streams. Frame counts
    are a poor proxy for completeness (dialogue-only tracks have far fewer
    entries than typeset or signs tracks), so duration is preferred.

    :param streams: Subtitle streams of a single container.
    :return: Subtitle streams considered complete, in their original order.
    """
    max_frames_by_language: dict[str, int] = {}
    for stream in streams:
        if stream.language.forced:
            continue
        language_key = stream.language.alpha3
        max_frames_by_language[language_key] = max(
            max_frames_by_language.get(language_key, 0), stream.tags.frames
        )

    valid_streams: list[FFprobeSubtitleStream] = []

    for stream in streams:
        if stream.language.forced:
            valid_streams.append(stream)
            continue

        track_duration = _get_track_duration(stream)
        container_duration = stream.duration
        if track_duration and container_duration:
            minimum_duration = container_duration * _SUBTITLE_DURATION_TOLERANCE
            if track_duration < minimum_duration:
                logger.debug(
                    "Possible bad subtitle found: %s (%s track duration - %s container)",
                    stream,
                    track_duration,
                    container_duration,
                )
                continue

            valid_streams.append(stream)
            continue

        max_frames = max_frames_by_language.get(stream.language.alpha3, 0)
        # Blatantly assume there's nothing to discard as some ffprobe streams don't
        # have number_of_frames tags
        if max_frames and stream.tags.frames < max_frames // 3:
            logger.debug(
                "Possible bad subtitle found: %s (%s frames - %s frames)",
                stream,
                stream.tags.frames,
                max_frames,
            )
            continue

        valid_streams.append(stream)

    return valid_streams


def _get_pretty_release_name(stream, container):
    bname = os.path.basename(container.path)
    return f"{os.path.splitext(bname)[0]}.{stream.suffix}"


def _get_track_duration(stream: FFprobeSubtitleStream) -> timedelta | None:
    """Return the per-track duration tag of a subtitle stream.

    ``stream.duration`` reflects the whole container's duration for every
    subtitle stream, so it can't tell same-language tracks apart. The per-track
    MKV ``DURATION`` tag (when present) actually differs between tracks. For
    same-language tracks mkvmerge/ffprobe often reports the tag language-suffixed
    (``DURATION-eng``), which fese exposes as ``duration_eng``.

    :param stream: Subtitle stream to inspect.
    :return: The track duration, or ``None`` if the container does not provide one.
    """
    duration = getattr(stream.tags, "duration", None)
    if duration is None:
        duration = getattr(stream.tags, "duration_eng", None)
    return duration


def _get_extra_release_info(stream):
    info = []
    duration = _get_track_duration(stream)
    if duration is None:
        duration = stream.duration
    if duration:
        info.append(f"Duration: {_format_duration(duration)}")
    return info


def _format_duration(duration):
    return str(duration).split(".")[0]


def _basename_callback(path: str):
    path, ext = os.path.splitext(path)
    return hashlib.md5(path.encode()).hexdigest() + ext


def _make_unique_basename_callback():
    """Build a stateful basename callback that guarantees a unique output file
    per subtitle stream.

    fese derives the extraction filename from the container path plus the
    stream's language/disposition suffix. When a container has more than one
    track sharing the same language *and* disposition (e.g. two Portuguese
    tracks, one pt-BR and one pt), those tracks collapse to the same filename
    and ffmpeg overwrites one with the other -- so every colliding index ends
    up mapped to a single extracted file. Since the callback is invoked once
    per stream, in stream order, we disambiguate repeated basenames by
    appending a counter, keeping each stream's extraction distinct.
    """
    seen = {}

    def callback(path: str):
        base = _basename_callback(path)
        count = seen.get(base, 0)
        seen[base] = count + 1
        if count == 0:
            return base
        root, ext = os.path.splitext(base)
        return f"{root}.{count:02}{ext}"

    return callback
