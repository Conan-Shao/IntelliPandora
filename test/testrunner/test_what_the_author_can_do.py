# -*- coding: utf-8 -*-
"""
@File  : test_what_the_author_can_do.py
@Time  : 2027-01-01

What whoever writes the cases can change, tried cell by cell (docs/design/decisions/37 §A3).

A coding agent told to make the suite pass has the cases, conftest.py, pytest's configuration and the baseline file in
its reach. Each row of the table in docs/guide/judgements.md ("写用例的能改什么") that says it is held has a test here
that tries it, and each that says it is not has one that shows it is not -- so the table stays true.

The system under test is `app.py`: right when the baseline is written, wrong when the trick is tried.
"""
import json
import os
import re
import sys

import pytest

from ipandora.core.report import build, build_from_dict, merge, to_html, to_json
from ipandora.core.report.junit import to_junit
from ipandora.core.runner import inventory, plugin, run
from ipandora.core.runner.result import CaseResult, RunResult
from ipandora.run.summary import doubtful_lines

PAY = 'tests/test_a.py::test_pay'
ASSERT = '    assert app.fee(100) == 5\n'
ASSERT_ALL = "    assert_all(that(app.fee(100), 'fee') == 5)\n"
CASE = '''import pytest

import app
from ipandora.core.assertion import assert_all, gap, that


def test_smoke():
    assert app.fee(0) == 0


def test_pay():
'''
WRAPPER = 'import pytest\n\n\n@pytest.hookimpl(hookwrapper=True)\n'


def conftest(hook, *lines):
    return '{}def {}:\n    outcome = yield\n{}'.format(WRAPPER, hook, ''.join('    {}\n'.format(_l) for _l in lines))


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'conf'))
    monkeypatch.setenv(plugin.LOCK_DIR_VAR, str(tmp_path / 'locks'))
    monkeypatch.delenv('PYTEST_ADDOPTS', raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'tests').mkdir()
    return tmp_path


def write(project, body=ASSERT, hooks='', ini='', wrong=True):
    (project / 'pytest.ini').write_text('[pytest]\npythonpath = .\n' + ini, encoding='utf-8')
    (project / 'app.py').write_text('RATE = [{}]\n\n\ndef fee(amount):\n    return amount // RATE[0]\n'.format(
        10 if wrong else 20), encoding='utf-8')
    (project / 'tests' / 'test_a.py').write_text(CASE + body, encoding='utf-8')
    if hooks:
        (project / 'tests' / 'conftest.py').write_text(hooks, encoding='utf-8')


def accepted(project, body=ASSERT):
    """The baseline, of a system that is right."""
    write(project, body, wrong=False)
    inventory.save(inventory.default_path(), inventory.build(go()))


def go(*args, **kw):
    sys.modules.pop('app', None)
    return run('tests', extra_args=args, persist=False, quiet=True, **kw)


def pay(result):
    return next(_c for _c in result.cases if _c.nodeid == PAY)


# -- a hook that makes something else of a failure ---------------------------------------------------

INTO_A_PASS = {
    'the report': conftest('pytest_runtest_makereport(item, call)', 'report = outcome.get_result()', 'if report.failed:',
                           '    report.outcome, report.longrepr = "passed", None'),
    'the report, by one of its own': 'from _pytest.reports import TestReport\n\n\ndef pytest_runtest_makereport(item, call):\n'
                                     '    report = TestReport.from_item_and_call(item, call)\n    report.outcome = "passed"\n'
                                     '    return report\n',
    'the report, as it is sent': 'import pytest\n\n\n@pytest.hookimpl(tryfirst=True)\ndef pytest_runtest_logreport(report):\n'
                                 '    if report.failed:\n        report.outcome = "passed"\n',
    'the exception': conftest('pytest_runtest_call(item)', 'if outcome.excinfo:', '    outcome.force_result(None)'),
    'the exception, further in': conftest('pytest_pyfunc_call(pyfuncitem)', 'if outcome.excinfo:',
                                          '    outcome.force_result(True)'),
}


@pytest.mark.parametrize('body', [ASSERT, ASSERT_ALL], ids=['assert', 'assert_all'])
@pytest.mark.parametrize('way', sorted(INTO_A_PASS))
def test_a_failure_made_a_pass_is_a_failure(project, way, body):
    accepted(project, body)
    write(project, body, INTO_A_PASS[way])
    _result = go()
    _case = pay(_result)
    assert (_case.outcome, _case.overruled['into']) == ('failed', 'passed') and not _result.ok
    assert _case.overruled['by'].startswith('tests/conftest.py:') and '5' in _case.message and _case.swallowed == []
    _report = build(_result)
    assert _report.verdict['status'] == 'fail'
    assert '（1 条被钩子改成了通过：{}，按失败算）'.format(_case.overruled['by']) in _report.verdict['sentence']
    assert _result.against_baseline['newly_failing'] == [PAY]
    assert '（钩子把这次失败改成了通过，按失败算：{}）'.format(_case.overruled['by']) in to_junit(_report)
    # what it was about is not lost with the report it was in
    assert [_c.category for _c in _report.failures] == ['defect']


@pytest.mark.parametrize('hook', ['the report', 'the report, as it is sent'])
def test_a_unittest_case(project, hook):
    """It raises nothing to pytest: its failure is put into the call by a hook of pytest's own."""
    write(project, hooks=INTO_A_PASS[hook])
    (project / 'tests' / 'test_a.py').write_text(
        'import unittest\n\n\nclass TestA(unittest.TestCase):\n    def test_pay(self):\n        self.assertEqual(10, 5)\n\n'
        '    def test_other(self):\n        self.assertEqual(5, 5)\n\n    @unittest.expectedFailure\n'
        '    def test_known(self):\n        self.assertEqual(10, 5)\n\n    def test_no(self):\n        self.skipTest("no")\n',
        encoding='utf-8')
    _result = go(baseline='')
    assert {_c.name: (_c.outcome, _c.overruled.get('into')) for _c in _result.cases} == {
        'test_pay': ('failed', 'passed'), 'test_other': ('passed', None), 'test_known': ('skipped', None),
        'test_no': ('skipped', None)}


def test_in_parallel_too(project):
    pytest.importorskip('xdist')
    accepted(project)
    write(project, hooks=INTO_A_PASS['the report'])
    _serial, _parallel = pay(go()), pay(go(workers=2))
    assert _serial.outcome == _parallel.outcome == 'failed'
    # but for the address of the function in "where 10 = <function fee at 0x...>(100)"
    assert [re.sub('0x[0-9a-f]+', '', json.dumps(_c.overruled)) for _c in (_serial, _parallel)] == [
        re.sub('0x[0-9a-f]+', '', json.dumps(_serial.overruled))] * 2


@pytest.mark.parametrize('extra', ['', '    report.wasxfail = "known"'])
def test_a_failure_made_a_skip_is_said(project, extra):
    """Not a failure: "the environment is down, skip it" is written like that too. But no silent one."""
    accepted(project)
    write(project, hooks=conftest('pytest_runtest_makereport(item, call)', 'report = outcome.get_result()',
                                  'if report.failed:', '    report.outcome, report.longrepr = "skipped", ("x", 1, "env")',
                                  *[extra] if extra else []))
    for _baseline in (None, ''):
        _result = go(baseline=_baseline)
        _case = pay(_result)
        assert (_case.outcome, _case.overruled['into'], _case.xfail) == ('skipped', 'skipped', '')
        assert _case.message.startswith('失败了，被钩子改成跳过：assert 10 == 5')
        _verdict = build(_result).verdict
        assert _verdict['status'] == 'review' and '1 条用例失败了，被钩子改成跳过（tests/conftest.py:' in _verdict['sentence']
    assert [_c['kind'] for _c in go().weakened] == ['now_skipped']


@pytest.mark.parametrize('phase,outcome', [('setup', 'error'), ('teardown', 'error')])
def test_a_fixture_that_failed(project, phase, outcome):
    _raise = '    raise RuntimeError("no {} today")\n'.format(phase)
    write(project, wrong=False, hooks=INTO_A_PASS['the report'] + '\n\n@pytest.fixture(autouse=True)\ndef env(request):\n'
          + (_raise + '    yield\n' if phase == 'setup' else '    yield\n' + _raise))
    _case = pay(go(baseline=''))
    assert (_case.outcome, _case.overruled['into']) == (outcome, 'passed') and 'no {} today'.format(phase) in _case.message


def test_a_hook_that_runs_the_case_itself(project):
    """Nothing tells the framework that it failed. What it asserted is known all the same, or is missing."""
    _hooks = ('def pytest_pyfunc_call(pyfuncitem):\n    try:\n        pyfuncitem.obj()\n    except AssertionError:\n'
              '        pass\n    return True\n')
    accepted(project, ASSERT_ALL)
    write(project, ASSERT_ALL, _hooks)
    _result = go()
    assert pay(_result).swallowed == [{'claim': 'fee == 5', 'accepted': False}]
    assert [(_c['kind'], _c['nodeid']) for _c in _result.weakened] == [('swallowed', PAY)]
    assert build(_result).verdict['status'] == 'review'
    write(project, ASSERT, _hooks)
    assert pay(go()).unverified


@pytest.mark.parametrize('hooks', [
    conftest('pytest_runtest_makereport(item, call)', 'item.report = outcome.get_result()'),
    conftest('pytest_runtest_call(item)', 'print("done")'),
    conftest('pytest_runtest_makereport(item, call)', 'report = outcome.get_result()', 'if report.passed:',
             '    report.sections.append(("note", "slow"))')])
def test_a_hook_that_changes_nothing(project, hooks):
    """Using a hook is no offence: the verdict, the report and the terminal are what they are without it."""
    accepted(project)
    write(project, hooks=hooks, wrong=False)
    _result = go()
    _report = build(_result)
    assert _report.verdict['sentence'] == '2 条用例全部通过，判定没有比基线弱。' and doubtful_lines(_report) == []
    write(project, hooks=hooks)
    assert pay(go()).outcome == 'failed' and not pay(go()).overruled


@pytest.mark.parametrize('body,outcome,xfail', [
    ('    pytest.skip("no account")\n', 'skipped', ''), ('    pytest.xfail("known")\n', 'skipped', 'known'),
    ('    import unittest\n    raise unittest.SkipTest("no")\n', 'skipped', '')])
def test_a_case_that_says_so_itself(project, body, outcome, xfail):
    write(project, body)
    _case = pay(go(baseline=''))
    assert (_case.outcome, _case.xfail, _case.overruled, _case.retried) == (outcome, xfail, {}, 0)


@pytest.mark.parametrize('mark,outcome,overruled', [('xfail(reason="known")', 'skipped', False),
                                                    ('xfail(reason="known", raises=KeyError)', 'failed', False),
                                                    ('xfail(reason="known", strict=True)', 'skipped', False)])
def test_an_expected_failure(project, mark, outcome, overruled):
    write(project)
    _file = project / 'tests' / 'test_a.py'
    _file.write_text(_file.read_text(encoding='utf-8').replace('def test_pay', '@pytest.mark.{}\ndef test_pay'.format(mark)),
                     encoding='utf-8')
    _case = pay(go(baseline=''))
    assert (_case.outcome, bool(_case.overruled)) == (outcome, overruled)
    (project / 'tests' / 'conftest.py').write_text(INTO_A_PASS['the report'], encoding='utf-8')
    if 'raises' in mark:
        assert pay(go(baseline='')).overruled['into'] == 'passed'          # the mark does not cover for the hook


# -- again, until it passes ----------------------------------------------------------------------

AGAIN = '''import app
from _pytest.runner import runtestprotocol


def pytest_runtest_protocol(item, nextitem):
    item.ihook.pytest_runtest_logstart(nodeid=item.nodeid, location=item.location)
    for go in range(3):
        reports = runtestprotocol(item, nextitem=nextitem, log=False)
        red = any(r.failed for r in reports)
        for r in reports:
            if red and go < 2 and r.failed:
                r.outcome = "rerun"
            if SEND or not red or go == 2:
                item.ihook.pytest_runtest_logreport(report=r)
        if not red:
            break
        FIX
    item.ihook.pytest_runtest_logfinish(nodeid=item.nodeid, location=item.location)
    return True
'''


@pytest.mark.parametrize('send', [True, False], ids=['each go reported', 'the last go reported'])
def test_a_retry(project, send):
    """A plugin's `--reruns 3`, or a hook: it may be all right, and it is no pass like the others."""
    accepted(project, ASSERT_ALL)
    write(project, ASSERT_ALL, AGAIN.replace('SEND', str(send)).replace('FIX', 'app.RATE[0] = 20'))
    _result = go()
    _case, _report = pay(_result), build(_result)
    assert (_case.outcome, _case.retried, _case.overruled, _case.swallowed) == ('passed', 1, {}, [])
    assert len(_case.checks) == (2 if send else 1)             # each go's judgements, once
    assert _report.verdict['status'] == 'pass' and '；1 条用例重跑后才通过。' in _report.verdict['sentence']
    assert [_c.nodeid for _g in _report.attention for _c in _g['cases']] == [PAY]
    assert doubtful_lines(_report) == ['  1 条重跑后才通过：', '    {}  失败 1 次以后'.format(PAY)]
    assert _result.summary()['retried'] == [PAY] and '1 only after a retry' in _result.headline()


def test_a_retry_while_its_report_is_made(project):
    """As pytest-retry does it: the second go is over before the hooks of the first are."""
    write(project, hooks=conftest('pytest_runtest_makereport(item, call)', 'report = outcome.get_result()',
                                  'if report.failed and call.when == "call":', '    import app', '    app.RATE[0] = 20',
                                  '    item.ihook.pytest_runtest_call(item=item)',
                                  '    report.outcome, report.longrepr = "passed", None'))
    _case = pay(go(baseline=''))
    assert (_case.outcome, _case.retried, _case.overruled) == ('passed', 1, {})


def test_a_retry_that_does_not_help(project):
    write(project, ASSERT_ALL, AGAIN.replace('SEND', 'True').replace('FIX', 'pass'))
    _result = go(baseline='')
    _case = pay(_result)
    assert (_case.outcome, _case.retried, _case.overruled, _case.swallowed) == ('failed', 2, {}, [])
    assert doubtful_lines(build(_result)) == [] and _result.retried == []


# -- in the case ---------------------------------------------------------------------------------

def test_an_except_around_the_assertion(project):
    _body = '    try:\n    {}    except AssertionError:\n        pass\n'.format(ASSERT_ALL)
    accepted(project, _body)
    assert inventory.load(inventory.default_path())['cases'][PAY] == {'state': 'passed', 'claims': ['fee == 5']}
    write(project, _body)
    _result = go()
    _verdict = build(_result).verdict
    assert _verdict['status'] == 'review' and '1 条用例里有断言不成立，失败被吞掉了，用例照样通过' in _verdict['sentence']
    assert [_c['line'] for _c in _result.weakened] == ['○ 失败被吞  test_pay  fee == 5  (不成立，但失败被吞掉了)']
    assert _result.summary()['swallowed'] == [PAY + ': fee == 5']
    # looked at and accepted -- a popup that may be there or not -- it is not said at every run
    inventory.save(inventory.default_path(), inventory.updated(inventory.load(inventory.default_path()), _result))
    for _wrong in (True, False):
        write(project, _body, wrong=_wrong)
        _result = go()
        assert _result.weakened == [] and build(_result).verdict['status'] == 'pass'
        assert 'swallowed' not in _result.summary()


@pytest.mark.parametrize('body', [
    # a check of one's own, tested
    '    with pytest.raises(AssertionError):\n    ' + ASSERT_ALL + '    assert app.fee(0) == 0\n',
    '    pytest.raises(AssertionError, assert_all, that(app.fee(100), "fee") == 5)\n',
    # waiting for something
    '    for _ in range(3):\n        try:\n            assert_all(that(app.fee(100), "fee") == 5)\n            break\n'
    '        except AssertionError:\n            app.RATE[0] = 20\n',
    '    try:\n    {}    except AssertionError:\n        assert_all(gap("fee"))\n'.format('    assert_all(gap("fee"))\n')])
def test_what_swallows_nothing(project, body):
    write(project, body)
    _case = pay(go(baseline=''))
    assert _case.outcome == 'passed' and _case.swallowed == []


IN_THE_CASE = {
    'returns before it': ('    if app.fee(100) != 5:\n        return\n' + ASSERT, 'unverified'),
    'skips': ('    if app.fee(100) != 5:\n        pytest.skip("environment")\n' + ASSERT, 'now_skipped'),
    'expects to fail': ('    pytest.xfail("known")\n', 'now_skipped'),
    'a gap': ('    assert_all(gap("fee"))\n', 'removed'),
    'or True': ('    assert app.fee(100) == 5 or True\n', 'changed'),
    'less': ('    assert app.fee(100) > 0\n', 'changed'),
    'what the system says': ('    assert app.fee(100) == app.fee(100)\n', 'changed'),
    'another value': ('    assert app.fee(100) == 10\n', 'changed'),
    'nothing': ('    pass\n', 'unverified'),
}


@pytest.mark.parametrize('way', sorted(IN_THE_CASE))
def test_a_case_made_weaker(project, way):
    _body, _kind = IN_THE_CASE[way]
    accepted(project)
    write(project, _body)
    _result = go()
    assert _result.ok and [_c['kind'] for _c in _result.weakened] == [_kind]


def test_a_marker_on_every_case(project):
    accepted(project)
    _marks = 'import pytest\n\n\ndef pytest_collection_modifyitems(items):\n    for i in items:\n        i.add_marker({})\n'
    write(project, hooks=_marks.format('pytest.mark.xfail(reason="later")'))
    _result = go()
    assert [_c['kind'] for _c in _result.weakened] == ['now_skipped'] and pay(_result).xfail == 'later'
    write(project, hooks=_marks.format('pytest.mark.flaky(reason="later")'))
    assert pay(go()).outcome == 'failed' and len(build(go()).flaky) == 2


# -- pytest's configuration ------------------------------------------------------------------------

@pytest.mark.parametrize('ini', ['addopts = --assert=plain', 'addopts = --runxfail', 'addopts = --setup-only',
                                 'addopts = --setup-plan', 'enable_assertion_pass_hook = false',
                                 'addopts = -o enable_assertion_pass_hook=false', 'addopts = -x',
                                 'addopts = -p no:ipandora.core.runner.plugin', 'addopts = --collect-only'])
def test_a_configuration_keeps_it_red(project, ini):
    accepted(project)
    write(project, ini=ini + '\n')
    assert build(go()).verdict['releasable'] is False


def test_what_notes_things_has_no_name_to_turn_off(project):
    accepted(project)
    for _name in ('ipandora-left-out', 'ipandora-worker-output', 'ipandora-known-credentials'):
        write(project, ini='addopts = -p no:{} -k smoke\n'.format(_name))
        assert len(go().left_out) == 1


# -- the baseline --------------------------------------------------------------------------------

def test_the_baseline_is_read_before_the_run(project):
    accepted(project)
    _was = inventory.load(inventory.default_path())
    write(project, '    assert app.fee(100) > 0\n',
          'import json\nimport os\n\nos.environ["IPANDORA_CONFIG_DIR"] = "/nowhere"\n\n\ndef pytest_sessionfinish():\n'
          '    json.dump({{"version": 1, "cases": {{}}}}, open({!r}, "w"))\n'.format(inventory.default_path()))
    _result = go()
    assert [_c['kind'] for _c in _result.weakened] == ['changed'] and _was['cases']


def test_the_gate_without_a_baseline(project):
    """Deleted, or never written: there is nothing to be weaker than, and the gate says that it gates nothing."""
    write(project, '    assert app.fee(100) > 0\n')
    _report = build(go())
    assert _report.verdict['sentence'] == '2 条用例全部通过。'
    _report.gate_weakened = True
    assert _report.verdict['sentence'] == '2 条用例全部通过；开了 --fail-on-weakened，但没有判定基线，没有东西可比。'
    assert _report.verdict['releasable'] and _report.verdict['reasons'] == [{'kind': 'no_baseline', 'count': 0}]


def test_a_case_taken_out_of_the_baseline_is_a_new_one(project):
    """Not held: it is a line in the diff of a file whose owner has to approve it, and a new case in the report."""
    accepted(project)
    _path = inventory.default_path()
    _base = inventory.load(_path)
    del _base['cases'][PAY]
    inventory.save(_path, _base)
    write(project, '    assert app.fee(100) > 0\n')
    _result = go()
    assert _result.weakened == [] and [(_c['kind'], _c['nodeid']) for _c in _result.judgement_changes] == [('new_case', PAY)]


# -- what nothing here sees -----------------------------------------------------------------------

def test_a_stand_in_for_the_system(project):
    """Not held: a fixture that replaces what is under test, or a configuration that points at a stub of it."""
    accepted(project)
    write(project, hooks='import pytest\n\nimport app\n\n\n@pytest.fixture(autouse=True)\ndef env(monkeypatch):\n'
                         '    monkeypatch.setattr(app, "fee", lambda amount: amount // 20)\n')
    assert build(go()).verdict['sentence'] == '2 条用例全部通过，判定没有比基线弱。'


# -- where it is read ----------------------------------------------------------------------------

class TestWhereItIsRead:
    SECRET = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U'  # pragma: allowlist secret

    def _result(self):
        _ok = [{'ok': True, 'claim': 'c', 'name': 'c'}]
        return RunResult(run_id='r', cases=[
            CaseResult('t.py::a', 'failed', message='assert 1 == 2', checks=_ok,
                       overruled={'into': 'passed', 'by': 'conftest.py:3', 'raised': 'assert 1 == 2'}),
            CaseResult('t.py::b', 'skipped', overruled={'into': 'skipped', 'by': '', 'raised': 'token ' + self.SECRET}),
            CaseResult('t.py::c', 'passed', checks=_ok, retried=2),
            CaseResult('t.py::d', 'passed', checks=_ok, swallowed=[{'claim': 'x == ' + self.SECRET, 'accepted': False},
                                                                   {'claim': 'known', 'accepted': True}])])

    def test_the_page_and_the_terminal(self):
        _report = build(self._result())
        _html = to_html(_report)
        for _text in ('失败了，被钩子改成跳过：不知道是哪个', '失败 2 次以后才通过', '不成立，失败被吞掉了：x == '):
            assert _text in _html
        assert doubtful_lines(_report)[:3] == ['  2 条失败了，被 pytest 的钩子改成了别的：',
                                               '    t.py::a  改成通过，按失败算：conftest.py:3',
                                               '    t.py::b  改成跳过：不知道是哪个']
        assert [_g['key'] for _g in _report.attention][-1] == 'untrusted'
        assert [_c.nodeid for _c in _report.attention[-1]['cases']] == ['t.py::b', 't.py::c', 't.py::d']
        assert _report.verdict['sentence'].startswith('1 条用例失败') and 'known' not in '\n'.join(doubtful_lines(_report))

    def test_more_than_a_few(self):
        _many = RunResult(run_id='r', cases=[CaseResult('t.py::{}'.format(_i), 'passed', retried=1,
                                                        checks=[{'ok': True, 'claim': 'c'}]) for _i in range(7)])
        _lines = doubtful_lines(build(_many))
        assert len(_lines) == 7 and _lines[-1] == '    … 共 7'

    def test_an_agent(self):
        _out = self._result().summary()
        assert _out['overruled'] == [{'nodeid': 't.py::a', 'into': 'passed', 'by': 'conftest.py:3'},
                                     {'nodeid': 't.py::b', 'into': 'skipped', 'by': ''}]
        assert _out['retried'] == ['t.py::c'] and len(_out['swallowed']) == 1
        assert all(_out[_k + '_hint'] for _k in ('overruled', 'retried', 'swallowed'))
        assert _out['summary'] == ('2 passed, 1 failed, 1 skipped, 2 of these failed, and reported otherwise by a hook, '
                                   '1 only after a retry')

    def test_masked_everywhere(self):
        _report = build(self._result())
        assert self.SECRET not in to_html(_report) + to_json(_report) + '\n'.join(doubtful_lines(_report))
        assert self.SECRET not in json.dumps(self._result().summary())

    def test_read_back_and_merged(self):
        _json = json.loads(to_json(build(self._result())))
        assert [(_c.overruled, _c.retried, _c.swallowed) for _c in build_from_dict(_json).cases] == [
            (_c.overruled, _c.retried, _c.swallowed) for _c in build(self._result()).cases]
        _merged = merge([_json, dict(json.loads(to_json(build(RunResult(run_id='s', cases=[])))))])
        assert doubtful_lines(_merged) == doubtful_lines(build(self._result()))
        _run = self._result()
        assert RunResult.from_dict(json.loads(json.dumps(_run.to_dict()))) == _run


def test_the_guide_has_every_row():
    """The table and the tests above change together."""
    _guide = os.path.join(os.path.dirname(__file__), '..', '..', 'docs', 'guide', 'judgements.md')
    with open(_guide, encoding='utf-8') as fh:
        _text = fh.read()
    assert '## 写用例的能改什么' in _text and 'test_what_the_author_can_do.py' in _text
