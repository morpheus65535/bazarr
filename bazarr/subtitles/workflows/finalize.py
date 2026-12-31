# coding=utf-8
"""What follows a subtitle written to disk: UI events, recording and publishing.

:func:`announce` sends the UI events that accompany a new result. :func:`record` indexes the file, writes history
and sends the Apprise notification. :func:`publish` informs Sonarr or Radarr, the media servers and the external
webhook. None of them calls another one, so the caller chooses their order.

A result is always recorded before it is published. What the workflow still has to do once the result is recorded
(the synchronization job, the steps after it and the publication) travels with the result as a
:class:`PendingPublication`. :func:`record` runs it once the recording is done, even if the recording raised; a
caller that records a result itself, or drops one without recording it, calls :func:`complete`.
"""

import logging
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal

from app.config import settings
from app.event_handler import event_stream
from app.notifier import send_notifications, send_notifications_movie, send_notifications_sports
from jellyfin.operations import jellyfin_refresh_item
from plex.operations import plex_refresh_item, plex_set_episode_added_date_now, plex_set_movie_added_date_now
from radarr.history import history_log_movie
from radarr.notify import notify_radarr
from sonarr.history import history_log
from sonarr.notify import notify_sonarr
from sportarr.history import history_log_sports
from sportarr.media_refresh import refresh_sports_media_servers
from subtitles.indexer.movies import store_subtitles_movie
from subtitles.indexer.series import store_subtitles
from subtitles.indexer.sports import store_subtitles_sports
from utilities.autopulse_webhook import call_external_webhook

from subtitles.workflows.model import MediaType

if TYPE_CHECKING:
    from subtitles.processing import ProcessSubtitlesResult

#: UI events a caller of :func:`record` sends on top of the history event.
FollowUp = Literal["none", "wanted", "upgrade"]

#: History actions started by the user (manual download and upload), subject to ``dont_notify_manual_actions``.
_MANUAL_ACTIONS = (2, 4)


class PendingPublication:
    """What follows the recording of a result: the synchronization hand-off, the steps after it and the publication.

    It runs at most once, whichever caller or thread asks first.
    """

    def __init__(self, action: Callable[[], None]) -> None:
        """Wrap the action to run once the result is recorded.

        :param action: the rest of the workflow, ending with the publication.
        :return: None
        """
        self._action: Callable[[], None] | None = action
        self._lock = threading.Lock()

    @property
    def done(self) -> bool:
        """Tell whether the action already ran (or is running).

        :return: ``True`` once :meth:`run` was called.
        """
        return self._action is None

    def run(self) -> None:
        """Run the action, unless it already ran. An exception of the action propagates; it is not run again.

        :return: None
        """
        with self._lock:
            action, self._action = self._action, None
        if action is not None:
            action()


def complete(*results: Any) -> None:
    """Run the pending publication of each result, once.

    Every result is completed even if one of them raises; the first error is raised at the end.

    :param results: processed results; one without a pending publication (or ``None``) is ignored.
    :return: None
    """
    error: BaseException | None = None
    for result in results:
        pending = getattr(result, 'pending_publication', None)
        if pending is None:
            continue
        try:
            pending.run()
        except Exception as e:
            if error is None:
                error = e
            else:
                logging.exception(f'BAZARR Error publishing a subtitle: {e}')
    if error is not None:
        raise error


def history_action(result: Any, default: int) -> int:
    """Return the history action a result is recorded with.

    A result of the workflow engine can carry its own action (6 for a translation, 1 for a subtitle downloaded to
    be translated), which replaces the action of the caller.

    :param result: processed result.
    :param default: action of the caller (1 downloaded, 2 manually downloaded, 3 upgraded, 4 uploaded).
    :return: the action of the result, else ``default``.
    """
    action = getattr(result, 'history_action', None)
    return action if isinstance(action, int) else default


def announce(media_type: MediaType, media_id: int, parent_id: int | None = None, upload: bool = False) -> None:
    """Send the UI events of a new subtitle, before it is indexed and recorded.

    :param media_type: series, movie or sports.
    :param media_id: Sonarr episode id, Radarr movie id or sports event id.
    :param parent_id: Sonarr series id or Sportarr league id; ``None`` for a movie.
    :param upload: send the events of a manual upload instead of those of a download.
    :return: None
    """
    if media_type == 'series':
        event_stream(type='series', action='update', payload=parent_id)
        if not upload:
            event_stream(type="episode-history")
        event_stream(type='episode-wanted', action='delete', payload=media_id)
    elif media_type == 'sports':
        if upload:
            event_stream(type='sports-league', action='update', payload=parent_id)
        else:
            event_stream(type='sports-event-history')
        event_stream(type='sports-event-wanted', action='delete', payload=media_id)
    else:
        if upload:
            event_stream(type='movie', action='update', payload=media_id)
        else:
            event_stream(type="movie-history")
        event_stream(type='movie-wanted', action='delete', payload=media_id)


def record(media_type: MediaType, result: "ProcessSubtitlesResult", action: int, media_id: int,
           parent_id: int | None = None, upgraded_from_id: int | None = None, fake_provider: str | None = None,
           fake_score: int | None = None, follow_up: FollowUp = "none") -> None:
    """Index the media, write the history row and send the Apprise notification, then complete the result.

    The pending publication of the result (see :func:`complete`) runs afterwards, also when recording raised.

    :param media_type: series, movie or sports.
    :param result: result of the download, pick, upgrade or upload.
    :param action: history action: 1 downloaded, 2 manually downloaded, 3 upgraded, 4 uploaded. A result carrying
        its own action (see :func:`history_action`) is recorded with it instead.
    :param media_id: Sonarr episode id, Radarr movie id or sports event id.
    :param parent_id: Sonarr series id or Sportarr league id; ``None`` for a movie.
    :param upgraded_from_id: history id of the subtitle an upgrade replaced; ignored for a result carrying its own
        action, which replaced nothing.
    :param fake_provider: provider name stored instead of the one of the result (upload).
    :param fake_score: score stored instead of the one of the result (upload).
    :param follow_up: extra UI events of the caller: ``wanted`` for the wanted search, ``upgrade`` for the
        upgrade job, ``none`` for every other caller.
    :return: None
    """
    recorded_action = history_action(result, action)
    if recorded_action != action:
        upgraded_from_id = None
    try:
        _record(media_type, result, recorded_action, media_id, parent_id, upgraded_from_id, fake_provider,
                fake_score, follow_up)
    finally:
        complete(result)


def _record(media_type: MediaType, result: "ProcessSubtitlesResult", action: int, media_id: int,
            parent_id: int | None, upgraded_from_id: int | None, fake_provider: str | None,
            fake_score: int | None, follow_up: FollowUp) -> None:
    """Index the media, write the history row and send the Apprise notification.

    :param media_type: series, movie or sports.
    :param result: result of the download, pick, upgrade or upload.
    :param action: history action.
    :param media_id: Sonarr episode id, Radarr movie id or sports event id.
    :param parent_id: Sonarr series id or Sportarr league id; ``None`` for a movie.
    :param upgraded_from_id: history id of the subtitle an upgrade replaced.
    :param fake_provider: provider name stored instead of the one of the result.
    :param fake_score: score stored instead of the one of the result.
    :param follow_up: extra UI events of the caller.
    :return: None
    """
    history_options: dict[str, Any] = {
        key: value for key, value in (('upgraded_from_id', upgraded_from_id),
                                      ('fake_provider', fake_provider),
                                      ('fake_score', fake_score))
        if value is not None
    }
    notify = hasattr(result, 'message') and not (action in _MANUAL_ACTIONS
                                                 and settings.general.dont_notify_manual_actions)

    if media_type == 'series':
        store_subtitles(media_id)
        history_log(action, parent_id, media_id, result, **history_options)
        if notify:
            send_notifications(parent_id, media_id, result.message)
        if follow_up == "wanted":
            event_stream(type='series', action='update', payload=parent_id)
            event_stream(type='episode-wanted', action='delete', payload=media_id)
        elif follow_up == "upgrade":
            event_stream(type="episode-history")
    elif media_type == 'sports':
        store_subtitles_sports(media_id)
        history_log_sports(action, parent_id, media_id, result, **history_options)
        if notify:
            send_notifications_sports(parent_id, media_id, result.message)
        if follow_up == "wanted":
            event_stream(type='sports-league', action='update', payload=parent_id)
            event_stream(type='sports-event-wanted', action='delete', payload=media_id)
    else:
        store_subtitles_movie(media_id)
        history_log_movie(action, media_id, result, **history_options)
        if notify:
            send_notifications_movie(media_id, result.message)
        if follow_up == "wanted":
            event_stream(type='movie-wanted', action='delete', payload=media_id)
        elif follow_up == "upgrade":
            event_stream(type="movie-history")


def publish(media_type: MediaType, path: str, metadata: Any, subtitle_path: str | None = None,
            language: str | None = None, arr: bool = True, media_servers: bool = True,
            external_webhook: bool = True, movie_refresh_first: bool = False) -> None:
    """Tell Sonarr or Radarr, the media servers and the external webhook about a new subtitle.

    The three groups can be requested in separate calls, as upload does.

    :param media_type: series, movie or sports.
    :param path: local path of the video file.
    :param metadata: database row of the media. Series: ``sonarrSeriesId``, ``imdbId``, ``tvdbId``, ``season``
        and ``episode``. Movie: ``radarrId``, ``imdbId`` and ``tmdbId``. Not read for sports.
    :param subtitle_path: local path of the subtitle, for the external webhook.
    :param language: language name of the subtitle, for the external webhook.
    :param arr: notify Sonarr or Radarr. A sports event has neither: its media server refresh takes this place.
    :param media_servers: update Plex and Jellyfin for a series or a movie.
    :param external_webhook: call the external webhook.
    :param movie_refresh_first: for a movie, refresh the Plex item before setting its added date (upload order).
    :return: None
    """
    if media_type == 'sports':
        if arr:
            # Sportarr does not index subtitles, so only the media servers need to know.
            refresh_sports_media_servers(path)
    else:
        if arr:
            if media_type == 'series':
                notify_sonarr(metadata.sonarrSeriesId)
            else:
                notify_radarr(metadata.radarrId)
        if media_servers:
            if media_type == 'series':
                _refresh_episode(metadata)
            else:
                _refresh_movie(metadata, refresh_first=movie_refresh_first)

    if external_webhook:
        call_external_webhook(
            subtitle_path=subtitle_path,
            media_path=path,
            language=language,
            media_type=media_type,
            action_type='add'
        )


def _refresh_episode(metadata: Any) -> None:
    """Update Plex and Jellyfin for an episode, as enabled in the settings.

    :param metadata: database row of the episode and its series.
    :return: None
    """
    if settings.general.use_plex is True:
        if settings.plex.update_series_library is True:
            # Use specific item refresh instead of full library scan
            plex_refresh_item(metadata.imdbId, is_movie=False, season=metadata.season, episode=metadata.episode)
        if settings.plex.set_episode_added is True:
            plex_set_episode_added_date_now(metadata)
    if settings.general.use_jellyfin is True:
        if settings.jellyfin.update_series_library is True:
            jellyfin_refresh_item(metadata.imdbId, is_movie=False, season=metadata.season,
                                  episode=metadata.episode, tvdb_id=metadata.tvdbId)


def _refresh_movie(metadata: Any, refresh_first: bool) -> None:
    """Update Plex and Jellyfin for a movie, as enabled in the settings.

    :param metadata: database row of the movie.
    :param refresh_first: refresh the Plex item before setting its added date.
    :return: None
    """
    if settings.general.use_plex is True:
        if not refresh_first and settings.plex.set_movie_added is True:
            plex_set_movie_added_date_now(metadata)
        if settings.plex.update_movie_library is True:
            # Use specific item refresh instead of full library scan
            plex_refresh_item(metadata.imdbId, is_movie=True)
        if refresh_first and settings.plex.set_movie_added is True:
            plex_set_movie_added_date_now(metadata)
    if settings.general.use_jellyfin is True:
        if settings.jellyfin.update_movie_library is True:
            jellyfin_refresh_item(metadata.imdbId, is_movie=True, tmdb_id=metadata.tmdbId)
