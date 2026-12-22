"""The subzero file backend must survive concurrent writes and syncs."""
import os
import threading

from dogpile.cache.api import NO_VALUE
from subzero.cache_backends.file import SZFileBackend


WRITERS = 8
ENTRIES_PER_WRITER = 300


def _backend(app_cache_dir):
    return SZFileBackend({"appname": "sz_cache_test", "app_cache_dir": str(app_cache_dir), "flag": "c"})


def test_concurrent_sets_and_syncs_keep_every_entry(tmp_path):
    backend = _backend(tmp_path)
    errors = []
    writers_done = threading.Event()

    def writer(number):
        try:
            for index in range(ENTRIES_PER_WRITER):
                backend.set(f"writer-{number}-{index}", index)
        except Exception as error:  # noqa: BLE001 - any failure in a worker is the bug under test
            errors.append(error)

    def syncer():
        # Keep flushing while the writers fill the buffer, so a flush and a write overlap.
        try:
            while not writers_done.is_set():
                backend.sync()
        except Exception as error:  # noqa: BLE001 - any failure in a worker is the bug under test
            errors.append(error)

    sync_thread = threading.Thread(target=syncer)
    writer_threads = [threading.Thread(target=writer, args=(number,)) for number in range(WRITERS)]
    sync_thread.start()
    for thread in writer_threads:
        thread.start()
    for thread in writer_threads:
        thread.join()
    writers_done.set()
    sync_thread.join()
    backend.sync()

    assert errors == []
    reopened = _backend(tmp_path)
    for number in range(WRITERS):
        for index in range(ENTRIES_PER_WRITER):
            assert reopened.get(f"writer-{number}-{index}") == index


def _element_path(backend, key):
    return backend._cache._key_to_filename(backend._cache._encode_key(key))


def test_unreadable_element_is_removed_and_neighbours_survive(tmp_path):
    backend = _backend(tmp_path)
    backend.set("good", "kept")
    backend.set("bad", "damaged")
    backend.sync()

    # Protocol 99 is not supported by this Python, so loading it raises ValueError.
    with open(_element_path(backend, "bad"), "wb") as handle:
        handle.write(b"\x80\x63.")

    reopened = _backend(tmp_path)
    assert reopened.get("bad") == NO_VALUE
    assert not os.path.exists(_element_path(reopened, "bad"))
    assert reopened.get("good") == "kept"


def test_unreadable_element_is_removed_through_get_multi(tmp_path):
    backend = _backend(tmp_path)
    backend.set("good", 1)
    backend.set("bad", 2)
    backend.sync()
    with open(_element_path(backend, "bad"), "wb") as handle:
        handle.write(b"not a pickle")

    reopened = _backend(tmp_path)
    assert reopened.get_multi(["bad", "good"]) == [NO_VALUE, 1]
    assert not os.path.exists(_element_path(reopened, "bad"))
