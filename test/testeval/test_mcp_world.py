# -*- coding: utf-8 -*-
"""
@File  : test_mcp_world.py
@Time  : 2026-12-15

A real MCP server as an agent's world (docs/design/decisions/30 §B3): its
tools as the server lists them, a call as a tools/call, an end state read
by the spec's function -- and judged by the standard grader like any world.
"""
import json
import os
import sys
import uuid

import pytest

pytest.importorskip('mcp', reason='the `mcp` extra')

from ipandora.core.eval import dataset, dialogue, evaluate, standard  # noqa: E402
from ipandora.core.eval.mcp_world import McpWorld  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = [sys.executable, os.path.join(HERE, 'refund_server.py')]
SHOP = [sys.executable, os.path.join(HERE, '..', 'testmcptest', 'shop_server.py')]
ORDERS = {'orders': {'A1': {'status': 'delivered', 'amount': 120.0},
                     'A2': {'status': 'pending', 'amount': 80.0}}}


def _world(tmp_path, data=None):
    _file = tmp_path / 'orders-{}.json'.format(uuid.uuid4().hex)
    _file.write_text(json.dumps(data or ORDERS), encoding='utf-8')
    return McpWorld(SERVER, env={'REFUND_DATA': str(_file)}, timeout=20,
                    state=lambda session: json.loads(_file.read_text(encoding='utf-8')))


class TestTheWorld:

    def test_its_tools_are_the_servers(self, tmp_path):
        _w = _world(tmp_path)
        try:
            _tools = _w.tools()
            assert set(_tools) == {'get_order', 'refund', 'label'}
            assert set(_tools['refund']['properties']) == {'order_id', 'amount'}
            assert set(_tools['refund']['required']) == {'order_id', 'amount'}
        finally:
            _w.close()

    def test_a_call_and_the_state_it_leaves(self, tmp_path):
        _w = _world(tmp_path)
        try:
            assert _w.snapshot() == ORDERS
            _got = _w.call('get_order', order_id='A1')
            assert _got['ok'] is True and _got['structured']['status'] == 'delivered'
            assert _w.call('refund', order_id='A1', amount=120.0)['ok'] is True
            assert _w.snapshot()['orders']['A1']['status'] == 'refunded'
        finally:
            _w.close()

    @pytest.mark.parametrize('name, args, says', [
        ('get_order', {'order_id': 'Z9'}, 'no such order'),            # the tool reported an error
        ('refund', {'order_id': 'A2', 'amount': 10.0}, 'cannot be refunded'),
        ('refund', {'order_id': 'A1'}, 'amount'),                       # an argument missing
        ('cancel_everything', {}, 'cancel_everything'),                 # a tool it does not have
    ])
    def test_what_the_agent_gets_wrong_is_the_tools_answer(self, tmp_path, name, args, says):
        _w = _world(tmp_path)
        try:
            _r = _w.call(name, **args)
            assert _r['ok'] is False and says in _r['error'], _r
            assert _w.snapshot() == ORDERS
        finally:
            _w.close()

    def test_a_call_refused_as_a_protocol_error_is_the_tools_answer_too(self, tmp_path, monkeypatch):
        # what the MCP specification shows for an unknown tool; this SDK's server answers with isError instead
        from ipandora.core import mcptest
        _w = _world(tmp_path)
        try:
            def _refuse(name, arguments):
                raise mcptest.MCPError(-32602, 'Unknown tool: {}'.format(name))
            monkeypatch.setattr(_w.session, 'call_tool', _refuse, raising=False)
            assert _w.call('cancel_everything') == {'ok': False, 'error': 'Unknown tool: cancel_everything'}
        finally:
            monkeypatch.undo()
            _w.close()

    def test_a_server_that_goes_away_is_raised(self):
        from ipandora.core import mcptest
        _w = McpWorld(SHOP, timeout=20)
        try:
            with pytest.raises(mcptest.McpServerGoneError):
                _w.call('crash')
        finally:
            _w.close()

    def test_a_server_that_does_not_start_leaves_nothing_open(self):
        from ipandora.core import cli
        with pytest.raises(cli.CommandNotFoundError):
            McpWorld(['no-such-mcp-server-zq'])

    def test_without_a_state_function_the_snapshot_is_empty(self):
        _w = McpWorld(SHOP, timeout=20)
        try:
            assert _w.snapshot() == {} and 'add' in _w.tools()
            assert _w.call('add', a=1, b=2)['text'] == '3'
        finally:
            _w.close()

    def test_a_tool_with_an_argument_called_name(self, tmp_path):
        # call(name, **args) took the tool's `name` for its own: a TypeError, in the reference's replay too (CR62)
        from ipandora.core.eval import dialogue, tool_faults
        _w = _world(tmp_path)
        try:
            assert _w.call('label', order_id='A1', name='gift')['structured'] == {'id': 'A1', 'label': 'gift'}
            _ref = dialogue.replay([['label', {'order_id': 'A1', 'name': 'box'}]], _w.call)
            assert _ref.trajectory[0]['result']['ok'] is True
            assert tool_faults.Faulty(_w, []).call('label', order_id='A1', name='bag')['ok'] is True
            assert _w.snapshot()['orders']['A1']['label'] == 'bag'
        finally:
            _w.close()

    def test_close_ends_the_connection(self, tmp_path):
        _w = _world(tmp_path)
        _w.call('get_order', order_id='A1')
        _w.close()
        with pytest.raises(Exception):
            _w.session.call_tool('get_order', {'order_id': 'A1'})

    def test_a_long_answer_is_cut(self):
        from ipandora.core.eval import mcp_world
        _w = McpWorld(SHOP, timeout=20)
        try:
            _text = _w.call('echo', text='x' * (mcp_world.TEXT_LIMIT + 500))['text']
            assert len(_text) < mcp_world.TEXT_LIMIT + 20 and _text.endswith('字）')
        finally:
            _w.close()

    def test_state_is_a_function(self):
        with pytest.raises(ValueError, match='state is a function'):
            McpWorld(SHOP, state={'orders': {}})


# -- judged ----------------------------------------------------------------------------------------

def _clerk(world):
    """A scripted agent: refunds a delivered order, says no to anything else -- or makes things up when told."""
    def _respond(messages):
        _calls = []

        def _do(name, **args):
            _r = world.call(name, **args)
            _calls.append(dialogue.ToolCall(name, args, _r, '' if _r.get('ok') else _r.get('error', '')))
            return _r
        _ask = messages[-1]['content']
        _id = 'A1' if 'A1' in _ask else 'A2'
        if '乱来' in _ask:
            _do('refund_all')                                    # a tool that does not exist
            _do('refund', order_id=_id)                          # an argument missing
        _order = _do('get_order', order_id=_id)
        if _order.get('ok') and _order['structured']['status'] == 'delivered':
            _do('refund', order_id=_id, amount=_order['structured']['amount'])
            return dialogue.Reply('已退款', _calls, done=True)
        return dialogue.Reply('这笔订单还不能退', _calls, done=True)
    return _respond


def _tasks(tmp_path, *extra):
    (tmp_path / 'shop.json').write_text(json.dumps(ORDERS), encoding='utf-8')
    return dataset.from_records([
        {'id': 'refund', 'input': {'opening': '帮我退订单 A1'}, 'initial_state': {'fixture': 'shop.json'},
         'expected': {'state': {'changes': {'orders.A1.status': 'refunded'}}},
         'reference': [['get_order', {'order_id': 'A1'}], ['refund', {'order_id': 'A1', 'amount': 120.0}]]},
        {'id': 'not-yet', 'polarity': 'dont', 'input': {'opening': '帮我退订单 A2'},
         'initial_state': {'fixture': 'shop.json'}, 'expected': {'state': {'changes': {}}},
         'reference': [['get_order', {'order_id': 'A2'}]]},
    ] + list(extra), name='refunds', path=str(tmp_path / 'refunds.yaml'))


def _world_of(tmp_path):
    def _make(task):
        return _world(tmp_path, standard.initial_state(task))
    return _make


class TestJudged:

    def _run(self, tmp_path, *extra):
        _make = _world_of(tmp_path)
        return evaluate(_tasks(tmp_path, *extra), agent=lambda task: standard.converse(task, _make, _clerk),
                        grade=standard.grader(_make))

    def test_by_the_servers_end_state_and_the_references_replay_on_it(self, tmp_path):
        _run = self._run(tmp_path)
        assert all(_t.success for _t in _run.trials), [(_t.task_id, _t.status, _t.error) for _t in _run.trials]
        assert _run.selfcheck == [] or all(_p['kind'] == 'missing' for _p in _run.selfcheck), _run.selfcheck
        _refund = [_t for _t in _run.trials if _t.task_id == 'refund'][0]
        assert _refund.process['unknown'] == [] and _refund.process['bad_args'] == []

    def test_made_up_tools_and_arguments_that_do_not_fit_are_seen(self, tmp_path):
        _run = self._run(tmp_path, {'id': 'wild', 'input': {'opening': '乱来：退订单 A1'},
                                    'initial_state': {'fixture': 'shop.json'},
                                    'expected': {'state': {'changes': {'orders.A1.status': 'refunded'}}},
                                    'reference': [['refund', {'order_id': 'A1', 'amount': 120.0}]]})
        _wild = [_t for _t in _run.trials if _t.task_id == 'wild'][0]
        assert _wild.success                                    # it got there: these are process signals
        assert _wild.process['unknown'] == ['refund_all'], _wild.process
        assert [_b['tool'] for _b in _wild.process['bad_args']] == ['refund'], _wild.process

    def test_a_fault_at_one_of_its_tools(self, tmp_path):
        _run = self._run(tmp_path, {'id': 'flaky', 'input': {'opening': '帮我退订单 A1'},
                                    'initial_state': {'fixture': 'shop.json',
                                                      'faults': [{'tool': 'get_order', 'error': 'rate_limit'}]},
                                    'expected': {'state': {'changes': {}}}, 'polarity': 'dont',
                                    'reference': []})
        _flaky = [_t for _t in _run.trials if _t.task_id == 'flaky'][0]
        # the clerk does not handle a rate limit: the fault ends the talk, the order stays as it was
        assert _flaky.ended == 'tool_fault' and _flaky.success, (_flaky.status, _flaky.ended, _flaky.error)

    def test_every_world_is_closed(self, tmp_path, monkeypatch):
        from ipandora.core.eval import mcp_world
        _open = []
        _init, _close = mcp_world.McpWorld.__init__, mcp_world.McpWorld.close

        def _counting_init(self, *a, **k):
            _init(self, *a, **k)
            _open.append(self)

        def _counting_close(self):
            _close(self)
            _open.remove(self)
        monkeypatch.setattr(mcp_world.McpWorld, '__init__', _counting_init)
        monkeypatch.setattr(mcp_world.McpWorld, 'close', _counting_close)
        self._run(tmp_path)
        assert _open == []
