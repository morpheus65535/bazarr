# coding=utf-8
# fmt: off

import os
import sys
import logging
import subliminal

from typing import Any

from subzero.language import Language
from subliminal_patch.core import save_subtitles
from subliminal_patch.core_persistent import list_all_subtitles, download_subtitles
from subliminal_patch.score import compute_score, DEFAULT_SCORES

from languages.get_languages import alpha3_from_alpha2, alpha2_from_alpha3
from app.config import settings, get_array_from
from constants import HI_EXCLUDED
from utilities.helper import get_target_folder, force_unicode
from utilities.path_mappings import path_mappings
from app.database import (database, get_profiles_list, select, TableEpisodes, TableShows, get_audio_profile_languages,
                          get_profile_id, TableMovies)
from app.jobs_queue import JobCanceled, JobFailed, jobs_queue
from subtitles.processing import ProcessSubtitlesResult
from subtitles.workflows import custom as custom_workflow, publishing
from subtitles.workflows import engine, finalize
from subtitles.workflows.model import MediaType

from bazarr.subtitles.cache import subtitle_cache
from .pool import update_pools, _get_pool
from .utils import get_video, _get_lang_obj, _get_scores, _set_forced_providers
from .processing import process_subtitle
def _build_release_info(subtitle):
    releases = []
    if hasattr(subtitle, 'release_info') and subtitle.release_info is not None:
        for s_item in subtitle.release_info.split(','):
            if s_item.strip():
                releases.append(s_item)

    extra_release_info = getattr(subtitle, 'extra_release_info', None)
    if extra_release_info:
        releases.extend(extra_release_info)

    return releases


from .language_utils import format_episode_part, resolve_audio_language


@update_pools
def manual_search(path, profile_id, providers, sceneName, title, media_type, media_id=None):
    logging.debug(f'BAZARR Manually searching subtitles for this file: {path}')

    final_subtitles = []

    pool = _get_pool(media_type, profile_id)

    language_set, original_format, hi_excluded_keys = _get_language_obj(profile_id=profile_id)
    also_forced = any([x.forced for x in language_set])
    forced_required = all([x.forced for x in language_set])
    normal = not also_forced and not forced_required and all([not x.hi for x in language_set])
    _set_forced_providers(pool=pool, also_forced=also_forced, forced_required=forced_required)

    if providers:
        video = get_video(force_unicode(path), title, sceneName, providers=providers, media_type=media_type,
                          media_id=media_id)
    else:
        logging.info("BAZARR All providers are throttled")
        return 'All providers are throttled'
    if video:
        try:
            if providers:
                subtitles = list_all_subtitles([video], language_set, pool)
            else:
                logging.info("BAZARR All providers are throttled")
                return 'All providers are throttled'
        except Exception as e:
            logging.exception(f"BAZARR Error trying to get Subtitle list from provider for this file {path}: {str(e)}")
        else:
            subtitles_list = []
            minimum_score = settings.general.minimum_score
            minimum_score_movie = settings.general.minimum_score_movie
            score_handler = DEFAULT_SCORES['episode'] if media_type == "series" else DEFAULT_SCORES['movie']

            for s in subtitles[video]:
                if not normal and s.language not in language_set:
                    logging.debug(f"Skipping subtitle {s.language} because it's not requested")
                    continue

                # skip HI subtitles for excluded languages
                if (s.language.alpha3, s.language.forced) in hi_excluded_keys and s.hearing_impaired:
                    logging.debug(f"Skipping subtitle {s.language} because HI is excluded for this language")
                    continue

                try:
                    matches = s.matches if hasattr(s, 'matches') and isinstance(s.matches, set) and len(s.matches) \
                        else s.get_matches(video)
                    matches = {match for match in matches if match in score_handler.keys()}  # cleanup unwanted criterion
                except AttributeError:
                    continue

                # skip wrong season/episodes
                if media_type == "series":
                    can_verify_series = True
                    if not s.hash_verifiable and "hash" in matches:
                        can_verify_series = False

                    if can_verify_series and not {"series", "season", "episode"}.issubset(matches):
                        try:
                            logging.debug(f"BAZARR Skipping {s}, because it doesn't match our series/episode")
                        except TypeError:
                            logging.debug("BAZARR Ignoring invalid subtitles")
                        continue

                if s.hearing_impaired or normal:
                    matches.add('hearing_impaired')

                _, max_score, scores = _get_scores(media_type, minimum_score_movie, minimum_score)
                score, score_without_hash = compute_score(matches, s, video, hearing_impaired=s.hearing_impaired,)

                if 'hash' not in matches:
                    not_matched = scores - matches
                    not_matched = {match for match in not_matched if match in score_handler.keys()}
                    s.score = score_without_hash
                else:
                    matches = s.matches = {match for match in matches if match in ("hash", "hearing_impaired")}
                    s.score = score
                    not_matched = set()

                releases = _build_release_info(s)

                if s.uploader and s.uploader.strip():
                    s_uploader = s.uploader.strip()
                else:
                    s_uploader = None

                if original_format in (1, "1", "True", True):
                    s.use_original_format = True

                subtitles_list.append(
                    dict(score=round((score / max_score * 100), 2),
                         orig_score=score,
                         score_without_hash=score_without_hash,
                         forced=str(s.language.forced),
                         language=str(s.language.basename),
                         hearing_impaired=str(s.hearing_impaired),
                         provider=s.provider_name,
                         subtitle=subtitle_cache.store(s),
                         url=s.page_link,
                         original_format=s.use_original_format,
                         matches=list(matches),
                         dont_matches=list(not_matched),
                         release_info=releases,
                         uploader=s_uploader))

            final_subtitles = sorted(subtitles_list, key=lambda x: (x['orig_score'], x['score_without_hash']),
                                     reverse=True)
            logging.debug(f'BAZARR {len(final_subtitles)} Subtitles have been found for this file: {path}')
            logging.debug(f'BAZARR Ended searching Subtitles for this file: {path}')

    subliminal.region.backend.sync()

    return final_subtitles


@update_pools
def manual_download_subtitle(path: str, audio_language: str | None, hi: str, forced: str, subtitle: str,
                             provider: str, sceneName: str | None, title: str, media_type: MediaType,
                             use_original_format: Any, profile_id: int | None, job_id: int | None = None,
                             media_id: int | None = None) -> ProcessSubtitlesResult | str | None:
    """Download and save the subtitle the user picked, then run the final steps of the workflow of the media.

    With a custom workflow, its available final steps run, none of them required: the picked file is never
    removed. The mods of a first unconditional ``mods`` step are applied while saving. With the default workflow,
    the mods of the settings are applied while saving, then its final steps run.

    :param path: local path of the video file.
    :param audio_language: audio language of the media.
    :param hi: ``"True"`` to save the subtitle as hearing impaired.
    :param forced: ``"True"`` to save the subtitle as forced.
    :param subtitle: key of the subtitle in the search cache.
    :param provider: provider of the subtitle.
    :param sceneName: release name of the file.
    :param title: title of the media.
    :param media_type: series or movie.
    :param use_original_format: keep the format of the provider file.
    :param profile_id: languages profile id.
    :param job_id: id of the running job.
    :param media_id: episode or movie id.
    :return: the result to record, an error message, or ``None`` if nothing was processed.
    """
    logging.debug(f'BAZARR Manually downloading Subtitles for this file: {path}')

    if settings.general.utf8_encode:
        os.environ["SZ_KEEP_ENCODING"] = ""
    else:
        os.environ["SZ_KEEP_ENCODING"] = "True"

    subtitle = subtitle_cache.get(subtitle)
    if subtitle is None:
        logging.error("BAZARR Subtitle not found in cache (expired or invalid ID)")
        return 'Subtitle not found in cache. Please search again.'

    # check if trying to download HI for an excluded language
    if hi == 'True' and subtitle.hearing_impaired:
        profile = get_profiles_list(profile_id=profile_id)
        lang_alpha2 = alpha2_from_alpha3(subtitle.language.alpha3)
        for item in profile['items']:
            if item['language'] == lang_alpha2 and item['forced'] == ('True' if subtitle.language.forced else 'False'):
                if item['hi'] == HI_EXCLUDED:
                    logging.error(f"BAZARR Cannot download hearing-impaired subtitle for {lang_alpha2}: this language is set to exclude HI subtitles")
                    return 'Cannot download a hearing-impaired subtitle: this language is set to exclude HI subtitles.'
                break

    if hi == 'True':
        subtitle.language.hi = True
    else:
        subtitle.language.hi = False
    if forced == 'True':
        subtitle.language.forced = True
    else:
        subtitle.language.forced = False
    if use_original_format in (1, "1", "True", True):
        subtitle.use_original_format = True

    workflow = engine.media_final_steps_workflow(media_type, media_id)
    if workflow is None:
        subtitle.mods = get_array_from(settings.general.subzero_mods)
    else:
        subtitle.mods = list(custom_workflow.save_time_mods(workflow.final_steps))
    video = get_video(force_unicode(path), title, sceneName, providers={provider}, media_type=media_type,
                      media_id=media_id)
    if video:
        try:
            if provider:
                download_subtitles([subtitle], _get_pool(media_type, profile_id))
                logging.debug(f'BAZARR Subtitles file downloaded for this file: {path}')
            else:
                logging.info("BAZARR All providers are throttled")
                return 'All providers are throttled'
        except JobCanceled:
            raise
        except Exception:
            logging.exception(f'BAZARR Error downloading Subtitles for this file {path}')
            return 'Error downloading Subtitles'
        else:
            if not subtitle.is_valid():
                logging.error(f"BAZARR Downloaded subtitles isn't valid for this file: {path}")
                return "Downloaded subtitles isn't valid. Check log."
            try:
                chmod = int(settings.general.chmod, 8) if not sys.platform.startswith(
                    'win') and settings.general.chmod_enabled else None
                saved_subtitles = save_subtitles(video.original_path, [subtitle],
                                                 single=settings.general.single_language,
                                                 tags=None,  # fixme
                                                 m49_language_tag=settings.general.use_m49_language_tag,
                                                 directory=get_target_folder(path),
                                                 chmod=chmod,
                                                 formats=(subtitle.format,),
                                                 path_decoder=force_unicode)
            except Exception as e:
                logging.exception(f'BAZARR Error saving Subtitles file to disk for this file {path}: {str(e)}')
                return 'Error saving Subtitles file to disk'
            else:
                if saved_subtitles:
                    _, max_score, _ = _get_scores(media_type)
                    for saved_subtitle in saved_subtitles:
                        context = None
                        if workflow is not None:
                            context = publishing.final_steps_context("manual_pick", media_type, path, audio_language,
                                                                     job_id, workflow=workflow)
                            context.save_mods = tuple(subtitle.mods)
                        processed_subtitle = process_subtitle(subtitle=saved_subtitle, media_type=media_type,
                                                              audio_language=audio_language, is_upgrade=False,
                                                              is_manual=True, path=path, max_score=max_score,
                                                              job_id=job_id, context=context)
                        if processed_subtitle:
                            return processed_subtitle
                        else:
                            logging.debug(f"BAZARR unable to process this subtitles: {subtitle}")
                            continue
                else:
                    logging.error(
                        f"BAZARR Tried to manually download a Subtitles for file: {path} but we weren't able to do "
                        f"(probably throttled by {subtitle.provider_name}. Please retry later or select a Subtitles "
                        f"from another provider.")
                    return 'Something went wrong, check the logs for error'

    subliminal.region.backend.sync()

    logging.debug(f'BAZARR Ended manually downloading Subtitles for file: {path}')


def _fail_manual_download_job(job_id, job_details, error_message):
    jobs_queue.update_job_name(job_id=job_id,
                               new_job_name=f"Failed to manually download Subtitles for {job_details}: {error_message}")
    raise JobFailed(error_message)


def episode_manually_download_specific_subtitle(sonarr_series_id: int, sonarr_episode_id: int, hi: str, forced: str,
                                                use_original_format: str, selected_provider: str, subtitle: str,
                                                job_id: int | None = None) -> Any:
    """Download the subtitle the user picked for an episode, then record it.

    Without a job id, the call is queued as a job and returns. The final steps run through the workflow engine in
    ``process_subtitle``; the result is then indexed, logged as a manual download and notified, then published
    (``finalize.record`` runs the synchronization job or the publication).

    :param sonarr_series_id: Sonarr series id.
    :param sonarr_episode_id: Sonarr episode id.
    :param hi: ``"True"`` to save the subtitle as hearing impaired.
    :param forced: ``"True"`` to save the subtitle as forced.
    :param use_original_format: keep the format of the provider file.
    :param selected_provider: provider of the subtitle.
    :param subtitle: key of the subtitle in the search cache.
    :param job_id: id of the running job.
    :return: the queued job, ``('', 204)`` on success, or an error message and status if the episode is unknown.
    :raises JobFailed: if the download failed.
    """
    if not job_id:
        return jobs_queue.add_job_from_function("Manually downloading Subtitles",is_progress=False)

    episodeInfo = database.execute(
        select(
            TableEpisodes.audio_language,
            TableEpisodes.path,
            TableEpisodes.sceneName,
            TableEpisodes.season,
            TableEpisodes.episode,
            TableEpisodes.title.label('episodeTitle'),
            TableShows.title)
        .select_from(TableEpisodes)
        .join(TableShows)
        .where(TableEpisodes.sonarrEpisodeId == sonarr_episode_id)) \
        .first()

    if not episodeInfo:
        return 'Episode not found', 404

    title = episodeInfo.title
    season_part = format_episode_part(episodeInfo.season)
    episode_part = format_episode_part(episodeInfo.episode)
    job_details = f"{title} - S{season_part}E{episode_part} - {episodeInfo.episodeTitle}"
    jobs_queue.update_job_name(job_id=job_id, new_job_name=f"Manually downloading Subtitles for {job_details}")
    episodePath = path_mappings.path_replace(episodeInfo.path)
    sceneName = episodeInfo.sceneName or None

    audio_language = resolve_audio_language(get_audio_profile_languages(episodeInfo.audio_language), fallback=None)

    try:
        result = manual_download_subtitle(episodePath, audio_language, hi, forced, subtitle, selected_provider,
                                          sceneName, title, 'series', use_original_format,
                                          profile_id=get_profile_id(episode_id=sonarr_episode_id), job_id=job_id,
                                          media_id=sonarr_episode_id)
    except OSError:
        _fail_manual_download_job(job_id=job_id, job_details=job_details,
                                  error_message='Unable to save subtitles file')
    else:
        if isinstance(result, str):
            _fail_manual_download_job(job_id=job_id, job_details=job_details, error_message=result)
        elif result:
            finalize.record('series', result, 2, sonarr_episode_id, sonarr_series_id)
            jobs_queue.update_job_name(job_id=job_id,
                                       new_job_name=f"Manually downloaded Subtitles for {job_details}")
            return '', 204
        else:
            _fail_manual_download_job(job_id=job_id, job_details=job_details,
                                      error_message='Something went wrong, check the logs for error')


def movie_manually_download_specific_subtitle(radarr_id: int, hi: str, forced: str, use_original_format: str,
                                              selected_provider: str, subtitle: str,
                                              job_id: int | None = None) -> Any:
    """Download the subtitle the user picked for a movie, then record it.

    Without a job id, the call is queued as a job and returns. The final steps run through the workflow engine in
    ``process_subtitle``; the result is then indexed, logged as a manual download and notified, then published
    (``finalize.record`` runs the synchronization job or the publication).

    :param radarr_id: Radarr movie id.
    :param hi: ``"True"`` to save the subtitle as hearing impaired.
    :param forced: ``"True"`` to save the subtitle as forced.
    :param use_original_format: keep the format of the provider file.
    :param selected_provider: provider of the subtitle.
    :param subtitle: key of the subtitle in the search cache.
    :param job_id: id of the running job.
    :return: the queued job, ``('', 204)`` on success, or an error message and status if the movie is unknown.
    :raises JobFailed: if the download failed.
    """
    if not job_id:
        return jobs_queue.add_job_from_function("Manually downloading Subtitles", is_progress=False)

    movieInfo = database.execute(
        select(TableMovies.title,
               TableMovies.year,
               TableMovies.path,
               TableMovies.sceneName,
               TableMovies.audio_language)
        .where(TableMovies.radarrId == radarr_id)) \
        .first()

    if not movieInfo:
        return 'Movie not found', 404

    title = movieInfo.title
    job_details = f"{title} ({movieInfo.year})"
    jobs_queue.update_job_name(job_id=job_id, new_job_name=f"Manually downloading Subtitles for {job_details}")
    moviePath = path_mappings.path_replace_movie(movieInfo.path)
    sceneName = movieInfo.sceneName or None

    audio_language = resolve_audio_language(get_audio_profile_languages(movieInfo.audio_language), fallback=None)

    try:
        result = manual_download_subtitle(moviePath, audio_language, hi, forced, subtitle, selected_provider,
                                          sceneName, title, 'movie', use_original_format,
                                          profile_id=get_profile_id(movie_id=radarr_id), job_id=job_id,
                                          media_id=radarr_id)
    except OSError:
        _fail_manual_download_job(job_id=job_id, job_details=job_details,
                                  error_message='Unable to save subtitles file')
    else:
        if isinstance(result, str):
            _fail_manual_download_job(job_id=job_id, job_details=job_details, error_message=result)
        elif result:
            finalize.record('movie', result, 2, radarr_id)
            jobs_queue.update_job_name(job_id=job_id,
                                       new_job_name=f"Manually downloaded Subtitles for {job_details}")
            return '', 204
        else:
            _fail_manual_download_job(job_id=job_id, job_details=job_details,
                                      error_message='Something went wrong, check the logs for error')


def _get_language_obj(profile_id):
    language_set = set()
    hi_excluded_keys = set()

    try:
        normalized_profile_id = int(profile_id)
    except (TypeError, ValueError):
        return language_set, False, hi_excluded_keys

    profile = get_profiles_list(profile_id=normalized_profile_id)
    if not isinstance(profile, dict):
        return language_set, False, hi_excluded_keys

    language_items = profile.get('items')
    if not isinstance(language_items, list):
        language_items = []
    original_format = profile.get('originalFormat', False)

    for language in language_items:
        if not isinstance(language, dict):
            continue

        forced = language.get('forced')
        hi = language.get('hi')
        language_code = language.get('language')
        if not isinstance(language_code, str) or not language_code.strip():
            continue

        lang = alpha3_from_alpha2(language_code)
        if not lang:
            continue

        try:
            lang_obj = _get_lang_obj(lang)
        except (AttributeError, TypeError, ValueError):
            continue

        forced = forced is True or forced == "True"
        if forced:
            lang_obj = Language.rebuild(lang_obj, forced=True)

        if hi is True or hi == "True":
            lang_obj = Language.rebuild(lang_obj, hi=True)
        elif hi == HI_EXCLUDED:
            hi_excluded_keys.add((lang, forced))

        language_set.add(lang_obj)

    return language_set, original_format, hi_excluded_keys
