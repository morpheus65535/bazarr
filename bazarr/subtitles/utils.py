# coding=utf-8
# fmt: off

import logging
import os
import json

from subliminal import Video
from subzero.language import Language
from subzero.video import parse_video
from guessit.jsonutils import GuessitEncoder
from subliminal_patch.score import MAX_SCORES, DEFAULT_SCORES

from app.config import settings
from languages.custom_lang import CustomLanguage
from app.database import get_profiles_list
from .video_hash_cache import video_hash_cache

from .refiners import registered as registered_refiners


def get_video(path, title, sceneName, providers=None, media_type="movie", media_id=None):
    """
    Construct `Video` instance
    :param path: path to video
    :param title: series/movie title
    :param sceneName: sceneName
    :param providers: provider list for selective hashing
    :param media_type: movie/series
    :return: `Video` instance
    """
    hints = {"title": title, "type": "movie" if media_type == "movie" else "episode"}

    try:
        logging.debug(f'BAZARR guessing video object using video file path: {path}')
        skip_hashing = settings.general.skip_hashing
        hash_cache = video_hash_cache(path, media_type, media_id) if providers and not skip_hashing else None
        video = parse_video(path, hints=hints, skip_hashing=skip_hashing, dry_run=False, providers=providers,
                            hash_cache=hash_cache)
        if isinstance(sceneName, str):
            normalized_scene_name = sceneName.strip()
        else:
            normalized_scene_name = ""

        if normalized_scene_name and normalized_scene_name.lower() != "none":
            # Refine the video object using the sceneName and update the video object accordingly.
            scenename_with_extension = normalized_scene_name + os.path.splitext(path)[1]
            logging.debug(f'BAZARR guessing video object using scene name: {scenename_with_extension}')
            scenename_video = parse_video(scenename_with_extension, hints=hints, dry_run=True)
            refine_video_with_scenename(initial_video=video, scenename_video=scenename_video)
            sync_original_series_from_scenename(initial_video=video, scenename_video=scenename_video,
                                                media_type=media_type)
            logging.debug('BAZARR resulting video object once refined using scene name: %s',
                          json.dumps(vars(video), cls=GuessitEncoder, indent=4, ensure_ascii=False))

        for key, refiner in registered_refiners.items():
            logging.debug("Running refiner: %s", key)
            if key == "ffprobe":
                refiner(path, video, require_streams=bool(providers and "embeddedsubtitles" in providers),
                        media_type=media_type, media_id=media_id)
            else:
                refiner(path, video)

        logging.debug('BAZARR is using these video object properties: %s', json.dumps(vars(video),
                                                                                      cls=GuessitEncoder, indent=4,
                                                                                      ensure_ascii=False))
        return video

    except Exception as error:
        logging.exception("BAZARR Error (%s) trying to get video information for this file: %s", error, path)


def _get_download_code3(subtitle):
    if not subtitle or not subtitle.language:
        return ''
    custom = CustomLanguage.from_value(subtitle.language, "language")
    if custom is None:
        return subtitle.language.alpha3 if hasattr(subtitle.language, 'alpha3') else ''
    return custom.alpha3


def _get_lang_obj(alpha3):
    sub = CustomLanguage.from_value(alpha3, "alpha3")
    if sub is None:
        return Language(alpha3)

    return sub.subzero_language()


def _get_scores(media_type, min_movie=None, min_ep=None):
    # get_video builds a sports event as an episode. The database refiner gives
    # it the league, the season and the episode that Sportarr stores. So it is
    # scored as an episode.
    series = media_type in ("series", "sports")
    handler = DEFAULT_SCORES['episode'] if series else DEFAULT_SCORES['movie']

    max_score = MAX_SCORES['episode' if series else 'movie']

    min_movie = min_movie if min_movie is not None else (max_score / 2)
    min_ep = min_ep if min_ep is not None else (2/3 * max_score)
    min_score = min_ep if series else min_movie

    return (
        int(max_score * min_score / 100),
        int(max_score),
        handler.keys(),
    )


def get_ban_list(profile_id):
    if profile_id:
        profile = get_profiles_list(profile_id)
        if profile:
            return {'must_contain': profile.get('mustContain') or [],
                    'must_not_contain': profile.get('mustNotContain') or []}
    return None


def _set_forced_providers(pool, also_forced=False, forced_required=False):
    # TODO: maybe a separate pool for forced configs? also_foreign/only_foreign is hardcoded
    # in get_providers and this causes updating the pool on every call
    if also_forced and forced_required:
        logging.debug('also_forced and forced_required cannot be both True. also_forced will prevail.')
        forced_required = False


def refine_video_with_scenename(initial_video, scenename_video):
    if not initial_video or not scenename_video:
        return initial_video
    for key, value in vars(scenename_video).items():
        if value and getattr(initial_video, key, None) in [None, (), {}, []]:
            setattr(initial_video, key, value)
    return initial_video


def sync_original_series_from_scenename(initial_video: Video, scenename_video: Video, media_type: str) -> Video:
    """Take ``original_series`` from the scene name for episodes.

    ``original_series`` is ``False`` whenever the file name carries a year, so a year found in a renamed path
    (for example ``Series (2025) - S01E01``) disables the year-less release match even though the release name
    has no year. The scene name is the release name, so it decides this flag. ``year`` itself is left untouched
    and keeps coming from the path or database.

    :param initial_video: video built from the file path, updated in place.
    :param scenename_video: video built from the scene name.
    :param media_type: ``"movie"`` or ``"series"``. Movies are not changed.
    :return: the updated ``initial_video``.
    """
    if media_type == "movie" or not initial_video or not scenename_video:
        return initial_video
    if not hasattr(scenename_video, "original_series"):
        return initial_video
    initial_video.original_series = scenename_video.original_series
    return initial_video
