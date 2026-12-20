# coding=utf-8
import json
import logging
import os
import pickle
from typing import Literal, TypedDict, cast

from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.database import TableEpisodes, TableMovies, TableSportsEvents, database, update, select, get_subtitles
from languages.custom_lang import Alpha3LanguageInfo, CustomLanguage, DetectedLanguage, LanguageInfo
from languages.get_languages import language_from_alpha3, alpha3_from_alpha2
from utilities.path_mappings import path_mappings

from knowit.api import know, KnowitException


class MediaTrack(DetectedLanguage, total=False):
    id: int | str
    forced: bool
    hearing_impaired: bool
    format: str
    codec: str | list[str]


class KnowitMetadata(TypedDict, total=False):
    subtitle_streams: list[dict]
    stream_signature: tuple[int, int]
    sportarr_file_id: int | None
    audio: list[MediaTrack]
    subtitle: list[MediaTrack]
    video: list[dict[str, object]]
    container: str


class VideoMetadata(TypedDict):
    ffprobe: KnowitMetadata
    mediainfo: KnowitMetadata
    file_id: int | None
    file_size: int


class AudioReference(TypedDict):
    stream: str
    name: str
    language: str | None


class EmbeddedSubtitleReference(AudioReference):
    forced: bool
    hearing_impaired: bool


class ExternalSubtitleReference(TypedDict):
    name: str
    path: str | None
    language: str | None
    forced: bool
    hearing_impaired: bool


class SyncReferences(TypedDict):
    audio_tracks: list[AudioReference]
    embedded_subtitles_tracks: list[EmbeddedSubtitleReference]
    external_subtitles_tracks: list[ExternalSubtitleReference]


# Preserve the list format used by subtitle indexers: ID, language, forced, HI, codec.
EmbeddedSubtitle = list[str | int | bool | None]


def _handle_alpha3(detected_language: DetectedLanguage) -> str | None:
    """
    Resolve the ISO 639-2 (alpha-3) language code for a detected embedded
    language, taking custom language definitions into account.

    The language entry of the detected language is inspected first: if it is
    an ``Alpha3LanguageInfo`` instance its alpha-3 code is used directly, and
    if it is a plain string that maps to a known alpha-3 language it is
    accepted as is. Otherwise no alpha-3 code is assumed. The resulting code
    is then matched against the registered custom languages by their official
    alpha-3 code. When a custom language matches and it can be confirmed
    either through the language info itself or through the ffprobe metadata
    of the detected language, the custom language's own alpha-3 code is
    returned instead of the official one. In all other cases the originally
    resolved alpha-3 code is returned.

    :param detected_language: Mapping describing a language detected in an
        embedded media stream, including the language entry and any
        ffprobe-derived metadata.
    :return: The alpha-3 code of the matched custom language if one is
        found, otherwise the alpha-3 code resolved from the detected
        language, or ``None`` if no valid alpha-3 code could be determined.
    """
    language = detected_language.get("language")
    if isinstance(language, Alpha3LanguageInfo):
        alpha3 = language.alpha3
    elif isinstance(language, str) and language_from_alpha3(language) is not None:
        alpha3 = language
    else:
        alpha3 = None
    custom = CustomLanguage.from_value(alpha3, "official_alpha3")

    if not custom:
        return alpha3

    found = isinstance(language, LanguageInfo) and custom.language_found(language)
    if not found:
        found = custom.ffprobe_found(detected_language)

    if found:
        logging.debug("Custom embedded language found: %s", custom.name)
        return custom.alpha3

    return alpha3


def embedded_subs_reader(file: str, file_size: int, episode_file_id: int | None = None,
                         movie_file_id: int | None = None, sports_event_id=None,
                         use_cache: bool = True, sports_file: tuple[int | None, str] | None = None) -> list[EmbeddedSubtitle]:
    """
    Read embedded subtitle tracks from a video file's metadata.

    Parses the video metadata (via ffprobe or mediainfo, optionally using
    the cache) and extracts the embedded subtitle tracks found in it.
    Commentary tracks are skipped, and tracks without a defined language
    are assigned the configured default language for undefined embedded
    subtitles when one is set; otherwise they are ignored. Each resulting
    entry describes a single subtitle track with its track identifier,
    language, forced flag, hearing impaired flag and codec.

    :param file: Path to the video file whose metadata should be parsed.
    :param file_size: Size of the video file in bytes, used for cache
        validation.
    :param episode_file_id: Identifier of the episode file in the
        database, if the video belongs to a series.
    :param movie_file_id: Identifier of the movie file in the database,
        if the video is a movie.
    :param use_cache: Whether cached metadata may be used instead of
        re-parsing the file.
    :return: List of embedded subtitle entries, each containing the track
        id, language, forced flag, hearing impaired flag and codec. An
        empty list is returned when no metadata or no subtitle tracks
        are available.
    """
    data = parse_video_metadata(file, file_size, episode_file_id, movie_file_id, sports_event_id,
                                use_cache=use_cache, sports_file=sports_file)
    und_default_language = alpha3_from_alpha2(settings.general.default_und_embedded_subtitles_lang)

    subtitles_list: list[EmbeddedSubtitle] = []

    if not data:
        return subtitles_list

    cache_provider: Literal['ffprobe', 'mediainfo'] | None = None
    if "ffprobe" in data and data["ffprobe"] and "subtitle" in data["ffprobe"]:
        cache_provider = 'ffprobe'
    elif 'mediainfo' in data and data["mediainfo"] and "subtitle" in data["mediainfo"]:
        cache_provider = 'mediainfo'

    if cache_provider:
        for detected_language in data[cache_provider].get("subtitle", []):
            # Avoid commentary subtitles
            track_id = detected_language.get("id")
            name = detected_language.get("name", "").lower()
            if "commentary" in name:
                logging.debug(f"Ignoring commentary subtitle: {name}")
                continue

            if "language" not in detected_language:
                language = None
            else:
                language = _handle_alpha3(detected_language)

            if not language and und_default_language:
                logging.debug(f"Undefined language embedded subtitles track treated as {language}")
                language = und_default_language

            if not language:
                continue

            forced = detected_language.get("forced", False)
            hearing_impaired = detected_language.get("hearing_impaired", False)
            codec = detected_language.get("format")  # or None
            subtitles_list.append([track_id, language, forced, hearing_impaired, codec])

    return subtitles_list


def embedded_audio_reader(file: str, file_size: int, episode_file_id: int | None = None,
                          movie_file_id: int | None = None, use_cache: bool = True) -> list[str | None]:
    """
    Read the audio track languages embedded in a video file.

    The function retrieves the video metadata (using cached data when
    allowed), picks the first available metadata provider that exposes
    audio stream information (``ffprobe`` is preferred over ``mediainfo``),
    and then converts every detected audio track language into a language
    name. Tracks without a ``language`` key are represented by ``None``,
    tracks whose language value is ``None`` or cannot be converted to an
    alpha3 code are skipped, and duplicate languages are reported only
    once. An empty list is returned when no metadata could be obtained.

    :param file: Path to the video file whose audio tracks should be
        inspected.
    :param file_size: Size of the video file in bytes, used for metadata
        caching and validation.
    :param episode_file_id: Identifier of the episode file in the
        database, if the file belongs to a series episode.
    :param movie_file_id: Identifier of the movie file in the database,
        if the file belongs to a movie.
    :param use_cache: Whether previously cached metadata may be reused
        instead of probing the file again.
    :return: List of detected audio track languages, where ``None``
        denotes a track without any language information.
    """
    data = parse_video_metadata(file, file_size, episode_file_id, movie_file_id, use_cache=use_cache)

    audio_list: list[str | None] = []

    if not data:
        return audio_list

    cache_provider: Literal['ffprobe', 'mediainfo'] | None = None
    if "ffprobe" in data and data["ffprobe"] and "audio" in data["ffprobe"]:
        cache_provider = 'ffprobe'
    elif 'mediainfo' in data and data["mediainfo"] and "audio" in data["mediainfo"]:
        cache_provider = 'mediainfo'

    if cache_provider:
        for detected_language in data[cache_provider].get("audio", []):
            if "language" not in detected_language:
                audio_list.append(None)
                continue

            if detected_language['language'] is None:
                logging.error(f"Cannot identify audio track language for this file: {file}. Value detected is "
                              f"{detected_language['language']}.")
                continue

            alpha3 = _handle_alpha3(detected_language)
            if alpha3 is None:
                continue
            language = language_from_alpha3(alpha3)

            if language not in audio_list:
                audio_list.append(language)

    return audio_list


def subtitles_sync_references(subtitles_path: str, sonarr_episode_id: int | None = None,
                              radarr_movie_id: int | None = None) -> SyncReferences:
    """
    Collect reference tracks that can be used to synchronize a subtitles file.

    Looks up the media file associated with the given Sonarr episode or Radarr
    movie in the database, maps its path to the local filesystem and reads its
    cached video metadata (from ffprobe or mediainfo, in that order of
    preference). From that metadata it builds a list of audio tracks and a list
    of embedded text-based subtitles tracks (bitmap-based subtitles such as
    DVD or PGS are skipped, as are tracks whose language cannot be resolved).
    It then adds the external subtitles files known for the media item,
    excluding the subtitles file that is itself going to be synced. If no
    identifier is provided, the media item cannot be found, the path cannot
    be mapped or no metadata is available, empty lists are returned for every
    category.

    :param subtitles_path: Path of the subtitles file that is going to be
        synced; it is excluded from the external subtitles references.
    :param sonarr_episode_id: Sonarr identifier of the episode the subtitles
        belong to. Takes precedence over ``radarr_movie_id`` when both are
        given.
    :param radarr_movie_id: Radarr identifier of the movie the subtitles
        belong to. Only used when ``sonarr_episode_id`` is not provided.
    :return: A mapping with the keys ``audio_tracks``,
        ``embedded_subtitles_tracks`` and ``external_subtitles_tracks``, each
        holding a list of dictionaries describing the corresponding reference
        tracks (stream selector or path, name, language and, for subtitles,
        forced and hearing-impaired flags).
    """
    references_dict: SyncReferences = {'audio_tracks': [], 'embedded_subtitles_tracks': [], 'external_subtitles_tracks': []}
    data = None

    if sonarr_episode_id:
        media_data = database.execute(
            select(TableEpisodes.path, TableEpisodes.file_size, TableEpisodes.episode_file_id)
            .where(TableEpisodes.sonarrEpisodeId == sonarr_episode_id)) \
            .first()

        if not media_data:
            return references_dict

        mapped_path = path_mappings.path_replace(media_data.path)
        if mapped_path is None:
            return references_dict

        data = parse_video_metadata(mapped_path, media_data.file_size, media_data.episode_file_id, None,
                                    use_cache=True)
    elif radarr_movie_id:
        media_data = database.execute(
            select(TableMovies.path, TableMovies.file_size, TableMovies.movie_file_id)
            .where(TableMovies.radarrId == radarr_movie_id)) \
            .first()

        if not media_data:
            return references_dict

        mapped_path = path_mappings.path_replace_movie(media_data.path)
        if mapped_path is None:
            return references_dict

        data = parse_video_metadata(mapped_path, media_data.file_size, None, media_data.movie_file_id,
                                    use_cache=True)

    if not data:
        return references_dict

    cache_provider: Literal['ffprobe', 'mediainfo'] | None = None
    if "ffprobe" in data and data["ffprobe"]:
        cache_provider = 'ffprobe'
    elif 'mediainfo' in data and data["mediainfo"]:
        cache_provider = 'mediainfo'

    if cache_provider:
        if 'audio' in data[cache_provider]:
            track_id = 0
            for detected_language in data[cache_provider].get("audio", []):
                name = detected_language.get("name", "").replace("(", "").replace(")", "")

                if "language" not in detected_language:
                    language = 'Undefined'
                else:
                    alpha3 = _handle_alpha3(detected_language)
                    if alpha3 is None:
                        track_id += 1
                        continue
                    language = language_from_alpha3(alpha3)

                references_dict['audio_tracks'].append({'stream': f'a:{track_id}', 'name': name, 'language': language})

                track_id += 1

        if 'subtitle' in data[cache_provider]:
            track_id = 0
            bitmap_subs = ['dvd', 'pgs']
            for detected_language in data[cache_provider].get("subtitle", []):
                if any([x in detected_language.get("name", "").lower() for x in bitmap_subs]):
                    # skipping bitmap based subtitles
                    track_id += 1
                    continue

                name = detected_language.get("name", "").replace("(", "").replace(")", "")

                if "language" not in detected_language:
                    language = 'Undefined'
                else:
                    alpha3 = _handle_alpha3(detected_language)
                    if alpha3 is None:
                        track_id += 1
                        continue
                    language = language_from_alpha3(alpha3)

                forced = detected_language.get("forced", False)
                hearing_impaired = detected_language.get("hearing_impaired", False)

                references_dict['embedded_subtitles_tracks'].append(
                    {'stream': f's:{track_id}', 'name': name, 'language': language,  'forced': forced,
                     'hearing_impaired': hearing_impaired}
                )

                track_id += 1

        try:
            if sonarr_episode_id:
                parsed_subtitles = get_subtitles(sonarr_episode_id=sonarr_episode_id)
            elif radarr_movie_id:
                parsed_subtitles = get_subtitles(radarr_id=radarr_movie_id)
            else:
                parsed_subtitles = []
        except ValueError:
            pass
        else:
            for subtitles in parsed_subtitles:
                if subtitles['path'] and subtitles['path'] != subtitles_path:
                    references_dict['external_subtitles_tracks'].append(cast(ExternalSubtitleReference, {
                        'name': os.path.basename(subtitles['path']),
                        # get_subtitles() already returns mapped paths, mapping them again would break them
                        'path': subtitles['path'],
                        'language': subtitles['name'],
                        'forced': subtitles['forced'],
                        'hearing_impaired': subtitles['hi'],
                    }))
                else:
                    # excluding subtitles that is going to be synced from the external subtitles list
                    continue

    return references_dict


def _subtitle_streams(context):
    """KnowIt's ffmpeg provider exposes the original JSON through the caller's context."""
    raw = context.get('debug_data')
    if not callable(raw):
        return None
    try:
        payload = raw()
        if not isinstance(payload, str):
            return None
        streams = json.loads(payload)['streams']
        if not isinstance(streams, list):
            return None
        subtitles = [track for track in streams if track.get('codec_type') == 'subtitle']
        # KnowIt invokes ffprobe with -sexagesimal. fese expects seconds.
        # ffprobe signs every field of a negative value: "0:00:-0.023000", "-1:-1:-1.000000".
        for track in subtitles:
            for field in ('start_time', 'duration'):
                value = track.get(field)
                if isinstance(value, str) and ':' in value:
                    hours, minutes, seconds = (abs(float(part)) for part in value.split(':'))
                    total = hours * 3600 + minutes * 60 + seconds
                    track[field] = -total if '-' in value else total
        return subtitles
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        logging.debug('Cannot reuse ffprobe streams from KnowIt', exc_info=True)
        return None


def _cached_metadata(blob, file_id, size, parser, sportarr_file_id, stream_path):
    try:
        cached = pickle.loads(blob)
    except Exception:
        logging.debug("Unreadable ffprobe cache", exc_info=True)
        return None
    if (not isinstance(cached, dict) or cached.get('file_size') != size or
            cached.get('file_id') != file_id or not cached.get(parser)):
        return None
    if parser == 'ffprobe':
        probe = cached['ffprobe']
        if not isinstance(probe, dict):
            return None
        if 'sportarr_file_id' in probe and probe['sportarr_file_id'] != sportarr_file_id:
            return None
        if stream_path:
            # The signature also records an attempted scan when raw streams
            # were unavailable. Do not keep refreshing those entries.
            try:
                stat = os.stat(stream_path)
                if probe.get('stream_signature') != (stat.st_size, stat.st_mtime_ns):
                    return None
            except OSError:
                return None
    return cast(VideoMetadata, cached)


def parse_video_metadata(file: str, file_size: int, episode_file_id: int | None = None,
                         movie_file_id: int | None = None, sports_event_id=None,
                         use_cache: bool = True, require_streams: bool = False,
                         sports_file: tuple[int | None, str] | None = None) -> VideoMetadata | None:
    """
    Parse the metadata of a video file using the configured embedded
    subtitles parser (ffprobe or mediainfo).

    When caching is enabled, the function first looks up a previously
    pickled metadata entry stored in the database for the given episode or
    movie file. The cached value is reused only if its file size and file
    id match the provided ones and it contains data for the currently
    selected parser. Otherwise, the file is analyzed again.

    If STRM support is enabled and the given file is a ``.strm`` file, its
    content is read and used as the actual video path (typically a stream
    URL). Local paths that do not exist are reported and skipped.

    The analysis is delegated to the ``knowit`` library with the
    appropriate provider. On success, the resulting metadata is pickled
    and written back to the database as the new cache value for the
    corresponding episode or movie file.

    :param file: Path to the video file (or ``.strm`` file) to analyze.
    :param file_size: Size of the video file in bytes, used to validate
        the cache.
    :param episode_file_id: Identifier of the episode file in the
        database, if the video belongs to an episode.
    :param movie_file_id: Identifier of the movie file in the database,
        if the video belongs to a movie.
    :param sports_event_id: Row id of the sports event part in the
        database, if the video belongs to a sports event.
    :param use_cache: Whether to try to reuse the cached metadata stored
        in the database before analyzing the file.
    :param require_streams: Refresh older ffprobe entries only for an embedded provider search.
    :param sports_file: Sportarr file ID and stored path from the original event lookup.
    :return: The parsed video metadata, or ``None`` if the file cannot be
        found, cannot be analyzed, or no parser binary is available.
    """

    # Sportarr file IDs and Sonarr episode file IDs are unrelated sequences. Keep
    # the sports cache in its own table, or a scan writes over an episode's cache.
    # Define default data keys value
    data: VideoMetadata = {
        "ffprobe": {},
        "mediainfo": {},
        "file_id": episode_file_id or movie_file_id or sports_event_id,
        "file_size": file_size,
    }

    embedded_subs_parser = settings.general.embedded_subtitles_parser
    local_probe = (embedded_subs_parser == 'ffprobe' and not file.lower().endswith('.strm')
                   and not file.lower().startswith(('http://', 'https://')))
    sportarr_file_id = None
    if episode_file_id:
        table, condition = TableEpisodes, TableEpisodes.episode_file_id == episode_file_id
    elif movie_file_id:
        table, condition = TableMovies, TableMovies.movie_file_id == movie_file_id
    elif sports_event_id and sports_file is not None:
        # Never pair a path from the original lookup with a newer file ID.
        sportarr_file_id, stored_path = sports_file
        table = TableSportsEvents
        condition = ((table.id == sports_event_id) & (table.file_id == sportarr_file_id)
                     & (table.path == stored_path) & (table.file_size == file_size))
    else:
        table = condition = None

    if table is not None and condition is not None and use_cache:
        try:
            row = database.execute(select(table.ffprobe_cache).where(condition)).first()
        except SQLAlchemyError:
            logging.warning("Cannot read ffprobe cache", exc_info=True)
            row = table = None
        if row and row.ffprobe_cache:
            cached = _cached_metadata(row.ffprobe_cache, data['file_id'], file_size, embedded_subs_parser,
                                      sportarr_file_id, file if require_streams and local_probe else None)
            if cached is not None:
                return cached

    # if not, we retrieve the metadata from the file
    from utilities.binaries import get_binary

    ffprobe_path = mediainfo_path = None
    if embedded_subs_parser == 'ffprobe':
        ffprobe_path = get_binary("ffprobe")
    elif embedded_subs_parser == 'mediainfo':
        mediainfo_path = get_binary("mediainfo")

    video_path = file
    if settings.general.enable_strm_support and file.lower().endswith('.strm') and os.path.exists(file):
        try:
            with open(file, 'r') as f:
                content = f.read().strip()
                if content:
                    video_path = content
                    logging.debug(f"Stream URL extracted from .strm file: {video_path}")
        except Exception:
            logging.exception(f"Failed to read content of .strm file: {file}")

    # see if file exists (perhaps offline)
    if not video_path.lower().startswith('http') and not os.path.exists(video_path):
        logging.error(f'Video file "{video_path}" cannot be found for analysis')
        return None

    # if we have ffprobe available
    if ffprobe_path:
        try:
            context: dict = {"provider": "ffmpeg", "ffmpeg": ffprobe_path}
            before = os.stat(file) if local_probe else None
            data["ffprobe"] = cast(KnowitMetadata, know(video_path=video_path, context=context))
            if before and data["ffprobe"]:
                after = os.stat(file)
                if (before.st_size != after.st_size or before.st_dev != after.st_dev or
                        before.st_mtime_ns != after.st_mtime_ns or before.st_ino != after.st_ino):
                    return data
                # The manager's file_size can lag behind the file fese reads.
                data["ffprobe"]["stream_signature"] = (after.st_size, after.st_mtime_ns)
                if sports_event_id:
                    data["ffprobe"]["sportarr_file_id"] = sportarr_file_id
                streams = _subtitle_streams(context)
                if streams is not None:
                    data["ffprobe"]["subtitle_streams"] = streams
        except OSError:
            logging.debug("Cannot stat video during ffprobe: %s", file, exc_info=True)
            return None
        except KnowitException as e:
            logging.error(f"BAZARR ffprobe cannot analyze this video file {file}. Could it be corrupted? {e}")
            return None
    # or if we have mediainfo available
    elif mediainfo_path:
        try:
            data["mediainfo"] = cast(KnowitMetadata, know(video_path=video_path,
                                                       context={"provider": "mediainfo", "mediainfo": mediainfo_path}))
        except KnowitException as e:
            logging.error(f"BAZARR mediainfo cannot analyze this video file {file}. Could it be corrupted? {e}")
            return None
    # else, we warn user of missing binary
    else:
        logging.error("BAZARR require ffmpeg/ffprobe or mediainfo, please install it and make sure to choose it in "
                      "Settings-->Subtitles.")
        return None

    if table is not None and condition is not None:
        try:
            database.execute(update(table).where(condition).values(
                ffprobe_cache=pickle.dumps(data, pickle.HIGHEST_PROTOCOL)))
        except SQLAlchemyError:
            logging.warning("Cannot write ffprobe cache", exc_info=True)
    return data
