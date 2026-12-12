# -*- coding: utf-8 -*-
"""
@File  : test_process.py
@Time  : 2026-12-12

Process signals (docs/design/decisions/29 §3.4): how many tool calls the
agent made against its task's reference, which calls named a tool it was not
given, which arguments a tool's schema refuses. Shown in the report and the
records, never judged.
"""
import pytest

from ipandora.core.assertion.check import Check
from ipandora.core.eval import AgentResult, dataset, dialogue, evaluate, records, report, trajectory
from ipandora.core.eval.trial import Trial

TOOLS = {
    'get_order': {'type': 'object', 'properties': {'order_id': {'type': 'string'}}, 'required': ['order_id'],
                  'additionalProperties': False},
    'refund': {'type': 'object', 'properties': {'order_id': {'type': 'string'}, 'amount': {'type': 'string'}},
               'required': ['order_id', 'amount'], 'additionalProperties': False},
    'note': None,                                  # given, arguments not described
}


def _calls(*calls):
    return [trajectory.tool(_name, _args, 'ok') for _name, _args in calls]


class TestReferenceCalls:

    def test_a_reference_written_as_tool_calls(self):
        assert trajectory.reference_calls([['get_order', {'order_id': 'A1'}], ['refund', {}]]) == 2
        assert trajectory.reference_calls([dialogue.ToolCall('get_order', {})]) == 1

    @pytest.mark.parametrize('reference', [None, [], 'patch text', [1, 2], [['get_order'], [3, {}]], {'a': 1}])
    def test_anything_else(self, reference):
        assert trajectory.reference_calls(reference) is None


class TestProcess:

    def test_steps(self):
        _p = trajectory.process(_calls(('get_order', {}), ('get_order', {}), ('refund', {}), ('refund', {})),
                                reference=2)
        assert _p['calls'] == 4 and _p['steps'] == 2.0
        assert trajectory.process(_calls(('get_order', {})))['steps'] is None        # no reference
        assert trajectory.process([], reference=2)['steps'] is None                  # no tool records

    def test_without_the_tools_nothing_is_known(self):
        _p = trajectory.process(_calls(('made_up', {})))
        assert _p['unknown'] is None and _p['bad_args'] is None

    def test_a_tool_it_was_not_given(self):
        _p = trajectory.process(_calls(('get_order', {'order_id': 'A1'}), ('lookup_user', {}), ('lookup_user', {})),
                                tools=TOOLS)
        assert _p['unknown'] == ['lookup_user', 'lookup_user'] and _p['bad_args'] == []

    @pytest.mark.parametrize('args,problem', [
        ({}, "'order_id' is a required property"),
        ({'order_id': 1001}, 'order_id：1001 is not of type'),
        ({'order_id': 'A1', 'force': True}, 'Additional properties are not allowed'),
    ])
    def test_arguments_the_schema_refuses(self, args, problem):
        _p = trajectory.process(_calls(('get_order', args)), tools=TOOLS)
        assert _p['unknown'] == [] and len(_p['bad_args']) == 1
        assert _p['bad_args'][0]['tool'] == 'get_order' and problem in _p['bad_args'][0]['problem']

    def test_a_tool_without_a_schema_is_not_checked(self):
        assert trajectory.process(_calls(('note', {'anything': 1})), tools=TOOLS)['bad_args'] == []

    def test_a_schema_that_is_not_one_is_named(self):
        _p = trajectory.process(_calls(('x', {})), tools={'x': {'type': 12}})
        assert trajectory.SCHEMA_PROBLEM in _p['bad_args'][0]['problem']


def _data():
    return dataset.from_records([
        {'id': 'long', 'input': {'opening': '退订单 A1'}, 'expected': {'called': [{'tool': 'refund'}]},
         'reference': [['get_order', {'order_id': 'A1'}], ['refund', {'order_id': 'A1', 'amount': '1.00'}]]},
        {'id': 'plain', 'input': 'x', 'expected': 1},
    ], name='d')


def _agent(task):
    _made = [('get_order', {'order_id': 'A1'})] * 3 + [('lookup_user', {}), ('refund', {'order_id': 'A1'})]
    return AgentResult(output=1, trajectory=_calls(*_made), tools=TOOLS)


def _grade(task, result):
    return [Check('答对了', True)]


class TestInARun:

    def test_each_trial_and_the_report(self):
        _run = evaluate(_data(), agent=_agent, grade=_grade, trials=2, check_references=False)
        _long = [_t for _t in _run.trials if _t.task_id == 'long'][0]
        assert _long.process['steps'] == 2.5 and _long.process['unknown'] == ['lookup_user']
        assert _long.process['bad_args'][0]['tool'] == 'refund'
        # never judged: the trial succeeds on its checks
        assert all(_t.success for _t in _run.trials)
        _plain = [_t for _t in _run.trials if _t.task_id == 'plain'][0]
        assert _plain.process['steps'] is None and _plain.process['reference'] is None
        _p = report.process(_run)
        assert _p['steps'] == {'trials': 2, 'median': 2.5, 'too_many': 2, 'worst': [{'task': 'long', 'steps': 2.5}]}
        assert _p['tools']['unknown'] == 4 and _p['tools']['unknown_names'] == [{'name': 'lookup_user', 'calls': 4}]
        assert _p['tools']['bad_args'] == 4 and _p['tools']['calls'] == 20
        _html = report.to_html(_run)
        assert '工具调用次数是参考解的 2.5 倍（中位数），2 次达到两倍以上，最多的：long（2.5 倍）' in _html
        assert '4 次调用了不存在的工具（lookup_user 4 次）' in _html
        assert report.to_dict(_run)['process'] == _p

    def test_the_records(self):
        _run = evaluate(_data(), agent=_agent, grade=_grade, check_references=False)
        _rows = {_r['task']: _r for _r in records.records(_run)}
        assert (_rows['long']['steps'], _rows['long']['unknown_tool_calls'], _rows['long']['bad_tool_args']) == \
            (2.5, 1, 1)
        assert _rows['plain']['steps'] is None

    def test_nothing_to_show_without_tools_or_references(self):
        _run = evaluate(dataset.from_records([{'id': 'a', 'input': 'x', 'expected': 1}], name='d'),
                        agent=lambda t: AgentResult(output=1), grade=_grade)
        assert report.process(_run) == {'steps': None, 'tools': None, 'faults': None, 'tools_problem': ''}
        assert '步数：' not in report.to_html(_run)

    def test_kept_in_report_json(self):
        _t = Trial(task_id='a', index=0, process={'calls': 1, 'steps': 0.5})
        assert Trial.from_dict(_t.to_dict()).process == {'calls': 1, 'steps': 0.5}
        assert Trial.from_dict({'task_id': 'a', 'index': 0}).process == {}
        assert Trial.from_dict({'task_id': 'a', 'index': 0, 'process': None}).process == {}


class TestTheConversation:

    def test_converse_carries_the_tools(self):
        _done = dialogue.converse(lambda m: dialogue.Reply('好的', done=True), dialogue.ScriptedUser('你好'),
                                  tools=TOOLS)
        assert _done.tools == TOOLS
        assert dialogue.converse(lambda m: dialogue.Reply('好的', done=True), dialogue.ScriptedUser('你好')).tools is None

    def test_the_standard_converse_asks_the_world(self):
        from ipandora.core.eval import standard

        class World:
            def snapshot(self):
                return {}

            def tools(self):
                return TOOLS
        _task = dataset.from_records([{'id': 'a', 'input': {'opening': '你好'}, 'expected': {'finished': True}}],
                                     name='d').tasks[0]
        _done = standard.converse(_task, lambda task: World(), lambda w: (lambda m: dialogue.Reply('好', done=True)))
        assert _done.tools == TOOLS


class TestEdges:

    def test_exactly_twice_is_the_long_way_round(self):
        from ipandora.core.eval import EvalRun
        from ipandora.core.eval.trial import Manifest
        _run = EvalRun(run_id='r', manifest=Manifest(), tasks=[{'id': 'a'}, {'id': 'b'}], trials=[
            Trial(task_id='a', index=0, process={'steps': 2.0}), Trial(task_id='b', index=0, process={'steps': 1.0})])
        _steps = report.process(_run)['steps']
        assert _steps['too_many'] == 1 and _steps['worst'] == [{'task': 'a', 'steps': 2.0}] and _steps['median'] == 1.5

    def test_in_parallel_too(self):
        _run = evaluate(_data(), agent=_agent, grade=_grade, trials=2, workers=2, check_references=False)
        assert sorted(_t.process['steps'] for _t in _run.trials if _t.task_id == 'long') == [2.5, 2.5]


class TestWhatCR53Found:

    URL = 'postgres://app:pw@db:5432/x'

    def _leaky(self, task):
        # an argument the schema refuses, holding a credential: the schema's message quotes it
        return AgentResult(output=1, trajectory=_calls(('get_order', {'order_id': [self.URL]})), tools=TOOLS)

    def test_the_report_redacts_what_the_schema_quotes(self):
        import json
        _run = evaluate(_data(), agent=self._leaky, grade=_grade, check_references=False)
        assert ':pw@' in json.dumps([_t.process for _t in _run.trials])     # in memory, as it was
        _json = json.dumps(report.to_dict(_run), ensure_ascii=False)
        assert ':pw@' not in _json and ':pw@' not in report.to_html(_run)
        # redacted, not dropped: the numbers are intact
        assert report.to_dict(_run)['process']['tools']['bad_args'] == 2

    def test_a_canary_is_masked_in_the_trial(self):
        class Setup:
            def mask(self, value):
                if isinstance(value, str):
                    return value.replace('CANARY-42', '<api_key>')
                if isinstance(value, dict):
                    return {_k: self.mask(_v) for _k, _v in value.items()}
                if isinstance(value, list):
                    return [self.mask(_v) for _v in value]
                return value

        def _agent(task):
            _r = AgentResult(output=1, trajectory=_calls(('CANARY-42', {}), ('get_order', {'order_id': ['CANARY-42']})),
                             tools=TOOLS)
            _r.setup = Setup()
            return _r
        _run = evaluate(_data(), agent=_agent, grade=_grade, check_references=False)
        assert 'CANARY-42' not in str([_t.process for _t in _run.trials])
        assert _run.trials[0].process['unknown'] == ['<api_key>']

    def test_a_list_of_names(self):
        _done = dialogue.converse(lambda m: dialogue.Reply('好的', done=True), dialogue.ScriptedUser('你好'),
                                  tools=['get_order', 'refund'])
        assert _done.tools == {'get_order': None, 'refund': None}
        _p = trajectory.process(_calls(('get_order', {}), ('made_up', {})), tools=trajectory.catalog(['get_order']))
        assert _p['unknown'] == ['made_up'] and _p['bad_args'] == []

    def test_a_catalog_it_cannot_read_is_said_not_hidden(self):
        _run = evaluate(_data(), agent=lambda t: AgentResult(output=1, trajectory=_calls(('x', {})), tools='get_order'),
                        grade=_grade, check_references=False)
        assert all(_t.success for _t in _run.trials)
        assert 'list of names' in _run.trials[0].process['tools_problem']
        assert _run.trials[0].process['unknown'] is None
        assert '工具清单读不懂' in report.to_html(_run)
