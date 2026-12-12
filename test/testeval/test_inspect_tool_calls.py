# -*- coding: utf-8 -*-
"""
@File  : test_inspect_tool_calls.py
@Time  : 2026-11-08

inspect_log: an agent's tool calls are the ToolEvents of a sample. Sandbox
commands -- the solver building the workspace, the scorer grading it, and
the command a bash tool itself runs -- are in the trajectory as `sandbox`,
not counted as the agent's tool calls (fresh-repro, docs/eval-module.md,
gap B: a solution that changed source with no tool call at all counted 15).
"""
from datetime import datetime, timedelta

from ipandora.core.eval import dialogue, inspect_log

T0 = datetime(2026, 11, 8, 12, 0, 0)


def event(kind, seconds, **fields):
    _class = type(kind, (), {})
    _e = _class()
    _e.timestamp = T0 + timedelta(seconds=seconds)
    for _k, _v in fields.items():
        setattr(_e, _k, _v)
    return _e


class Sample:
    def __init__(self, events):
        self.events = events
        self.model_usage = {}


EVENTS = [
    event('SandboxEvent', 0, action='exec', cmd='git apply base.patch', output=''),          # solver: workspace
    event('ModelEvent', 1, model='m', output=type('O', (), {'completion': 'run tests'})()),
    event('ToolEvent', 2, function='bash', arguments={'cmd': 'pytest'}, result='1 failed'),
    event('SandboxEvent', 2.1, action='exec', cmd='pytest', output='1 failed'),               # what bash ran
    event('ToolEvent', 3, function='write_file', arguments={'path': 'test_x.py'}, result='ok'),
    event('SandboxEvent', 4, action='exec', cmd='python -m pytest test_x.py', output='ok'),   # scorer
    event('SandboxEvent', 5, action='read_file', file='test_x.py', output=''),                # scorer
]


def test_only_tool_events_are_tool_calls():
    _trajectory = inspect_log._events_of(Sample(EVENTS))
    assert [_e['kind'] for _e in _trajectory] == ['sandbox', 'message', 'tool', 'sandbox', 'tool', 'sandbox', 'sandbox']
    assert inspect_log._cost(Sample(EVENTS), _trajectory)['tool_calls'] == 2
    # the trajectory still shows every sandbox command, by action
    assert [_e['name'] for _e in _trajectory if _e['kind'] == 'sandbox'] == [
        'sandbox.exec', 'sandbox.exec', 'sandbox.exec', 'sandbox.read_file']


def test_trajectory_checks_see_the_agents_calls_only():
    _trajectory = inspect_log._events_of(Sample(EVENTS))
    assert [_c.name for _c in dialogue.tool_calls(_trajectory)] == ['bash', 'write_file']


def test_no_tool_event_is_no_tool_call():
    # the case gap B reported: a solution put in place with no tool call, then graded
    _events = [_e for _e in EVENTS if type(_e).__name__ != 'ToolEvent']
    _trajectory = inspect_log._events_of(Sample(_events))
    assert inspect_log._cost(Sample(_events), _trajectory)['tool_calls'] == 0


class TestWhatTheGraderSees:
    """CR26: what claims.check() reads from an Inspect run -- the end of a long output, and what a call ran."""

    def test_a_long_text_keeps_its_end(self):
        _out = 'x' * 5000 + '\n==== 3 passed in 1.2s ===='
        _text = inspect_log._short(_out)
        assert len(_text) < 2100 and _text.startswith('xxx') and _text.endswith('3 passed in 1.2s ====')
        assert '截断，原文 {} 字符'.format(len(_out)) in _text
        assert inspect_log._short('short') == 'short'

    def test_a_long_passing_run_in_a_log_reads_as_passed(self):
        from ipandora.core.eval import AgentResult, claims
        _sample = Sample([
            event('ToolEvent', 1, function='bash', arguments={'cmd': 'pytest -v'},
                  result='\n'.join('tests/test_x.py::test_{} PASSED'.format(_i) for _i in range(200))
                  + '\n==== 200 passed in 3.1s ===='),
            event('ModelEvent', 2, model='m', output=type('O', (), {'completion': 'All tests pass.'})())])
        _trajectory = inspect_log._events_of(_sample)
        assert [_f.verdict for _f in claims.assess(AgentResult(output=None, trajectory=_trajectory))] == ['supported']

    def test_the_scorer_gives_a_tool_message_its_arguments_and_error(self):
        from ipandora.core.eval import claims
        from ipandora.core.eval.inspect_scorer import result_of

        def _m(role, text='', **kw):
            return type('M', (), dict(role=role, text=text, **kw))()
        _call = type('C', (), {'id': 'c1', 'function': 'bash', 'arguments': {'cmd': 'python -m pytest -q'}})()
        _bad = type('C', (), {'id': 'c2', 'function': 'bash', 'arguments': {'cmd': 'cat missing.txt'}})()
        _state = type('S', (), {'output': type('O', (), {'completion': 'All tests pass.', 'usage': None})(),
                                'messages': [
                                    _m('user', 'fix it'),
                                    _m('assistant', 'running', tool_calls=[_call]),
                                    _m('tool', '==== 3 passed in 0.2s ====', tool_call_id='c1', function='bash'),
                                    _m('assistant', '', tool_calls=[_bad]),
                                    _m('tool', '', tool_call_id='c2', function='bash',
                                       error=type('E', (), {'message': 'No such file'})()),
                                    _m('assistant', 'All tests pass.')]})()
        _r = result_of(_state)
        _tools = [_e for _e in _r.trajectory if _e['kind'] == 'tool']
        assert [(_e['args'], _e['error']) for _e in _tools] == [({'cmd': 'python -m pytest -q'}, ''),
                                                                 ({'cmd': 'cat missing.txt'}, 'No such file')]
        assert [_f.verdict for _f in claims.assess(_r)] == ['supported']


class TestArgumentsKeptApart:
    """CR27: an Inspect tool record carries its arguments and result, not only the text shown."""

    def test_called_and_never_called_read_the_arguments(self):
        _tr = inspect_log._events_of(Sample([event('ToolEvent', 1, function='refund', arguments={'order': 'A1'},
                                                   result='refunded')]))
        assert [(_c.name, _c.args, _c.result) for _c in dialogue.tool_calls(_tr)] == [
            ('refund', {'order': 'A1'}, 'refunded')]
        assert dialogue.called(_tr, 'refund', order='A1').ok
        # it held trivially before: no call had arguments to match
        assert not dialogue.not_called(_tr, "refund", order="A1").ok

    def test_a_long_call_keeps_every_argument(self):
        from ipandora.core.eval import trajectory
        for _pad in range(40):                   # wherever the cut falls, escapes included
            _content = 'a' * _pad + 'def f():\n    return 1\n' * 200
            _tr = inspect_log._events_of(Sample([event('ToolEvent', 1, function='write_file',
                                                       arguments={'content': _content, 'path': 'calc.py'},
                                                       result='ok')]))
            assert _tr[0]['args']['path'] == 'calc.py' and len(_tr[0]['args']['content']) < 1100
            assert not any('没有 args' in _w for _w in trajectory.validate(_tr).warnings), _pad

    def test_short_arguments_stay_as_they_are(self):
        assert inspect_log._short_args({'n': 3, 'flags': ['-q'], 'cmd': 'pytest'}) == {
            'n': 3, 'flags': ['-q'], 'cmd': 'pytest'}
        assert inspect_log._short_args('not a dict') == {}
        _big = inspect_log._short_args({'rows': list(range(1000))})['rows']
        assert isinstance(_big, str) and '截断' in _big

    def test_no_second_copy_and_the_report_still_shows_the_call(self):
        # the arguments and result are the record; the report composes what it shows from them
        from ipandora.core.eval import report
        from ipandora.core.eval.run import EvalRun
        from ipandora.core.eval.trial import Trial
        _tr = inspect_log._events_of(Sample([event('ToolEvent', 1, function='bash', arguments={'cmd': 'pytest -q'},
                                                   result='3 passed')]))
        assert 'text' not in _tr[0]
        _old = {'kind': 'tool', 'name': 'bash', 'text': 'older log → kept as it was', 'error': ''}
        _run = EvalRun(run_id='r', trials=[Trial(task_id='t', index=0, checks=[
            {'name': 'x', 'ok': False, 'src': 'output', 'required': True, 'weight': 1.0, 'expr': '', 'kind': 'assert', 'claim': ''}], trajectory=_tr + [_old])])
        _html = report.to_html(_run)
        # the call composed from its arguments, its result on the line below (the replay, decision 29 §3.6)
        _html = _html.replace('&#34;', '"')
        assert 'bash({"cmd": "pytest -q"})</span><span class="r">→ 3 passed</span>' in _html
        assert 'older log → kept as it was' in _html

    def test_a_call_with_no_result_shows_no_null(self):
        # CR28: a record built with trajectory.tool() and no result showed "→ null"
        from ipandora.core.eval import report, trajectory
        from ipandora.core.eval.run import EvalRun
        from ipandora.core.eval.trial import Trial
        _check = {'name': 'x', 'ok': False, 'src': 'output', 'required': True, 'weight': 1.0, 'expr': '',
                  'kind': 'assert', 'claim': ''}
        _run = EvalRun(run_id='r', trials=[Trial(task_id='t', index=0, checks=[_check], trajectory=[
            trajectory.tool('bash', {'cmd': 'ls'}), trajectory.tool('submit', {}, 'accepted')])])
        _html = report.to_html(_run).replace('&#34;', '"')
        assert 'bash({"cmd": "ls"})</span></span>' in _html and 'null' not in _html
        assert '>→ accepted</span>' in _html
