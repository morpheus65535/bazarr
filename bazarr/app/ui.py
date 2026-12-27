# coding=utf-8

import os
import requests
import mimetypes

from pathlib import Path
from flask import request, abort, render_template, Response, send_file, stream_with_context, Blueprint, redirect, current_app
from functools import wraps
from typing import Any, Callable
from urllib.parse import unquote, urlparse, urljoin

from constants import HEADERS
from literals import FILE_LOG
from sonarr.info import url_api_sonarr
from radarr.info import url_api_radarr
from utilities.helper import check_credentials
from utilities.central import get_log_file_path

from .config import settings, base_url
from .database import database, System, select
from .form_sessions import is_form_session_active
from .host_check import effective_allowed_hosts, is_allowed_host
from .oidc import is_oidc_session_active
from .get_args import args

frontend_build_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), 'frontend', 'build')

ui_bp = Blueprint('ui', __name__,
                  template_folder=frontend_build_path,
                  static_folder=os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), 'frontend',
                                             'build', 'assets'),
                  static_url_path='/assets')

if os.path.exists(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), 'frontend', 'build',
                               'images')):
    static_directory = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), 'frontend', 'build',
                                    'images')
else:
    static_directory = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), 'frontend', 'public',
                                    'images')
static_bp = Blueprint('images', __name__, static_folder=static_directory, static_url_path='/images')

ui_bp.register_blueprint(static_bp)

mimetypes.add_type('application/javascript', '.js')
mimetypes.add_type('text/css', '.css')
mimetypes.add_type('font/woff2', '.woff2')
mimetypes.add_type('image/svg+xml', '.svg')
mimetypes.add_type('image/png', '.png')
mimetypes.add_type('image/x-icon', '.ico')
mimetypes.add_type('application/manifest+json', '.webmanifest')

pwa_assets = ['registerSW.js', 'manifest.webmanifest', 'sw.js']


def check_login(actual_method):
    @wraps(actual_method)
    def wrapper(*args, **kwargs):
        if settings.auth.type == 'basic':
            auth = request.authorization
            if not (auth and
                    check_credentials(request.authorization.username, request.authorization.password, request)):
                return ('Unauthorized', 401, {
                    'WWW-Authenticate': 'Basic realm="Login Required"'
                })
        elif settings.auth.type == 'form':
            if not is_form_session_active():
                return abort(401)
        elif settings.auth.type == 'oidc':
            if not is_oidc_session_active():
                return abort(401)
        return actual_method(*args, **kwargs)
    return wrapper


def is_cross_site_request() -> bool:
    """Return whether the current request was initiated from a site other than Bazarr's own origin.

    ``Sec-Fetch-Site`` is sent by all current browsers on navigations and subresource requests and is trusted
    first. When it is absent, the ``Origin`` header is compared with the request host, and also accepted when its
    host name is in ``general.allowed_hosts``, so reverse proxies that rewrite the Host header keep working. Requests
    carrying neither header, such as scripts and API clients, are not treated as cross-site.

    :return: True if the request should be refused as cross-site, False otherwise.
    :rtype: bool
    """
    fetch_site = request.headers.get('Sec-Fetch-Site')
    if fetch_site is not None:
        return fetch_site.lower() not in ('same-origin', 'none')
    origin = request.headers.get('Origin')
    if origin is None:
        return False
    origin_host = urlparse(origin).netloc
    if not origin_host:
        return True
    if origin_host == request.host:
        return False
    allowed = effective_allowed_hosts(settings.general.allowed_hosts, settings.general.ip)
    return not (allowed and is_allowed_host(origin_host, allowed))


def reject_cross_site(actual_method: Callable[..., Any]) -> Callable[..., Any]:
    """Refuse the decorated view with HTTP 403 when the request originates from another site.

    :param actual_method: The view function to protect.
    :type actual_method: Callable[..., Any]
    :return: The wrapped view function.
    :rtype: Callable[..., Any]
    """
    @wraps(actual_method)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if is_cross_site_request():
            return 'Forbidden', 403
        return actual_method(*args, **kwargs)
    return wrapper


@ui_bp.route('/', defaults={'path': ''})
@ui_bp.route('/<path:path>')
def catch_all(path):
    if path.startswith('login') and settings.auth.type not in ['basic', 'form', 'oidc']:
        # login page has been accessed when no authentication is enabled
        return redirect(base_url or "/", code=302)

    # PWA Assets are returned from frontend root folder
    if path in pwa_assets or path.startswith('workbox-'):
        fullpath = os.path.realpath(os.path.join(frontend_build_path, path))
        if not Path(fullpath).is_relative_to(os.path.realpath(frontend_build_path)):
            return '', 404
        return send_file(fullpath)

    auth = True
    if settings.auth.type == 'basic':
        auth = request.authorization
        if not (auth and check_credentials(request.authorization.username, request.authorization.password, request,
                                           log_success=False)):
            return ('Unauthorized', 401, {
                'WWW-Authenticate': 'Basic realm="Login Required"'
            })
    elif settings.auth.type == 'form':
        if not is_form_session_active():
            auth = False
    elif settings.auth.type == 'oidc':
        auth = is_oidc_session_active()

    try:
        updated = database.scalar(select(System.updated))
    except Exception:
        updated = '0'

    try:
        configured = database.scalar(select(System.configured))
    except Exception:
        configured = '0'

    inject = dict()

    if not path.startswith('api/'):
        inject["baseUrl"] = base_url
        inject["canUpdate"] = not args.no_update
        inject["hasUpdate"] = updated != '0'
        inject["isConfigured"] = configured != '0'
        inject["authType"] = settings.auth.type

        if auth:
            inject["apiKey"] = settings.auth.apikey

    template_url = base_url
    if not template_url.endswith("/"):
        template_url += "/"

    response = current_app.make_response(render_template("index.html", BAZARR_SERVER_INJECT=inject,
                                                         baseUrl=template_url))
    response.headers['Cache-Control'] = 'no-store'
    return response


@ui_bp.route('/' + FILE_LOG)
@check_login
def download_log():
    return send_file(get_log_file_path(), max_age=0, as_attachment=True)


# Posters rarely change and every image request is proxied to Sonarr/Radarr.
# Let the browser cache them to avoid re-proxying a whole grid of posters on
# every page load.
_IMAGE_CACHE_MAX_AGE = 86400


def _proxy_image(url_image, verify_ssl: bool):
    """Stream an image from Sonarr/Radarr back to the client with caching headers.

    :param url_image: the Sonarr/Radarr MediaCover URL to proxy, apikey included
    :param verify_ssl: whether to verify the certificate of the Sonarr/Radarr instance
    :returns: the proxied image response, or an empty 404 if unavailable
    """
    try:
        req = requests.get(url_image, stream=True, timeout=15, verify=verify_ssl, headers=HEADERS)
    except requests.RequestException:
        return '', 404
    else:
        if req.status_code != 200:
            return '', 404
        return Response(stream_with_context(req.iter_content(2048)),
                        content_type=req.headers['content-type'],
                        headers={'Cache-Control': f'private, max-age={_IMAGE_CACHE_MAX_AGE}'})


@ui_bp.route('/images/series/<path:url>', methods=['GET'])
@check_login
def series_images(url):
    apikey = settings.sonarr.apikey
    baseUrl = settings.sonarr.base_url
    sonarr_api_base = url_api_sonarr()

    # Validate that the URL is relative and doesn't contain suspicious patterns
    if url.startswith(('http://', 'https://', '//', 'file://')):
        return '', 404

    # Construct the full URL
    url_image = urljoin(sonarr_api_base, url.lstrip(baseUrl))

    # Verify the final URL is within the expected domain
    parsed_url = urlparse(url_image)
    parsed_base = urlparse(sonarr_api_base)

    if parsed_url.netloc != parsed_base.netloc:
        return '', 404

    # Add API key
    separator = '&' if '?' in url_image else '?'
    url_image = f'{url_image}{separator}apikey={apikey}'.replace('poster-250', 'poster-500')

    return _proxy_image(url_image, verify_ssl=settings.sonarr.verify_ssl)


@ui_bp.route('/images/movies/<path:url>', methods=['GET'])
@check_login
def movies_images(url):
    apikey = settings.radarr.apikey
    baseUrl = settings.radarr.base_url
    radarr_api_base = url_api_radarr()

    # Validate that the URL is relative and doesn't contain suspicious patterns
    if url.startswith(('http://', 'https://', '//', 'file://')):
        return '', 404

    # Construct the full URL
    url_image = urljoin(radarr_api_base, url.lstrip(baseUrl))

    # Verify the final URL is within the expected domain
    parsed_url = urlparse(url_image)
    parsed_base = urlparse(radarr_api_base)

    if parsed_url.netloc != parsed_base.netloc:
        return '', 404

    # Add API key
    separator = '&' if '?' in url_image else '?'
    url_image = f'{url_image}{separator}apikey={apikey}'

    return _proxy_image(url_image, verify_ssl=settings.radarr.verify_ssl)


@ui_bp.route('/system/backup/download/<path:filename>', methods=['GET'])
@check_login
def backup_download(filename):
    backup_folder = os.path.realpath(settings.backup.folder)
    # realpath resolves symlinks so a link inside backup folder can't point to files elsewhere
    fullpath = os.path.realpath(os.path.join(backup_folder, filename))
    # Only allow files directly inside backup folder to prevent path traversal
    if os.path.dirname(fullpath) != backup_folder or not os.path.isfile(fullpath):
        return '', 404
    else:
        return send_file(fullpath, max_age=0, as_attachment=True)


@ui_bp.route('/api/swaggerui/static/<path:filename>', methods=['GET'])
def swaggerui_static(filename):
    basepath = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), 'libs', 'flask_restx',
                            'static')
    fullpath = os.path.realpath(os.path.join(basepath, filename))
    if not Path(fullpath).is_relative_to(os.path.realpath(basepath)):
        return '', 404
    else:
        return send_file(fullpath)


@ui_bp.route('/test', methods=['GET'])
@ui_bp.route('/test/<protocol>/<path:url>', methods=['GET'])
@check_login
@reject_cross_site
def proxy(protocol, url):
    if protocol.lower() not in ['http', 'https']:
        return dict(status=False, error='Unsupported protocol', code=0)
    url = f'{protocol}://{unquote(url)}'
    params = request.args
    try:
        result = requests.get(url, params, allow_redirects=False, verify=False, timeout=5, headers=HEADERS)
    except Exception as e:
        return dict(status=False, error=repr(e))
    else:
        if result.status_code == 200:
            try:
                version = result.json()['version']
                return dict(status=True, version=version, code=result.status_code)
            except Exception:
                return dict(status=False, error='Error Occurred. Check your settings.', code=result.status_code)
        elif result.status_code == 401:
            return dict(status=False, error='Access Denied. Check API key.', code=result.status_code)
        elif result.status_code == 404:
            return dict(status=False, error='Cannot get version. Maybe unsupported legacy API call?',
                        code=result.status_code)
        elif 300 <= result.status_code <= 399:
            return dict(status=False, error='Wrong URL Base.', code=result.status_code)
        else:
            return dict(status=False, error=result.raise_for_status(), code=result.status_code)
