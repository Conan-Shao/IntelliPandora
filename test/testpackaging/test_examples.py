# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : test_examples.py
@Time  : 2026-12-27

examples/gitea needs Docker and three images, so it is not run here. What can be checked without: its
layers, that every case is collected, and that the tutorial's code is the example's.
"""
import os
import re
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
GITEA = os.path.join(ROOT, 'examples', 'gitea')


def ipandora(*args):
    _env = dict(os.environ, PYTHONPATH=os.path.join(ROOT, 'src'), PYTHONDONTWRITEBYTECODE='1')
    return subprocess.run([sys.executable, '-m'] + list(args), cwd=GITEA, env=_env, capture_output=True, text=True,
                          timeout=120)


def test_its_layers():
    _done = ipandora('ipandora.run', 'check', 'layout')
    assert _done.returncode == 0, _done.stdout + _done.stderr


def test_every_case_is_collected():
    pytest.importorskip('playwright')
    _done = ipandora('pytest', '--collect-only', '-q', '-p', 'no:cacheprovider', '--import-mode=importlib')
    assert _done.returncode == 0, _done.stdout + _done.stderr
    assert '30 tests collected' in _done.stdout
    with open(os.path.join(GITEA, 'README.md'), encoding='utf-8') as _f:
        assert '30 条用例' in _f.read()


def test_the_tutorial_quotes_it():
    """Each test and function the tutorial shows is in the example, line for line; what it leaves out is few."""
    with open(os.path.join(ROOT, 'docs', 'guide', 'tutorial-service.md'), encoding='utf-8') as _f:
        _blocks = re.findall(r'^```python\n(.*?)^```', _f.read(), re.MULTILINE | re.DOTALL)
    _example = set()
    for _dir, _, _files in os.walk(GITEA):
        for _name in _files:
            if _name.endswith('.py'):
                with open(os.path.join(_dir, _name), encoding='utf-8') as _f:
                    _example |= {_l.split('#')[0].strip() for _l in _f}
    _shown = [_l.split('#')[0].strip() for _b in _blocks for _l in _b.splitlines()]
    _body = [_l for _l in _shown if _l and not _l.startswith(('from ', 'import '))]
    _own = [_l for _l in _body if _l not in _example]
    assert len(_body) > 80
    assert len(_own) <= 25, '\n'.join(_own)
