# -*- coding: utf-8 -*-
"""
@File  : test_cr25.py
@Time  : 2026-11-08

CR25 (docs/design/reviews/25-CR25.md): code the first version left behind.
"""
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


def test_a_deprecated_mark_argument_warns_and_is_ignored():
    # A4: encrypt / catch_response / proto_handle were read by nothing since the first version
    from ipandora.core import api
    with pytest.warns(DeprecationWarning, match=r'api.mark\(catch_response=..., encrypt=...\) does nothing'):
        _mark = api.mark(module='svc', encrypt='aks', catch_response=True)
    assert _mark.keyword == {'module': 'svc', 'no_log': False}
    with warnings.catch_warnings():
        warnings.simplefilter('error')
        api.mark(module='svc', catch_response=False, encrypt='')       # the defaults: no warning


def test_the_socket_hooks_are_gone():
    # A3: the socket provider that would have called them was commented out
    from ipandora.core.plugin.interface.plugininterface import PluginInterface
    assert not hasattr(PluginInterface, 'socketRequest') and not hasattr(PluginInterface, 'socketResponse')
    assert {'endpoints', 'request', 'response'} <= set(vars(PluginInterface))
