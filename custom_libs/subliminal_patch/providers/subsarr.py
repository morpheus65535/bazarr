# -*- coding: utf-8 -*-
import logging
import re
import time
import unicodedata
from collections import Counter
from difflib import SequenceMatcher

from babelfish import language_converters
from requests import Session
from subzero.language import Language
from subliminal import Episode, Movie
from subliminal.cache import region
from subliminal.exceptions import ConfigurationError, ProviderError
from subliminal.subtitle import fix_line_ending
from subliminal_patch.subtitle import Subtitle
from subliminal_patch.providers import Provider, utils
from .mixins import ProviderRetryMixin

logger = logging.getLogger(__name__)

language_converters.register('subsarr = subliminal_patch.converters.subsarr:SubsarrConverter')


LANGUAGES_EXPIRATION_TIME = 24 * 60 * 60
SEARCH_EXPIRATION_TIME = 10 * 60
SEARCH_CACHE_SIZE = 20
PAGE_SIZE = 200
MAX_PAGES = 25

# Archives that Subsarr could not unpack are stored as they are ("zip")
SUBTITLE_FORMATS = ('srt', 'ass', 'ssa', 'sub', 'vtt', 'smi')

_UNITS = ('first', 'second', 'third', 'fourth', 'fifth', 'sixth', 'seventh', 'eighth', 'ninth', 'tenth', 'eleventh',
          'twelfth', 'thirteenth', 'fourteenth', 'fifteenth', 'sixteenth', 'seventeenth', 'eighteenth', 'nineteenth')
_ORDINALS = {name: number for number, name in enumerate(_UNITS, 1)}
for _tens, _ordinal, _cardinal in ((20, 'twentieth', 'twenty'), (30, 'thirtieth', 'thirty'), (40, 'fortieth', 'forty')):
    _ORDINALS[_ordinal] = _tens
    _ORDINALS.update({f'{_cardinal}{sep}{name}': _tens + n for n, name in enumerate(_UNITS[:9], 1) for sep in ' -'})

_SEASON_NUMBER = re.compile(r'\bseason\s+(\d{1,2})\b', re.I)
_SEASON_ORDINAL = re.compile(r'\b((?:[a-z]+[ -])?[a-z]+|\d{1,2}(?:st|nd|rd|th))\s+season\b', re.I)
# A season that a name gives before a separate episode number: "S2 - 05", "Season 2 Episode 5"
_NAME_SEASON = re.compile(r'(?<![a-z0-9])s(?:eason[ ._-]{0,2})?(\d{1,2})(?![a-z0-9])', re.I)
# Normalized names that may start counting again, without telling the season: "Foo The Final Season", "Foo II"
_UNKNOWN_SEASON = re.compile(r'\bseason\b|(?<=\S )(?:i{2,3}|iv|vi{0,3}|ix|[2-9])$')
_LATER_PART = re.compile(r'\b(?:part|cour) (?:i{2,3}|iv|vi{0,3}|ix|[2-9])\b|\b(?:2nd|second) (?:part|cour)\b')
_YEAR = re.compile(r'\((?:19|20)\d{2}\)')
_SEASON_EPISODE = re.compile(r'(?<![a-z0-9])s(\d{1,2})[ ._-]*e(?:p)?[ ._-]*(\d{1,4})([a-d](?![a-z]))?(?!\d)', re.I)
_CROSS = re.compile(r'(?<![a-z0-9])(\d{1,2})x(\d{2,3})([a-d](?![a-z]))?(?!\d)', re.I)
_EPISODE = re.compile(r'(?<![a-z0-9])e(?:p(?:isode)?)?[ ._+-]*(\d{1,4})([a-d](?![a-z]))?(?!\d|st|nd|rd|th|e(?![a-z]))', re.I)
# What follows the number if a file holds several episodes ("E02", "-02", "& 02"), or a recap in between ("07.5")
_MORE_EPISODES = re.compile(r'[\s._]*[-~&+,]?[\s._]*e(?:p)?\d+(?!\d|e(?![a-z]))|'
                            r'(?:[-~]\d{2}|(?<=\d{3})[-~]\d{3})(?:v\d)?(?![\da-z])|\s*[&+]\s*\d{1,3}(?![\da-z])|'
                            r'\.5(?=[\s._]*(?:[-\[(]|v\d|\d{3,4}[pi]|$))', re.I)
_BRACKETS = re.compile(r'\[[^\]]*\]')
_PARENTHESES = re.compile(r'\([^)]*\)')
_RELEASE_TAG = re.compile(r'(?<![a-z0-9])(?:\d{3,4}[pi]|\d{3,4}x\d{3,4}|\d+bit|[xh][ .]?26[45]|hevc|avc|xvid|divx|hdtv|pdtv|dsr|'
                          r'web(?:[ .-]?(?:dl|rip))?|b[dr]rip|blu-?ray|dvd(?:rip)?|remux|proper|repack|rerip|internal|'
                          r'aac|ac3|dts|ddp?|flac|track\d+|v\d)(?![a-z])', re.I)
# Numbers that are not episodes: "S01", "season.1", "Vol 2", "2nd", "4K", "60fps", "5.1", "mp4"
_OTHER_NUMBER = re.compile(r'(?<![a-z0-9])(?:s(?:eason)?|vol(?:ume)?|part|movie|ova|disc|disk|cd)[ ._-]{0,2}\d+|'
                           r'(?<![a-z0-9])(?:\d{1,2}(?:st|nd|rd|th)|[48]k|3d|\d{2,3}fps|2[3-9]\.\d{2,3}(?:fps)?)(?![a-z0-9])|'
                           r'(?<!\d)[1-9]\.[01](?!\d)|(?<![\d.])\d\.\d(?![\d.])|mp[34]', re.I)
_NOT_AN_EPISODE = re.compile(r'(?<![a-z])(?:preview|trailer|teaser|creditless|ncop|nced)(?![a-z])', re.I)
# Tracks that translate only a few lines. Subsarr does not mark them, and they are useless as a full subtitle.
_PARTIAL = re.compile(r'[\[(]forced[\])]|(?<![a-z])forced[ ._-]*\.[a-z]{3}$|'
                      r'(?<![a-z])signs?[ ._&+-]*(?:and[ ._-]*)?songs?(?![a-z])', re.I)
_DISC = re.compile(r'(?<![a-z0-9])(?:cd|disc|disk)[ ._-]?\d(?!\d)', re.I)
_PLACEHOLDER_TITLE = re.compile(r'(?:(?:episode|part|chapter) ?)?\d*|tb[ad]')
_ORDINAL_NAMES = {number: name for name, number in _ORDINALS.items() if ' ' not in name}


def _normalize(text):
    """Lowercase words only, so names from different sources can be compared."""
    text = (text or '').lower().replace('&', ' and ')
    text = re.sub(r"['\u2019`]", '', text)
    return ' '.join(re.findall(r'[^\W_]+', text))


def _language_key(name):
    """'Farsi/Persian', 'farsi_persian' and 'Farsi Persian' are the same language."""
    key = re.sub(r'[\W_]+', '', (name or '').lower())
    # Subscene misspelled these, but not in every archive
    return key.replace('brazillian', 'brazilian').replace('ukranian', 'ukrainian')


def _slug(title):
    title = unicodedata.normalize('NFKD', _YEAR.sub('', title or ''))
    return _normalize(''.join(c for c in title if not unicodedata.combining(c))).replace(' ', '-')


def _same_title(first, second):
    slug = _slug(first)
    return bool(slug) and slug == _slug(second)


def _title_season(title):
    """Season number in a Subscene title ('Kim Possible - Second Season', 'Foo Season 2'), or None."""
    match = _SEASON_NUMBER.search(title or '')
    return int(match.group(1)) if match else _ordinal_season(title)


def _ordinal_season(title):
    """Season number if it is given as an ordinal ('Second Season', '2nd Season'), or None."""
    for ordinal in _SEASON_ORDINAL.findall(title or ''):
        ordinal = ordinal.lower()
        if ordinal[0].isdigit():
            return int(ordinal[:-2])
        # Either "twenty-first", or "second" with the word before it
        found = _ORDINALS.get(ordinal) or _ORDINALS.get(re.split(r'[ -]', ordinal)[-1])
        if found:
            return found
    return None


class _ParsedName:
    """What the name of a subtitle file says about the episode it belongs to."""

    def __init__(self, item, series=None, title=None):
        self.item = item
        filename = item.get('filename') or ''
        self.pack = item.get('subscene_id') or item.get('id')
        self.title_season = _title_season(item.get('title'))
        self.season = None
        self.episode = None
        self.part = ''
        self.name = ''
        # "Trailer Park Boys" is not a trailer
        known = _normalize(f'{series or ""} {title or ""}').split()
        self.usable = all(word.lower() in known for word in _NOT_AN_EPISODE.findall(filename))
        page = _PARENTHESES.sub(' ', item.get('title') or '')
        self.unknown_season = self._may_start_again(page, series, self.title_season)

        filename = re.sub(r'\.[a-z0-9]{2,4}$', '', filename, flags=re.I)
        text = _BRACKETS.sub(' ', filename)

        numbering = next((n for n in (_SEASON_EPISODE, _CROSS) if n.search(text)), None)
        if not numbering and _SEASON_EPISODE.search(filename):
            text, numbering = filename, _SEASON_EPISODE
        if numbering:
            match = numbering.search(text)
            self.season, self.episode = int(match.group(1)), int(match.group(2))
            self.part = (match.group(3) or '').lower()
        else:
            match = _EPISODE.search(text) or self._plain_number(text, series)
            if match:
                self.episode, self.part = int(match.group(1)), (match.group(2) or '').lower()
                before = re.sub(r'[._]', ' ', text[:match.start()])
                season = _NAME_SEASON.search(text)
                self.season = int(season.group(1)) if season else _ordinal_season(before)
                if self._may_start_again(before, series, self.season or self.title_season):
                    self.season, self.unknown_season = None, True

        if match:
            rest = text[match.end():]
            others = {(int(m.group(1)), int(m.group(2))) for m in numbering.finditer(rest)} if numbering else set()
            if _MORE_EPISODES.match(text, match.end()) or others - {(self.season, self.episode)}:
                # Several episodes in one file never fit a single one
                self.usable = False
            tag = _RELEASE_TAG.search(rest)
            self.name = rest[:tag.start()] if tag else rest

    @staticmethod
    def _may_start_again(text, series, season):
        """Whether the text names a part or a season that may count from 1 again, without telling which season it is."""
        text = _normalize(text)
        found = _LATER_PART.search(text) or (season is None and _UNKNOWN_SEASON.search(text))
        # "Season of the Witch" has the word in its own name
        return bool(found) and f' {found.group()} ' not in f' {_normalize(series)} '

    @staticmethod
    def _plain_number(text, series):
        """The episode number in names such as 'LoGH001', '01en' or '03 - Walk of Doom', and the half ('12B')."""
        text = _PARENTHESES.sub(lambda m: ' ' * len(m.group()), text)
        leading = re.match(r'\s*(\d{1,3})()(?=\s*(?:[-_.]|$|[a-z]{2}$))', text, re.I)
        # The first number of "24 - 05" and "2.Broke.Girls.05" belongs to the series
        if leading and not (_normalize(series) and _normalize(text).startswith(f'{_normalize(series)} ')):
            return leading
        for other in (_RELEASE_TAG, _OTHER_NUMBER):
            text = other.sub(lambda m: ' ' * len(m.group()), text)
        in_series = set(re.findall(r'\d+', series or ''))
        numbers = [m for m in re.finditer(r'(?<!\d)(\d{1,3})(?!\d)([a-d](?![a-z0-9]))?', text, re.I)
                   if m.group(1) not in in_series]
        return numbers[0] if len(numbers) == 1 else None

    @property
    def label(self):
        return self.episode, self.part

    def has_number_of(self, video):
        if self.episode is None:
            return False
        if self.season is not None:
            return (self.season, self.episode) == (video.season, video.episode)
        if self.unknown_season:
            return False
        if self.title_season is not None:
            return (self.title_season, self.episode) == (video.season, video.episode)
        if not video.season:
            # A bare number is too ambiguous for a special (it could be an OVA, a disc, anything):
            # specials only match through an explicit season marker (S00E01) or the title's own season.
            return False
        absolute = getattr(video, 'absolute_episode', None)
        if absolute:
            return self.episode == absolute
        return video.season == 1 and self.episode == video.episode

    def matched_numbers(self, video):
        """Season and episode to compare with the video, in the numbering of the video.

        A name such as 'LoGH027' (absolute number) or '01en' (season only in the title) identifies the episode without
        spelling out its season and episode. Any other file keeps the numbers from its own name.
        """
        if self.has_number_of(video):
            return video.season, video.episode
        return self.season, self.episode

    def in_season_of(self, video):
        season = self.title_season if self.season is None else self.season
        return not video.season or season in (None, video.season)

    def has_exact_title(self, wanted):
        return _normalize(self.name) == wanted

    def has_title(self, wanted):
        # has_title() marks a pack "confirmed", which sets the reference episode set and can reject
        # correctly numbered files from other packs. A loose ratio risks confirming the wrong episode
        # ("Walk of Doom" vs. "Talk of Doom"), so only near-identical titles count beyond exact/prefix.
        names = {_normalize(self.name), _normalize(_PARENTHESES.sub(' ', self.name))} - {''}
        return any(name == wanted or name.startswith(wanted + ' ') or
                   SequenceMatcher(None, name, wanted).ratio() >= 0.92 for name in names)


def _select_episode(items, video):
    """Return the parsed names that belong to the episode, each still carrying what its own file name said
    about its season and episode (so a caller never has to assume every result is the episode asked for).

    Subscene has no episode numbers: a page covers a season (or a whole show) and only the file names tell the episodes
    apart. Uploads also count differently, for example when one splits double episodes. File names that carry the title
    of the episode are therefore used to find out which uploads number their files like the video.
    """
    wanted = _normalize(video.title)
    if _PLACEHOLDER_TITLE.fullmatch(wanted):
        wanted = None

    parsed = [p for p in (_ParsedName(item, video.series, video.title) for item in items) if p.usable]
    numbered = [p for p in parsed if p.has_number_of(video)]
    exact = [p for p in parsed if wanted and p.in_season_of(video) and p.has_exact_title(wanted)]
    confirmed = [p for p in numbered if wanted and p.has_title(wanted)]

    # The title alone is enough only if it always stands for the same episode
    renumbered = []
    if len({(p.season, p.title_season, p.episode) for p in exact}) == 1:
        renumbered = [p for p in exact if p not in confirmed]
    renumbered_packs = {p.pack for p in renumbered}

    packs = {}
    for p in parsed:
        if p.episode is not None and p.in_season_of(video):
            packs.setdefault(p.pack, set()).add(p.label)
    reference = max((packs.get(p.pack, set()) for p in confirmed), key=len, default=set())

    others = []
    for p in numbered:
        if p in confirmed:
            continue
        labels = packs.get(p.pack, set())
        if p.part or any(part and episode <= p.episode for episode, part in labels):
            # Half an episode, or numbers that have shifted because of the halves before it
            continue
        if p.pack in renumbered_packs:
            continue
        if (confirmed or renumbered) and wanted and re.search(r'[^\W\d_]{3}', p.name):
            # Carries another title, while there are files with the right one
            continue
        if len(labels) > 2 and len(reference) > 2 and labels - reference:
            # Has episodes that a correctly numbered upload does not have
            continue
        others.append(p)

    selected = confirmed + renumbered + others
    if selected:
        return selected

    # A file name without any number: rely on the release names if the file was uploaded on its own
    pack_counts = Counter(p.pack for p in parsed)
    single = {pack for pack, count in pack_counts.items() if count == 1}
    for p in parsed:
        if p.episode is None and p.pack in single:
            releases = p.item.get('releases')
            found = {(int(s), int(e)) for release in (releases if isinstance(releases, list) else [])
                     for s, e, _ in _SEASON_EPISODE.findall(str(release))}
            if found == {(video.season, video.episode)}:
                selected.append(p)
    return selected


class SubsarrSubtitle(Subtitle):
    provider_name = 'subsarr'
    hash_verifiable = False
    hearing_impaired_verifiable = True

    def __init__(self, language, hearing_impaired, record_id, download_url, title,
                 releases, filename, season=None, episode=None, imdb_match=False):
        super().__init__(language)
        language = Language.rebuild(language, hi=hearing_impaired)

        self.language = language
        self.hearing_impaired = hearing_impaired
        self.record_id = record_id
        self.download_url = download_url
        self.title = title
        self.releases = releases
        self.release_info = ', '.join(releases) if releases else filename
        self.filename = filename
        self.season = season
        self.episode = episode
        self.imdb_match = imdb_match
        self.matches = set()

    @property
    def id(self):
        return self.record_id

    def _title_without_season(self):
        title = re.sub(r'\s+-\s+[^-]*(?:-[^-\s]+)?\s+season$|\s+season\s+\d+$', '', self.title, flags=re.I)
        # Subscene V2 has no dash: "Kim Possible Second Season"
        name = _ORDINAL_NAMES.get(_ordinal_season(title), '').replace('-', '[ -]')
        return re.sub(rf'\s+{name}\s+season$', '', title, flags=re.I) if name else title

    def get_matches(self, video):
        self.matches = set()

        if isinstance(video, Episode):
            if self.imdb_match:
                # Bazarr rejects episodes without "series", and the titles often differ ("Foo (Original Title)")
                self.matches.update(('series_imdb_id', 'series'))
            if self.title and _same_title(video.series, self._title_without_season()):
                self.matches.add('series')
            # Season 0 holds the specials
            if video.season is not None and self.season == video.season:
                self.matches.add('season')
            if video.episode is not None and self.episode == video.episode:
                self.matches.add('episode')
        else:
            if self.imdb_match:
                self.matches.add('imdb_id')
            if _same_title(video.title, self.title):
                self.matches.add('title')

        utils.update_matches(self.matches, video, self.release_info)

        return self.matches


class SubsarrProvider(ProviderRetryMixin, Provider):
    """Subsarr Provider — self-hosted Subscene subtitle provider."""
    provider_name = 'subsarr'

    languages = {Language(*lang) for lang in list(language_converters['subsarr'].to_subsarr.keys())}
    languages.update(set(Language.rebuild(lang, hi=True) for lang in languages))

    video_types = (Episode, Movie)
    subtitle_class = SubsarrSubtitle

    def __init__(self, base_url=None):
        if not base_url:
            raise ConfigurationError('Base URL must be specified')

        if not base_url.startswith(('http://', 'https://')):
            raise ConfigurationError('Base URL must include scheme (http:// or https://)')

        self.base_url = base_url.rstrip('/')
        self.session = None
        self._searches = {}

    def initialize(self):
        self.session = Session()
        self.session.headers['User-Agent'] = 'Subliminal/2 Bazarr/1'

    def terminate(self):
        self.session.close()

    def _url(self, path):
        return f'{self.base_url}/api/v1{path}'

    def ping(self):
        try:
            r = self.session.get(self._url('/info'), timeout=10)
            return r.status_code == 200
        except Exception:
            return False

    def _search(self, params):
        r = self.retry(
            lambda: self.session.get(self._url('/subtitles/search'), params=params, timeout=30),
            amount=3,
            retry_timeout=5,
        )
        if r.status_code != 200:
            r.raise_for_status()
        return r.json().get('items', [])

    def _search_all(self, **params):
        """Every result of a search. Kept for a while, because all episodes of a show need the same list."""
        key = tuple(sorted(params.items()))
        cached = self._searches.get(key)
        if cached and time.monotonic() - cached[0] < SEARCH_EXPIRATION_TIME:
            return cached[1]

        items = []
        for page in range(1, MAX_PAGES + 1):
            found = self._search({**params, 'per_page': PAGE_SIZE, 'page': page}) or []
            items += found
            if len(found) < PAGE_SIZE:
                break

        if len(self._searches) >= SEARCH_CACHE_SIZE:
            self._searches.clear()
        self._searches[key] = (time.monotonic(), items)
        return items

    def _stored_languages(self):
        """Language names as stored by Subsarr, keyed by their normalized form.

        Subsarr compares names exactly, and the stored form depends on the archive that was imported: "English" for
        Subscene Final and "english" for Subscene V2.
        """
        key = f'subsarr_languages_{self.base_url}'
        names = region.get(key, expiration_time=LANGUAGES_EXPIRATION_TIME)
        if not names:
            r = self.retry(lambda: self.session.get(self._url('/languages'), timeout=60), amount=3, retry_timeout=5)
            r.raise_for_status()
            names = [item['name'] for item in r.json().get('items') or []]
            if names:
                region.set(key, names)

        stored = {}
        for name in names:
            stored.setdefault(_language_key(name), []).append(name)
        return stored

    def query(self, languages, video):
        is_episode = isinstance(video, Episode)
        title = video.series if is_episode else video.title
        imdb_id = video.series_imdb_id if is_episode else video.imdb_id

        # Subsarr returns everything for an empty slug, so a title such as "???" has none to search for
        slugs = [_slug(title)] if _slug(title) else []
        if is_episode and slugs and video.season in _ORDINAL_NAMES:
            # The pages of single seasons. Subscene V2 has no IMDb ids, so this is the only way to find them.
            slugs.append(f'{slugs[0]}-{_ORDINAL_NAMES[video.season]}-season')

        subtitles = []
        lang_names = set()

        for lang in languages:
            base_lang = Language.rebuild(lang, hi=False, forced=False)
            try:
                lang_name = language_converters['subsarr'].convert(
                    base_lang.alpha3, base_lang.country, base_lang.script
                )
            except ConfigurationError:
                logger.debug('Language %s not supported by subsarr', lang)
                continue
            lang_names.add(lang_name)

        for lang_name in lang_names:
            # The year is not part of the search: Subsarr has none for the imported subtitles
            items = []
            stored_names = self._stored_languages().get(_language_key(lang_name), [])
            for stored_name in stored_names:
                if imdb_id:
                    items += self._search_all(language=stored_name, imdb_id=imdb_id)

            # Fall back to the title if there is nothing for the IMDb id. The slug is indexed, a text query is not.
            if not items:
                for stored_name in stored_names:
                    for slug in slugs:
                        items += [item for item in self._search_all(language=stored_name, slug=slug)
                                  if not (imdb_id and item.get('imdb_id'))]

            items = [item for item in items if (item.get('format') or 'srt').lower() in SUBTITLE_FORMATS and
                     not _PARTIAL.search(item.get('filename') or '')]
            if is_episode:
                # Not simply video.season/video.episode: a file whose number isn't the one of the video must not
                # claim a match it didn't earn.
                selection = [(p.item, *p.matched_numbers(video)) for p in _select_episode(items, video)]
            else:
                selection = [(item, None, None) for item in items if not _DISC.search(item.get('filename') or '')]

            for item, file_season, file_episode in selection:
                try:
                    lang_obj = Language(*language_converters['subsarr'].reverse(lang_name))
                except ConfigurationError:
                    logger.debug('Skipping unsupported language: %s', lang_name)
                    continue

                hi = bool(item.get('hi', False))
                # A regular request accepts HI too. Bazarr prefers the others, and drops HI if the profile excludes it.
                if lang_obj not in languages and not (hi and Language.rebuild(lang_obj, hi=True) in languages):
                    continue

                raw_releases = item.get('releases')
                releases = [str(name) for name in raw_releases if name] if isinstance(raw_releases, list) else []

                subtitle = SubsarrSubtitle(
                    language=lang_obj,
                    hearing_impaired=hi,
                    record_id=item['id'],
                    download_url=item['download_url'],
                    title=item.get('title') or '',
                    releases=releases,
                    filename=item.get('filename') or '',
                    season=file_season,
                    episode=file_episode,
                    imdb_match=bool(imdb_id) and item.get('imdb_id') == imdb_id,
                )
                subtitle.get_matches(video)
                subtitles.append(subtitle)

        return subtitles

    def list_subtitles(self, video, languages):
        return self.query(languages, video)

    def download_subtitle(self, subtitle):
        logger.debug('Downloading subtitle %r from %s', subtitle, subtitle.download_url)
        r = self.retry(
            lambda: self.session.get(subtitle.download_url, timeout=30, allow_redirects=True),
            amount=3,
            retry_timeout=5,
        )
        if r.status_code != 200:
            raise ProviderError(f'Download failed with status {r.status_code}')

        subtitle.content = fix_line_ending(r.content)
