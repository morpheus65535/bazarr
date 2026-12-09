# coding=utf-8
# fmt: off

import os
import logging
import subprocess
import shlex

from locale import getpreferredencoding


def postprocessing(args, path, env=None):
    try:
        encoding = getpreferredencoding()
        if os.name == 'nt':
            from ctypes import windll
            code_page = windll.kernel32.GetConsoleOutputCP()
            encoding = f"cp{code_page}"

        popen_kwargs = {
            'shell': False,
            'stdout': subprocess.PIPE,
            'stderr': subprocess.PIPE,
            'encoding': encoding,
        }
        if env is not None:
            proc_env = os.environ.copy()
            proc_env.update({str(k): str(v) for k, v in env.items()})
            popen_kwargs['env'] = proc_env

        # Use shell=False to avoid CWE-78 OS command injection via shell metacharacters.
        process = subprocess.Popen(args, **popen_kwargs)

        # wait for the process to terminate
        out, err = process.communicate()

        out = out.replace('\n', ' ').replace('\r', ' ')

    except Exception as e:
        logging.error(f'BAZARR Post-processing failed for file {path}: {str(e)}', exc_info=True)
    else:
        if err:
            parsed_err = err.replace('\n', ' ').replace('\r', ' ')
            logging.error(f'BAZARR Post-processing result for file {path}: {parsed_err}')
        elif out == "":
            logging.info(
                f'BAZARR Post-processing result for file {path}: Nothing returned from command execution')
        else:
            logging.info(f'BAZARR Post-processing result for file {path}: {out}')
