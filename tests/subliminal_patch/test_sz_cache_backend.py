"""The subzero file backend must survive concurrent writes and syncs."""
import threading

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
