# coding=utf-8
import pytest

from subliminal.exceptions import ProviderError
from subliminal_patch.core import Episode, Movie, SZProviderPool
from subliminal_patch.providers import subsarr
from subliminal_patch.providers.subsarr import SubsarrProvider, _language_key, _ParsedName, _title_season
from subliminal_patch.score import compute_score
from subzero.language import Language

URL = 'http://subsarr:8090'
ENGLISH = {Language('eng')}


@pytest.fixture(autouse=True)
def _cache_region():
    if not subsarr.region.is_configured:
        subsarr.region.configure('dogpile.cache.memory')
    subsarr.region.delete(f'subsarr_languages_{URL}')


class Server:
    """Subsarr's API, with the exact comparisons that it makes."""

    def __init__(self, requests_mock, items, languages=('English', 'Arabic', 'Farsi/Persian', 'Brazillian Portuguese')):
        self.items = items
        self.searches = []
        self.languages = requests_mock.get(
            f'{URL}/api/v1/languages', json={'items': [{'name': name, 'count': 1} for name in languages]})
        requests_mock.get(f'{URL}/api/v1/subtitles/search', json=self.search)

    def search(self, request, _context):
        query = {name: values[0] for name, values in request.qs.items()}
        # requests_mock lowercases the query string, so read the language from the original URL
        query['language'] = _original_query(request)['language']
        self.searches.append(query)
        found = [item for item in self.items
                 if all(item[name] == query[name] for name in ('language', 'imdb_id', 'slug') if name in query)]
        page, size = int(query['page']), int(query['per_page'])
        return {'items': found[(page - 1) * size:page * size], 'total_items': len(found)}


def _original_query(request):
    from urllib.parse import parse_qsl, urlsplit
    return dict(parse_qsl(urlsplit(request._request.url).query))


def _item(filename, title='Kim Possible - First Season', pack='1', language='English', hi=False, releases=(),
          imdb_id='tt0278866', slug='kim-possible'):
    return {'id': f'{pack}/{filename}', 'subscene_id': pack, 'title': title, 'slug': slug, 'imdb_id': imdb_id,
            'language': language, 'hi': hi, 'releases': list(releases), 'filename': filename,
            'format': filename.rsplit('.', 1)[-1], 'download_url': f'{URL}/api/v1/subtitles/{pack}/download'}


def _episode(season, episode, title, series='Kim Possible', imdb_id='tt0278866', absolute=None, year=2002):
    video = Episode(f'{series}.S{season:02}E{episode:02}.mkv', series, season, episode, title=title, year=year,
                    series_imdb_id=imdb_id)
    video.absolute_episode = absolute
    return video


def _find(video, languages=None):
    provider = SubsarrProvider(URL)
    provider.initialize()
    return provider.list_subtitles(video, languages or ENGLISH)


def _names(video, languages=None):
    return [subtitle.filename for subtitle in _find(video, languages)]


@pytest.mark.parametrize('stored', ['English', 'english'])
def test_language_is_sent_the_way_it_is_stored(requests_mock, stored):
    server = Server(requests_mock, [_item('Kim S1 E1.srt', language=stored)], languages=[stored])
    assert _names(_episode(1, 1, 'Crush')) == ['Kim S1 E1.srt']
    assert {search['language'] for search in server.searches} == {stored}


@pytest.mark.parametrize('name, language', [('Farsi/Persian', Language('fas')),
                                            ('farsi_persian', Language('fas')),
                                            ('Brazillian Portuguese', Language('por', 'BR')),
                                            ('brazillian-portuguese', Language('por', 'BR')),
                                            ('Ukrainian', Language('ukr')),
                                            ('ukranian', Language('ukr')),
                                            ('Cambodian/Khmer', Language('khm')),
                                            ('Chinese BG code', Language('zho'))])
def test_language_names_with_other_spellings(requests_mock, name, language):
    Server(requests_mock, [_item('Kim S1 E1.srt', language=name)], languages=[name])
    found = _find(_episode(1, 1, 'Crush'), {language})
    assert [subtitle.language for subtitle in found] == [language]


def test_languages_are_requested_once(requests_mock):
    server = Server(requests_mock, [_item('Kim S1 E1.srt')])
    for _ in range(3):
        _find(_episode(1, 1, 'Crush'))
    assert server.languages.call_count == 1


def test_language_that_subsarr_does_not_have(requests_mock):
    server = Server(requests_mock, [_item('Kim S1 E1.srt')])
    assert _find(_episode(1, 1, 'Crush'), {Language('fra')}) == []
    assert server.searches == []


def test_imdb_match_reaches_the_default_minimum_score(requests_mock):
    Server(requests_mock, [_item('Kim S1 E1.srt')])
    video = _episode(1, 1, 'Crush')
    subtitle, = _find(video)
    assert {'series_imdb_id', 'season', 'episode'} <= subtitle.matches
    assert compute_score(set(subtitle.matches), subtitle, video)[0] >= 310


def test_imdb_match_is_enough_for_another_title(requests_mock):
    """Bazarr skips episodes without a "series" match, even if the IMDb id is right."""
    Server(requests_mock, [_item('LoGH001.srt', title='Legend of the Galactic Heroes (Ginga Eiyuu Densetsu)',
                                 imdb_id='tt0096633', slug='legend-of-the-galactic-heroes-ginga-eiyuu-densetsu')])
    video = _episode(1, 1, 'In the Eternal Night', series='Legend of the Galactic Heroes', imdb_id='tt0096633',
                     absolute=1, year=1988)
    subtitle, = _find(video)
    # LoGH001 names no season, but its absolute number identifies the season as well as the episode.
    assert {'series', 'season', 'episode'} <= subtitle.matches


def test_specials_match_the_season(requests_mock):
    Server(requests_mock, [_item('Kim Possible - S00E04 - Crush.srt')])
    subtitle, = _find(_episode(0, 4, 'Crush'))
    assert {'season', 'episode'} <= subtitle.matches


def test_movie_is_found_without_a_year(requests_mock):
    server = Server(requests_mock, [_item('Dune.2021.srt', title='Dune', imdb_id='tt1160419', slug='dune'),
                                    _item('Dune.2021.CD1.srt', title='Dune', imdb_id='tt1160419', slug='dune')])
    video = Movie('Dune.2021.mkv', 'Dune', year=2021, imdb_id='tt1160419')
    subtitle, = _find(video)
    assert subtitle.filename == 'Dune.2021.srt'
    assert 'imdb_id' in subtitle.matches
    assert all('year' not in search for search in server.searches)


def test_all_pages_are_read_once_for_a_show(requests_mock):
    items = [_item(f'Kim Possible - S01E{n:03}.srt', pack=str(n)) for n in range(1, 451)]
    server = Server(requests_mock, items)
    provider = SubsarrProvider(URL)
    provider.initialize()
    for number in (1, 250, 450):
        found = provider.list_subtitles(_episode(1, number, None), ENGLISH)
        assert [subtitle.filename for subtitle in found] == [f'Kim Possible - S01E{number:03}.srt']
    assert [search['page'] for search in server.searches] == ['1', '2', '3']


@pytest.mark.parametrize('languages,expected', [
    (ENGLISH, ['Kim S1 E1.HI.srt', 'Kim S1 E1.srt']),
    ({Language('eng', hi=True)}, ['Kim S1 E1.HI.srt']),
    ({Language('eng', forced=True)}, []),
])
def test_regular_request_accepts_hearing_impaired(requests_mock, languages, expected):
    Server(requests_mock, [_item('Kim S1 E1.HI.srt', hi=True), _item('Kim S1 E1.srt', pack='2')])
    found = _find(_episode(1, 1, 'Crush'), languages)
    assert sorted(subtitle.filename for subtitle in found) == expected
    assert {subtitle.filename: subtitle.language.hi for subtitle in found if subtitle.language.hi} == \
        {name: True for name in expected if '.HI.' in name}


@pytest.mark.parametrize('mode,with_regular,expected', [
    ("don't prefer", True, 'Kim S1 E1.srt'),
    ("don't prefer", False, 'Kim S1 E1.HI.srt'),
    ('force non-HI', True, 'Kim S1 E1.srt'),
    ('force non-HI', False, None),
    ('force HI', True, 'Kim S1 E1.HI.srt'),
])
def test_bazarr_picks_by_the_hearing_impaired_setting(requests_mock, monkeypatch, mode, with_regular, expected):
    """Runs the selection of Bazarr itself, including its check that the series, season and episode match."""
    items = [_item('Kim S1 E1.HI.srt', hi=True)]
    if with_regular:
        items.append(_item('Kim S1 E1.srt', pack='2'))
    Server(requests_mock, items)
    video = _episode(1, 1, 'Crush')
    languages = {Language('eng', hi=mode == 'force HI')}
    pool = SZProviderPool(providers=['subsarr'], provider_configs={'subsarr': {'base_url': URL}})
    monkeypatch.setattr(pool, 'download_subtitle', lambda subtitle: True)
    best = pool.download_best_subtitles(_find(video, languages), video, languages, min_score=288, hearing_impaired=mode)
    assert [subtitle.filename for subtitle in best] == ([expected] if expected else [])


def test_title_fallback_ignores_other_shows(requests_mock):
    Server(requests_mock, [_item('Kim S1 E1.srt', imdb_id=''), _item('Other S1 E1.srt', imdb_id='tt9999999')])
    subtitle, = _find(_episode(1, 1, 'Crush'))
    assert subtitle.filename == 'Kim S1 E1.srt'
    assert 'series_imdb_id' not in subtitle.matches
    assert 'series' in subtitle.matches


def test_archives_and_previews_are_skipped(requests_mock):
    Server(requests_mock, [_item('Kim S1 E1.zip'), _item('Kim+Possible+Episode+1+Preview.srt')])
    assert _names(_episode(1, 1, 'Crush')) == []


@pytest.mark.parametrize('filename', ['Kim.S01E01.H264_track3_[eng][forced].srt', 'Kim S01E01 Signs & Songs.ass', 'Kim.S01E01.en.forced.srt'])
def test_partial_subtitles_are_skipped(requests_mock, filename):
    Server(requests_mock, [_item(filename), _item('Kim.S01E01.H264_track2_[eng].srt')])
    assert _names(_episode(1, 1, 'Crush')) == ['Kim.S01E01.H264_track2_[eng].srt']


def test_forced_in_a_title_is_not_a_forced_subtitle(requests_mock):
    Server(requests_mock, [_item('Kim S01E01 - Forced Entry.srt')])
    assert _names(_episode(1, 1, 'Forced Entry')) == ['Kim S01E01 - Forced Entry.srt']


def test_number_is_compared_as_a_whole(requests_mock):
    # Subsarr's own filter would return S01E010 for S01E01
    Server(requests_mock, [_item('KIMPOSSIBLE S01E010.srt'), _item('KIMPOSSIBLE S01E001.srt')])
    assert _names(_episode(1, 1, 'Crush')) == ['KIMPOSSIBLE S01E001.srt']


def test_several_episodes_in_one_file_are_skipped(requests_mock):
    Server(requests_mock, [_item('Kim S01E01E02.srt'), _item('Kim S01E01-E02.srt', pack='2'),
                           _item('Kim S01E01-02.srt', pack='3')])
    assert _names(_episode(1, 1, 'Crush')) == []


SECOND = 'Kim Possible - Second Season'
TITLED = [_item(f'Kim Possible - S02E{n:02} - {name}.srt', SECOND, 'titled') for n, name in (
    (9, 'Two to Tutor'), (10, 'Vir-Tu-Ron'), (11, 'The Fearless Ferret'), (12, 'Exchange'))]
SHIFTED = [_item(f'Kim S2 E{n}.srt', SECOND, 'shifted') for n in ('8', '9', '10', '11', '12A', '12B')]


def test_upload_with_shifted_numbers_is_not_used(requests_mock):
    Server(requests_mock, SHIFTED + TITLED)
    assert _names(_episode(2, 10, 'Vir-Tu-Ron')) == ['Kim Possible - S02E10 - Vir-Tu-Ron.srt']


def test_shifted_numbers_are_noticed_in_other_variants(requests_mock):
    # Titled files for the hearing impaired show that the numbers of the other upload are shifted
    Server(requests_mock, SHIFTED + [dict(item, hi=True) for item in TITLED])
    assert _names(_episode(2, 10, 'Vir-Tu-Ron')) == ['Kim Possible - S02E10 - Vir-Tu-Ron.srt']


def test_upload_with_the_same_numbers_is_used(requests_mock):
    untitled = [_item(f'Kim S2 E{n}.srt', SECOND, 'untitled') for n in (9, 10, 11, 12)]
    Server(requests_mock, untitled + [dict(item, hi=True) for item in TITLED])
    assert _names(_episode(2, 10, 'Vir-Tu-Ron')) == ['Kim Possible - S02E10 - Vir-Tu-Ron.srt', 'Kim S2 E10.srt']


def test_half_episodes_are_not_used(requests_mock):
    Server(requests_mock, SHIFTED)
    assert _names(_episode(2, 12, 'Exchange')) == []
    assert _names(_episode(2, 11, 'The Fearless Ferret')) == ['Kim S2 E11.srt']


def test_title_wins_over_the_number(requests_mock):
    pack = [_item(f'Kim Possible - S02E{n:02} - {name}.srt', SECOND) for n, name in (
        (10, 'The Fearless Ferret'), (11, 'Vir-Tu-Ron'), (12, 'Exchange'))]
    Server(requests_mock, pack)
    video = _episode(2, 10, 'Vir-Tu-Ron')
    subtitle, = _find(video)
    assert subtitle.filename == 'Kim Possible - S02E11 - Vir-Tu-Ron.srt'
    # The file itself says E11, not E10: it must not claim an episode match it didn't earn just because
    # it was the one selected (it's still correct for this request on the strength of its title alone).
    assert 'season' in subtitle.matches
    assert 'episode' not in subtitle.matches


def test_slightly_different_title_is_accepted(requests_mock):
    Server(requests_mock, [_item('Batman S02E26 - Its The Way You Play The Game (Part 2).srt', 'Batman - Second Season')])
    assert _names(_episode(2, 26, "It's How You Play the Game"))


def test_absolute_numbers(requests_mock):
    title = 'Legend of the Galactic Heroes (Ginga Eiyuu Densetsu)'
    Server(requests_mock, [_item(f'LoGH{n:03}.srt', title, 'a') for n in range(1, 111)] +
           [_item(f'Legend.of.the.Galactic.Heroes.{n:03}.[x264.720p.10bit.AAC].ass', title, 'b') for n in range(1, 111)] +
           [_item('LOGH Movie - Golden Wings [1C88CBCA]- Central Anime.ass', title, 'c')])
    video = _episode(2, 1, 'Something', 'Legend of the Galactic Heroes', absolute=27)
    assert _names(video) == ['LoGH027.srt', 'Legend.of.the.Galactic.Heroes.027.[x264.720p.10bit.AAC].ass']


@pytest.mark.parametrize('filename, title, season, episode, absolute', [
    ('LoGH027.srt', 'Kim Possible', 2, 1, 27),
    ('Kim 03.srt', 'Kim Possible', 1, 3, None),
    ('01en.srt', SECOND, 2, 1, 26),
])
def test_bazarr_accepts_files_that_do_not_name_the_season(requests_mock, monkeypatch, filename, title, season, episode,
                                                          absolute):
    """Runs the selection of Bazarr itself: it drops episodes without a "season" and an "episode" match."""
    Server(requests_mock, [_item(filename, title)])
    video = _episode(season, episode, 'Something', absolute=absolute)
    found = _find(video)
    pool = SZProviderPool(providers=['subsarr'], provider_configs={'subsarr': {'base_url': URL}})
    monkeypatch.setattr(pool, 'download_subtitle', lambda subtitle: True)
    best = pool.download_best_subtitles(found, video, ENGLISH, min_score=288)
    assert [subtitle.filename for subtitle in best] == [filename]


def test_plain_number_counts_within_the_season_of_the_title(requests_mock):
    first, second = 'Tate no Yuusha no Nariagari', 'Tate no Yuusha no Nariagari Season 2'
    Server(requests_mock, [_item('01en.srt', first, '1'), _item('01en.srt', second, '2')])
    subtitle, = _find(_episode(2, 1, 'A New Roar', absolute=26))
    assert subtitle.title == second
    subtitle, = _find(_episode(1, 1, 'The Shield Hero', absolute=1))
    assert subtitle.title == first


def test_plain_number_is_never_a_special(requests_mock):
    Server(requests_mock, [_item('Kim 01.srt', 'Kim Possible')])
    assert _names(_episode(0, 1, 'Behind the Scenes', absolute=1)) == []


def test_release_names_count_for_single_uploads_only(requests_mock):
    releases = ['Kim.Possible.S01E01.DVDRip']
    Server(requests_mock, [_item('subtitle.srt', pack='1', releases=releases)])
    assert _names(_episode(1, 1, 'Crush')) == ['subtitle.srt']
    Server(requests_mock, [_item('a.srt', releases=releases), _item('b.srt', releases=releases)])
    assert _names(_episode(1, 1, 'Crush')) == []


@pytest.mark.parametrize('filename, series, expected', [
    ('Kim Possible - S01E01 - Crush.srt', None, (1, 1, '')),
    ('Kim S2 E12B.srt', None, (2, 12, 'b')),
    ('MasterChef - 08x05 - Shell-Shocked.srt', None, (8, 5, '')),
    ('Squad.38.E08.160709.720p-NEXT.srt', 'Squad 38', (None, 8, '')),
    ('38.E01.RAiN.srt', 'Squad 38', (None, 1, '')),
    ('[HorribleSubs] Tate no Yuusha - 01 [720p]_track3_eng.ass', None, (None, 1, '')),
    ('35 - Hobo 13.srt', None, (None, 35, '')),
    ('[S01E07] Number One.srt', None, (1, 7, '')),
    ('aaf-red.vs.blue.season.1.720p.bluray.x264.srt', None, (None, None, '')),
    ('Red.vs.Blue.S01.REMASTERED.x264.YIFY.mp4.srt', None, (None, None, '')),
    ('Foo OVA 2.srt', None, (None, None, '')),
    ('Movie.1080p.x264.AAC2.0.srt', None, (None, None, '')),
    ('LOGH - My Conquest (DVD version 704x400) [2f466b9e].ass', None, (None, None, '')),
])
def test_parsed_names(filename, series, expected):
    parsed = _ParsedName(_item(filename), series)
    assert (parsed.season, parsed.episode, parsed.part) == expected


@pytest.mark.parametrize('title, season', [('Kim Possible - Second Season', 2), ('MasterChef (US) - Eighth Season', 8),
                                           ('The Simpsons - Twenty-First Season', 21), ('Lost - 3rd Season', 3),
                                           ('Foo Season 12 (Bar Season 12)', 12), ('Season of the Witch', None),
                                           ('Law & Order - Twentieth Season', 20), ('Johnny Bravo', None), ('', None)])
def test_title_season(title, season):
    assert _title_season(title) == season


def test_language_key():
    assert _language_key('Farsi/Persian') == _language_key('farsi_persian')


def test_failed_download_raises(requests_mock):
    Server(requests_mock, [_item('Kim S1 E1.srt')])
    requests_mock.get(f'{URL}/api/v1/subtitles/1/download', status_code=404)
    provider = SubsarrProvider(URL)
    provider.initialize()
    subtitle, = provider.list_subtitles(_episode(1, 1, 'Crush'), ENGLISH)
    with pytest.raises(ProviderError):
        provider.download_subtitle(subtitle)
