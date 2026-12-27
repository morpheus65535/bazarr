# coding=utf-8

import os
import platform
import logging
import requests
import json
import hashlib
import shutil
import tempfile
import threading
from typing import TypedDict

from whichcraft import which
from dogpile.cache import make_region

region = make_region().configure('dogpile.cache.memory')


class BinaryNotFound(Exception):
    pass


class BinaryDescriptor(TypedDict):
    system: str
    machine: str
    directory: str
    name: str
    checksum: str
    url: str


# Seconds allowed for connecting to the server and for each read while downloading a binary
BINARY_DOWNLOAD_TIMEOUT = 60
BINARY_DOWNLOAD_CHUNK_SIZE = 64 * 1024


def _compute_md5(fname: str) -> str:
    """
    Compute the MD5 hexadecimal digest of a file identified by its path.
    The file is opened in binary mode and read in chunks of 4096 bytes so
    that large files can be hashed without loading them entirely into
    memory. Unlike ``_md5``, the result is never cached.

    :param fname: Path to the file whose MD5 digest should be computed.
    :return: Hexadecimal string representation of the MD5 digest of the
        file contents.
    :raises FileNotFoundError: If the file at the given path does not
        exist.
    :raises PermissionError: If the file cannot be opened for reading due
        to insufficient permissions.
    :raises OSError: If any other I/O error occurs while opening or
        reading the file.
    """
    hash_md5 = hashlib.md5()
    with open(fname, "rb") as f:
        for chunk in iter(lambda: f.read(4096), b""):
            hash_md5.update(chunk)
    return hash_md5.hexdigest()


# Digests of files already hashed, keyed by path. Each entry stores the size and modification time
# the digest was computed from, so a replaced file is hashed again without any explicit invalidation.
_md5_cache: dict[str, tuple[int, int, str]] = {}
_md5_cache_lock = threading.Lock()


def _md5(fname: str) -> str:
    """
    Return the MD5 hexadecimal digest of a file, reusing the previous result while the file is unchanged.

    The file's size and modification time are read before hashing and compared with the
    values stored with the cached digest. If they differ, the file is hashed again with
    ``_compute_md5``. Because the file's metadata is taken before its content is read, a file
    modified while being hashed is hashed again on the next call.

    :param fname: Path to the file whose MD5 digest should be computed.
    :return: Hexadecimal string representation of the MD5 digest of the
        file contents.
    :raises FileNotFoundError: If the file at the given path does not
        exist.
    :raises PermissionError: If the file cannot be opened for reading due
        to insufficient permissions.
    :raises OSError: If any other I/O error occurs while opening or
        reading the file.
    """
    file_stat = os.stat(fname)
    with _md5_cache_lock:
        cached = _md5_cache.get(fname)
    if cached and cached[0] == file_stat.st_size and cached[1] == file_stat.st_mtime_ns:
        return cached[2]

    digest = _compute_md5(fname)
    with _md5_cache_lock:
        _md5_cache[fname] = (file_stat.st_size, file_stat.st_mtime_ns, digest)
    return digest


@region.cache_on_arguments()
def _get_binaries_from_json() -> list[BinaryDescriptor]:
    """
    Load and return the list of binary descriptors stored in the bundled
    ``binaries.json`` file located next to this module.

    The file path is resolved relative to the directory of the current module,
    opened, and its JSON content is parsed into a list of binary descriptors.
    The result is cached on its arguments by the configured cache region, so
    subsequent calls return the cached value without re-reading the file. If
    the file cannot be accessed, the error is logged and an empty list is
    returned instead of propagating the exception.

    :return: The parsed list of binary descriptors read from ``binaries.json``,
        or an empty list if the file could not be accessed.

    """
    try:
        binaries_json_file = os.path.realpath(os.path.join(os.path.dirname(__file__), 'binaries.json'))
        with open(binaries_json_file) as json_file:
            binaries_json = json.load(json_file)
    except OSError:
        logging.exception('BAZARR cannot access binaries.json')
        return []
    else:
        return binaries_json


def _download_binary(url: str, destination: str, expected_md5: str, make_executable: bool) -> None:
    """
    Download a binary and install it at ``destination`` only if its content is verified.

    The response body is streamed into a temporary file created next to ``destination``, so
    the destination is never left partially written. The HTTP status is checked before any
    byte is saved, and the MD5 digest of the downloaded file must match ``expected_md5``.
    Only then is the file given execute permission (when requested) and moved over
    ``destination`` with ``shutil.move``. The temporary file is removed on any failure.

    On POSIX systems ``shutil.move`` renames the file over the destination, which is atomic
    because both paths are in the same directory. On Windows, if the destination already
    exists, ``shutil.move`` falls back to copying the file, which is not atomic.

    :param url: URL the binary is downloaded from.
    :param destination: Absolute path where the verified binary is installed. Its directory
        must already exist.
    :param expected_md5: Expected hexadecimal MD5 digest of the binary, from ``binaries.json``.
    :param make_executable: Whether to add execute permission to the installed file.
    :return: None. The binary is installed at ``destination`` when the function returns.
    :raises requests.HTTPError: If the server answers with an HTTP error status.
    :raises requests.RequestException: If the connection fails or times out.
    :raises ValueError: If the downloaded content does not match ``expected_md5``.
    :raises OSError: If the temporary file cannot be written or moved into place.
    """
    file_descriptor, temp_path = tempfile.mkstemp(dir=os.path.dirname(destination),
                                                  prefix=f'{os.path.basename(destination)}.', suffix='.part')
    os.close(file_descriptor)
    try:
        with requests.get(url, stream=True, timeout=BINARY_DOWNLOAD_TIMEOUT) as response:
            response.raise_for_status()
            with open(temp_path, 'wb') as temp_file:
                for chunk in response.iter_content(chunk_size=BINARY_DOWNLOAD_CHUNK_SIZE):
                    temp_file.write(chunk)

        downloaded_md5 = _compute_md5(temp_path)
        if downloaded_md5 != expected_md5:
            raise ValueError(f'checksum mismatch for {url}: expected {expected_md5}, got {downloaded_md5}')

        if make_executable:
            logging.debug(f'BAZARR adding execute permission on {temp_path}')
            os.chmod(temp_path, 0o755)
        shutil.move(temp_path, destination)
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)


def get_binary(name: str) -> str:
    """
    Locate an executable binary by name, downloading it if necessary.

    The function first checks whether the requested binary is available on
    the system ``PATH``. If it is found there, its path is returned
    immediately. Otherwise, the function searches the bundled ``bin``
    directory of the application, resolving the proper subdirectory based
    on the current operating system and machine architecture. Platform
    specific adjustments are applied: on Windows the architecture is forced
    to ``i386`` and the ``.exe`` suffix is appended, while on macOS the
    system name is mapped to ``MacOSX``. The ``ffprobe`` binary is looked up
    inside the ``ffmpeg`` directory.

    The expected binary is then matched against the entries described in
    the ``binaries.json`` manifest. If a matching entry exists and the local
    file is present with a matching MD5 checksum, its path is returned.
    Otherwise the binary is downloaded from the URL declared in the
    manifest, saved to the expected location and, on non-Windows systems,
    given execute permission before its path is returned.

    :param name: Name of the binary to locate, without any platform
        specific extension.
    :return: Absolute path to the located, verified or freshly downloaded
        binary.
    :raises BinaryNotFound: If no matching entry exists in the
        ``binaries.json`` manifest, or if the binary could not be
        downloaded or written to its destination.
    """
    installed_exe = which(name)

    if installed_exe and os.path.isfile(installed_exe):
        logging.debug(f'BAZARR returning this binary: {installed_exe}')
        return installed_exe
    else:
        logging.debug('BAZARR binary not found in path, searching for it...')
        binaries_dir = os.path.realpath(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), 'bin'))
        system = platform.system()
        machine = platform.machine()
        dir_name = name

        # deals with exceptions
        if platform.system() == "Windows":  # Windows
            machine = "i386"
            name = "%s.exe" % name
        elif platform.system() == "Darwin":  # MacOSX
            system = 'MacOSX'
        if name in ['ffprobe', 'ffprobe.exe']:
            dir_name = 'ffmpeg'

        exe_dir = os.path.abspath(os.path.join(binaries_dir, system, machine, dir_name))
        exe = os.path.abspath(os.path.join(exe_dir, name))

        binaries_json = _get_binaries_from_json()
        binary = next((item for item in binaries_json if item['system'] == system and item['machine'] == machine and
                       item['directory'] == dir_name and item['name'] == name), None)
        if not binary:
            logging.debug('BAZARR binary not found in binaries.json')
            raise BinaryNotFound
        else:
            logging.debug(f'BAZARR found this in binaries.json: {binary}')

        if os.path.isfile(exe) and _md5(exe) == binary['checksum']:
            logging.debug(f'BAZARR returning this existing and up-to-date binary: {exe}')
            return exe
        else:
            try:
                logging.debug(f'BAZARR creating directory tree for {exe_dir}')
                os.makedirs(exe_dir, exist_ok=True)
                logging.debug(f'BAZARR downloading {name} from {binary["url"]}')
                _download_binary(binary['url'], exe, binary['checksum'], make_executable=system != 'Windows')
            except Exception:
                logging.exception(f'BAZARR unable to download {name} to {exe_dir}')
                raise BinaryNotFound
            else:
                logging.debug(f'BAZARR returning this new binary: {exe}')
                return exe
