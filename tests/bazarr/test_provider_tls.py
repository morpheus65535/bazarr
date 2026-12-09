import ssl
from io import BytesIO

import pytest

from subliminal_patch.http import RetryingCFSession


def supported_groups(context):
    outgoing = ssl.MemoryBIO()
    client = context.wrap_bio(ssl.MemoryBIO(), outgoing, server_hostname="provider.example")
    with pytest.raises(ssl.SSLWantReadError):
        client.do_handshake()

    # Read the supported_groups extension from the first TLS ClientHello (RFC 8446).
    hello = BytesIO(outgoing.read())
    hello.seek(5 + 4 + 2 + 32)  # Record and handshake headers, legacy version and random.

    def vector(stream, length_bytes):
        size = int.from_bytes(stream.read(length_bytes), "big")
        return stream.read(size)

    vector(hello, 1)  # Session ID
    vector(hello, 2)  # Cipher suites
    vector(hello, 1)  # Compression methods
    extensions = BytesIO(vector(hello, 2))
    while extension_type := extensions.read(2):
        data = vector(extensions, 2)
        if extension_type == b"\x00\x0a":
            return vector(BytesIO(data), 2)
    pytest.fail("ClientHello has no supported_groups extension")


def test_provider_offers_default_tls_groups():
    # This includes X25519MLKEM768 when the runtime enables it by default.
    expected = supported_groups(ssl.create_default_context())
    with RetryingCFSession() as session:
        adapter = session.get_adapter("https://provider.example")
        assert supported_groups(adapter.ssl_context) == expected
