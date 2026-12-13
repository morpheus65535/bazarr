# coding=utf-8

"""
Waitress server factory.

Waitress is started with its own proxy header handling disabled. Trusted proxies, which may be IP addresses or CIDR
networks, are handled by :mod:`app.proxy_headers`, because Waitress only matches a single exact address.
"""

from flask import Flask
from waitress.server import BaseWSGIServer, create_server


def create_web_server(app: Flask, host: str, port: int) -> BaseWSGIServer:
    """
    Create the Waitress server for the application.

    :param app: WSGI application to serve.
    :param host: Address to bind to.
    :param port: TCP port to bind to, ``0`` selects a free port.
    :returns: The Waitress server, not yet running.
    """
    return create_server(app,
                         host=host,
                         port=port,
                         threads=100,
                         clear_untrusted_proxy_headers=False)
