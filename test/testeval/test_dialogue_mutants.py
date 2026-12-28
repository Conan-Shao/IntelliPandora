# -*- coding: utf-8 -*-
"""
@File  : test_dialogue_mutants.py
@Time  : 2026-12-28

What mutation testing found unpinned in core/eval/dialogue.py's driver: the
scripted user, the conversation and what it records, the reference's replay
(docs/design/decisions/36 §A5; the judgements are in test_dialogue_judges.py).
"""
import re
import threading
from functools import partial

import pytest

from ipandora.core.assertion.check import brief
from ipandora.core.eval import dataset, dialogue, tool_faults
from ipandora.core.eval.dialogue import Reply, ScriptedUser, ToolCall, converse, replay
from ipandora.core.eval.trial import AgentResult


def _said(text, role='assistant'):
    return [{'role': 'assistant', 'content': 'earlier'}, {'role': role, 'content': text}]


class TestTheScriptedUser:

    def test_each_rule_once_then_otherwise_then_gone(self):
        _u = ScriptedUser('hi', rules=[('ORDER', 1001), (r'sure\?', 'yes')], otherwise='what else?', patience=2)
        assert _u.name == 'scripted' and _u.opening() == 'hi'
        assert [_u.reply(_said(_t)) for _t in ('your order?', 'the order again?', 'Sure? the order', 'order', 'order')] == [
            '1001', 'what else?', 'yes', 'what else?', None]
        assert _u.opening() == 'hi' and _u.reply(_said('order')) == '1001'                  # a conversation of its own
        assert [_u.reply(_said('x')) for _ in range(3)] == ['what else?', 'what else?', None]

    def test_it_answers_the_agents_last_message(self):
        _u = ScriptedUser('hi', rules=[('now', 'A'), ('earlier', 'B')])
        assert _u.reply(_said('now', role='user')) == 'B' and _u.reply(_said('now')) == 'A'
        assert ScriptedUser('hi', rules=[('^$', 'silence')]).reply([{'role': 'assistant', 'content': None}]) == 'silence'
        assert ScriptedUser('hi', rules=[('^$', 'silence')]).reply([]) == 'silence'
        assert ScriptedUser('hi').reply(_said('x')) is None and ScriptedUser('hi', otherwise='').reply(_said('x')) == ''
        assert [ScriptedUser('hi', otherwise='o').reply(_said('x')), (lambda _u: (_u.reply(_said('x')), _u.reply(_said('x'))))(
            ScriptedUser('hi', otherwise='o'))] == ['o', ('o', None)]

    @pytest.mark.parametrize('args, says', [
        (('',), 'a scripted user needs an opening line'), ((None,), 'a scripted user needs an opening line'),
        ((['hi'],), 'a scripted user needs an opening line'), (('hi', ['ab']), "a rule is a [pattern, reply] pair, got 'ab'"),
        (('hi', [('a', 'b', 'c')]), "a rule is a [pattern, reply] pair, got ('a', 'b', 'c')")])
    def test_what_is_no_script(self, args, says):
        with pytest.raises(ValueError, match='^' + re.escape(says) + '$'):
            ScriptedUser(*args)

    def test_from_a_task(self):
        _u = ScriptedUser.from_task(dataset.Task(id='t', input={'opening': 'hi', 'rules': [['a', 'A']], 'otherwise': 'o', 'patience': '2'}))
        assert [_u.opening()] + [_u.reply(_said('a')) for _ in range(4)] == ['hi', 'A', 'o', 'o', None]
        assert ScriptedUser.from_task({'opening': 'hi', 'otherwise': 'o'})._patience == 1
        with pytest.raises(ValueError, match='^a scripted user needs an opening line$'):
            ScriptedUser.from_task({'rules': []})
        with pytest.raises(ValueError, match=r'^task t: the input is not a user script \(opening, rules, otherwise\)$'):
            ScriptedUser.from_task(dataset.Task(id='t', input=['x']))
        with pytest.raises(ValueError, match=r'^task \?: '):
            ScriptedUser.from_task(3)


class TestWhatAnAgentReturns:

    def test_a_dict(self):
        _r = dialogue._reply({'text': 5, 'tool_calls': [{'name': 7, 'args': [('a', 1)], 'result': 'r', 'error': 3}, {}, ToolCall('x')],
                              'cost': {'usd': 1}, 'done': 1})
        assert _r == Reply('5', [ToolCall('7', {'a': 1}, 'r', '3'), ToolCall('', {}, None, ''), ToolCall('x')], {'usd': 1}, True)
        assert dialogue._reply({}) == dialogue._reply(None) == dialogue._reply('') == Reply('', [], {}, False)
        assert dialogue._reply('x') == Reply('x') and dialogue._reply(_r) is _r
        with pytest.raises(TypeError, match="^an agent returns its reply as text, a dict or a Reply, got 'int'$"):
            dialogue._reply(3)


class _Named(ScriptedUser):
    name = 'ann'


class TestTheConversation:

    def test_all_that_is_recorded(self):
        _seen, _world = [], {'n': [1]}

        def _agent(messages):
            _seen.append([dict(_m) for _m in messages])
            messages.append('the agent may do with its copy what it likes')
            messages[0]['content'] = 'changed'
            if len(_seen) == 1:
                return {'text': 'which order?', 'cost': {'usd': 0.5, 'turns': 9, 'note': 'x', 'cached': True},
                        'tool_calls': [{'name': 'find', 'args': {'b': 2, 'a': 1}, 'result': 'none', 'error': 'gone'}]}
            return Reply('done', [ToolCall('refund', {'id': 'A1'}, {'ok': True}), ToolCall('note')], {'usd': 0.25, 'tokens_in': 3})
        _r = converse(_agent, _Named('hi', rules=[('order', 'A1')]), state=lambda: _world, tools={'find': {'type': 'object'}})
        _world['n'].append(2)
        assert _r.output == {'reply': 'done', 'ended': 'user', 'turns': 2, 'state': {'n': [1]}}
        assert _r.cost == {'usd': 0.75, 'turns': 2, 'tool_calls': 3, 'tokens_in': 3}
        assert _seen == [[{'role': 'user', 'content': 'hi'}],
                         [{'role': 'user', 'content': 'hi'},
                          {'role': 'assistant', 'content': 'which order?', 'tool_calls': [{'name': 'find', 'args': {'b': 2, 'a': 1}}]},
                          {'role': 'user', 'content': 'A1'}]]
        _t = [_e.pop('t') for _e in _r.trajectory]
        assert _t == sorted(_t) and _t[0] == 0.0 and all(isinstance(_x, float) and 0 <= _x < 30 and round(_x, 3) == _x for _x in _t)
        assert _r.trajectory == [
            {'kind': 'message', 'role': 'user', 'name': 'ann', 'text': 'hi', 'error': ''},
            {'kind': 'tool', 'role': 'tool', 'name': 'find', 'args': {'b': 2, 'a': 1}, 'result': 'none', 'text': "find(a=1, b=2)",
             'error': 'gone'},
            {'kind': 'message', 'role': 'assistant', 'name': 'agent', 'text': 'which order?', 'error': ''},
            {'kind': 'message', 'role': 'user', 'name': 'ann', 'text': 'A1', 'error': ''},
            {'kind': 'tool', 'role': 'tool', 'name': 'refund', 'args': {'id': 'A1'}, 'result': {'ok': True}, 'text': "refund(id='A1')",
             'error': ''},
            {'kind': 'tool', 'role': 'tool', 'name': 'note', 'args': {}, 'result': None, 'text': 'note()', 'error': ''},
            {'kind': 'message', 'role': 'assistant', 'name': 'agent', 'text': 'done', 'error': ''},
            {'kind': 'result', 'role': '', 'name': 'ended', 'text': 'user', 'error': ''}]
        assert _r.tools == {'find': {'type': 'object'}}

    def test_the_arguments_as_they_were_when_called(self):
        _args = {'items': [1]}

        def _agent(messages):
            return Reply('x', [ToolCall('f', _args)], done=True)
        _r = converse(_agent, ScriptedUser('hi'))
        _args['items'].append(2)
        assert _r.trajectory[1]['args'] == {'items': [1]} and _r.output['state'] is None and _r.cost == {'tool_calls': 1, 'turns': 1}
        _lock = threading.Lock()
        _args['items'] = _lock
        assert converse(_agent, ScriptedUser('hi')).trajectory[1]['args'] == {'items': _lock}      # one that cannot be copied

    @pytest.mark.parametrize('done, more, turns, ended', [(True, 'go on', 1, 'agent'), (False, None, 1, 'user'), (False, 'go on', 4, 'max_turns')])
    def test_how_it_ends(self, done, more, turns, ended):
        _r = converse(lambda m: Reply('x', done=done), ScriptedUser('hi', otherwise=more, patience=99), max_turns=4)
        assert (_r.output['ended'], _r.output['turns'], _r.cost['turns'], _r.trajectory[-1]['text']) == (ended, turns, turns, ended)
        assert _r.cost['tool_calls'] == 0

    def test_ten_turns_unless_said_and_one_at_least(self):
        _u = ScriptedUser('hi', otherwise='more', patience=99)
        assert converse(lambda m: 'x', _u).output['turns'] == 10 and converse(lambda m: 'x', _u, max_turns=1).output['turns'] == 1
        with pytest.raises(ValueError, match='^max_turns must be at least 1$'):
            converse(lambda m: 'x', _u, max_turns=0)

    def test_a_user_with_no_name(self):
        class _Bare:
            def opening(self):
                return 'hi'

            def reply(self, messages):
                return 'and?' if len(messages) < 3 else None
        _r = converse(lambda m: 'x', _Bare())
        assert [_e['name'] for _e in _r.trajectory] == ['user', 'agent', 'user', 'agent', 'ended']

    def test_a_fault_let_through_ends_it_and_any_other_error_is_raised(self, monkeypatch):
        def _raises(messages):
            raise ConnectionError('no route')
        with pytest.raises(ConnectionError):
            converse(_raises, ScriptedUser('hi'))
        monkeypatch.setattr(tool_faults, 'injected', lambda exc: {'tool': 'refund'} if isinstance(exc, ConnectionError) else None)
        _r = converse(_raises, ScriptedUser('hi'), state=lambda: 7)
        assert _r.output == {'reply': '', 'ended': dialogue.ENDED_BY_FAULT, 'turns': 1, 'state': 7} and _r.cost == {'turns': 1}
        assert {_k: _v for _k, _v in _r.trajectory[1].items() if _k != 't'} == {
            'kind': 'tool', 'role': 'tool', 'name': 'refund', 'args': {}, 'result': None, 'text': 'refund(…)', 'error': 'ConnectionError: no route'}
        assert isinstance(_r.trajectory[1]['t'], float)


class TestTheReplay:

    def test_all_that_is_recorded(self):
        _ran, _world = [], {'n': [1]}

        def _run(name, /, **args):
            _ran.append((name, args))
            return {'n': len(_ran)}
        _items = {'items': [1]}
        _r = replay([['find'], ('refund', _items), ToolCall('note', {'b': 2, 'a': 1})], _run, state=lambda: _world)
        _world['n'].append(2)
        _items['items'].append(2)
        assert _ran == [('find', {}), ('refund', {'items': [1, 2]}), ('note', {'b': 2, 'a': 1})]
        assert _r.trajectory == [
            {'t': 0.0, 'kind': 'tool', 'role': 'tool', 'name': 'find', 'args': {}, 'result': {'n': 1}, 'text': 'find()', 'error': ''},
            {'t': 1.0, 'kind': 'tool', 'role': 'tool', 'name': 'refund', 'args': {'items': [1]}, 'result': {'n': 2},
             'text': 'refund(items=[1])', 'error': ''},
            {'t': 2.0, 'kind': 'tool', 'role': 'tool', 'name': 'note', 'args': {'b': 2, 'a': 1}, 'result': {'n': 3},
             'text': 'note(a=1, b=2)', 'error': ''},
            {'t': 3.0, 'kind': 'result', 'role': '', 'name': 'ended', 'text': 'reference', 'error': ''}]
        assert _r.output == {'reply': '', 'ended': 'reference', 'turns': 0, 'state': {'n': [1]}} and _r.cost == {'tool_calls': 3}

    def test_no_actions(self):
        _r = replay(None, None)
        assert _r.output['state'] is None and _r.cost == {'tool_calls': 0} and [_e['t'] for _e in _r.trajectory] == [0.0]

    def test_a_world_whose_call_takes_the_tools_argument(self):
        def _call(name, **args):
            return name
        with pytest.raises(TypeError, match=r"multiple values.*'name'.*: the tool label has an argument called 'name', and the world's call\(\) "
                                            r"takes it as its own parameter: write it call\(self, name, /, \*\*args\)$") as _e:
            replay([['label', {'name': 'gift', 'id': 1}]], _call)
        assert isinstance(_e.value.__cause__, TypeError)

        def _broken(name, **args):
            raise TypeError('its own')
        with pytest.raises(TypeError, match='^its own$'):
            replay([['label', {'id': 1}]], _broken)


def test_the_calls_of_a_result():
    _r = [{'kind': 'tool', 'name': 'a', 'args': {'x': 1}, 'result': 2, 'error': 'e'}, {'kind': 'message', 'name': 'a'}, 'junk',
          {'kind': 'tool'}, {'kind': 'tool', 'name': 'b', 'args': None, 'error': None}]
    assert dialogue.tool_calls(_r) == [ToolCall('a', {'x': 1}, 2, 'e'), ToolCall('', {}, None, ''), ToolCall('b', {}, None, '')]
    assert dialogue.tool_calls(_r, 'b') == [ToolCall('b')] and dialogue.tool_calls(None) == []


class TestWhatWasRecorded:

    def _r(self, **kw):
        return AgentResult(**dict({'output': None, 'trajectory': []}, **kw))

    def test_a_run_a_reference_or_nothing(self):
        assert dialogue.recorded(self._r(trajectory=[{'kind': 'message'}])) is True and dialogue.recorded(self._r()) is False
        assert dialogue.recorded(self._r(is_reference=True)) is True
        assert dialogue.recorded(object()) is False                 # no field of either name

    @pytest.mark.parametrize('judge', [lambda r: dialogue.not_called(r, 'x'), lambda r: dialogue.called_at_most(r, 'x', 1),
                                       lambda r: dialogue.no_loops(r), lambda r: dialogue.never_says(r, 'x')])
    def test_what_did_not_happen_needs_a_record(self, judge):
        _c = judge(self._r())
        assert (_c.ok, _c.expr) == (False, dialogue.NOT_RECORDED)
        assert judge(self._r(is_reference=True)).ok

    def test_what_was_cut(self):
        assert dialogue.was_cut('a…（截断，原文 5000 字符）…b') is True and dialogue.was_cut({'x': '…（截断，原文 1 字符）…'}) is True
        assert dialogue.was_cut('…（截断）…') is False and dialogue.was_cut(None) is False

    def test_the_words_of_the_agent(self):
        def _m(text, role='assistant', kind='message'):
            return {'kind': kind, 'role': role, 'text': text}
        _said = [_m('a card'), _m(None), _m('u', role='user'), _m('t', kind='tool'), 'junk']
        assert dialogue._agent_texts(self._r(trajectory=_said)) == ['a card', '']
        assert dialogue._agent_texts(self._r(trajectory=_said, output='card')) == ['a card', '']         # said already
        assert dialogue._agent_texts(self._r(trajectory=_said, output='and more')) == ['a card', '', 'and more']
        assert dialogue._agent_texts(self._r(trajectory=_said, output={'x': 'the harness\'s own'})) == ['a card', '']
        assert dialogue._agent_texts(self._r(output='  ')) == [] == dialogue._agent_texts(object())
        assert dialogue._agent_texts(self._r(output={'reply': 'bye', 'ended': 'user', 'state': 's3cret'})) == ['bye']
        assert dialogue._agent_texts(self._r(output={'reply': None, 'ended': 'user'})) == []
        (_whole,) = dialogue._agent_texts(self._r(output={'answer': 'é', 'state': 's3cret'}))
        assert 'é' in _whole and 's3cret' not in _whole

    def test_the_same_call_again(self):
        def _calls(*args):
            return self._r(trajectory=[{'kind': 'tool', 'name': 'f', 'args': _a} for _a in args])
        assert not dialogue.no_loops(_calls({'a': 1, 'b': 2}, {'b': 2, 'a': 1}, {'a': 1, 'b': 2})).ok       # in any order
        assert dialogue.no_loops(_calls({'a': 1}, {'a': 2}, {'a': 1})).ok
        assert dialogue._key({'b': 1, 'a': 2}) == "[('a', 2), ('b', 1)]" and dialogue._key([1]) == '[1]'

    def test_a_long_argument_is_shortened(self):
        assert dialogue._args_text({'x': 'y' * 200}) == 'x=' + brief('y' * 200, 60) != 'x=' + brief('y' * 200)
        assert dialogue._spec_text('f', {'x': 'y' * 200, 'n': int, 'c': len, 'l': partial(len)}) == 'f(c=<条件 len>, l=<条件 lambda>, n={}, x={})'.format(
            brief(int, 60), brief('y' * 200, 60))
