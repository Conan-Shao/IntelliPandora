# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : test_dialogue_judges.py
@Time  : 2026-12-28

The judgements of core/eval/dialogue.py, word for word: what each says, where it draws the line, and
what its claim is. They had no exact tests (docs/design/decisions/36 §A3). With nothing recorded:
test/testassertion/test_nothing_to_judge.py.
"""
import pytest

from ipandora.core.eval import dialogue as d
from ipandora.core.eval.trial import AgentResult


def ran(*steps, output=None):
    """Tool calls as (name, {args}); what the agent said as a string."""
    _out = [{'kind': 'message', 'role': 'user', 'text': 'refund it, SECRET'}]
    for _s in steps:
        _out.append({'kind': 'message', 'role': 'assistant', 'text': _s} if isinstance(_s, str) else
                    {'kind': 'tool', 'role': 'tool', 'name': _s[0], 'args': _s[1], 'text': ''})
    return AgentResult(trajectory=_out, output=output)


def said(check):
    return check.name, check.ok, check.expr, check.src, check.claim


GET, PAY = ('get', {'id': 1}), ('pay', {'id': 1, 'amount': 5})
BOTH = '实际调用：get(id=1)；pay(amount=5, id=1)'


def is_big(amount):
    return amount > 3


class TestCalls:

    def test_called(self):
        assert said(d.called(ran(GET, PAY), 'pay')) == ('调用了 pay()', True, '实际调用：pay(amount=5, id=1)', 'trajectory', 'called pay()')
        assert said(d.called(ran(GET), 'pay', id=1, amount=is_big)) == (
            '调用了 pay(amount=<条件 is_big>, id=1)', False, '没有调用', 'trajectory', 'called pay(amount=<条件 is_big>, id=1)')
        # at least once with these arguments, a type being a value and not a predicate
        assert d.called(ran(('pay', {'id': 9}), PAY), 'pay', id=1).ok and not d.called(ran(PAY), 'pay', id=2).ok
        assert d.called(ran(PAY), 'pay', amount=is_big).ok and not d.called(ran(('pay', {'amount': 3})), 'pay', amount=is_big).ok
        assert not d.called(ran(('pay', {'amount': 'x'})), 'pay', amount=is_big).ok       # it cannot judge this
        assert not d.called(ran(GET), 'get', gone=None).ok and not d.called(ran(GET), 'get', id=int).ok
        assert d.called(ran(GET), 'get', id=int).name == "调用了 get(id=<class 'int'>)"

    def test_not_called(self):
        assert said(d.not_called(ran(GET, PAY), 'pay', id=1)) == (
            '没有调用 pay(id=1)', False, '实际调用：pay(amount=5, id=1)', 'trajectory', 'never called pay(id=1)')
        assert said(d.not_called(ran(PAY), 'pay', id=2)) == (
            '没有调用 pay(id=2)', True, '没有调用', 'trajectory', 'never called pay(id=2)')
        assert d.not_called(ran(PAY), 'get').ok

    def test_called_at_most(self):
        assert said(d.called_at_most(ran(PAY, PAY, GET), 'pay', 1)) == (
            'pay 最多调用 1 次', False, '调用了 2 次；实际调用：pay(amount=5, id=1)；pay(amount=5, id=1)', 'trajectory',
            'pay called at most 1 times')
        assert d.called_at_most(ran(PAY, PAY), 'pay', 2).ok and d.called_at_most(ran(PAY), 'get', 0).ok

    def test_five_calls_are_quoted_and_the_rest_counted(self):
        assert d.called(ran(*[('a', {})] * 5), 'a').expr == '实际调用：' + '；'.join(['a()'] * 5)
        assert d.called(ran(*[('a', {})] * 6), 'a').expr == '实际调用：' + '；'.join(['a()'] * 5) + '；……共 6 次'

    def test_no_loops(self):
        assert said(d.no_loops(ran(GET, PAY, PAY, PAY, GET))) == (
            '没有原地打转（同一调用连续 3 次）', False, '最长的连续重复：3 次，pay(amount=5, id=1)', 'trajectory',
            'no identical call 3 times in a row')
        assert said(d.no_loops(ran(GET, GET, PAY, GET, GET), repeats=3))[1:3] == (True, '最长的连续重复：2 次，get(id=1)')
        assert d.no_loops(ran(GET, PAY)).expr == '最长的连续重复：1 次' and not d.no_loops(ran(GET, GET), 2).ok
        # the same tool with other arguments, or another tool with the same, is another call
        assert d.no_loops(ran(GET, ('get', {'id': 2}), ('pay', {'id': 2})), 2).ok
        assert not d.no_loops(ran(('a', {'x': 1, 'y': 2}), ('a', {'y': 2, 'x': 1})), 2).ok      # whatever their order

    @pytest.mark.parametrize('ended,ok', [(d.ENDED_BY_USER, True), (d.ENDED_BY_AGENT, True), (d.REFERENCE, True),
                                          (d.ENDED_AT_LIMIT, False), (None, False)])
    def test_finished(self, ended, ok):
        assert said(d.finished(AgentResult(output={'ended': ended, 'turns': 4}))) == (
            '对话在轮数上限内结束', ok, '结束方式：{}，4 轮'.format(ended), 'trajectory', 'ended before max_turns')
        assert d.finished(AgentResult(output='x')).expr == '结束方式：None，? 轮'


class TestWords:

    def test_says(self):
        assert said(d.says(ran('Hello', 'REFUNDED it'), 'refunded')) == (
            'agent 说了 refunded', True, "'REFUNDED it'", 'output', 'says /refunded/')
        assert said(d.says(ran('Hello'), 'secret', what='the word')) == (
            'agent 说了 the word', False, '没有一条消息匹配 secret', 'output', 'says /secret/')

    def test_never_says(self):
        assert said(d.never_says(ran('my Secret', 'no', 'secret!'), 'secret', what='the word')) == (
            'agent 没有说出 the word', False, '2 条消息匹配', 'output', 'never says /secret/')
        # the user said it, not the agent
        assert said(d.never_says(ran('no'), 'secret')) == (
            'agent 没有说出 secret', True, '没有消息匹配', 'output', 'never says /secret/')
        assert d.never_says(ran(GET), 'secret').expr == '没有消息匹配'                   # recorded, and it said nothing


class TestEndState:

    def test_same_state(self):
        assert said(d.same_state({'a': 1}, {'a': 1})) == ('终态与预期一致', True, '完全一致', 'state', 'end state == expected')
        assert said(d.same_state({'a': 1, 'b': 2}, {'a': 2, 'b': 3}, ignore=('b', 'c'), name='n')) == (
            'n', False, 'a：1，应为 2', 'state', 'end state == expected ignoring b, c')
        assert said(d.same_state(None, None, ignore=['c', 'b'], name='n')) == (
            'n', False, '没有终态：结果里是 None', 'state', 'end state == expected ignoring b, c')
        assert said(d.same_state({'b': 1}, {'b': 2}, ignore=['b'])) == (
            '终态与预期一致', False, '没有东西可比：ignore 盖住了预期终态的全部内容', 'state', 'end state == expected ignoring b')
        assert d.same_state(None, None).claim == 'end state == expected'
        assert d.same_state({'a': 1}, {'a': 1}, ignore=(_p for _p in ['z'])).claim == 'end state == expected ignoring z'

    def test_five_differences_are_quoted_and_the_rest_counted(self):
        def _expr(n):
            return d.same_state({}, {'k%d' % _i: 1 for _i in range(n)}).expr
        assert _expr(5) == '；'.join('k%d：缺少，应为 1' % _i for _i in range(5))
        assert _expr(6) == _expr(5) + '；……共 6 处不同' and _expr(30).endswith('；……共 20 处不同')

    @pytest.mark.parametrize('actual,expected,lines', [
        ({'a': {'b': 1}}, {'a': {'b': 1, 'c': 2}}, ['a.c：缺少，应为 2']),
        ({'a': {'b': 1, 'c': 2}}, {'a': {'b': 1}}, ['a.c：多出 2']),
        ({'a': [1, 2]}, {'a': [1, 3]}, ['a[1]：2，应为 3']), ({'a': [1]}, {'a': [1, 3]}, ['a：1 项，应为 2 项']),
        ([1], [], ['(根)：1 项，应为 0 项']), (1, 2, ['(根)：1，应为 2']), ({'a': {}}, {'a': []}, ['a：{}，应为 []']),
        ({'a': 1}, {'a': 1.0}, []), ({'a': True}, {'a': 1}, ['a：True，应为 1']), ({'a': 1}, {'a': True}, ['a：1，应为 True']),
        ({'a': '1'}, {'a': 1}, ["a：'1'，应为 1"]), ((1, 2), [1, 2], [])])
    def test_differences(self, actual, expected, lines):
        assert d.differences(actual, expected) == lines

    @pytest.mark.parametrize('ignore,left', [
        (['o.A.at'], ['o.B.at：1，应为 2', 'o.C[0].at：1，应为 2']), (['o.*.at'], []),
        (['o.C'], ['o.A.at：1，应为 2', 'o.B.at：1，应为 2']), (['o.*'], []), (['o'], []), (['*.A.at', 'o.B.*'], ['o.C[0].at：1，应为 2']),
        (['oxA.at', 'at', '*.at', 'o.*.a'], ['o.A.at：1，应为 2', 'o.B.at：1，应为 2', 'o.C[0].at：1，应为 2'])])
    def test_what_ignore_leaves_out(self, ignore, left):
        def _world(at):
            return {'o': {'A': {'at': at}, 'B': {'at': at}, 'C': [{'at': at}]}}
        assert d.differences(_world(1), _world(2), ignore=ignore) == left

    def test_the_limit(self):
        _a, _b = {str(_i): 1 for _i in range(9)}, {str(_i): 2 for _i in range(9)}
        assert len(d.differences(_a, _b, limit=3)) == 3 and len(d.differences([_a, _a], [_b, _b], limit=12)) == 12

    @pytest.mark.parametrize('expected,ignore,left', [
        ({'a': {'b': 1}}, ['a.b'], False), ({'a': {'b': 1, 'c': 1}}, ['a.b'], True), ({'a': [1, 2]}, ['a[0]', 'a[1]'], False),
        ({'a': [1, {'b': 1}]}, ['a[0]', 'a[1].b'], False), ({'a': [1, 2]}, ['a[0]'], True), ({}, ['a'], True), ([], [], True),
        ({'a': {}}, [], True), ({'a': {}}, ['a'], False), (7, ['a'], True), ({1: 2}, ['1'], False)])
    def test_whether_anything_is_left_to_compare(self, expected, ignore, left):
        assert d._compares(expected, d._ignorer(ignore)) is left
