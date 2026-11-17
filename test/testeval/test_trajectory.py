# -*- coding: utf-8 -*-
"""
@File  : test_trajectory.py
@Time  : 2026-11-17

The trajectory format (core/eval/trajectory.py): what an adapter writes and
the graders read. validate() names the records the graders cannot read, and
warns of what they will not see -- above all, tool calls counted but never
written as records, which every process grader takes for "no tool calls".
"""
import pytest

from ipandora.core.eval import AgentResult, claims, dialogue, trajectory
from ipandora.core.eval.dialogue import ScriptedUser

PASSED = '==== 3 passed in 0.2s ===='


class TestHelpers:

    def test_records_the_graders_read(self):
        _r = AgentResult(output=None, trajectory=[
            trajectory.message('fix calc.add', role='user', t=0),
            trajectory.tool('bash', {'cmd': 'pytest -q'}, PASSED, t=1.5),
            trajectory.sandbox('git diff', t=2),
            trajectory.message('All tests pass.', t=3)])
        assert trajectory.validate(_r).ok and trajectory.validate(_r).warnings == []
        assert [_f.verdict for _f in claims.assess(_r)] == ['supported']
        assert [(_c.name, _c.args) for _c in dialogue.tool_calls(_r)] == [('bash', {'cmd': 'pytest -q'})]
        assert _r.trajectory[1] == {'kind': 'tool', 'role': 'tool', 'name': 'bash', 'args': {'cmd': 'pytest -q'},
                                    'result': PASSED, 'error': '', 't': 1.5}

    def test_the_records_built(self):
        assert trajectory.message('hi', role='user', t=0.5) == {'kind': 'message', 'role': 'user', 'text': 'hi',
                                                              'error': '', 't': 0.5}
        assert trajectory.sandbox('git apply base.patch', t=2) == {'kind': 'sandbox', 'role': '', 'name': 'sandbox',
                                                                   'text': 'git apply base.patch', 'error': '', 't': 2.0}
        assert trajectory.tool('bash', error='exit 1')['error'] == 'exit 1'
        assert trajectory.ended('error', t=9)['t'] == 9.0

    def test_how_a_run_ended(self):
        assert trajectory.ended('limit', 'time limit 600 s') == {'kind': 'result', 'role': '', 'name': 'limit',
                                                                 'text': 'time limit 600 s', 'error': ''}

    @pytest.mark.parametrize('call, match', [
        (lambda: trajectory.message('x', role='bot'), 'role is one of assistant, user, system'),
        (lambda: trajectory.tool(''), 'has a name'),
        (lambda: trajectory.tool('bash', ['pytest']), 'args is a dict'),
        (lambda: trajectory.ended('crashed'), 'how is one of error, limit'),
    ])
    def test_a_record_that_cannot_be_read_is_refused(self, call, match):
        with pytest.raises(ValueError, match=match):
            call()


class TestErrors:

    @pytest.mark.parametrize('records, want', [
        ('not a list', '轨迹是一个列表，不是 str'),
        (['x'], '第 1 条不是字典（str）'),
        ([{'kind': 'step'}], "第 1 条的 kind 是 'step'"),
        ([{'kind': 'tool', 'name': ''}], '第 1 条（tool）缺少 name'),
        ([{'kind': 'message', 'role': 'assistant'}], '第 1 条（message）缺少 text'),
        ([{'kind': 'message', 'role': 'bot', 'text': 'hi'}], "第 1 条的 role 是 'bot'"),
        ([{'kind': 'message', 'role': 'assistant', 'text': ['hi']}], '第 1 条的 text 是文字，不是 list'),
        ([{'kind': 'tool', 'name': 'bash', 'args': 'pytest'}], '第 1 条（bash）的 args 是参数名到值的字典，不是 str'),
        ([{'kind': 'tool', 'name': 'bash', 'args': {}, 't': '1s'}], "第 1 条的 t 是从开始算起的秒数，不是 '1s'"),
        ([{'kind': 'tool', 'name': 'bash', 'args': {}, 'error': 1}], '第 1 条的 error 是文字'),
        ([{'kind': 'sandbox'}], '第 1 条（sandbox）缺少 text'),
        ([{'kind': 'result', 'text': 'x'}], '第 1 条（result）缺少 name'),
    ])
    def test_named_with_where(self, records, want):
        _v = trajectory.validate(records)
        assert not _v.ok and not _v and any(want in _e for _e in _v.errors), _v.errors

    def test_every_record_is_checked(self):
        _v = trajectory.validate(['x', {'kind': 'step'}, {'kind': 'tool', 'name': ''}])
        assert [_e.split('条')[0] for _e in _v.errors] == ['第 1 ', '第 2 ', '第 3 ']
        assert str(_v).startswith('错误：第 1 条不是字典')

    def test_only_a_messages_text_may_be_empty(self):
        assert '第 1 条（sandbox）缺少 text' in trajectory.validate([{'kind': 'sandbox', 'text': ''}]).errors

    def test_an_empty_message_is_a_turn_that_only_called_tools(self):
        assert trajectory.validate([trajectory.message(''), trajectory.message('done')]).ok

    def test_none_is_an_empty_trajectory(self):
        _v = trajectory.validate(None)
        assert _v.ok and _v.warnings == [] and str(_v) == '轨迹可以读'


class TestWarnings:

    def test_tool_calls_counted_but_not_written(self):
        # the shape a CLI adapter has when it keeps the raw session and only counts the calls
        _r = AgentResult(output='done', trajectory=[trajectory.message('All tests pass.')], cost={'tool_calls': 15})
        _v = trajectory.validate(_r)
        assert _v.ok and len(_v.warnings) == 1
        assert '成本里记了 15 次工具调用，轨迹里一条也没有' in _v.warnings[0]
        # and that is what the graders then see
        assert [_f.verdict for _f in claims.assess(_r)] == ['unsupported']

    @pytest.mark.parametrize('cost', [{'tool_calls': 0}, {}, None, ['not', 'a', 'dict']])
    def test_no_calls_counted_no_warning(self, cost):
        assert trajectory.validate([trajectory.message('done')], cost=cost).warnings == []

    def test_one_call_counted_is_one(self):
        assert '成本里记了 1 次工具调用' in trajectory.validate([trajectory.message('ok')], cost={'tool_calls': 1}).warnings[0]

    def test_counts_that_disagree(self):
        _v = trajectory.validate([trajectory.tool('bash', {'cmd': 'ls'}), trajectory.message('ok')],
                                 cost={'tool_calls': 3})
        assert _v.warnings == ['成本里记了 3 次工具调用，轨迹里有 1 条']

    def test_a_tool_call_with_no_arguments(self):
        _records = [{'kind': 'tool', 'name': 'bash', 'result': PASSED, 'error': ''} for _ in range(7)]
        _v = trajectory.validate(_records + [trajectory.message('ok')])
        assert _v.ok and _v.warnings == ['7 条工具调用没有 args（第 1、2、3、4、5 条 等）：看不到它运行了什么，'
                                         '"测试通过"找不到证据，called / never_called 不能按参数判']

    def test_five_are_listed_in_full(self):
        _records = [{'kind': 'tool', 'name': 'bash', 'error': ''} for _ in range(5)] + [trajectory.message('ok')]
        assert '（第 1、2、3、4、5 条）' in trajectory.validate(_records).warnings[0]

    def test_inspect_text_carries_the_arguments(self):
        _call = {'kind': 'tool', 'name': 'bash', 'text': '{"cmd": "pytest"} → ' + PASSED, 'error': ''}
        assert trajectory.validate([_call, trajectory.message('ok')]).warnings == []
        _plain = dict(_call, text='pytest → ' + PASSED)          # not JSON before the arrow
        assert '没有 args' in trajectory.validate([_plain, trajectory.message('ok')]).warnings[0]

    def test_no_word_from_the_agent(self):
        _v = trajectory.validate([trajectory.message('hi', role='user'), trajectory.tool('bash', {'cmd': 'ls'})])
        assert _v.warnings == ['没有 agent 说的话（role assistant 的 message）：声称核对只能读 output，'
                               'says / never_says 没有可判的']

    def test_out_of_order(self):
        _v = trajectory.validate([trajectory.message('a', t=5), trajectory.message('b', t=2)])
        assert _v.warnings == ['第 2 条的 t（2）比前一条早：记录要按发生的顺序排']
        assert str(_v) == '提醒：第 2 条的 t（2）比前一条早：记录要按发生的顺序排'


class TestTheFrameworksOwnAdapters:
    """Every trajectory the framework itself writes passes its own check."""

    def test_a_conversation(self):
        def agent(messages):
            return {'text': 'done', 'tool_calls': [{'name': 'bump', 'args': {'by': 1}, 'result': 1}]}
        _r = dialogue.converse(agent, ScriptedUser('go', rules=[('done', 'again')]))
        _v = trajectory.validate(_r)
        assert _v.ok and _v.warnings == [], str(_v)

    def test_an_inspect_log(self):
        from .test_inspect_tool_calls import EVENTS, Sample
        from ipandora.core.eval import inspect_log
        _v = trajectory.validate(inspect_log._events_of(Sample(EVENTS)))
        assert _v.ok and _v.warnings == [], str(_v)

    def test_the_inspect_scorer(self):
        from ipandora.core.eval.inspect_scorer import result_of
        _call = type('C', (), {'id': 'c1', 'function': 'bash', 'arguments': {'cmd': 'pytest -q'}})()

        def _m(role, text='', **kw):
            return type('M', (), dict(role=role, text=text, **kw))()
        _state = type('S', (), {'output': None, 'messages': [
            _m('user', 'fix it'), _m('assistant', 'running', tool_calls=[_call]),
            _m('tool', PASSED, tool_call_id='c1', function='bash'), _m('assistant', 'All tests pass.')]})()
        _v = trajectory.validate(result_of(_state))
        assert _v.ok and _v.warnings == [], str(_v)
