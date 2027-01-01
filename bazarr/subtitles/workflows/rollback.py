# coding=utf-8
"""Files written by an attempt of a custom workflow, so a failed attempt can be rolled back.

Before its first write, an attempt copies the subtitle files that already exist for the video (next to it and in
the subtitles folder of the settings). Each file the attempt then writes is registered. A rollback restores the
registered files that existed before (they were overwritten) and removes the others. A file the attempt did not
register is never touched: a file recorded during the attempt (a kept translation source) or a file used as it is
(an existing subtitle) stays.
"""

import logging
import os
import shutil
import tempfile
import threading
from collections.abc import Callable

from subtitles.workflows.model import RunContext
from utilities.helper import get_target_folder

#: Extensions of the subtitle files copied before an attempt writes.
_SUBTITLE_EXTENSIONS = ('.srt', '.sub', '.smi', '.txt', '.ssa', '.ass', '.mpl', '.vtt')


#: Last attempt that wrote each subtitle file, so a rollback does not undo the work of a run that wrote it since.
_writers: dict[str, object] = {}
_writers_lock = threading.Lock()


def _claim(path: str, writer: object) -> None:
    """Note the attempt which wrote a file last.

    :param path: local path.
    :param writer: token of the attempt.
    :return: None
    """
    with _writers_lock:
        _writers[normalized(path)] = writer


def _written_by_another(path: str, writer: object) -> bool:
    """Tell whether another attempt wrote a file after this one.

    :param path: local path.
    :param writer: token of the attempt.
    :return: ``True`` if the file is no longer this attempt's to restore or remove.
    """
    with _writers_lock:
        return _writers.get(normalized(path), writer) is not writer


def normalized(path: str) -> str:
    """Return the form of a path used to compare paths.

    :param path: local path.
    :return: the absolute, case-normalised path.
    """
    return os.path.normcase(os.path.abspath(path))


def _restore_or_remove(path: str, backup: str | None) -> None:
    """Put back the content a file had before the attempt, or remove a file the attempt created.

    :param path: file written by the attempt.
    :param backup: copy of the file as it was before the attempt; ``None`` if it did not exist.
    :return: None
    """
    try:
        if backup is not None:
            shutil.copyfile(backup, path)
        elif os.path.lexists(path):
            os.remove(path)
    except OSError:
        logging.exception(f'BAZARR unable to roll back the subtitle file {path}')


class AttemptFiles:
    """The files an attempt wrote, with a copy of those that existed before it."""

    def __init__(self, ctx: RunContext) -> None:
        """Start tracking the files of an attempt. Nothing is copied before :meth:`snapshot`.

        :param ctx: run state, with the path of the video.
        :return: None
        """
        self._ctx = ctx
        self._token = object()
        self._directory: str | None = None
        self._backups: dict[str, str] | None = None
        self._registered: list[str] = []

    def _folders(self) -> list[str]:
        """Return the folders where the subtitles of the video are written.

        :return: the folder of the video, and the subtitles folder of the settings if there is one.
        """
        folders = [os.path.dirname(self._ctx.path)]
        target = get_target_folder(self._ctx.path)
        if target and normalized(target) != normalized(folders[0]):
            folders.append(target)
        return folders

    def snapshot(self) -> None:
        """Copy the subtitle files the video has now, before the attempt writes. Only the first call copies.

        :return: None
        """
        if self._backups is not None:
            return
        self._backups = {}
        stem = os.path.splitext(os.path.basename(self._ctx.path))[0] + '.'
        for folder in self._folders():
            try:
                names = os.listdir(folder)
            except OSError:
                continue
            for name in names:
                path = os.path.join(folder, name)
                if not name.startswith(stem) or not name.lower().endswith(_SUBTITLE_EXTENSIONS) \
                        or not os.path.isfile(path):
                    continue
                if self._directory is None:
                    self._directory = tempfile.mkdtemp(prefix='bazarr_rollback_')
                backup = os.path.join(self._directory, str(len(self._backups)))
                try:
                    shutil.copyfile(path, backup)
                except OSError:
                    logging.exception(f'BAZARR unable to copy {path} before writing subtitles')
                    continue
                self._backups[normalized(path)] = backup

    def existed(self, path: str) -> bool:
        """Tell whether a file existed when the snapshot was taken.

        :param path: local path.
        :return: ``True`` if a copy of it was made.
        """
        return self._backups is not None and normalized(path) in self._backups

    def register(self, path: str | None) -> None:
        """Note a file written by the attempt.

        :param path: local path; ``None`` is ignored.
        :return: None
        """
        if not path:
            return
        _claim(path, self._token)
        if normalized(path) not in {normalized(item) for item in self._registered}:
            self._registered.append(path)

    def unregister(self, path: str) -> None:
        """Stop tracking a file: a rollback leaves it alone (it was recorded).

        :param path: local path.
        :return: None
        """
        key = normalized(path)
        self._registered = [item for item in self._registered if normalized(item) != key]

    def detach(self, path: str) -> Callable[[], None]:
        """Stop tracking a file and return what removes it later, restoring the file it overwrote if any.

        Used for a translation source that is not kept: it is removed when the run ends, once the other wanted
        languages could reuse it.

        :param path: local path.
        :return: the removal; it does nothing for a file recorded during the run (``ctx.recorded_paths``).
        """
        self.unregister(path)
        backup = self._backups.pop(normalized(path), None) if self._backups is not None else None
        if backup is not None:
            handle, moved = tempfile.mkstemp(prefix='bazarr_rollback_')
            os.close(handle)
            shutil.move(backup, moved)
            backup = moved
        ctx = self._ctx
        token = self._token

        def _remove() -> None:
            """Remove the source, or put back the file it replaced, unless it was recorded meanwhile.

            :return: None
            """
            try:
                if normalized(path) not in ctx.recorded_paths and not _written_by_another(path, token):
                    _restore_or_remove(path, backup)
            finally:
                if backup is not None:
                    try:
                        os.remove(backup)
                    except OSError:
                        pass

        return _remove

    def rollback(self) -> None:
        """Restore the files the attempt overwrote and remove those it created, last written first.

        :return: None
        """
        for path in reversed(self._registered):
            if _written_by_another(path, self._token):
                logging.debug(f'BAZARR not rolling back {path}: it was written again since')
                continue
            backup = self._backups.get(normalized(path)) if self._backups is not None else None
            logging.debug(f'BAZARR rolling back the subtitle file {path}')
            _restore_or_remove(path, backup)
        self._registered = []

    def commit(self) -> None:
        """Keep every registered file: the result was obtained.

        :return: None
        """
        self._registered = []

    def close(self) -> None:
        """Remove the copies.

        :return: None
        """
        if self._directory is not None:
            shutil.rmtree(self._directory, ignore_errors=True)
            self._directory = None
