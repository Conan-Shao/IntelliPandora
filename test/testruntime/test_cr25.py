# -*- coding: utf-8 -*-
"""
@File  : test_cr25.py
@Time  : 2026-11-08

CR25 (docs/design/reviews/25-CR25.md): code the first version left behind.
"""
import os
import subprocess
import sys
import textwrap
import warnings

import pytest


def test_importing_the_framework_does_no_dns_lookup():
    # A2: Runtime.Device resolved the host's address in its class body, so a
    # host whose name does not resolve could not import ipandora at all
    _code = textwrap.dedent('''
        import socket
        def _no_dns(*args, **kwargs):
            raise socket.gaierror(-2, 'Name or service not known')
        socket.gethostbyname = socket.getaddrinfo = _no_dns
        import ipandora.core
        from ipandora.core.schedule.runtime import Runtime
        print(Runtime.Http.read_timeout)
    ''')
    _done = subprocess.run([sys.executable, '-c', _code], capture_output=True, text=True)
    assert _done.returncode == 0, _done.stderr


def test_runtime_keeps_only_what_is_read():
    # A5: the old reporting platform's fields and the sections nothing read are gone
    from ipandora.core.schedule.runtime import Runtime
    # vars(), not hasattr(): ClassPropertyMeta answers None for any missing name
    for _gone in ('User', 'Path', 'Device', 'Ui', 'Frame', 'product'):
        assert _gone not in vars(Runtime), _gone
    for _gone in ('project_id', 'task_id', 'ros', 'upload_tag', 'tester', 'case_release', 'remote'):
        assert _gone not in vars(Runtime.Option), _gone
    assert Runtime.Option.env == '' or isinstance(Runtime.Option.env, str)
    assert sorted(Runtime._config_defaults) == ['Ai', 'Http', 'Mcp', 'Web']


def test_a_removed_mark_argument_is_an_error():
    # A4: encrypt / catch_response / proto_handle were read by nothing since the first version;
    # deprecated in v1.12.0, to go in the next minor -- removed by CR68, after v1.13.0 kept them
    from ipandora.core import api
    with pytest.raises(TypeError, match=r'api.mark\(catch_response=..., encrypt=...\): removed'):
        api.mark(module='svc', encrypt='aks', catch_response=True)
    with warnings.catch_warnings():
        warnings.simplefilter('error')
        _mark = api.mark(module='svc', catch_response=False, encrypt='')     # the defaults: never warned, dropped
    assert _mark.keyword == {'module': 'svc', 'no_log': False}


def test_the_socket_hooks_are_gone():
    # A3: the socket provider that would have called them was commented out
    from ipandora.core.plugin.interface.plugininterface import PluginInterface
    assert not hasattr(PluginInterface, 'socketRequest') and not hasattr(PluginInterface, 'socketResponse')
    assert {'endpoints', 'request', 'response'} <= set(vars(PluginInterface))


_API_KEY = textwrap.dedent('''
    import os, sys
    from ipandora.core.schedule.runtime import Runtime
    if sys.argv[1]:
        Runtime.settings = {**Runtime.settings, 'ai': {**(Runtime.settings.get('ai') or {}), 'api_key': sys.argv[1]}}
    Runtime.reset('Ai')
    print(repr(Runtime.Ai.api_key))
''')


def _api_key(tmp_path, configured, env=None):
    _env = {k: v for k, v in os.environ.items() if k != 'ANTHROPIC_API_KEY'}
    _env.update(HOME=str(tmp_path), USERPROFILE=str(tmp_path), **(env or {}))
    _done = subprocess.run([sys.executable, '-c', _API_KEY, configured], capture_output=True, text=True,
                           env=_env, cwd=str(tmp_path))
    assert _done.returncode == 0, _done.stderr
    return _done.stdout.strip()


@pytest.mark.parametrize('key', [
    '0123456789abcdef0123456789abcdef',  # 32 hex: valid base64, was "decrypted" and raised ValueError
    'abcdABCD0123abcdABCD0123abcdABCD0123abcd',  # 40 alphanumerics: valid base64 too
    'sk-test-not-base64',
])
def test_a_configured_api_key_is_used_as_written(tmp_path, key):
    # B1: a key that looked like base64 went through AES with a key generated on the spot
    assert _api_key(tmp_path, key) == repr(key)
    # and nothing is written: no key store appears in the home directory
    assert list(tmp_path.iterdir()) == []


def test_the_api_key_comes_from_the_environment_when_not_configured(tmp_path):
    assert _api_key(tmp_path, '', {'ANTHROPIC_API_KEY': 'from-env'}) == "'from-env'"
    assert _api_key(tmp_path, 'from-config', {'ANTHROPIC_API_KEY': 'from-env'}) == "'from-config'"
    assert _api_key(tmp_path, '') == 'None'


def test_the_crypto_helpers_are_gone():
    # B1-B3: nothing is left that encrypts configuration or reads system information
    import importlib.util
    for _gone in ('ipandora.core.engine', 'ipandora.common.stringaction', 'ipandora.common.systeminfo'):
        assert importlib.util.find_spec(_gone) is None, _gone


def test_a_misspelt_runtime_setting_raises():
    # B4: ClassPropertyMeta answered None for any missing name, so a typo read as "not configured"
    from ipandora.core.schedule.runtime import Runtime
    with pytest.raises(AttributeError, match='read_timeot'):
        Runtime.Http.read_timeot
    assert not hasattr(Runtime.Option, 'project_id')
    assert not hasattr(Runtime, 'Ui')
    # what exists still reads, and getattr with a default still works
    assert Runtime.Http.read_timeout > 0
    assert getattr(Runtime.Option, 'no_such_option', 'default') == 'default'
