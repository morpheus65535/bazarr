# coding=utf-8
# fmt: off

import os
import logging
import subprocess
import shlex

from locale import getpreferredencoding


def postprocessing(args: list[str] | str, path: str) -> bool:
    """
    Run the custom post-processing command and log its outcome.

    Success is decided by the exit code only: output written to stderr is
    logged as an error but does not make a command with exit code 0 fail.

    :param args: Command to execute, usually the argument list built by
        ``pp_replace``.
    :param path: Path to the media file, used in log messages.
    :return: ``True`` if the command exited with code 0, ``False`` if it exited
        with another code, was terminated by a signal or could not be run.
    """
    try:
        encoding = getpreferredencoding()
        if os.name == 'nt':
            from ctypes import windll
            code_page = windll.kernel32.GetConsoleOutputCP()
            encoding = f"cp{code_page}"

        # Use shell=False to avoid CWE-78 OS command injection via shell metacharacters.
        process = subprocess.Popen(args, shell=False, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, encoding=encoding)

        # wait for the process to terminate
        out, err = process.communicate()

        out = out.replace('\n', ' ').replace('\r', ' ')

    except Exception as e:
        logging.error(f'BAZARR Post-processing failed for file {path}: {str(e)}', exc_info=True)
        return False
    else:
        if err:
            parsed_err = err.replace('\n', ' ').replace('\r', ' ')
            logging.error(f'BAZARR Post-processing result for file {path}: {parsed_err}')
        elif out == "":
            logging.info(
                f'BAZARR Post-processing result for file {path}: Nothing returned from command execution')
        else:
            logging.info(f'BAZARR Post-processing result for file {path}: {out}')

        return process.returncode == 0
