"""Provider hashes stored alongside the corresponding media record."""
import json
import logging
import os

from sqlalchemy import Text, cast, select, update
from sqlalchemy.exc import SQLAlchemyError

from app.database import TableEpisodes, TableMovies, TableSportsEvents, session_factory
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
        with session_factory() as session:
            row = session.execute(select(pk, file_id, table.file_size, table.path)
                                  .where(pk == media_id)).first()
    except SQLAlchemyError:
        logger.warning('Unable to look up video hash cache', exc_info=True)
        return None
    if row is None or row[1] is None or row[2] is None or map_path(row[3]) != path:
        return None
    return VideoHashCache(table, pk, file_id, row[0], row[1], row[2], row[3])


class VideoHashCache:
    def __init__(self, table, pk, file_id, row_id, identity, size, path):
        self.table, self.pk, self.file_id = table, pk, file_id
        self.row_id, self.identity, self.size, self.path = row_id, identity, size, path

    def _row(self):
        with session_factory() as session:
            return session.execute(
                select(cast(self.table.video_hashes, Text)).where(
                    self.pk == self.row_id, self.file_id == self.identity,
                    self.table.file_size == self.size, self.table.path == self.path,
                )
            ).first()

    def __call__(self, path, stat, algorithm, calculate):
        if stat.st_size != self.size:
            return calculate(path)
        try:
            row = self._row()
            if row is None:
                return calculate(path)
            previous = json.loads(row[0]) if row[0] is not None else None
            valid = (isinstance(previous, dict) and previous.get('file_id') == self.identity
                     and previous.get('file_size') == self.size and isinstance(previous.get('hashes'), dict))
            if valid and isinstance(previous['hashes'].get(algorithm), str):
                return previous['hashes'][algorithm]
        except (SQLAlchemyError, ValueError, TypeError):
            logger.warning('Unable to read video hash cache', exc_info=True)
            return calculate(path)

        digest = calculate(path)
        if digest is None:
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
                previous = json.loads(raw) if raw is not None else None
                valid = (isinstance(previous, dict) and previous.get('file_id') == self.identity
                         and previous.get('file_size') == self.size and isinstance(previous.get('hashes'), dict))
                hashes = dict(previous['hashes']) if valid else {}
                hashes[algorithm] = digest
                new = {'file_id': self.identity, 'file_size': self.size, 'hashes': hashes}
                condition = (self.table.video_hashes.is_(None) if raw is None else
                             cast(self.table.video_hashes, Text) == raw)
                with session_factory() as session:
                    result = session.execute(update(self.table).where(
                        self.pk == self.row_id, self.file_id == self.identity,
                        self.table.file_size == self.size, self.table.path == self.path, condition,
                    ).values(video_hashes=new))
                    if result.rowcount:
                        break
            except (SQLAlchemyError, ValueError, TypeError):
                logger.warning('Unable to write video hash cache', exc_info=True)
                break
        return digest
