# coding=utf-8

import logging
import os
import srt
import datetime

from typing import Union

from app.config import settings
from subzero.language import Language
from subliminal_patch.score import MAX_SCORES
from languages.custom_lang import CustomLanguage
from languages.get_languages import alpha3_from_alpha2, language_from_alpha2, language_from_alpha3
from subtitles.processing import ProcessSubtitlesResult
from utilities.path_mappings import path_mappings

from app.database import TableShows, TableEpisodes, TableMovies, database, select

logger = logging.getLogger(__name__)


def validate_translation_params(video_path, source_srt_file, from_lang, to_lang):
    """Validate translation parameters."""
    if not os.path.exists(source_srt_file):
        raise FileNotFoundError(f"Source subtitle file not found: {source_srt_file}")

    if not from_lang or not to_lang:
        raise ValueError("Source and target languages must be specified")

    if from_lang.strip().lower() == to_lang.strip().lower():
        raise ValueError("Source and target languages must differ")

    return True


def resolve_translation_source(subtitles, subtitles_path, subtitles_id, language_validator=alpha3_from_alpha2):
    """
    Resolve the source language for a translate request from the subtitles list returned by
    `get_subtitles(...)`.

    A translate target is either an external file (identified by its `path`) or an embedded track
    (identified by its subtitles database `id`). For the embedded case the matched track id is
    returned so the caller can extract it to an external file before translating.

    :param language_validator: callable used to validate the resolved language code2. Defaults to
        `alpha3_from_alpha2`; injected mainly for unit testing.
    :return: tuple ``(from_language, embedded_subtitle_id)`` where ``embedded_subtitle_id`` is
        ``None`` for an external subtitle.
    :raises ValueError: with an API-friendly message if the source cannot be identified, is not a
        valid language, or the supplied id does not point to an embedded track.
    """
    if subtitles_path:
        for external_subtitles in subtitles:
            if external_subtitles['path'] == subtitles_path:
                from_language = external_subtitles['code2']
                if from_language and language_validator(from_language):
                    return from_language, None
                break
    elif subtitles_id is not None:
        for embedded_subtitles in subtitles:
            if embedded_subtitles['id'] == subtitles_id:
                if embedded_subtitles.get('embedded_track_id') is None:
                    raise ValueError('Selected subtitle is not an embedded track')
                from_language = embedded_subtitles['code2']
                if from_language and language_validator(from_language):
                    return from_language, subtitles_id
                break

    raise ValueError('Invalid source language code')


# Subtitle extensions that Bazarr can produce a translated file in. The Google and Lingarr
# translators go through pysubs2, which honours the destination path extension; the Gemini
# translator only handles SRT (see get_translation_extension below).
SUPPORTED_TRANSLATION_EXTENSIONS = ('.srt', '.ass', '.ssa', '.vtt')


def get_translation_extension(source_srt_file, original_format, translator_type):
    """
    Return the extension to use for the translated subtitle file.

    When ``original_format`` is true and the source has a supported text-based extension, that
    extension is preserved so a ``.ass``/``.vtt`` source is translated into a ``.ass``/``.vtt``
    file instead of always being converted to ``.srt``. The Gemini translator reads and writes
    SRT only, so for any non-SRT source it falls back to ``.srt``.
    """
    if not original_format:
        return '.srt'

    src_ext = os.path.splitext(source_srt_file)[1].lower()
    if src_ext not in SUPPORTED_TRANSLATION_EXTENSIONS:
        return '.srt'

    if translator_type == 'gemini' and src_ext != '.srt':
        logger.info(f'Gemini translator cannot preserve the {src_ext} format; falling back to .srt '
                    f'for {source_srt_file}')
        return '.srt'

    return src_ext


def convert_language_codes(to_lang, forced=False, hi=False):
    """Convert and validate language codes."""
    orig_to_lang = to_lang
    to_lang = alpha3_from_alpha2(to_lang)

    # Check custom languages first: babelfish accepts some of their codes (e.g. 'spl') as-is, which would
    # bypass the mapping to the official language and region and produce wrong subtitle filenames.
    custom_lang_obj = CustomLanguage.from_value(to_lang, "alpha3")
    if custom_lang_obj:
        lang_obj = CustomLanguage.subzero_language(custom_lang_obj)
    else:
        try:
            lang_obj = Language(to_lang)
        except ValueError:
            raise ValueError(f'Unable to translate to {to_lang}')

    if forced:
        lang_obj = Language.rebuild(lang_obj, forced=True)
    if hi:
        lang_obj = Language.rebuild(lang_obj, hi=True)

    return lang_obj, orig_to_lang


def format_source_language_name(from_lang):
    """Return display name for source language, handling 'auto' cleanly."""
    if not from_lang:
        return 'Unknown'
    if str(from_lang).strip().lower() == 'auto':
        return 'Auto-detected'
    return language_from_alpha2(from_lang) or str(from_lang)


def format_provider_display_name(provider):
    """Return human-readable translator provider label for Jobs Queue."""
    normalized = str(provider or '').strip().lower()
    mapping = {
        'google_translate': 'Google Translate',
        'google': 'Google Translate',
        'lingarr': 'Lingarr',
        'gemini': 'Gemini',
        'openai_compatible': 'OpenAI Compatible',
        'openai': 'OpenAI Compatible',
        'deepseek': 'OpenAI Compatible',
        'opencode': 'OpenAI Compatible',
        'libretranslate': 'LibreTranslate',
        'libre_translate': 'LibreTranslate',
    }
    if normalized in mapping:
        return mapping[normalized]
    return normalized.replace('_', ' ').title() if normalized else 'Google Translate'


def _extract_metadata_field(metadata, *field_names):
    if metadata is None:
        return None
    for name in field_names:
        if isinstance(metadata, dict):
            value = metadata.get(name)
        else:
            value = getattr(metadata, name, None)
        if value is not None and value != '':
            return value
    return None


def format_translation_job_name(
    media_type,
    from_lang,
    to_lang,
    provider=None,
    metadata=None,
    sonarr_series_id=None,
    sonarr_episode_id=None,
    radarr_id=None,
    video_path=None,
):
    """Format a user-friendly Jobs Queue label for episode or movie translation jobs."""
    normalized_type = str(media_type or '').strip().lower()
    is_episode = normalized_type == 'episode'

    name = None
    season = None
    episode = None

    if is_episode:
        name = _extract_metadata_field(metadata, 'seriesTitle', 'series_title')
        season = _extract_metadata_field(metadata, 'season')
        episode = _extract_metadata_field(metadata, 'episode')

        if not name or season is None or episode is None:
            try:
                if sonarr_episode_id is not None:
                    row = database.execute(
                        select(
                            TableShows.title.label('seriesTitle'),
                            TableEpisodes.season,
                            TableEpisodes.episode,
                        )
                        .join(TableShows, TableShows.sonarrSeriesId == TableEpisodes.sonarrSeriesId)
                        .where(TableEpisodes.sonarrEpisodeId == sonarr_episode_id)
                    ).first()
                    if row is not None:
                        if not name:
                            name = getattr(row, 'seriesTitle', None)
                        if season is None:
                            season = getattr(row, 'season', None)
                        if episode is None:
                            episode = getattr(row, 'episode', None)
                if not name and sonarr_series_id is not None:
                    series_row = database.execute(
                        select(TableShows.title).where(TableShows.sonarrSeriesId == sonarr_series_id)
                    ).first()
                    if series_row is not None:
                        name = getattr(series_row, 'title', None)
            except Exception:
                logger.debug('Unable to resolve episode job title from DB', exc_info=True)
    else:
        name = _extract_metadata_field(metadata, 'title')
        if not name and radarr_id is not None:
            try:
                movie_row = database.execute(
                    select(TableMovies.title).where(TableMovies.radarrId == radarr_id)
                ).first()
                if movie_row is not None:
                    name = getattr(movie_row, 'title', None)
            except Exception:
                logger.debug('Unable to resolve movie job title from DB', exc_info=True)

    if not name:
        if video_path:
            name = os.path.splitext(os.path.basename(video_path))[0]
        else:
            fallback_id = sonarr_episode_id if is_episode else radarr_id
            name = f"{normalized_type or 'media'} {fallback_id}".strip() if fallback_id is not None else (
                normalized_type or 'media'
            )

    src = str(from_lang or 'auto').strip().lower()
    dst = str(to_lang or '').strip().lower()
    provider_label = format_provider_display_name(
        provider or getattr(settings.translator, 'translator_type', None) or 'google_translate'
    )

    if is_episode and season is not None and episode is not None:
        return f'{name} {season}:{episode} {src}->{dst} ({provider_label})'
    return f'{name} {src}->{dst} ({provider_label})'


def create_process_result(message, video_path, orig_to_lang, forced, hi, dest_srt_file, media_type, provider=None):
    """Create a ProcessSubtitlesResult object with common parameters."""
    if media_type == 'episode':
        prr = path_mappings.path_replace_reverse
        score = int((settings.translator.default_score / 100) * MAX_SCORES['episode'])
    else:
        prr = path_mappings.path_replace_reverse_movie
        score = int((settings.translator.default_score / 100) * MAX_SCORES['movie'])

    return ProcessSubtitlesResult(
        message=message,
        reversed_path=prr(video_path),
        downloaded_language_code2=orig_to_lang,
        downloaded_provider=provider,
        score=score,
        forced=forced,
        subtitle_id=None,
        reversed_subtitles_path=prr(dest_srt_file),
        hearing_impaired=hi
    )


def add_translator_info(dest_srt_file, info):
    if settings.translator.translator_info:
        # The info cue is injected via the SRT library, so it only applies to .srt outputs.
        # For other formats (.ass/.vtt) we skip it rather than risk corrupting the file.
        if os.path.splitext(dest_srt_file)[1].lower() != '.srt':
            logger.debug(f'Skipping translator info cue for non-SRT file: {dest_srt_file}')
            return

        # Load the SRT content
        with open(dest_srt_file, "r", encoding="utf-8") as f:
            srt_content = f.read()

        # Parse subtitles
        subtitles = list(srt.parse(srt_content))

        if subtitles:
            first_start = subtitles[0].start
        else:
            # If no subtitles exist, set an arbitrary end time for the info subtitle
            first_start = datetime.timedelta(seconds=5)

        # Determine the end time as the minimum of first_start and 5s
        end_time = min(first_start, datetime.timedelta(seconds=5))

        # If end time is exactly 5s, start at 1s. Otherwise, start at 0s.
        if end_time == datetime.timedelta(seconds=5):
            start_time = datetime.timedelta(seconds=1)
        else:
            start_time = datetime.timedelta(seconds=0)

        # Add the info subtitle
        new_sub = srt.Subtitle(
            index=1,  # temporary, will be reindexed
            start=start_time,
            end=end_time,
            content=info
        )
        subtitles.insert(0, new_sub)

        # Re-index and sort
        subtitles = list(srt.sort_and_reindex(subtitles))

        with open(dest_srt_file, "w", encoding="utf-8") as f:
            f.write(srt.compose(subtitles))


def get_description(media_type, radarr_id, sonarr_series_id):
    try:
        if media_type in ('movies', 'movie'):
            movie = database.execute(
                select(TableMovies.title, TableMovies.imdbId, TableMovies.year, TableMovies.overview)
                .where(TableMovies.radarrId == radarr_id)
            ).first()

            if movie:
                return (f"You will translate movie that is called {movie.title} from {movie.year} "
                        f"and it has IMDB ID = {movie.imdbId}. Its overview: {movie.overview}")
            else:
                logger.info(f"No movie found for this radarr_id: {radarr_id}")
                return ""

        else:
            series = database.execute(
                select(TableShows.title, TableShows.imdbId, TableShows.year, TableShows.overview)
                .where(TableShows.sonarrSeriesId == sonarr_series_id)
            ).first()

            if series:
                return (f"You will translate TV show that is called {series.title} from {series.year} "
                        f"and it has IMDB ID = {series.imdbId}. Its overview: {series.overview}")
            else:
                logger.info(f"No series found for this sonarr_series_id: {sonarr_series_id}")
                return ""
    except Exception:
        logger.exception("Problem with getting media info")
        return ""


def get_title(
        media_type: str,
        radarr_id: Union[int, None] = None,
        sonarr_series_id: Union[int, None] = None,
        sonarr_episode_id: Union[int, None] = None
) -> str:
    try:
        if media_type in ("movies", "movie"):
            if radarr_id is None:
                return ""

            movie_row = database.execute(
                select(TableMovies.title).where(TableMovies.radarrId == radarr_id)
            ).first()

            if movie_row is None:
                return ""

            title_attr = getattr(movie_row, "title", None)
            if title_attr is None:
                return ""

            movie_title = str(title_attr).strip()
            if movie_title == "":
                return ""

            return movie_title

        # Handle series
        if sonarr_series_id is None:
            return ""

        series_row = database.execute(
            select(TableShows.title).where(TableShows.sonarrSeriesId == sonarr_series_id)
        ).first()

        if series_row is None:
            return ""

        series_title_attr = getattr(series_row, "title", None)
        if series_title_attr is None:
            return ""

        series_title = str(series_title_attr).strip()
        if series_title == "":
            return ""

        # If episode ID is provided, get episode details and format as "Series - S##E## - Episode Title"
        if sonarr_episode_id is not None:
            episode_row = database.execute(
                select(TableEpisodes.season, TableEpisodes.episode, TableEpisodes.title)
                .where(TableEpisodes.sonarrEpisodeId == sonarr_episode_id)
            ).first()

            if episode_row is not None:
                season = getattr(episode_row, "season", None)
                episode = getattr(episode_row, "episode", None)
                episode_title = getattr(episode_row, "title", None)

                if season is not None and episode is not None:
                    season_str = f"S{season:02d}"
                    episode_str = f"E{episode:02d}"

                    full_title = f"{series_title} - {season_str}{episode_str}"

                    if episode_title and str(episode_title).strip():
                        full_title += f" - {str(episode_title).strip()}"

                    return full_title

        return series_title

    except Exception:
        logger.exception("Problem with getting title")
        return ""
