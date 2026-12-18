# -*- coding: utf-8 -*-
from __future__ import absolute_import

import logging
import os
import re
import threading
import time
import unicodedata

from requests import Response, Session
from requests.exceptions import JSONDecodeError

from subliminal.exceptions import ConfigurationError, ProviderError
from subliminal.video import Episode, Movie

from subliminal_patch.exceptions import APIThrottled
from subliminal_patch.providers import Provider
from subliminal_patch.providers.utils import (
    get_archive_from_bytes,
    get_subtitle_from_archive,
    update_matches,
)
from subliminal_patch.subtitle import Subtitle

from subzero.language import Language

logger = logging.getLogger(__name__)

_SUBX_BASE_URL = "https://subx-api.duckdns.org"

# Longest Retry-After (seconds) that is waited out in place instead of throttling the provider
_MAX_INLINE_WAIT = 60

# Longest pause (seconds) taken to let the rate limit window reset
_MAX_PACE_WAIT = 60

# Minimum gap (seconds) between two SubX requests
_MIN_REQUEST_INTERVAL = 1.0

# Per rate limit bucket (search, download): last limit, remaining, reset and request time.
# SubX enforces separate limits, e.g. 100 searches and 2 downloads per 60 seconds.
_RATE_STATE: dict[str, dict[str, float]] = {}
_RATE_LOCK = threading.Lock()

# Regex to detect Spain Spanish in descriptions (same as Subdivx provider)
_SPANISH_RE = re.compile(r"españa|ib[eé]rico|castellano|gallego|castilla|europ[ae]", re.IGNORECASE)


# ---------------------------
# Helpers
# ---------------------------

def _retry_after_seconds(response: Response) -> int | None:
    """Reads the Retry-After header as a number of seconds.

    Args:
        response: HTTP response that may carry a Retry-After header.

    Returns:
        The wait in seconds, or None when the header is missing or is an HTTP date.
    """
    value = response.headers.get("Retry-After", "").strip()
    return int(value) if value.isdigit() else None


def _retry_after_text(retry_after: int | None) -> str:
    """Formats a Retry-After value for log and exception messages.

    Args:
        retry_after: Wait in seconds, or None when the server sent no Retry-After.

    Returns:
        The number of seconds, or 'not sent'.
    """
    return str(retry_after) if retry_after is not None else "not sent"


def _record_rate_limit(response: Response, bucket: str) -> None:
    """Stores the X-RateLimit-* headers of a response in its rate limit bucket.

    Args:
        response: HTTP response from SubX.
        bucket: Rate limit bucket of the request, 'search' or 'download'.
    """
    try:
        limit = int(response.headers["X-RateLimit-Limit"])
        remaining = int(response.headers["X-RateLimit-Remaining"])
        reset = int(response.headers["X-RateLimit-Reset"])
    except (KeyError, ValueError):
        return
    with _RATE_LOCK:
        _RATE_STATE.setdefault(bucket, {}).update(limit=limit, remaining=remaining, reset=reset)


def _pace_before_request(bucket: str) -> None:
    """Pauses before a SubX request so its rate limit bucket is not exhausted.

    Waits for the window to reset when fewer than 20% of the bucket's requests remain
    (at least one), capped at _MAX_PACE_WAIT. Also keeps _MIN_REQUEST_INTERVAL between
    requests to the same bucket.

    Args:
        bucket: Rate limit bucket of the request, 'search' or 'download'.
    """
    now = time.time()
    with _RATE_LOCK:
        state = dict(_RATE_STATE.get(bucket, {}))

    limit = state.get("limit")
    remaining = state.get("remaining")
    reset = state.get("reset")
    last_request = state.get("last_request", 0.0)

    wait = max(0.0, _MIN_REQUEST_INTERVAL - (now - last_request))
    if limit and remaining is not None and reset is not None and remaining < max(1, limit * 0.2):
        window_wait = min(max(0.0, reset - now), _MAX_PACE_WAIT)
        if window_wait > wait:
            logger.debug("SubX %s rate limit almost used (%d/%d left), pausing %.0fs",
                        bucket, remaining, limit, window_wait)
            wait = window_wait
    if wait > 0:
        time.sleep(wait)

    with _RATE_LOCK:
        _RATE_STATE.setdefault(bucket, {})["last_request"] = time.time()


def _series_sanitizer(title):
    """Cleans series title for search."""
    title = title or ""
    title = re.sub(r"[._]+", " ", title)
    title = re.sub(r"\s+", " ", title).strip()
    return title


def _unique_nonempty(seq):
    """Returns unique non-empty elements maintaining order."""
    seen = set()
    out = []
    for x in seq:
        if not x:
            continue
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def _collect_titles(video, episode, max_alts=5):
    """Collects main and alternative titles."""
    titles = [video.series] if episode else [video.title]
    try:
        alts = getattr(
            video,
            "alternative_series" if episode else "alternative_titles",
            None,
        )
        if alts:
            titles.extend(alts)
    except Exception:
        pass
    return _unique_nonempty(titles)[:max_alts]


def _norm_title(text: str | None) -> str:
    """Lowercases text, drops accents and punctuation, and collapses spaces.

    Args:
        text: Title text to normalize.

    Returns:
        The normalized title, empty when nothing is left.
    """
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _title_search_item_ok(item: dict, video, video_type: str, wanted_titles: list[str]) -> bool:
    """Checks that a title search result is really the video.

    A title search is fuzzy ("House" also matches "House of Cards"), so unlike
    an IMDb ID search its results must be checked before they are trusted.

    Args:
        item: Search result item returned by the API.
        video: Video object being searched.
        video_type: Either 'episode' or 'movie'.
        wanted_titles: Main and alternative titles of the video.

    Returns:
        True when the item title matches one of the wanted titles.
    """
    raw = item.get("title") or ""
    if re.search(r"\bforzados?\b", raw, re.I):
        return False  # forced-only subtitles are not a full translation

    wanted = {_norm_title(t) for t in wanted_titles}
    wanted.discard("")

    if video_type == "movie":
        year = getattr(video, "year", None)
        if year and item.get("year") and int(item["year"]) != int(year):
            return False
        # "Sen to Chihiro no Kamikakushi (2001) aka Spirited Away", "Title (1985) - 4K"
        base = re.split(r"\s+-\s+", raw)[0]
        names = {
            _norm_title(re.sub(r"\(\d{4}\)", " ", part))
            for part in re.split(r"\baka\b", base, flags=re.I)
        }
        return bool(wanted & names)

    # "Fringe S01E01", "Fringe S01 E01-10", "Fringe (2008) S01"
    m = re.match(r"(.+?)\s+S\d{1,2}(?:\s*E\d|\b)", raw, re.I)
    name = _norm_title(re.sub(r"\(\d{4}\)", " ", m.group(1) if m else raw))
    return name in wanted


# ---------------------------
# Subtitle Class
# ---------------------------

class SubxSubtitle(Subtitle):
    """SubX Subtitle."""
    provider_name = "subx"
    hash_verifiable = False

    def __init__(
        self,
        language,
        video,
        page_link,
        title,
        description,
        uploader,
        download_url,
        season=None,
        episode=None,
    ):
        super(SubxSubtitle, self).__init__(
            language,
            hearing_impaired=False,
            page_link=page_link,
        )

        self.video = video
        self.download_url = download_url
        self.uploader = uploader
        self.season = season
        self.episode = episode

        self.release_info = str(title).strip()
        if description:
            self.release_info += f" | {description}"

    @property
    def id(self):
        return self.page_link

    def get_matches(self, video):
        """Determines which features match the video."""
        self.matches = set()

        if isinstance(video, Episode):
            self.matches.update({"title", "series", "year"})
            
            # Match season if it aligns
            if self.season == video.season:
                self.matches.add("season")
                
            # For episode matching:
            # - If subtitle has specific episode, it must match
            # - If subtitle is a season pack (episode=None), consider it a match
            if self.episode is not None:
                if self.episode == video.episode:
                    self.matches.add("episode")
            else:
                # Season pack - add episode match to allow Bazarr to accept it
                self.matches.add("episode")
        
        elif isinstance(video, Movie):
            self.matches.update({"title", "year"})

        # Update matches from release info, but preserve episode match for season packs
        is_season_pack = isinstance(video, Episode) and self.episode is None
        if is_season_pack:
            # Temporarily store that this is a season pack
            had_episode_match = "episode" in self.matches
        
        update_matches(self.matches, video, self.release_info)
        
        # Restore episode match for season packs (it might be removed by update_matches)
        if is_season_pack and had_episode_match:
            self.matches.add("episode")
        
        return self.matches


# ---------------------------
# Provider Class
# ---------------------------

class SubxSubtitlesProvider(Provider):
    """SubX subtitle provider for Spanish."""
    provider_name = "subx"
    hash_verifiable = False

    languages = {
        Language.fromalpha2("es"),
        Language("spa", "MX"),
    }

    video_types = (Episode, Movie)
    subtitle_class = SubxSubtitle

    def __init__(self, api_key=None):
        """
        Initialize SubX provider.
        
        Args:
            api_key: SubX API key (required)
        """
        if not api_key:
            raise ConfigurationError("SubX API key is required")

        self.session = Session()
        self.session.headers.update({
            "Authorization": f"Bearer {api_key}",
            "User-Agent": os.environ.get("SZ_USER_AGENT", "Sub-Zero/2"),
        })

    def initialize(self):
        """Initialize session."""
        pass

    def terminate(self):
        """Close session."""
        self.session.close()

    def run_query(
        self,
        query,
        video,
        video_type,
        season=None,
        episode=None,
        use_imdb=True,
        validate_titles=False,
    ):
        """
        Execute a search on SubX API.
        
        Args:
            query: Search term (or None if using imdb_id)
            video: Video object
            video_type: Video type ('episode' or 'movie')
            season: Season number to filter (optional)
            episode: Episode number to filter (optional)
            
        Returns:
            List of found subtitles
        """
        # Build search parameters
        params = {
            "limit": 200,
            "video_type": video_type,
        }

        using_imdb = use_imdb and bool(getattr(video, "imdb_id", None))
        # Prefer IMDb ID for more accurate results (per API docs)
        if using_imdb:
            params["imdb_id"] = video.imdb_id
            logger.debug("Using IMDb ID for search: %s", video.imdb_id)
        elif query:
            # Fallback to title search
            params["title"] = query
        else:
            logger.error("No search criteria provided (no imdb_id or query)")
            return []
        
        # Narrow episode searches server side (the API accepts season and episode
        # only with video_type=episode). Episode-only searches exclude season packs,
        # which the season-level step of list_subtitles still finds.
        if video_type == "episode":
            if season is not None and season >= 1:
                params["season"] = season
            if episode is not None and episode >= 1:
                params["episode"] = episode

        # Add year if available (helps narrow results)
        if hasattr(video, 'year') and video.year:
            params["year"] = video.year

        logger.debug("SubX search params: %s", params)

        # Execute request with retry logic
        max_retries = 3
        data = None
        
        for attempt in range(max_retries):
            try:
                _pace_before_request("search")
                response = self.session.get(
                    f"{_SUBX_BASE_URL}/api/subtitles/search",
                    params=params,
                    timeout=10,  # 10s timeout for search (per API docs)
                )
                
                _record_rate_limit(response, "search")

                # Handle specific HTTP status codes per API documentation
                if response.status_code == 400:
                    logger.error("Bad request to SubX API: %s", response.text)
                    return []  # Don't retry on bad requests
                
                elif response.status_code == 401:
                    logger.error("Invalid SubX API key")
                    raise ConfigurationError("Invalid SubX API key")
                
                elif response.status_code == 404:
                    logger.debug("No results found (404)")
                    return []
                
                elif response.status_code == 429:
                    # Wait out a short Retry-After, otherwise stop searching SubX for now
                    retry_after = _retry_after_seconds(response)
                    if attempt < max_retries - 1 and (retry_after is None or retry_after <= _MAX_INLINE_WAIT):
                        wait_time = retry_after if retry_after is not None else 60 * (attempt + 1)
                        logger.debug("Rate limit hit, waiting %ds before retry %d/%d",
                                       wait_time, attempt + 1, max_retries)
                        time.sleep(wait_time)
                        continue
                    message = f"SubX rate limit exceeded (Retry-After: {_retry_after_text(retry_after)})"
                    logger.warning("%s", message)
                    raise APIThrottled(message)

                elif response.status_code >= 500:
                    # Server error - retry with backoff
                    if attempt < max_retries - 1:
                        wait_time = 2 ** attempt
                        logger.warning("Server error %d, retrying in %ds (attempt %d/%d)", 
                                     response.status_code, wait_time, attempt + 1, max_retries)
                        time.sleep(wait_time)
                        continue
                    else:
                        logger.error("Server error persists after %d retries", max_retries)
                        return []
                
                # Success
                response.raise_for_status()
                data = response.json()

                break  # Exit retry loop
                
            except (APIThrottled, ConfigurationError):
                raise
            except Exception as e:
                if attempt < max_retries - 1:
                    logger.warning("SubX API error (attempt %d/%d): %s", 
                                 attempt + 1, max_retries, e)
                    time.sleep(2 ** attempt)
                    continue
                else:
                    logger.error("SubX API error after %d retries: %s", max_retries, e)
                    return []
        
        if data is None:
            logger.error("No data received from SubX API")
            return []

        logger.debug(
            "SubX API response: total=%s | items=%d",
            data.get("total"),
            len(data.get("items", [])),
        )

        subtitles = []
        filtered_count = 0
        season_packs = []  # Store season packs as fallback
        validate = validate_titles and not using_imdb
        wanted_titles = _collect_titles(video, episode=(video_type == "episode"), max_alts=10) if validate else []
        
        for item in data.get("items", []):
            # Filter by season/episode if searching for TV shows
            item_season = item.get("season")
            item_episode = item.get("episode")
            
            logger.debug("Item: season=%s, episode=%s, title=%s", 
                        item_season, item_episode, item.get("title"))
            
            if validate and not _title_search_item_ok(item, video, video_type, wanted_titles):
                logger.debug("Skipping - title search result is another title: %s", item.get("title"))
                filtered_count += 1
                continue

            # Skip if season doesn't match
            if season is not None and item_season != season:
                logger.debug("Skipping - season mismatch (want %s, got %s)", season, item_season)
                filtered_count += 1
                continue
            
            # If looking for specific episode
            if episode is not None:
                # Exact episode match - highest priority
                if item_episode == episode:
                    logger.debug("Found exact episode match")
                # Season pack (episode=None) - save as fallback
                elif item_episode is None and item_season == season:
                    logger.debug("Found season pack - saving as fallback")
                    season_packs.append(item)
                    continue
                # Different episode - skip
                else:
                    logger.debug("Skipping - episode mismatch (want %s, got %s)", episode, item_episode)
                    filtered_count += 1
                    continue

            # Build page URL
            page_url = item.get("page_url")
            if not page_url and item.get("id"):
                page_url = f"{_SUBX_BASE_URL}/api/subtitles/{item['id']}"

            # Detect language variant (Spain vs LatAm) from description
            description = item.get("description") or ""
            spain = _SPANISH_RE.search(description.lower()) is not None
            language = Language.fromalpha2("es") if spain else Language("spa", "MX")

            subtitles.append(self.subtitle_class(
                language=language,
                video=video,
                page_link=page_url,
                title=item.get("title"),
                description=description,
                uploader=item.get("uploader_name", "unknown"),
                download_url=f"{_SUBX_BASE_URL}/api/subtitles/{item['id']}/download",
                season=item_season,
                episode=item_episode,
            ))
        
        # If no exact episode matches found, use season packs as fallback
        if episode is not None and not subtitles and season_packs:
            logger.info("No exact episode matches, using %d season pack(s) as fallback", len(season_packs))
            for item in season_packs:
                page_url = item.get("page_url")
                if not page_url and item.get("id"):
                    page_url = f"{_SUBX_BASE_URL}/api/subtitles/{item['id']}"

                # Detect language variant from description
                description = item.get("description") or ""
                spain = _SPANISH_RE.search(description.lower()) is not None
                language = Language.fromalpha2("es") if spain else Language("spa", "MX")

                subtitles.append(self.subtitle_class(
                    language=language,
                    video=video,
                    page_link=page_url,
                    title=item.get("title"),
                    description=description,
                    uploader=item.get("uploader_name", "unknown"),
                    download_url=f"{_SUBX_BASE_URL}/api/subtitles/{item['id']}/download",
                    season=item.get("season"),
                    episode=item.get("episode"),
                ))
        
        logger.debug("After filtering: %d subtitles (filtered out %d)", len(subtitles), filtered_count)

        return subtitles

    def list_subtitles(self, video, languages):
        """
        List available subtitles for video.

        With an IMDb ID the search runs by IMDb ID first. Only when that finds
        nothing usable is the title searched, and then each result is checked
        against the video's titles.

        Args:
            video: Video object
            languages: Requested languages

        Returns:
            List of found subtitles
        """
        is_episode = isinstance(video, Episode)
        video_type = "episode" if is_episode else "movie"

        titles = _collect_titles(video, episode=is_episode, max_alts=3)
        if is_episode:
            titles = [_series_sanitizer(title) for title in titles]
        logger.debug("Titles to search: %s", titles)
        if not titles:
            return []

        def steps(title):
            """Returns (query, season, episode) steps, most specific first."""
            if not is_episode:
                return [(title, None, None)]
            return [
                # 1. Exact episode (e.g., "Breaking Bad S03E13")
                (f"{title} S{video.season:02d}E{video.episode:02d}", video.season, video.episode),
                # 2. Season only; season packs are found here
                (f"{title} S{video.season:02d}", video.season, None),
                # 3. Series title only (fallback for poorly tagged content)
                (title, video.season, None),
            ]

        def cascade(title, use_imdb, validate_titles):
            """Runs the steps for one title and returns the first non-empty result."""
            for query, season, episode in steps(title):
                found = self.run_query(
                    query,
                    video,
                    video_type,
                    season=season,
                    episode=episode,
                    use_imdb=use_imdb,
                    validate_titles=validate_titles,
                )
                if found:
                    logger.debug("Found %d subtitles for query: %s", len(found), query)
                    return found
            return []

        # IMDb ID search does not depend on the title, so it runs once
        if video.imdb_id:
            subtitles = cascade(titles[0], use_imdb=True, validate_titles=False)
            if subtitles:
                return subtitles
            logger.debug("Nothing usable for IMDb ID %s, searching by title", video.imdb_id)

        # Title search: validated when the video has an IMDb ID to identify it. Bazarr
        # only sets series_imdb_id on episodes, so for them the title search is the
        # only search and its results must be validated too ("Dark S02E06" also
        # returns "His Dark Materials S02E06", "Home Before Dark S02E06"...)
        validate_titles = bool(video.imdb_id or (is_episode and video.series_imdb_id))
        subtitles = []
        for title in titles:
            logger.debug("Searching for %s by title: %s", video_type, title)
            subtitles = cascade(title, use_imdb=False, validate_titles=validate_titles)
            if subtitles:
                break
            time.sleep(1)  # Small delay between different title attempts

        return subtitles

    def download_subtitle(self, subtitle):
        """
        Download subtitle content.

        A 429 response waits out one short Retry-After in place, then raises
        APIThrottled, which throttles SubX for the duration set in the throttle map.

        Args:
            subtitle: Subtitle object to download
        """
        for attempt in range(2):
            _pace_before_request("download")
            try:
                response = self.session.get(
                    subtitle.download_url,
                    timeout=30,
                )
            except Exception as e:
                logger.error("Failed to download subtitle: %s", e)
                raise APIThrottled("Failed to download subtitle")

            _record_rate_limit(response, "download")
            rate_headers = {k: v for k, v in response.headers.items() if k.lower().startswith("x-ratelimit")}
            logger.debug("SubX download HTTP %s, rate limit headers: %s", response.status_code, rate_headers)
            if response.status_code != 429:
                break

            retry_after = _retry_after_seconds(response)
            message = f"SubX download rate limited (HTTP 429, Retry-After: {_retry_after_text(retry_after)})"
            if attempt == 0 and retry_after is not None and retry_after <= _MAX_INLINE_WAIT:
                logger.debug("%s, waiting %ds then retrying", message, retry_after)
                time.sleep(retry_after)
                continue
            logger.warning("%s", message)
            raise APIThrottled(message)

        if response.status_code >= 400:
            logger.warning("SubX download failed with HTTP %s", response.status_code)
            raise APIThrottled("Failed to download subtitle")

        # Process compressed file
        archive = get_archive_from_bytes(response.content)
        if archive is None:
            raise APIThrottled("Unknown or unsupported archive format")

        episode = (
            subtitle.video.episode
            if isinstance(subtitle.video, Episode)
            else None
        )

        subtitle.content = get_subtitle_from_archive(
            archive,
            episode=episode,
        )
