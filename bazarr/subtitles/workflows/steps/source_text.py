# coding=utf-8
"""Read the subtitle files used as translation sources, whatever their encoding.

The translators read UTF-8 only, while a file the user added can use any encoding, or hold no text at all.
"""

import logging
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager

import pysubs2
from subliminal_patch.subtitle import Subtitle
from subzero.language import Language


def read_text(path: str, language: Language) -> str | None:
    """Decode a subtitle file and check that it holds subtitles a translator can read.

    :param path: path of the subtitle file.
    :param language: language of the file, which tells the likely encodings.
    :return: the text, or ``None`` if the file cannot be read, decoded or parsed.
    """
    try:
        with open(path, "rb") as stream:
            content = stream.read()
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            subtitle = Subtitle(language)
            subtitle.content = content
            text = content.decode(subtitle.guess_encoding())
        return text if len(pysubs2.SSAFile.from_string(text)) else None
    except Exception:
        logging.debug(f"BAZARR unable to read this subtitle file: {path}", exc_info=True)
        return None


def _is_utf8(path: str) -> bool:
    """Tell whether a file can be given to a translator as it is.

    :param path: path of the file.
    :return: ``True`` for a UTF-8 file, and for one that cannot be opened, which the translator reports.
    """
    try:
        with open(path, "rb") as stream:
            stream.read().decode("utf-8")
    except UnicodeDecodeError:
        return False
    except OSError:
        pass
    return True


@contextmanager
def utf8_source(path: str, language: Language) -> Iterator[str]:
    """Give a UTF-8 version of a translation source. The file itself is never changed.

    :param path: path of the subtitle file.
    :param language: language of the file.
    :return: ``path``, or the path of a temporary UTF-8 copy with the same name, removed on exit.
    """
    text = None if _is_utf8(path) else read_text(path, language)
    if text is None:
        yield path
        return
    with tempfile.TemporaryDirectory(prefix="bazarr_utf8_", ignore_cleanup_errors=True) as directory:
        copy = os.path.join(directory, os.path.basename(path))
        with open(copy, "w", encoding="utf-8", newline="") as stream:
            stream.write(text)
        yield copy
