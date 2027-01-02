# -*- coding: utf-8 -*-
"""
@File  : test_bytecode.py
@Time  : 2027-01-02

Whose bytecode a run trusts: what is installed keeps its own, and the suite's code is compiled at every run.

A .pyc fits when the source's mtime, in whole seconds, and its size are what they were. So each test here changes a
file without changing either: who still sees the old one used the bytecode, and who sees the new one compiled it.
"""
import importlib
import importlib.machinery
import importlib.util
import os
import py_compile
import subprocess
import sys
import threading

import pytest

import ipandora
from ipandora.core.runner import bytecode, plugin, run

SRC = os.path.dirname(os.path.dirname(os.path.abspath(ipandora.__file__)))
WHEN = 1_700_000_000


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    os.utime(path, (WHEN, WHEN))


def kept(path):
    return path.parent / '__pycache__' / os.path.basename(importlib.util.cache_from_source(str(path)))


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv(plugin.LOCK_DIR_VAR, str(tmp_path / 'locks'))
    monkeypatch.setenv('IPANDORA_PYCACHE_DIR', str(tmp_path / 'pycache'))
    monkeypatch.setattr(sys, 'pycache_prefix', None)
    monkeypatch.setattr(sys, 'dont_write_bytecode', False)
    monkeypatch.chdir(tmp_path)
    write(tmp_path / 'pytest.ini', '[pytest]\npythonpath = . site-packages\n')
    write(tmp_path / 'site-packages' / 'installed_pkg' / '__init__.py', '')
    write(tmp_path / 'site-packages' / 'installed_pkg' / 'rate.py', 'RATE = 1\n')
    write(tmp_path / 'helper_of_the_suite.py', 'FEE = 1\n')
    write(tmp_path / 'tests' / 'test_a.py', TEST.format(1))
    yield tmp_path
    for _name in [_m for _m in sys.modules if _m.startswith(('installed_pkg', 'helper_of_the_suite'))]:
        del sys.modules[_name]


TEST = '''from helper_of_the_suite import FEE
from installed_pkg.rate import RATE


def test_suite():
    assert FEE == 1


def test_installed():
    assert RATE == 1


def test_itself():
    assert 1 == {}
'''


def go(**kw):
    for _name in [_m for _m in sys.modules if _m.startswith('installed_pkg')]:      # as a new process
        del sys.modules[_name]
    return {_c.name: _c.outcome for _c in run('tests', persist=False, quiet=True, baseline='', **kw).cases}


def test_who_is_compiled_again(project):
    _compiled_again(project)


def test_who_is_compiled_again_in_workers(project):
    pytest.importorskip('xdist')
    _compiled_again(project, workers=2)


def _compiled_again(project, workers=None):
    _all = {'test_suite': 'passed', 'test_installed': 'passed', 'test_itself': 'passed'}
    assert go(workers=workers) == _all
    _rate = project / 'site-packages' / 'installed_pkg' / 'rate.py'
    assert kept(_rate).is_file()
    # nothing of the suite's is written, where it is or in the directory that is its
    assert not (project / '__pycache__').exists() and not (project / 'tests' / '__pycache__').exists()
    assert not [_f for _d, _, _fs in os.walk(project / 'pycache') for _f in _fs]

    # the edit an agent makes within a second of the run before it
    write(project / 'helper_of_the_suite.py', 'FEE = 2\n')
    write(project / 'tests' / 'test_a.py', TEST.format(2))
    write(_rate, 'RATE = 2\n')
    assert go(workers=workers) == dict(_all, test_suite='failed', test_itself='failed')     # RATE is the old one still
    os.utime(_rate, (WHEN + 5, WHEN + 5))                   # an upgrade, as Python sees one
    assert go(workers=workers)['test_installed'] == 'failed'


def test_bytecode_of_the_suite_left_by_something_else(project):
    """By plain pytest, or an editor: not trusted, and not touched."""
    _helper = project / 'helper_of_the_suite.py'
    py_compile.compile(str(_helper), cfile=str(kept(_helper)))
    _was = kept(_helper).read_bytes()
    write(_helper, 'FEE = 2\n')
    assert go()['test_suite'] == 'failed' and kept(_helper).read_bytes() == _was


def test_what_is_written_is_what_python_writes(project):
    _rate = project / 'site-packages' / 'installed_pkg' / 'rate.py'
    go()
    _ours = kept(_rate).read_bytes()
    py_compile.compile(str(_rate), cfile=str(project / 'by_python.pyc'))
    _theirs = (project / 'by_python.pyc').read_bytes()
    assert _ours[:16] == _theirs[:16] and len(_ours) == len(_theirs)
    # and it is taken: a source that can no longer be compiled is not asked for
    write(_rate, 'RATE = (\n')
    _out = subprocess.run([sys.executable, '-c', 'from installed_pkg import rate; print(rate.RATE)'],
                          cwd=str(project / 'site-packages'), capture_output=True, text=True, timeout=60,
                          env={_k: _v for _k, _v in os.environ.items() if not _k.startswith('PYTHON')})
    assert _out.stdout.strip() == '1', _out.stderr


def test_where_it_was_kept_before(project, monkeypatch):
    """PYTHONPYCACHEPREFIX, or a Python told to write none."""
    monkeypatch.setattr(sys, 'pycache_prefix', str(project / 'elsewhere'))
    _rate = project / 'site-packages' / 'installed_pkg' / 'rate.py'
    _there = importlib.util.cache_from_source(str(_rate))
    go()
    assert os.path.isfile(_there) and not kept(_rate).exists()
    os.remove(_there)
    monkeypatch.setattr(sys, 'dont_write_bytecode', True)
    assert go()['test_installed'] == 'passed'
    assert not os.path.exists(_there) and not kept(_rate).exists()


def test_a_directory_nobody_may_write_to(project, monkeypatch):
    _real = os.open

    def _open(path, *args, **kwargs):
        if 'installed_pkg' in str(path) and '.pyc' in str(path):
            raise PermissionError(path)
        return _real(path, *args, **kwargs)
    monkeypatch.setattr(importlib._bootstrap_external._os, 'open', _open)
    assert go()['test_installed'] == 'passed'


class TestPutBack:

    def _state(self):
        return sys.pycache_prefix, sys.dont_write_bytecode, [type(_f).__name__ for _f in sys.meta_path]

    def test_after_a_run_and_one_that_did_not_end(self, project, monkeypatch):
        _before = self._state()
        go()
        assert self._state() == _before
        for _what in ('pytest.main', 'ipandora.core.runner.api._apply_env'):      # one before it, one in the middle
            with monkeypatch.context() as _patch:
                _patch.setattr(_what, lambda *args, **kwargs: 1 / 0)
                with pytest.raises(ZeroDivisionError):
                    go()
            assert self._state() == _before

    def test_one_inside_another(self, tmp_path):
        _before = self._state()
        _outer = bytecode.redirect(str(tmp_path / 'outer'))
        _during = self._state()
        _inner = bytecode.redirect(str(tmp_path / 'inner'))
        assert [_f for _f in self._state()[2]] == _during[2] and _during[2].count('_InstalledFinder') == 1
        bytecode.restore(_inner)
        assert self._state() == _during
        bytecode.restore(_outer)
        assert self._state() == _before

    def test_it_goes_before_what_looks_along_the_path(self, tmp_path):
        _before = bytecode.redirect(str(tmp_path))
        try:
            _names = [getattr(_f, '__name__', type(_f).__name__) for _f in sys.meta_path]
            assert _names.index('_InstalledFinder') == _names.index('PathFinder') - 1
        finally:
            bytecode.restore(_before)


@pytest.mark.parametrize('path,expected', [
    (os.__file__, True), (importlib.util.find_spec('json.decoder').origin, True),
    ('/work/shop/.venv/lib/python3.12/site-packages/requests/api.py', True), ('/usr/lib/python3/dist-packages/yaml.py', True),
    ('/work/shop/tests/test_a.py', False), ('/work/site-packages-of-ours/a.py', False), ('/work/lib/a.py', False), ('', False)])
def test_what_is_installed(path, expected):
    assert bytecode.installed(path) is expected


def test_the_modules_are_what_they_were(project, tmp_path):
    """Whoever asks a module where it is from, or its package for a file, gets what an import outside a run gives."""
    (project / 'site-packages' / 'installed_pkg' / 'data.txt').write_text('7', encoding='utf-8')
    sys.path.insert(0, str(project / 'site-packages'))
    _before = bytecode.redirect(str(tmp_path / 'pycache'))
    try:
        _module = importlib.import_module('installed_pkg.rate')
        _path = project / 'site-packages' / 'installed_pkg' / 'rate.py'
        assert _module.__spec__.cached == str(kept(_path)) and _module.__file__ == str(_path)
        assert _module.__loader__.get_source('installed_pkg.rate') == 'RATE = 1\n'
        assert importlib.import_module('installed_pkg').__loader__.get_data(
            str(_path.with_name('data.txt'))) == b'7'
        assert _module.__loader__.get_data(str(_path)) == b'RATE = 1\n'
        assert importlib.util.find_spec('installed_pkg_that_is_not') is None
    finally:
        bytecode.restore(_before)
        sys.path.remove(str(project / 'site-packages'))


def test_another_thread_is_not_disturbed(project, tmp_path):
    """Installed modules are found without changing sys.pycache_prefix, even for a moment."""
    _seen = set()
    _before = bytecode.redirect(str(tmp_path / 'pycache'))
    _done = threading.Event()

    def _watch():
        while not _done.is_set():
            _seen.add((sys.pycache_prefix, sys.dont_write_bytecode))
    _thread = threading.Thread(target=_watch)
    _thread.start()
    try:
        for _name in ('json.tool', 'xmlrpc.client', 'wave', 'mailbox', 'imaplib'):
            sys.modules.pop(_name, None)
            importlib.import_module(_name)
    finally:
        _done.set()
        _thread.join()
        bytecode.restore(_before)
    assert _seen == {(str(tmp_path / 'pycache'), True)}


def test_a_small_run_compiles_next_to_nothing(tmp_path):
    """The point of it: a command that runs one case compiled 445 modules. Its own process, and the whole command."""
    write(tmp_path / 'tests' / 'test_a.py', 'def test_a():\n    assert 1 + 1 == 2\n')
    write(tmp_path / 'pytest.ini', '[pytest]\n')
    _count = ('import sys, importlib.machinery as m\n'
              'seen = []\n'
              'real = m.SourceFileLoader.source_to_code\n'
              'def count(self, data, path, **kw):\n'
              '    seen.append(str(path))\n'
              '    return real(self, data, path, **kw)\n'
              'm.SourceFileLoader.source_to_code = count\n'
              'from ipandora.core.runner.api import run\n'
              'for _ in range(2):\n'
              '    del seen[:]\n'
              '    assert run("tests", persist=False, quiet=True, baseline="").ok\n'
              'print("COMPILED", [p for p in seen if "site-packages" in p])\n')
    _env = dict(os.environ, PYTHONPATH=SRC, HOME=str(tmp_path), IPANDORA_NO_WATCH='1')
    _out = subprocess.run([sys.executable, '-c', _count], cwd=str(tmp_path), env=_env, capture_output=True, text=True,
                          timeout=120)
    assert 'COMPILED []' in _out.stdout, _out.stdout[-2000:] + _out.stderr[-2000:]
