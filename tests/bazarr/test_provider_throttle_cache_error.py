"""An unreadable cache element must neither throttle a provider nor wipe the cache."""
import os


def test_unpicklable_cache_element_does_not_throttle_or_delete_files(monkeypatch):
    from app import get_providers

    state = {}
    removed = []
    monkeypatch.setattr(get_providers, "tp", state)
    monkeypatch.setattr(get_providers, "throttled_count", lambda name: 1)
    monkeypatch.setattr(get_providers, "set_throttled_providers", lambda data: None)
    monkeypatch.setattr(get_providers, "update_throttled_provider", lambda: None)
    monkeypatch.setattr(get_providers.event_tracker, "track_throttling", lambda **kwargs: None)
    monkeypatch.setattr(os, "remove", lambda path: removed.append(path))

    get_providers.provider_throttle("addic7ed", ValueError("unsupported pickle protocol: 99"))

    assert "addic7ed" not in state
    assert removed == []
