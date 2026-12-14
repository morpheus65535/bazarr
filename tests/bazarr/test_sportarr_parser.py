import pytest

from sportarr.sync.parser import eventParser


def test_event_parser_uses_sportarr_numbers_when_available():
    event = {
        'leagueId': 1, 'id': 2, 'title': 'Race', 'seasonNumber': 2026,
        'episodeNumber': 14, 'season': '2026', 'eventDate': '2026-09-29T00:00:00Z',
        'monitored': True,
    }
    file = {'filePath': '/sports/race.mkv', 'id': 3}

    parsed = eventParser(event, file)

    assert (parsed['season'], parsed['episode']) == (2026, 14)


def test_event_parser_keeps_unnumbered_manual_events_syncable():
    event = {
        'leagueId': 1, 'id': 2, 'title': 'Race', 'seasonNumber': None,
        'episodeNumber': None, 'season': '2026', 'eventDate': '2026-09-29T00:00:00Z',
        'monitored': True,
    }
    file = {'filePath': '/sports/race.mkv', 'id': 3}

    parsed = eventParser(event, file)

    assert (parsed['season'], parsed['episode']) == (2026, 0)


def test_event_parser_uses_event_year_without_season():
    event = {
        'leagueId': 1, 'id': 2, 'title': 'Race', 'seasonNumber': None,
        'episodeNumber': None, 'season': None, 'eventDate': '2025-12-31T23:00:00Z',
        'monitored': True,
    }
    file = {'filePath': '/sports/race.mkv', 'id': 3}

    parsed = eventParser(event, file)

    assert (parsed['season'], parsed['episode']) == (2025, 0)


@pytest.mark.parametrize('quality, expected', [
    ('WEBDL-1080p', ('WEBDL', '1080p')),
    ('Bluray-1080p Remux', ('Bluray', '1080p')),
    ('HDTV-720p', ('HDTV', '720p')),
    ('1080P WEBDL x264 AAC', ('WEBDL', '1080p')),
    ('2160P BLURAY HEVC TrueHD PROPER', ('BLURAY', '2160p')),
    ('4K WEBDL', ('WEBDL', '2160p')),
    ('720P', (None, '720p')),
    ('HDTV', ('HDTV', None)),
    ('Unknown', (None, None)),
    (None, (None, None)),
], ids=lambda value: str(value))
def test_event_parser_reads_both_quality_shapes(quality, expected):
    event = {'leagueId': 1, 'id': 2, 'title': 'Race', 'seasonNumber': 2026, 'episodeNumber': 1, 'monitored': True}
    file = {'filePath': '/sports/race.mkv', 'id': 3, 'quality': quality}

    parsed = eventParser(event, file)

    assert (parsed['format'], parsed['resolution']) == expected


# Every language name that Sportarr sends, from src/Sportarr.Data/Helpers/MediaInfoNames.cs, with its ISO 639-1
# code. Filipino is left out, because pycountry gives it no ISO 639-1 code, so Bazarr has no language for it.
SPORTARR_LANGUAGES = {
    'Afrikaans': 'af', 'Amharic': 'am', 'Arabic': 'ar', 'Azerbaijani': 'az', 'Bengali': 'bn', 'Bosnian': 'bs',
    'Bulgarian': 'bg', 'Catalan': 'ca', 'Czech': 'cs', 'Welsh': 'cy', 'Danish': 'da', 'German': 'de', 'Greek': 'el',
    'English': 'en', 'Estonian': 'et', 'Basque': 'eu', 'Persian': 'fa', 'Finnish': 'fi', 'French': 'fr',
    'Irish': 'ga', 'Galician': 'gl', 'Gujarati': 'gu', 'Hebrew': 'he', 'Hindi': 'hi', 'Croatian': 'hr',
    'Hungarian': 'hu', 'Armenian': 'hy', 'Indonesian': 'id', 'Icelandic': 'is', 'Italian': 'it', 'Japanese': 'ja',
    'Kannada': 'kn', 'Georgian': 'ka', 'Kazakh': 'kk', 'Khmer': 'km', 'Korean': 'ko', 'Latvian': 'lv',
    'Lithuanian': 'lt', 'Malayalam': 'ml', 'Marathi': 'mr', 'Macedonian': 'mk', 'Maltese': 'mt', 'Mongolian': 'mn',
    'Malay': 'ms', 'Nepali': 'ne', 'Dutch': 'nl', 'Norwegian Bokmål': 'nb', 'Norwegian Nynorsk': 'nn',
    'Norwegian': 'no', 'Panjabi': 'pa', 'Polish': 'pl', 'Portuguese': 'pt', 'Romanian': 'ro', 'Russian': 'ru',
    'Sinhala': 'si', 'Slovak': 'sk', 'Slovenian': 'sl', 'Spanish': 'es', 'Albanian': 'sq', 'Serbian': 'sr',
    'Swahili': 'sw', 'Swedish': 'sv', 'Tamil': 'ta', 'Telugu': 'te', 'Tagalog': 'tl', 'Thai': 'th', 'Turkish': 'tr',
    'Ukrainian': 'uk', 'Urdu': 'ur', 'Uzbek': 'uz', 'Vietnamese': 'vi', 'Chinese': 'zh', 'Zulu': 'zu',
}


def test_event_parser_gives_every_sportarr_language_a_name_bazarr_knows(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app import database as db
    from languages import custom_lang, get_languages

    engine = create_engine('sqlite://')
    db.TableSettingsLanguages.__table__.create(engine)
    with Session(engine) as session:
        # Bazarr builds its language names from the bundled pycountry, as at startup.
        for module in (get_languages, custom_lang):
            monkeypatch.setattr(module, 'database', session)
        monkeypatch.setattr(get_languages, 'languages_dict', [])
        get_languages.load_language_in_db()
        event = {'leagueId': 1, 'id': 2, 'title': 'Race', 'monitored': True}
        file = {'filePath': '/sports/race.mkv', 'id': 3, 'languages': list(SPORTARR_LANGUAGES)}

        parsed = eventParser(event, file)

        codes = [language['code2'] for language in db.get_audio_profile_languages(parsed['audio_language'])]
    engine.dispose()

    assert {name: code for name, code in zip(SPORTARR_LANGUAGES, codes) if code != SPORTARR_LANGUAGES[name]} == {}


@pytest.mark.parametrize('table, expected', [
    ([{'code3': 'msa', 'code2': 'ms', 'name': 'Malay (macrolanguage)', 'code3b': 'may'}], "['Malay (macrolanguage)']"),
    ([], "['Malay']"),
], ids=['in-table', 'not-in-table'])
def test_event_parser_takes_the_name_from_the_bazarr_language_table(monkeypatch, table, expected):
    from languages import get_languages

    # A later pycountry can rename a language, so the parser reads the name from the table. A code
    # that the table does not hold keeps the name that Sportarr sent.
    monkeypatch.setattr(get_languages, 'languages_dict', table)
    event = {'leagueId': 1, 'id': 2, 'title': 'Race', 'monitored': True}

    parsed = eventParser(event, {'filePath': '/sports/race.mkv', 'id': 3, 'languages': ['Malay']})

    assert parsed['audio_language'] == expected
