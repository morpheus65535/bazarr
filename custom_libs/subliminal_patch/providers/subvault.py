# -*- coding: utf-8 -*-

import logging
import time
import unicodedata

from requests import HTTPError, JSONDecodeError
from requests import Session
from subliminal.score import get_equivalent_release_groups
from subliminal.utils import sanitize_release_group
from subliminal_patch.core import Episode
from subliminal_patch.language import PatchedAddic7edConverter
from subliminal_patch.providers import Provider
from subliminal_patch.providers.utils import update_matches
from subliminal_patch.subtitle import Subtitle
from subzero.language import Language

logger = logging.getLogger(__name__)

_BASE_URL = "https://api.subvault.tv"

# Values the API returns when it has no episode record for the requested slot.
_NO_EPISODE_TITLE = {"", "n/a", "na", "unknown", "tbd", "tba", "-"}

# Fields that decide episode identity. A release name must never supply them.
_IDENTITY_FIELDS = {"title", "season", "episode", "tvdb_id", "imdb_id"}

_CONFIRMED = "confirmed"
_CONFLICT = "conflict"
_UNRESOLVED = "unresolved"


def _normalize_title(value):
    """Fold a title to lowercase words so case, accents and width do not matter."""
    if not isinstance(value, str):
        return ""
    value = unicodedata.normalize("NFKD", value)
    value = "".join(char for char in value if not unicodedata.combining(char))
    # Keep every Unicode letter and digit. An ASCII-only filter collapses
    # Japanese or Cyrillic titles to an empty string, so two different titles
    # would compare equal and both be rejected.
    return " ".join(
        "".join(char if char.isalnum() else " " for char in value.casefold()).split()
    )


def _episode_state(episode, video):
    """Classify the episode record the API returned for the requested slot.

    The endpoint answers 200 for any episode number. When the show has no
    matching episode it echoes the request, reports title "N/A" and serves one
    subtitle for every episode of that season. A titled record for another
    episode is a conflict and must be rejected outright.
    """
    if not isinstance(episode, dict):
        return _UNRESOLVED

    title = episode.get("title")
    if not isinstance(title, str) or title.strip().lower() in _NO_EPISODE_TITLE:
        return _UNRESOLVED

    if episode.get("season") != video.season or episode.get("number") != video.episode:
        return _CONFLICT

    # video.title normally comes from Bazarr's own database row, so it is the
    # synced episode title, not the file name.
    video_title = _normalize_title(video.title)
    if not video_title or _normalize_title(title) != video_title:
        return _CONFLICT

    return _CONFIRMED


class SubvaultSubtitle(Subtitle):
    provider_name = "subvault"
    hash_verifiable = False
    hearing_impaired_verifiable = True

    def __init__(
        self,
        language,
        data: dict,
        tvdbid_matching: bool = False,
        episode_state: str = _UNRESOLVED,
    ):
        super().__init__(language, hearing_impaired=data["hearingImpaired"])
        self.page_link = _BASE_URL + data["downloadUri"]
        self._id = data["subtitleId"]
        self.releases = [v.strip() for v in data["version"].split(",")]
        self.qualities = data.get("qualities") or []
        self.release_info = "\n".join(self.releases)
        self.matches = set()
        self.tvDbId_matching = tvdbid_matching
        self.episode_state = episode_state

    def get_matches(self, video):
        # The API echoes the requested season/episode back, so those fields are
        # only real matches when the returned episode carries our title.
        # tvdb_id is never claimed: the API exposes no episode-level id, and
        # Bazarr's scorer expands a tvdb_id match into series/year/season/
        # episode/title, which would award identity from nothing.
        if self.episode_state == _CONFLICT:
            # The provider named a different episode. Nothing may resurrect it.
            self.matches = set()
            return self.matches

        if self.episode_state == _CONFIRMED:
            self.matches = {"title", "series", "season", "episode"}
        else:
            self.matches = {"series"}

        update_matches(self.matches, video, self.release_info)

        if self.episode_state != _CONFIRMED:
            # A release name can carry "S02E11". That is the release's claim,
            # not the provider confirming the episode, and it is exactly what
            # let a subtitle for another cut pass the season/episode gate.
            self.matches -= _IDENTITY_FIELDS

        # release_group
        if (
            "release_group" not in self.matches
            and video.release_group
            and self.releases
        ):
            video_release_groups = get_equivalent_release_groups(
                sanitize_release_group(video.release_group)
            )
            for release in self.releases:
                if any(
                    r in sanitize_release_group(release) for r in video_release_groups
                ):
                    self.matches.add("release_group")
                    break

        # resolution
        if video.resolution and self.qualities and video.resolution in self.qualities:
            self.matches.add("resolution")

        # year
        if self.tvDbId_matching:
            self.matches.add("year")

        return self.matches

    @property
    def id(self):
        return self._id


def _retry_on_423(method):
    def retry(self, *args, **kwargs):
        retries = 0
        while 3 > retries:
            try:
                return method(self, *args, **kwargs)
            except HTTPError as error:
                if error.response.status_code != 423:
                    raise

                retries += 1

                logger.debug("423 returned. Retrying in 30 seconds")
                time.sleep(30)

        logger.debug("Retries limit exceeded. Ignoring query")
        return []

    return retry


class SubvaultProvider(Provider):
    provider_name = "subvault"

    video_types = (Episode,)

    # fmt: off
    languages = {Language('por', 'BR')} | {Language(l) for l in [
        'ara', 'aze', 'ben', 'bos', 'bul', 'cat', 'ces', 'dan', 'deu', 'ell', 'eng', 'eus', 'fas', 'fin', 'fra', 'glg',
        'heb', 'hrv', 'hun', 'hye', 'ind', 'ita', 'jpn', 'kor', 'mkd', 'msa', 'nld', 'nor', 'pol', 'por', 'ron', 'rus',
        'slk', 'slv', 'spa', 'sqi', 'srp', 'swe', 'tha', 'tur', 'ukr', 'vie', 'zho'
    ]} | {Language.fromietf(l) for l in ["sr-Latn", "sr-Cyrl"]}
    languages.update(set(Language.rebuild(l, hi=True) for l in languages))
    # fmt: on

    _converter = PatchedAddic7edConverter()

    def initialize(self):
        self._session = Session()
        self._session.headers.update({"User-Agent": "Bazarr"})

    def terminate(self):
        self._session.close()

    def _subtitles_search(self, video, language: Language, show_id, tvdbid: None):
        lang = self._converter.convert(language.alpha3)
        response = self._session.get(
            f"{_BASE_URL}/subtitles/get/{show_id}/{video.season}/{video.episode}/{lang}"
        )

        # TODO: implement rate limiting
        response.raise_for_status()

        try:
            payload = response.json()
            matching_subtitles = payload["matchingSubtitles"]
        except JSONDecodeError:
            logger.debug("Couldn't parse JSON from response for %s", video)
            return None
        except KeyError:
            logger.debug("Couldn't get matching subtitles from JSON for %s", video)
            return None

        if not matching_subtitles:
            logger.debug("No episodes found for '%s' language", language)
            return None

        tvdbid_matching = video.series_tvdb_id and tvdbid == video.series_tvdb_id
        episode_state = _episode_state(payload.get("episode"), video)

        for subtitle_dict in matching_subtitles:
            if not subtitle_dict["completed"]:
                continue

            sub = SubvaultSubtitle(
                language, subtitle_dict, tvdbid_matching, episode_state
            )
            logger.debug("Found subtitle: %s", sub)
            yield sub

    def _search_show(self, video):
        try:
            response = self._session.get(
                f"{_BASE_URL}/shows/external/tvdb/{video.series_tvdb_id}"
            )
            response.raise_for_status()
        except HTTPError as error:
            if error.response.status_code == 404:
                return None
            raise
        else:
            try:
                shows = response.json()["shows"]
            except JSONDecodeError:
                logger.debug("Couldn't parse JSON from response for %s", video)
                return None
            except KeyError:
                logger.debug("Couldn't get shows from JSON for %s", video)
                return None
            return shows

    @_retry_on_423
    def list_subtitles(self, video, languages):
        subtitles = []
        shows = self._search_show(video)
        if shows is None:
            logger.debug("Couldn't find the show")
            return subtitles

        for language in languages:
            try:
                for show in shows:
                    subs = list(self._subtitles_search(video, language, show["id"], show['tvDbId']))
                    if len(subs) > 0:
                        subtitles += subs
                        continue
            except HTTPError as error:
                if error.response.status_code == 404:
                    logger.debug("Couldn't find the show or its season/episode")
                    return []
                raise

        return subtitles

    def download_subtitle(self, subtitle: SubvaultSubtitle):
        response = self._session.get(subtitle.page_link, allow_redirects=True)
        response.raise_for_status()
        subtitle.content = response.content
