# coding=utf-8

from dataclasses import dataclass
import json
import logging
import os
import subprocess
import tempfile
from typing import Iterable, Optional

from app.config import settings
from app.database import TableEpisodes, TableMovies, TableShows, database, get_subtitles, select
from app.jobs_queue import jobs_queue
from languages.custom_lang import CustomLanguage
from languages.get_languages import alpha2_from_alpha3, alpha3_from_alpha2
from subtitles.embedded import EmbeddedSubtitlesExtractionError
from subliminal_patch.core import get_subtitle_path
from utilities.binaries import BinaryNotFound, get_binary
from utilities.helper import get_target_folder
from utilities.path_mappings import path_mappings

from .core.translator_utils import convert_language_codes, format_translation_job_name
from .main import resolve_translator_chain, translate_subtitles_file

logger = logging.getLogger(__name__)

EXTERNAL_SOURCE_EXTENSIONS = ('.srt', '.ass', '.ssa')

# Embedded ffprobe subtitle codec -> (extracted file extension, ffmpeg output muxer format)
COMPATIBLE_EMBEDDED_CODECS = {
    'subrip': ('srt', 'srt'),
    'srt': ('srt', 'srt'),
    'ass': ('ass', 'ass'),
    'ssa': ('ssa', 'ass'),
}

_CUSTOM_CODE2_ALIASES = {
    'pt-br': 'pb',
    'zh-tw': 'zt',
    'zh-cn': 'zh',
    'es-mx': 'ea',
    'es-la': 'ea',
    'es-419': 'ea',
}

_HI_MARKERS = {'hi', 'cc', 'sdh'}
_TRANSLATED_MARKER = 'translated'
AUTO_SOURCE_LANG = 'auto'


class AutoTranslationDisabledError(Exception):
    """Raised when an on-demand auto-translation is requested while manual trigger is disabled."""


@dataclass(frozen=True)
class ExternalSubtitleSource:
    path: str
    hi: bool = False
    forced: bool = False
    language_code2: Optional[str] = None
    is_translated: bool = False


@dataclass(frozen=True)
class EmbeddedSubtitleTrack:
    stream_index: int
    codec_name: str
    extension: str
    ffmpeg_format: str
    language_code2: Optional[str]
    forced: bool = False
    hi: bool = False
    title: str = ''


def _normalize_code2(raw_code: Optional[str]) -> Optional[str]:
    if not raw_code or not isinstance(raw_code, str):
        return None
    normalized = raw_code.strip().lower()
    normalized = _CUSTOM_CODE2_ALIASES.get(normalized, normalized)
    if len(normalized) == 2 and alpha3_from_alpha2(normalized) is not None:
        return normalized
    return None


def parse_auto_translate_pairs(raw_pairs: Optional[Iterable[str]] = None) -> list[tuple[str, str]]:
    """Parse and deduplicate configured 'source:target' language pairs."""
    if raw_pairs is None:
        raw_pairs = getattr(settings.translator, 'auto_translate_pairs', []) or []

    parsed: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    for entry in raw_pairs:
        if not isinstance(entry, str):
            continue
        parts = entry.split(':')
        if len(parts) != 2:
            continue
        raw_src = parts[0].strip().lower()
        src = AUTO_SOURCE_LANG if raw_src == AUTO_SOURCE_LANG else _normalize_code2(parts[0])
        dst = _normalize_code2(parts[1])
        if not src or not dst or src == dst:
            continue
        pair = (src, dst)
        if pair not in seen:
            seen.add(pair)
            parsed.append(pair)

    return parsed


def _normalize_embedded_language(raw_lang: Optional[str], title: str = '') -> Optional[str]:
    lang_val = (raw_lang or '').strip().lower()
    lower_title = (title or '').strip().lower()

    if lang_val in _CUSTOM_CODE2_ALIASES:
        return _CUSTOM_CODE2_ALIASES[lang_val]

    # Check custom language hints (e.g. Brazilian Portuguese / LatAm Spanish / Chinese Traditional)
    for sub_cls in CustomLanguage.__subclasses__():
        matches = getattr(sub_cls, '_possible_matches', ())
        if lang_val == sub_cls.alpha3 or lang_val == sub_cls.alpha2:
            return sub_cls.alpha2
        if lang_val in (sub_cls.official_alpha2, sub_cls.official_alpha3) and lower_title:
            if any(marker in lower_title for marker in matches):
                return sub_cls.alpha2

    if lang_val in ('', 'und', 'unknown'):
        default_und = getattr(settings.general, 'default_und_embedded_subtitles_lang', '') or ''
        return _normalize_code2(default_und)

    if len(lang_val) == 3:
        mapped = alpha2_from_alpha3(lang_val)
        return _normalize_code2(mapped)

    if len(lang_val) == 2:
        return _normalize_code2(lang_val)

    if '-' in lang_val or '_' in lang_val:
        prefix = lang_val.replace('_', '-').split('-', 1)[0]
        return _normalize_code2(prefix)

    return None


def probe_embedded_subtitles(
    video_path: str,
    include_unknown_language: bool = False,
) -> list[EmbeddedSubtitleTrack]:
    """Inspect embedded subtitle streams in a media file using ffprobe."""
    if not video_path or not os.path.isfile(video_path):
        return []

    try:
        ffprobe_path = get_binary('ffprobe')
    except BinaryNotFound:
        logger.warning('BAZARR ffprobe binary not found; skipping embedded subtitle inspection.')
        return []

    command = [
        ffprobe_path,
        '-v', 'error',
        '-print_format', 'json',
        '-select_streams', 's',
        '-show_streams',
        video_path,
    ]
    try:
        result = subprocess.run(command, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        payload = json.loads((result.stdout or b'{}').decode('utf-8', errors='replace'))
    except Exception as error:
        logger.warning(f'BAZARR failed to probe embedded subtitles for {video_path}: {error}')
        return []

    tracks: list[EmbeddedSubtitleTrack] = []
    for stream in payload.get('streams', []):
        if stream.get('codec_type') != 'subtitle':
            continue

        codec_name = (stream.get('codec_name') or '').strip().lower()
        codec_info = COMPATIBLE_EMBEDDED_CODECS.get(codec_name)
        if not codec_info:
            continue

        tags = stream.get('tags') or {}
        disposition = stream.get('disposition') or {}
        title = str(tags.get('title') or tags.get('handler_name') or '')
        lower_title = title.lower()

        if 'commentary' in lower_title:
            continue

        lang_tag = tags.get('language') or tags.get('LANGUAGE')
        code2 = _normalize_embedded_language(lang_tag, title=title)
        if not code2 and not include_unknown_language:
            continue

        forced = bool(disposition.get('forced')) or 'forced' in lower_title
        hi = bool(disposition.get('hearing_impaired')) or any(
            token in lower_title for token in ('sdh', 'hearing impaired', 'cc')
        )

        tracks.append(
            EmbeddedSubtitleTrack(
                stream_index=int(stream['index']),
                codec_name=codec_name,
                extension=codec_info[0],
                ffmpeg_format=codec_info[1],
                language_code2=code2,
                forced=forced,
                hi=hi,
                title=title,
            )
        )

    return tracks


def find_embedded_source_track(
    video_path: str,
    source_code2: str,
    exclude_code2: Optional[str] = None,
) -> Optional[EmbeddedSubtitleTrack]:
    """Return the best compatible non-forced embedded subtitle track matching source_code2."""
    is_auto = source_code2 == AUTO_SOURCE_LANG
    tracks = [
        track
        for track in probe_embedded_subtitles(video_path, include_unknown_language=is_auto)
        if not track.forced
        and (
            (is_auto and (not exclude_code2 or track.language_code2 != exclude_code2))
            or (not is_auto and track.language_code2 == source_code2)
        )
    ]
    if not tracks:
        return None
    tracks.sort(key=lambda t: (t.hi, t.language_code2 is None, t.stream_index))
    return tracks[0]


def extract_embedded_track(video_path: str, track: EmbeddedSubtitleTrack, dest_dir: str, source_code2: str) -> str:
    """Extract a compatible embedded subtitle stream to dest_dir using ffmpeg."""
    ffmpeg_path = get_binary('ffmpeg')
    video_stem = os.path.splitext(os.path.basename(video_path))[0]
    output_path = os.path.join(dest_dir, f'{video_stem}.{source_code2}.{track.extension}')

    command = [
        ffmpeg_path,
        '-y',
        '-v', 'error',
        '-i', video_path,
        '-map', f'0:{track.stream_index}',
        '-c:s', 'copy',
        '-f', track.ffmpeg_format,
        output_path,
    ]
    try:
        subprocess.run(command, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
    except subprocess.CalledProcessError as error:
        stderr = error.stderr.decode(errors='ignore').strip() if error.stderr else ''
        raise EmbeddedSubtitlesExtractionError(
            f'ffmpeg failed extracting stream {track.stream_index} from {video_path}: {stderr or error}'
        ) from error

    if not os.path.isfile(output_path) or os.path.getsize(output_path) == 0:
        raise EmbeddedSubtitlesExtractionError(f'Extracted subtitle file missing or empty: {output_path}')

    return output_path


def _candidate_subtitle_dirs(video_path: str) -> list[str]:
    dirs = [os.path.dirname(video_path)]
    target_dir = get_target_folder(video_path)
    if target_dir and target_dir not in dirs:
        dirs.append(target_dir)
    return [d for d in dirs if d]


def _language_tokens_for(code2: str) -> set[str]:
    tokens = {code2.lower()}
    for alias, mapped_code2 in _CUSTOM_CODE2_ALIASES.items():
        if mapped_code2 == code2.lower():
            tokens.add(alias)
    alpha3 = alpha3_from_alpha2(code2)
    if alpha3:
        tokens.add(alpha3.lower())
    custom = CustomLanguage.from_value(code2, 'alpha2')
    if custom:
        tokens.add(custom.language.lower())
        tokens.add(custom.alpha3.lower())
    return tokens


def _normalize_external_language_token(raw_token: str) -> Optional[str]:
    token = (raw_token or '').strip().lower()
    if token in ('', 'und', 'unknown'):
        return None
    return _normalize_embedded_language(token)


def _parse_external_suffix_tokens(suffix_tokens: list[str]) -> tuple[list[str], bool]:
    if len(suffix_tokens) >= 2 and suffix_tokens[0] == _TRANSLATED_MARKER:
        return suffix_tokens[1:], True
    return suffix_tokens, False


def _extract_external_suffix_tokens(video_path: str, subtitle_path: str) -> Optional[list[str]]:
    video_stem = os.path.splitext(os.path.basename(video_path))[0]
    sub_stem = os.path.splitext(os.path.basename(subtitle_path))[0]
    prefix = f'{video_stem}.'
    if not sub_stem.startswith(prefix):
        return None
    return [tok.lower() for tok in sub_stem[len(prefix):].split('.') if tok]


def _scan_external_subtitles_on_disk(video_path: str, code2: str) -> list[ExternalSubtitleSource]:
    video_stem = os.path.splitext(os.path.basename(video_path))[0]
    prefix = f'{video_stem}.'
    lang_tokens = _language_tokens_for(code2)
    matches: list[ExternalSubtitleSource] = []
    seen_paths: set[str] = set()

    # Check canonical Bazarr naming first (non-HI, then HI across supported extensions)
    try:
        for hi_flag in (False, True):
            lang_obj, _ = convert_language_codes(code2, forced=False, hi=hi_flag)
            for ext in EXTERNAL_SOURCE_EXTENSIONS:
                candidate = get_subtitle_path(
                    video_path,
                    language=lang_obj,
                    extension=ext,
                    forced_tag=False,
                    hi_tag=hi_flag,
                    m49_language_tag=bool(getattr(settings.general, 'use_m49_language_tag', False)),
                )
                target_dir = get_target_folder(video_path)
                if target_dir:
                    candidate = os.path.join(target_dir, os.path.basename(candidate))
                if os.path.isfile(candidate) and candidate not in seen_paths:
                    seen_paths.add(candidate)
                    matches.append(ExternalSubtitleSource(path=candidate, hi=hi_flag, forced=False, language_code2=code2))
    except Exception:
        pass

    # Also scan directory for external files matching <video_stem>[.Translated].<lang>[.<modifier>].<ext>
    for folder in _candidate_subtitle_dirs(video_path):
        if not os.path.isdir(folder):
            continue
        try:
            entries = sorted(os.listdir(folder))
        except OSError:
            continue
        for entry in entries:
            full_path = os.path.join(folder, entry)
            if full_path in seen_paths or not os.path.isfile(full_path):
                continue
            stem, ext = os.path.splitext(entry)
            if ext.lower() not in EXTERNAL_SOURCE_EXTENSIONS:
                continue
            if not stem.startswith(prefix):
                continue
            raw_tokens = [tok.lower() for tok in stem[len(prefix):].split('.') if tok]
            suffix_tokens, is_translated = _parse_external_suffix_tokens(raw_tokens)
            if not suffix_tokens or 'forced' in suffix_tokens:
                continue
            first_tok = suffix_tokens[0]
            if first_tok in lang_tokens or _normalize_external_language_token(first_tok) == code2:
                seen_paths.add(full_path)
                is_hi = any(tok in _HI_MARKERS for tok in suffix_tokens[1:])
                matches.append(
                    ExternalSubtitleSource(
                        path=full_path,
                        hi=is_hi,
                        forced=False,
                        language_code2=code2,
                        is_translated=is_translated,
                    )
                )

    return matches


def _scan_any_external_subtitles_on_disk(
    video_path: str,
    exclude_code2: Optional[str] = None,
) -> list[ExternalSubtitleSource]:
    video_stem = os.path.splitext(os.path.basename(video_path))[0]
    prefix = f'{video_stem}.'
    exclude_tokens = _language_tokens_for(exclude_code2) if exclude_code2 else set()
    matches: list[ExternalSubtitleSource] = []
    seen_paths: set[str] = set()

    for folder in _candidate_subtitle_dirs(video_path):
        if not os.path.isdir(folder):
            continue
        try:
            entries = sorted(os.listdir(folder))
        except OSError:
            continue
        for entry in entries:
            full_path = os.path.join(folder, entry)
            if full_path in seen_paths or not os.path.isfile(full_path):
                continue
            stem, ext = os.path.splitext(entry)
            if ext.lower() not in EXTERNAL_SOURCE_EXTENSIONS:
                continue
            if stem == video_stem:
                seen_paths.add(full_path)
                matches.append(ExternalSubtitleSource(path=full_path, hi=False, forced=False, language_code2=None))
                continue
            if not stem.startswith(prefix):
                continue
            raw_tokens = [tok.lower() for tok in stem[len(prefix):].split('.') if tok]
            if not raw_tokens or raw_tokens == [_TRANSLATED_MARKER]:
                continue
            suffix_tokens, is_translated = _parse_external_suffix_tokens(raw_tokens)
            if not suffix_tokens or 'forced' in suffix_tokens:
                continue
            first_tok = suffix_tokens[0]
            if exclude_tokens and first_tok in exclude_tokens:
                continue
            detected_code2 = _normalize_external_language_token(first_tok)
            if exclude_code2 and detected_code2 == exclude_code2:
                continue
            hi_tokens = suffix_tokens if detected_code2 is None else suffix_tokens[1:]
            is_hi = any(tok in _HI_MARKERS for tok in hi_tokens)
            seen_paths.add(full_path)
            matches.append(
                ExternalSubtitleSource(
                    path=full_path,
                    hi=is_hi,
                    forced=False,
                    language_code2=detected_code2,
                    is_translated=is_translated,
                )
            )

    return matches


def find_external_source_subtitle(
    video_path: str,
    source_code2: str,
    existing_subtitles: Optional[list[dict]] = None,
    exclude_code2: Optional[str] = None,
) -> Optional[ExternalSubtitleSource]:
    """Locate an existing external subtitle (.srt/.ass/.ssa) in source_code2 (or any non-target when 'auto')."""
    is_auto = source_code2 == AUTO_SOURCE_LANG
    candidates: list[ExternalSubtitleSource] = []
    exclude_tokens = _language_tokens_for(exclude_code2) if exclude_code2 else set()

    for sub in existing_subtitles or []:
        path = sub.get('path')
        if not path or not os.path.isfile(path) or sub.get('forced'):
            continue
        if os.path.splitext(path)[1].lower() not in EXTERNAL_SOURCE_EXTENSIONS:
            continue
        raw_tokens = _extract_external_suffix_tokens(video_path, path)
        suffix_tokens, is_translated = _parse_external_suffix_tokens(raw_tokens or [])
        if is_auto:
            sub_code2 = _normalize_code2(sub.get('code2'))
            if sub_code2 is None and raw_tokens == [_TRANSLATED_MARKER]:
                continue
            if exclude_code2 and sub_code2 == exclude_code2:
                continue
            if sub_code2 is None and suffix_tokens:
                first_tok = suffix_tokens[0]
                if exclude_tokens and first_tok in exclude_tokens:
                    continue
                parsed_code2 = _normalize_external_language_token(first_tok)
                if exclude_code2 and parsed_code2 == exclude_code2:
                    continue
                sub_code2 = parsed_code2
            candidates.append(
                ExternalSubtitleSource(
                    path=path,
                    hi=bool(sub.get('hi')),
                    forced=False,
                    language_code2=sub_code2,
                    is_translated=is_translated,
                )
            )
        elif sub.get('code2') == source_code2:
            candidates.append(
                ExternalSubtitleSource(
                    path=path,
                    hi=bool(sub.get('hi')),
                    forced=False,
                    language_code2=source_code2,
                    is_translated=is_translated,
                )
            )

    if not candidates:
        if is_auto:
            candidates = _scan_any_external_subtitles_on_disk(video_path, exclude_code2=exclude_code2)
        else:
            candidates = _scan_external_subtitles_on_disk(video_path, source_code2)

    if not candidates:
        return None

    candidates.sort(
        key=lambda item: (
            item.is_translated,
            item.hi,
            item.language_code2 is None,
            EXTERNAL_SOURCE_EXTENSIONS.index(os.path.splitext(item.path)[1].lower()),
            item.path,
        )
    )
    return candidates[0]


def has_target_subtitle(
    video_path: str,
    target_code2: str,
    existing_subtitles: Optional[list[dict]] = None,
) -> bool:
    """Return True if a non-forced target subtitle already exists on disk or in indexed subtitles."""
    for sub in existing_subtitles or []:
        if sub.get('code2') != target_code2 or sub.get('forced'):
            continue
        path = sub.get('path')
        if path and os.path.isfile(path):
            return True
        if path is None and sub.get('embedded_track_id') is not None:
            return True

    return len(_scan_external_subtitles_on_disk(video_path, target_code2)) > 0


def _load_media_context(media_type: str, media_id: int):
    if media_type == 'episode':
        metadata = database.execute(
            select(
                TableEpisodes.path,
                TableEpisodes.sonarrSeriesId,
                TableEpisodes.season,
                TableEpisodes.episode,
                TableEpisodes.title,
                TableEpisodes.audio_language,
                TableShows.title.label('seriesTitle'),
                TableShows.imdbId,
                TableShows.tvdbId,
            )
            .join(TableShows, TableShows.sonarrSeriesId == TableEpisodes.sonarrSeriesId)
            .where(TableEpisodes.sonarrEpisodeId == media_id)
        ).first()
        if not metadata:
            return None, None, None
        video_path = path_mappings.path_replace(metadata.path)
        media_title = f'{metadata.seriesTitle} - S{metadata.season:02d}E{metadata.episode:02d}'
        return metadata, video_path, media_title

    metadata = database.execute(
        select(
            TableMovies.path,
            TableMovies.title,
            TableMovies.year,
            TableMovies.audio_language,
            TableMovies.imdbId,
            TableMovies.tmdbId,
        )
        .where(TableMovies.radarrId == media_id)
    ).first()
    if not metadata:
        return None, None, None
    video_path = path_mappings.path_replace_movie(metadata.path)
    media_title = f'{metadata.title} ({metadata.year})' if metadata.year else metadata.title
    return metadata, video_path, media_title


def _build_auto_translate_job_name(
    media_type: str,
    media_id: int,
    resolved_pairs: list[tuple[str, str]],
    metadata=None,
    video_path: Optional[str] = None,
) -> str:
    if metadata is None:
        try:
            metadata, loaded_video_path, _ = _load_media_context(media_type, media_id)
            if not video_path:
                video_path = loaded_video_path
        except Exception:
            logger.debug('Unable to load media context for auto-translate job name', exc_info=True)

    src_lang, dst_lang = resolved_pairs[0] if resolved_pairs else ('auto', '')
    provider = resolve_translator_chain()[0]
    return format_translation_job_name(
        media_type=media_type,
        from_lang=src_lang,
        to_lang=dst_lang,
        provider=provider,
        metadata=metadata,
        sonarr_series_id=getattr(metadata, 'sonarrSeriesId', None) if media_type == 'episode' else None,
        sonarr_episode_id=media_id if media_type == 'episode' else None,
        radarr_id=media_id if media_type != 'episode' else None,
        video_path=video_path,
    )


def auto_translate_media(
    media_type: str,
    media_id: int,
    trigger: str = 'manual',
    pairs: Optional[Iterable[str]] = None,
    original_format: Optional[bool] = None,
    job_id: Optional[int] = None,
) -> list[str]:
    """Run or enqueue automatic subtitle translation for an episode or movie."""
    if trigger == 'import' and not getattr(settings.translator, 'auto_translate_on_import', False):
        return []
    if trigger == 'manual' and not getattr(settings.translator, 'auto_translate_manual_enabled', True):
        raise AutoTranslationDisabledError('On-demand automatic translation is disabled in settings.')

    resolved_pairs = parse_auto_translate_pairs(pairs)
    if not resolved_pairs:
        return []

    if not job_id:
        jobs_queue.feed_jobs_pending_queue(
            job_name=_build_auto_translate_job_name(media_type, media_id, resolved_pairs),
            module='subtitles.tools.translate.auto_translate',
            func='auto_translate_media',
            args=[],
            kwargs={
                'media_type': media_type,
                'media_id': media_id,
                'trigger': trigger,
                'pairs': [f'{src}:{dst}' for src, dst in resolved_pairs],
                'original_format': original_format,
            },
            is_progress=True,
        )
        return []

    metadata = None
    video_path = None
    produced_files: list[str] = []
    translation_attempted = False

    try:
        metadata, video_path, _ = _load_media_context(media_type, media_id)

        if not metadata or not video_path or not os.path.isfile(video_path):
            logger.warning(
                f'BAZARR cannot auto-translate {media_type} {media_id}: media record or video file missing ({video_path}).'
            )
            return []

        preserve_format = (
            bool(getattr(settings.translator, 'auto_translate_original_format', True))
            if original_format is None
            else bool(original_format)
        )

        sonarr_series_id = metadata.sonarrSeriesId if media_type == 'episode' else None
        sonarr_episode_id = media_id if media_type == 'episode' else None
        radarr_id = media_id if media_type == 'movie' else None

        existing_subtitles = get_subtitles(
            sonarr_episode_id=sonarr_episode_id,
            radarr_id=radarr_id,
        )

        for source_lang, target_lang in resolved_pairs:
            if has_target_subtitle(video_path, target_lang, existing_subtitles=existing_subtitles):
                logger.debug(
                    f'BAZARR skipping auto-translation {source_lang}->{target_lang} for {video_path}: '
                    f'target subtitle already exists.'
                )
                continue

            ext_source = find_external_source_subtitle(
                video_path,
                source_lang,
                existing_subtitles=existing_subtitles,
                exclude_code2=target_lang,
            )

            try:
                if ext_source is not None:
                    effective_from_lang = (
                        ext_source.language_code2 or AUTO_SOURCE_LANG
                        if source_lang == AUTO_SOURCE_LANG
                        else source_lang
                    )
                    translation_attempted = True
                    dest_path = translate_subtitles_file(
                        video_path=video_path,
                        source_srt_file=ext_source.path,
                        from_lang=effective_from_lang,
                        to_lang=target_lang,
                        forced=False,
                        hi=ext_source.hi,
                        media_type=media_type,
                        sonarr_series_id=sonarr_series_id,
                        sonarr_episode_id=sonarr_episode_id,
                        radarr_id=radarr_id,
                        metadata=metadata,
                        original_format=preserve_format,
                        job_id=job_id,
                    )
                else:
                    embedded_track = find_embedded_source_track(
                        video_path,
                        source_lang,
                        exclude_code2=target_lang,
                    )
                    if embedded_track is None:
                        logger.debug(
                            f'BAZARR no external or compatible embedded {source_lang} subtitle found for {video_path}.'
                        )
                        continue

                    effective_from_lang = (
                        embedded_track.language_code2 or AUTO_SOURCE_LANG
                        if source_lang == AUTO_SOURCE_LANG
                        else source_lang
                    )
                    with tempfile.TemporaryDirectory(prefix='bazarr_auto_translate_') as temp_dir:
                        extracted_path = extract_embedded_track(
                            video_path,
                            embedded_track,
                            temp_dir,
                            effective_from_lang,
                        )
                        translation_attempted = True
                        dest_path = translate_subtitles_file(
                            video_path=video_path,
                            source_srt_file=extracted_path,
                            from_lang=effective_from_lang,
                            to_lang=target_lang,
                            forced=False,
                            hi=embedded_track.hi,
                            media_type=media_type,
                            sonarr_series_id=sonarr_series_id,
                            sonarr_episode_id=sonarr_episode_id,
                            radarr_id=radarr_id,
                            metadata=metadata,
                            original_format=preserve_format,
                            job_id=job_id,
                        )

                if dest_path:
                    produced_files.append(dest_path)
                    existing_subtitles = get_subtitles(
                        sonarr_episode_id=sonarr_episode_id,
                        radarr_id=radarr_id,
                    )
            except Exception as error:
                logger.error(
                    f'BAZARR auto-translation {source_lang}->{target_lang} failed for {video_path}: {error}',
                    exc_info=True,
                )

        return produced_files
    finally:
        if not translation_attempted:
            jobs_queue.update_job_name(
                job_id=job_id,
                new_job_name=_build_auto_translate_job_name(
                    media_type,
                    media_id,
                    resolved_pairs,
                    metadata=metadata,
                    video_path=video_path,
                ),
            )


def trigger_auto_translate_on_import(media_type: str, media_id: int, is_signalr: bool = False) -> bool:
    """Enqueue automatic translation for newly imported/indexed media if import trigger is active."""
    if not getattr(settings.translator, 'auto_translate_on_import', False):
        return False

    pairs = parse_auto_translate_pairs()
    if not pairs:
        return False

    queued = jobs_queue.feed_jobs_pending_queue(
        job_name=_build_auto_translate_job_name(media_type, media_id, pairs),
        module='subtitles.tools.translate.auto_translate',
        func='auto_translate_media',
        args=[],
        kwargs={
            'media_type': media_type,
            'media_id': media_id,
            'trigger': 'import',
        },
        is_progress=True,
        is_signalr=is_signalr,
    )
    return bool(queued)
