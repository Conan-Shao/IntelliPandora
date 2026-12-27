# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : conftest.py
@Time  : 2026-08-01
"""
import json

import pytest


class FakeResponse:
    """Stands in for requests.Response. No network, no mock server."""

    def __init__(self, status_code=200, body=None, headers=None, raw=None):
        self.status_code = status_code
        self.headers = headers or {'Content-Type': 'application/json'}
        if raw is not None:
            self.content = raw if isinstance(raw, bytes) else raw.encode('utf-8')
        else:
            self.content = json.dumps(body).encode('utf-8')

    @property
    def text(self):
        return self.content.decode('utf-8', errors='replace')


@pytest.fixture
def make_response():
    return FakeResponse


def _leave_out_mutmut():
    """
    Mutation testing calls every function of a mutated module through one of mutmut's own, and core/assertion/made.py
    goes by who called: without this, all that the framework reads looks read by a stranger. Nothing outside such a run.
    """
    import sys
    from types import SimpleNamespace

    from ipandora.core.assertion import check, made     # a mutated module imports mutmut
    if 'mutmut.mutation.trampoline' not in sys.modules:
        return

    def _mutmut(frame):
        return str(frame.f_globals.get('__name__')).split('.')[0] == 'mutmut'

    def _getframe(depth):
        _frame = sys._getframe(1)
        while depth:
            _frame = _frame.f_back
            depth -= not _mutmut(_frame)
        return _frame

    _ours = made.ours
    made.ours = lambda frame: _mutmut(frame) or _ours(frame)
    made.sys = check.sys = SimpleNamespace(_getframe=_getframe)


_leave_out_mutmut()
