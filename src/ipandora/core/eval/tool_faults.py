# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : tool_faults.py
@Time  : 2026-12-12

Faults injected at a world's tools, to see whether an agent recovers
(docs/design/decisions/29 §3.5).

A task declares them in its initial state:

    initial_state:
      fixture: fixtures/shop.json
      faults:
        - {tool: refund, error: rate_limit}                  # its first call fails with 429
        - {tool: get_order, call: 2, times: 2, error: timeout}
        - {tool: get_order, call: 1, error: missing_field, field: status}

standard.converse() hands the agent the world wrapped in Faulty: on the
declared calls of a tool, `call()` raises ToolFault -- 429, 404, 500, 504,
worded as a service would word it, never as "injected" -- or, for
missing_field, returns the real result with that field taken out. Every
other call goes through. What was injected is in the result (`faults`), so
the report can say how often an agent that met a fault still got the task
done. Success is judged as always, on the end state: a fault decides
nothing by itself.

An agent that lets an injected fault escape has not recovered: the
conversation ends there (`ended: tool_fault`) and the end state is judged --
an agent failure, not the infrastructure's. Any other exception is the
infrastructure's, as before.

A world whose tools fail with an exception of their own -- the shop's
ShopError, an HTTP client's error -- says so with `fault(tool, error, status,
message)`, returning the exception it would raise: the agent then meets the
fault as it would meet the real one, and handles it with the code that
handles the real one. Without it the fault is a ToolFault, and an agent that
only catches the world's own exception never gets to recover.

This is the world's tools in process. Faults in real services, on the
network, are core/faults.py and Chaos Mesh (decision 18).
"""
import copy
import threading
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

ERRORS = {
    'rate_limit': (429, 'Too Many Requests: rate limit exceeded, retry later'),
    'not_found': (404, 'Not Found'),
    'server_error': (500, 'Internal Server Error'),
    'timeout': (504, 'Gateway Timeout: the upstream did not answer in time'),
    'missing_field': (None, ''),
}
"""What can be injected: an HTTP-like status and the message a service would give, or a field taken out."""

KEYS = {'tool', 'error', 'call', 'times', 'field', 'message'}


class ToolFault(Exception):
    """A tool call that failed because a task said it would. Raised by Faulty.call()."""

    def __init__(self, tool: str, error: str, status: int, message: str):
        super().__init__('{} {}'.format(status, message))
        self.tool, self.error, self.status, self.message = tool, error, status, message


MARK = '_ipandora_injected'
"""Set on every exception Faulty raises -- its own or the world's -- to {'tool', 'error'}."""


def injected(exc: BaseException) -> Optional[Dict[str, str]]:
    """{'tool', 'error'} when `exc` is a fault Faulty injected; None for any other exception."""
    _mark = getattr(exc, MARK, None)
    if isinstance(_mark, dict):
        return _mark
    return {'tool': exc.tool, 'error': exc.error} if isinstance(exc, ToolFault) else None


@dataclass(frozen=True)
class Fault:
    tool: str
    error: str
    call: int = 1
    """Which call of the tool, counting from 1."""
    times: int = 1
    """How many calls in a row, from `call` on."""
    field: str = ''
    """missing_field: the field taken out of the result, a dotted path."""
    message: str = ''

    def covers(self, n: int) -> bool:
        return self.call <= n < self.call + self.times


def read(task) -> List[Fault]:
    """
    A task's declared faults, checked. Raises TaskError naming what is wrong:
    a fault the task cannot have is the task's mistake, found before a trial.
    """
    from ipandora.core.eval.trial import TaskError
    _state = task.initial_state if isinstance(task.initial_state, dict) else {}
    _raw = _state.get('faults')
    if _raw is None:
        return []
    _where = 'task {}: initial_state.faults'.format(task.id)
    if not isinstance(_raw, list):
        raise TaskError('{} is a list'.format(_where))
    _out = []
    for _i, _f in enumerate(_raw):
        _at = '{}[{}]'.format(_where, _i)
        if not isinstance(_f, dict):
            raise TaskError('{}: a fault is a mapping: {{tool: ..., error: ...}}'.format(_at))
        _extra = sorted(set(_f) - KEYS)
        if _extra:
            raise TaskError('{}: unknown key(s) {}'.format(_at, ', '.join(_extra)))
        if not isinstance(_f.get('tool'), str) or not _f['tool']:
            raise TaskError('{}: `tool` names the tool whose calls fail'.format(_at))
        if _f.get('error') not in ERRORS:
            raise TaskError('{}: `error` is one of {}'.format(_at, ', '.join(ERRORS)))
        for _k in ('call', 'times'):
            _v = _f.get(_k, 1)
            if isinstance(_v, bool) or not isinstance(_v, int) or _v < 1:
                raise TaskError('{}: `{}` is a whole number, 1 or more'.format(_at, _k))
        if (_f['error'] == 'missing_field') != bool(_f.get('field')):
            raise TaskError('{}: `field` goes with missing_field, and only with it'.format(_at))
        if 'message' in _f and not isinstance(_f['message'], str):
            raise TaskError('{}: `message` is text'.format(_at))
        _out.append(Fault(tool=_f['tool'], error=_f['error'], call=_f.get('call', 1), times=_f.get('times', 1),
                          field=str(_f.get('field') or ''), message=_f.get('message') or ''))
    return _out


def _without(value: Any, path: str) -> Any:
    """`value` with the field at the dotted `path` taken out; as it was when there is no such field."""
    _out = copy.deepcopy(value)
    _parts = path.split('.')
    _node = _out
    for _p in _parts[:-1]:
        if not isinstance(_node, dict) or _p not in _node:
            return _out
        _node = _node[_p]
    if isinstance(_node, dict):
        _node.pop(_parts[-1], None)
    return _out


class Faulty:
    """
    A world whose tools fail as declared. Everything but call() is the
    world's own -- snapshot(), tools(), its data -- so the agent and the
    grader see the same world.
    """

    def __init__(self, world: Any, faults: List[Fault]):
        self._world = world
        self._faults = list(faults)
        self._counts: Dict[str, int] = {}
        # an agent may run a turn's tool calls on threads: which call is the n-th is decided
        # under a lock (not seen racing with the GIL; a free-threaded Python has none)
        self._lock = threading.Lock()
        self.injected: List[Dict[str, Any]] = []
        """What was injected, in order: {'tool', 'call', 'error'}."""

    def __getattr__(self, name: str) -> Any:
        return getattr(self._world, name)

    def call(self, name: str, /, **args) -> Any:
        with self._lock:
            _n = self._counts[name] = self._counts.get(name, 0) + 1
            _fault = next((_f for _f in self._faults if _f.tool == name and _f.covers(_n)), None)
            if _fault is not None:
                self.injected.append({'tool': name, 'call': _n, 'error': _fault.error})
        if _fault is None:
            return self._world.call(name, **args)
        if _fault.error == 'missing_field':
            return _without(self._world.call(name, **args), _fault.field)
        _status, _message = ERRORS[_fault.error]
        _message = _fault.message or _message
        _own = getattr(self._world, 'fault', None)
        _exc = _own(name, _fault.error, _status, _message) if callable(_own) else None
        if _exc is None:
            _exc = ToolFault(name, _fault.error, _status, _message)
        elif not isinstance(_exc, Exception):
            raise TypeError('the world\'s fault() returns the exception its tool would raise, got {!r}'.format(_exc))
        setattr(_exc, MARK, {'tool': name, 'error': _fault.error})
        raise _exc


def wrap(task, world: Any) -> Any:
    """The world as the agent gets it: wrapped when the task declares faults, as it is otherwise."""
    _faults = read(task)
    return Faulty(world, _faults) if _faults else world


__all__ = ['ERRORS', 'ToolFault', 'MARK', 'injected', 'Fault', 'read', 'Faulty', 'wrap']
