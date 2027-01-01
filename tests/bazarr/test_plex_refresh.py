# -*- coding: utf-8 -*-
"""Tests for plex_refresh_item movie lookup (plex/operations.py)."""
from types import SimpleNamespace
from unittest import mock

from plex import operations


def _run_refresh(found_guids, tmdb_id=456):
    item = SimpleNamespace(title="Short Film", refresh=mock.Mock())
    lookups = []

    class Library:
        def getGuid(self, guid):
            lookups.append(guid)
            if guid in found_guids:
                return item
            raise Exception("not found")

    plex = SimpleNamespace(library=SimpleNamespace(section=lambda name: Library()))
    fake_settings = SimpleNamespace(
        plex=SimpleNamespace(movie_library=["Movies A", "Movies B"], series_library=[])
    )
    with mock.patch.object(operations, "get_plex_server", return_value=plex), \
            mock.patch.object(operations, "settings", fake_settings), \
            mock.patch.object(operations, "plex_update_library") as update_library:
        operations.plex_refresh_item("tt123", is_movie=True, tmdb_id=tmdb_id)
    return item, lookups, update_library


def test_movie_refresh_falls_back_to_tmdb_id():
    item, lookups, update_library = _run_refresh({"tmdb://456"})

    assert lookups == ["imdb://tt123", "imdb://tt123", "tmdb://456"]
    item.refresh.assert_called_once_with()
    update_library.assert_not_called()


def test_movie_refresh_prefers_imdb_id():
    item, lookups, update_library = _run_refresh({"imdb://tt123", "tmdb://456"})

    assert lookups == ["imdb://tt123"]
    item.refresh.assert_called_once_with()
    update_library.assert_not_called()


def test_movie_refresh_updates_library_when_no_id_matches():
    item, lookups, update_library = _run_refresh(set())

    assert lookups == ["imdb://tt123", "imdb://tt123", "tmdb://456", "tmdb://456"]
    item.refresh.assert_not_called()
    update_library.assert_called_once_with(True)
