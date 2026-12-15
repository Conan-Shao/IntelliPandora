# -*- coding: utf-8 -*-
"""
@File  : test_trajectory_mutants.py
@Time  : 2026-12-15

What systematic mutation testing of core/eval/trajectory.py found unguarded
(docs/design/decisions/31 §A2): what each refusal and warning says, records
without a name or arguments, and where a schema's complaint is cut.
"""
import pytest

from ipandora.core.eval import trajectory as tj
from ipandora.core.eval.trial import AgentResult


def _raises(message, call, *args, **kwargs):
    with pytest.raises(ValueError) as _info:
        call(*args, **kwargs)
    assert str(_info.value) == message


class TestBuilders:

    def test_what_bad_records_say(self):
        _raises("message(): role is one of assistant, user, system, not 'bot'", tj.message, 'x', role='bot')
        _raises('tool(): a tool call has a name', tj.tool, '')
        _raises('tool(): args is a dict of argument name -> value, not list', tj.tool, 'a', ['x'])
        _raises("ended(): how is one of error, limit, not 'done'", tj.ended, 'done')

    def test_no_text_is_empty_text(self):
        assert tj.message(None)['text'] == '' and tj.sandbox(None)['text'] == ''
        assert tj.ended('limit')['text'] == '' and tj.ended('error', None)['text'] == ''


class TestValidate:

    def _errors(self, records, **kw):
        return tj.validate(records, **kw).errors

    def test_what_unreadable_records_say(self):
        assert self._errors('x') == ['轨迹是一个列表，不是 str']
        assert self._errors([{'kind': 'chat'}]) == ["第 1 条的 kind 是 'chat'，应是 message, tool, sandbox, result 之一"]
        assert self._errors([{'kind': 'message'}]) == ['第 1 条（message）缺少 role, text',
                                                      "第 1 条的 role 是 None，应是 assistant, user, system 之一"]
        assert self._errors([{'kind': 'tool', 'name': 'a', 'args': {}, 't': 'soon'}]) == [
            "第 1 条的 t 是从开始算起的秒数，不是 'soon'"]
        assert self._errors([{'kind': 'tool', 'name': 'a', 'args': {}, 'error': 3}]) == [
            '第 1 条的 error 是文字（没有出错就是空字符串），不是 int']
        assert self._errors([{'kind': 'message', 'role': 'assistant', 'text': 3}]) == ['第 1 条的 text 是文字，不是 int']
        assert self._errors([{'kind': 'tool', 'name': 'a', 'args': [1]}]) == [
            '第 1 条（a）的 args 是参数名到值的字典，不是 list']

    def test_an_empty_error_is_no_error(self):
        assert self._errors([tj.tool('a', {}, error='')]) == []

    def test_a_message_without_text_is_not_the_agent_speaking(self):
        _v = tj.validate([{'kind': 'message', 'role': 'assistant'}, tj.tool('a', {})])
        assert any('没有 agent 说的话' in _w for _w in _v.warnings)

    @pytest.mark.parametrize('n, more', [(5, ''), (6, ' 等')])
    def test_calls_without_arguments_are_listed_up_to_five(self, n, more):
        _v = tj.validate([tj.message('ok')] + [{'kind': 'tool', 'name': 'a'}] * n)
        assert _v.warnings == ['{} 条工具调用没有 args（第 {} 条{}）：看不到它运行了什么，"测试通过"找不到证据，'
                               'called / never_called 不能按参数判'.format(n, '、'.join(str(_i) for _i in range(2, 7)),
                                                                     more)]

    def test_what_the_cost_says_against_the_records(self):
        assert tj.validate([tj.message('ok')], cost={'tool_calls': 2.5}).warnings == [
            '成本里记了 2.5 次工具调用，轨迹里一条也没有：claims_backed、called、never_called、安全判定都当它没有调用过'
            '工具。每次调用写一条 kind: tool 的记录']
        assert tj.validate([tj.message('ok'), tj.tool('a', {'x': 1})], cost={'tool_calls': 1e20}).warnings == [
            '成本里记了 1e+20 次工具调用，轨迹里有 1 条']

    def test_the_report_of_a_validation(self):
        assert str(tj.validate([])) == '轨迹可以读'
        assert str(tj.validate([{'kind': 'x'}, tj.message('ok', role='user')])) == (
            "错误：第 1 条的 kind 是 'x'，应是 message, tool, sandbox, result 之一\n"
            '提醒：没有 agent 说的话（role assistant 的 message）：声称核对只能读 output，says / never_says 没有可判的')


class TestCounting:

    def test_tool_errors_reads_a_result_and_counts_tool_records_only(self):
        _r = AgentResult(output='', trajectory=[tj.message('ok'), tj.tool('a', {}, error='boom'), tj.tool('b', {}),
                                                'junk'])
        assert tj.tool_errors(_r) == {'calls': 2, 'errored': 1, 'rate': 0.5}
        assert tj.tool_errors(None) == {'calls': 0, 'errored': 0, 'rate': None}

    def test_a_reference_with_an_empty_call_is_not_tool_calls(self):
        assert tj.reference_calls([[]]) is None
        assert tj.reference_calls([['a', {}], ('b',)]) == 2

    def test_what_a_bad_catalog_says(self):
        _raises("tools is name -> JSON Schema, or a list of names; got the text 'refund'", tj.catalog, 'refund')
        _raises('tools is name -> JSON Schema, or a list of names; got 3', tj.catalog, ['a', 3])


class TestProcess:

    def test_reads_a_result(self):
        _r = AgentResult(output='', trajectory=[tj.tool('a', {}), tj.tool('b', {})])
        assert tj.process(_r, tools={'a': None}, reference=1) == {
            'calls': 2, 'reference': 1, 'steps': 2.0, 'unknown': ['b'], 'bad_args': []}

    def test_a_call_without_a_name_or_arguments(self):
        _out = tj.process([{'kind': 'tool'}, {'kind': 'tool', 'name': 'a'}, tj.message('x'), 'junk'],
                          tools={'a': {'type': 'object'}})
        assert (_out['calls'], _out['unknown'], _out['bad_args']) == (2, [''], [])

    def test_where_a_schema_complains_and_how_much_of_it(self):
        _long = 'x' * 300
        _schema = {'type': 'object', 'properties': {'a': {'type': 'object', 'properties': {'b': {'enum': [_long]}}}}}
        _problem = tj.process([tj.tool('t', {'a': {'b': 1}})], tools={'t': _schema})['bad_args'][0]['problem']
        assert _problem == 'a.b：' + ('1 is not one of [{!r}]'.format(_long))[:200]
        _top = tj.process([tj.tool('t', {'z': 1})], tools={'t': {'type': 'object', 'required': ['y' * 300]}})
        assert _top['bad_args'][0]['problem'] == ("{!r} is a required property".format('y' * 300))[:200]

    def test_a_schema_that_is_not_one(self):
        _problem = tj.process([tj.tool('t', {'a': 1})], tools={'t': {'type': 'nope' * 80}})['bad_args'][0]['problem']
        assert _problem.startswith(tj.SCHEMA_PROBLEM + '：') and len(_problem) == len(tj.SCHEMA_PROBLEM) + 1 + 200
