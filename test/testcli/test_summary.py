# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : test_summary.py
@Time  : 2026-12-05

The failure lines of `ipandora run` and `ipandora merge` (run/summary.py), on a report built by
hand: which cases get the "never passed" hint is a rule, and the commands' tests cannot reach
every side of it cheaply.
"""
from types import SimpleNamespace

from ipandora.run import summary


def case(nodeid, reason='依据'):
    return SimpleNamespace(nodeid=nodeid, confidence='high', reason=reason, message='', checks=[])


def report(groups, never=(), baseline='conf/judgements.json'):
    return SimpleNamespace(
        baseline=baseline,
        attention=[{'key': _key, 'label': _key, 'next_step': '下一步', 'cases': _cases}
                   for _key, _cases in groups],
        against_baseline={'no_passing_record': list(never)})


class TestTheExpectationHint:
    """CR42: it followed any marked case, of any category, and only the five shown."""

    def test_a_new_case_that_could_not_connect_is_not_told_to_check_its_expectation(self):
        _lines = summary.failure_lines(report([('environment', [case('t::new')])], never=['t::new']), True)
        assert '    t::new{}  高置信 · 依据'.format(summary.NEVER_PASSED) in _lines
        assert summary.EXPECTATION_HINT not in _lines

    def test_a_new_case_judged_a_defect_is(self):
        _lines = summary.failure_lines(report([('defect', [case('t::new')])], never=['t::new']), True)
        assert _lines[-1] == summary.EXPECTATION_HINT

    def test_also_when_it_is_past_the_five_shown(self):
        _cases = [case('t::old{}'.format(_i)) for _i in range(summary.SHOWN_PER_CATEGORY)] + [case('t::new')]
        _lines = summary.failure_lines(report([('defect', _cases)], never=['t::new']), False)
        assert not any('t::new' in _l for _l in _lines)
        assert _lines[-2:] == ['    … 共 6 条', summary.EXPECTATION_HINT]

    def test_without_a_baseline_nobody_knows_which_ever_passed(self):
        # a new project has none, and its cases are all new: that is where a wrong expectation is likeliest (36 §A2)
        _lines = summary.failure_lines(report([('defect', [case('t::a')])], baseline=''), True)
        assert _lines[-1] == summary.NO_BASELINE_HINT and '期望值也可能写错了' in _lines[-1]
        assert summary.NO_BASELINE_HINT not in summary.failure_lines(report([('defect', [case('t::a')])]), True)
        assert summary.NO_BASELINE_HINT not in summary.failure_lines(
            report([('environment', [case('t::a')])], baseline=''), True)

    def test_nothing_failed_nothing_printed(self):
        assert summary.failure_lines(report([('untrusted', [case('t::x')])]), True) == []


def test_a_case_triage_said_nothing_about_has_no_confidence_and_a_dash():
    _bare = SimpleNamespace(nodeid='t::x', confidence='', reason='', message='', checks=[])
    assert summary.failure_lines(report([('unknown', [_bare])]), True)[1:] == ['  unknown（1）：下一步', '    t::x  —']
