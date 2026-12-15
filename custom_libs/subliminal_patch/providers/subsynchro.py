# -*- coding: utf-8 -*-
import io
import logging
import os
import re

from collections.abc import Iterator
from urllib.parse import urljoin, urlparse
from zipfile import ZipFile, is_zipfile

from bs4 import BeautifulSoup, Tag
from requests import Session
from guessit import guessit
from requests.exceptions import JSONDecodeError

from subliminal import Movie
from subliminal.subtitle import SUBTITLE_EXTENSIONS, fix_line_ending
from subliminal_patch.exceptions import APIThrottled
from subliminal_patch.providers import Provider
from subliminal_patch.subtitle import Subtitle, guess_matches
from subzero.language import Language

from subliminal_patch.providers.utils import read_archive_member

logger = logging.getLogger(__name__)

SERVER_URL = "https://www.subsynchro.com/include/ajax/subMarin.php"
SEARCH_URL = "https://www.subsynchro.com/tous-les-films.html"
PAGE_URL = "https://www.subsynchro.com"
REQUEST_TIMEOUT = 10
FILM_TABLE_SELECTOR = "table.liste_release"
SHORT_TITLE_LENGTH = 5


def _normalize_title(text: str) -> str:
    """Normalize a title for comparison: casefold, drop punctuation, collapse spaces.

    :param text: Raw title.
    :return: Normalized title, possibly empty.
    """
    return " ".join(re.sub(r"[\W_]+", " ", text.casefold()).split())


def _title_matches(video_title: str, candidate: str) -> bool:
    """Check whether a candidate film title matches the video title.

    Short titles (fewer than ``SHORT_TITLE_LENGTH`` normalized characters, such as
    ``Up``, ``Her`` or ``It``) must equal the candidate exactly, because a substring
    or phrase check matches many unrelated films. Longer titles must appear in the
    candidate as a whole-word phrase, so ``Matrix`` matches ``The Matrix Reloaded``
    but ``Up`` does not match ``Upgrade``.

    :param video_title: Title of the video being searched.
    :param candidate: Title found on the site.
    :return: True when the titles match.
    """
    wanted = _normalize_title(video_title)
    found = _normalize_title(candidate)
    if not wanted or not found:
        return False
    if len(wanted) < SHORT_TITLE_LENGTH:
        return wanted == found
    return f" {wanted} " in f" {found} "


def _film_matches(
    video: Movie, titles: list[str], film_year: int | None
) -> set[str] | None:
    """Check a film candidate against the video title and year.

    :param video: The video being searched.
    :param titles: Known titles of the film (French and original).
    :param film_year: Year of the film as found in its page URL, if any.
    :return: The set of matched properties, or None when the film does not match.
    """
    if not any(_title_matches(video.title, title) for title in titles):
        return None

    matches = {"title"}
    if video.year and film_year:
        if film_year != video.year:
            return None
        matches.add("year")
    return matches


def _absolute(href: str) -> str:
    """Resolve a link found on the site against the site root.

    Links on Subsynchro pages are relative to the site root, not to the page they
    appear on, so resolving against the current page would produce wrong URLs.

    :param href: Link as written in the page.
    :return: Absolute URL.
    """
    return urljoin(f"{PAGE_URL}/", href)


def _year_from_url(url: str) -> int | None:
    """Extract the release year from a film page URL such as ``/2010/278-inception.html``.

    :param url: Absolute or relative film page URL.
    :return: The year, or None when the URL does not contain one.
    """
    found = re.search(r"/(\d{4})/\d+-", urlparse(url).path)
    return int(found.group(1)) if found else None


class SubsynchroSubtitle(Subtitle):
    """Subtitle found on Subsynchro, downloaded as a ZIP archive."""

    provider_name = "subsynchro"
    hash_verifiable = False

    def __init__(
        self,
        language: Language,
        release_info: str,
        filename: str,
        download_url: str,
        matches: set[str] | None,
    ) -> None:
        """Create a Subsynchro subtitle.

        :param language: Language of the subtitle.
        :param release_info: Release name the subtitle was made for.
        :param filename: Name of the subtitle file inside the archive.
        :param download_url: URL of the download page or ZIP file.
        :param matches: Properties already matched during the search.
        """
        super().__init__(language, hearing_impaired=False, page_link=download_url)
        self.download_url = download_url
        self.filename = filename
        self.release_info = (
            release_info if len(release_info) > len(filename) else filename
        )
        self.matches = matches or set()

    @property
    def id(self) -> str:
        """Unique identifier of the subtitle, its download URL."""
        return self.download_url

    def get_matches(self, video: Movie) -> set[str]:
        """Compute matches from the subtitle filename and release name.

        :param video: The video being searched.
        :return: The accumulated set of matches.
        """
        for name in (self.filename, self.release_info):
            self.matches |= guess_matches(video, guessit(name))
        return self.matches


class SubsynchroProvider(Provider):
    """Subsynchro Provider.

    Searches the site's JSON endpoint first. If that endpoint is unavailable or
    no longer returns JSON, falls back to the HTML search form and scrapes the
    film, release and file pages.
    """

    languages = {Language.fromalpha2(l) for l in ["fr"]}
    language_list = list(languages)
    video_types = (Movie,)

    def initialize(self) -> None:
        """Create the HTTP session used for all requests."""
        self.session = Session()
        self.session.headers = {"User-Agent": "Bazarr", "Referer": PAGE_URL}

    def terminate(self) -> None:
        """Close the HTTP session."""
        self.session.close()

    def query(self, languages: set[Language], video: Movie) -> list[SubsynchroSubtitle]:
        """Search subtitles for a video.

        :param languages: Requested languages (only French is supported).
        :param video: The video being searched.
        :return: The subtitles found.
        """
        subtitles = self._query_api(video)
        if subtitles is None:
            logger.warning("Subsynchro JSON endpoint unavailable, falling back to HTML search")
            subtitles = self._query_html(video)
        return subtitles

    def list_subtitles(self, video: Movie, languages: set[Language]) -> list[SubsynchroSubtitle]:
        """List subtitles for a video.

        :param video: The video being searched.
        :param languages: Requested languages.
        :return: The subtitles found.
        """
        return self.query(languages, video)

    def _query_api(self, video: Movie) -> list[SubsynchroSubtitle] | None:
        """Search through the legacy JSON endpoint.

        :param video: The video being searched.
        :return: The subtitles found, an empty list when the site reports no
            results, or None when the endpoint is unusable and the HTML search
            should be used instead.
        """
        params = {"title": video.title, "year": video.year}
        logger.debug("Searching subtitles from params: %s", params)

        response = self.session.get(SERVER_URL, params=params, timeout=REQUEST_TIMEOUT)
        if not response.ok:
            logger.debug("Subsynchro JSON endpoint returned HTTP %s", response.status_code)
            return None

        try:
            results = response.json()
        except JSONDecodeError:
            logger.debug("Subsynchro JSON endpoint returned a non-JSON response")
            return None

        if not isinstance(results, dict):
            return None

        status = results.get("status")
        if status != 200:
            logger.debug("No subtitles found (status %s)", status)
            return []

        subtitles = []
        for entry in results.get("data", []):
            download_url = entry.get("telechargement")
            if not download_url:
                continue

            titles = [entry.get("titre") or "", entry.get("titre_original") or ""]
            matches = set()
            if any(_title_matches(video.title, title) for title in titles):
                # Year is already set on the query
                matches.update(["title", "year"])

            subtitles.append(
                SubsynchroSubtitle(
                    self.language_list[0],
                    entry.get("release", "n/a"),
                    entry.get("filename", "n/a"),
                    download_url,
                    matches,
                )
            )
        return subtitles

    def _query_html(self, video: Movie) -> list[SubsynchroSubtitle]:
        """Search through the HTML search form and scrape the result pages.

        :param video: The video being searched.
        :return: The subtitles found.
        """
        response = self.session.post(
            SEARCH_URL, files={"q": (None, video.title)}, timeout=REQUEST_TIMEOUT
        )
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")

        if soup.select_one(FILM_TABLE_SELECTOR):
            # A single film matched and the site redirected straight to its page
            candidates = [(response.url, [_og_title(soup)], soup)]
        else:
            candidates = [
                (_absolute(link["href"]), titles, None)
                for link, titles in _list_candidates(soup)
            ]

        subtitles = []
        for film_url, titles, film_soup in candidates:
            matches = _film_matches(video, titles, _year_from_url(film_url))
            if matches is None:
                continue
            if film_soup is None:
                film_soup = self._get_soup(film_url)
            subtitles.extend(self._subtitles_from_film(film_soup, matches))
        return subtitles

    def _subtitles_from_film(
        self, film_soup: BeautifulSoup, matches: set[str]
    ) -> list[SubsynchroSubtitle]:
        """Collect subtitles from every release of a film that has files.

        :param film_soup: Parsed film page.
        :param matches: Film-level matches to copy onto each subtitle.
        :return: The subtitles found.
        """
        subtitles = []
        for row in film_soup.select(f"{FILM_TABLE_SELECTOR} tr.ligne"):
            if "fichier_1" not in row.get("class", []):
                continue
            link = row.select_one("td.col3 a[title]")
            if link is None:
                continue

            release_url = _absolute(link["href"])
            release_info = link["title"]
            release_soup = self._get_soup(release_url)

            for article in release_soup.select("article.fichier"):
                name = article.select_one("h4 a")
                download = article.select_one("a.telecharger")
                if name is None or download is None:
                    continue
                subtitles.append(
                    SubsynchroSubtitle(
                        self.language_list[0],
                        release_info,
                        name.get_text(strip=True),
                        _absolute(download["href"]),
                        set(matches),
                    )
                )
        return subtitles

    def _get_soup(self, url: str) -> BeautifulSoup:
        """Fetch a page and parse it.

        :param url: Absolute page URL.
        :return: The parsed page.
        """
        response = self.session.get(url, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        return BeautifulSoup(response.text, "html.parser")

    def get_file(self, archive: ZipFile) -> bytes:
        """Return the first subtitle file found in a ZIP archive.

        :param archive: The opened ZIP archive.
        :return: Content of the subtitle file.
        :raises APIThrottled: When the archive holds no subtitle file.
        """
        for name in archive.namelist():
            if os.path.split(name)[-1].startswith("."):
                continue

            if not name.lower().endswith(SUBTITLE_EXTENSIONS):
                continue

            logger.debug("Returning from archive: %s", name)
            return read_archive_member(archive, name)

        raise APIThrottled("Can not find the subtitle in the zip file")

    def download_subtitle(self, subtitle: SubsynchroSubtitle) -> None:
        """Download a subtitle and store its content on the subtitle object.

        :param subtitle: The subtitle to download.
        :raises APIThrottled: When the download is not a ZIP archive.
        """
        logger.debug("Downloading subtitle %s", subtitle.download_url)

        response = self.session.get(
            subtitle.download_url, allow_redirects=True, timeout=REQUEST_TIMEOUT
        )
        response.raise_for_status()

        stream = io.BytesIO(response.content)
        if is_zipfile(stream):
            logger.debug("Zip file found")
            subtitle_ = self.get_file(ZipFile(stream))
            subtitle.content = fix_line_ending(subtitle_)
        else:
            raise APIThrottled(f"Unknown file type: {subtitle.download_url}")


def _og_title(soup: BeautifulSoup) -> str:
    """Read the film title from a film page's Open Graph title.

    :param soup: Parsed film page.
    :return: The title, or an empty string when it cannot be found.
    """
    meta = soup.select_one('meta[property="og:title"]')
    if meta is None:
        return ""
    found = re.search(r"«\s*(.+?)\s*»", meta.get("content", ""))
    return found.group(1) if found else ""


def _list_candidates(soup: BeautifulSoup) -> Iterator[tuple[Tag, list[str]]]:
    """Yield film links from a search result list.

    :param soup: Parsed search result page.
    :return: Iterator of ``(link, titles)`` pairs.
    """
    for item in soup.select("li.col2"):
        link = item.select_one("h2 a[href]")
        if link is None:
            continue
        yield link, [link.get_text(strip=True), item.get("title") or ""]
