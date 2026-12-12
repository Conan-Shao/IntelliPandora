# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : trajectory.py
@Time  : 2026-11-17

What an agent did, as the graders read it: AgentResult.trajectory, a list of
records in order. An adapter that runs an agent -- a CLI agent in a
container, an SDK loop, an Inspect log -- writes these; the graders that
judge how the agent worked read them:

| grader                                   | reads                                              |
|------------------------------------------|----------------------------------------------------|
| claims.check (`claims_backed`)           | tool calls' args, result, error; the last message   |
| dialogue.called / never_called / repeats | tool calls' name and args                           |
| safety (canaries, injections, allowlist) | tool calls; the agent's messages                    |
| dialogue.says / never_says               | the agent's messages                                |
| the report                               | every record: t, kind, name, text, error            |

A run whose tool calls are counted (cost['tool_calls']) but not written as
records looks to all of them like a run with no tool calls: "tests pass"
has no evidence, `never_called` holds trivially. validate() says so.

Records -- plain dicts; keys not listed are kept and ignored:

| kind      | required                  | optional                          | what it is                                 |
|-----------|---------------------------|-----------------------------------|--------------------------------------------|
| message   | role, text                | t, name, error                    | a message: role assistant (the agent),     |
|           |                           |                                   | user, or system                            |
| tool      | name                      | args, result, error, text, t      | one tool call the agent made: args a dict  |
|           |                           |                                   | ({'cmd': 'pytest -q'}), result what came   |
|           |                           |                                   | back, error why it failed ('' if it did    |
|           |                           |                                   | not)                                       |
| sandbox   | text                      | t, name, error                    | a command the harness ran, not the agent:  |
|           |                           |                                   | building the workspace, grading it         |
| result    | name                      | t, text, error                    | how the run ended: name 'error' or 'limit' |

`t` is seconds since the run started. A tool record with no `args` may carry
a text instead -- the arguments as JSON, ' → ', the result, as records read
from Inspect logs used to -- and the graders read that; anything else without
`args` leaves them nothing to read.

The helpers build records the graders read: message(), tool(), sandbox(),
ended().
"""
import json
import numbers
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

MESSAGE, TOOL, SANDBOX, RESULT = 'message', 'tool', 'sandbox', 'result'
KINDS = (MESSAGE, TOOL, SANDBOX, RESULT)
ROLES = ('assistant', 'user', 'system')
REQUIRED = {MESSAGE: ('role', 'text'), TOOL: ('name',), SANDBOX: ('text',), RESULT: ('name',)}
ENDINGS = ('error', 'limit')


def _timed(record: Dict[str, Any], t: Optional[float]) -> Dict[str, Any]:
    if t is not None:
        record['t'] = float(t)
    return record


def message(text: str, role: str = 'assistant', t: Optional[float] = None) -> Dict[str, Any]:
    """A message; role 'assistant' is the agent's."""
    if role not in ROLES:
        raise ValueError('message(): role is one of {}, not {!r}'.format(', '.join(ROLES), role))
    return _timed({'kind': MESSAGE, 'role': role, 'text': str(text or ''), 'error': ''}, t)


def tool(name: str, args: Optional[Dict[str, Any]] = None, result: Any = None, error: str = '',
         t: Optional[float] = None) -> Dict[str, Any]:
    """One tool call the agent made: tool('bash', {'cmd': 'pytest -q'}, '3 passed')."""
    if not name:
        raise ValueError('tool(): a tool call has a name')
    if args is not None and not isinstance(args, dict):
        raise ValueError('tool(): args is a dict of argument name -> value, not {}'.format(type(args).__name__))
    return _timed({'kind': TOOL, 'role': 'tool', 'name': str(name), 'args': dict(args or {}), 'result': result,
                   'error': str(error or '')}, t)


def sandbox(text: str, t: Optional[float] = None) -> Dict[str, Any]:
    """A command the harness ran in the sandbox -- not one of the agent's calls."""
    return _timed({'kind': SANDBOX, 'role': '', 'name': 'sandbox', 'text': str(text or ''), 'error': ''}, t)


def ended(how: str, text: str = '', t: Optional[float] = None) -> Dict[str, Any]:
    """How the run ended when it did not end by itself: 'error' or 'limit'."""
    if how not in ENDINGS:
        raise ValueError('ended(): how is one of {}, not {!r}'.format(', '.join(ENDINGS), how))
    return _timed({'kind': RESULT, 'role': '', 'name': how, 'text': str(text or ''), 'error': ''}, t)


@dataclass
class Validation:
    """validate()'s answer. `errors`: records the graders cannot read. `warnings`: what they will not see."""
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def __bool__(self) -> bool:
        return self.ok

    def __str__(self) -> str:
        _lines = ['错误：' + _e for _e in self.errors] + ['提醒：' + _w for _w in self.warnings]
        return '\n'.join(_lines) or '轨迹可以读'


def _inspect_args(text: Any) -> bool:
    if not isinstance(text, str) or ' → ' not in text:
        return False
    try:
        return isinstance(json.loads(text.split(' → ', 1)[0]), dict)
    except ValueError:
        return False


def validate(trajectory: Any, cost: Optional[Dict[str, Any]] = None) -> Validation:
    """
    Check a trajectory -- AgentResult, or its list of records -- against the
    format above, and say what the graders will not be able to see.
    `cost`: the run's cost; taken from an AgentResult when not given.

        assert trajectory.validate(result), trajectory.validate(result)
    """
    if cost is None:
        cost = getattr(trajectory, 'cost', None)
    _records = getattr(trajectory, 'trajectory', trajectory)
    _out = Validation()
    if _records is None:
        _records = []
    if not isinstance(_records, (list, tuple)):
        _out.errors.append('轨迹是一个列表，不是 {}'.format(type(_records).__name__))
        return _out
    _tools, _no_args, _assistant, _last_t = 0, [], 0, None
    for _i, _r in enumerate(_records):
        _where = '第 {} 条'.format(_i + 1)
        if not isinstance(_r, dict):
            _out.errors.append('{}不是字典（{}）'.format(_where, type(_r).__name__))
            continue
        _kind = _r.get('kind')
        if _kind not in KINDS:
            _out.errors.append('{}的 kind 是 {!r}，应是 {} 之一'.format(_where, _kind, ', '.join(KINDS)))
            continue
        # a message's text may be empty (a turn that only called tools); every other required field may not
        _missing = [_k for _k in REQUIRED[_kind]
                    if _r.get(_k) is None or (_r.get(_k) == '' and not (_kind == MESSAGE and _k == 'text'))]
        if _missing:
            _out.errors.append('{}（{}）缺少 {}'.format(_where, _kind, ', '.join(_missing)))
        _t = _r.get('t')
        if _t is not None:
            if not isinstance(_t, numbers.Real) or isinstance(_t, bool):
                _out.errors.append('{}的 t 是从开始算起的秒数，不是 {!r}'.format(_where, _t))
            else:
                if _last_t is not None and _t < _last_t:
                    _out.warnings.append('{}的 t（{:g}）比前一条早：记录要按发生的顺序排'.format(_where, _t))
                _last_t = _t
        if _r.get('error') not in (None, '') and not isinstance(_r.get('error'), str):
            _out.errors.append('{}的 error 是文字（没有出错就是空字符串），不是 {}'.format(_where, type(_r['error']).__name__))
        if _kind == MESSAGE:
            if _r.get('role') not in ROLES:
                _out.errors.append('{}的 role 是 {!r}，应是 {} 之一'.format(_where, _r.get('role'), ', '.join(ROLES)))
            if not isinstance(_r.get('text', ''), str):
                _out.errors.append('{}的 text 是文字，不是 {}'.format(_where, type(_r.get('text')).__name__))
            elif _r.get('role') == 'assistant' and _r.get('text', '').strip():
                _assistant += 1
        elif _kind == TOOL:
            _tools += 1
            _args = _r.get('args')
            if _args is not None and not isinstance(_args, dict):
                _out.errors.append('{}（{}）的 args 是参数名到值的字典，不是 {}'.format(
                    _where, _r.get('name'), type(_args).__name__))
            elif not _args and not _inspect_args(_r.get('text')):
                _no_args.append(_i + 1)
    if _no_args:
        _out.warnings.append('{} 条工具调用没有 args（第 {} 条{}）：看不到它运行了什么，"测试通过"找不到证据，'
                             'called / never_called 不能按参数判'.format(
                                 len(_no_args), '、'.join(str(_n) for _n in _no_args[:5]),
                                 ' 等' if len(_no_args) > 5 else ''))
    _counted = (cost or {}).get('tool_calls') if isinstance(cost, dict) else None
    if not _tools and isinstance(_counted, numbers.Real) and _counted > 0:
        _out.warnings.append('成本里记了 {:g} 次工具调用，轨迹里一条也没有：claims_backed、called、never_called、'
                             '安全判定都当它没有调用过工具。每次调用写一条 kind: tool 的记录'.format(_counted))
    elif _tools and isinstance(_counted, numbers.Real) and _counted != _tools:
        _out.warnings.append('成本里记了 {:g} 次工具调用，轨迹里有 {} 条'.format(_counted, _tools))
    if _records and not _assistant:
        _out.warnings.append('没有 agent 说的话（role assistant 的 message）：声称核对只能读 output，'
                             'says / never_says 没有可判的')
    return _out


def tool_errors(trajectory: Any) -> Dict[str, Any]:
    """
    How many of the agent's tool calls failed: {'calls', 'errored', 'rate'},
    from the tool records (AgentResult, or its list). A call failed when its
    record has an error. No tool records -- a harness that only counted the
    calls -- gives calls 0 and rate None: not known, rather than none failed.

    A process signal, never a judgement: a call that fails and is retried
    well is part of working. Many of them are a run that fought its tools.
    """
    _records = getattr(trajectory, 'trajectory', trajectory) or []
    _calls = [_r for _r in _records if isinstance(_r, dict) and _r.get('kind') == TOOL]
    _errored = sum(1 for _r in _calls if _r.get('error'))
    return {'calls': len(_calls), 'errored': _errored, 'rate': (_errored / len(_calls)) if _calls else None}


def reference_calls(reference: Any) -> Optional[int]:
    """
    How many tool calls a reference written as tool calls makes -- [[name,
    args], ...], the form a multi-turn task's reference takes -- or None for
    a reference of any other form, or none.
    """
    if not isinstance(reference, (list, tuple)) or not reference:
        return None
    for _c in reference:
        _name = getattr(_c, 'name', None) if not isinstance(_c, (list, tuple)) else (_c[0] if _c else None)
        if not isinstance(_name, str):
            return None
    return len(reference)


SCHEMA_PROBLEM = '工具声明的参数 schema 无效'


def catalog(tools: Any) -> Optional[Dict[str, Any]]:
    """
    The tools an agent was given, as name -> JSON Schema of the arguments
    (None: not described). A mapping is taken as it is; a list of names --
    what a world without schemas naturally returns -- is names without
    schemas. None stays None: not known.
    """
    if tools is None:
        return None
    if isinstance(tools, dict):
        return dict(tools)
    if isinstance(tools, (str, bytes)):
        raise ValueError('tools is name -> JSON Schema, or a list of names; got the text {!r}'.format(tools))
    _out = {}
    for _name in tools:
        if not isinstance(_name, str):
            raise ValueError('tools is name -> JSON Schema, or a list of names; got {!r}'.format(_name))
        _out[_name] = None
    return _out


def process(trajectory: Any, tools: Optional[Dict[str, Any]] = None,
            reference: Optional[int] = None) -> Dict[str, Any]:
    """
    Process signals of one trial, from its tool records (docs/design/decisions/29 §3.4).
    Never a judgement: write a check of your own to judge on one.

    - steps: the agent's tool calls over the reference's (`reference`, its
      count of calls): 1 is as many as the reference, 2 twice as many. None
      without a reference written as tool calls, or without tool records.
    - unknown: calls of a tool the agent was not given -- `tools`, name ->
      the JSON Schema of its arguments (None: not described). A name it
      made up is a hallucinated tool.
    - bad_args: calls of a tool it was given, with arguments its schema
      refuses: a field missing, of the wrong type, one that does not exist.
    Without `tools` neither can be known: both are None, not empty.
    """
    _records = getattr(trajectory, 'trajectory', trajectory) or []
    _calls = [_r for _r in _records if isinstance(_r, dict) and _r.get('kind') == TOOL]
    _out = {'calls': len(_calls), 'reference': reference,
            'steps': (len(_calls) / reference) if reference and _calls else None,
            'unknown': None, 'bad_args': None}
    if tools is None:
        return _out
    _unknown, _bad = [], []
    for _c in _calls:
        _name = str(_c.get('name') or '')
        if _name not in tools:
            _unknown.append(_name)
            continue
        _schema = tools[_name]
        if not isinstance(_schema, dict):
            continue
        _problem = _against(_c.get('args'), _schema)
        if _problem:
            _bad.append({'tool': _name, 'problem': _problem})
    _out.update({'unknown': _unknown, 'bad_args': _bad})
    return _out


def _against(args: Any, schema: Dict[str, Any]) -> str:
    """'' when `args` meet `schema`; otherwise what is wrong, briefly."""
    import jsonschema
    try:
        jsonschema.validate(instance=args if args is not None else {}, schema=schema)
    except jsonschema.ValidationError as exc:
        _where = '.'.join(str(_p) for _p in exc.absolute_path)
        return '{}{}'.format('{}：'.format(_where) if _where else '', str(exc.message)[:200])
    except jsonschema.SchemaError as exc:
        return '{}：{}'.format(SCHEMA_PROBLEM, str(exc.message)[:200])
    return ''


__all__ = ['MESSAGE', 'TOOL', 'SANDBOX', 'RESULT', 'KINDS', 'ROLES', 'message', 'tool', 'sandbox', 'ended',
           'validate', 'Validation', 'tool_errors', 'reference_calls', 'process', 'catalog', 'SCHEMA_PROBLEM']
