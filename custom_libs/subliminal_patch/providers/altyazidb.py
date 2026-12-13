# -*- coding: utf-8 -*-
import io
import logging

from rarfile import RarFile, is_rarfile
from requests import Session
from requests.exceptions import RequestException
from subzero.language import Language
from zipfile import ZipFile, is_zipfile

from subliminal import Episode, Movie
from subliminal.exceptions import (AuthenticationError, ConfigurationError, ProviderError, ServiceUnavailable)
from subliminal.subtitle import fix_line_ending
from subliminal_patch.exceptions import APIThrottled
from subliminal_patch.providers import Provider
from subliminal_patch.providers import utils
from subliminal_patch.subtitle import Subtitle

logger = logging.getLogger(__name__)

# The API only indexes Turkish and English subtitles
API_LANGUAGE_CODES = {"tur": "tr", "eng": "en"}
API_LANGUAGES = {code: Language.fromalpha3b(alpha3) for alpha3, code in API_LANGUAGE_CODES.items()}


class AltyaziDBRequestRejected(ProviderError):
    """One request was refused for a reason specific to that request.

    Raised for 4xx responses that say nothing about the provider's health.
    Ex: missing content id, or a subtitle that no longer exists.
    """


class AltyaziDBSubtitle(Subtitle):
    """AltyaziDB Subtitle."""

    provider_name = "altyazidb"
    hearing_impaired_verifiable = True

    def __init__(self, language, sub_id, page_link, download_link, release_names, uploader,
                 season=None, episode=None, is_pack=False, target_episode=None, fps=None,
                 matched_id=False, matched_title=False):
        super().__init__(language, page_link=page_link)

        # The episode the API record describes: a number for a single episode,
        # None for a pack (its `episode` is a range or "PAKET" instead).
        self.episode = episode
        self.season = season
        # Whether this record covers multiple episodes (range or season pack).
        # The target episode was validated to be inside the pack in query().
        self.is_pack = is_pack
        # The episode we are searching FOR, used to extract from an archive.
        self.target_episode = target_episode
        self.sub_id = sub_id
        self.releases = release_names
        self.release_info = ", ".join(release_names)
        self.download_link = download_link
        self.uploader = uploader
        self.fps = fps
        self.matches = set()
        # Whether this result is actually backed by an id match, rather than by
        # a fuzzy title/year search. Only an id-matched result may claim the
        # imdb_id/tmdb_id/series_imdb_id matches, which are worth a large score.
        self.matched_id = matched_id
        self.matched_title = matched_title

    @property
    def id(self):
        return str(self.sub_id)

    def get_matches(self, video):
        matches = set()

        # handle movies and series separately
        if isinstance(video, Episode):
            # series: only when the result is tied to the series by id. A
            # title search is fuzzy server-side and can return a different
            # show.
            if self.matched_id and video.series_imdb_id:
                matches.add("series")
                matches.add("series_imdb_id")
                if video.year:
                    matches.add("year")
            elif self.matched_title:
                matches.add("series")
            # episode: a single record matches its own episode number, a pack
            # was already validated to contain the target episode in query()
            if self.is_pack or video.episode == self.episode:
                matches.add("episode")
            # season
            if video.season == self.season:
                matches.add("season")
        else:
            # title/imdb/tmdb
            if self.matched_id:
                if video.imdb_id:
                    matches.add("imdb_id")
                if video.tmdb_id:
                    matches.add("tmdb_id")
                matches.add("title")
                if video.year:
                    matches.add("year")
            elif self.matched_title:
                matches.add("title")

        utils.update_matches(matches, video, self.releases)

        self.matches = matches

        return matches


class AltyaziDBProvider(Provider):
    """AltyaziDB Provider."""

    server_url = "https://altyazidb.com/api/v1"

    languages = {Language.fromalpha3b("tur"), Language.fromalpha3b("eng")}
    languages.update(set(Language.rebuild(lang, hi=True) for lang in languages))
    languages.update(set(Language.rebuild(lang, forced=True) for lang in languages))

    video_types = (Episode, Movie)
    subtitle_class = AltyaziDBSubtitle

    # The API caps a search page at 20 results. Paging is deliberately
    # shallow: every page costs one request against the caller's rate limit
    # and a library-wide scan issues one search per episode.
    MAX_PAGES = 3

    def __init__(self, api_key=None):
        if not api_key:
            raise ConfigurationError("API key must be specified")

        self.api_key = api_key
        self.session = Session()
        self.session.headers = {
            "User-Agent": "Bazarr",
            "X-API-Key": self.api_key,
        }

    def initialize(self):
        pass

    def terminate(self):
        self.session.close()

    def checked(self, fn):
        """Run one API request and translate its HTTP status.

        Anything that describes the state of the ACCOUNT or the service such as an
        invalid key, a rate limit, an outage is raised so bazarr can throttle
        and back off. Anything about this single request is a
        AltyaziDBRequestRejected the caller may absorb.
        """
        response = fn()

        status_code = response.status_code
        # Source: https://altyazidb.com/api-docs.php#errors
        if status_code == 401:
            raise AuthenticationError("Invalid API key")
        elif status_code == 403:
            # 403 covers unauthorized operations and plain HTTP connections
            raise APIThrottled("Request rejected with 403")
        elif status_code == 404:
            raise AltyaziDBRequestRejected("Resource not found")
        elif status_code == 429:
            raise APIThrottled("API rate limit hit")
        elif 400 <= status_code < 500:
            payload = self._safe_json(response)
            message = payload.get("message") or payload.get("error") or f"HTTP {status_code}"
            raise AltyaziDBRequestRejected(f"Request rejected ({status_code}): {message}")
        elif status_code >= 500:
            raise ServiceUnavailable(f"Service unavailable (HTTP {status_code})")

        return response

    @staticmethod
    def _safe_json(response):
        try:
            payload = response.json()
        except Exception:
            return {}
        return payload if isinstance(payload, dict) else {}

    def _search_items(self, params):
        """Run one paginated search and return its raw item list.

        Never raises for a per-request failure: a failure here must not discard
        results already gathered for the other languages, nor throttle the
        whole provider. Account and service level errors (checked()) still
        escape to the caller.
        """
        items = []
        page = 1
        while True:
            call_params = dict(params)
            if page > 1:
                call_params["page"] = page

            try:
                response = self.checked(
                    lambda _params=call_params: self.session.get(
                        f"{self.server_url}/search", params=_params, timeout=30)
                )
            except AltyaziDBRequestRejected as error:
                logger.debug(f"altyazidb: search failed, continuing without it: {error}")
                break
            except RequestException as error:
                logger.debug(f"altyazidb: search failed, continuing without it: {error}")
                break

            payload = self._safe_json(response)
            if payload.get("success") is False:
                logger.debug(f"altyazidb: search returned an error payload: {payload}")
                break

            data = payload.get("data")
            if isinstance(data, dict):
                # Tolerate a nested envelope ("subtitles"/"results") as well as
                # a flat list, so an API refresh cannot silently empty results.
                data = data.get("subtitles") or data.get("results") or []
            items.extend(data if isinstance(data, list) else [])

            pagination = payload.get("pagination")
            total_pages = pagination.get("total_pages") if isinstance(pagination, dict) else None
            if (page >= self.MAX_PAGES or not isinstance(total_pages, int) or page >= total_pages):
                break
            page += 1

        return items

    def list_subtitles(self, video, languages):
        return self.query(video, languages)

    def query(self, video, languages):
        is_episode = isinstance(video, Episode)

        # One search per requested API language, the API takes a single `lang`
        lang_codes = {API_LANGUAGE_CODES[lang.alpha3] for lang in languages
                      if lang.alpha3 in API_LANGUAGE_CODES}
        if not lang_codes:
            logger.debug("altyazidb: none of the wanted languages are indexed by the API")
            return []

        # Identify the content: prefer ids, fall back to title/year otherwise
        params = {}
        matched_id = False
        if is_episode:
            if video.series_imdb_id:
                params["imdb_id"] = video.series_imdb_id
                matched_id = True
            else:
                params["title"] = video.series
                if video.year:
                    params["year"] = video.year
                params["type"] = "series"
        else:
            if video.imdb_id:
                params["imdb_id"] = video.imdb_id
                matched_id = True
            elif video.tmdb_id:
                params["tmdb_id"] = video.tmdb_id
                matched_id = True
            else:
                params["title"] = video.title
                if video.year:
                    params["year"] = video.year
                params["type"] = "movie"
        matched_title = not matched_id

        if is_episode:
            params["season"] = video.season
            params["episode"] = video.episode

        subtitles = []
        for lang_code in sorted(lang_codes):
            for item in self._search_items(dict(params, lang=lang_code)):
                subtitle = self._subtitle_from_item(item, lang_code, video, is_episode,
                                                    matched_id=matched_id, matched_title=matched_title)
                if subtitle is not None and subtitle.language in languages:
                    subtitles.append(subtitle)

        logger.debug(f"altyazidb: found {len(subtitles)} subtitles")
        return subtitles

    @classmethod
    def _subtitle_from_item(cls, item, lang_code, video, is_episode,
                            matched_id=False, matched_title=False):
        """Build a subtitle from one search result, or None when the result
        does not fit the target episode (other episode, disjoint pack)."""
        sub_id = item.get("id")
        if sub_id is None:
            return None

        base_language = API_LANGUAGES.get(str(item.get("language") or lang_code))
        if base_language is None:
            logger.debug(f"altyazidb: skipping subtitle with unsupported language "
                         f"{item.get('language')!r} (sub_id={sub_id})")
            return None
        language = Language.rebuild(base_language,
                                    hi=bool(item.get("hearing_impaired")),
                                    forced=bool(item.get("forced")))

        season = item.get("season") if is_episode else None
        episode = None
        is_pack = False
        if is_episode:
            if season != video.season:
                logger.debug(f"altyazidb: skipping subtitle for season {season} "
                             f"(sub_id={sub_id})")
                return None

            # `episode` is a number for a single episode, "1-4" for a partial
            # pack, "PAKET" for a full season pack. episode_start/episode_end
            # carry the same range as integers when it applies.
            episode_field = str(item.get("episode") or "")
            episode_start = _int_or_none(item.get("episode_start"))
            episode_end = _int_or_none(item.get("episode_end"))

            if episode_field == "PAKET" or item.get("package_type") == "full":
                is_pack = True
            elif "-" in episode_field or (episode_start is not None and episode_end is not None):
                if episode_start is None or episode_end is None:
                    episode_start, episode_end = _parse_episode_range(episode_field)
                # A pack must actually contain the episode we are after
                if episode_start is None or episode_end is None:
                    logger.debug(f"altyazidb: skipping pack with unreadable episode range "
                                 f"{episode_field!r} (sub_id={sub_id})")
                    return None
                if not episode_start <= video.episode <= episode_end:
                    logger.debug(f"altyazidb: skipping pack {episode_start}-{episode_end} "
                                 f"not covering episode {video.episode} (sub_id={sub_id})")
                    return None
                is_pack = True
            else:
                episode = _int_or_none(episode_field)
                if episode is None:
                    logger.debug(f"altyazidb: skipping subtitle with unreadable episode "
                                 f"{episode_field!r} (sub_id={sub_id})")
                    return None
                if episode != video.episode:
                    logger.debug(f"altyazidb: skipping subtitle for episode {episode} "
                                 f"(sub_id={sub_id})")
                    return None

        releases = list(item.get("releases") or [])
        releases.extend(str(version.get("file")) for version in item.get("versions") or []
                        if version.get("file"))

        download_link = (item.get("download_url") or item.get("archive_url")
                         or f"{cls.server_url}/download?sub_id={sub_id}")

        return AltyaziDBSubtitle(
            language=language,
            sub_id=sub_id,
            page_link=f"https://altyazidb.com/index.php?do=subtitle&id={sub_id}",
            download_link=download_link,
            release_names=releases,
            uploader=item.get("translator") or item.get("uploader") or "",
            season=season,
            episode=episode,
            is_pack=is_pack,
            target_episode=video.episode if is_episode else None,
            fps=_float_or_none(item.get("fps")),
            matched_id=matched_id,
            matched_title=matched_title,
        )

    @staticmethod
    def _open_archive(stream):
        """Return an open ZipFile/RarFile, or None if the payload is neither.

        The download endpoint serves either a plain subtitle or the original
        archive.
        """
        stream.seek(0)
        if is_zipfile(stream):
            stream.seek(0)
            return ZipFile(stream)
        stream.seek(0)
        try:
            if is_rarfile(stream):
                stream.seek(0)
                return RarFile(stream)
        except Exception:
            logger.debug("altyazidb: payload looked like RAR but could not be opened",
                         exc_info=True)
        return None

    def download_subtitle(self, subtitle):
        logger.debug("altyazidb: downloading subtitle %r", subtitle)

        subtitle.content = None
        try:
            response = self.checked(
                lambda: self.session.get(subtitle.download_link, timeout=30)
            )
        except AltyaziDBRequestRejected as error:
            # A subtitle that no longer exists fails this download only; bazarr
            # falls through to the next candidate.
            logger.warning(f"altyazidb: download rejected for {subtitle.download_link}: {error}")
            return

        if not response.content:
            logger.error(f"altyazidb: no data returned for {subtitle.download_link}")
            return

        archive = self._open_archive(io.BytesIO(response.content))
        if archive is None:
            # A plain subtitle file (the stream/extract endpoints serve those)
            subtitle.content = fix_line_ending(response.content)
            return

        # A pack archive must be searched by episode, not picked arbitrarily
        try:
            content = utils.get_subtitle_from_archive(
                archive,
                forced=subtitle.language.forced,
                episode=subtitle.target_episode or subtitle.episode,
            )
        except Exception as error:
            # A corrupt archive, or a RAR when bazarr could not find its unrar
            # binary, raises out of archive.read(). bazarr treats
            # rarfile.BadRarFile as a reason to throttle the whole provider, so
            # absorb it here: one unreadable archive is a per-subtitle problem.
            logger.warning(f"altyazidb: could not read archive "
                           f"{subtitle.download_link}: {error}")
            return
        finally:
            archive.close()

        if content is None:
            logger.warning(f"altyazidb: could not find episode {subtitle.target_episode} "
                           f"in pack archive {subtitle.download_link}")
            return
        subtitle.content = content


def _int_or_none(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _float_or_none(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_episode_range(episode_field):
    """Parse an episode range like '1-4' into (start, end) integers."""
    start, _, end = episode_field.partition("-")
    return _int_or_none(start), _int_or_none(end)
