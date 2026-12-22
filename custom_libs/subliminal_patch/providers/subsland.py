# -*- coding: utf-8 -*-
from __future__ import absolute_import

import logging
import re
from random import randint
from urllib.parse import urljoin

from guessit import guessit
from requests import Session
from requests.utils import requote_uri
from subliminal.exceptions import AuthenticationError
from subliminal.exceptions import ConfigurationError
from subliminal.providers import ParserBeautifulSoup
from subliminal.utils import sanitize
from subliminal.video import Episode
from subliminal.video import Movie
from subliminal_patch.providers import Provider
from subliminal_patch.providers.utils import get_archive_from_bytes
from subliminal_patch.providers.utils import get_subtitle_from_archive
from subliminal_patch.providers.utils import update_matches
from subliminal_patch.subtitle import Subtitle
from subliminal_patch.subtitle import guess_matches
from subzero.language import Language

from .utils import FIRST_THOUSAND_OR_SO_USER_AGENTS as AGENT_LIST


logger = logging.getLogger(__name__)

_BASE_URL = "https://subsland.com"
_SEARCH_URL = _BASE_URL + "/"
_ENCODING = "cp1251"
_MAX_PAGES = 3

# language badges on the search results page
_BADGE_LANGUAGES = {
    "b-bg": Language("bul"),
    "b-en": Language("eng"),
    "b-ru": Language("rus"),
}


def _decode(content):
    return content.decode(_ENCODING, errors="replace")


def _parse_code(text):
    """Parse a release code such as 'S04E09' or 'S01' into (season, episode)."""
    match = re.search(r"\bS(\d{1,2})(?:E(\d{1,3}))?\b", text or "", re.I)
    if not match:
        return None, None

    episode = match.group(2)
    return int(match.group(1)), int(episode) if episode else None


def _parse_fps(text):
    match = re.search(r"([\d.]+)\s*fps", text or "", re.I)
    if not match:
        return None

    try:
        return float(match.group(1))
    except ValueError:
        return None


def _parse_id(page_link):
    match = re.search(r"-(\d+)\.html$", page_link or "")
    return match.group(1) if match else None


def _is_bot_check(response):
    """The site answers a download with an HTML page (Cloudflare Turnstile) when the
    user is not logged in or the session cookies are no longer valid."""
    content_type = response.headers.get("Content-Type", "")
    return "text/html" in content_type or b"cf-turnstile" in (response.content or b"")


# the site's login session; every other cookie of the browser (Cloudflare,
# consent, bot check, last visit) is not needed and is ignored
_SESSION_COOKIES = ("uid", "pass")


def _is_valid_cookie(name, value):
    """uid is the numeric user id, pass a single token with no whitespace."""
    if not value or re.search(r"\s", value):
        return False
    return name != "uid" or value.isdigit()


def _parse_cookies(text):
    """Pick the session cookies out of a browser 'Cookie' request header
    ('a=1; uid=2; pass=3; ...'). The whole header or just 'uid=...; pass=...'
    can be given.

    http.cookies.SimpleCookie is not used on purpose: it silently stops at the
    first pair it does not like (a JSON value, a space) and drops every cookie
    after it, so the session cookies could be lost without an error.
    """
    text = re.sub(r"^\s*cookie\s*:\s*", "", text, flags=re.I)
    cookies = {}

    for pair in text.split(";"):
        name, sep, value = pair.partition("=")
        name, value = name.strip(), value.strip()
        if not sep or name not in _SESSION_COOKIES:
            continue

        if len(value) > 1 and value[0] == value[-1] == '"':
            value = value[1:-1]

        # never put a cookie value in an error: it ends up in the log
        if not _is_valid_cookie(name, value):
            raise ConfigurationError(
                "subsland: invalid value of cookie %r, copy it again as one line" % name
            )

        cookies[name] = value

    missing = [name for name in _SESSION_COOKIES if name not in cookies]
    if missing:
        raise ConfigurationError(
            "subsland: missing cookies %s, copy the whole 'Cookie' request header "
            "while logged in" % ", ".join(missing)
        )

    return cookies


def _search_title(video):
    if isinstance(video, Episode):
        return video.series.strip()

    return video.title.strip()


def _wanted_titles(video):
    if isinstance(video, Episode):
        titles = [video.series] + list(video.alternative_series or [])
    else:
        titles = [video.title] + list(video.alternative_titles or [])

    return {sanitize(title) for title in titles if title}


def _parse_article(article):
    """Turn one <article class="sub"> of the search results into a dict."""
    title_link = article.find("a", class_="sub-title")
    download_link = article.find("a", class_="sub-dl")
    if title_link is None or download_link is None:
        return None

    title_en = title_link.find("span", class_="t-en")
    code_tag = title_en.find("span", class_="t-code") if title_en else None
    if code_tag is not None:
        code_tag.extract()

    title = (title_en or title_link).get_text(" ", strip=True)
    title_bg = title_link.find("span", class_="t-bg")

    language = None
    for badge in article.find_all("a", class_="badge"):
        for css_class in badge.get("class", []):
            if css_class in _BADGE_LANGUAGES:
                language = _BADGE_LANGUAGES[css_class]
                break
        if language:
            break

    code = article.find("span", class_="sub-code")
    season, episode = _parse_code(code.get_text(strip=True) if code else "")

    year = article.find("span", class_="sub-year")
    try:
        year = int(year.get_text(strip=True)) if year else None
    except ValueError:
        year = None

    releases = article.find("div", class_="sub-rel")
    releases = [
        release.strip()
        for release in (releases.get_text() if releases else "").split("·")
        if release.strip()
    ]

    # the links hold Cyrillic: quote them, a Referer header must be latin-1
    page_link = requote_uri(urljoin(_BASE_URL, title_link["href"]))

    return {
        "id": _parse_id(page_link) or download_link["href"],
        "title": title,
        "title_bg": title_bg.get_text(strip=True) if title_bg else None,
        "language": language,
        "season": season,
        "episode": episode,
        "year": year,
        "releases": releases,
        "fps": _parse_fps(article.get_text(" ")),
        "page_link": page_link,
        "download_link": requote_uri(urljoin(_BASE_URL, download_link["href"])),
    }


def _matches_video(item, video):
    if sanitize(item["title"]) not in _wanted_titles(video):
        return False

    if isinstance(video, Episode):
        if item["season"] is None or item["season"] != video.season:
            return False
        # a missing episode number means a season pack
        return item["episode"] is None or item["episode"] == video.episode

    # movies have no SxxEyy code
    if item["season"] is not None:
        return False

    if video.year and item["year"]:
        return abs(item["year"] - video.year) <= 1

    return True


class SubslandSubtitle(Subtitle):
    provider_name = "subsland"

    def __init__(
        self,
        language,
        page_link,
        download_link,
        subtitle_id,
        title,
        release_names,
        season=None,
        episode=None,
        year=None,
        video=None,
        fps=None,
    ):
        super(SubslandSubtitle, self).__init__(language, page_link=page_link)
        self.download_link = download_link
        self.subtitle_id = str(subtitle_id)
        self.title = title or ""
        self.release_names = release_names or []
        self.release_info = "\n".join(self.release_names) or self.title
        self.season = season
        self.episode = episode
        self.year = year
        self.video = video
        self.fps = fps
        self.matches = set()

    @property
    def id(self):
        return self.subtitle_id

    def get_fps(self):
        return self.fps

    def make_picklable(self):
        self.content = None
        self._is_valid = False
        return self

    def get_matches(self, video):
        self.matches = set()

        if isinstance(video, Episode):
            guess = guessit(
                "%s S%02dE%02d" % (self.title, self.season or 0, self.episode or video.episode),
                {"type": "episode"},
            )
        else:
            guess = guessit(
                "%s %s" % (self.title, self.year or ""), {"type": "movie"}
            )

        self.matches |= guess_matches(video, guess)
        update_matches(self.matches, video, self.release_info, split="\n")

        if video.year and self.year == video.year:
            self.matches.add("year")

        return self.matches


class SubslandProvider(Provider):
    """subsland.com - Bulgarian (and some English / Russian) subtitles.

    Downloads need a logged-in session: anonymous users get a Cloudflare Turnstile
    check and a small weekly limit, and the login form itself has a captcha. The user
    logs in with a browser and copies the session cookies into the settings.
    """

    languages = set(_BADGE_LANGUAGES.values())
    video_types = (Episode, Movie)

    def __init__(self, cookies=None):
        if not cookies or not cookies.strip():
            raise ConfigurationError("subsland: session cookies are required")

        self.cookies = _parse_cookies(cookies)
        self.session = None

    def initialize(self):
        self.session = Session()
        self.session.headers["User-Agent"] = AGENT_LIST[randint(0, len(AGENT_LIST) - 1)]
        self.session.headers["Accept-Language"] = "bg,en-US;q=0.8,en;q=0.6"
        self.session.headers["Referer"] = _BASE_URL + "/"

        for key, value in self.cookies.items():
            self.session.cookies.set(key, value, domain="subsland.com")

        response = self._get(_BASE_URL + "/", timeout=20)
        response.raise_for_status()
        if 'href="/login"' in _decode(response.content):
            raise AuthenticationError("subsland: cookies are not valid anymore")

        logger.debug("Subsland cookies are valid")

    def _get(self, url, **kwargs):
        response = self.session.get(url, **kwargs)
        self._check_session_cookies()
        return response

    def _check_session_cookies(self):
        """requests stores every Set-Cookie of a response in the session. Keep a
        uid or pass the site sends only if it is valid, otherwise drop it and put
        back the last valid one. Never log the values."""
        jar = self.session.cookies
        updated = {}
        for cookie in list(jar):
            if cookie.name not in _SESSION_COOKIES:
                continue
            if _is_valid_cookie(cookie.name, cookie.value):
                # the jar is sorted by domain, so a new value can come before the old one
                if cookie.value != self.cookies[cookie.name]:
                    updated[cookie.name] = cookie.value
            else:
                logger.debug("Dropping invalid Subsland cookie %r", cookie.name)
                jar.clear(cookie.domain, cookie.path, cookie.name)
        self.cookies.update(updated)

        for name in _SESSION_COOKIES:
            if name not in jar:
                jar.set(name, self.cookies[name], domain="subsland.com")

    def terminate(self):
        if self.session is not None:
            self.session.close()

    def _search(self, title):
        items = []
        params = {"s": title, "w": "name", "category": 0}

        for page in range(_MAX_PAGES):
            if page:
                params["page"] = page

            logger.debug("Searching Subsland subtitles: %r", params)
            response = self._get(_SEARCH_URL, params=params, timeout=20)
            response.raise_for_status()

            soup = ParserBeautifulSoup(_decode(response.content), ["lxml", "html.parser"])
            for article in soup.find_all("article", class_="sub"):
                item = _parse_article(article)
                if item is not None:
                    items.append(item)

            if soup.select_one('nav.pager a[rel="next"]') is None:
                break

        return items

    def list_subtitles(self, video, languages):
        subtitles = []

        for item in self._search(_search_title(video)):
            if item["language"] not in languages:
                continue
            if not _matches_video(item, video):
                continue

            subtitle = SubslandSubtitle(
                language=item["language"],
                page_link=item["page_link"],
                download_link=item["download_link"],
                subtitle_id=item["id"],
                title=item["title"],
                release_names=item["releases"],
                season=item["season"],
                episode=item["episode"],
                year=item["year"],
                video=video,
                fps=item["fps"],
            )
            logger.debug("Found Subsland subtitle: %s", subtitle)
            subtitles.append(subtitle)

        return subtitles

    def download_subtitle(self, subtitle):
        logger.debug("Downloading Subsland subtitle %r", subtitle.download_link)
        response = self._get(
            subtitle.download_link, timeout=30, headers={"Referer": subtitle.page_link}
        )

        if response.status_code == 403 or _is_bot_check(response):
            raise AuthenticationError(
                "subsland: download refused, log in again and update the cookies"
            )
        response.raise_for_status()

        archive = get_archive_from_bytes(response.content)
        if archive is None:
            logger.error(
                "Ignore unsupported Subsland archive (status %s, type %s)",
                response.status_code,
                response.headers.get("Content-Type"),
            )
            return

        subtitle.content = get_subtitle_from_archive(
            archive,
            episode=subtitle.video.episode if isinstance(subtitle.video, Episode) else None,
            get_first_subtitle=not isinstance(subtitle.video, Episode),
        )
        if not subtitle.content:
            logger.error(
                "No subtitle found in Subsland archive (status %s, type %s)",
                response.status_code,
                response.headers.get("Content-Type"),
            )
