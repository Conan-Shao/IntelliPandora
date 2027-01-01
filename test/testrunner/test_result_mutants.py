# -*- coding: utf-8 -*-
"""
@File  : test_result_mutants.py
@Time  : 2026-12-17

What mutation testing found unguarded in core/runner/result.py
(docs/design/decisions/32 §A2): a run read back from the run store
(`explain_failure` reads it) was never compared with the run that was
written. Every field could have been read as its default and no test would
have failed.
"""
import json

from ipandora.core.runner import store
from ipandora.core.runner.result import SUMMARY_LIST_MAX, CaseResult, RunResult


def _everything():
    return RunResult(
        run_id='run-1', selector='tests/api', env='staging', duration=12.5, exit_code=1,
        collect_error='ImportError: x', deselected=['t.py::flaky'], narrowed=True,
        coverage=[{'role': ['admin', 'guest']}], baseline='conf/judgements.json',
        judgement_changes=[{'kind': 'removed', 'nodeid': 't.py::a', 'weakening': True}],
        against_baseline={'newly_failing': ['t.py::a'], 'no_passing_record': [], 'new_cases': []},
        cases=[CaseResult(nodeid='t.py::a', outcome='failed', duration=0.5, message='fee = 120', detail='Traceback',
                          checks=[{'name': 'fee', 'claim': 'fee <= 100', 'ok': False, 'kind': 'assert'}],
                          exchanges=[{'method': 'GET', 'url': 'http://x/'}], dims={'role': 'admin'}, flaky='',
                          title='退款', judgeable=True, artifacts=[{'kind': 'trace', 'path': 'a/trace.zip'}],
                          locators={'#buy': {'tag': 'button'}}, locator_failures=[{'selector': '#x'}],
                          faults=[{'kind': 'latency'}]),
               CaseResult(nodeid='t.py::b', outcome='passed', judgeable=False)])


class TestReadBack:

    def test_a_run_reads_back_as_it_was_written(self):
        _run = _everything()
        assert RunResult.from_dict(json.loads(json.dumps(_run.to_dict()))) == _run

    def test_through_the_store(self, tmp_path, monkeypatch):
        monkeypatch.setattr(store, 'runs_dir', lambda: str(tmp_path))
        _run = _everything()
        store.save(_run)
        assert store.load('run-1') == _run

    def test_what_an_older_file_left_out_is_its_default(self):
        assert RunResult.from_dict({}) == RunResult(run_id='')
        _back = RunResult.from_dict({'run_id': 'r', 'deselected': None, 'coverage': None, 'judgement_changes': None,
                                     'against_baseline': None})
        assert (_back.deselected, _back.coverage, _back.judgement_changes, _back.against_baseline) == ([], [], [], {})
        assert _back.narrowed is False and _back.duration == 0.0 and _back.exit_code == 0


def _changes():
    from ipandora.core.runner.inventory import ADDED, REMOVED, Finding
    return [Finding(REMOVED, 't.py::a', before='fee <= 100').to_dict(),
            Finding(ADDED, 't.py::b', after='fee <= 50').to_dict()]


class TestWhatAnAgentReads:

    def test_a_failed_run_with_every_section(self):
        _run = _everything()
        _run.judgement_changes = _changes()
        _run.against_baseline = {'newly_failing': ['t.py::a'], 'no_passing_record': ['t.py::c'], 'new_cases': []}
        _run.collect_error = ''
        _run.cases.append(CaseResult(nodeid='t.py::u', outcome='passed', checks=[]))
        assert _run.summary() == {
            'run_id': 'run-1', 'selector': 'tests/api', 'env': 'staging', 'ok': False,
            'summary': '2 passed, 1 failed, 1 unverified', 'duration': 12.5,
            'totals': {'total': 3, 'passed': 2, 'failed': 1, 'skipped': 0, 'error': 0, 'unverified': 1},
            'unverified': ['t.py::u'],
            'unverified_hint': 'these passed without making any judgement -- add assertions, or declare gap() if '
                               'the omission is deliberate',
            'judgements_weakened': True,
            # only the weakening: what the agent has to answer for
            'judgement_changes': ['- 删除  a  fee <= 100'],
            'judgement_hint': 'judgements got weaker than the baseline (conf/judgements.json). If that is '
                              'intended, a person should review it and accept it with `ipandora run '
                              '--update-baseline`; otherwise restore them.',
            'newly_failing': ['t.py::a'],
            'newly_failing_hint': 'these passed in the committed baseline and fail now',
            'no_passing_record': ['t.py::c'],
            'no_passing_record_hint': 'the committed baseline never saw these pass -- most likely cases just '
                                      'written. Triage cannot see a wrong expectation: check it against the '
                                      'requirement, not against what the system returned',
            'failures': [{'case': 'a', 'nodeid': 't.py::a', 'outcome': 'failed', 'message': 'fee = 120'}],
            'detail_hint': 'call explain_failure("run-1") for the full context'}

    def test_changes_without_a_weakening_are_all_listed(self):
        _run = RunResult(run_id='r', judgement_changes=_changes()[1:], duration=1.23456)
        _out = _run.summary()
        assert (_out['judgements_weakened'], _out['judgement_changes'], 'judgement_hint' in _out) == \
            (False, ['+ 新增  b  fee <= 50'], False)
        assert _out['duration'] == 1.235

    def test_judgements_never_asserted_the_ones_that_do_not_hold_first(self):
        _run = RunResult(run_id='r', cases=[
            CaseResult('t.py::a', 'passed', unasserted=[
                {'claim': 'a == 1', 'ok': True, 'expr': '', 'at': 't.py:3'},
                {'claim': 'b == 2', 'ok': False, 'expr': 'b = 1 (expected 2)', 'at': 't.py:4'}]),
            CaseResult('t.py::c', 'passed', unasserted=[
                {'claim': 'c', 'ok': False, 'expr': 'x' * 500, 'at': ''},
                {'claim': 'mail', 'ok': True, 'expr': 'password=hunter2hunter2', 'at': 't.py:9'}])])
        _out = _run.summary()
        assert _out['unasserted'] == [
            't.py:4 [does NOT hold] b == 2 | b = 1 (expected 2)',
            ('t.py::c [does NOT hold] c | ' + 'x' * 500)[:400],
            't.py:3 [holds] a == 1', _out['unasserted'][3]]
        assert 'hunter2' not in _out['unasserted'][3]
        assert _out['unasserted_hint'] == ('the case made these judgements and never asserted them, so they decided '
                                           'nothing -- pass them to assert_all(), or drop the line')
        assert _out['ok'] is True

    def test_failures_without_a_baseline(self):
        _failed = RunResult(run_id='r', cases=[CaseResult('t.py::a', 'failed', message='fee = 120')])
        assert _failed.summary()['no_baseline_hint'] == (
            'no judgement baseline to tell which of these ever passed. Triage cannot see a wrong expectation: for a case '
            'just written, check it against the requirement, not against what the system returned')
        _failed.baseline = 'conf/judgements.json'
        assert 'no_baseline_hint' not in _failed.summary()
        assert 'no_baseline_hint' not in RunResult(run_id='r', cases=[CaseResult('t.py::a', 'passed')]).summary()

    def test_a_long_list_of_them_is_cut(self):
        _run = RunResult(run_id='r', cases=[CaseResult('t.py::a', 'passed', unasserted=[
            {'claim': str(_i), 'ok': True, 'expr': '', 'at': 't.py:1'} for _i in range(500)])])
        assert len(_run.summary()['unasserted']) == SUMMARY_LIST_MAX
        assert 'unasserted' not in RunResult(run_id='r', cases=[CaseResult('t.py::a', 'passed')]).summary()

    def test_a_run_that_did_not_collect(self):
        _out = RunResult(run_id='r', collect_error='E' * 500, cases=[CaseResult('t.py::a', 'failed')]).summary()
        assert _out['collect_error'] == 'E' * 400 and 'failures' not in _out and _out['ok'] is False

    def test_the_whole_record(self):
        _d = _everything().to_dict()
        assert [_k for _k in _d] == ['run_id', 'selector', 'env', 'duration', 'exit_code', 'collect_error',
                                     'deselected', 'narrowed', 'coverage', 'baseline', 'judgement_changes',
                                     'against_baseline', 'unfinished', 'left_out', 'scope', 'totals', 'cases']
        assert _d['totals'] == {'total': 2, 'passed': 1, 'failed': 1, 'skipped': 0, 'error': 0}


class TestEveryLineAnAgentReads:
    """Word for word: an agent acts on these, and a hint that lost a word is a different instruction."""

    def _run(self, **kw):
        _ok = {'ok': True, 'claim': 'c', 'name': 'c', 'kind': 'assert'}
        return RunResult(run_id='r', cases=[
            CaseResult('t.py::gap', 'passed', checks=[{'kind': 'gap', 'name': 'g', 'ok': True}]),
            CaseResult('t.py::miss', 'passed', checks=[_ok], faults=[{'missed': True, 'description': 'latency'}]),
            CaseResult('t.py::hook', 'failed', message='m', overruled={'into': 'passed', 'by': 'conftest.py:3', 'raised': 'm'}),
            CaseResult('t.py::again', 'passed', checks=[_ok], retried=1),
            CaseResult('t.py::eaten', 'passed', checks=[_ok], swallowed=[{'claim': 'x == 1', 'accepted': False},
                                                                         {'claim': 'known', 'accepted': True}]),
            CaseResult('t.py::left', 'passed', checks=[_ok], unasserted=[{'ok': False}])], **kw)

    def test_all_of_it(self):
        _out = self._run(
            unfinished={'why': 'stopped', 'not_run': 2}, baseline='b.json',
            left_out=[{'by': '-k x', 'where': '', 'origin': 'command', 'kind': 'case', 'count': 3, 'cases': ['t.py::n']},
                      {'by': 'addopts = -k y', 'where': 'pytest.ini:2', 'origin': 'config', 'kind': 'case', 'count': 1,
                       'cases': ['t.py::o']}]).summary()
        assert _out['summary'] == (
            '5 passed, 1 failed, 1 with only gaps, 1 of these failed, and reported otherwise by a hook, 1 only after a '
            'retry, 1 whose fault was never hit, stopped before the end, 2 did not run, 1 cases left out, not by the '
            'command line')
        assert _out['totals'] == {'total': 6, 'passed': 5, 'failed': 1, 'skipped': 0, 'error': 0, 'unverified': 0, 'gap': 1}
        assert {_k: _v for _k, _v in _out.items() if _k not in (
            'run_id', 'selector', 'env', 'ok', 'summary', 'duration', 'totals', 'failures', 'detail_hint')} == {
            'gap_only': ['t.py::gap'],
            'gap_only_hint': 'these passed with nothing but gaps -- they judged nothing, and are not in the pass rate',
            'missed_fault': ['t.py::miss'],
            'missed_fault_hint': 'no traffic met the fault these injected: the system under test does not go through it. '
                                 'Not passes -- see `faults` in each case',
            'overruled': [{'nodeid': 't.py::hook', 'into': 'passed', 'by': 'conftest.py:3'}],
            'overruled_hint': 'these failed, and a pytest hook in the project reported them as something else. Turned into '
                              'a pass they count as failed: fix what failed, or the hook',
            'retried': ['t.py::again'],
            'retried_hint': 'these failed first and passed when run again: say so, a retry hides what is unstable',
            'swallowed': ['t.py::eaten: x == 1'],
            'swallowed_hint': 'asserted, did not hold, and the case passed: an `except` or a hook took the failure. '
                              'Nothing was judged there',
            'unasserted': ['t.py::left [does NOT hold] '],
            'unasserted_hint': 'the case made these judgements and never asserted them, so they decided nothing -- '
                               'pass them to assert_all(), or drop the line',
            'not_selected': 3,
            'left_out': [{'by': 'addopts = -k y', 'where': 'pytest.ini:2', 'count': 1, 'what': 'cases', 'first': ['t.py::o']}],
            'left_out_hint': 'these are there and did not run, and nobody asked for that on the command line: say so when '
                             'you report this run, and do not call the suite green',
            'unfinished': 'stopped', 'not_run': 2,
            'unfinished_hint': 'the run stopped before its last case: what did not run is neither passed nor failed'}

    def test_what_is_not_known_of_the_end(self):
        _out = self._run(unfinished={'running': ['t.py::x']}).summary()
        assert (_out['unfinished'], _out['not_run']) == ('', 0) and ', 0 did not run' in _out['summary']
