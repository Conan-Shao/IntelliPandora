# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : test_nothing_judged.py
@Time  : 2026-12-28

A run in which cases judged nothing (docs/design/decisions/36 §A3): what the report says of them, and
`--fail-on-unverified`. One judgement at a time: test/testassertion/test_nothing_to_judge.py.
"""
import json
import os
import subprocess
import sys

import pytest

from ipandora.core.report import build
from ipandora.core.report.junit import to_junit
from ipandora.core.report.model import ReportCase, ReportData, Status
from ipandora.core.runner import inventory, run
from ipandora.core.runner.result import CaseResult

HEAD = 'import pytest\nfrom ipandora.core.assertion import assert_all, gap, require, that\n\n\n'
GOOD = 'def test_good():\n    assert_all(that(1) == 1)\n\n\n'
GAPS = 'def test_gaps():\n    assert_all(gap("the row in the database"))\n\n\n'
MIXED = 'def test_mixed():\n    assert_all(that(1) == 1, gap("the row"))\n\n\n'
EMPTY = 'def test_empty():\n    assert_all([that(x) > 0 for x in []])\n\n\n'
BESIDE = 'def test_beside():\n    assert_all(that(1) == 1, [that(x) > 0 for x in []])\n\n\n'
SKIPPED = 'def test_skipped():\n    pytest.skip("no account")\n\n\n'


@pytest.fixture(autouse=True)
def no_project_baseline(monkeypatch, tmp_path):
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'no-conf'))


def suite(tmp_path, *cases):
    _file = tmp_path / 'test_s.py'
    _file.write_text(HEAD + ''.join(cases), encoding='utf-8')
    return str(_file)


def ran(tmp_path, *cases):
    return run(suite(tmp_path, *cases), persist=False, quiet=True, baseline='')


class TestTheReport:

    def test_a_case_with_nothing_but_gaps_is_no_pass(self, tmp_path):
        """It read "可以放行：1 条用例全部通过", 100%: a history in which nothing was read, a device without a baseline."""
        _result = ran(tmp_path, GAPS)
        _report = build(_result)
        assert [_c.status for _c in _report.cases] == [Status.GAP]
        assert (_report.verdict['status'], _report.pass_rate) == ('review', 'n/a')
        assert _report.verdict['sentence'] == '1 条用例只有未覆盖的判定，什么都没判；没有一条用例给出结论。'
        assert _report.verdict['releasable'] and _report.totals['gap'] == 1 and _report.totals['passed'] == 0
        assert '什么都没判' in _report.cases[0].message
        assert _result.gap_only == _result.cases and not _result.unverified
        assert _result.headline() == '1 passed, 1 with only gaps'
        _summary = _result.summary()
        assert _summary['totals']['gap'] == 1 and _summary['gap_only'] == [_result.cases[0].nodeid]
        assert "type=\"gap\"" in to_junit(_report)

    def test_beside_others_it_is_out_of_the_pass_rate(self, tmp_path):
        _report = build(ran(tmp_path, GOOD, MIXED, GAPS))
        assert [_c.status for _c in _report.cases] == [Status.PASS, Status.PASS, Status.GAP]
        assert _report.pass_rate_basis == {'passed': 2, 'denominator': 2, 'not_counted': {'gap': 1}}
        assert _report.pass_rate_note == '不计入分母：未覆盖 1 条'
        assert _report.verdict['sentence'] == '1 条用例只有未覆盖的判定，什么都没判。'

    def test_an_empty_assert_all_is_still_a_case_without_judgements(self, tmp_path):
        _result = ran(tmp_path, EMPTY, BESIDE)
        assert [(_c.unverified, _c.gap_only) for _c in _result.cases] == [(True, False), (False, False)]
        _report = build(_result)
        assert [_c.status for _c in _report.cases] == [Status.UNVERIFIED, Status.PASS]
        assert [_g['name'] for _g in _report.cases[1].gaps] == ['一组空的判定']
        # not a claim: a list empty one day and full the next is no weaker judgement
        assert inventory.build(_result)['cases'][_result.cases[1].nodeid]['claims'] == ['value == 1']

    @pytest.mark.parametrize('case,gap_only', [
        (dict(outcome='passed', checks=[{'kind': 'gap', 'name': 'a'}]), True),
        (dict(outcome='failed', checks=[{'kind': 'gap', 'name': 'a'}]), False),
        (dict(outcome='passed', checks=[]), False),
        (dict(outcome='passed', checks=[{'kind': 'gap', 'name': 'a'}, {'kind': 'assert', 'name': 'b'}]), False),
        # what a shared fixture judged is not the case's
        (dict(outcome='passed', checks=[{'kind': 'gap', 'name': 'a'}, {'kind': 'assert', 'name': 'b', 'fixture': 'env'}]), True),
        (dict(outcome='passed', checks=[{'kind': 'gap', 'name': 'a', 'fixture': 'env'}]), False)])
    def test_which_cases_have_only_gaps(self, case, gap_only):
        assert CaseResult(nodeid='t', **case).gap_only is gap_only


def report(*statuses, **kw):
    return ReportData(run_id='r', cases=[ReportCase(name='t', nodeid='t%d' % _i, status=_s) for _i, _s in enumerate(statuses)], **kw)


class TestTheGate:

    @pytest.mark.parametrize('statuses,why', [
        ([Status.PASS], ''), ([Status.PASS, Status.SKIPPED], ''),
        ([Status.PASS, Status.UNVERIFIED], '1 条用例什么都没判'),
        ([Status.PASS, Status.GAP, Status.UNVERIFIED], '2 条用例什么都没判'),
        ([Status.SKIPPED, Status.SKIPPED], '没有一条用例给出结论'),
        ([Status.GAP], '1 条用例什么都没判；没有一条用例给出结论')])
    def test_what_it_stops(self, statuses, why):
        _r = report(*statuses)
        assert _r.verdict['releasable'] and _r.unjudged == ''                  # by default, nothing changes
        _r.gate_unverified = True
        assert _r.unjudged == why
        assert _r.verdict['status'] == ('fail' if why else 'pass')
        assert _r.to_dict()['gate_unverified'] is True

    def test_each_gate_stops_its_own(self):
        _weaker = [{'weakening': True}]
        assert report(Status.PASS, judgement_changes=_weaker, gate_unverified=True).verdict['releasable']
        assert report(Status.UNVERIFIED, Status.PASS, gate_weakened=True).verdict['releasable']
        assert not report(Status.PASS, judgement_changes=_weaker, gate_weakened=True).verdict['releasable']
        assert report(Status.PASS, judgement_changes=_weaker, gate_weakened=True, gate_unverified=True).unjudged == ''

    @staticmethod
    def command(tmp_path, *args):
        _env = dict(os.environ, IPANDORA_CONFIG_DIR=str(tmp_path / 'no-conf'), PYTHONIOENCODING='utf-8')
        return subprocess.run([sys.executable, '-m', 'ipandora.run', *args], cwd=tmp_path, env=_env, capture_output=True,
                              encoding='utf-8', timeout=300)

    def test_the_commands(self, tmp_path):
        """The acceptance of decision 36 §A3: every case skipped, and a run that judged nothing, both exit 1."""
        for _name, _cases in (('skipped', [SKIPPED]), ('nothing', [GOOD, EMPTY])):
            (tmp_path / _name).mkdir()
            _args = ['run', suite(tmp_path / _name, *_cases), '--no-store', '--no-archive', '--report-dir', str(tmp_path / _name / 'r')]
            _before = self.command(tmp_path, *_args)
            assert _before.returncode == 0 and 'FAIL  --fail-on-unverified' not in _before.stdout, _before.stdout
            _done = self.command(tmp_path, *_args, '--fail-on-unverified')
            assert _done.returncode == 1 and 'FAIL  --fail-on-unverified：' in _done.stdout, _done.stdout + _done.stderr
            _json = tmp_path / _name / 'r' / 'report.json'
            assert json.loads(_json.read_text(encoding='utf-8'))['verdict']['releasable'] is False
        _merge = ['merge', str(tmp_path / 'skipped' / 'r'), str(tmp_path / 'nothing' / 'r'), '-o', str(tmp_path / 'm')]
        assert self.command(tmp_path, *_merge).returncode == 0
        _done = self.command(tmp_path, *_merge, '--fail-on-unverified')
        assert _done.returncode == 1 and 'FAIL  --fail-on-unverified：1 条用例什么都没判' in _done.stdout, _done.stdout
