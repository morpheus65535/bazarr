from bazarr.app import notifier


class DummyRecord:
    def __init__(self, payload):
        self._payload = payload

    def to_dict(self):
        return self._payload


def test_build_media_variables_empty_on_missing_inputs():
    assert notifier._build_media_variables(None, 'movie') == {}
    assert notifier._build_media_variables(DummyRecord({'title': 'Foo'}), '') == {}


def test_build_media_variables_prefixes_keys():
    record = DummyRecord({'title': 'Foo', 'radarrId': 42})

    result = notifier._build_media_variables(record, 'movie')

    assert result == {
        'bazarr_movie_title': 'Foo',
        'bazarr_movie_radarrId': 42,
    }


def test_expand_notifier_url_replaces_multiple_placeholders():
    url = (
        'json://localhost/?:title={bazarr_movie_title}'
        '&:id={bazarr_movie_radarrId}&:path={bazarr_movie_path}'
    )
    media_variables = {
        'bazarr_movie_title': 'My Movie',
        'bazarr_movie_radarrId': 42,
        'bazarr_movie_path': '/media/Movies/My Movie (2024).mkv',
    }

    result = notifier._expand_notifier_url(url, media_variables)

    assert '{bazarr_movie_title}' not in result
    assert '{bazarr_movie_radarrId}' not in result
    assert '{bazarr_movie_path}' not in result
    assert 'title=My%20Movie' in result
    assert 'id=42' in result
    assert 'path=%2Fmedia%2FMovies%2FMy%20Movie%20%282024%29.mkv' in result


def test_expand_notifier_url_blanks_unknown_bazarr_placeholders_and_keeps_non_bazarr():
    url = 'json://localhost/?:known={bazarr_movie_title}&:unknown={bazarr_missing}&:other={title}'
    media_variables = {'bazarr_movie_title': 'Known'}

    result = notifier._expand_notifier_url(url, media_variables)

    assert 'known=Known' in result
    assert 'unknown=' in result
    assert '{bazarr_missing}' not in result
    assert '{title}' in result


def test_expand_notifier_url_none_values_become_empty_string():
    url = 'json://localhost/?:path={bazarr_movie_path}'
    media_variables = {'bazarr_movie_path': None}

    result = notifier._expand_notifier_url(url, media_variables)

    assert result.endswith('?:path=')


def test_expand_notifier_url_concatenation_blanks_missing_bazarr_key():
    url = 'json://localhost/?:path={bazarr_movie_path}{bazarr_episode_path}'
    media_variables = {'bazarr_movie_path': '/media/Movies/My Movie (2024).mkv'}

    result = notifier._expand_notifier_url(url, media_variables)

    assert 'path=%2Fmedia%2FMovies%2FMy%20Movie%20%282024%29.mkv' in result
    assert '{bazarr_episode_path}' not in result


def test_send_telegram_uses_html_with_links(monkeypatch):
    sent = []

    class FakeApprise:
        def __init__(self, asset=None):
            self.urls = []

        def add(self, url):
            self.urls.append(url)

        def __len__(self):
            return len(self.urls)

        def notify(self, **kwargs):
            sent.append((self.urls, kwargs))

    monkeypatch.setattr(notifier, 'Apprise', FakeApprise)
    monkeypatch.setattr(notifier.settings.general, 'enhanced_telegram_notifications', True, raising=False)
    providers = [type('P', (), {'name': 'Telegram', 'url': 'tgram://t/c'})(),
                 type('P', (), {'name': 'Discord', 'url': 'discord://x/y'})()]

    notifier._send(providers, {}, 'A & B (2020)',
                   'Portuguese subtitles upgraded from OpenSubtitles with a score of 92.5%.',
                   [('IMDb', 'https://www.imdb.com/title/tt1')])

    plain = next(s for s in sent if s[0] == ['discord://x/y'])
    tg = next(s for s in sent if s[0] == ['tgram://t/c'])
    assert plain[1]['body'] == ('A & B (2020) : Portuguese subtitles upgraded from OpenSubtitles '
                                'with a score of 92.5%.')
    assert tg[1]['title'] == 'Bazarr - Subtitle Upgraded'
    assert tg[1]['body'] == ('A &amp; B (2020)\nLanguage: Portuguese\nProvider: OpenSubtitles\nScore: 92.5%\n'
                             '<a href="https://www.imdb.com/title/tt1">IMDb</a>')
    assert tg[1]['body_format'] == notifier.NotifyFormat.HTML


def test_send_telegram_unrecognised_message_keeps_generic_title(monkeypatch):
    sent = []

    class FakeApprise:
        def __init__(self, asset=None):
            self.n = 0

        def add(self, url):
            self.n += 1

        def __len__(self):
            return self.n

        def notify(self, **kwargs):
            sent.append(kwargs)

    monkeypatch.setattr(notifier, 'Apprise', FakeApprise)
    monkeypatch.setattr(notifier.settings.general, 'enhanced_telegram_notifications', True, raising=False)
    provider = type('P', (), {'name': 'Telegram', 'url': 'tgram://t/c'})()

    notifier._send([provider], {}, 'Movie (2020)', 'There are no missing subtitles in this movie.', [])

    assert sent[0]['title'] == 'Bazarr notification'
    assert sent[0]['body'] == 'Movie (2020)\nThere are no missing subtitles in this movie.'


def test_send_telegram_unchanged_when_enhanced_disabled(monkeypatch):
    sent = []

    class FakeApprise:
        def __init__(self, asset=None):
            self.n = 0

        def add(self, url):
            self.n += 1

        def __len__(self):
            return self.n

        def notify(self, **kwargs):
            sent.append(kwargs)

    monkeypatch.setattr(notifier, 'Apprise', FakeApprise)
    monkeypatch.setattr(notifier.settings.general, 'enhanced_telegram_notifications', False, raising=False)
    provider = type('P', (), {'name': 'Telegram', 'url': 'tgram://t/c'})()

    notifier._send([provider], {}, 'Movie (2020)', 'msg', [('IMDb', 'https://x')])

    assert sent == [{'title': 'Bazarr notification', 'body': 'Movie (2020) : msg'}]
