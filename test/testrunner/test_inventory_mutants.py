# -*- coding: utf-8 -*-
"""
@File  : test_inventory_mutants.py
@Time  : 2026-12-17

What mutation testing found unguarded in core/runner/inventory.py
(docs/design/decisions/32 §A2). The judgement inventory decides whether
`--fail-on-weakened` lets a change through, so the parts that matter most
here are the ones that decide that:

- which removed claim is paired with which added one -- same operator, then
  same direction of bound, then same subject. The second pass was never
  reached by any test, and dropping the first or the third went unnoticed;
- a bound that changes direction (`<= 100` to `>= 50`) is a change, gated,
  not a tightening;
- a case that was not passing in the baseline is passed over, not the end
  of the comparison; nor is a case the baseline drops;
- weakening findings come first.

And what people read: the file written for review, the lines and the
messages, word for word.
"""
import json

import pytest

from ipandora.core.runner import inventory
from ipandora.core.runner.inventory import (ADDED, CHANGED, LOOSENED, NEW_CASE, NOW_EXCLUDED, NOW_SKIPPED,
                                            REMOVED, TIGHTENED, UNVERIFIED, Finding, classify)
from ipandora.core.runner.result import CaseResult, RunResult


def case(nodeid, *claims, outcome='passed', message='', **kw):
    return CaseResult(nodeid=nodeid, outcome=outcome, message=message,
                      checks=[{'name': _c, 'claim': _c, 'ok': True, 'kind': 'assert'} for _c in claims], **kw)


def run(*cases, selector='tests', deselected=(), **kw):
    return RunResult(run_id='r', selector=selector, cases=list(cases), deselected=list(deselected), **kw)


def diff(before, after):
    """(kind, before, after) for one case whose claims went from `before` to `after`."""
    _base = inventory.build(run(case('t.py::t', *before)))
    return [(_f.kind, _f.before, _f.after) for _f in inventory.compare(_base, run(case('t.py::t', *after)))]


class TestPairing:

    def test_the_same_operator_first(self):
        # by subject alone, `x <= 5` would pair with `x < 9` -- sorted first -- and read as loosened
        assert diff(['x <= 5'], ['x < 9', 'x <= 3']) == [(ADDED, '', 'x < 9'), (TIGHTENED, 'x <= 5', 'x <= 3')]

    def test_then_the_same_direction_of_bound(self):
        # `x != 3` sorts first; the bound that replaced `x < 5` is `x <= 10`
        assert diff(['x < 5'], ['x != 3', 'x <= 10']) == [(LOOSENED, 'x < 5', 'x <= 10'), (ADDED, '', 'x != 3')]
        assert diff(['x > 5'], ['x != 3', 'x >= 1']) == [(LOOSENED, 'x > 5', 'x >= 1'), (ADDED, '', 'x != 3')]

    def test_then_the_same_subject(self):
        # an equality made an inequality is one judgement changed, not one removed and another added
        assert diff(['x == 1'], ['x != 1']) == [(CHANGED, 'x == 1', 'x != 1')]

    def test_a_claim_paired_already_does_not_end_a_pass(self):
        # `x < 5` pairs on the first pass; `x <= 7` still gets its partner on the second
        assert diff(['x < 5', 'x <= 7'], ['x < 3', 'x < 9']) == [
            (LOOSENED, 'x <= 7', 'x < 9'), (TIGHTENED, 'x < 5', 'x < 3')]

    def test_another_subject_is_not_a_partner(self):
        assert diff(['x == 1'], ['y == 1']) == [(REMOVED, 'x == 1', ''), (ADDED, '', 'y == 1')]

    def test_each_added_claim_partners_one_removed_claim(self):
        # the same operator wins the one partner; the other removed claim is removed
        assert diff(['x < 5', 'x <= 7'], ['x <= 9']) == [(LOOSENED, 'x <= 7', 'x <= 9'), (REMOVED, 'x < 5', '')]

class TestClassify:

    def test_a_bound_that_changes_direction_is_a_change(self):
        assert classify('x <= 100', 'x >= 50') == CHANGED
        assert classify('x > 1', 'x < 9') == CHANGED

    def test_one_side_without_a_number(self):
        assert classify('x <= 100', 'x <= limit') == CHANGED
        assert classify('x <= limit', 'x <= 100') == CHANGED

    def test_the_same_bound_written_another_way(self):
        assert classify('x <= 100', 'x <= 100.0') == CHANGED
        assert classify('x < 100', 'x < 1e2') == CHANGED

    def test_strictness_alone(self):
        assert classify('x < 100', 'x <= 100') == LOOSENED
        assert classify('x <= 100', 'x < 100') == TIGHTENED
        assert classify('x > 0', 'x >= 0.0') == LOOSENED
        assert classify('x >= 0', 'x > 0') == TIGHTENED

    def test_an_infinite_bound_is_no_number(self):
        assert classify('x <= 100', 'x <= inf') == CHANGED
        assert classify('x >= -Infinity', 'x >= 0') == CHANGED


class TestCompare:

    def test_a_case_not_passing_in_the_baseline_does_not_end_the_comparison(self):
        _base = inventory.build(run(case('t.py::a', 'a == 1', outcome='skipped', message='later'),
                                    case('t.py::b', 'b == 1')))
        _now = run(case('t.py::a', 'a == 1'), case('t.py::b'))
        assert [(_f.kind, _f.nodeid) for _f in inventory.compare(_base, _now)] == [(UNVERIFIED, 't.py::b')]
        _now = run(case('t.py::a', 'a == 1'), case('t.py::b', 'c == 1'))
        assert [(_f.kind, _f.nodeid) for _f in inventory.compare(_base, _now)] == \
            [(REMOVED, 't.py::b'), (ADDED, 't.py::b')]

    def test_weakening_first(self):
        _base = inventory.build(run(case('t.py::z', 'z == 1')))
        _found = inventory.compare(_base, run(case('t.py::a', 'a == 1'), case('t.py::z')))
        assert [(_f.kind, _f.nodeid) for _f in _found] == [(UNVERIFIED, 't.py::z'), (NEW_CASE, 't.py::a')]

    def test_what_each_finding_says(self):
        _base = inventory.build(run(case('t.py::v', 'v == 1'), case('t.py::s', 's == 1'),
                                    case('t.py::e', 'e == 1')))
        _now = run(case('t.py::n', 'n == 1', 'n > 0'), case('t.py::u'), case('t.py::v'),
                   case('t.py::s', outcome='skipped', message='环境没有数据' * 30),
                   deselected=['t.py::e'], selector='tests')
        _found = {_f.nodeid: _f.to_dict() for _f in inventory.compare(_base, _now)}
        assert {_n: (_d['kind'], _d['before'], _d['after'], _d['note']) for _n, _d in _found.items()} == {
            't.py::n': (NEW_CASE, '', '2 条判定', ''),
            't.py::u': (UNVERIFIED, '通过，但没有任何判定', '', '新用例'),
            't.py::v': (UNVERIFIED, '通过，但没有任何判定', '', '基线里有 1 条判定'),
            't.py::s': (NOW_SKIPPED, '原本通过', '', ('环境没有数据' * 30)[:120]),
            't.py::e': (NOW_EXCLUDED, '原本通过', '', '被 --exclude-flaky 排除')}

    def test_a_case_gone_from_the_run(self):
        _base = inventory.build(run(case('t.py::gone', 'g == 1', 'h == 2'), case('t.py::kept', 'k == 1')))
        [_f] = inventory.compare(_base, run(case('t.py::kept', 'k == 1')))
        assert (_f.kind, _f.nodeid, _f.before, _f.note) == ('deleted', 't.py::gone', '用例不见了', '基线里有 2 条判定')

    def test_a_skipped_case_without_a_message(self):
        _base = inventory.build(run(case('t.py::s', 's == 1')))
        [_f] = inventory.compare(_base, run(case('t.py::s', outcome='skipped', message='')))
        assert (_f.kind, _f.note) == (NOW_SKIPPED, '')

    def test_a_baseline_without_cases_or_claims(self):
        assert [(_f.kind, _f.nodeid) for _f in inventory.compare({'selector': 'other'}, run(case('t.py::a', 'a')))] \
            == [(NEW_CASE, 't.py::a')]
        _found = inventory.compare({'cases': {'t.py::a': {'state': 'passed'}}}, run(case('t.py::a', 'a == 1')))
        assert [(_f.kind, _f.after) for _f in _found] == [(ADDED, 'a == 1')]
        assert inventory.against({'selector': 's'}, run(case('t.py::a', outcome='failed'))) == {
            'newly_failing': [], 'no_passing_record': ['t.py::a'], 'new_cases': []}


class TestFinding:

    @pytest.mark.parametrize('kind,line', [
        (LOOSENED, '~ 放宽  test_fee  fee <= 100 → fee <= 1000  (说明)'),
        (TIGHTENED, '+ 收紧  test_fee  fee <= 100 → fee <= 1000  (说明)'),
        (CHANGED, '~ 改变  test_fee  fee <= 100 → fee <= 1000  (说明)'),
        (REMOVED, '- 删除  test_fee  fee <= 100  (说明)'),
    ])
    def test_its_line(self, kind, line):
        assert Finding(kind, 't.py::test_fee', before='fee <= 100', after='fee <= 1000', note='说明').line() == line

    def test_a_line_with_nothing_after_the_case(self):
        assert Finding(ADDED, 't.py::test_fee').line() == '+ 新增  test_fee'

    def test_a_line_without_a_note_or_before(self):
        assert Finding(ADDED, 't.py::test_fee', after='fee <= 1000').line() == '+ 新增  test_fee  fee <= 1000'
        assert Finding(ADDED, 'loose', after='x').line() == '+ 新增  loose  x'

    def test_its_dict(self):
        assert Finding(REMOVED, 't.py::test_fee', before='fee <= 100').to_dict() == {
            'kind': REMOVED, 'nodeid': 't.py::test_fee', 'before': 'fee <= 100', 'after': '', 'note': '',
            'weakening': True, 'label': '删除', 'case': 'test_fee', 'line': '- 删除  test_fee  fee <= 100'}


class TestTheFile:

    def test_what_it_holds(self):
        _r = run(case('t.py::p', 'p == 1', 'p > 0'), case('t.py::u'), case('t.py::s', outcome='skipped', message='m'),
                 case('t.py::f', 'f == 1', outcome='failed'), deselected=['t.py::x'])
        assert inventory.build(_r) == {'version': 1, 'selector': 'tests', 'cases': {
            't.py::p': {'state': 'passed', 'claims': ['p == 1', 'p > 0']},
            't.py::u': {'state': 'unverified', 'claims': []},
            't.py::s': {'state': 'skipped', 'claims': [], 'reason': 'm'},
            't.py::x': {'state': 'excluded', 'claims': []}}}

    def test_a_check_without_a_kind_is_a_judgement(self):
        _c = CaseResult(nodeid='t.py::p', outcome='passed', checks=[
            {'name': 'kept', 'claim': 'a == 1', 'ok': True}, {'name': 'gap', 'claim': 'b', 'kind': 'gap'}])
        assert inventory.build(run(_c))['cases']['t.py::p']['claims'] == ['a == 1']

    def test_it_is_written_for_review(self, tmp_path):
        _path = tmp_path / 'conf' / 'judgements.json'
        inventory.save(str(_path), {'version': 1, 'selector': 't', 'cases': {'t.py::中': {'claims': ['金额 <= 1']}}})
        assert _path.read_bytes().decode('utf-8') == (
            '{\n  "cases": {\n    "t.py::中": {\n      "claims": [\n        "金额 <= 1"\n      ]\n    }\n  },\n'
            '  "selector": "t",\n  "version": 1\n}\n')

    def test_what_is_not_an_inventory(self, tmp_path):
        _path = tmp_path / 'j.json'
        _path.write_text(json.dumps({'cases': []}), encoding='utf-8')
        with pytest.raises(ValueError) as _raised:
            inventory.load(str(_path))
        assert str(_raised.value) == '{} is not a judgement inventory'.format(_path)

    def test_entries_it_reads_as_they_are(self, tmp_path):
        _path = tmp_path / 'j.json'
        _path.write_text(json.dumps({'cases': {
            'a': {'state': 'excluded'}, 'b': 'not an entry', 'c': {'state': 'passed', 'claims': [3, 'x == 1', 1]}}}),
            encoding='utf-8')
        _cases = inventory.load(str(_path))['cases']
        assert _cases['a'] == {'state': 'excluded'} and _cases['b'] == 'not an entry'
        # what is not text is kept, not masked; sorted as text so a mix sorts at all
        assert _cases['c']['claims'] == [1, 3, 'x == 1']


class TestUpdated:

    def test_a_run_that_did_not_finish(self):
        with pytest.raises(inventory.NotAcceptable) as _raised:
            inventory.updated(None, run(collect_error='\n  ImportError: no module named x' + ' y' * 200 + '\nmore\n'))
        assert str(_raised.value) == '这次运行没有正常完成（{}），不能作为基线'.format(
            ('ImportError: no module named x' + ' y' * 200)[:200])
        with pytest.raises(inventory.NotAcceptable) as _raised:
            inventory.updated(None, run(collect_error='   '))
        assert str(_raised.value) == '这次运行没有正常完成（collection error），不能作为基线'

    def test_a_case_gone_does_not_end_the_update(self):
        _old = inventory.build(run(case('t.py::gone', 'g == 1'), case('t.py::kept', 'k == 1')))
        _new = inventory.updated(_old, run(case('t.py::kept', outcome='failed')))
        assert _new == {'version': 1, 'selector': 'tests',
                        'cases': {'t.py::kept': {'state': 'passed', 'claims': ['k == 1']}}}

    def test_an_old_baseline_without_a_selector(self):
        _old = {'cases': {'t.py::a': {'state': 'passed', 'claims': ['a == 1']}}}
        assert inventory.updated(_old, run(case('t.py::b', 'b == 1'), selector='tests'))['selector'] == 'tests'

    def test_an_old_baseline_without_cases(self):
        assert inventory.updated({'selector': 'tests'}, run(case('t.py::b', 'b == 1')))['cases'] == {
            't.py::b': {'state': 'passed', 'claims': ['b == 1']}}


class TestScope:

    def test_no_selector_is_an_empty_one(self):
        assert inventory.full_scope_of({}, run(selector=''))
        assert inventory.full_scope_of({'selector': None}, run(selector=None))
        assert not inventory.full_scope_of({'selector': 'tests'}, run(selector=''))

    def test_a_result_that_does_not_say_whether_it_was_narrowed(self):
        class _Old:
            selector, cases, deselected = 'tests', [], []
        assert inventory.full_scope_of({'selector': 'tests'}, _Old())
