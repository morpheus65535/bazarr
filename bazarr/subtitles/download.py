# coding=utf-8
# fmt: off

import os
import sys
import logging
import subliminal

from subzero.language import Language
from subliminal_patch.core import save_subtitles
from subliminal_patch.core_persistent import download_best_subtitles
from subliminal_patch.exceptions import SubtitleNotSaved

from app.config import settings, get_array_from
from app.database import (TableEpisodes, TableMovies, TableSportsEvents, TableMissingSubtitles, database, select, get_profiles_list,
                          get_subtitles, get_sports_subtitles)
from app.jobs_queue import jobs_queue
from constants import HI_EXCLUDED
from utilities.path_mappings import path_mappings
from utilities.helper import get_target_folder, force_unicode
from languages.custom_lang import CustomLanguage
from languages.get_languages import alpha3_from_alpha2, alpha2_from_alpha3
from subtitles.serialization import parse_missing_subtitles, missing_subtitle_to_language_tuple

from app.get_providers import blacklist_subtitle

from .pool import update_pools, _get_pool, _get_embedded_pool
from .utils import get_video, _get_lang_obj, _get_scores, _set_forced_providers
from .processing import process_subtitle
from .tools.translate.main import translate_subtitles_file


def _find_embedded_fallback_source(video, source_language, media_type):
    """Find the indexed embedded track for the configured fallback source language."""
    source_alpha3 = alpha3_from_alpha2(source_language)
    if not source_alpha3:
        return None

    if media_type == 'series':
        episode_id = getattr(video, 'sonarrEpisodeId', None)
        if not episode_id:
            return None
        subtitles = get_subtitles(sonarr_episode_id=episode_id)
    elif media_type == 'sports':
        sports_event_id = getattr(video, 'sportsEventId', None)
        if not sports_event_id:
            return None
        subtitles = get_sports_subtitles(sports_event_id=sports_event_id)
    else:
        radarr_id = getattr(video, 'radarrId', None)
        if not radarr_id:
            return None
        subtitles = get_subtitles(radarr_id=radarr_id)

    return next((subtitle for subtitle in subtitles
                 if subtitle['embedded_track_id'] is not None and subtitle['code3'] == source_alpha3), None)


def _translate_fallback_source(video_path, source_srt_file, from_lang, to_lang, forced, hi, media_type,
                               sonarr_series_id, sonarr_episode_id, radarr_id, original_format, job_id,
                               sportarr_league_id=None, sports_event_id=None):
    translated_path = translate_subtitles_file(
        video_path=video_path,
        source_srt_file=source_srt_file,
        from_lang=from_lang,
        to_lang=to_lang,
        forced=forced,
        hi=hi,
        media_type=media_type,
        sonarr_series_id=sonarr_series_id,
        sonarr_episode_id=sonarr_episode_id,
        radarr_id=radarr_id,
        metadata=None,
        original_format=original_format,
        job_id=job_id,
        sportarr_league_id=sportarr_league_id,
        sports_event_id=sports_event_id)
    if translated_path:
        from subtitles.indexer.series import store_subtitles
        from subtitles.indexer.movies import store_subtitles_movie
        from subtitles.indexer.sports import store_subtitles_sports
        if media_type == 'episode':
            store_subtitles(sonarr_episode_id)
        elif media_type == 'sports':
            store_subtitles_sports(sports_event_id)
        else:
            store_subtitles_movie(radarr_id)
    return translated_path


def _extract_and_translate_embedded_fallback(subtitles_id, video_path, from_lang, to_lang, forced, hi,
                                             media_type, sonarr_series_id, sonarr_episode_id, radarr_id,
                                             original_format, job_id=None, sportarr_league_id=None,
                                             sports_event_id=None):
    """Extract an indexed embedded track with Bazarr's shared helper, then translate it."""
    if not job_id:
        jobs_queue.add_job_from_function(
            f'Extracting and translating fallback subtitles from {from_lang.upper()} to {to_lang.upper()}',
            is_progress=True)
        return True

    from subtitles.embedded import extract_embedded_subtitle
    source_path = extract_embedded_subtitle(subtitles_id=subtitles_id,
                                            media_type=media_type,
                                            job_id=job_id,
                                            filename_suffix='.extracted')
    if not source_path:
        return None

    return _translate_fallback_source(video_path=video_path,
                                      source_srt_file=source_path,
                                      from_lang=from_lang,
                                      to_lang=to_lang,
                                      forced=forced,
                                      hi=hi,
                                      media_type=media_type,
                                      sonarr_series_id=sonarr_series_id,
                                      sonarr_episode_id=sonarr_episode_id,
                                      radarr_id=radarr_id,
                                      original_format=original_format,
                                      job_id=job_id,
                                      sportarr_league_id=sportarr_league_id,
                                      sports_event_id=sports_event_id)


def _profile_code2(language: Language) -> str:
    """Return the code2 of a language as profiles, the translator and the HI/forced lookup use it.

    A custom language returns its own code (pb, zt or ea). Any other language returns the alpha2 of its alpha3.
    ``alpha2_from_alpha3`` alone would turn Portuguese (Brazil) into pt.

    :param language: The subzero Language object to convert.
    :return: The two-letter code used in profiles.
    """
    custom = CustomLanguage.from_value(language.basename, "language")
    return custom.alpha2 if custom else alpha2_from_alpha3(language.alpha3)


def _translation_media_type(media_type):
    # The translation tools name a series item an episode.
    return {'series': 'episode', 'sports': 'sports'}.get(media_type, 'movie')


@update_pools
def generate_subtitles(path, languages, audio_language, sceneName, title, media_type, profile_id,
                       forced_minimum_score=None, is_upgrade=False, check_if_still_required=False,
                       previous_subtitles_to_delete=None, job_id=None, fallback_allowed=False,
                       attempted_languages=None, media_id=None):
    if not languages:
        return None

    logging.debug(f'BAZARR Searching subtitles for this file: {path}')

    if settings.general.utf8_encode:
        os.environ["SZ_KEEP_ENCODING"] = ""
    else:
        os.environ["SZ_KEEP_ENCODING"] = "True"

    pool = _get_pool(media_type, profile_id)
    providers = pool.providers

    language_items_by_object = {} if attempted_languages is not None else None
    language_set = _get_language_obj(
        languages=languages,
        language_items_by_object=language_items_by_object,
    )
    profile = get_profiles_list(profile_id=profile_id)
    if not profile or not isinstance(profile, dict):
        logging.warning(f"BAZARR unable to get subtitle profile (profile_id={profile_id})")
        return None
    original_format = profile.get('originalFormat', '')
    hi_required = "force HI" if all([x.hi for x in language_set]) else "don't prefer"
    also_forced = any([x.forced for x in language_set])
    forced_required = all([x.forced for x in language_set])
    _set_forced_providers(pool=pool, also_forced=also_forced, forced_required=forced_required)

    try:
        video = get_video(force_unicode(path), title, sceneName, providers=providers, media_type=media_type,
                          media_id=media_id)
    except ValueError as e:
        logging.exception(f'BAZARR Unable to get video object for {path}: {e}')
        return None

    if video:
        if media_type == 'sports':
            minimum_score = settings.general.minimum_score_sports
        else:
            minimum_score = settings.general.minimum_score
        minimum_score_movie = settings.general.minimum_score_movie
        min_score, max_score, scores = _get_scores(media_type, minimum_score_movie, minimum_score)

        subz_mods = get_array_from(settings.general.subzero_mods)
        saved_any = False

        if providers:
            if forced_minimum_score:
                min_score = int(forced_minimum_score) + 1
            for language in language_set:
                # confirm if language is still missing or if cutoff has been reached
                if check_if_still_required and language not in reload_missing_languages_from_db(path, media_type):
                    # cutoff has been reached
                    logging.debug(f"BAZARR this language ({parse_language_object(language)}) is ignored because cutoff "
                                  f"has been reached during this search.")
                    continue
                else:
                    if attempted_languages is not None:
                        attempted_languages.add(language_items_by_object[language])

                    # resolve per-language hearing_impaired mode from profile
                    profile_code2 = _profile_code2(language)
                    hi_mode = "don't prefer"
                    for item in profile['items']:
                        if item['language'] == profile_code2 \
                                and item['forced'] == ("True" if language.forced else "False") \
                                and (item['hi'] == "True") == bool(language.hi):
                            if item['hi'] == "True":
                                hi_mode = "force HI"
                            elif item['hi'] == HI_EXCLUDED:
                                hi_mode = "force non-HI"
                            break

                    # the translation fallback targets the profile language itself (pb, not pt)
                    fallback_to_lang = _profile_code2(language)

                    try:
                        downloaded_subtitles = None

                        # When "prefer embedded" is enabled, search the embedded
                        # provider first: an embedded track comes from the media
                        # file itself, so it always matches the release. If it
                        # satisfies this language, skip the external providers.
                        if settings.embeddedsubtitles.prefer_embedded:
                            embedded_pool = _get_embedded_pool(media_type, profile_id)
                            if embedded_pool is not None:
                                downloaded_subtitles = download_best_subtitles(
                                    videos={video},
                                    languages={language},
                                    pool_instance=embedded_pool,
                                    min_score=int(min_score),
                                    hearing_impaired=hi_mode,
                                    use_original_format=original_format in (1, "1", "True", True),
                                    fallback_allowed=fallback_allowed)
                                if downloaded_subtitles and any(downloaded_subtitles.values()):
                                    logging.debug(f"BAZARR found an embedded subtitle for "
                                                  f"{parse_language_object(language)}; skipping external providers.")

                        if not (downloaded_subtitles and any(downloaded_subtitles.values())):
                            downloaded_subtitles = download_best_subtitles(videos={video},
                                                                           languages={language},
                                                                           pool_instance=pool,
                                                                           min_score=int(min_score),
                                                                           hearing_impaired=hi_mode,
                                                                           use_original_format=original_format in (1, "1", "True", True),
                                                                           fallback_allowed=fallback_allowed)

                        # An upgrade only looks for a better provider subtitle. A translation is never an upgrade of
                        # the existing subtitle, so the fallback is not used.
                        if (not is_upgrade and
                                not (downloaded_subtitles and any(downloaded_subtitles.values())) and
                                settings.translator.translate_fallback_enabled and
                                fallback_to_lang != settings.translator.translate_fallback_source_language):
                            downloaded_subtitles = download_best_subtitles(
                                videos={video},
                                languages={Language(alpha3_from_alpha2(settings.translator.translate_fallback_source_language))},
                                pool_instance=pool,
                                min_score=int(min_score),
                                hearing_impaired=hi_mode,
                                use_original_format=original_format in (1, "1", "True", True),
                                fallback_allowed=fallback_allowed)
                            if downloaded_subtitles and any(downloaded_subtitles.values()):
                                logging.info(f'BAZARR translating fallback subtitle '
                                             f'{settings.translator.translate_fallback_source_language} to '
                                             f'{fallback_to_lang}')
                            else:
                                embedded_source = _find_embedded_fallback_source(
                                    video,
                                    settings.translator.translate_fallback_source_language,
                                    media_type)
                                if embedded_source:
                                    try:
                                        translated_path = _extract_and_translate_embedded_fallback(
                                            subtitles_id=embedded_source['id'],
                                            video_path=path,
                                            from_lang=settings.translator.translate_fallback_source_language,
                                            to_lang=fallback_to_lang,
                                            forced=language.forced,
                                            hi=language.hi,
                                            media_type=_translation_media_type(media_type),
                                            sonarr_series_id=getattr(video, 'sonarrSeriesId', None),
                                            sonarr_episode_id=getattr(video, 'sonarrEpisodeId', None),
                                            radarr_id=getattr(video, 'radarrId', None),
                                            sportarr_league_id=getattr(video, 'sportarrLeagueId', None),
                                            sports_event_id=getattr(video, 'sportsEventId', None),
                                            original_format=original_format in (1, "1", "True", True),
                                            job_id=job_id)
                                        if translated_path:
                                            saved_any = True
                                            logging.info(f'BAZARR translating embedded fallback subtitle '
                                                         f'{settings.translator.translate_fallback_source_language} to '
                                                         f'{fallback_to_lang}')
                                    except Exception:
                                        logging.exception('BAZARR failed translating embedded fallback subtitle')
                                    # The extractor has already saved and indexed the source file. Do not
                                    # pass it through save_subtitles a second time.
                                    continue
                                logging.info(f'BAZARR no indexed embedded {settings.translator.translate_fallback_source_language} '
                                             f'subtitle found for {path}')
                    except Exception as e:
                        logging.exception(f'BAZARR Error downloading Subtitles for this file {path}: {str(e)}')
                        return None

                if downloaded_subtitles:
                    for video, subtitles in downloaded_subtitles.items():
                        if not subtitles:
                            continue

                        subtitle_formats = set()
                        for s in subtitles:
                            s.mods = subz_mods
                            subtitle_formats.add(s.format)

                        try:
                            fld = get_target_folder(path)
                            chmod = int(settings.general.chmod, 8) if not sys.platform.startswith(
                                'win') and settings.general.chmod_enabled else None
                            saved_subtitles = save_subtitles(video.original_path, subtitles,
                                                             single=settings.general.single_language,
                                                             tags=None,  # fixme
                                                             m49_language_tag=settings.general.use_m49_language_tag,
                                                             directory=fld,
                                                             chmod=chmod,
                                                             formats=subtitle_formats,
                                                             path_decoder=force_unicode
                                                             )
                        # for decode/reencode errors and subtitles the mods can't parse ONLY, add the subtitles file to the
                        # blacklist so they're not re-tried endlessly. Purposely doesn't catch anything else as an IO error etc
                        # should not blacklist a file. UnicodeError handles UnicodeEncodeError, UnicodeDecodeError and
                        # UnicodeTranslateError cases.
                        except (UnicodeError, SubtitleNotSaved) as e:
                            logging.exception(
                                f'BAZARR Cannot decode or parse Subtitles file for this file {path}: {str(e)}')
                            _blacklist_unusable_subtitles(video, subtitles, media_type, language,
                                                          getattr(e, 'bazarr_failed_subtitle', None))
                        except Exception as e:
                            logging.exception(
                                f'BAZARR Error saving Subtitles file to disk for this file {path}: {str(e)}')
                        else:
                            saved_any = True
                            # Remove the replaced subtitle only once its replacement is on disk, and never when
                            # the upgrade wrote to the same path. Only a subtitle in the language being upgraded
                            # replaces it, never one in another language (such as a fallback source).
                            replacements = [s for s in saved_subtitles if s.language.basename == language.basename]
                            if is_upgrade and previous_subtitles_to_delete and replacements:
                                _remove_superseded_subtitle(previous_subtitles_to_delete, replacements,
                                                            subtitle_formats)
                            for subtitle in saved_subtitles:
                                if (settings.translator.translate_fallback_enabled and
                                        fallback_to_lang != settings.translator.translate_fallback_source_language and
                                        _profile_code2(subtitle.language) ==
                                        settings.translator.translate_fallback_source_language):
                                    try:
                                        fallback_source = subtitle.storage_path
                                        _translate_fallback_source(
                                            video_path=path,
                                            source_srt_file=fallback_source,
                                            from_lang=settings.translator.translate_fallback_source_language,
                                            to_lang=fallback_to_lang,
                                            forced=language.forced,
                                            hi=language.hi,
                                            media_type=_translation_media_type(media_type),
                                            sonarr_series_id=getattr(video, 'sonarrSeriesId', None),
                                            sonarr_episode_id=getattr(video, 'sonarrEpisodeId', None),
                                            radarr_id=getattr(video, 'radarrId', None),
                                            sportarr_league_id=getattr(video, 'sportarrLeagueId', None),
                                            sports_event_id=getattr(video, 'sportsEventId', None),
                                            original_format=original_format in (1, "1", "True", True),
                                            job_id=job_id)
                                    except Exception:
                                        logging.exception('BAZARR failed translating fallback subtitle; '
                                                          'keeping downloaded source subtitle')
                                        continue
                                    # The translated sidecar has the target-language filename and is indexed
                                    # on the next scan. Never delete or overwrite the downloaded source.
                                    continue
                                if "hash" in subtitle.matches:
                                    # make matches set cleaner for history purpose when hash matches
                                    subtitle.matches = {match for match in subtitle.matches
                                                        if match in ("hash", "hearing_impaired")}
                                processed_subtitle = process_subtitle(subtitle=subtitle, media_type=media_type,
                                                                      audio_language=audio_language,
                                                                      is_upgrade=is_upgrade, is_manual=False,
                                                                      path=path, max_score=max_score, job_id=job_id)
                                if not processed_subtitle:
                                    logging.debug(f"BAZARR unable to process this subtitles: {subtitle}")
                                    continue
                                yield processed_subtitle
        else:
            logging.info("BAZARR All providers are throttled")
            return None

        if not saved_any:
            logging.debug(f'BAZARR No Subtitles were found for this file: {path}')
            return None

    subliminal.region.backend.sync()

    logging.debug(f'BAZARR Ended searching Subtitles for file: {path}')


def _blacklist_unusable_subtitles(video, subtitles, media_type, language, failed_subtitle=None):
    # A subtitle we cannot decode or parse will be downloaded and fail to save again,
    # so record it as bad rather than retrying it forever.
    ids = {
        'radarrId': getattr(video, 'radarrId', None),
        'sonarrSeriesId': getattr(video, 'sonarrSeriesId', None),
        'sonarrEpisodeId': getattr(video, 'sonarrEpisodeId', None),
        'sportarrLeagueId': getattr(video, 'sportarrLeagueId', None),
        'sportsEventId': getattr(video, 'sportsEventId', None),
    }

    # save_subtitles tags the exception with the subtitle it choked on. Without
    # that tag we cannot tell which one failed, so fall back to the whole batch.
    for subtitle in [failed_subtitle] if failed_subtitle is not None else subtitles:
        logging.info(f'BAZARR blacklisting unusable subtitle {subtitle.id} from {subtitle.provider_name}')
        blacklist_subtitle(subtitle.provider_name, subtitle.id, media_type, ids, language)


def _remove_superseded_subtitle(previous_path: str, saved_subtitles: list, formats: set[str]) -> None:
    """Delete the subtitle that an upgrade replaced, unless the upgrade wrote to the same file.

    Must run only after a successful save. ``save_subtitles`` writes one file per format but keeps
    only the last path in ``storage_path``, so every format's path is rebuilt from the stem. A
    candidate is the same file when both paths exist and are identical on disk (this also covers
    case differences on case-insensitive filesystems, symlinks and hardlinks). Otherwise the
    normalized absolute paths are compared.

    A file tagged ``.forced`` is never deleted by a replacement that is not forced. Otherwise the upgrade
    job would swap a forced subtitle for a normal one and the missing-subtitles search would download the
    forced one again, in a loop.

    :param previous_path: path of the subtitle being replaced.
    :param saved_subtitles: subtitles returned by ``save_subtitles``.
    :param formats: formats requested from ``save_subtitles``.
    :return: None
    """
    previous_is_forced = os.path.splitext(os.path.splitext(previous_path)[0])[1] == '.forced'
    if previous_is_forced and not any(getattr(subtitle.language, 'forced', False) for subtitle in saved_subtitles):
        return

    for subtitle in saved_subtitles:
        stem = os.path.splitext(subtitle.storage_path)[0]
        for fmt in formats:
            written = stem + ('.srt' if fmt == 'srt' else f'.{fmt}')
            if os.path.exists(previous_path) and os.path.exists(written):
                try:
                    if os.path.samefile(previous_path, written):
                        return
                    continue
                except OSError:
                    pass
            if os.path.normcase(os.path.abspath(previous_path)) == os.path.normcase(os.path.abspath(written)):
                return
    try:
        os.remove(previous_path)
    except OSError:
        pass


def _get_language_obj(languages, language_items_by_object=None):
    # A list, not a set: searches follow the order of the input, which is the profile priority
    language_set = []

    if not isinstance(languages, (set, list)):
        languages = [languages]

    for language in languages:
        lang, hi_item, forced_item = language
        language_item = (lang, hi_item, forced_item)

        # Always use alpha2 in API Request
        lang = alpha3_from_alpha2(lang)

        lang_obj = _get_lang_obj(lang)

        if forced_item == "True":
            lang_obj = Language.rebuild(lang_obj, forced=True)
        if hi_item == "True":
            lang_obj = Language.rebuild(lang_obj, hi=True)

        if lang_obj not in language_set:
            language_set.append(lang_obj)
        if language_items_by_object is not None:
            language_items_by_object[lang_obj] = language_item

    return language_set


def parse_language_object(language):
    if isinstance(language, Language):
        hi = ":hi" if language.hi else ""
        forced = ":forced" if language.forced else ""
        return language.basename + hi + forced
    else:
        return language


def _reverse_path(path, media_type):
    if media_type == 'series':
        return path_mappings.path_replace_reverse(path)
    elif media_type == 'sports':
        return path_mappings.path_replace_reverse_sports(path)
    return path_mappings.path_replace_reverse_movie(path)


def reload_missing_languages_from_db(path, media_type):
    """Reload the current normalized missing-language rows for a media path."""
    if media_type == 'series':
        confirmed_missing_subs = database.execute(
            select(TableEpisodes.sonarrEpisodeId)
            .where(TableEpisodes.path == path_mappings.path_replace_reverse(path)))\
            .first()
        media_id = confirmed_missing_subs.sonarrEpisodeId if confirmed_missing_subs else None
    elif media_type == 'sports':
        confirmed_missing_subs = database.execute(
            select(TableSportsEvents.id)
            .where(TableSportsEvents.path == path_mappings.path_replace_reverse_sports(path)))\
            .first()
        media_id = confirmed_missing_subs.id if confirmed_missing_subs else None
    else:
        confirmed_missing_subs = database.execute(
            select(TableMovies.radarrId)
            .where(TableMovies.path == path_mappings.path_replace_reverse_movie(path)))\
            .first()
        media_id = confirmed_missing_subs.radarrId if confirmed_missing_subs else None

    if not confirmed_missing_subs:
        reversed_path = _reverse_path(path, media_type)
        logging.debug(f"BAZARR no media with this path have been found in database: {reversed_path}")
        return []

    languages = [
        missing_subtitle_to_language_tuple(language)
        for language in database.execute(
            select(TableMissingSubtitles.language)
            .where(TableMissingSubtitles.media_type == media_type)
            .where(TableMissingSubtitles.media_id == media_id)
        ).scalars()
    ]

    return _get_language_obj(languages=languages)
