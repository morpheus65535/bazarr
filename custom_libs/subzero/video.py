# coding=utf-8

from __future__ import absolute_import
import logging
import os

from subliminal_patch import scan_video

logger = logging.getLogger(__name__)


def parse_video(fn, hints, skip_hashing=False, dry_run=False, providers=None, hash_from=None, hash_cache=None):
    logger.debug("Parsing video: %s, hints: %s", os.path.basename(fn), hints)
    return scan_video(fn, hints=hints, dont_use_actual_file=dry_run, providers=providers,
                      skip_hashing=skip_hashing, hash_from=hash_from, hash_cache=hash_cache)
