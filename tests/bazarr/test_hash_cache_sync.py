from types import SimpleNamespace

from sonarr.sync import episodes as sync


def test_episode_sync_accepts_populated_json_hash_cache(monkeypatch):
    existing = SimpleNamespace(sonarrEpisodeId=10, to_dict=lambda: {
        'sonarrEpisodeId': 10, 'title': 'Episode', 'video_hashes': {'hashes': {'opensubtitles': 'abc'}}})
    class Database:
        def __init__(self):
            self.calls = 0
        def execute(self, statement):
            self.calls += 1
            if self.calls == 1:
                return SimpleNamespace(all=lambda: [(existing,)])
            return SimpleNamespace(first=lambda: None)
    database = Database()
    monkeypatch.setattr(sync, 'database', database)
    monkeypatch.setattr(sync.settings.sonarr, 'sync_only_monitored_series', False)
    monkeypatch.setattr(sync.settings.sonarr, 'sync_only_monitored_episodes', False)
    monkeypatch.setattr(sync.get_sonarr_info, 'is_legacy', lambda: True)
    monkeypatch.setattr(sync, 'get_episodes_from_sonarr_api', lambda **kwargs: [{
        'id': 10, 'hasFile': True, 'episodeFile': {'size': 500 * 1024 * 1024, 'path': '/episode.mkv'}}])
    monkeypatch.setattr(sync, 'episodeParser', lambda *args, **kwargs: {'sonarrEpisodeId': 10, 'title': 'Episode'})
    sync.sync_episodes(series_id=1, defer_search=True)
    assert database.calls == 2
