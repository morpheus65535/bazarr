import pytest

from bazarr.utilities import binaries


def test_configure_rar_tool_prefers_path_7z_without_calling_get_binary(monkeypatch):
    which_map = {
        'unar': None,
        'unrar': None,
        '7z': '/usr/bin/7z',
    }
    monkeypatch.setattr(binaries.shutil, 'which', lambda cmd: which_map.get(cmd))

    get_binary_calls = []

    def fail_get_binary(name):
        get_binary_calls.append(name)
        raise binaries.BinaryNotFound(name)

    monkeypatch.setattr(binaries, 'get_binary', fail_get_binary)

    setup_calls = []
    monkeypatch.setattr(
        binaries.rarfile,
        'tool_setup',
        lambda **kwargs: setup_calls.append(kwargs),
    )

    exe = binaries.configure_rar_tool()

    assert exe == '/usr/bin/7z'
    assert get_binary_calls == []
    assert binaries.rarfile.SEVENZIP_TOOL == '/usr/bin/7z'
    assert binaries.rarfile.UNAR_TOOL is None
    assert binaries.rarfile.UNRAR_TOOL is None
    assert setup_calls == [
        {'unrar': False, 'unar': False, 'bsdtar': False, 'sevenzip': True, 'force': True}
    ]


def test_configure_rar_tool_falls_back_to_get_binary_when_path_empty(monkeypatch):
    monkeypatch.setattr(binaries.shutil, 'which', lambda cmd: None)

    get_binary_calls = []

    def fake_get_binary(name):
        get_binary_calls.append(name)
        if name == '7z':
            return '/opt/bin/7z'
        raise binaries.BinaryNotFound(name)

    monkeypatch.setattr(binaries, 'get_binary', fake_get_binary)
    monkeypatch.setattr(binaries.rarfile, 'tool_setup', lambda **kwargs: None)

    exe = binaries.configure_rar_tool()

    assert exe == '/opt/bin/7z'
    assert get_binary_calls == ['unar', 'unrar', '7z']


def test_configure_rar_tool_skips_broken_path_binary_and_uses_next(monkeypatch):
    which_map = {
        'unar': '/usr/bin/unar',
        'unrar': None,
        '7z': '/usr/bin/7z',
    }
    monkeypatch.setattr(binaries.shutil, 'which', lambda cmd: which_map.get(cmd))

    get_binary_calls = []
    monkeypatch.setattr(binaries, 'get_binary', lambda name: get_binary_calls.append(name))

    def fake_tool_setup(**kwargs):
        if kwargs.get('unar'):
            raise binaries.rarfile.RarCannotExec('broken unar')

    monkeypatch.setattr(binaries.rarfile, 'tool_setup', fake_tool_setup)

    exe = binaries.configure_rar_tool()

    assert exe == '/usr/bin/7z'
    assert get_binary_calls == []


def test_configure_rar_tool_raises_binary_not_found_when_all_fail(monkeypatch):
    monkeypatch.setattr(binaries.shutil, 'which', lambda cmd: None)
    monkeypatch.setattr(
        binaries,
        'get_binary',
        lambda name: (_ for _ in ()).throw(binaries.BinaryNotFound(name)),
    )

    with pytest.raises(binaries.BinaryNotFound):
        binaries.configure_rar_tool()
