"""Persistent file hashes for subtitle providers."""

from contextlib import closing
import logging
import os
import sqlite3
from threading import Lock


logger = logging.getLogger(__name__)
_cache_lock = Lock()


def _file_signature(stat):
    return ':'.join(map(str, (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)))


def get_video_hash(path, stat, algorithm, calculate_hash):
    """Use the hash for the current file version, or calculate and store it."""
    config_dir = os.environ.get('BAZARR_ROOT')
    if not config_dir:
        return calculate_hash(path)

    database = os.path.join(config_dir, 'video-hashes.sqlite3')
    cache_key = (os.fsencode(os.path.abspath(path)), algorithm)
    signature = _file_signature(stat)

    # Coalesce concurrent misses within Bazarr. SQLite handles concurrent writes
    # from other processes, and the media reads are outside database transactions.
    with _cache_lock:
        try:
            with closing(sqlite3.connect(database, timeout=1)) as connection:
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS video_hashes (
                        path BLOB NOT NULL,
                        algorithm TEXT NOT NULL,
                        signature TEXT NOT NULL,
                        digest TEXT NOT NULL,
                        PRIMARY KEY (path, algorithm)
                    )
                """)
                row = connection.execute(
                    'SELECT digest FROM video_hashes WHERE path = ? AND algorithm = ? AND signature = ?',
                    (*cache_key, signature),
                ).fetchone()
        except sqlite3.Error as error:
            logger.warning('Could not read video hash cache: %s', error)
            return calculate_hash(path)

        if row is not None:
            return row[0]

        digest = calculate_hash(path)
        try:
            if digest is None or _file_signature(os.stat(path)) != signature:
                return digest
        except OSError:
            # The original hash may have succeeded just before the file disappeared.
            return digest

        try:
            with closing(sqlite3.connect(database, timeout=1)) as connection, connection:
                connection.execute("""
                    INSERT INTO video_hashes (path, algorithm, signature, digest) VALUES (?, ?, ?, ?)
                    ON CONFLICT(path, algorithm) DO UPDATE SET
                        signature = excluded.signature, digest = excluded.digest
                """, (*cache_key, signature, digest))
        except sqlite3.Error as error:
            logger.warning('Could not write video hash cache: %s', error)
        return digest
