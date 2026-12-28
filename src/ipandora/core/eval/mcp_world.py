# -*- coding: utf-8 -*-
"""
@File  : mcp_world.py
@Time  : 2026-12-15

A real MCP server as an agent's world (docs/design/decisions/30 §B3): the
agent's tools are the server's, as it lists them; a call is a `tools/call`;
the end state is read by a function the spec gives -- the framework cannot
know where a server keeps its data.

    import json, sys
    from ipandora.core.eval import standard
    from ipandora.core.eval.mcp_world import McpWorld

    def world(task):
        data = tmp / 'orders.json'                       # the server keeps its orders here
        data.write_text(json.dumps(standard.initial_state(task)))
        return McpWorld([sys.executable, 'shop_server.py'], env={'SHOP_DATA': str(data)},
                        state=lambda session: json.loads(data.read_text()))

What the standard grader and the rest of the evaluation see is what any
world gives: tools() (the server's tool names and their input schemas, so
the process signals know what was made up and what did not fit), call(),
snapshot(), close(). Fault injection (`initial_state.faults`) wraps call()
as for any world; the reference's replay calls the same server.

A tool's answer to the agent is {'ok': ..., 'text': ...} -- with
'structured' when the server gave structured content, or text that is one
block of JSON (what a tool with no output schema returns for a dict) -- and
a tool that
reported an error (`isError`), or a call the server refused as a protocol
error (a tool it does not have, arguments that do not fit), is the tool's
answer, {'ok': False, 'error': ...}: the agent's mistake, never raised. So is a
call that is not answered in time by a server that answers when asked again:
the agent asked for something that does not end. A server that answers
nothing any more, or goes away in the middle of a call, is raised as mcptest
raises it: the world broke, not the agent.

Needs the `mcp` extra.
"""
import contextlib
import json
from typing import Any, Callable, Dict, Optional

from ipandora.core import mcptest

TEXT_LIMIT = 4000
"""Characters of a tool's text handed back: a whole document is not an observation."""


def _answer(result: Any) -> Dict[str, Any]:
    _text = '\n'.join(mcptest._texts(result) or [])
    _cut = len(_text) > TEXT_LIMIT
    _text = _text[:TEXT_LIMIT] + ('…（共 {} 字）'.format(len(_text)) if _cut else '')
    if mcptest._is_error(result):
        return {'ok': False, 'error': _text}
    _out: Dict[str, Any] = {'ok': True, 'text': _text}
    _structured = getattr(result, 'structured_content', getattr(result, 'structuredContent', None))
    if _structured is None:
        # a tool with no output schema hands a dict back as one block of JSON text
        _blocks = mcptest._texts(result) or []
        try:
            _structured = json.loads(_blocks[0]) if len(_blocks) == 1 else None
        except ValueError:
            _structured = None
        if not isinstance(_structured, (dict, list)):
            _structured = None
    if _structured is not None:
        _out['structured'] = _structured
    return _out


class McpWorld:

    def __init__(self, server, state: Optional[Callable[[Any], Any]] = None, *,
                 timeout: Optional[float] = mcptest.DEFAULT_TIMEOUT, env: Optional[Dict[str, str]] = None,
                 cwd=None, mask=(), **client_options):
        """
        `server` and the keyword arguments are mcptest.connect()'s: a command
        as a list (started here, stopped by close()), a URL, or a transport.
        `state(session)` returns the end state as plain data; without it the
        snapshot is empty and only the trajectory and what was said can be
        judged.
        """
        if state is not None and not callable(state):
            raise ValueError('state is a function of the session that returns the state, e.g. '
                             'lambda session: json.loads(path.read_text())')
        self._state = state
        self._stack = contextlib.ExitStack()
        try:
            self.session = self._stack.enter_context(
                mcptest.connect(server, timeout=timeout, env=env, cwd=cwd, mask=mask, **client_options))
            _tools, _more = mcptest._all_pages(self.session.list_tools, 'tools')
            if _more:
                raise mcptest.MCPError(-32603, 'the server lists tools without end ({})'.format(_more))
            self._tools = {str(_t.name): _schema(_t) for _t in _tools}
        except BaseException:
            self._stack.close()
            raise

    # -- what the agent can do --------------------------------------------------------------

    def tools(self) -> Dict[str, Any]:
        """The server's tools: name -> the JSON Schema of its arguments (None when it gives none)."""
        return dict(self._tools)

    def call(self, name: str, /, **args) -> Dict[str, Any]:
        """
        Call a tool. What the agent got wrong comes back as {'ok': False, 'error': ...}.

        `name` is positional only: a tool's own argument is often called `name`, and
        `call('label', name='gift')` was a TypeError -- the reference's replay too (CR62).
        """
        try:
            return _answer(self.session.call_tool(name, args))
        except mcptest.McpServerGoneError:
            raise                                      # the world broke, not the agent
        except mcptest.McpTimeoutError as exc:
            # which of the two: an agent about to fail could ask for what never ends, and be no failure (36 §A5)
            try:
                self.session.list_tools()
            except mcptest.MCPError:
                raise exc from None
            return {'ok': False, 'error': 'the tool did not answer in time ({})'.format(getattr(exc, 'message', '') or exc)}
        except mcptest.MCPError as exc:
            # the server refused the call -- a tool it does not have, arguments that do not fit:
            # its answer to the agent
            return {'ok': False, 'error': str(getattr(exc, 'message', '') or exc)}

    # -- what the grader reads --------------------------------------------------------------

    def snapshot(self) -> Any:
        return self._state(self.session) if self._state is not None else {}

    def close(self) -> None:
        self._stack.close()


def _schema(tool: Any) -> Optional[Dict[str, Any]]:
    _s = getattr(tool, 'input_schema', getattr(tool, 'inputSchema', None))
    if _s is None:
        return None
    return _s if isinstance(_s, dict) else mcptest._dump(_s)


__all__ = ['McpWorld', 'TEXT_LIMIT']
