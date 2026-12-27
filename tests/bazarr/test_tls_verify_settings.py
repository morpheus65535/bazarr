# -*- coding: utf-8 -*-
"""
Tests for the per-service certificate verification settings.

Each integration has a verify_ssl setting that controls whether its HTTPS certificate is checked.
The image proxy and the Jellyfin client follow that setting, and a source scan makes sure no
integration call hardcodes verify=False again.
"""
import re
from pathlib import Path
from unittest.mock import MagicMock, patch

from flask import Flask

from bazarr.app.ui import _proxy_image
from bazarr.jellyfin.client import JellyfinClient

BAZARR_DIR = Path(__file__).resolve().parents[2] / 'bazarr'
# The generic connection test route in app/ui.py accepts any URL the user types, so it keeps verify=False.
ALLOWED_VERIFY_FALSE_FILES = {'app/ui.py': 1}
VERIFY_FALSE = re.compile(r'(?<!\w)verify\s*=\s*False')


def _image_response():
    response = MagicMock()
    response.status_code = 200
    response.headers = {'content-type': 'image/jpeg'}
    response.iter_content.return_value = iter([b'image-bytes'])
    return response


def test_proxy_image_passes_verify_ssl_to_requests():
    app = Flask(__name__)
    with app.test_request_context():
        with patch('bazarr.app.ui.requests.get', return_value=_image_response()) as get:
            _proxy_image('https://sonarr.local/MediaCover/1/poster.jpg?apikey=key', verify_ssl=True)

    assert get.call_args.kwargs['verify'] is True


def test_proxy_image_does_not_verify_when_setting_is_off():
    app = Flask(__name__)
    with app.test_request_context():
        with patch('bazarr.app.ui.requests.get', return_value=_image_response()) as get:
            _proxy_image('https://sonarr.local/MediaCover/1/poster.jpg?apikey=key', verify_ssl=False)

    assert get.call_args.kwargs['verify'] is False


def test_jellyfin_client_verification_follows_argument():
    assert JellyfinClient('http://jellyfin:8096', 'key').session.verify is False
    assert JellyfinClient('https://jellyfin.local', 'key', verify_ssl=True).session.verify is True


def test_no_hardcoded_verify_false_outside_allowed_files():
    found = {}
    for path in BAZARR_DIR.rglob('*.py'):
        matches = VERIFY_FALSE.findall(path.read_text(encoding='utf-8'))
        if matches:
            found[str(path.relative_to(BAZARR_DIR))] = len(matches)

    assert found == ALLOWED_VERIFY_FALSE_FILES
