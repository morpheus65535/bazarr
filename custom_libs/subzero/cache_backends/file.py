# coding=utf-8
from __future__ import absolute_import
import logging
import threading

from dogpile.cache.api import CacheBackend, NO_VALUE
from fcache.cache import FileCache


class SZFileBackend(CacheBackend):
    """Dogpile backend over ``fcache``, shared by every subliminal region user.

    ``fcache`` keeps a plain dict write buffer and has no locking of its own,
    so a ``sync`` running in one thread can race a write in another. Every
    operation takes the same lock, so reads, writes, deletes and syncs run one
    at a time.
    """

    def __init__(self, arguments):
        self._cache = FileCache(arguments.pop("appname", None), flag=arguments.pop("flag", "c"),
                                serialize=arguments.pop("serialize", True),
                                app_cache_dir=arguments.pop("app_cache_dir", None),
                                mode=False)
        self._lock = threading.RLock()

    def _read(self, key):
        """Return one stored value, or ``NO_VALUE`` after removing an element that cannot be read.

        An element stops loading when another Python version wrote it or when
        the file is damaged. Only that element is removed, so the rest of the
        region stays usable.
        """
        try:
            return self._cache.get(key, NO_VALUE)
        except Exception as error:  # noqa: BLE001 - any load failure means the element is unusable
            logging.warning("BAZARR removing unreadable subliminal cache element %r: %s", key, error)
            self._remove(key)
            return NO_VALUE

    def _remove(self, key):
        """Remove one element from the buffer and from disk, ignoring one that is already gone."""
        try:
            del self._cache[key]
        except KeyError:
            pass

    def get(self, key):
        with self._lock:
            return self._read(key)

    def get_multi(self, keys):
        with self._lock:
            return [self._read(key) for key in keys]

    def set(self, key, value):
        with self._lock:
            self._cache[key] = value

    def set_multi(self, mapping):
        with self._lock:
            for key, value in mapping.items():
                self._cache[key] = value

    def delete(self, key):
        with self._lock:
            self._cache.pop(key, None)

    def delete_multi(self, keys):
        with self._lock:
            for key in keys:
                self._cache.pop(key, None)

    @property
    def all_filenames(self):
        with self._lock:
            return self._cache._all_filenames()

    def sync(self, force=False):
        with self._lock:
            if (hasattr(self._cache, "_buffer") and self._cache._buffer) or force:
                self._cache.sync()

    def clear(self):
        with self._lock:
            self._cache.clear()
            if not hasattr(self._cache, "_buffer") or self._cache._sync:
                self._cache._sync = False
                self._cache._buffer = {}
