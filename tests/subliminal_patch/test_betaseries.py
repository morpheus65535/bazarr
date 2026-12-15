import pytest
from subliminal import Episode
from subliminal_patch.providers.betaseries import BetaSeriesProvider
from subzero.language import Language


class _FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


def _payload():
    return {
        "errors": [],
        "episode": {
            "subtitles": [
                {
                    "id": 1,
                    "language": "VO",
                    "file": "Elsbeth.S03E16.720p.WEB.x264-GROUP.srt",
                    "url": "https://example.test/1",
                    "source": "addic7ed",
                },
                {
                    "id": 2,
                    "language": "VO",
                    "file": "Elsbeth.S03E16.1080p.WEB.x264-OTHER.srt",
                    "url": "https://example.test/2",
                    "source": "addic7ed",
                },
            ]
        },
    }


@pytest.fixture
def elsbeth_episode():
    return Episode(
        "Elsbeth.S03E16.720p.WEB.x264-GROUP.mkv",
        "Elsbeth",
        3,
        16,
        series_tvdb_id=430543,
    )


@pytest.fixture
def betaseries_provider(monkeypatch):
    provider = BetaSeriesProvider(token="dummy")
    provider.initialize()
    monkeypatch.setattr(
        provider.session, "get", lambda *args, **kwargs: _FakeResponse(_payload())
    )
    yield provider
    provider.terminate()


def test_list_subtitles_computes_full_matches_for_each_subtitle(
    elsbeth_episode, betaseries_provider
):
    subtitles = betaseries_provider.list_subtitles(
        elsbeth_episode, {Language.fromalpha2("en")}
    )

    assert len(subtitles) == 2
    for subtitle in subtitles:
        assert {"series", "season", "episode", "series_tvdb_id"}.issubset(
            subtitle.matches
        )


def test_list_subtitles_does_not_share_matches_between_subtitles(
    elsbeth_episode, betaseries_provider
):
    first, second = betaseries_provider.list_subtitles(
        elsbeth_episode, {Language.fromalpha2("en")}
    )

    assert first.matches is not second.matches
    first.matches.add("bogus_match")
    assert "bogus_match" not in second.matches
