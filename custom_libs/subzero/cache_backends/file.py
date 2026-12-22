# coding=utf-8
from __future__ import absolute_import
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

    def get(self, key):
        with self._lock:
            value = self._cache.get(key, NO_VALUE)

            return value

    def get_multi(self, keys):
        with self._lock:
            ret = [
                self._cache.get(key, NO_VALUE)
                for key in keys]

            return ret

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
