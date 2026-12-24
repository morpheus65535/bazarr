# coding=utf-8

import os
import platform
import logging

from flask_restx import Resource, Namespace
from tzlocal import get_localzone_name

from radarr.info import get_radarr_info
from sonarr.info import get_sonarr_info
from sportarr.info import get_sportarr_info
from app.config import settings
from app.get_args import args
from app.oidc import _insecure_transport_enabled
from init import startTime

from ..utils import authenticate

api_ns_system_status = Namespace('System Status', description='List environment information and versions')


@api_ns_system_status.route('system/status')
class SystemStatus(Resource):
    @authenticate
    @api_ns_system_status.response(200, "Success")
    @api_ns_system_status.response(401, 'Not Authenticated')
    def get(self):
        """Return environment information and versions"""
        package_version = ''
        if 'BAZARR_PACKAGE_VERSION' in os.environ:
            package_version = os.environ['BAZARR_PACKAGE_VERSION']
        if 'BAZARR_PACKAGE_AUTHOR' in os.environ and os.environ['BAZARR_PACKAGE_AUTHOR'] != '':
            package_version = f'{package_version} by {os.environ["BAZARR_PACKAGE_AUTHOR"]}'

        try:
            timezone = get_localzone_name() or "Undefined"
        except Exception:
            timezone = "Exception while getting time zone name."
            logging.exception("BAZARR is unable to get configured time zone name.")

        system_status = {}
        system_status.update({'bazarr_version': os.environ["BAZARR_VERSION"]})
        system_status.update({'package_version': package_version})
        system_status.update({'sonarr_version': get_sonarr_info.version()})
        system_status.update({'radarr_version': get_radarr_info.version()})
        # The frontend hides an empty Sportarr version. A cached version can
        # outlive the integration, so send nothing while it is off.
        system_status.update({'sportarr_version': get_sportarr_info.version() if settings.general.use_sportarr
                              else ''})
        system_status.update({'operating_system': platform.platform()})
        system_status.update({'python_version': platform.python_version()})
        system_status.update({'database_engine': os.environ['BAZARR_DB_ENGINE_VERSION']})
        system_status.update({'database_migration': os.environ['BAZARR_DB_MIGRATION_VERSION']})
        system_status.update({'bazarr_directory': os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.dirname(__file__))))})
        system_status.update({'bazarr_config_directory': args.config_dir})
        system_status.update({'start_time': startTime})
        system_status.update({'timezone': timezone})
        system_status.update({'cpu_cores': os.cpu_count()})
        system_status.update({'oidc_insecure_transport': _insecure_transport_enabled()})

        return {'data': system_status}
