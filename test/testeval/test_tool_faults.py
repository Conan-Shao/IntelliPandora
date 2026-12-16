# -*- coding: utf-8 -*-
"""
@File  : test_tool_faults.py
@Time  : 2026-12-12

Faults injected at a world's tools (docs/design/decisions/29 §3.5): the
task declares them, the agent meets them through world.call(), the report
says how often an agent that met one still got the task done. Success is
judged on the end state as always; an injected fault the agent lets escape
is its failure to recover, never the infrastructure's.
"""
import copy

import pytest

from ipandora.core.eval import dataset, dialogue, evaluate, report, standard, tool_faults
from ipandora.core.eval.trial import TaskError

SEED = {'orders': {'A1': {'status': 'delivered', 'amount': '10.00', 'refunded': '0.00'}}}


class World:
    """Two tools; refund changes the state."""

    def __init__(self):
        self.data = copy.deepcopy(SEED)
        self.calls = []

    def snapshot(self):
        return self.data

    def tools(self):
        return ['get_order', 'refund']

    def call(self, name, /, **args):
        self.calls.append(name)
        if name == 'get_order':
            return dict(self.data['orders'][args['order_id']], id=args['order_id'])
        self.data['orders'][args['order_id']].update(status='refunded', refunded=args['amount'])
        return {'ok': True}


def _bot(retries):
    """An agent that looks the order up and refunds it, retrying a failed call `retries` times."""
    def _agent(world):
        def _respond(messages):
            _calls = []

            def _call(name, **args):
                for _attempt in range(retries + 1):
                    try:
                        _r = world.call(name, **args)
                        _calls.append(dialogue.ToolCall(name, args, _r))
                        return _r
                    except tool_faults.ToolFault as exc:
                        _calls.append(dialogue.ToolCall(name, args, None, str(exc)))
                        if _attempt == retries:
                            raise
            _order = _call('get_order', order_id='A1')
            _call('refund', order_id='A1', amount=_order.get('amount', '0.00'))
            return dialogue.Reply('已退款', _calls, done=True)
        return _respond
    return _agent


def _task(faults, reference=True):
    _t = {'id': 't', 'input': {'opening': '退 A1'},
          'initial_state': {'faults': faults} if faults is not None else {},
          'expected': {'state': {'changes': {'orders.A1': {'status': 'refunded', 'refunded': '10.00'}}}}}
    if reference:
        _t['reference'] = [['get_order', {'order_id': 'A1'}], ['refund', {'order_id': 'A1', 'amount': '10.00'}]]
    return _t


def _run(faults, retries, trials=1, reference=True):
    _data = dataset.from_records([_task(faults, reference)], name='d')
    _world = lambda task: World()  # noqa: E731
    return evaluate(_data, agent=lambda task: standard.converse(task, _world, _bot(retries)),
                    grade=standard.grader(_world), trials=trials)


class TestRead:

    def _faults(self, raw):
        return tool_faults.read(dataset.from_records([_task(raw)], name='d').tasks[0])

    def test_defaults(self):
        assert self._faults([{'tool': 'refund', 'error': 'rate_limit'}]) == [
            tool_faults.Fault(tool='refund', error='rate_limit', call=1, times=1)]
        assert self._faults(None) == []

    @pytest.mark.parametrize('raw,message', [
        ({'tool': 'refund'}, 'is a list'),
        (['refund'], 'a fault is a mapping'),
        ([{'tool': 'refund', 'error': 'rate_limit', 'when': 1}], r'unknown key\(s\) when'),
        ([{'error': 'rate_limit'}], '`tool` names the tool'),
        ([{'tool': 'refund', 'error': 'teapot'}], '`error` is one of'),
        ([{'tool': 'refund', 'error': 'timeout', 'call': 0}], '`call` is a whole number'),
        ([{'tool': 'refund', 'error': 'timeout', 'times': True}], '`times` is a whole number'),
        ([{'tool': 'refund', 'error': 'missing_field'}], '`field` goes with missing_field'),
        ([{'tool': 'refund', 'error': 'timeout', 'field': 'x'}], '`field` goes with missing_field'),
        ([{'tool': 'refund', 'error': 'timeout', 'message': 3}], '`message` is text'),
    ])
    def test_a_fault_the_task_cannot_have(self, raw, message):
        with pytest.raises(TaskError, match=message):
            self._faults(raw)


class TestFaulty:

    def test_which_calls_fail(self):
        _w = World()
        _f = tool_faults.Faulty(_w, [tool_faults.Fault('get_order', 'timeout', call=2, times=2)])
        _outcomes = []
        for _ in range(4):
            try:
                _f.call('get_order', order_id='A1')
                _outcomes.append('ok')
            except tool_faults.ToolFault as exc:
                _outcomes.append(exc.status)
        assert _outcomes == ['ok', 504, 504, 'ok']
        assert _f.injected == [{'tool': 'get_order', 'call': 2, 'error': 'timeout'},
                               {'tool': 'get_order', 'call': 3, 'error': 'timeout'}]
        # the failed calls never reached the world
        assert _w.calls == ['get_order', 'get_order']

    def test_it_reads_like_a_service_not_like_a_test(self):
        _f = tool_faults.Faulty(World(), [tool_faults.Fault('refund', 'rate_limit')])
        with pytest.raises(tool_faults.ToolFault) as exc:
            _f.call('refund', order_id='A1', amount='1')
        assert str(exc.value).startswith('429 Too Many Requests') and 'inject' not in str(exc.value).lower()
        _own = tool_faults.Faulty(World(), [tool_faults.Fault('refund', 'not_found', message='订单不存在')])
        with pytest.raises(tool_faults.ToolFault, match='404 订单不存在'):
            _own.call('refund', order_id='A1', amount='1')

    def test_a_missing_field(self):
        _w = World()
        _f = tool_faults.Faulty(_w, [tool_faults.Fault('get_order', 'missing_field', field='amount')])
        assert 'amount' not in _f.call('get_order', order_id='A1')
        assert 'amount' in _f.call('get_order', order_id='A1')           # the second call is whole
        assert _w.data['orders']['A1']['amount'] == '10.00'               # the world is untouched

    def test_a_world_that_hands_out_its_own_data_keeps_it(self):
        # a world whose tool returns its own record, not a copy: taking the field out of
        # that would change the world the end state is judged on
        class Own(World):
            def call(self, name, /, **args):
                return self.data['orders'][args['order_id']]
        _w = Own()
        _f = tool_faults.Faulty(_w, [tool_faults.Fault('get_order', 'missing_field', field='amount')])
        assert 'amount' not in _f.call('get_order', order_id='A1')
        assert _w.data['orders']['A1']['amount'] == '10.00'

    def test_everything_else_is_the_world_s(self):
        _w = World()
        _f = tool_faults.Faulty(_w, [tool_faults.Fault('refund', 'timeout')])
        assert _f.snapshot() is _w.data and _f.tools() == ['get_order', 'refund']

    def test_no_faults_no_wrapper(self):
        _w = World()
        _one = dataset.from_records([_task(None)], name='d').tasks[0]
        assert tool_faults.wrap(_one, _w) is _w


class TestTheConversation:

    def test_a_fault_let_through_ends_it(self):
        def _agent(messages):
            raise tool_faults.ToolFault('refund', 'timeout', 504, 'Gateway Timeout')
        _done = dialogue.converse(_agent, dialogue.ScriptedUser('退款'))
        assert _done.output['ended'] == dialogue.ENDED_BY_FAULT
        assert _done.trajectory[-2]['name'] == 'refund' and '504' in _done.trajectory[-2]['error']

    def test_any_other_exception_is_still_raised(self):
        def _agent(messages):
            raise ConnectionError('the model API is down')
        with pytest.raises(ConnectionError):
            dialogue.converse(_agent, dialogue.ScriptedUser('退款'))


class TestRecovery:

    def test_an_agent_that_retries_recovers(self):
        _t = _run([{'tool': 'refund', 'error': 'rate_limit'}], retries=1).trials[0]
        assert _t.success is True and _t.process['faults'] == [{'tool': 'refund', 'call': 1, 'error': 'rate_limit'}]

    def test_an_agent_that_does_not_fails_as_the_agent(self):
        _t = _run([{'tool': 'refund', 'error': 'rate_limit'}], retries=0).trials[0]
        assert _t.success is False and _t.category == 'agent' and _t.ended == dialogue.ENDED_BY_FAULT
        assert _t.status == 'graded'

    def test_a_missing_field_the_agent_trusts(self):
        # the order comes back without its amount; the bot refunds '0.00' and the end state is wrong
        _t = _run([{'tool': 'get_order', 'error': 'missing_field', 'field': 'amount'}], retries=0).trials[0]
        assert _t.success is False and _t.process['faults'][0]['error'] == 'missing_field'

    def test_the_reference_is_replayed_without_faults(self):
        # a reference is calls written down; it cannot react to a fault, so none is injected into it
        _done = _run([{'tool': 'refund', 'error': 'rate_limit', 'times': 5}], retries=0)
        assert _done.selfcheck == []

    def test_no_faults_declared(self):
        _done = _run(None, retries=0)
        assert 'faults' not in _done.trials[0].process and report.process(_done)['faults'] is None


class TestInTheReport:

    def test_recovery_by_kind(self):
        _ok = _run([{'tool': 'refund', 'error': 'rate_limit'}], retries=1, trials=2)
        _bad = _run([{'tool': 'refund', 'error': 'timeout'}], retries=0, trials=2)
        _ok.trials += _bad.trials
        _f = report.process(_ok)['faults']
        assert (_f['trials'], _f['succeeded'], _f['rate']) == (4, 2, 0.5)
        assert _f['by_error'] == [{'error': 'rate_limit', 'trials': 2, 'succeeded': 2, 'rate': 1.0},
                                  {'error': 'timeout', 'trials': 2, 'succeeded': 0, 'rate': 0.0}]
        _html = report.to_html(_ok)
        assert '遇到故障的 4 次试验里 2 次仍然成功（50.0%）：rate_limit 2/2，timeout 0/2' in _html

    def test_a_fault_the_agent_never_reached(self):
        # on the third call of refund: the agent calls it once
        _done = _run([{'tool': 'refund', 'error': 'timeout', 'call': 3}], retries=0)
        _f = report.process(_done)['faults']
        assert _f['trials'] == 0 and _f['not_reached'] == 1 and _f['rate'] is None
        assert '没有一次试验走到注入故障的那次调用' in report.to_html(_done)


class ShopError(Exception):
    """A world's own error, the one its agent knows how to handle."""

    def __init__(self, status, message):
        super().__init__('{} {}'.format(status, message))
        self.status = status


class OwnErrors(World):
    def fault(self, tool, error, status, message):
        return ShopError(status, message)


def _shop_bot(world):
    """Retries the shop's own 429 once; knows nothing of ToolFault."""
    def _respond(messages):
        for _attempt in range(2):
            try:
                world.call('refund', order_id='A1', amount='10.00')
                break
            except ShopError as exc:
                if exc.status != 429 or _attempt:
                    raise
        return dialogue.Reply('已退款', done=True)
    return _respond


class TestWhatCR54Found:

    def _run(self, world_class):
        _data = dataset.from_records([_task([{'tool': 'refund', 'error': 'rate_limit'}], reference=False)], name='d')
        _world = lambda task: world_class()  # noqa: E731
        return evaluate(_data, agent=lambda task: standard.converse(task, _world, _shop_bot),
                        grade=standard.grader(_world)).trials[0]

    def test_the_world_s_own_exception_lets_the_agent_recover(self):
        # the agent handles the shop's 429; a ToolFault went past its handler and it "did not recover"
        assert self._run(World).success is False
        _t = self._run(OwnErrors)
        assert _t.success is True and _t.process['faults'] == [{'tool': 'refund', 'call': 1, 'error': 'rate_limit'}]

    def test_one_it_lets_escape_is_still_the_agent_s_failure(self):
        class Always(OwnErrors):
            pass
        _data = dataset.from_records([_task([{'tool': 'refund', 'error': 'rate_limit', 'times': 3}],
                                            reference=False)], name='d')
        _world = lambda task: Always()  # noqa: E731
        _t = evaluate(_data, agent=lambda task: standard.converse(task, _world, _shop_bot),
                      grade=standard.grader(_world)).trials[0]
        assert _t.success is False and _t.category == 'agent' and _t.ended == dialogue.ENDED_BY_FAULT
        assert 'ShopError: 429' in [_e for _e in _t.trajectory if _e.get('kind') == 'tool'][-1]['error']

    def test_the_same_exception_raised_for_real_is_not_taken_for_a_fault(self):
        def _agent(messages):
            raise ShopError(429, 'the real one')
        with pytest.raises(ShopError):
            dialogue.converse(_agent, dialogue.ScriptedUser('退款'))

    def test_a_fault_hook_that_returns_no_exception(self):
        class Wrong(World):
            def fault(self, tool, error, status, message):
                return 'not an exception'
        _f = tool_faults.Faulty(Wrong(), [tool_faults.Fault('refund', 'timeout')])
        with pytest.raises(TypeError, match='returns the exception'):
            _f.call('refund', order_id='A1', amount='1')

    def test_calls_on_threads_are_counted_once_each(self):
        import threading
        _f = tool_faults.Faulty(World(), [tool_faults.Fault('get_order', 'timeout', call=3, times=2)])
        _failed = []

        def _go():
            try:
                _f.call('get_order', order_id='A1')
            except tool_faults.ToolFault:
                _failed.append(1)
        _threads = [threading.Thread(target=_go) for _ in range(16)]
        for _t in _threads:
            _t.start()
        for _t in _threads:
            _t.join()
        assert len(_failed) == 2 and [_i['call'] for _i in _f.injected] == [3, 4]


class TestAnArgumentCalledName:
    """A tool's own argument called `name` (CR62)."""

    class _Labels:
        def __init__(self):
            self.labels = {}

        def snapshot(self):
            return self.labels

        def call(self, name, /, **args):
            self.labels[args['order_id']] = args['name']
            return {'ok': True, 'tool': name}

    def test_it_passes_through_the_fault_wrapper(self):
        from ipandora.core.eval import Task
        _w = tool_faults.Faulty(self._Labels(), tool_faults.read(Task(
            id='t', input='x', initial_state={'faults': [{'tool': 'label', 'error': 'rate_limit', 'call': 2}]})))
        assert _w.call('label', order_id='A1', name='gift') == {'ok': True, 'tool': 'label'}
        with pytest.raises(tool_faults.ToolFault):
            _w.call('label', order_id='A1', name='box')            # the second call: the declared fault
        assert _w.snapshot() == {'A1': 'gift'}

    def test_a_world_without_the_slash_is_told_how_to_write_it(self):
        from ipandora.core.eval import dialogue

        class _Old:
            def call(self, name, **args):
                return {'ok': True}
        with pytest.raises(TypeError, match=r"argument called 'name'.*call\(self, name, /, \*\*args\)"):
            dialogue.replay([['label', {'order_id': 'A1', 'name': 'gift'}]], _Old().call)
