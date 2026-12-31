# coding=utf-8

import logging
import json
import time
import threading
from urllib.parse import quote

from requests import Session
from signalr import Connection
from requests.exceptions import ConnectionError
from signalrcore.hub_connection_builder import HubConnectionBuilder
from collections import deque
from time import sleep

from constants import HEADERS
from app.event_handler import event_stream
from sonarr.sync.episodes import sync_episodes, sync_one_episode
from sonarr.sync.series import update_series, update_one_series
from radarr.sync.movies import update_movies, update_one_movie
from sonarr.info import get_sonarr_info, url_sonarr
from radarr.info import url_radarr
from app.database import TableShows, TableMovies, database, select
from app.jobs_queue import jobs_queue

from .config import settings
from .scheduler import scheduler
from .get_args import args


class _EventQueue:
    """A blocking FIFO that can discard pending events on disconnect."""

    def __init__(self):
        self._pending = deque()
        self._ready = threading.Condition()

    def append(self, data):
        with self._ready:
            self._pending.append(data)
            self._ready.notify()

    def get(self):
        with self._ready:
            self._ready.wait_for(lambda: self._pending)
            return self._pending.popleft()

    def clear(self):
        with self._ready:
            self._pending.clear()


sonarr_queue = _EventQueue()
radarr_queue = _EventQueue()

last_series_event_data = None
last_episode_event_data = None
last_movie_event_data = None


class SonarrSignalrClientLegacy:
    def __init__(self):
        super(SonarrSignalrClientLegacy, self).__init__()
        self.apikey_sonarr = None
        self.session = Session()
        self.session.timeout = 60
        self.session.verify = settings.sonarr.verify_ssl
        self.session.headers = HEADERS
        self.connection = None
        self.connected = False

    def start(self):
        if args.no_signalr or not settings.general.use_sonarr:
            self.connected = False
            return
        if get_sonarr_info.is_legacy():
            logging.warning(
                f'BAZARR can only sync from Sonarr v3 SignalR feed to get real-time update. You should consider '
                f'upgrading your version({get_sonarr_info.version()}).')
        else:
            self.connected = False
            event_stream(type='badges')
            logging.info('BAZARR trying to connect to Sonarr SignalR feed...')
            self.configure()
            while not self.connection.started:
                try:
                    self.connection.start()
                except ConnectionError:
                    time.sleep(5)
                except json.decoder.JSONDecodeError:
                    logging.error("BAZARR cannot parse JSON returned by SignalR feed. This is caused by a permissions "
                                  "issue when Sonarr try to access its /config/.config directory."
                                  "Typically permissions are too permissive - only the user and group Sonarr runs as "
                                  "should have Read/Write permissions (e.g. files 664 / folders 775). You should fix "
                                  "permissions on that directory and restart Sonarr. Also, if you're a Docker image "
                                  "user, you should make sure you properly defined PUID/PGID environment variables. "
                                  "Otherwise, please contact Sonarr support.")
                    self.stop()
                    break
                else:
                    self.connected = True
                    event_stream(type='badges')
                    logging.info('BAZARR SignalR client for Sonarr is connected and waiting for events.')
                    if settings.sonarr.series_sync_on_live:
                        scheduler.execute_job_now(taskid="update_series")

    def stop(self, log=True):
        self.connected = False
        try:
            self.connection.close()
        except Exception:
            self.connection.started = False
        if log:
            logging.info('BAZARR SignalR client for Sonarr is now disconnected.')

    def restart(self):
        if self.connection:
            if self.connection.started:
                self.stop(log=False)
        if settings.general.use_sonarr and not args.no_signalr:
            self.start()
        else:
            self.connected = False

    def exception_handler(self):
        sonarr_queue.clear()
        self.connected = False
        event_stream(type='badges')
        logging.error('BAZARR connection to Sonarr SignalR feed has been lost.')
        self.restart()

    def configure(self):
        self.apikey_sonarr = settings.sonarr.apikey
        self.connection = Connection(f"{url_sonarr()}/signalr", self.session)
        self.connection.qs = {'apikey': self.apikey_sonarr}
        sonarr_hub = self.connection.register_hub('')  # Sonarr doesn't use named hub

        sonarr_method = ['series', 'episode']
        for item in sonarr_method:
            sonarr_hub.client.on(item, feed_queue)

        self.connection.exception += self.exception_handler


class SonarrSignalrClient:
    def __init__(self):
        super(SonarrSignalrClient, self).__init__()
        self.apikey_sonarr = None
        self.connection = None
        self.connected = False

    def start(self):
        if args.no_signalr or not settings.general.use_sonarr:
            self.connected = False
            return
        self.configure()
        logging.info('BAZARR trying to connect to Sonarr SignalR feed...')
        while self.connection.transport.state.value not in [0, 1, 2]:
            try:
                self.connection.start()
            except ConnectionError:
                time.sleep(5)

    def stop(self):
        self.connected = False
        logging.info('BAZARR SignalR client for Sonarr is now disconnected.')
        self.connection.stop()

    def restart(self):
        if self.connection:
            # Stop the previous connection whatever its state: one that already lost its link still has a
            # keep-alive checker that would keep reconnecting with the old API key.
            try:
                self.stop()
            except Exception:
                logging.debug('BAZARR could not cleanly stop the previous Sonarr SignalR connection.', exc_info=True)
        if settings.general.use_sonarr and not args.no_signalr:
            self.start()
        else:
            self.connected = False

    def exception_handler(self):
        sonarr_queue.clear()
        self.connected = False
        event_stream(type='badges')
        logging.error("BAZARR connection to Sonarr SignalR feed has failed. We'll try to reconnect.")
        self.restart()

    def on_connect_handler(self):
        self.connected = True
        event_stream(type='badges')
        logging.info('BAZARR SignalR client for Sonarr is connected and waiting for events.')
        if settings.sonarr.series_sync_on_live:
            scheduler.execute_job_now(taskid="update_series")

    def on_reconnect_handler(self):
        self.connected = False
        event_stream(type='badges')
        logging.error('BAZARR SignalR client for Sonarr connection as been lost. Trying to reconnect...')

    def configure(self):
        self.apikey_sonarr = settings.sonarr.apikey
        self.connection = HubConnectionBuilder() \
            .with_url(f"{url_sonarr()}/signalr/messages?access_token={quote(self.apikey_sonarr, safe='')}",
                      options={
                          "verify_ssl": settings.sonarr.verify_ssl,
                          "headers": HEADERS
                      }) \
            .with_automatic_reconnect({
                "type": "raw",
                "keep_alive_interval": 5,
                "reconnect_interval": 180,
                "max_attempts": None
            }).build()
        self.connection.on_open(self.on_connect_handler)
        self.connection.on_reconnect(self.on_reconnect_handler)
        self.connection.on_close(lambda: logging.debug('BAZARR SignalR client for Sonarr is disconnected.'))
        self.connection.on_error(self.exception_handler)
        self.connection.on("receiveMessage", feed_queue)


class RadarrSignalrClient:
    def __init__(self):
        super(RadarrSignalrClient, self).__init__()
        self.apikey_radarr = None
        self.connection = None
        self.connected = False

    def start(self):
        if args.no_signalr or not settings.general.use_radarr:
            self.connected = False
            return
        self.configure()
        logging.info('BAZARR trying to connect to Radarr SignalR feed...')
        while self.connection.transport.state.value not in [0, 1, 2]:
            try:
                self.connection.start()
            except ConnectionError:
                time.sleep(5)

    def stop(self):
        self.connected = False
        logging.info('BAZARR SignalR client for Radarr is now disconnected.')
        self.connection.stop()

    def restart(self):
        if self.connection:
            # Stop the previous connection whatever its state: one that already lost its link still has a
            # keep-alive checker that would keep reconnecting with the old API key.
            try:
                self.stop()
            except Exception:
                logging.debug('BAZARR could not cleanly stop the previous Radarr SignalR connection.', exc_info=True)
        if settings.general.use_radarr and not args.no_signalr:
            self.start()
        else:
            self.connected = False

    def exception_handler(self):
        radarr_queue.clear()
        self.connected = False
        event_stream(type='badges')
        logging.error("BAZARR connection to Radarr SignalR feed has failed. We'll try to reconnect.")
        self.restart()

    def on_connect_handler(self):
        self.connected = True
        event_stream(type='badges')
        logging.info('BAZARR SignalR client for Radarr is connected and waiting for events.')
        if settings.radarr.movies_sync_on_live:
            scheduler.execute_job_now(taskid="update_movies")

    def on_reconnect_handler(self):
        self.connected = False
        event_stream(type='badges')
        logging.error('BAZARR SignalR client for Radarr connection as been lost. Trying to reconnect...')

    def configure(self):
        self.apikey_radarr = settings.radarr.apikey
        self.connection = HubConnectionBuilder() \
            .with_url(f"{url_radarr()}/signalr/messages?access_token={quote(self.apikey_radarr, safe='')}",
                      options={
                          "verify_ssl": settings.radarr.verify_ssl,
                          "headers": HEADERS
                      }) \
            .with_automatic_reconnect({
                "type": "raw",
                "keep_alive_interval": 5,
                "reconnect_interval": 180,
                "max_attempts": None
            }).build()
        self.connection.on_open(self.on_connect_handler)
        self.connection.on_reconnect(self.on_reconnect_handler)
        self.connection.on_close(lambda: logging.debug('BAZARR SignalR client for Radarr is disconnected.'))
        self.connection.on_error(self.exception_handler)
        self.connection.on("receiveMessage", feed_queue)


def dispatcher(data):
    try:
        series_title = series_year = episode_title = season_number = episode_number = movie_title = movie_year = None

        #
        try:
            episodesChanged = False
            topic = data['name']

            media_id = data['body']['resource']['id']
            action = data['body']['action']
            if topic == 'series':
                if 'episodesChanged' in data['body']['resource']:
                    episodesChanged = data['body']['resource']['episodesChanged']
                series_title = data['body']['resource']['title']
                series_year = data['body']['resource']['year']
            elif topic == 'episode':
                if 'series' in data['body']['resource']:
                    series_title = data['body']['resource']['series']['title']
                    series_year = data['body']['resource']['series']['year']
                else:
                    series_metadata = database.execute(
                        select(TableShows.title, TableShows.year)
                        .where(TableShows.sonarrSeriesId == data['body']['resource']['seriesId'])) \
                        .first()
                    if series_metadata:
                        series_title = series_metadata.title
                        series_year = series_metadata.year
                episode_title = data['body']['resource']['title']
                season_number = data['body']['resource']['seasonNumber']
                episode_number = data['body']['resource']['episodeNumber']
            elif topic == 'movie':
                if action == 'deleted':
                    existing_movie_details = database.execute(
                        select(TableMovies.title, TableMovies.year)
                        .where(TableMovies.radarrId == media_id)) \
                        .first()
                    if existing_movie_details:
                        movie_title = existing_movie_details.title
                        movie_year = existing_movie_details.year
                    else:
                        return
                else:
                    movie_title = data['body']['resource']['title']
                    movie_year = data['body']['resource']['year']
        except KeyError:
            return

        if topic == 'series':
            logging.debug(f'Event received from Sonarr for series: {series_title} ({series_year})')
            if episodesChanged:
                # this will happen if a season's monitored status is changed.
                sync_episodes(series_id=media_id, defer_search=settings.sonarr.defer_search_signalr, is_signalr=True)
            else:
                update_one_series(series_id=media_id, action=action, is_signalr=True)
        elif topic == 'episode':
            logging.debug(f'Event received from Sonarr for episode: {series_title} ({series_year}) - '
                          f'S{season_number:0>2}E{episode_number:0>2} - {episode_title}')
            sync_one_episode(episode_id=media_id, defer_search=settings.sonarr.defer_search_signalr, is_signalr=True)
        elif topic == 'movie':
            logging.debug(f'Event received from Radarr for movie: {movie_title} ({movie_year})')
            update_one_movie(movie_id=media_id, action=action, defer_search=settings.radarr.defer_search_signalr,
                             is_signalr=True)
    except Exception as e:
        logging.debug(f'BAZARR an exception occurred while parsing SignalR feed: {repr(e)}')

    event_stream(type='badges')
    return


def filter_nested_dict(data: dict) -> dict:
    """
    Filters out specific keys from a nested dictionary structure, including any
    nested dictionaries or lists that may contain dictionaries.

    The function recursively processes the input dictionary to remove any key-value
    pairs where the key matches the specified keys to exclude. For lists, it will
    iterate through the items and apply the same filtering logic if the item is a
    dictionary.

    :param data: A dictionary that may contain nested dictionaries or lists. Values
                 that are dictionaries will be recursively filtered, and lists
                 within the dictionary will be traversed to check for and filter
                 nested dictionaries within them.
    :type data: dict
    :return: A dictionary where specified keys are removed, including from any
             nested dictionaries or dictionaries within lists.
    :rtype: dict
    """
    keys_to_remove = ['statistics']

    filtered_data = {}

    for key, value in data.items():
        if key not in keys_to_remove:
            if isinstance(value, dict):
                # Recursively filter nested dictionaries
                filtered_data[key] = filter_nested_dict(value)
            elif isinstance(value, list):
                # Handle lists that might contain dictionaries
                filtered_data[key] = [
                    filter_nested_dict(item) if isinstance(item, dict) else item
                    for item in value
                ]
            else:
                # Keep the value as is
                filtered_data[key] = value

    return filtered_data


def feed_queue(data):
    # some sonarr version sends events as a list of a single dict, we make it a dict
    if isinstance(data, list) and len(data):
        data = data[0]

    if isinstance(data, dict) and 'name' in data and data['name'] in ['series', 'episode', 'movie']:
        # filter out some keys to reduce the size of the event data dictionary and prevent similar events from being
        # added to the queue
        data = filter_nested_dict(data)

        # check if event is duplicate from the previous one
        if data['name'] == 'series':
            global last_series_event_data
            if data == last_series_event_data:
                return
            else:
                last_series_event_data = data
        elif data['name'] == 'episode':
            global last_episode_event_data
            if data == last_episode_event_data:
                return
            else:
                last_episode_event_data = data
        elif data['name'] == 'movie':
            global last_movie_event_data
            if data == last_movie_event_data:
                return
            else:
                last_movie_event_data = data

        # if data is a dict and contain an event for series, episode or movie, we add it to the event queue
        if isinstance(data, dict) and 'name' in data:
            if data['name'] in ['series', 'episode']:
                sonarr_queue.append(data)
            elif data['name'] == 'movie':
                radarr_queue.append(data)


def consume_queue(queue):
    # get events data from queues one at a time and dispatch it
    while True:
        try:
            data = queue.get()
        except (KeyboardInterrupt, SystemExit):
            break
        else:
            dispatcher(data)
        sleep(0.1)


# start both queues consuming threads
sonarr_queue_thread = threading.Thread(target=consume_queue, args=(sonarr_queue,))
sonarr_queue_thread.daemon = True
sonarr_queue_thread.start()
radarr_queue_thread = threading.Thread(target=consume_queue, args=(radarr_queue,))
radarr_queue_thread.daemon = True
radarr_queue_thread.start()

# instantiate proper SignalR client
sonarr_signalr_client = SonarrSignalrClientLegacy() if get_sonarr_info.version().startswith(('0.', '2.', '3.')) else \
    SonarrSignalrClient()
radarr_signalr_client = RadarrSignalrClient()
