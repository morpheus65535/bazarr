"""Provider hashes stored alongside the corresponding media record."""
import json
import logging
import os

from sqlalchemy import Text, cast
from sqlalchemy.exc import SQLAlchemyError

from app.database import TableEpisodes, TableMovies, TableSportsEvents, database, select, update
from utilities.path_mappings import path_mappings

logger = logging.getLogger(__name__)


def video_hash_cache(path, media_type, media_id):
    """Resolve a Bazarr media row. Missing or unavailable storage means no cache."""
    if media_id is None:
        return None
    if media_type == 'movie':
        table, pk, file_id = TableMovies, TableMovies.radarrId, TableMovies.movie_file_id
        map_path = path_mappings.path_replace_movie
    elif media_type == 'series':
        table, pk, file_id = TableEpisodes, TableEpisodes.sonarrEpisodeId, TableEpisodes.episode_file_id
        map_path = path_mappings.path_replace
    elif media_type == 'sports':
        table, pk, file_id = TableSportsEvents, TableSportsEvents.id, TableSportsEvents.file_id
        map_path = path_mappings.path_replace_sports
    else:
        return None

    try:
        row = database.execute(select(pk, file_id, table.file_size, table.path)
                               .where(pk == media_id)).first()
    except SQLAlchemyError:
        logger.warning('Unable to look up video hash cache', exc_info=True)
        return None
    if row is None:
        return None
    row_id, identity, size, stored_path = row
    if identity is None or map_path(stored_path) != path:
        return None
    criteria = (pk == row_id, file_id == identity, table.file_size == size, table.path == stored_path)
    return VideoHashCache(table, criteria, identity, size)


class VideoHashCache:
    def __init__(self, table, criteria, identity, size):
        self.table = table
        self.criteria = criteria
        self.identity = identity
        self.size = size

    def _row(self):
        return database.execute(
            select(cast(self.table.video_hashes, Text)).where(*self.criteria)
        ).first()

    def _hashes(self, raw, disk_size):
        # The manager's file_size can differ from the file on disk. The digests
        # belong to the file that was read, so they also follow its size.
        # Older entries were only written when both sizes matched.
        data = json.loads(raw) if raw is not None else None
        if (isinstance(data, dict) and data.get('file_id') == self.identity
                and data.get('file_size') == self.size
                and data.get('disk_size', data.get('file_size')) == disk_size
                and isinstance(data.get('hashes'), dict)):
            return data['hashes']
        return {}

    def __call__(self, path, stat, algorithm, calculate):
        try:
            row = self._row()
            cached = self._hashes(row[0], stat.st_size).get(algorithm) if row is not None else None
        except (SQLAlchemyError, ValueError, TypeError):
            logger.warning('Unable to read video hash cache', exc_info=True)
            return calculate(path)
        if row is None:
            return calculate(path)
        if isinstance(cached, str) and cached:
            return cached

        digest = calculate(path)
        if not digest:
            return digest
        try:
            after = os.stat(path)
            if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
                    stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns):
                return digest
        except OSError:
            return digest
        # Compare-and-swap the whole JSON value so concurrent processes do not
        # overwrite hashes for other algorithms or update a changed media row.
        # At most four distinct algorithms are cached. Allow each concurrent
        # cold miss to win once without discarding another algorithm.
        for _ in range(4):
            try:
                row = self._row()
                if row is None:
                    break
                raw = row[0]
                hashes = self._hashes(raw, stat.st_size)
                hashes[algorithm] = digest
                new = {'file_id': self.identity, 'file_size': self.size, 'disk_size': stat.st_size,
                       'hashes': hashes}
                condition = (self.table.video_hashes.is_(None) if raw is None else
                             cast(self.table.video_hashes, Text) == raw)
                result = database.execute(
                    update(self.table).where(*self.criteria, condition).values(video_hashes=new)
                )
                if result.rowcount:
                    break
            except (SQLAlchemyError, ValueError, TypeError):
                logger.warning('Unable to write video hash cache', exc_info=True)
                break
        return digest
