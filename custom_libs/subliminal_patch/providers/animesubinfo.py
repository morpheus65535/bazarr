from __future__ import absolute_import

import logging
import os
import re
from datetime import timedelta

from guessit import guessit
from requests import HTTPError, Session
from subliminal import region
from subliminal.exceptions import ServiceUnavailable
from subliminal.subtitle import fix_line_ending
from subliminal.utils import sanitize_release_group
from subliminal.video import Episode, Movie
from subliminal_patch.exceptions import TooManyRequests
from subliminal_patch.providers import Provider
from subliminal_patch.subtitle import Subtitle, guess_matches
from subzero.language import Language

logger = logging.getLogger(__name__)

# Episodes of a series are usually searched one after another, so a single listing serves all of them.
LISTING_EXPIRATION_TIME = timedelta(hours=1).total_seconds()


class AnimesubinfoSubtitle(Subtitle):
    """AnimeSub.info Subtitle."""
    provider_name = 'animesubinfo'

    def __init__(self, language, entry, file):
        """
        Args:
            language: language of the subtitle
            entry: item of the ``/subtitles`` listing, one episode or movie by one author
            file: item of ``entry['files']``, usually the same translation timed to another release
        """
        super(AnimesubinfoSubtitle, self).__init__(language, page_link=entry['url'])
        self.file_id = file['id']
        self.filename = file['filename']
        self.release = file['release'] or ''
        self.download_url = file['download_url']
        self.uploader = entry['author']
        self.release_info = f'{self.filename} ({self.release})' if self.release else self.filename
        if entry['is_ai']:
            self.release_info += ' [AI]'

    @property
    def id(self):
        return str(self.file_id)

    def get_matches(self, video):
        # The listing is selected by MyAnimeList ID and episode number, so these are already verified.
        if isinstance(video, Movie):
            video_type = 'movie'
            self.matches |= {'title', 'year'}
        else:
            video_type = 'episode'
            self.matches |= {'series', 'year', 'season', 'episode'}

        for name in filter(None, (self.filename, self.release)):
            self.matches |= guess_matches(video, guessit(name, {'type': video_type}), partial=True)

        # The release field is free text and may name several groups, e.g. "SubsPlease, Erai-raws".
        if video.release_group:
            groups = {sanitize_release_group(group) for group in re.split(r'[,;/|\[\]()]+', self.release)}
            if sanitize_release_group(video.release_group) in groups:
                self.matches.add('release_group')

        return self.matches


class AnimesubinfoProvider(Provider):
    """AnimeSub.info Provider.

    API documentation (in Polish): https://animesub.info/api
    """
    languages = {Language('pol')}
    video_types = (Episode, Movie)

    api_url = 'https://animesub.info/api/v1'
    page_size = 200

    def __init__(self):
        self.session = None

    def initialize(self):
        self.session = Session()
        self.session.headers['User-Agent'] = os.environ.get('SZ_USER_AGENT', 'Bazarr')

    def terminate(self):
        if self.session:
            self.session.close()

    def _get(self, url, params=None):
        response = self.session.get(url, params=params, timeout=10)

        # Let Bazarr slow down, and throttle the provider if this repeats, instead of asking again for the next video.
        if response.status_code == 429:
            raise TooManyRequests('AnimeSub.info rate limit exceeded')
        if response.status_code == 503:
            raise ServiceUnavailable('AnimeSub.info is overloaded or under maintenance')
        response.raise_for_status()

        return response

    @region.cache_on_arguments(expiration_time=LISTING_EXPIRATION_TIME)
    def _get_listing(self, mal_id, episode=None):
        """Return the first page of an anime's subtitles and whether these are all of them."""
        params = {'mal_id': mal_id, 'episode': episode, 'limit': self.page_size}
        page = self._get(f'{self.api_url}/subtitles', params).json()

        return page['data'], page['next_cursor'] is None

    def list_subtitles(self, video, languages):
        # Set by the AniList refiner. Without it the video is not an anime, which the site has no subtitles for.
        mal_id = getattr(video, 'mal_id', None)
        if not mal_id:
            logger.debug('No MyAnimeList ID for %r, skipping', video)
            return []

        if isinstance(video, Episode):
            # MyAnimeList, like AniDB, has separate entries for seasons, each numbered from 1.
            episode = getattr(video, 'series_anidb_episode_no', None)
            if episode is None:
                logger.debug('No episode number within the anime for %r, skipping', video)
                return []

        entries, complete = self._get_listing(mal_id)

        if isinstance(video, Episode):
            if not complete:
                # Fetching all pages of a long-running series could take dozens of requests.
                entries, _ = self._get_listing(mal_id, episode)
            entries = [entry for entry in entries if entry['episode'] == episode]

        return [AnimesubinfoSubtitle(Language('pol'), entry, file) for entry in entries for file in entry['files']]

    def download_subtitle(self, subtitle):
        try:
            response = self._get(subtitle.download_url)
        except HTTPError as error:
            if error.response.status_code not in (403, 404):
                raise
            # Removed or hidden since it was listed. Leave it without content, so that the next one is tried.
            logger.warning('%r is no longer available', subtitle)
            return

        subtitle.content = fix_line_ending(response.content)
