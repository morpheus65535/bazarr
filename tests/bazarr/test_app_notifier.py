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


class FakeApprise:
    sent = []

    def __init__(self, asset=None):
        self.urls = []

    def add(self, url):
        self.urls.append(url)

    def __len__(self):
        return len(self.urls)

    def notify(self, **kwargs):
        FakeApprise.sent.append((self.urls, kwargs))


def _run(monkeypatch, enhanced, names, message):
    FakeApprise.sent = []
    monkeypatch.setattr(notifier, 'Apprise', FakeApprise)
    monkeypatch.setattr(notifier.settings.general, 'enhanced_notifications', enhanced, raising=False)
    providers = [type('P', (), {'name': n, 'url': f'{n.lower()}://x'})() for n in names]
    notifier._send(providers, {}, 'A & B (2020)', message, [('IMDb', 'https://www.imdb.com/title/tt1')])
    return {url: kw for urls, kw in FakeApprise.sent for url in urls}


RESULT = 'Portuguese subtitles upgraded from OpenSubtitles with a score of 92.5%.'


def test_send_enhanced_applies_to_all_providers_except_webhooks(monkeypatch):
    sent = _run(monkeypatch, True, ['Telegram', 'Discord', 'JSON'], RESULT)

    for name in ('telegram', 'discord'):
        assert sent[f'{name}://x']['title'] == 'Bazarr - Subtitle Upgraded'
        assert sent[f'{name}://x']['body'] == ('A & B (2020)\nLanguage: Portuguese\nProvider: OpenSubtitles\n'
                                               'Score: 92.5%\nIMDb: https://www.imdb.com/title/tt1')
    assert sent['json://x'] == {'title': 'Bazarr notification', 'body': f'A & B (2020) : {RESULT}'}


def test_send_enhanced_no_missing_subtitles_title(monkeypatch):
    sent = _run(monkeypatch, True, ['Telegram'], 'There are no missing subtitles in this movie.')

    assert sent['telegram://x']['title'] == 'Bazarr - No Missing Subtitles'
    assert sent['telegram://x']['body'].startswith('A & B (2020)\nThere are no missing subtitles')


def test_send_enhanced_unrecognised_message_uses_generic_title(monkeypatch):
    sent = _run(monkeypatch, True, ['Telegram'], 'Something else happened.')

    assert sent['telegram://x']['title'] == 'Bazarr - Notification'


def test_send_unchanged_when_enhanced_disabled(monkeypatch):
    sent = _run(monkeypatch, False, ['Telegram', 'Discord'], RESULT)

    for name in ('telegram', 'discord'):
        assert sent[f'{name}://x'] == {'title': 'Bazarr notification', 'body': f'A & B (2020) : {RESULT}'}
