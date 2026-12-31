# coding=utf-8

from typing import Protocol

from subtitles.adaptive_searching import get_active_search_languages
from subtitles.serialization import parse_missing_subtitles, missing_subtitle_to_language_tuple
from subtitles.workflows import engine
from subtitles.workflows.model import MediaType


class WantedMedia(Protocol):
    path: str | None
    missing_subtitles_calculated: bool
    audio_language: str | None
    sceneName: str | None
    title: str | None
    profileId: int | None
    has_indexed_subtitles: bool
    has_incomplete_embedded_subtitles: bool


class WantedMovie(WantedMedia, Protocol):
    radarrId: int


class WantedEpisode(WantedMedia, Protocol):
    sonarrEpisodeId: int
    sonarrSeriesId: int
    season: int | None
    episode: int | None
    episodeTitle: str | None


class WantedSportsEvent(WantedMedia, Protocol):
    id: int
    sportarrLeagueId: int
    leagueTitle: str | None


def get_due_missing_languages(missing_subtitles, failed_attempts, adaptive_search_policy=None):
    desired_languages = parse_missing_subtitles(missing_subtitles)
    if not desired_languages:
        return []

    return get_active_search_languages(
        desired_languages,
        failed_attempts,
        adaptive_search_policy=adaptive_search_policy,
    )


def get_language_search_items(missing_languages):
    return [missing_subtitle_to_language_tuple(language) for language in missing_languages]


def wanted_search_can_run(providers_list: list[str] | None, media_type: MediaType) -> bool:
    """Tell whether a wanted search can do anything with the providers that are enabled and unthrottled.

    Without a provider, the search still runs the steps that need none (the embedded track translated by the
    fallback), when the settings allow one.

    :param providers_list: enabled and unthrottled providers.
    :param media_type: series, movie or sports.
    :return: ``True`` if the search can run.
    """
    return bool(providers_list) or engine.can_run_without_providers("scheduled", media_type)
