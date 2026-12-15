# -*- coding: utf-8 -*-
"""
@File  : test_tool_faults_mutants.py
@Time  : 2026-12-15

What systematic mutation testing of core/eval/tool_faults.py found unguarded
(docs/design/decisions/31 §A2): what each refusal says, a fault's own
message, nested fields taken out, and what a world's own fault() is given.
"""
import pytest

from ipandora.core.eval import tool_faults
from ipandora.core.eval.dataset import Task
from ipandora.core.eval.trial import TaskError


def _read(faults, state=None):
    return tool_faults.read(Task(id='t7', initial_state=dict(state or {}, faults=faults)))


def _refused(message, faults):
    with pytest.raises(TaskError) as _info:
        _read(faults)
    assert str(_info.value) == message


class TestRead:

    @pytest.mark.parametrize('faults, message', [
        ('x', 'task t7: initial_state.faults is a list'),
        ([{'tool': 'a', 'error': 'timeout'}, 3], 'task t7: initial_state.faults[1]: a fault is a mapping: '
                                                  '{tool: ..., error: ...}'),
        ([{'tool': 'a', 'error': 'timeout', 'z': 1, 'y': 1}], 'task t7: initial_state.faults[0]: unknown key(s) y, z'),
        ([{'error': 'timeout'}], 'task t7: initial_state.faults[0]: `tool` names the tool whose calls fail'),
        ([{'tool': 'a', 'error': 'boom'}], 'task t7: initial_state.faults[0]: `error` is one of rate_limit, '
                                           'not_found, server_error, timeout, missing_field'),
        ([{'tool': 'a', 'error': 'timeout', 'call': 0}], 'task t7: initial_state.faults[0]: `call` is a whole number, '
                                                         '1 or more'),
        ([{'tool': 'a', 'error': 'timeout', 'times': True}], 'task t7: initial_state.faults[0]: `times` is a whole '
                                                             'number, 1 or more'),
        ([{'tool': 'a', 'error': 'timeout', 'field': 'x'}], 'task t7: initial_state.faults[0]: `field` goes with '
                                                            'missing_field, and only with it'),
        ([{'tool': 'a', 'error': 'timeout', 'message': 3}], 'task t7: initial_state.faults[0]: `message` is text'),
    ])
    def test_what_a_bad_fault_says(self, faults, message):
        _refused(message, faults)

    def test_one_call_by_default(self):
        assert _read([{'tool': 'a', 'error': 'timeout'}]) == [tool_faults.Fault('a', 'timeout', 1, 1, '', '')]

    def test_a_fault_keeps_its_message(self):
        assert _read([{'tool': 'a', 'error': 'timeout', 'message': 'slow'}])[0].message == 'slow'

    def test_a_task_whose_state_is_not_a_mapping_has_no_faults(self):
        assert tool_faults.read(Task(id='t7', initial_state='a repo')) == []


class _World:
    def __init__(self, result=None, own=None):
        self.result = result
        self.own = own
        self.given = []

    def call(self, name, /, **args):
        return self.result

    def fault(self, *given):
        self.given.append(given)
        return self.own


class TestFaulty:

    def test_a_nested_field_is_taken_out_and_the_world_keeps_its_own(self):
        _result = {'order': {'id': 'A1', 'status': 'paid', 'tags': ['x']}}
        _w = tool_faults.Faulty(_World(_result), [tool_faults.Fault('get', 'missing_field', field='order.status')])
        assert _w.call('get') == {'order': {'id': 'A1', 'tags': ['x']}}
        assert _result == {'order': {'id': 'A1', 'status': 'paid', 'tags': ['x']}}

    @pytest.mark.parametrize('field', ['order.missing.status', 'nothing.status', 'order.id.x', 'order.nope'])
    def test_a_path_that_is_not_there_leaves_the_result(self, field):
        _result = {'order': {'id': 'A1'}}
        _w = tool_faults.Faulty(_World(_result), [tool_faults.Fault('get', 'missing_field', field=field)])
        assert _w.call('get') == _result

    def test_a_top_level_field(self):
        _w = tool_faults.Faulty(_World({'a': 1, 'b': 2}), [tool_faults.Fault('get', 'missing_field', field='a')])
        assert _w.call('get') == {'b': 2}

    def test_the_world_is_told_what_to_raise(self):
        class ShopError(Exception):
            pass
        _world = _World(own=ShopError('own'))
        _w = tool_faults.Faulty(_world, [tool_faults.Fault('refund', 'rate_limit', message='slow down')])
        with pytest.raises(ShopError) as _info:
            _w.call('refund')
        assert _world.given == [('refund', 'rate_limit', 429, 'slow down')]
        assert tool_faults.injected(_info.value) == {'tool': 'refund', 'error': 'rate_limit'}

    def test_a_tool_fault_names_its_tool_and_error(self):
        _w = tool_faults.Faulty(_World(), [tool_faults.Fault('refund', 'not_found')])
        with pytest.raises(tool_faults.ToolFault) as _info:
            _w.call('refund')
        assert (_info.value.tool, _info.value.error, _info.value.status, str(_info.value)) == (
            'refund', 'not_found', 404, '404 Not Found')
        _plain = tool_faults.ToolFault('t', 'timeout', 504, 'x')
        assert tool_faults.injected(_plain) == {'tool': 't', 'error': 'timeout'}

    def test_a_fault_that_is_not_an_exception(self):
        _w = tool_faults.Faulty(_World(own='nope'), [tool_faults.Fault('refund', 'timeout')])
        with pytest.raises(TypeError) as _info:
            _w.call('refund')
        assert str(_info.value) == "the world's fault() returns the exception its tool would raise, got 'nope'"
