# -*- coding: utf-8 -*-
import io
import logging
import os
import re
import threading
import zipfile

import rarfile
from babelfish import language_converters
from guessit import guessit
from requests import Session
from requests.exceptions import JSONDecodeError
from time import monotonic, sleep
from math import ceil

from subliminal import Movie, Episode
from subliminal.exceptions import ConfigurationError, ProviderError
from subliminal_patch.subtitle import Subtitle, guess_matches
from subliminal.subtitle import fix_line_ending
from subliminal_patch.providers import Provider
from subzero.language import Language

logger = logging.getLogger(__name__)

language_converters.register('assrt = subliminal_patch.converters.assrt:AssrtConverter')

server_url = 'https://api.assrt.net/v1'
supported_languages = list(language_converters['assrt'].to_assrt.keys())

meaningless_videoname = ['不知道']


def get_request_delay(max_request_per_minute):
    return ceil(60 / max_request_per_minute)


# The Assrt quota is per account, but Bazarr runs wanted searches for series and
# movies in parallel threads, each with its own provider instance. Pace every
# request through one process-wide clock so the instances together stay under it.
_request_lock = threading.Lock()
_last_request = [0.0]


def throttle(max_request_per_minute):
    with _request_lock:
        wait = _last_request[0] + get_request_delay(max_request_per_minute) - monotonic()
        if wait > 0:
            sleep(wait)
        _last_request[0] = monotonic()


def language_contains(subset, superset):
    if subset.alpha3 != superset.alpha3:
        return False
    # Bazarr's "Chinese Simplified" is plain zho, while Assrt's cht is zho-TW.
    # A regional variant other than CN must not satisfy plain zho.
    if superset.country is None and subset.country is not None and str(subset.country) != 'CN':
        return False
    if superset.country is not None and subset.country != superset.country:
        return False
    if superset.script is not None and subset.script != superset.script:
        return False
    return True


def search_language_in_list(lang, langlist):
    for language in langlist:
        if language_contains(lang, language):
            return language
    return None


def get_search_language_keys(sub):
    """Return Assrt language identifiers from legacy and current result shapes."""
    keys = []

    legacy_languages = sub.get('lang')
    if isinstance(legacy_languages, dict):
        langlist = legacy_languages.get('langlist')
        if isinstance(langlist, dict):
            keys.extend(key for key, present in langlist.items() if present)

    current_languages = sub.get('m_langn')
    if isinstance(current_languages, str):
        keys.append(current_languages)
    elif isinstance(current_languages, (list, tuple, set)):
        keys.extend(current_languages)

    return list(dict.fromkeys(key for key in keys if isinstance(key, str)))


def get_search_video_name(sub):
    """Select the best available title field from an Assrt search result."""
    video_name = sub.get('videoname')
    if isinstance(video_name, str) and video_name and video_name not in meaningless_videoname:
        return video_name

    native_name = sub.get('native_name')
    if isinstance(native_name, str) and native_name:
        return native_name
    if isinstance(native_name, list):
        for name in native_name:
            if isinstance(name, str) and name:
                return name

    sub_name = sub.get('sub_name')
    if isinstance(sub_name, str) and sub_name:
        return sub_name
    return None


def check_status_code(resp):
    try:
        response = resp.json()
        if 'status' in response and 'errmsg' in response:
            raise ProviderError(f'{response["errmsg"]} ({response["status"]})')
    except JSONDecodeError:
        pass


class AssrtSubtitle(Subtitle):
    """Assrt Sbutitle."""
    provider_name = 'assrt'
    guessit_options = {
        'allowed_languages': [lang[0] for lang in supported_languages],
        # 'allowed_countries': [ l[1] for l in supported_languages if len(l) > 1 ],
        'enforce_list': True
    }

    def __init__(self, language, subtitle_id, video_name, session, token, max_request_per_minute):
        super(AssrtSubtitle, self).__init__(language)
        self.session = session
        self.token = token
        self.max_request_per_minute = max_request_per_minute
        self.subtitle_id = subtitle_id
        self.video_name = video_name
        self.release_info = video_name
        self.url = None
        self.matches = set()
        self._detail = None
        self._target_season = None
        self._target_episode = None

    def _get_detail(self):
        if self._detail:
            return self._detail
        params = {'token': self.token, 'id': self.id}
        logger.info('Get subtitle detail: GET /sub/detail %r', params)
        throttle(self.max_request_per_minute)
        r = self.session.get(server_url + '/sub/detail', params=params, timeout=15)
        check_status_code(r)
        r.raise_for_status()

        result = r.json()
        if not len(result['sub']['subs']):
            logger.error('Can\'t get subtitle details')
            return False
        sub = result['sub']['subs'][0]
        if not len(sub['filelist']):
            # Single-file subtitle: URL is directly in the sub entry
            if 'url' in sub and sub['url']:
                self._detail = sub
                return sub
            logger.error('Can\'t get filelist from subtitle details')
            return False
        files = sub['filelist']
        self._archive_url = sub.get('url')

        # zero pass: for season packs, narrow down to files matching the
        # target episode before language selection, so the language passes
        # don't accidentally pick a file from the wrong episode.
        if self._target_episode is not None:
            episode_files = [
                f for f in files
                if guessit(f['f']).get('episode') == self._target_episode
            ]
            if episode_files:
                files = episode_files

        # first pass: language keywords (chs/cht/简体/繁体...). They are unambiguous,
        # whereas guessit maps both chs and cht to plain zho. Prefer single-language
        # files over bilingual ones such as "chs&eng" or "CHS-ENG".
        codes = language_converters['assrt'].codes
        keyword_matches = [
            f for f in files
            if any(language_contains(Language.fromassrt(code), self.language)
                   for code in codes if code in f['f'].lower())
        ]
        if keyword_matches:
            keyword_matches.sort(key=lambda f: bool(re.search(r'eng|英|双语|雙語|&', f['f'], re.I)))
            self._detail = keyword_matches[0]
            return self._detail

        # second pass: guessit
        for f in files:
            guess = guessit(f['f'], self.guessit_options)
            langs = set()
            if 'language' in guess:
                langs.update(guess['language'])
            if 'subtitle_language' in guess:
                langs.update(guess['subtitle_language'])
            if self.language in langs:
                self._detail = f
                return f

        # fallback: pick up first file if nothing matches
        self._detail = files[0]
        return files[0]

    @property
    def id(self):
        return self.subtitle_id

    @property
    def download_link(self):
        detail = self._get_detail()
        if not detail:
            return None
        return detail['url']

    def get_matches(self, video):
        if isinstance(video, Episode):
            self._target_season = video.season
            self._target_episode = video.episode
        self.matches = guess_matches(video, guessit(self.video_name))
        # If matching fails for series, retry after stripping leading CJK characters.
        # Assrt often returns video names with Chinese titles prefixed to the English
        # release name (e.g. "瑞克和莫蒂.Rick.and.Morty.S07E10..."), which causes
        # guessit to produce a combined title that won't match the series name from
        # Sonarr/Radarr.
        if (isinstance(video, Episode) and self.video_name
                and not {"series", "season", "episode"}.issubset(self.matches)):
            cleaned = re.sub(r'^[\u4e00-\u9fff]+[.\s]+', '', self.video_name)
            if cleaned != self.video_name:
                fallback_matches = guess_matches(video, guessit(cleaned))
                self.matches |= fallback_matches
        # Season pack handling: assrt often returns season packs (e.g.
        # "Rick.and.Morty.S06.1080p.BluRay.x264-STORiES") when searching for a
        # specific episode.  guessit won't extract an episode number from such a
        # name, so the subtitle gets skipped by Bazarr's "doesn't match our
        # series/episode" filter even though _get_detail will pick the correct
        # episode file from the pack's filelist at download time.
        if (isinstance(video, Episode) and "series" in self.matches
                and "season" in self.matches and "episode" not in self.matches):
            guess = guessit(self.video_name) if self.video_name else {}
            if "episode" not in guess:
                self.matches.add("episode")
        return self.matches


class AssrtProvider(Provider):
    """Assrt Provider."""
    languages = {Language(*lang) for lang in supported_languages}
    video_types = (Episode, Movie)

    def __init__(self, token=None):
        if not token:
            raise ConfigurationError('Token must be specified')
        self.token = token
        self.session = Session()
        self.max_request_per_minute = None

    def initialize(self):
        self.session.headers = {'User-Agent': os.environ.get("SZ_USER_AGENT", "Sub-Zero/2")}
        res = self.session.get(server_url + '/user/quota', params={'token': self.token}, timeout=15)
        check_status_code(res)
        res.raise_for_status()
        result = res.json()
        if 'user' in result and 'quota' in result['user']:
            self.max_request_per_minute = result['user']['quota']

        if not isinstance(self.max_request_per_minute, int):
            raise ProviderError(f'Cannot get user request quota per minute from provider: {result}')

        if self.max_request_per_minute <= 0:
            raise ProviderError(f'User request quota is not a positive integer: {self.max_request_per_minute}')

    def terminate(self):
        self.session.close()

    def query(self, languages, video):
        # Assrt indexes many titles under alternative (e.g. romaji or Chinese) names,
        # so try the main title first and then each alternative title until one
        # returns results. The suffix (year or episode tag) is appended to every title.
        suffix_keywords = []
        if isinstance(video, Movie):
            titles = [video.title] + list(video.alternative_titles or [])
            if video.year:
                suffix_keywords.append(str(video.year))
        elif isinstance(video, Episode):
            titles = [video.series] + list(video.alternative_series or [])
            if video.season and video.episode:
                suffix_keywords.append('S%02dE%02d' % (video.season, video.episode))
            elif video.episode:
                suffix_keywords.append('E%02d' % video.episode)
        else:
            titles = []

        # dict.fromkeys drops empty and duplicate titles while keeping order
        candidate_titles = list(dict.fromkeys(t for t in titles if t)) or ['']

        result = None
        for title in candidate_titles:
            query = ' '.join([title] + suffix_keywords) if title else ' '.join(suffix_keywords)
            params = {'token': self.token, 'q': query, 'is_file': 1}
            logger.debug('Searching subtitles: GET /sub/search %r', params)
            throttle(self.max_request_per_minute)
            res = self.session.get(server_url + '/sub/search', params=params, timeout=15)
            check_status_code(res)
            res.raise_for_status()
            result = res.json()
            if result['sub']['subs']:
                break

        # parse the subtitles
        pattern = re.compile(r'lang(?P<code>\w+)')
        subtitles = []
        for sub in result['sub']['subs']:
            subtitle_id = sub.get('id')
            if subtitle_id is None or subtitle_id == '':
                subtitle_id = sub.get('fileid')
            if subtitle_id is None or subtitle_id == '':
                continue

            video_name = get_search_video_name(sub)
            for key in get_search_language_keys(sub):
                match = pattern.fullmatch(key)
                if not match:
                    continue
                try:
                    language = Language.fromassrt(match.group('code'))
                except ConfigurationError:
                    continue

                output_language = search_language_in_list(language, languages)
                if output_language:
                    subtitles.append(AssrtSubtitle(language=output_language,
                                                   subtitle_id=subtitle_id,
                                                   video_name=video_name,
                                                   session=self.session,
                                                   token=self.token,
                                                   max_request_per_minute=self.max_request_per_minute))

        return subtitles

    def list_subtitles(self, video, languages):
        return self.query(languages, video)

    def download_subtitle(self, subtitle):
        if not subtitle.download_link:
            logger.warning('No download link available for subtitle %s, skipping', subtitle.subtitle_id)
            subtitle.content = None
            return
        throttle(self.max_request_per_minute)
        r = self.session.get(subtitle.download_link, timeout=15)
        check_status_code(r)
        if not r.ok and getattr(subtitle, '_archive_url', None):
            # Assrt's per-file extraction (/onthefly/...) redirects to /download/error/
            # with HTTP 493 for some archives, while the whole archive downloads fine.
            logger.info('Assrt per-file download failed (%s), extracting from the archive', r.status_code)
            subtitle.content = fix_line_ending(self._extract_from_archive(subtitle))
            return
        r.raise_for_status()

        subtitle.content = fix_line_ending(r.content)

    def _extract_from_archive(self, subtitle):
        throttle(self.max_request_per_minute)
        r = self.session.get(subtitle._archive_url, timeout=30)
        r.raise_for_status()
        stream = io.BytesIO(r.content)
        if zipfile.is_zipfile(stream):
            archive = zipfile.ZipFile(stream)
        elif rarfile.is_rarfile(stream):
            archive = rarfile.RarFile(stream)
        else:
            raise ProviderError('Assrt archive is neither zip nor rar')

        wanted = subtitle._detail['f']
        for name in archive.namelist():
            base = name.replace('\\', '/').rsplit('/', 1)[-1]
            try:
                # zip entries without the UTF-8 flag come back as cp437; on Assrt they are usually GBK
                alt = base.encode('cp437').decode('gbk')
            except (UnicodeEncodeError, UnicodeDecodeError):
                alt = base
            if wanted in (base, alt):
                return archive.read(name)
        raise ProviderError(f'{wanted} not found in Assrt archive')
