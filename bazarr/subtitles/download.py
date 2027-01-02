# coding=utf-8
# fmt: off
"""Public entry point of the automatic subtitle search.

``generate_subtitles`` keeps its signature and delegates the search to the workflow engine. The languages of a
search are parsed here, and the missing languages reloaded here for the cutoff check.
"""

import logging
from collections.abc import Iterator
from typing import Any

from subzero.language import Language

from app.database import TableEpisodes, TableMovies, TableSportsEvents, TableMissingSubtitles, database, select
from utilities.path_mappings import path_mappings
from languages.get_languages import alpha3_from_alpha2
from subtitles.serialization import missing_subtitle_to_language_tuple
from subtitles.processing import ProcessSubtitlesResult
from subtitles.workflows import engine
from subtitles.workflows.model import MediaType, Origin
# Kept importable from this module for its callers and tests.
from subtitles.workflows.steps.embedded import (  # noqa: F401
    extract_and_translate_embedded_fallback as _extract_and_translate_embedded_fallback,
    find_embedded_fallback_source as _find_embedded_fallback_source)
from subtitles.workflows.steps.providers import (  # noqa: F401
    _blacklist_unusable_subtitles, _remove_superseded_subtitle, parse_language_object)
from subtitles.workflows.steps.translate import (  # noqa: F401
    profile_code2 as _profile_code2, translate_fallback_source as _translate_fallback_source)

from .pool import update_pools
from .utils import _get_lang_obj


@update_pools
def generate_subtitles(path: str, languages: Any, audio_language: str | None, sceneName: str | None,
                       title: str | None, media_type: MediaType, profile_id: int | None,
                       forced_minimum_score: Any = None, is_upgrade: bool = False,
                       check_if_still_required: bool = False, previous_subtitles_to_delete: str | None = None,
                       job_id: int | None = None, fallback_allowed: bool = False, attempted_languages: set | None = None,
                       media_id: int | None = None,
                       origin: Origin | None = None) -> Iterator[ProcessSubtitlesResult]:
    """Search, save and process subtitles for a video through the workflow engine, one language at a time.

    Each processed subtitle is yielded once it is on disk; the caller records it before the generator resumes.

    :param path: local path of the video file.
    :param languages: ``(code2, hi, forced)`` tuples, in priority order.
    :param audio_language: audio language of the media.
    :param sceneName: release name of the file.
    :param title: title of the media.
    :param media_type: series, movie or sports.
    :param profile_id: languages profile id.
    :param forced_minimum_score: minimum score an upgrade must exceed.
    :param is_upgrade: the search upgrades an existing subtitle; the origin is then ``upgrade``.
    :param check_if_still_required: reload the missing languages before each language and skip those whose cutoff
        was reached during the search.
    :param previous_subtitles_to_delete: upgrade only: subtitle replaced by the new one.
    :param job_id: id of the running job.
    :param fallback_allowed: whether the providers may use Whisper as a last resort.
    :param attempted_languages: if given, receives the tuple of each language that was searched.
    :param media_id: id given to ``get_video``.
    :param origin: what started the search; ``scheduled`` when not given.
    :return: generator of the processed subtitles.
    """
    if not languages:
        return None

    # Both helpers are looked up at call time, so a replacement of the module attribute applies.
    yield from engine.run_download(path, languages, audio_language, sceneName, title, media_type, profile_id,
                                   origin=engine.resolve_origin(origin, is_upgrade),
                                   language_parser=_get_language_obj,
                                   missing_languages=reload_missing_languages_from_db if check_if_still_required
                                   else None,
                                   forced_minimum_score=forced_minimum_score,
                                   previous_subtitles_to_delete=previous_subtitles_to_delete,
                                   job_id=job_id,
                                   fallback_allowed=fallback_allowed,
                                   attempted_languages=attempted_languages,
                                   media_id=media_id)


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
