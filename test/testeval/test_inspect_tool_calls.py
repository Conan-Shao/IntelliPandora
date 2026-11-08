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
