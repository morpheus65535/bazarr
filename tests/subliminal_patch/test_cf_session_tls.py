# -*- coding: utf-8 -*-
import ssl
import struct

from subliminal_patch.http import CFSession, RetryingCFSession


def _client_hello_supported_groups(ctx: ssl.SSLContext) -> list[int]:
    """Extract TLS supported_groups (extension 0x000a) from an in-memory ClientHello."""
    in_bio = ssl.MemoryBIO()
    out_bio = ssl.MemoryBIO()
    ssl_obj = ctx.wrap_bio(in_bio, out_bio, server_hostname="example.test")
    try:
        ssl_obj.do_handshake()
    except ssl.SSLWantReadError:
        pass

    data = out_bio.read()
    # Skip TLS record header (5), handshake header (4), client version (2), and random (32).
    pos = 5 + 4 + 2 + 32
    session_id_len = data[pos]
    pos += 1 + session_id_len
    cipher_suites_len = struct.unpack("!H", data[pos:pos + 2])[0]
    pos += 2 + cipher_suites_len
    compression_methods_len = data[pos]
    pos += 1 + compression_methods_len
    extensions_len = struct.unpack("!H", data[pos:pos + 2])[0]
    pos += 2
    end = pos + extensions_len

    while pos < end:
        ext_type, ext_len = struct.unpack("!HH", data[pos:pos + 4])
        pos += 4
        if ext_type == 0x000A:
            group_list_len = struct.unpack("!H", data[pos:pos + 2])[0]
            return list(struct.unpack(f"!{group_list_len // 2}H", data[pos + 2:pos + 2 + group_list_len]))
        pos += ext_len

    return []


def test_cf_session_preserves_default_tls_groups():
    expected_ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
    expected_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    expected_groups = _client_hello_supported_groups(expected_ctx)

    for session_cls in (CFSession, RetryingCFSession):
        session = session_cls()
        ctx = session.adapters["https://"].ssl_context
        assert ctx.minimum_version == ssl.TLSVersion.TLSv1_2
        assert _client_hello_supported_groups(ctx) == expected_groups
        assert len(expected_groups) > 1


def test_cf_session_uses_distinct_ssl_context_per_instance():
    first = RetryingCFSession()
    second = RetryingCFSession()
    assert first.adapters["https://"].ssl_context is not second.adapters["https://"].ssl_context


def test_cf_session_respects_explicit_ssl_context():
    custom_ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
    session = CFSession(ssl_context=custom_ctx)
    assert session.adapters["https://"].ssl_context is custom_ctx
