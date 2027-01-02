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
    sys.modules.pop('helper_of_the_suite', None)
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
    assert in_the_runs_directory(project, 'test_a', 'helper_of', 'conftest') == []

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


def in_the_runs_directory(project, *names):
    return sorted(_f.split('.')[0] for _d, _, _fs in os.walk(project / 'pycache') for _f in _fs if _f.startswith(names))


class TestPlugins:
    """pytest rewrites the asserts of an installed plugin, and of what the plugin names, at every run."""

    PLUGIN = 'import helper_of_the_suite\nimport installed_pkg.rate\n\nVALUE = {}\n\n\ndef pytest_report_header():\n    assert VALUE\n'
    CASE = ('import sys\n\n\ndef test_value():\n    assert sys.modules["installed_pkg.plug"].VALUE == 1\n\n\n'
            'def test_suite():\n    assert sys.modules["helper_of_the_suite"].FEE == 1\n')

    def _plugin(self, project, value=1):
        _path = project / 'site-packages' / 'installed_pkg' / 'plug.py'
        write(_path, self.PLUGIN.format(value))
        write(project / 'tests' / 'test_a.py', self.CASE)
        sys.path[:0] = [str(project), str(project / 'site-packages')]
        return _path

    @pytest.fixture(autouse=True)
    def _path(self):
        _was = list(sys.path)
        yield
        sys.path[:] = _was

    def test_what_pytest_makes_of_one_is_kept(self, project):
        _path = self._plugin(project)
        _all = {'test_value': 'passed', 'test_suite': 'passed'}
        assert go(extra_args=['-pinstalled_pkg.plug']) == _all
        assert in_the_runs_directory(project, 'plug') == ['plug'] and not kept(_path).exists()
        # of the suite's own, loaded by the plugin, nothing: it is an installed module that is being written there
        assert in_the_runs_directory(project, 'helper_of', 'test_a', 'conftest') == []
        assert not (project / '__pycache__').exists()
        _pyc = next((project / 'pycache').rglob('plug.*'))
        _was = _pyc.stat()
        write(project / 'helper_of_the_suite.py', 'FEE = 2\n')
        assert go(extra_args=['-pinstalled_pkg.plug']) == dict(_all, test_suite='failed')
        assert (_pyc.stat().st_ino, _pyc.stat().st_mtime_ns) == (_was.st_ino, _was.st_mtime_ns)    # taken, not made again
        # an upgrade: pytest 7 goes by the time and the size, pytest 9 by a digest of the source
        write(_path, self.PLUGIN.format(2))
        os.utime(_path, (WHEN + 5, WHEN + 5))
        assert go(extra_args=['-pinstalled_pkg.plug']) == {'test_value': 'failed', 'test_suite': 'failed'}

    def test_a_test_file_a_plugin_imports_is_not_kept(self, project):
        """pytest rewrites that one as well, in the middle of writing the plugin."""
        _path = self._plugin(project)
        write(project / 'test_shared_of_the_suite.py', 'ROWS = 1\n')
        write(_path, 'import test_shared_of_the_suite\n\nVALUE = test_shared_of_the_suite.ROWS\n')
        write(project / 'tests' / 'test_a.py', self.CASE.split('def test_suite')[0])
        try:
            assert go(extra_args=['-pinstalled_pkg.plug']) == {'test_value': 'passed'}
            assert in_the_runs_directory(project, 'plug', 'test_') == ['plug']
        finally:
            sys.modules.pop('test_shared_of_the_suite', None)

    def test_pytests_hook_is_its_loader_afterwards(self, project):
        """pytest asks a plugin it has loaded for that, and warns that its asserts are not rewritten when it is not."""
        self._plugin(project)
        write(project / 'tests' / 'test_a.py', 'import sys\n\n\ndef test_loader():\n    m = sys.modules["installed_pkg.plug"]\n'
              '    assert type(m.__loader__).__name__ == type(m.__spec__.loader).__name__ == "AssertionRewritingHook"\n'
              '    assert m.VALUE == 1\n\n\ndef test_told():\n    assert sys.dont_write_bytecode is True\n')
        assert go(extra_args=['-pinstalled_pkg.plug', '-Werror']) == {'test_loader': 'passed', 'test_told': 'passed'}

    @pytest.mark.parametrize('broken', ['tests/test_a.py', 'helper_of_the_suite.py', 'tests/conftest.py',
                                        'site-packages/installed_pkg/rate.py'])
    def test_an_import_that_fails_does_not_mention_this(self, project, broken):
        """A line of the framework's in the traceback, and serial and parallel said different things (CR100)."""
        write(project / broken, 'import nothing_of_this_name_at_all\n')
        _run = run('tests', persist=False, quiet=True, baseline='')
        assert not _run.ok and 'bytecode.py' not in _run.collect_error
        if 'conftest' not in broken:
            assert 'nothing_of_this_name_at_all' in _run.collect_error

    def test_none_is_kept_by_a_python_that_writes_none(self, project, monkeypatch):
        self._plugin(project)
        monkeypatch.setattr(sys, 'dont_write_bytecode', True)
        assert go(extra_args=['-pinstalled_pkg.plug'])['test_value'] == 'passed'
        assert in_the_runs_directory(project, 'plug') == []

    def test_outside_a_run_nothing_is_changed(self):
        _before = list(sys.meta_path)
        bytecode.keep_rewritten()
        assert sys.meta_path == _before


def test_a_module_of_the_suite_keeps_nothing_whatever_sys_says(project, tmp_path):
    _before = bytecode.redirect(str(tmp_path / 'pycache'))
    sys.path.insert(0, str(project))
    try:
        sys.dont_write_bytecode = False
        _helper = project / 'helper_of_the_suite.py'
        _module = importlib.import_module('helper_of_the_suite')
        assert _module.__loader__.get_source('helper_of_the_suite') == 'FEE = 1\n'
        assert in_the_runs_directory(project, 'helper') == [] and not kept(_helper).exists()
        _pyc = importlib.util.cache_from_source(str(_helper))
        write(_helper, 'FEE = 2\n')
        os.makedirs(os.path.dirname(_pyc), exist_ok=True)
        py_compile.compile(str(_helper), cfile=_pyc)
        write(_helper, 'FEE = 3\n')
        del sys.modules['helper_of_the_suite']
        assert importlib.import_module('helper_of_the_suite').FEE == 3
    finally:
        sys.path.remove(str(project))
        bytecode.restore(_before)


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

    def test_what_somebody_else_put_there_stays(self, tmp_path):
        class _Theirs:
            def find_spec(self, name, path=None, target=None):
                return None
        _before, _theirs = bytecode.redirect(str(tmp_path)), _Theirs()
        sys.meta_path.append(_theirs)
        bytecode.restore(_before)
        assert sys.meta_path.pop() is _theirs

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
