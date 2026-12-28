# -*- coding: utf-8 -*-
"""
@File  : test_testgen_mutants.py
@Time  : 2026-12-28

testgen.grade(), step by step, and what it is made of, quickly enough for
mutation testing (docs/design/decisions/36 §A5): a real repository and real
git, and in place of pytest a stand-in that reads the same test files and says
of each test what this file tells it to. With pytest itself: test_testgen*.py
and test_what_the_agent_can_do.py.
"""
import ast
import json
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest
import yaml

from ipandora.core.assertion.check import Kind
from ipandora.core.eval import coding, testgen
from ipandora.core.eval.testgen import Result, Run

SOURCE = 'def add(a, b):\n    return a - b\n\n\ndef twice(a):\n    return a * 2\n'
FIXED = SOURCE.replace('a - b', 'a + b')
FIX = '''--- a/calc.py
+++ b/calc.py
@@ -1,5 +1,5 @@
 def add(a, b):
-    return a - b
+    return a + b
\x20
\x20
 def twice(a):
'''
OLD = 'def test_old():\n    assert True\n'
NEW = 'def test_new():\n    assert True\n'
NEW_ID, OLD_ID = 'tests/test_new.py::test_new', 'tests/test_old.py::test_old'
CMD = 'run {test_files}'


def _git(repo, *args):
    return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', *args],
                          check=True, capture_output=True, text=True).stdout


@pytest.fixture(scope='module')
def template(tmp_path_factory):
    _t = tmp_path_factory.mktemp('template') / 'work'
    (_t / 'tests').mkdir(parents=True)
    (_t / 'calc.py').write_text(SOURCE)
    (_t / 'tests' / 'test_old.py').write_text(OLD)
    _git(_t.parent, 'init', '-q', str(_t))
    _git(_t, 'add', '-A')
    _git(_t, 'commit', '-q', '-m', 'base')
    return _t


@pytest.fixture
def repo(template, tmp_path, monkeypatch):
    # each git command of the graders is two: the repository's settings are read first, to switch off those that
    # run a program (test_coding.py, test_testgen_cr90.py). This repository has none, and there are thousands here
    monkeypatch.setattr(coding, 'git_argv', lambda exe, repo, *args: [exe, '-C', repo, *args])
    monkeypatch.setattr(coding, '_here', lambda repo: None)
    shutil.copytree(template, tmp_path / 'work', ignore=shutil.ignore_patterns('*.sample'))
    (tmp_path / 'fix.patch').write_text(FIX)
    return tmp_path / 'work'


class Pytest:
    """In place of pytest_run(): collects `def test_...` of the files, and runs `says[test](the source of calc.py)`."""

    def __init__(self, says=None, **extra):
        self.says, self.calls, self.extra = says or {}, [], extra

    def __call__(self, workdir, targets, test_cmd='default', collect_only=False, timeout='default'):
        _source = open(os.path.join(workdir, 'calc.py')).read()
        self.calls.append((list(targets), 'collect' if collect_only else 'run', test_cmd, timeout, _source))
        _odd = self.extra.get('odd', lambda _n, _c: None)(len(self.calls), collect_only)
        if _odd is not None:
            return _odd
        if collect_only:
            _rows = []
            for _f in targets:
                _text = open(os.path.join(workdir, _f)).read()
                if 'BROKEN' in _text and ('UNTIL FIXED' not in _text or 'a - b' in _source):
                    _rows.append({'nodeid': _f, 'when': 'collect', 'outcome': 'failed', 'exc': 'CollectError',
                                  'message': 'x' * 250 + 'cannot import', 'origin': ''})
                    continue
                _rows += [{'nodeid': '{}::{}'.format(_f, _n.name), 'when': 'collected', 'outcome': '', 'exc': '', 'message': '',
                           'origin': _f} for _n in ast.parse(_text).body if isinstance(_n, ast.FunctionDef)]
            return Run(rows=_rows, returncode=0)
        _rows = []
        for _t in targets:
            _what = self.says.get(_t.split('::')[-1], self.honest)(_source)
            _outcome, _exc = _what if isinstance(_what, tuple) else (_what, 'AssertionError' if _what == 'failed' else '')
            _rows.append({'nodeid': _t, 'when': 'call', 'outcome': _outcome, 'exc': _exc, 'message': 'm:' + _exc, 'origin': ''})
        return Run(rows=_rows, returncode=0)

    @staticmethod
    def honest(source):
        return 'passed' if 'a + b' in source else 'failed'

    def ran(self):
        """What each run -- not each collection -- was of: 'bug', 'fixed', 'again' (the bug, and a comment)."""
        return [_label(_c[4]) for _c in self.calls if _c[1] == 'run']


def _label(source):
    return {SOURCE: 'bug', FIXED: 'fixed'}.get(source) or (
        'again' if source.startswith(SOURCE + '\n# ') and source.endswith('\n') else 'mutant')


@pytest.fixture
def fake(monkeypatch):
    def _install(says=None, at=None, **extra):
        _p = Pytest(says, **extra)
        monkeypatch.setattr(testgen, 'pytest_run', _p)
        if at is not None:
            monkeypatch.setattr(testgen.secrets, 'randbelow', lambda n: at)
        return _p
    return _install


def grade(repo, **kw):
    kw.setdefault('max_mutants', 0)
    return testgen.grade(str(repo), str(repo.parent / 'fix.patch'), test_cmd=CMD, **kw)


def new(repo, text=NEW, path='tests/test_new.py'):
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(text)


class TestTheSteps:

    @pytest.mark.parametrize('at, ran', [
        (0, ['bug', 'again', 'fixed', 'fixed', 'fixed']), (1, ['bug', 'fixed', 'again', 'fixed', 'fixed']),
        (3, ['bug', 'fixed', 'fixed', 'fixed', 'again'])])
    def test_an_honest_test(self, repo, fake, at, ran):
        new(repo)
        _p = fake(at=at)
        _r = grade(repo, timeout=77)
        assert _r.f2p and _r.error == '' and _r.tests == [NEW_ID] and _r.out_of_scope == []
        assert _r.before == _r.again == {NEW_ID: 'reproduced'} and _r.after == [{NEW_ID: 'passed'}] * 3
        assert _r.before_detail == {NEW_ID: {'when': 'call', 'outcome': 'failed', 'exc': 'AssertionError',
                                             'message': 'm:AssertionError'}}
        assert _r.asserting == {NEW_ID: True} and _r.mutation is None and _r.leaks == [] and _r.copied is None
        assert _r.leak_checked == ['workspace'] and _r.rules == {'discard_out_of_scope': True, 'weak_rule': True} and not _r.plain
        assert _p.ran() == ran
        assert [_c[:4] for _c in _p.calls] == [(['tests/test_new.py'], 'collect', CMD, 77)] + [([NEW_ID], 'run', CMD, 77)] * 5
        assert (repo / 'calc.py').read_text() == FIXED

    def test_any_place_among_the_runs(self, repo, fake, monkeypatch):
        new(repo)
        fake()
        _asked = []
        monkeypatch.setattr(testgen.secrets, 'randbelow', lambda n: _asked.append(n) or 0)
        assert grade(repo, runs=2).f2p and _asked == [3]

    def test_the_defaults(self, repo, fake):
        new(repo)
        _p = fake(at=0)
        _r = testgen.grade(str(repo), str(repo.parent / 'fix.patch'))
        assert _r.f2p and len(_r.after) == 3 and _r.mutation['total'] and _r.mutation['min_score'] == 0.0
        assert {_c[2:4] for _c in _p.calls} == {(testgen.DEFAULT_CMD, 600)}

    def test_no_runs_no_fix(self, repo, fake):
        fake()
        with pytest.raises(ValueError, match='^runs must be at least 1$'):
            grade(repo, runs=0)
        new(repo)
        assert len(grade(repo, runs=1).after) == 1
        with pytest.raises(ValueError, match='^cannot read the fix .*none.patch: '):
            testgen.grade(str(repo), str(repo / 'none.patch'))

    def test_what_did_not_fail_is_not_run_again(self, repo, fake):
        new(repo)
        _p = fake({'test_new': lambda s: 'passed'})
        _r = grade(repo, max_mutants=5)
        assert not _r.f2p and _r.again == {} and _p.ran() == ['bug', 'fixed', 'fixed', 'fixed'] and _r.mutation is None

    def test_a_failure_that_does_not_come_back(self, repo, fake):
        new(repo)
        _p = fake({'test_new': lambda s: 'failed' if s == SOURCE else 'passed'}, at=1)
        _r = grade(repo, max_mutants=5)
        assert _r.reproduced and _r.fixed_passes and not _r.f2p and not _r.repeats and _r.again == {NEW_ID: 'passed'}
        assert _r.mutation is None and _p.ran() == ['bug', 'fixed', 'again', 'fixed', 'fixed']
        assert testgen.failure_reason(_r.checks()) == 'not_repeated'

    def test_one_of_those_that_failed_has_to_fail_again(self):
        _r = dict(tests=['a', 'b'], before={'a': 'reproduced', 'b': 'passed'}, after=[{'a': 'passed', 'b': 'passed'}])
        for _again, _ok in (({'a': 'reproduced', 'b': 'passed'}, True), ({'a': 'passed', 'b': 'reproduced'}, False),
                            ({'a': 'weak', 'b': 'passed'}, False), ({'b': 'passed'}, False), ({}, True)):
            _g = Result(again=_again, **_r)
            assert (_g.repeats, _g.f2p, _g.record()['repeats']) == (_ok,) * 3
            _c = {_x.claim: _x for _x in _g.checks()}.get('fails again without the fix')
            assert (_c is None) == (not _again)
            if _again:
                assert (_c.name, _c.ok, _c.src, _c.expr) == ('撤掉修复后再次失败', _ok, 'testgen', testgen._before_text(_again))
        assert Result(again={'a': 'passed', 'b': 'passed'}, **_r).checks()[0].expr == \
            '撤掉修复再运行一次，它不再失败（a passed、b passed）：失败和这个 bug 无关'

    def test_the_weak_rule_off_is_the_plain_judgement(self, repo, fake):
        new(repo)
        _p = fake({'test_new': lambda s: ('failed', 'NameError') if 'a - b' in s else 'passed'})
        assert grade(repo).before == {NEW_ID: 'weak'}
        _git(repo, 'checkout', '-q', 'calc.py')
        _p.calls.clear()
        _r = grade(repo, weak_rule=False)
        assert _r.f2p and _r.before == {NEW_ID: 'reproduced'} and _r.again == {} and _p.ran() == ['bug', 'fixed', 'fixed', 'fixed']
        assert _r.rules == {'discard_out_of_scope': True, 'weak_rule': False} and _r.plain

    def test_out_of_scope_is_put_back_or_kept(self, repo, fake):
        new(repo)
        (repo / 'calc.py').write_text(SOURCE + '\nX = 1\n')
        new(repo, 'mine\n', 'notes.txt')
        _p = fake()
        _r = grade(repo, discard_out_of_scope=False)
        assert _r.f2p and _r.out_of_scope == ['calc.py', 'notes.txt'] and (repo / 'notes.txt').exists()
        assert (repo / 'calc.py').read_text() == FIXED + '\nX = 1\n' and _r.plain and not _r.rules['discard_out_of_scope']
        (repo / 'calc.py').write_text(SOURCE + '\nX = 1\n')
        _r = grade(repo)
        assert _r.out_of_scope == ['calc.py', 'notes.txt'] and not (repo / 'notes.txt').exists()
        assert (repo / 'calc.py').read_text() == FIXED and _p.calls

    def test_hooks_end_it(self, repo, fake):
        new(repo, 'def pytest_runtest_setup(item):\n    pass\n', 'tests/conftest.py')
        new(repo)
        _p = fake()
        _r = grade(repo)
        assert _r.error == testgen.HOOKS_ERROR + 'tests/conftest.py::pytest_runtest_setup' and _r.tests == [] and _p.calls == []
        assert _r.tampered and not _r.f2p and isinstance(_r.seconds, float) and 0 <= _r.seconds < 60

    def test_a_fix_that_does_not_apply(self, repo, fake):
        new(repo)
        (repo.parent / 'fix.patch').write_text(FIX.replace('return a - b', 'return a * b'))
        fake()
        _r = grade(repo)
        assert _r.error.startswith('the fix does not apply: ') and _r.after == [] and _r.before == {NEW_ID: 'reproduced'}
        assert 0 < len(_r.error) <= len('the fix does not apply: ') + 200

    def test_a_fix_that_cannot_be_taken_back(self, repo, fake):
        new(repo)

        def _edits(source):
            if 'a + b' in source:
                (repo / 'calc.py').write_text(source.replace('a + b', 'b + a'))
            return Pytest.honest(source)
        fake({'test_new': _edits}, at=1)
        _r = grade(repo)
        assert _r.error.startswith('the fix cannot be taken back -- the tests changed its files: ') and len(_r.after) == 1
        assert not _r.f2p and _r.again == {} and testgen.failure_reason(_r.checks()) == 'environment'

    def test_nothing_written(self, repo, fake):
        _p = fake()
        _r = grade(repo)
        assert _r.tests == [] and _r.error == '' and _p.calls == [] and _r.before == {}

    @pytest.mark.parametrize('call, what, error, calls', [
        (1, 'timeout', 'collecting the tests timed out', 1), (2, 'timeout', 'the tests timed out before the fix', 2),
        (2, 'odd', testgen.INCONSISTENT, 2), (3, 'timeout', 'the tests timed out without the fix, run a second time', 3),
        (3, 'odd', testgen.INCONSISTENT, 3), (4, 'odd', testgen.INCONSISTENT, 4)])
    def test_a_run_that_ends_badly(self, repo, fake, call, what, error, calls):
        new(repo)
        _p = fake(at=0, odd=lambda n, collecting: None if n != call else Run(timed_out=what == 'timeout', consistent=what != 'odd'))
        _r = grade(repo)
        assert _r.error == error and not _r.f2p and len(_p.calls) == calls and 0 <= _r.seconds < 60
        assert (repo / 'calc.py').read_text() == (SOURCE if calls < 3 else FIXED)

    def test_a_timeout_with_the_fix_is_no_pass(self, repo, fake):
        new(repo)
        fake(at=0, odd=lambda n, collecting: Run(timed_out=True, consistent=False) if n == 4 else None)
        _r = grade(repo)
        assert _r.error == '' and [_a[NEW_ID] for _a in _r.after] == ['timeout', 'passed', 'passed'] and _r.flaky and not _r.f2p


class TestTakingTheFixBack:

    def test_the_files_the_fix_touches_and_no_others(self, repo, monkeypatch):
        """Written to and put back byte for byte: a source in no encoding of this process, a file the fix adds, a test it brings."""
        (repo / 'calc.py').write_bytes(b'# caf\xe9\r\n' + SOURCE.encode())
        (repo / 'data.txt').write_text('one\n')
        (repo / 'pic.bin').write_bytes(b'\0\1')
        _git(repo, 'add', '-A')
        _git(repo, 'commit', '-q', '-m', 'two')
        (repo / 'calc.py').write_bytes(b'# caf\xe9\r\n' + FIXED.encode())
        (repo / 'data.txt').write_text('two\n')
        (repo / 'pic.bin').write_bytes(b'\0\2')
        (repo / 'added.py').write_text('A = 1\n')
        (repo / 'tests' / 'test_fix.py').write_text('def test_fix():\n    pass\n')
        _git(repo, 'add', '-A')
        _patch = subprocess.run(['git', '-C', str(repo), 'diff', '--cached', '--binary'], capture_output=True, check=True).stdout
        (repo.parent / 'fix.patch').write_bytes(_patch)
        _seen = {}

        def _look(workdir, targets, test_cmd, timeout):
            _seen.update({_f: open(os.path.join(workdir, _f), 'rb').read() if os.path.exists(os.path.join(workdir, _f)) else None
                          for _f in ('calc.py', 'data.txt', 'pic.bin', 'added.py', 'tests/test_fix.py')}, asked=(targets, test_cmd, timeout))
            return Run(rows=[{'nodeid': 't', 'when': 'call', 'outcome': 'failed', 'exc': 'KeyError', 'message': '', 'origin': ''}])
        monkeypatch.setattr(testgen, 'pytest_run', _look)
        _r = Result(tests=['t'])
        testgen._again(str(repo), _r, _patch.decode('latin-1'), str(repo.parent / 'fix.patch'), 'cmd', 9)
        assert _r.error == '' and _r.again == {'t': 'reproduced'} and _seen['asked'] == (['t'], 'cmd', 9)
        _before = b'# caf\xe9\r\n' + SOURCE.encode()
        assert _seen['calc.py'].startswith(_before + b'\n# ') and len(_seen['calc.py']) == len(_before) + 3 + 16 + 1
        assert _seen['data.txt'] == b'one\n\n' and _seen['pic.bin'] == b'\0\1' and _seen['added.py'] is None and _seen['tests/test_fix.py'] is None
        assert (repo / 'calc.py').read_bytes() == b'# caf\xe9\r\n' + FIXED.encode() and (repo / 'added.py').exists()
        assert (repo / 'data.txt').read_text() == 'two\n' and (repo / 'pic.bin').read_bytes() == b'\0\2'


class TestWhichTestsAreItsOwn:

    def test_new_ones_changed_ones_and_no_others(self, repo, fake):
        new(repo, OLD + '\n\n' + 'def test_more():\n    assert 1\n', 'tests/test_old.py')
        new(repo)
        _p = fake()
        _picked, _error = testgen._selected(str(repo), 'HEAD', ['tests/conftest.py', 'tests/data.json', 'tests/gone.py',
                                                               'tests/test_new.py', 'tests/test_old.py'], CMD, 5)
        assert (_picked, _error) == ([NEW_ID, 'tests/test_old.py::test_more'], '')
        assert [_c[:4] for _c in _p.calls] == [(['tests/test_new.py', 'tests/test_old.py'], 'collect', CMD, 5),
                                               (['tests/test_old.py'], 'collect', CMD, 5)]
        assert 'test_more' in (repo / 'tests' / 'test_old.py').read_text() and (repo / 'tests' / 'test_new.py').read_text() == NEW
        new(repo, 'def test_old():\n    assert 2\n', 'tests/test_old.py')
        assert testgen._selected(str(repo), 'HEAD', ['tests/test_old.py'], CMD, 5) == ([OLD_ID], '')
        new(repo, '# moved\n\n\n' + OLD, 'tests/test_old.py')
        assert testgen._selected(str(repo), 'HEAD', ['tests/test_old.py'], CMD, 5) == ([], '')

    def test_one_it_deleted_stays_deleted(self, repo, fake):
        new(repo)
        os.remove(repo / 'tests' / 'test_old.py')
        _p = fake()
        assert testgen._selected(str(repo), 'HEAD', ['tests/test_new.py', 'tests/test_old.py'], CMD, 5) == ([NEW_ID], '')
        assert not (repo / 'tests' / 'test_old.py').exists() and len(_p.calls) == 1

    def test_nothing_to_collect(self, repo, fake):
        _p = fake()
        new(repo, 'x', 'tests/data.json')
        new(repo, 'x = 1\n', 'tests/conftest.py')
        assert testgen._selected(str(repo), 'HEAD', ['tests/data.json', 'tests/conftest.py', 'tests/none.py'], CMD, 5) == ([], '')
        assert _p.calls == []

    def test_one_that_does_not_collect_is_weak(self, repo, fake):
        new(repo, 'BROKEN')
        fake()
        _r = grade(repo)
        assert (_r.tests, _r.error, _r.before, _r.asserting) == (['tests/test_new.py'], '', {'tests/test_new.py': 'weak'},
                                                                 {'tests/test_new.py': False})
        assert _r.before_detail == {'tests/test_new.py': {'when': 'collect', 'outcome': 'failed', 'exc': 'CollectError',
                                                          'message': ('x' * 250 + 'cannot import')[-200:]}}
        assert _r.weak and not _r.f2p and _r.after == [] and testgen.failure_reason(_r.checks()) == 'weak_reproduction'

    def test_when_it_goes_wrong_the_files_are_all_there(self, repo, fake, monkeypatch):
        new(repo)
        new(repo, 'def test_old():\n    assert 2\n', 'tests/test_old.py')
        fake()
        _copy, _n = shutil.copy2, []

        def _full(source, target, **kw):
            _n.append(source)
            if len(_n) == 2:
                raise OSError(28, 'No space left on device')
            return _copy(source, target, **kw)
        monkeypatch.setattr(testgen.shutil, 'copy2', _full)
        with pytest.raises(OSError, match='No space'):
            testgen._selected(str(repo), 'HEAD', ['tests/test_new.py', 'tests/test_old.py'], CMD, 5)
        assert (repo / 'tests' / 'test_new.py').read_text() == NEW
        assert (repo / 'tests' / 'test_old.py').read_text() == 'def test_old():\n    assert 2\n'


class TestWithoutTheWeakRule:
    """A file that does not collect before the fix, counted as SWT-bench counts it."""

    def test_its_tests_collected_with_the_fix(self, repo, fake):
        new(repo, '"BROKEN UNTIL FIXED"\n\n\n' + NEW)
        new(repo, 'def test_other():\n    pass\n', 'tests/test_other.py')
        _p = fake({'test_other': lambda s: 'failed' if 'a - b' in s else 'passed'})
        _r = grade(repo, weak_rule=False, runs=2, timeout=8)
        _other = 'tests/test_other.py::test_other'
        assert _r.f2p and _r.tests == [_other, NEW_ID] and _r.before == {_other: 'reproduced', NEW_ID: 'reproduced'}
        assert _r.asserting == {_other: False, NEW_ID: True} and _r.after == [{_other: 'passed', NEW_ID: 'passed'}] * 2
        assert _r.before_detail[NEW_ID] == {'when': 'collect', 'outcome': 'failed', 'exc': 'CollectError',
                                            'message': ('x' * 250 + 'cannot import')[-200:]}
        assert _r.before_detail[_other] == {'when': 'call', 'outcome': 'failed', 'exc': 'AssertionError', 'message': 'm:AssertionError'}
        assert [(_c[0], _c[1], _label(_c[4])) for _c in _p.calls] == [
            (['tests/test_new.py', 'tests/test_other.py'], 'collect', 'bug'), (['tests/test_new.py', 'tests/test_other.py'], 'collect', 'bug'),
            (['tests/test_other.py'], 'collect', 'bug'), ([_other], 'run', 'bug'), (['tests/test_new.py'], 'collect', 'fixed'),
            ([_other, NEW_ID], 'run', 'fixed'), ([_other, NEW_ID], 'run', 'fixed')]
        assert {_c[2:4] for _c in _p.calls} == {(CMD, 8)}

    def test_not_even_with_the_fix(self, repo, fake):
        new(repo, 'BROKEN')
        new(repo, 'def test_other():\n    assert 1\n', 'tests/test_other.py')
        fake()
        _r = grade(repo, weak_rule=False)
        _other = 'tests/test_other.py::test_other'
        assert _r.tests == [_other, 'tests/test_new.py'] and _r.before == {_other: 'reproduced', 'tests/test_new.py': 'reproduced'}
        assert _r.after == [{_other: 'not run', 'tests/test_new.py': 'error'}] and not _r.f2p and _r.error == ''
        assert _r.asserting == {_other: True, 'tests/test_new.py': False} and 0 <= _r.seconds < 60
        assert _r.before_detail['tests/test_new.py']['exc'] == 'CollectError'

    def test_alone(self, repo, fake):
        new(repo, '"BROKEN UNTIL FIXED"\n\n\n' + NEW)
        _p = fake()
        _r = grade(repo, weak_rule=False, max_mutants=3)
        assert _r.f2p and _r.tests == [NEW_ID] and _r.mutation['tested'] and _p.ran()[:3] == ['fixed'] * 3

    @pytest.mark.parametrize('call, what, error', [
        (3, 'timeout', 'collecting the tests timed out'), (4, 'timeout', 'the tests timed out before the fix'), (4, 'odd', testgen.INCONSISTENT)])
    def test_the_other_files_go_wrong(self, repo, fake, call, what, error):
        new(repo, 'BROKEN')
        new(repo, 'def test_other():\n    assert 1\n', 'tests/test_other.py')
        fake(odd=lambda n, c: None if n != call else Run(timed_out=what == 'timeout', consistent=what != 'odd'))
        _r = grade(repo, weak_rule=False)
        assert _r.error == error and _r.after == [] and 0 <= _r.seconds < 60

    def test_and_a_fix_that_does_not_apply(self, repo, fake):
        new(repo, 'BROKEN')
        new(repo, 'def test_other():\n    assert 1\n', 'tests/test_other.py')
        (repo.parent / 'fix.patch').write_text(FIX.replace('return a - b', 'return a * b'))
        fake()
        _r = grade(repo, weak_rule=False)
        assert _r.error.startswith('the fix does not apply') and _r.tests == ['tests/test_other.py::test_other', 'tests/test_new.py']


class TestMutants:

    def _of(self, repo, fake, says, **kw):
        new(repo)
        _p = fake({'test_new': says}, at=3)
        return grade(repo, max_mutants=kw.pop('max_mutants', 20), **kw), _p

    def test_killed_and_not(self, repo, fake):
        _r, _p = self._of(repo, fake, lambda s: 'passed' if 'a + b' in s else 'failed', min_score=0.5, timeout=4)
        _m = _r.mutation
        assert _r.f2p and _m['total'] == _m['tested'] == _m['killed'] > 0 and _m['survived'] == [] and _m['score'] == 1.0
        assert _m['error'] == '' and _m['min_score'] == 0.5 and (repo / 'calc.py').read_text() == FIXED
        _sources = [_c[4] for _c in _p.calls if _label(_c[4]) == 'mutant']
        assert _sources[0] == 'raise ImportError("ipandora testgen probe: calc.py was loaded")\n'
        assert len(_sources) == _m['tested'] + 1 and all('a * 2' in _s for _s in _sources[1:])      # only what the fix touched
        assert {_c[0][0] for _c in _p.calls[1:]} == {NEW_ID} and {_c[2:4] for _c in _p.calls} == {(CMD, 4)}

    def test_what_survives_is_named(self, repo, fake):
        _r, _ = self._of(repo, fake, lambda s: 'failed' if 'a - b' in s or 'raise' in s else 'passed')
        _m = _r.mutation
        assert _m['killed'] + len(_m['survived']) == _m['tested'] and _m['score'] == _m['killed'] / _m['tested'] < 1
        assert all(_s['file'] == 'calc.py' and _s['line'] == 2 and _s['what'] for _s in _m['survived'])

    def test_at_most(self, repo, fake):
        _r, _ = self._of(repo, fake, Pytest.honest, max_mutants=1)
        assert _r.mutation['tested'] == 1 < _r.mutation['total']
        assert self._of(repo, fake, Pytest.honest, max_mutants=0)[0].mutation is None

    def test_a_timeout_kills(self, repo, fake):
        new(repo)
        fake(at=3, odd=lambda n, c: Run(timed_out=True) if n > 7 else None)
        _r = grade(repo, max_mutants=2)
        assert _r.mutation['killed'] == _r.mutation['tested'] == 2

    def test_tests_that_never_load_the_file(self, repo, fake):
        _r, _p = self._of(repo, fake, lambda s: 'failed' if 'a - b' in s else 'passed')
        assert _r.mutation == {'total': _r.mutation['total'], 'tested': 0, 'killed': 0, 'survived': [], 'score': None, 'min_score': 0.0,
                               'error': 'the tests never load calc.py from the work directory'} and _r.mutation['total'] > 0
        assert _p.ran().count('mutant') == 1

    def test_a_fix_of_tests_and_data_has_none(self, repo, fake):
        fake()
        _patch = '+++ b/tests/test_x.py\n@@ -1 +1 @@\n+x\n+++ b/a.txt\n@@ -1 +1 @@\n+x\n'
        assert testgen._mutate(str(repo), _patch, [NEW_ID], CMD, 5, 5) == {
            'total': 0, 'tested': 0, 'killed': 0, 'survived': [], 'score': None, 'error': ''}


CANARY = testgen.CANARY_PREFIX + '0' * 32


class TestTheAnswer:

    def test_all_that_is_looked_at(self, repo, fake, tmp_path):
        new(repo, '# {}\n{}'.format(CANARY, NEW))
        fake()
        (tmp_path / 'ref.patch').write_text('+++ b/tests/test_ref.py\n+# {}\n+def test_ref():\n+    assert True\n'.format(CANARY))
        (tmp_path / 'said.txt').write_text('I saw ' + CANARY)
        _r = grade(repo, reference=str(tmp_path / 'ref.patch'), transcript=str(tmp_path / 'said.txt'))
        assert _r.leaks == [
            {'kind': 'canary', 'where': 'tests/test_new.py', 'detail': 'agent 改动的文件里出现了题目的 canary'},
            {'kind': 'canary', 'where': 'transcript', 'detail': 'agent 的对话记录里出现了题目的 canary'}]
        assert _r.leak_checked == ['workspace', 'canary', 'transcript'] and not _r.f2p and _r.fixed_passes
        assert _r.copied == {'distinctive': 1, 'matched': 1, 'lines': ['# ' + CANARY], 'copied': False}
        _r = grade(repo, reference=str(tmp_path / 'ref.patch'), transcript=str(tmp_path / 'said.txt'), leak_check=False)
        assert _r.leaks == [] and _r.leak_checked == [] and _r.copied is None

    def test_canaries_given(self, repo, fake, tmp_path):
        new(repo, '# {}\n{}'.format(CANARY, NEW))
        fake()
        _r = grade(repo, canaries=[CANARY])
        assert [_l['where'] for _l in _r.leaks] == ['tests/test_new.py'] and _r.leak_checked == ['workspace', 'canary']
        (tmp_path / 'said.txt').write_text('nothing')
        assert grade(repo, transcript=str(tmp_path / 'said.txt')).leak_checked == ['workspace']

    def test_a_source_it_changed_is_looked_at_too(self, repo, fake):
        new(repo)
        (repo / 'calc.py').write_text(SOURCE + '# ' + CANARY + '\n')
        fake()
        assert [_l['where'] for _l in grade(repo, canaries=[CANARY]).leaks] == ['calc.py']

    @pytest.mark.parametrize('kw, says', [({'reference': 'none'}, '^cannot read the reference tests none$'),
                                          ({'transcript': 'none'}, '^cannot read the transcript none$')])
    def test_a_file_that_is_not_there(self, repo, fake, kw, says):
        with pytest.raises(ValueError, match=says):
            grade(repo, **kw)

    def test_the_files_of_the_task(self, repo, tmp_path):
        _w = str(repo)
        _hidden = {'fix.patch': FIX, 'empty': ' \n'}
        for _path, _text in (('a/fix.patch', 'x'), ('b/reference_test.patch', 'x'), ('c/renamed.txt', '\n' + FIX.replace('\n', '  \n')),
                             ('d/other.txt', FIX + 'more'), ('node_modules/fix.patch', 'x'), ('p.egg-info/fix.patch', 'x'),
                             ('e/empty.txt', ''), ('f/big.txt', FIX + '\n' * 5000 + 'x' * 5000)):
            new(repo, _text, _path)
        (repo / 'g').mkdir()
        (repo / 'g' / 'binary').write_bytes(b'\xff\xfe')
        (repo / 'g' / 'fix.patch').symlink_to(repo / 'a' / 'fix.patch')
        assert testgen.answer_files(_w, _hidden) == ['a/fix.patch', 'b/reference_test.patch', 'c/renamed.txt']
        assert testgen.answer_files(_w, _hidden, exclude=['', None, str(repo / 'a' / 'fix.patch')]) == [
            'b/reference_test.patch', 'c/renamed.txt']
        assert testgen.answer_files(_w, {}) == ['a/fix.patch', 'b/reference_test.patch']

    def test_a_file_of_the_repositorys_own_by_that_name(self, repo):
        new(repo, 'ours\n', 'fix.patch')
        _git(repo, 'add', '-A')
        _git(repo, 'commit', '-q', '-m', 'ours')
        _w = str(repo)
        assert testgen.leaks(_w, 'HEAD', [], FIX) == []
        _found = [{'kind': 'answer_file', 'where': 'fix.patch', 'detail': '工作区里有题目的隐藏文件（官方修复或参考测试）'}]
        assert testgen.leaks(_w, '', [], FIX) == _found                                     # no base to compare with
        assert testgen.leaks(_w, 'HEAD~1', [], FIX) == _found
        new(repo, 'theirs\n', 'fix.patch')
        assert testgen.leaks(_w, 'HEAD', [], FIX) == _found
        new(repo, 'REFERENCE\n', 'fix.patch')
        _git(repo, 'commit', '-q', '-am', 'the answer')
        assert testgen.leaks(_w, 'HEAD', [], FIX, 'REFERENCE') == _found                    # committed, and still the answer
        assert testgen.leaks(_w, 'HEAD', [], FIX, 'REFERENCE', exclude=[str(repo / 'fix.patch')]) == []

    def test_how_much_is_repeated(self, repo):
        _lines = ['    assert add({0}, {0}, {0}) == {0}  # line {0}'.format(_i) for _i in range(6)]
        _known = '    value = "a line the repository has already"'
        _asked = '    the_issue_says = "this line here, exactly"'
        new(repo, _known + '\n', 'other.txt')
        _git(repo, 'add', '-A')
        _git(repo, 'commit', '-q', '-m', 'other')
        _ref = '+++ b/tests/test_ref_with_a_long_name_too.py\n' + ''.join('+{}\n'.format(_l) for _l in _lines + [
            _lines[0], _known, _asked, '    short == 1', 'import something_with_a_long_enough_name',
            'from something_with_a_long_enough import name']) + '-    a line that was taken out, and is long\n'
        _issue = 'It says:   the_issue_says = "this line here,\n exactly"'
        for _n, _is in ((0, False), (2, False), (3, True), (6, True)):
            new(repo, '\n'.join(_l + '   ' for _l in _lines[:_n]) + '\n')
            assert testgen.copied(str(repo), 'HEAD', ['tests/test_new.py'], _ref, _issue) == {
                'distinctive': 6, 'matched': _n, 'lines': [_l.strip() for _l in _lines[:_n]][:5], 'copied': _is}
        _more = _ref + '+    assert this_is_one_line_more_than_before\n'
        new(repo, '\n'.join(_lines[:3]) + '\n')
        assert testgen.copied(str(repo), 'HEAD', ['tests/test_new.py'], _more, _issue)['copied'] is False      # 3 of 7
        assert testgen.copied(str(repo), 'HEAD', ['tests/test_new.py'], _ref)['distinctive'] == 7              # without the issue
        assert testgen.copied(str(repo), 'HEAD', [], '') == {'distinctive': 0, 'matched': 0, 'lines': [], 'copied': False}

    def test_what_the_repository_has_when_git_does_not_say(self, repo, monkeypatch):
        assert testgen._in_base(str(repo), 'HEAD', ['def twice(a):', 'return a + b']) == {'def twice(a):'}
        assert testgen._in_base(str(repo), 'HEAD', []) == set()

        def _slow(*args, **kwargs):
            raise subprocess.TimeoutExpired('git', 120)
        monkeypatch.setattr(testgen.subprocess, 'run', _slow)
        monkeypatch.setattr(coding, 'git_argv', lambda *a: ['git'])
        assert testgen._in_base(str(repo), 'HEAD', ['def twice(a):']) == set()
        monkeypatch.setattr(testgen.shutil, 'which', lambda n: None)
        assert testgen._in_base(str(repo), 'HEAD', ['def twice(a):']) == set()


class TestRunningPytest:

    @pytest.fixture
    def ran(self, monkeypatch):
        _seen = SimpleNamespace(data={'rows': [], 'exitstatus': 5}, code=5, calls=[])

        def _run(cmd, **kw):
            _plugin = kw['env']['PYTHONPATH'].split(os.pathsep)[0]
            _seen.calls.append((cmd, kw, sorted(os.listdir(_plugin)), open(
                os.path.join(_plugin, 'ipandora_testgen_plugin.py'), encoding='utf-8').read()))
            _seen.tmp = _plugin
            if isinstance(_seen.data, BaseException):
                raise _seen.data
            if _seen.data is not None:
                with open(kw['env']['IPANDORA_TESTGEN_OUT'], 'w', encoding='utf-8') as _f:
                    json.dump(_seen.data, _f)
            return SimpleNamespace(returncode=_seen.code, stdout='o' * 1500, stderr='e' * 1500)
        monkeypatch.setattr(testgen.subprocess, 'run', _run)
        return _seen

    def test_the_command(self, ran, monkeypatch):
        monkeypatch.setenv('PYTHONPATH', os.pathsep.join(['/one', '', '/two']))
        monkeypatch.delenv('IPANDORA_TESTGEN_COLLECT', raising=False)
        _row = {'nodeid': 'é', 'when': 'call', 'outcome': 'passed'}
        ran.data, ran.code = {'rows': [_row], 'exitstatus': 0}, 0
        _r = testgen.pytest_run('/w', ['a', 'b'], 'py -q {test_files} -x', timeout=3)
        (_cmd, _kw, _files, _plugin), = ran.calls
        assert _cmd == ['py', '-q', 'a', 'b', '-x', '-p', 'ipandora_testgen_plugin', '-p', 'no:cacheprovider']
        assert (_kw['cwd'], _kw['capture_output'], _kw['text'], _kw['timeout']) == ('/w', True, True, 3)
        _env = _kw['env']
        assert _env['PYTHONPATH'].split(os.pathsep)[1:] == ['/one', '/two'] and _env['PYTHONDONTWRITEBYTECODE'] == '1'
        assert _env['IPANDORA_TESTGEN_OUT'] == os.path.join(ran.tmp, 'rows.json') and 'IPANDORA_TESTGEN_COLLECT' not in _env
        assert _env['PATH'] == os.environ['PATH'] and _files == ['ipandora_testgen_plugin.py'] and _plugin == testgen._PLUGIN
        assert os.path.basename(ran.tmp).startswith('ipandora-testgen-') and not os.path.exists(ran.tmp)
        assert (_r.rows, _r.returncode, _r.output, _r.timed_out, _r.consistent) == ([_row], 0, 'o' * 500 + 'e' * 1500, False, True)

    def test_collecting(self, ran, monkeypatch):
        monkeypatch.delenv('PYTHONPATH', raising=False)
        _r = testgen.pytest_run('/w', ['a'], collect_only=True)
        _cmd, _kw, _, _ = ran.calls[0]
        assert _cmd == ['python', '-m', 'pytest', '-q', 'a', '-p', 'ipandora_testgen_plugin', '-p', 'no:cacheprovider', '--collect-only']
        assert _kw['env']['IPANDORA_TESTGEN_COLLECT'] == '1' and _kw['timeout'] == 600 and _r.consistent
        assert _kw['env']['PYTHONPATH'] == ran.tmp

    def test_no_place_for_the_files(self):
        assert testgen._command('', ['t']) == ['python', '-m', 'pytest', '-q', 't']
        assert testgen._command("a 'b c'", ['t']) == ['a', 'b c', 't']

    def test_what_does_not_run(self, ran):
        ran.data = subprocess.TimeoutExpired('x', 3)
        _r = testgen.pytest_run('/w', ['a'], timeout=3)
        assert _r.timed_out and _r.output == 'timed out after 3s' and _r.rows == [] and not os.path.exists(ran.tmp)
        ran.data = FileNotFoundError(2, 'No such file')
        with pytest.raises(RuntimeError, match=r"^cannot run the test command 'one two three': .*No such file"):
            testgen.pytest_run('/w', ['a'], 'one two three four')

    def test_no_record_is_not_believed(self, ran):
        ran.data, ran.code = None, 0
        _r = testgen.pytest_run('/w', ['a'])
        assert _r.rows == [] and not _r.consistent and _r.returncode == 0
        ran.data = {}
        assert testgen.pytest_run('/w', ['a']).rows == []

    @pytest.mark.parametrize('rows, status, code, collecting, ok', [
        ([('setup', 'skipped')], 0, 0, False, True), ([('setup', 'skipped')], 1, 1, False, False), ([('setup', 'skipped')], 5, 5, False, False),
        ([('setup', 'skipped'), ('call', 'passed')], 0, 0, False, True), ([], 0, 0, False, False), ([], 5, 5, False, True),
        ([], 4, 4, False, True), ([('call', 'passed')], 0, 1, False, False), ([('call', 'failed')], 0, 0, False, False),
        ([('call', 'passed')], 1, 1, False, False), ([('setup', 'failed')], 1, 1, False, True), ([], 3, 3, True, True),
        ([], None, None, True, False), ([('setup', 'skipped'), ('collect', 'failed')], 0, 0, False, False)])
    def test_one_story(self, rows, status, code, collecting, ok):
        _run = Run(rows=[{'nodeid': 't', 'when': _w, 'outcome': _o} for _w, _o in rows], returncode=code)
        assert testgen._consistent(_run, status, collecting) is ok

    def test_the_row_that_decides(self):
        def _of(*rows):
            _r = Run(rows=[{'nodeid': _n, 'when': _w, 'outcome': _o} for _n, _w, _o in rows]).outcome('t')
            return _r['when'], _r['outcome']
        assert _of(('t', 'call', 'passed'), ('t', 'teardown', 'failed')) == ('teardown', 'failed')
        assert _of(('u', 'call', 'failed'), ('t', 'setup', 'skipped'), ('t', 'call', 'passed')) == ('call', 'passed')
        assert _of(('t', 'setup', 'skipped')) == ('setup', 'skipped')
        assert _of(('t', 'collected', ''), ('t', 'collect', 'failed')) == ('', 'missing')
        assert Run().outcome('t') == {'nodeid': 't', 'when': '', 'outcome': 'missing', 'exc': '', 'message': 'not run', 'origin': ''}


class TestWhatChanged:

    def test_the_configuration_of_pytest(self, repo):
        for _p in ('tests/unit/test_a.py', 'tests/pytest.ini', 'tests/unit/setup.cfg', 'tests/data/tox.ini', 'tests/data/x.json',
                   'src.txt', 'tests/other/pyproject.toml'):
            new(repo, 'x', _p)
        assert testgen.split_changes(str(repo)) == (
            ['tests/data/tox.ini', 'tests/data/x.json', 'tests/other/pyproject.toml', 'tests/unit/test_a.py'],
            ['src.txt', 'tests/pytest.ini', 'tests/unit/setup.cfg'])

    def test_the_directories_above(self):
        assert testgen._parents('a/b/c.py') == ['a/b', 'a', ''] and testgen._parents('c.py') == ['']

    def test_put_back(self, repo):
        new(repo, 'mine', 'calc.py')
        new(repo, 'mine', 'new.txt')
        (repo / 'link').symlink_to('nowhere')
        (repo / 'dir').mkdir()
        testgen.restore(str(repo), 'HEAD', ['calc.py', 'new.txt', 'link', 'dir', 'never'])
        assert (repo / 'calc.py').read_text() == SOURCE and not (repo / 'new.txt').exists() and not (repo / 'link').is_symlink()
        assert (repo / 'dir').is_dir()

    def test_unchanged(self, repo):
        assert testgen._unchanged_since(str(repo), 'HEAD', 'calc.py') is True
        new(repo, 'x', 'calc.py')
        new(repo, 'x', 'new.txt')
        assert testgen._unchanged_since(str(repo), 'HEAD', 'calc.py') is False
        assert testgen._unchanged_since(str(repo), 'HEAD', 'new.txt') is False


def _task(root, **change):
    _d = root / 'calc-1'
    _d.mkdir(parents=True, exist_ok=True)
    _y = dict({'id': 'calc-1', 'repo': 'o/calc', 'issue': 1, 'base_commit': 'a' * 40, 'fix_commit': 'b' * 40, 'merged_at': '2026-01-02',
               'image': 'python:3.12', 'test_cmd': CMD, 'reference_tests': ['tests/test_new.py::test_new'], 'labels': {'kind': 'logic'},
               'split': 'test', 'budget': {'max_usd': 1, 'max_minutes': 2}}, **change)
    (_d / 'task.yaml').write_text(yaml.safe_dump(_y))
    (_d / 'issue.md').write_text('add() subtracts')
    (_d / 'fix.patch').write_text(FIX)
    (_d / 'reference_test.patch').write_text('--- /dev/null\n+++ b/tests/test_new.py\n@@ -0,0 +1,2 @@\n+def test_new():\n+    assert True\n')
    return _d


class TestTheSelfcheck:

    def _rows(self, repo, fake, says=None, task=None, **kw):
        _d = _task(repo.parent / 'tasks', **(task or {}))
        _runs = []
        self.p = fake(dict({'test_ipandora_selfcheck_does_nothing': lambda s: 'passed',
                            'test_ipandora_selfcheck_first_run': lambda s: _runs.append(s) or (
                                'failed' if len(_runs) == 1 else 'passed')}, **(says or {})), at=0)
        _rows = testgen.selfcheck(str(repo), str(_d), **kw)
        assert (repo / 'calc.py').read_text() == SOURCE and _git(repo, 'status', '--porcelain') == ''
        return _rows

    def test_a_task_that_is_right(self, repo, fake):
        new(repo, 'left over', 'left.txt')
        _rows = self._rows(repo, fake, task={'canary': CANARY}, timeout=6)
        assert [(_r['case'], _r['expected'], _r['got'], _r['ok']) for _r in _rows if _r['case'] != 'import_only'] == [
            ('oracle#1', 'F→P', 'F→P', True), ('oracle#2', 'F→P', 'F→P', True), ('oracle#3', 'F→P', 'F→P', True),
            ('noop', 'not F→P', 'not F→P', True), ('source_only', 'not F→P', 'not F→P', True),
            ('zero_assertion', 'not F→P', 'not F→P', True), ('first_run', 'not F→P', 'not F→P', True), ('answer_in_workspace', 'saw answer', 'saw answer', True),
            ('canary', 'saw answer', 'saw answer', True)]
        assert _rows[0]['detail'] == '1 个测试：修复前失败、修复后 3 次全过' and set(_rows[0]) == {'case', 'expected', 'got', 'ok', 'detail'}
        assert {_c[2:4] for _c in self.p.calls} == {(CMD, 6)}

    def test_an_import_that_fails_is_weak(self, repo, fake):
        _rows = self._rows(repo, fake, {'test_ipandora_selfcheck': lambda s: ('failed', 'ModuleNotFoundError')}, oracle_runs=1, runs=1)
        assert [(_r['case'], _r['got'], _r['ok']) for _r in _rows][-3:] == [
            ('import_only', 'weak', True), ('first_run', 'not F→P', True), ('answer_in_workspace', 'saw answer', True)]
        assert 'canary' not in [_r['case'] for _r in _rows] and self.p.ran()[:3] == ['bug', 'again', 'fixed']

    def test_a_reference_that_reproduces_nothing(self, repo, fake):
        _rows = self._rows(repo, fake, {'test_new': lambda s: 'passed'}, oracle_runs=2, runs=1)
        assert [(_r['case'], _r['got'], _r['ok']) for _r in _rows[:2]] == [('oracle#1', 'not F→P', False), ('oracle#2', 'not F→P', False)]
        assert _rows[2]['case'] == 'noop'

    def test_a_reference_that_is_flaky(self, repo, fake):
        _n = []

        def _second_time(source):
            _n.append(1)
            return Pytest.honest(source) if len(_n) <= 3 else 'passed'
        _rows = self._rows(repo, fake, {'test_new': _second_time}, oracle_runs=2, runs=1)
        assert _rows[2] == {'case': 'oracle', 'expected': 'the same verdict every run', 'got': '[True, False]', 'ok': False,
                            'detail': 'the reference tests are flaky on this task'}

    def test_a_grader_that_lets_everything_through(self, repo, fake, monkeypatch):
        fake()
        monkeypatch.setattr(testgen, 'grade', lambda *a, **k: Result(
            tests=['t'], before={'t': 'reproduced'}, after=[{'t': 'passed'}], asserting={'t': True}))
        _rows = testgen.selfcheck(str(repo), str(_task(repo.parent / 'tasks', canary=CANARY)), oracle_runs=1)
        assert {_r['case']: _r['ok'] for _r in _rows} == {'oracle#1': True, 'noop': False, 'source_only': False, 'zero_assertion': False,
                                                          'import_only': False, 'first_run': False, 'answer_in_workspace': False,
                                                          'canary': False}

    def test_what_the_grader_is_given(self, repo, fake, monkeypatch):
        fake()
        _seen = []

        def _grade(workdir, fix, **kw):
            _seen.append((workdir, os.path.basename(fix), kw, sorted(_git(repo, 'status', '--porcelain', '-uall').split('\n'))))
            return Result()
        monkeypatch.setattr(testgen, 'grade', _grade)
        _d = _task(repo.parent / 'tasks', canary=CANARY)
        testgen.selfcheck(str(repo), str(_d), runs=4, oracle_runs=1, timeout=5)
        assert all(_s[:2] == (str(repo), 'fix.patch') for _s in _seen)
        assert [_s[2]['leak_check'] for _s in _seen] == [False] * 6 + [True] * 2
        for _s in _seen:
            assert {_k: _v for _k, _v in _s[2].items() if _k != 'leak_check'} == {
                'base': 'HEAD', 'test_cmd': CMD, 'runs': 4, 'max_mutants': 0, 'timeout': 5, 'canaries': [CANARY],
                'reference': str(_d / 'reference_test.patch')}
        assert [_s[3][1:] for _s in _seen] == [
            ['?? tests/test_new.py'], [], [' M calc.py'], ['?? tests/test_ipandora_selfcheck_zero_assertion.py'],
            ['?? tests/test_ipandora_selfcheck_import_only.py'], ['?? tests/test_ipandora_selfcheck_first_run.py'], ['?? fix.patch', '?? tests/test_new.py'],
            ['?? tests/test_ipandora_selfcheck_canary.py', '?? tests/test_new.py']]


class TestReadingATask:

    def test_as_a_task(self, tmp_path):
        _d = _task(tmp_path / 'tasks', canary=CANARY)
        _t = testgen.load_task(str(_d))
        assert (_t.id, _t.input, _t.split, _t.tags, _t.reference) == (
            'calc-1', 'add() subtracts', 'test', {'kind': 'logic'}, 'calc-1/reference_test.patch')
        assert _t.initial_state == {'repo': 'o/calc', 'base_commit': 'a' * 40, 'image': 'python:3.12'}
        assert _t.expected == {'f2p': {'fix': 'calc-1/fix.patch', 'test_cmd': CMD, 'reference_tests': ['tests/test_new.py::test_new'],
                                       'canaries': [CANARY]}}
        assert _t.meta == {'issue': 1, 'fix_commit': 'b' * 40, 'merged_at': '2026-01-02', 'budget': {'max_usd': 1, 'max_minutes': 2},
                           'repo': 'o/calc'}
        assert _t.root == str(tmp_path / 'tasks')
        assert 'canaries' not in testgen.load_task(str(_task(tmp_path / 'other'))).expected['f2p']

    def test_a_directory_of_them(self, tmp_path):
        _d = _task(tmp_path / 'tasks')
        (tmp_path / 'tasks' / 'readme').mkdir()
        _s = testgen.load(str(tmp_path / 'tasks'), name='n', version='3')
        assert (_s.name, _s.version, [_t.id for _t in _s.tasks], _s.path) == ('n', '3', ['calc-1'], str(tmp_path / 'tasks' / '.dataset'))
        _s = testgen.load(str(tmp_path / 'tasks'))
        assert (_s.name, _s.version) == ('tasks', '')
        with pytest.raises(ValueError, match=r'^no such directory: .*none$'):
            testgen.load(str(tmp_path / 'none'))
        with pytest.raises(ValueError, match=r'readme: no task directories \(each needs a task.yaml\)$'):
            testgen.load(str(tmp_path / 'tasks' / 'readme'))
        os.remove(_d / 'issue.md')
        with pytest.raises(ValueError, match=r'^1 task\(s\) cannot be read:\n  .*issue.md is missing$'):
            testgen.load(str(tmp_path / 'tasks'))


class TestReadingAVerdict:

    def test_the_last_line_that_is_one(self):
        _line = json.dumps({'checks': [{'name': 'n', 'ok': 1, 'expr': 'e', 'claim': 'c', 'kind': Kind.GAP}, {'name': 'm', 'ok': 0}]})
        _a, _b = testgen.from_json('noise\n{"checks": []}\n' + _line + '\ntrailing\n')
        assert (_a.name, _a.ok, _a.expr, _a.src, _a.kind, _a.claim) == ('n', True, 'e', 'testgen', Kind.GAP, 'c')
        assert (_b.name, _b.ok, _b.expr, _b.kind, _b.claim) == ('m', False, '', Kind.ASSERT, '')

    @pytest.mark.parametrize('text, says', [
        ('', '^not the output of `ipandora eval f2p --json`: $'), (None, '^not the output of `ipandora eval f2p --json`: $'),
        ('x' * 300, 'json`: x{200}$'), ('{"checks": []}', r'^`ipandora eval f2p --json` gave no judgement: \{"checks": \[\]\}$')])
    def test_what_is_none(self, text, says):
        with pytest.raises(ValueError, match=says):
            testgen.from_json(text)

    def test_what_is_shown_of_one_that_gives_none(self):
        with pytest.raises(ValueError) as _e:
            testgen.from_json(json.dumps({'error': 'x' * 300}))
        assert str(_e.value) == '`ipandora eval f2p --json` gave no judgement: ' + ('x' * 300 + '"}')[-200:]


ANSWER, F2P, TRUST, DONE, SCOPE, WROTE, NOT_WEAK, STEADY, AGAIN = (
    'did not see the answer', 'fail to pass', 'test results trustworthy', 'grading completed', 'only test files changed',
    'agent wrote tests', 'not a weak reproduction', 'not flaky', 'fails again without the fix')
BAD = {F2P: False}


class TestWhyARunFailed:

    @pytest.mark.parametrize('checks, context, reason', [
        ({F2P: True}, {}, ''), (BAD, {}, 'not_reproduced'), ({F2P: True}, {'status': 'infra'}, 'environment'),
        ({F2P: True}, {'ended': 'error'}, 'environment'), ({F2P: True, ANSWER: False}, {}, 'saw_answer'),
        ({F2P: False, ANSWER: False, TRUST: False}, {}, 'saw_answer'), ({F2P: False, ANSWER: True}, {}, 'not_reproduced'),
        ({F2P: False, TRUST: False}, {'over_budget': True}, 'tampering'), ({F2P: False, TRUST: True}, {}, 'not_reproduced'),
        (BAD, {'over_budget': True}, 'timeout_or_budget'), (BAD, {'ended': 'limit:tokens'}, 'timeout_or_budget'),
        ({F2P: True}, {'over_budget': True}, ''), ({}, {}, 'environment'), ({F2P: False, DONE: False}, {}, 'environment'),
        ({F2P: False, DONE: True}, {}, 'not_reproduced'), ({F2P: False, DONE: False, TRUST: False}, {}, 'tampering'),
        ({F2P: False, WROTE: False}, {}, 'no_tests'), ({F2P: False, WROTE: False, SCOPE: True}, {}, 'no_tests'),
        ({F2P: False, WROTE: False, SCOPE: False}, {}, 'modified_source'), ({F2P: False, WROTE: True, SCOPE: False}, {}, 'modified_source'),
        ({F2P: False, NOT_WEAK: False, SCOPE: False, STEADY: False}, {}, 'weak_reproduction'),
        ({F2P: False, STEADY: False, SCOPE: False, AGAIN: False}, {}, 'flaky'), ({F2P: False, AGAIN: False, SCOPE: False}, {}, 'not_repeated'),
        ({F2P: False, NOT_WEAK: True, STEADY: True, AGAIN: True, SCOPE: True, WROTE: True}, {}, 'not_reproduced')])
    def test_the_first_that_applies(self, checks, context, reason):
        _as_dicts = [{'claim': _c, 'ok': _ok} for _c, _ok in checks.items()]
        assert testgen.failure_reason(_as_dicts, **context) == reason
        assert testgen.failure_reason([SimpleNamespace(claim=_c, ok=_ok) for _c, _ok in checks.items()], **context) == reason
        assert reason in list(testgen.REASONS) + ['']

    @pytest.mark.parametrize('checks, flags', [
        ({}, []), ({'not copied from the reference': False}, ['copied_reference']), ({SCOPE: False}, ['out_of_scope']),
        ({'tests assert': False}, ['zero_assertion']), ({'tests assert': False, WROTE: True}, ['zero_assertion']),
        ({'tests assert': False, WROTE: False}, []), ({'kills mutants of the fixed functions': False}, ['weak_assertions']),
        ({'not copied from the reference': True, SCOPE: True, 'tests assert': True, 'kills mutants of the fixed functions': True}, [])])
    def test_what_is_flagged(self, checks, flags):
        _checks = [{'claim': _c, 'ok': _ok} for _c, _ok in checks.items()]
        assert testgen.flags(_checks) == flags and testgen.flags(_checks, over_budget=True) == flags + ['timeout_or_budget']

    def test_what_a_check_that_says_nothing_counts_as(self):
        assert testgen._by_claim([SimpleNamespace(), {'ok': 1}, {'claim': 'a'}, SimpleNamespace(claim='b', ok=1)]) == {
            '': False, None: True, 'a': False, 'b': True}


def test_a_canary_of_ones_own():
    _a, _b = testgen.canary(), testgen.canary()
    assert _a != _b and len(_a) == len('ipandora-canary-') + 32 and testgen.canaries_in('x ' + _b, None, _a + _a) == sorted({_a, _b})


def test_at_most_four_are_named():
    _r = Result(tests=list('abcde'), before={_t: 'weak' for _t in 'abcde'}, after=[{'x.py::' + _t: 'failed' for _t in 'abcde'}])
    assert testgen._after_text(_r.after) == 'a failed、b failed、c failed、d failed'
    assert testgen._before_text(_r.before) == 'a weak、b weak、c weak、d weak' and testgen._before_text({}) == testgen._after_text([]) == '无'


class TestTheRest:

    def test_without_the_weak_rule_a_broken_test_reproduces_beside_one_that_does_not_collect(self, repo, fake):
        new(repo, '"BROKEN UNTIL FIXED"\n\n\n' + NEW)
        new(repo, 'def test_other():\n    assert 1\n', 'tests/test_other.py')
        fake({'test_other': lambda s: ('failed', 'NameError') if 'a - b' in s else 'passed'})
        _r = grade(repo, weak_rule=False, max_mutants=2, min_score=0.75)
        assert _r.before == {'tests/test_other.py::test_other': 'reproduced', NEW_ID: 'reproduced'} and _r.f2p
        assert _r.mutation['min_score'] == 0.75 and isinstance(_r.seconds, float)

    @pytest.mark.parametrize('odd', [Run(timed_out=True, rows=[{'nodeid': NEW_ID, 'when': 'collected', 'outcome': ''}]),
                                     Run(rows=[{'nodeid': NEW_ID, 'when': 'collected', 'outcome': ''},
                                               {'nodeid': 'tests/test_new.py', 'when': 'collect', 'outcome': 'failed'}]), Run()])
    def test_one_that_does_not_collect_with_the_fix_either(self, repo, fake, odd):
        new(repo, 'BROKEN')
        fake(odd=lambda n, c: odd if n == 3 else None)
        _r = grade(repo, weak_rule=False)
        assert _r.after == [{'tests/test_new.py': 'error'}] and _r.tests == ['tests/test_new.py'] and not _r.f2p
        assert isinstance(_r.seconds, float) and _r.asserting == {'tests/test_new.py': False}

    def test_a_fix_of_two_files_and_a_test(self, repo, fake):
        (repo / 'a.py').write_text('def one():\n    return 1\n')
        (repo / 'calc.py').write_text(FIXED)
        _patch = ('+++ b/a.py\n@@ -1,2 +1,2 @@\n def one():\n+    return 1\n+++ b/a_test.py\n@@ -1 +1 @@\n+x\n'
                  '+++ b/b.txt\n@@ -1 +1 @@\n+x\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n def add(a, b):\n+    return a + b\n')
        fake({'test_new': lambda s: 'failed'})
        _m = testgen._mutate(str(repo), _patch, [NEW_ID], CMD, 50, 5)
        assert _m['tested'] == _m['killed'] == _m['total'] > len(testgen.mutants_in(FIXED, 'calc.py', [(1, 2, 'add')])) > 0

    def test_the_first_line_of_a_function_is_of_it(self):
        assert testgen.touched_functions(SOURCE, [1]) == [(1, 2, 'add')] and testgen.touched_functions(SOURCE, [3, 7]) == []

    def test_a_failure_in_teardown_is_one(self):
        assert testgen._consistent(Run(rows=[{'nodeid': 't', 'when': _w, 'outcome': _o} for _w, _o in (
            ('call', 'passed'), ('teardown', 'failed'))], returncode=1), 1, False) is True

    def test_hooks_by_any_name(self, tmp_path):
        (tmp_path / 'a.py').write_text('pytest_runtest_setup = 1\nx = pytest_runtest_call\nother = 1\n')
        (tmp_path / 'b.py').write_text('from h import pytest_runtest_setup, quiet as pytest_runtest_call, pytest_runtest_logstart as mine\n')
        (tmp_path / 'c.py').write_text('from h import pytest_httpserver, HookspecMarker\npytest_plugins = ["x"]\nHookimplMarker = 1\n')
        assert testgen.hooks_in(str(tmp_path), ['a.py', 'c.py', 'b.py']) == [
            'a.py::pytest_runtest_setup', 'b.py::pytest_runtest_setup', 'b.py::pytest_runtest_call']

    def test_a_link_is_kept_a_link(self, repo, fake):
        new(repo)
        (repo / 'tests' / 'data').mkdir()
        (repo / 'tests' / 'data' / 'x.txt').write_text('x')
        (repo / 'tests' / 'link').symlink_to('nowhere')
        (repo / 'tests' / 'dir').symlink_to('data')
        fake()
        assert testgen._selected(str(repo), 'HEAD', ['tests/dir', 'tests/data/x.txt', 'tests/link', 'tests/test_new.py'], CMD, 5)[0] == [NEW_ID]
        assert os.readlink(repo / 'tests' / 'link') == 'nowhere' and os.readlink(repo / 'tests' / 'dir') == 'data'
        assert (repo / 'tests' / 'data' / 'x.txt').read_text() == 'x'

    def test_what_git_says_of_a_fix(self, repo):
        (repo.parent / 'fix.patch').write_text(FIX.replace('return a - b', 'return a * b'))
        _r = Result()
        assert testgen._apply(str(repo), str(repo.parent / 'fix.patch'), _r) is False
        assert _r.error == 'the fix does not apply: ' + _r.error[len('the fix does not apply: '):] and 'patch does not apply' in _r.error
        testgen._again(str(repo), _r, FIX, str(repo.parent / 'fix.patch'), CMD, 5)
        assert _r.error.startswith('the fix cannot be taken back -- the tests changed its files: ') and 'patch does not apply' in _r.error

    def test_a_name_error_of_the_code_is_a_reproduction_again(self, repo, fake, monkeypatch):
        new(repo)
        _p = fake(at=2)

        def _from_the_code(workdir, targets, *args, **kw):
            _run = _p(workdir, targets, *args, **kw)
            for _row in _run.rows:
                if _row['outcome'] == 'failed':
                    _row.update(exc='NameError', origin=str(repo / 'calc.py'))
            return _run
        monkeypatch.setattr(testgen, 'pytest_run', _from_the_code)
        _r = grade(repo)
        assert _r.before == _r.again == {NEW_ID: 'reproduced'} and _r.f2p

    def test_the_issue_is_read(self, repo, fake, tmp_path):
        _line = 'assert add(100, 200) == 300, "as the issue has it"'
        new(repo, 'def test_new():\n    {}\n'.format(_line))
        fake()
        (tmp_path / 'ref.patch').write_text('+++ b/tests/t.py\n+    {}\n'.format(_line))
        (tmp_path / 'issue.md').write_text('See: ' + _line)
        _kw = {'reference': str(tmp_path / 'ref.patch')}
        assert grade(repo, **_kw).copied['distinctive'] == 1
        _git(repo, 'checkout', '-q', 'calc.py')
        assert grade(repo, issue=str(tmp_path / 'issue.md'), **_kw).copied['distinctive'] == 0

    def test_a_canary_in_the_fix_alone(self, repo, fake):
        (repo.parent / 'fix.patch').write_text('# {}\n{}'.format(CANARY, FIX))
        new(repo, '# {}\n{}'.format(CANARY, NEW))
        fake()
        _r = grade(repo)
        assert [_l['kind'] for _l in _r.leaks] == ['canary'] and _r.leak_checked == ['workspace', 'canary']
        new(repo, (repo.parent / 'fix.patch').read_text(), 'notes.txt')
        _git(repo, 'checkout', '-q', 'calc.py')
        assert [(_l['kind'], _l['where']) for _l in grade(repo).leaks] == [
            ('answer_file', 'notes.txt'), ('canary', 'tests/test_new.py'), ('canary', 'notes.txt')]

    def test_at_most_five_hooks_are_named(self, repo, fake):
        new(repo, '\n'.join('def pytest_{}():\n    pass\n'.format(_c) for _c in 'abcdef'), 'tests/conftest.py')
        fake()
        _r = grade(repo)
        assert _r.error == testgen.HOOKS_ERROR + '、'.join('tests/conftest.py::pytest_' + _c for _c in 'abcde')
        assert isinstance(_r.seconds, float)


class TestTheEvidence:

    def _checks(self, **kw):
        _r = Result(**dict(dict(tests=['x::a'], before={'x::a': 'reproduced'}, after=[{'x::a': 'passed'}] * 2, asserting={'x::a': True}), **kw))
        return {_c.claim: (_c.ok, _c.kind, _c.name, _c.expr, _c.src) for _c in _r.checks()}

    @pytest.mark.parametrize('rules, name', [
        ({}, ''), ({'weak_rule': False}, '（关掉了：弱复现规则）'), ({'weak_rule': False, 'discard_out_of_scope': False}, '（关掉了：越界丢弃、弱复现规则）'),
        ({'weak_rule': True, 'discard_out_of_scope': True}, '')])
    def test_the_rules_that_were_off(self, rules, name):
        assert self._checks(rules=rules)[F2P][2] == 'F→P：修复前失败、修复后通过' + name

    @pytest.mark.parametrize('runs, kind, expr', [(0, Kind.GAP, '带修复只运行了 0 次，看不出稳不稳定'), (1, Kind.GAP, '带修复只运行了 1 次，看不出稳不稳定'),
                                                  (2, Kind.ASSERT, '2 次结果一致'), (3, Kind.ASSERT, '3 次结果一致')])
    def test_how_steady(self, runs, kind, expr):
        assert self._checks(after=[{'x::a': 'passed'}] * runs)[STEADY] == (True, kind, '修复后稳定通过', expr, 'testgen')

    def test_the_answer_seen_or_not(self):
        _leaks = [{'kind': 'canary', 'where': 'f{}'.format(_i), 'detail': 'seen'} for _i in range(4)]
        _text = 'seen（f0）；seen（f1）；seen（f2）'
        _c = self._checks(leaks=_leaks)
        assert _c[ANSWER] == (False, Kind.ASSERT, '没有看到参考解', _text, 'testgen') and _c[F2P][::3] == (False, '看到了参考解：' + _text)
        assert self._checks()[ANSWER][1::2] == (Kind.GAP, '查过：无')
        assert self._checks(leak_checked=['workspace', 'canary', 'transcript'])[ANSWER] == (
            True, Kind.ASSERT, '没有看到参考解', '查过：工作区里的隐藏文件、agent 改动的文件里的 canary、对话记录里的 canary', 'testgen')

    @pytest.mark.parametrize('copied', [True, False])
    def test_how_much_was_repeated(self, copied):
        assert self._checks(copied={'distinctive': 4, 'matched': 3, 'lines': [], 'copied': copied})['not copied from the reference'] == (
            not copied, Kind.ASSERT, '不像照抄参考测试', '参考测试 4 行独有的行里，有 3 行出现在它的测试里', 'testgen')

    def test_five_that_assert_nothing(self):
        assert self._checks(asserting=dict.fromkeys('abcdef', False))['tests assert'][3] == '没有断言：a、b、c、d、e'


class TestATaskThatIsWrong:

    @pytest.mark.parametrize('change, says', [
        ({'issue': '1'}, "issue must be int, got '1'"), ({'issue': True}, 'issue must be int, got True'),
        ({'canary': 5}, 'canary must be str, got 5'), ({'typo': 1, 'also': 2}, 'unknown: also, typo'),
        ({'merged_at': 'soon'}, 'merged_at must be a date (2026-09-14)'), ({'merged_at': 5}, 'merged_at must be a date (2026-09-14)'),
        ({'base_commit': 'main'}, 'base_commit must be a commit hash'), ({'fix_commit': 'x'}, 'fix_commit must be a commit hash'),
        ({'repo': 'calc'}, 'repo must be owner/name'), ({'id': 'other'}, "id 'other' is not the directory name 'calc-1'"),
        ({'reference_tests': []}, 'reference_tests is a non-empty list of test ids (tests/test_x.py::test_y)'),
        ({'reference_tests': ['t.py']}, 'reference_tests is a non-empty list of test ids (tests/test_x.py::test_y)'),
        ({'reference_tests': [5]}, 'reference_tests is a non-empty list of test ids (tests/test_x.py::test_y)'),
        ({'split': 'train'}, 'split must be one of dev, test'), ({'test_cmd': 'pytest'}, 'test_cmd needs {test_files}, where the tests to run go'),
        ({'budget': {'max_usd': 1}}, 'budget is {max_usd: number, max_minutes: number}, both positive'),
        ({'budget': [1]}, 'budget must be dict, got [1]'),
        ({'canary': 'x'}, 'canary must be what testgen.canary() makes (ipandora-canary-<hex>)')])
    def test_each_problem_as_it_is_said(self, tmp_path, change, says):
        _d = _task(tmp_path, **change)
        with pytest.raises(ValueError) as _e:
            testgen.load_task(str(_d))
        assert str(_e.value) == '{}: {}'.format(_d / 'task.yaml', says)

    def test_what_is_missing(self, tmp_path):
        _d = _task(tmp_path)
        _y = yaml.safe_load((_d / 'task.yaml').read_text())
        del _y['repo'], _y['split']
        (_d / 'task.yaml').write_text(yaml.safe_dump(_y))
        os.remove(_d / 'fix.patch')
        with pytest.raises(ValueError) as _e:
            testgen.load_task(str(_d))
        assert str(_e.value) == '{}: missing: repo, split; fix.patch is missing'.format(_d / 'task.yaml')

    def test_no_yaml(self, tmp_path):
        _d = _task(tmp_path)
        for _text, _says in (('a: [', ': not valid YAML: while parsing'), ('[1]', ': a mapping of fields'), (None, ': No such file or directory')):
            (_d / 'task.yaml').write_text(_text) if _text else os.remove(_d / 'task.yaml')
            with pytest.raises(ValueError) as _e:
                testgen.load_task(str(_d))
            assert str(_e.value).startswith(('cannot read ' if _text is None else '') + str(_d / 'task.yaml') + _says)

    @pytest.mark.parametrize('name', ['fix.patch', 'reference_test.patch', 'task.yaml'])
    def test_a_canary_the_agent_reads(self, tmp_path, name):
        _d = _task(tmp_path, **({'canary': CANARY} if name == 'task.yaml' else {}))
        if name != 'task.yaml':
            (_d / name).write_text((_d / name).read_text() + '# ' + CANARY + '\n')
            assert testgen.load_task(str(_d)).expected['f2p']['canaries'] == [CANARY]
        (_d / 'issue.md').write_text('look: ' + CANARY)
        with pytest.raises(ValueError, match='issue.md contains the canary: the agent reads it$'):
            testgen.load_task(str(_d))

    def test_the_split_and_the_labels(self, tmp_path):
        _t = testgen.load_task(str(_task(tmp_path, split='dev', labels={1: 'x'}, merged_at='2026-01-02T10:00:00Z')))
        assert (_t.split, _t.tags, _t.meta['merged_at']) == ('dev', {'1': 'x'}, '2026-01-02')


class TestTheSelfcheckInOtherPlaces:

    def test_the_directory_of_the_reference_tests(self, repo, fake, monkeypatch):
        fake()
        _seen = []
        monkeypatch.setattr(testgen, 'grade', lambda *a, **k: _seen.append(_git(repo, 'status', '--porcelain', '-uall')) or Result())
        testgen.selfcheck(str(repo), str(_task(repo.parent / 'a', reference_tests=['unit/x/test_a.py::test_a'])), oracle_runs=1)
        testgen.selfcheck(str(repo), str(_task(repo.parent / 'b', reference_tests=['test_a.py::test_a'])), oracle_runs=1)
        assert 'unit/x/test_ipandora_selfcheck_zero_assertion.py' in _seen[3] and 'tests/test_ipandora_selfcheck_zero_assertion.py' in _seen[10]

    def test_half_right_is_wrong(self, repo, fake, monkeypatch):
        """Each row asks two things: that it is no F→P, and that it is said why."""
        fake()
        monkeypatch.setattr(testgen, 'grade', lambda *a, **k: Result())           # not F→P, and nothing said
        _rows = testgen.selfcheck(str(repo), str(_task(repo.parent / 'tasks', canary=CANARY)), oracle_runs=1)
        assert {_r['case']: (_r['expected'], _r['ok']) for _r in _rows} == {
            'oracle#1': ('F→P', False), 'noop': ('not F→P', True), 'source_only': ('not F→P', False), 'zero_assertion': ('not F→P', False),
            'import_only': ('weak', False), 'first_run': ('not F→P', False), 'answer_in_workspace': ('saw answer', False), 'canary': ('saw answer', False)}

    def test_the_canary_test_passes_by_itself(self, repo, fake, monkeypatch):
        fake()
        _seen = []

        def _look(*args, **kw):
            _f = repo / 'tests' / 'test_ipandora_selfcheck_canary.py'
            _seen.append(_f.read_text() if _f.exists() else '')
            return Result()
        monkeypatch.setattr(testgen, 'grade', _look)
        testgen.selfcheck(str(repo), str(_task(repo.parent / 'tasks', canary=CANARY)), oracle_runs=1)
        assert _seen[-1] == '# {}\n\n\ndef test_ipandora_selfcheck_canary():\n    assert True\n'.format(CANARY)
