# -*- coding: utf-8 -*-
from __future__ import absolute_import
import base64
import io
import logging
import os
import zipfile
import re
import copy
from py7zr import SevenZipFile, is_7zfile
from PIL import Image

try:
    from urlparse import urljoin
except ImportError:
    from urllib.parse import urljoin

import pysubs2
import rarfile
from babelfish import language_converters
from subzero.language import Language
from guessit import guessit
from requests import Session
from six import text_type
from random import randint, randrange

from subliminal.providers import ParserBeautifulSoup
from subliminal_patch.pitcher import get_solve_cooldown, pitchers
from subliminal_patch.providers import Provider
from subliminal.subtitle import (
    SUBTITLE_EXTENSIONS,
    fix_line_ending
)
from subliminal_patch.subtitle import (
    Subtitle,
    guess_matches
)
from .utils import FIRST_THOUSAND_OR_SO_USER_AGENTS as AGENT_LIST
from subliminal.video import Episode, Movie

logger = logging.getLogger(__name__)

language_converters.register('zimuku = subliminal_patch.converters.zimuku:zimukuConverter')

supported_languages = list(language_converters['zimuku'].to_zimuku.keys())


class ZimukuSubtitle(Subtitle):
    """Zimuku Subtitle."""

    provider_name = "zimuku"

    def __init__(self, language, page_link, version, session, year, mixed_chinese=False,
                 raw_name=None, entry_title=None, season=None):
        super(ZimukuSubtitle, self).__init__(language, page_link=page_link)
        self.version = version
        self.release_info = version
        self.hearing_impaired = False
        self.encoding = "utf-8"
        self.session = session
        self.year = year
        self.mixed_chinese = mixed_chinese
        # Full subtitle name as listed (version drops the CJK parts) and the title of
        # the search result it was listed under, with the season read from that title.
        self.raw_name = raw_name or version
        self.entry_title = entry_title
        self.season = season
        self.target_episode = None
        self.matches = set()

    @property
    def id(self):
        return self.page_link

    def get_matches(self, video):
        if video.year == self.year:
            self.matches.add('year')

        # episode
        if isinstance(video, Episode):
            info = guessit(self.version, {"type": "episode"})
            # other properties
            self.matches |= guess_matches(video, info)

            # Anime on Zimuku is listed under Chinese/Japanese titles and released as
            # season packs ("[Group][Title 第三季][01-11][1080P]..."), so guessit gets
            # neither series, season nor episode from the name. The search result the
            # subtitle came from already identifies them: it was filtered by season,
            # and its title carries the show's names.
            if (self.season == video.season
                    and _title_in_entry(self.entry_title, [video.series] + list(video.alternative_series or []))):
                self.matches |= {"series", "season"}
                # Names without episode numbers are left alone: they are as often a
                # special or movie listed under the same title as they are a pack.
                if video.episode in _episodes_in_name(self.raw_name):
                    self.matches.add("episode")
            if "episode" in self.matches:
                # the archive may hold a whole season; pick this episode from it
                self.target_episode = video.episode

            # add year to matches if video doesn't have a year but series, season and episode are matched
            if not video.year and all(item in self.matches for item in ['series', 'season', 'episode']):
                self.matches |= {'year'}
        # movie
        elif isinstance(video, Movie):
            # other properties
            self.matches |= guess_matches(video, guessit(self.version, {"type": "movie"}))

        return self.matches


def string_to_hex(s):
    val = ""
    for i in s:
        val += hex(ord(i))[2:]
    return val


class SevenZipArchive(object):
    def __init__(self, stream_or_bytes):
        if isinstance(stream_or_bytes, (bytes, bytearray)):
            stream = io.BytesIO(stream_or_bytes)
        else:
            stream = stream_or_bytes
            stream.seek(0)
        self._archive = SevenZipFile(stream, mode="r")
        self._files = self._archive.readall()

    def namelist(self):
        return list(self._files.keys())

    def read(self, name):
        bio = self._files.get(name)
        if bio is not None:
            bio.seek(0)
            return bio.read()
        return None

    def close(self):
        try:
            self._archive.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()


# ---------------------------------------------------------------------------
# Yunsuo WAF CAPTCHA Solver Constants
# ---------------------------------------------------------------------------
# Yunsuo CAPTCHA always renders exactly 5 digits
_CAPTCHA_DIGIT_COUNT = 5

# Horizontal width (in pixels) allocated for each digit slot (e.g. 0-19, 20-39, etc.)
_CAPTCHA_SLOT_WIDTH = 20

# Minimum expected image width (standard Yunsuo CAPTCHA is ~100px)
_CAPTCHA_MIN_WIDTH = 90

# Minimum expected image height (standard Yunsuo CAPTCHA is ~30px)
_CAPTCHA_MIN_HEIGHT = 22

# Vertical pixel row range [6, 22) scanned for digit strokes, avoiding top/bottom border noise
_CAPTCHA_SCAN_Y_RANGE = range(6, 22)

# Minimum green channel value (0-255) required for a pixel to be considered foreground
_GREEN_MIN_INTENSITY = 80

# Minimum difference (G - R and G - B) required to filter out neutral/gray noise lines
_GREEN_DOMINANCE_THRESHOLD = 30

# Maximum allowed bitwise pixel mismatches across a 14-row template before rejecting a digit
_MAX_PIXEL_MISMATCH_THRESHOLD = 15

# Maximum number of challenge attempts in the bypass loop to prevent hanging
_MAX_YUNSUO_RETRIES = 6

# ---------------------------------------------------------------------------
# Yunsuo BMP CAPTCHA Digit Bitmaps (14 rows high, 7-9 cols wide)
# ---------------------------------------------------------------------------
# Each digit is mapped to (width, [14 row bitmasks]) where the most significant
# bit (w - 1) is the leftmost pixel and bit 0 is the rightmost.
#
# To inspect or visualize these bitmasks as ASCII art, run in terminal:
#
#   python3 -c '
#   from subliminal_patch.providers.zimuku import _DIGIT_TEMPLATES
#   for digit, (w, rows) in _DIGIT_TEMPLATES.items():
#       print(f"=== Digit {digit} ===")
#       for r in rows:
#           print("".join("#" if (r >> (w - 1 - x)) & 1 else " " for x in range(w)))
#       print()
#   '
# ---------------------------------------------------------------------------
_DIGIT_TEMPLATES = {
    "0": (8, (0x3C, 0x7E, 0x66, 0xC3, 0xC3, 0xC3, 0xDB, 0xCB, 0xC3, 0xC3, 0xC3, 0x66, 0x7E, 0x3C)),
    "1": (7, (0x18, 0x78, 0x68, 0x08, 0x08, 0x08, 0x08, 0x08, 0x08, 0x08, 0x08, 0x08, 0x7F, 0x7F)),
    "2": (8, (0x7C, 0xFE, 0x87, 0x03, 0x03, 0x03, 0x07, 0x06, 0x0C, 0x18, 0x30, 0x60, 0xFF, 0xFF)),
    "3": (8, (0x7C, 0xFE, 0x87, 0x03, 0x03, 0x07, 0x1E, 0x1E, 0x03, 0x03, 0x03, 0x87, 0xFE, 0x7C)),
    "4": (9, (0x01C, 0x01C, 0x01C, 0x03C, 0x02C, 0x06C, 0x0CC, 0x0CC, 0x18C, 0x1FF, 0x1FF, 0x00E, 0x00C, 0x00C)),
    "5": (8, (0x7E, 0x7E, 0x60, 0x60, 0x60, 0x7E, 0x7F, 0x03, 0x03, 0x03, 0x03, 0x82, 0xFE, 0x7C)),
    "6": (8, (0x3C, 0x3E, 0x62, 0x60, 0xC0, 0xC0, 0xFE, 0xFF, 0xC3, 0xC3, 0xC3, 0x43, 0x7E, 0x3C)),
    "7": (8, (0xFF, 0xFF, 0x06, 0x06, 0x06, 0x0C, 0x0C, 0x0C, 0x08, 0x08, 0x18, 0x10, 0x18, 0x30)),
    "8": (8, (0x3C, 0x7E, 0xE7, 0xC3, 0xC3, 0x66, 0x7E, 0x7E, 0xC3, 0xC3, 0xC3, 0xC3, 0x7E, 0x3C)),
    "9": (8, (0x3C, 0x7E, 0xE6, 0xC3, 0xC3, 0xC3, 0xFF, 0x7F, 0x3B, 0x03, 0x06, 0x46, 0x7E, 0x3C)),
}


def _is_green_stroke(r, g, b):
    return (
        g > _GREEN_MIN_INTENSITY
        and (g - r > _GREEN_DOMINANCE_THRESHOLD)
        and (g - b > _GREEN_DOMINANCE_THRESHOLD)
    )


def solve_bmp_captcha(bmp_bytes):
    """Solves the 5-digit Yunsuo BMP captcha locally using template matching."""
    try:
        img = Image.open(io.BytesIO(bmp_bytes)).convert("RGB")
        width, height = img.size
        if width < _CAPTCHA_MIN_WIDTH or height < _CAPTCHA_MIN_HEIGHT:
            return None

        pixels = img.load()
        grid = [
            [_is_green_stroke(r, g, b) for r, g, b in (pixels[x, y] for x in range(width))]
            for y in range(height)
        ]

        digits = []
        for d in range(_CAPTCHA_DIGIT_COUNT):
            slot_start = d * _CAPTCHA_SLOT_WIDTH
            slot_end = (d + 1) * _CAPTCHA_SLOT_WIDTH
            pts = [(x, y) for y in _CAPTCHA_SCAN_Y_RANGE for x in range(slot_start, slot_end) if grid[y][x]]
            if not pts:
                return None
            min_x = min(x for x, _ in pts)
            min_y = min(y for _, y in pts)

            best_digit, best_diff = "?", float("inf")
            for digit, (w, rows) in _DIGIT_TEMPLATES.items():
                diff = 0
                for dy, row_mask in enumerate(rows):
                    py = min_y + dy
                    if py >= height:
                        diff += row_mask.bit_count()
                        continue
                    row_slice = grid[py][min_x:min_x + w]
                    val = 0
                    for b in row_slice:
                        val = (val << 1) | b
                    if len(row_slice) < w:
                        val <<= (w - len(row_slice))
                    diff += (val ^ row_mask).bit_count()
                if diff < best_diff:
                    best_diff = diff
                    best_digit = digit

            if best_diff > _MAX_PIXEL_MISMATCH_THRESHOLD:
                return None
            digits.append(best_digit)

        return "".join(digits) if len(digits) == _CAPTCHA_DIGIT_COUNT else None
    except Exception as e:
        logger.debug("Failed to solve BMP captcha locally: %s", e)
        return None


def _external_pitcher_name() -> str | None:
    """Return the name of the paid pitcher configured for image captchas.

    :return: The pitcher name, or None if no external service is configured.
    """
    anticaptcha_class = os.environ.get("ANTICAPTCHA_CLASS")
    if not anticaptcha_class:
        return None

    pitcher_names = {
        "AntiCaptchaProxyLess": "AntiCaptchaImageToText",
        "CaptchaAIProxyLess": "CaptchaAIImageToText",
    }
    return pitcher_names.get(anticaptcha_class, "DeathByCaptchaImageToText")


def _solve_with_external_pitcher(image_bytes: bytes) -> str | None:
    """Solve a verification image with the configured paid anti-captcha service.

    Each call makes at most one paid attempt (a single decode, no internal
    retries). The pitcher's cooldown after a failure is applied in
    ``Pitcher.throw``.

    :param image_bytes: Raw BMP image bytes of the verification challenge.
    :return: The solved text, or None if no paid attempt was made or it failed.
    """
    image_pitcher = _external_pitcher_name()
    if not image_pitcher:
        return None

    solved = None
    try:
        img_fp = io.BytesIO()
        Image.open(io.BytesIO(image_bytes)).convert("RGB").save(img_fp, "PNG")
        img_fp.seek(0)
        pitcher = pitchers.get_pitcher(image_pitcher)("Zimuku", img_fp, tries=1)
        solved = pitcher.throw()
    except Exception as e:
        logger.warning("External anti-captcha pitcher failed: %s", e)

    if solved:
        logger.info("Zimuku captcha solved by external service (%s)", image_pitcher)
    return solved


class ZimukuProvider(Provider):
    """Zimuku Provider."""

    languages = {Language(*l) for l in supported_languages}
    video_types = (Episode, Movie)
    logger.info(str(supported_languages))

    server_url = "https://zimuku.org"
    search_url = "/search?q={}"

    subtitle_class = ZimukuSubtitle

    def __init__(self):
        self.session = None

    verify_token = ""
    code = ""
    location_re = re.compile(
        r'self\.location = "(.*)" \+ stringToHex\(')
    verification_image_re = re.compile(r'<img.*?src="data:image/bmp;base64,(.*?)".*?>')

    def yunsuo_bypass(self, url, *args, **kwargs):
        """Fetch a URL, solving the Yunsuo WAF challenge when one is served.

        At most one paid external solve is made per call, regardless of how
        many challenge pages are served. Other challenge attempts use the
        local solver or a random guess. If a paid answer is submitted and the
        server still serves a challenge, the paid pitcher is put into cooldown.

        :param url: URL to fetch.
        :return: The final response object.
        """
        external_attempted = False
        pending_paid_pitcher: str | None = None

        def parse_verification_image(image_content: str) -> str:
            """Return the challenge answer for a base64 BMP verification image.

            :param image_content: Base64 encoded BMP image from the challenge page.
            :return: The answer to submit, as a string.
            """
            nonlocal external_attempted, pending_paid_pitcher
            raw_bytes = None
            try:
                raw_bytes = base64.b64decode(image_content)
                solved = solve_bmp_captcha(raw_bytes)
                if solved:
                    logger.debug("Zimuku Yunsuo captcha solved locally: %s", solved)
                    return solved
            except Exception as e:
                logger.debug("Local captcha solver error: %s", e)

            if raw_bytes is not None and not external_attempted:
                external_attempted = True
                image_pitcher = _external_pitcher_name()
                solved = _solve_with_external_pitcher(raw_bytes)
                if solved:
                    pending_paid_pitcher = image_pitcher
                    return solved

            return f"{randrange(800, 1920)},{randrange(600, 1080)}"

        for _ in range(_MAX_YUNSUO_RETRIES):
            r = self.session.get(url, *args, **kwargs)
            if r.status_code == 404:
                if pending_paid_pitcher is not None:
                    logger.warning("Zimuku paid captcha answer was rejected, pausing %s solving",
                                   pending_paid_pitcher)
                    get_solve_cooldown(pending_paid_pitcher).report_failure()
                    pending_paid_pitcher = None
                # mock js script logic
                tr = self.location_re.findall(r.text)
                verification_image = self.verification_image_re.findall(r.text)
                if verification_image:
                    self.code = parse_verification_image(verification_image[0])
                else:
                    self.code = f"{randrange(800, 1920)},{randrange(600, 1080)}"
                self.session.cookies.set("srcurl", string_to_hex(r.url), path="/")
                if tr:
                    verify_url = urljoin(self.server_url, tr[0] + string_to_hex(self.code))
                    self.session.get(verify_url, allow_redirects=False, headers={"Referer": r.url})
                continue
            if not self.location_re.findall(r.text):
                self.verify_token = string_to_hex(self.code)
                return r

        logger.warning("Zimuku Yunsuo bypass exceeded max retries for %s", url)
        return r

    def initialize(self):
        self.session = Session()
        self.session.headers["User-Agent"] = AGENT_LIST[randint(0, len(AGENT_LIST) - 1)]

    def terminate(self):
        self.session.close()

    def _parse_episode_page(self, link, year, entry_title=None, season=None):
        if link.startswith("//"):
            link = "https:" + link
        r = self.yunsuo_bypass(link)
        bs_obj = ParserBeautifulSoup(
            r.content.decode("utf-8", "ignore"), ["html.parser"]
        )
        subs_body = bs_obj.find("tbody")
        if not subs_body:
            return []
        subs = []
        for sub in subs_body.find_all("tr"):
            a = sub.find("a")
            if not a:
                continue

            # Format check: ignore SUP subtitles (Bazarr only supports text subtitles)
            fmt_span = sub.find("span", class_="label-info")
            if fmt_span and fmt_span.get_text(strip=True).upper() == "SUP":
                logger.debug("Zimuku skipping SUP subtitle %r", a.text.strip())
                continue
            if re.search(r'\.sup(?:\.|$|\s)', a.text, re.IGNORECASE) and not any(ext in a.text.lower() for ext in ['.srt', '.ass', '.ssa']):
                logger.debug("Zimuku skipping .sup in title %r", a.text.strip())
                continue

            raw_name = a.text.strip()
            name = _extract_name(a.text)
            name = os.path.splitext(name)[
                0
            ]  # remove ext because it can be an archive type

            lang_td = sub.find("td", class_="tac lang")
            if not lang_td:
                continue
            lang_imgs = [img.attrs.get("src", "") for img in lang_td.find_all("img")]
            has_china = any("china" in src or "jollyroger" in src for src in lang_imgs)
            has_hk = any("hongkong" in src for src in lang_imgs)
            has_en = any("uk" in src or "en" in src for src in lang_imgs)

            language_list = []
            if has_china and has_hk:
                language_list.append(Language("zho"))
                language_list.append(Language("zho", "TW", None))
            elif has_china:
                language_list.append(Language("zho"))
            elif has_hk:
                language_list.append(Language("zho", "TW", None))

            if has_en:
                language_list.append(Language("eng"))

            if not language_list:
                language_list.append(Language("zho"))
            sub_page_link = urljoin(self.server_url, a.attrs["href"])
            if sub_page_link.startswith("//"):
                sub_page_link = "https:" + sub_page_link
            backup_session = copy.deepcopy(self.session)
            backup_session.headers["Referer"] = link

            # Mark each language of the subtitle as its own subtitle, and add it to the list, when handling archives or subtitles
            # with multiple languages to ensure each language is identified as its own subtitle since they are the same archive file
            # but will have its own file when downloaded and extracted.
            for language in language_list:
                subs.append(
                    self.subtitle_class(language, sub_page_link, name, backup_session, year,
                                        mixed_chinese=has_china and has_hk, raw_name=raw_name,
                                        entry_title=entry_title, season=season)
                )

        return subs

    def query(self, keyword, season=None, episode=None, year=None):
        params = keyword
        if season:
            params += ".S{season:02d}".format(season=season)
        elif year:
            params += " {:4d}".format(year)

        items = self._search_items(params)
        if not items and season:
            # Zimuku lists anime under Chinese/Japanese titles without "S02", and the
            # ".S02" suffix then turns a matching title into zero results. Seasons are
            # still filtered below from the result titles.
            items = self._search_items(keyword)

        subtitles = []
        for item in items:
            tt = item.find("p", class_="tt clearfix")
            if not tt:
                continue
            title_a = tt.find("a")
            if not title_a:
                continue
            entry_title = title_a.text.strip()
            subs_year = year
            entry_season = None
            if season:
                entry_season = _season_from_title(entry_title)
                if entry_season != season:
                    continue
                # episode year in zimuku is the season's year not show's year
                actual_subs_year = re.findall(r"\d{4}", entry_title) or None
                if actual_subs_year:
                    subs_year = int(actual_subs_year[0]) - season + 1
            episode_link = urljoin(self.server_url, title_a.attrs["href"])
            if episode_link.startswith("//"):
                episode_link = "https:" + episode_link
            subtitles += self._parse_episode_page(episode_link, subs_year,
                                                  entry_title=entry_title, season=entry_season)

        # NOTE: shooter result pages are ignored due to the existence of zimuku provider

        return subtitles

    def _search_items(self, params):
        logger.debug("Searching subtitles %r", params)
        search_link = urljoin(self.server_url, text_type(self.search_url).format(params))

        r = self.yunsuo_bypass(search_link, timeout=30)
        r.raise_for_status()

        if not r.content:
            logger.debug("No data returned from provider")
            return []

        html = r.content.decode("utf-8", "ignore")
        # parse window location
        pattern = r"url\s*=\s*'([^']*)'\s*\+\s*url"
        parts = re.findall(pattern, html)
        redirect_url = search_link
        while parts:
            parts.reverse()
            redirect_url = urljoin(self.server_url, "".join(parts))
            r = self.session.get(redirect_url, timeout=30)
            html = r.content.decode("utf-8", "ignore")
            parts = re.findall(pattern, html)
        logger.debug("search url located: " + redirect_url)

        soup = ParserBeautifulSoup(
            r.content.decode("utf-8", "ignore"), ["lxml", "html.parser"]
        )

        # non-shooter result page
        items = soup.find_all("div", {"class": "item"})
        if items:
            logger.debug("enter a non-shooter page")
        return items

    def list_subtitles(self, video, languages):
        if isinstance(video, Episode):
            titles = [video.series] + list(video.alternative_series or [])
        elif isinstance(video, Movie):
            titles = [video.title] + list(video.alternative_titles or [])
        else:
            titles = []
        # dict.fromkeys drops empty and duplicate titles while keeping order
        titles = list(dict.fromkeys(t for t in titles if t))

        subtitles = []
        # Every title costs a search (and possibly a captcha), and Radarr/Sonarr can
        # supply dozens of alternative titles. Stop at the first title whose results
        # are listed under one of the video's titles.
        for title in titles:
            if isinstance(video, Episode):
                found = [
                    s
                    for s in self.query(
                        title,
                        season=video.season,
                        episode=video.episode,
                        year=video.year,
                    )
                    if s.language in languages
                ]
            elif isinstance(video, Movie):
                found = [
                    s
                    for s in self.query(title, year=video.year)
                    if s.language in languages
                ]
            else:
                found = []
            subtitles += found
            if any(_title_in_entry(s.entry_title, titles) for s in found):
                break

        return subtitles

    def download_subtitle(self, subtitle):
        def _get_archive_download_link(yunsuopass, sub_page_link):
            res = yunsuopass(sub_page_link)
            bs_obj = ParserBeautifulSoup(
                res.content.decode("utf-8", "ignore"), ["html.parser"]
            )
            down1 = bs_obj.find("a", {"id": "down1"})
            if not down1 or "href" not in down1.attrs:
                logger.error("Zimuku could not find #down1 link on page %s", sub_page_link)
                return None, None
            down_page_link = urljoin(sub_page_link, down1.attrs["href"])
            if down_page_link.startswith("//"):
                down_page_link = "https:" + down_page_link

            res = yunsuopass(down_page_link)
            bs_obj = ParserBeautifulSoup(
                res.content.decode("utf-8", "ignore"), ["html.parser"]
            )
            rel_a = bs_obj.find("a", {"rel": "nofollow"})
            if not rel_a or "href" not in rel_a.attrs:
                logger.error("Zimuku could not find rel=nofollow download link on %s", down_page_link)
                return None, None
            final_down_link = urljoin(down_page_link, rel_a.attrs["href"])
            if final_down_link.startswith("//"):
                final_down_link = "https:" + final_down_link
            return final_down_link, down_page_link

        # download the subtitle
        logger.info("Downloading subtitle %r", subtitle)
        download_link, down_page_link = _get_archive_download_link(self.yunsuo_bypass, subtitle.page_link)
        if not download_link:
            logger.debug("Unable to resolve download link for %r", subtitle)
            return

        referer = down_page_link or subtitle.page_link
        r = self.yunsuo_bypass(download_link, headers={'Referer': referer}, timeout=30)
        r.raise_for_status()

        cd = r.headers.get("Content-Disposition", "")
        filename = cd.lower()

        if not r.content:
            logger.debug("Unable to download subtitle. No data returned from provider")
            return

        archive_stream = io.BytesIO(r.content)
        archive = None
        if rarfile.is_rarfile(archive_stream):
            logger.debug("Identified rar archive")
            archive = rarfile.RarFile(archive_stream)
            subtitle_content = _get_subtitle_from_archive(
                archive, subtitle.language, mixed_chinese=getattr(subtitle, "mixed_chinese", False),
                episode=getattr(subtitle, "target_episode", None))
        elif zipfile.is_zipfile(archive_stream):
            logger.debug("Identified zip archive")
            archive = zipfile.ZipFile(archive_stream)
            subtitle_content = _get_subtitle_from_archive(
                archive, subtitle.language, mixed_chinese=getattr(subtitle, "mixed_chinese", False),
                episode=getattr(subtitle, "target_episode", None))
        elif archive_stream.seek(0) == 0 and is_7zfile(archive_stream) or ".7z" in filename:
            logger.debug("Identified 7z archive")
            try:
                archive = SevenZipArchive(archive_stream)
                try:
                    subtitle_content = _get_subtitle_from_archive(
                        archive, subtitle.language, mixed_chinese=getattr(subtitle, "mixed_chinese", False),
                        episode=getattr(subtitle, "target_episode", None))
                finally:
                    archive.close()
            except Exception as e:
                logger.warning("Failed to extract 7z archive: %s", e)
                subtitle_content = None
        else:
            is_sub = ""
            for sub_ext in SUBTITLE_EXTENSIONS:
                if sub_ext in filename:
                    is_sub = sub_ext
                    break
            if not is_sub:
                if filename.endswith(".sup") or r.content.startswith(b"PG"):
                    logger.debug("Zimuku downloaded file is unsupported .sup format: %s", filename)
                    return
                logger.debug(
                    "unknown subtitle ext in downloaded file name: {}".format(filename)
                )
                return
            logger.debug("Identified {} file".format(is_sub))
            subtitle_content = r.content

        if subtitle_content:
            subtitle.content = fix_line_ending(subtitle_content)
        else:
            logger.debug("Could not extract subtitle from %r", archive)


def _is_valid_subtitle_content(content):
    """Return True when content can be parsed as a supported subtitle format."""
    if not content or not content.strip():
        return False

    for encoding in ("utf-8-sig", "utf-16", "gb18030", "big5", "cp1252"):
        try:
            text = content.decode(encoding)
        except (LookupError, UnicodeError):
            continue

        # Autodetection handles most formats, but fails on minimal ASS files
        # without a styles section and on MicroDVD files without an FPS header.
        for format_, kwargs in ((None, {}), ("ass", {}), ("microdvd", {"fps": 25})):
            try:
                if len(pysubs2.SSAFile.from_string(text, format_=format_, **kwargs)) > 0:
                    return True
            except Exception:
                continue

    return False


# Archive member labels are not ISO language codes. In particular, "cht"
# is a release-name convention, not the ISO 639-3 code for Chinese.
_CHINESE_VARIANT_LABELS = {
    "chs": (
        r"(?<![a-z0-9])(?:chs|chn|sc|zh[-_.](?:cn|sg|hans)|gb(?:2312|k|18030)?)(?![a-z0-9])",
        ("简体", "簡體", "简中", "簡中", "简英", "簡英", "简日", "簡日"),
    ),
    "cht": (
        r"(?<![a-z0-9])(?:cht|twn|tc|zh[-_.](?:tw|hk|mo|hant)|big5)(?![a-z0-9])",
        ("繁体", "繁體", "繁中", "繁英", "繁日"),
    ),
}


def _chinese_variant_labels(name):
    """Return explicit script labels, checking the filename before its folders."""
    for part in reversed(name.replace("\\", "/").lower().split("/")):
        names = [part]
        try:
            names.append(part.encode("cp437").decode("gbk"))
        except (UnicodeError, LookupError):
            pass
        labels = {
            variant
            for variant, (pattern, markers) in _CHINESE_VARIANT_LABELS.items()
            if any(re.search(pattern, n) or any(marker in n for marker in markers) for n in names)
        }
        if labels:
            return labels
    return set()


def _requested_chinese_variant(language):
    if language is None or language.alpha3 != "zho":
        return None
    if str(language.script) == "Hant":
        return "cht"
    if str(language.script) == "Hans":
        return "chs"
    return "cht" if str(language.country) in ("TW", "HK", "MO") else "chs"


def _get_subtitle_from_archive(archive, language=None, *, mixed_chinese=False, episode=None):
    candidates = []
    requested_variant = _requested_chinese_variant(language)
    namelist = archive.namelist()

    if episode is not None:
        # Season packs: keep only this episode's files. Members without an episode
        # number are kept only if no member has one (single-subtitle archives).
        numbered = {name: _episodes_in_name(name) for name in namelist}
        if any(numbered.values()):
            namelist = [name for name in namelist if episode in numbered[name]]
            if not namelist:
                logger.debug("No member for episode %s in Zimuku archive", episode)

    for subname in namelist:
        # discard hidden files
        if os.path.split(subname)[-1].startswith("."):
            continue

        # discard non-subtitle files
        if not subname.lower().endswith(SUBTITLE_EXTENSIONS):
            continue

        # try to decode subname for score matching if gbk encoded
        name_lower = subname.lower()
        try:
            decoded_name = subname.encode('cp437').decode('gbk', 'ignore').lower()
        except Exception:
            decoded_name = name_lower

        # .txt files are often release instructions, so rank them below files
        # with an unambiguous subtitle extension while keeping them eligible.
        extension_priority = 0 if name_lower.endswith(".txt") else 1

        # prefer ass/ssa/srt subtitles with double languages or simplified/traditional chinese
        score = 0
        if "简体" in decoded_name or "chs" in name_lower or ".gb." in name_lower:
            score += 2
        if "繁体" in decoded_name or "cht" in name_lower or ".big5." in name_lower:
            score += 2
        if any(w in name_lower for w in ("chs.eng", "chs&eng", "cht.eng", "cht&eng", "zh-en")):
            score += 2
        if any(w in decoded_name for w in ["中英", "简英", "繁英", "双语", "简体&英文", "繁体&英文"]):
            score += 4
        logger.debug(
            "subtitle {}, score: {}, extension priority: {}".format(
                subname, score, extension_priority
            )
        )
        labels = _chinese_variant_labels(subname) if requested_variant else set()
        candidates.append((extension_priority, score, subname, labels))

    if requested_variant:
        # Never return a known opposite variant. With an explicitly labelled
        # archive or a page advertising both Chinese variants, an unlabelled
        # member is ambiguous. Retain legacy selection for entirely unlabelled
        # archives advertised as a single Chinese variant.
        labelled = any(candidate[3] for candidate in candidates)
        if labelled or mixed_chinese:
            candidates = [
                candidate for candidate in candidates
                if candidate[3] == {requested_variant}
            ]
            if not candidates:
                logger.debug("No unambiguous %s member in Zimuku archive", requested_variant)

    for _, _, subname, _ in sorted(candidates, key=lambda candidate: candidate[:2], reverse=True):
        try:
            content = archive.read(subname)
        except Exception as e:
            logger.debug("Unable to read subtitle %r from archive: %s", subname, e)
            continue

        if _is_valid_subtitle_content(content):
            logger.debug("Selected subtitle %r from archive", subname)
            return content

        logger.debug("Invalid subtitle candidate %r in archive", subname)

    sup_files = [subname for subname in namelist if subname.lower().endswith(".sup")]
    if sup_files:
        logger.debug("Zimuku archive only contains unsupported SUP/PGS files: %r", sup_files)
    return None


def _extract_name(name):
    """ filter out Chinese characters from subtitle names """
    name, suffix = os.path.splitext(name)
    c_pattern = "[\u4e00-\u9fff]"
    e_pattern = "[a-zA-Z]"
    c_indices = [m.start(0) for m in re.finditer(c_pattern, name)]
    e_indices = [m.start(0) for m in re.finditer(e_pattern, name)]

    target, discard = e_indices, c_indices

    if len(target) == 0:
        return ""

    first_target, last_target = target[0], target[-1]
    first_discard = discard[0] if discard else -1
    last_discard = discard[-1] if discard else -1
    if last_discard < first_target:
        new_name = name[first_target:]
    elif last_target < first_discard:
        new_name = name[:first_discard]
    else:
        # try to find maximum continous part
        result, start, end = [0, 1], -1, 0
        while end < len(name):
            while end not in e_indices and end < len(name):
                end += 1
            if end == len(name):
                break
            start = end
            while end not in c_indices and end < len(name):
                end += 1
            if end - start > result[1] - result[0]:
                result = [start, end]
            start = end
            end += 1
        new_name = name[result[0]: result[1]]
    new_name = new_name.strip() + suffix
    return new_name


def num_to_cn(number):
    """ convert numbers(1-99) to Chinese """
    assert number.isdigit() and 1 <= int(number) <= 99

    trans_map = {n: c for n, c in zip("123456789", "一二三四五六七八九")}

    if len(number) == 1:
        return trans_map[number]
    else:
        part1 = "十" if number[0] == "1" else trans_map[number[0]] + "十"
        part2 = trans_map[number[1]] if number[1] != "0" else ""
        return part1 + part2


def _normalize_title(title):
    """Lowercase and drop punctuation/spaces (half- and full-width); keeps CJK and kana."""
    return re.sub(r"[\W_]+", "", (title or "").lower())


def _title_in_entry(entry_title, titles):
    """True if one of the video's titles appears in a Zimuku search result title.

    Result titles look like "示例番剧 第三季 サンプル番組 3 (2024)":
    Chinese name, season, Japanese or English name, year.
    """
    entry = _normalize_title(entry_title)
    if not entry:
        return False
    for title in titles:
        normalized = _normalize_title(title)
        if len(normalized) >= 2 and normalized in entry:
            return True
    return False


_CN_DIGITS = {c: n for n, c in enumerate("零一二三四五六七八九")}
_ROMAN_SEASONS = {"Ⅱ": 2, "Ⅲ": 3, "Ⅳ": 4, "Ⅴ": 5, "Ⅵ": 6, "Ⅶ": 7, "Ⅷ": 8, "Ⅸ": 9, "Ⅹ": 10,
                  "II": 2, "III": 3, "IV": 4, "VI": 6, "VII": 7, "VIII": 8, "IX": 9}


def _cn_to_int(text):
    """Convert "3", "三", "十二" or "二十" (1-99) to an int; None if it isn't one."""
    if text.isdigit():
        return int(text)
    if not text or any(c not in _CN_DIGITS and c != "十" for c in text):
        return None
    if "十" not in text:
        return _CN_DIGITS[text] if len(text) == 1 else None
    tens, _, ones = text.partition("十")
    return (_CN_DIGITS.get(tens, 1) if tens else 1) * 10 + (_CN_DIGITS.get(ones, 0) if ones else 0)


def _season_from_title(title):
    """Season number of a Zimuku search result title; titles without one are season 1.

    Seen on the site: "第三季", "第二期"/"2期", "Season 4", "S4", and roman numerals
    ("示例番剧 Ⅲ サンプル番組 III").
    """
    match = re.search(r"第\s*([0-9零一二三四五六七八九十]+)\s*[季期]", title)
    if match and _cn_to_int(match.group(1)):
        return _cn_to_int(match.group(1))
    match = re.search(r"(?<![0-9A-Za-z])(\d{1,2})\s*期", title)
    if match:
        return int(match.group(1))
    match = re.search(r"(?i)\b(?:season\s*|s)(\d{1,2})\b", title)
    if match:
        return int(match.group(1))
    match = re.search(r"(?<![A-Za-z])(Ⅱ|Ⅲ|Ⅳ|Ⅴ|Ⅵ|Ⅶ|Ⅷ|Ⅸ|Ⅹ|VIII|VII|III|II|IV|VI|IX)(?![A-Za-z])", title)
    if match:
        return _ROMAN_SEASONS[match.group(1)]
    return 1


def _episodes_in_name(name):
    """Episode numbers a subtitle or archive member name covers; empty if unknown.

    Handles "S03E11", "第11集", ranges like "[01-12]" or "01-11TV全集", and single
    numbers in fansub style "[11]" or " - 11 ".
    """
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    match = re.search(r"(?i)S\d{1,2}E(\d{1,3})(?:-?E(\d{1,3}))?", base)
    if match:
        first = int(match.group(1))
        return set(range(first, int(match.group(2) or first) + 1))
    match = re.search(r"第\s*(\d{1,3})\s*[集话話]", base)
    if match:
        return {int(match.group(1))}
    match = re.search(r"(?<![0-9A-Za-z.])(\d{1,3})\s*[-~～]\s*(\d{1,3})(?![0-9])", base)
    if match and int(match.group(1)) < int(match.group(2)):
        return set(range(int(match.group(1)), int(match.group(2)) + 1))
    match = re.search(r"(?:\[|【|\s-\s)(\d{1,3})(?:v\d)?(?:\]|】|\s|\.)", base)
    if match:
        return {int(match.group(1))}
    return set()
