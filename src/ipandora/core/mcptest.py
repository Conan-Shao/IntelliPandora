# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : mcptest.py
@Time  : 2026-12-03

An MCP server as the system under test (docs/design/decisions/23), through
the official SDK's client as it is: `mcptest.connect()` gives the SDK's
`mcp.Client` -- the same methods, the same arguments, the SDK's own result
objects -- to call from an ordinary, synchronous test.

    import sys
    from ipandora.core import mcptest
    from ipandora.core.assertion import assert_all

    def test_add():
        with mcptest.connect([sys.executable, 'server.py']) as server:
            tools = server.list_tools()
            result = server.call_tool('add', {'a': 1, 'b': 2})
        assert_all(
            mcptest.offers(tools, 'add'),
            mcptest.accepts(tools, 'add', {'a': 1, 'b': 2}),
            mcptest.tool_ok(result),
            mcptest.structured(result, 'result') == 3,
        )

What is added, and nothing else:

1. **Synchronous calls**: the SDK is async only; the session runs it on an
   event loop of its own and waits. Anything `mcp.Client` has is there.
2. **Evidence**: every request that goes to the server -- the handshake,
   `tools/list`, `tools/call` with its arguments and result -- in the case's
   evidence, next to its HTTP requests, recorded where the messages pass (a
   transport around the SDK's), so nothing depends on which method sent it.
   For a server the test started, what it wrote to stderr is kept too.
3. **Attribution**: a server that did not start, or did not answer in time,
   was not tested (McpTimeoutError); a server the test started that went
   away in the middle of a call crashed (McpServerGoneError), and that is
   the server's defect. Both are still the SDK's MCPError with its code. A
   tool that reports an error (`isError`) answered: `tool_ok()` judges it.
4. **Contract judgements**: `offers()` -- the server lists these tools,
   prompts, resources -- and `accepts()` -- a call written down once is
   still valid against the tool's input schema.

Needs the MCP SDK: `pip install intellipandora[mcp]`.
"""
import contextlib
import contextvars
import functools
import inspect
import json
import os
import tempfile
import itertools
import threading
import time
from typing import Any, Dict, Iterator, List, Optional

try:
    import mcp_types
    from anyio.from_thread import start_blocking_portal
    from mcp import Client, MCPError, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.client.streamable_http import streamable_http_client
except ImportError as _exc:                         # an extra, not the core
    raise ImportError('ipandora.core.mcptest needs the MCP SDK (2.x): pip install intellipandora[mcp]',
                      name='mcp') from _exc

from ipandora.core import cli
from ipandora.core.assertion import made
from ipandora.core.assertion.check import Check, Source
from ipandora.core.assertion.field import Field, that
from ipandora.core.assertion.jsonpath import MISSING, resolve
from ipandora.core.report.redact import redact_text
from ipandora.utils.quoted import said

PROTOCOL = 'mcp'
DEFAULT_TIMEOUT = 30.0
"""Seconds to wait for the answer to one request when the test gives no `timeout=`."""

STDERR_KEPT = 20000
"""Characters of a started server's stderr kept in the evidence: the end of it, where it says why it stopped."""

GONE_BEFORE_MARKER = 'MCP 服务已经不在了'
"""In the message of a call made after the connection closed in an earlier one; triage reads it."""

SUBJECTS = ('name', 'uri')
"""The parameter that says what a request is about: the tool or prompt called, the resource read."""


class McpTimeoutError(MCPError):
    """No answer within the time limit. Still the SDK's MCPError, with its code (REQUEST_TIMEOUT)."""


class McpServerGoneError(MCPError):
    """
    The connection closed while a request was waiting. For a server the test
    started, the process went away: `stderr` is the end of what it wrote.
    Still the SDK's MCPError, with its code (CONNECTION_CLOSED).
    """
    stderr = ''


class McpNotStartedError(RuntimeError):
    """The server came up and the handshake did not complete: it exited, or did not answer."""


class McpUnreachableError(McpNotStartedError):
    """A server running elsewhere could not be connected to: refused, no route, a TLS failure."""


_CALL: 'contextvars.ContextVar[int]' = contextvars.ContextVar('ipandora_mcp_call', default=0)
"""Which call of a Session a request is sent for: a call that fails ends its own requests, not another's."""
_CALLS = itertools.count(1)


def _error(kind, original: MCPError, message: str):
    _err = kind(original.code, message, original.data)
    _err.original = original
    return _err


# --------------------------------------------------------------------------
# evidence: a transport around the SDK's, recording the messages that pass
# --------------------------------------------------------------------------

def _plain(message: Any) -> Dict[str, Any]:
    """A JSON-RPC message as a dict, as it is on the wire."""
    _inner = getattr(message, 'message', message)       # a SessionMessage carries it
    _inner = getattr(_inner, 'root', _inner)
    if hasattr(_inner, 'model_dump'):
        return _inner.model_dump(by_alias=True, exclude_none=True, mode='json')
    return _inner if isinstance(_inner, dict) else {}


def _without_meta(value: Any) -> Any:
    """`_meta` says which client and protocol version, on every request and result: not what the test is about."""
    if isinstance(value, dict):
        return {_k: _v for _k, _v in value.items() if _k != '_meta'}
    return value


def _masked(value: Any, mask) -> Any:
    """
    `value` with the values of `mask` replaced in every string of it, keys
    included. In the structure, not in its JSON text: there a quote or a
    line end in a value is written escaped, and was not found (CR36).
    """
    if not mask:
        return value
    if isinstance(value, str):
        return cli._masked_text(value, mask)
    if isinstance(value, dict):
        return {_masked(_k, mask) if isinstance(_k, str) else _k: _masked(_v, mask) for _k, _v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_masked(_v, mask) for _v in value]
    return value


def _json(value: Any) -> Optional[str]:
    if value is None or value == {}:
        return None
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return repr(value)


class _Tee:
    """A stream of the SDK's, handing each item to `seen` as it passes. Everything else is the stream's own."""

    def __init__(self, inner, seen):
        self._inner, self._seen = inner, seen

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def _pass(self, item):
        try:
            self._seen(item)
        except Exception:  # noqa: BLE001 -- recording never breaks the call it records
            from ipandora.utils.log import logger
            logger.debug('mcptest: a message was not recorded', exc_info=True)
        return item

    async def send(self, item):
        self._pass(item)
        await self._inner.send(item)

    async def receive(self):
        return self._pass(await self._inner.receive())

    def __aiter__(self):
        return self

    async def __anext__(self):
        return self._pass(await self._inner.__anext__())

    async def __aenter__(self):
        await self._inner.__aenter__()
        return self

    async def __aexit__(self, *exc):
        return await self._inner.__aexit__(*exc)

    async def aclose(self):
        await self._inner.aclose()


class Recording:
    """
    A transport that records what passes through another: each request an
    entry in the case's evidence when it is sent, completed when its answer
    arrives. For a session of the SDK's the test opens itself:

        async with mcp.Client(mcptest.Recording(transport, 'orders')) as client:
            ...

    `target` is what the report calls the server. Requests are recorded in
    the case of the thread that made this object, unless `evidence` is set.
    """

    def __init__(self, inner, target: str = '', mask=()):
        from ipandora.core.evidence import recorder
        self.inner, self.target = inner, target
        self.mask = cli._secrets(mask)
        self.evidence = recorder.current()
        self.log = None
        """For a server the test started: a function giving what it wrote to stderr from an offset on, and the new offset."""
        self._open: Dict[Any, Any] = {}
        self._lock = threading.Lock()

    def _wrote(self, since: int) -> str:
        """What the server wrote to stderr while a request was open: on that request, in the case that made it."""
        if self.log is None:
            return ''
        try:
            return self.log(since)[0][-STDERR_KEPT:]
        except Exception:  # noqa: BLE001 -- the log is extra evidence, never a reason to fail
            return ''

    async def __aenter__(self):
        _read, _write = await self.inner.__aenter__()
        return _Tee(_read, self._received), _Tee(_write, self._sent)

    async def __aexit__(self, *exc):
        return await self.inner.__aexit__(*exc)

    def _shown(self, value: Any) -> Optional[str]:
        return _json(_masked(_without_meta(value), self.mask))

    def _sent(self, item) -> None:
        _message = _plain(item)
        if 'method' not in _message or 'id' not in _message:
            return                                  # a notification, or the answer to a request of the server's
        from ipandora.core.evidence import Exchange, recorder
        _params = _message.get('params') or {}
        _subject = next((str(_params[_k]) for _k in SUBJECTS if _params.get(_k)), '')
        _entry = recorder.add_exchange(Exchange(
            method='MCP', url=cli._masked_text(' '.join(filter(None, (_message['method'], _subject))), self.mask),
            protocol=PROTOCOL, request_headers={'server': self.target} if self.target else {},
            request_body=self._shown(_params)), evidence=self.evidence)
        _offset = self.log(None)[1] if self.log is not None else 0
        with self._lock:
            self._open[_message['id']] = (_entry, time.perf_counter(), _CALL.get(), _offset)

    def _received(self, item) -> None:
        if isinstance(item, Exception):
            return
        _message = _plain(item)
        if 'id' not in _message or 'method' in _message:
            return
        with self._lock:
            _entry, _started, _, _offset = self._open.pop(_message['id'], (None, 0.0, 0, 0))
        if _entry is None:
            return
        from ipandora.core.evidence import recorder
        _ms = round((time.perf_counter() - _started) * 1000.0, 1)
        if 'error' in _message:
            _err = _message['error'] or {}
            recorder.update_exchange(_entry, reason='error {}'.format(_err.get('code')), ms=_ms,
                                     error=cli._masked_text(str(_err.get('message') or ''), self.mask),
                                     response_body=self._shown(_err.get('data')), stderr=self._wrote(_offset))
            return
        _result = _message.get('result') or {}
        recorder.update_exchange(_entry, reason='isError' if _result.get('isError') else 'OK', ms=_ms,
                                 response_body=self._shown(_result), stderr=self._wrote(_offset))

    def unanswered(self, reason: str, error: str, call: Optional[int] = None) -> int:
        """
        Requests still waiting when a call ended without their answer: timed
        out, or the server went away. Those of `call` alone when given -- a
        call that timed out says nothing of another still waiting (CR36);
        all of them when the connection itself is gone.
        """
        from ipandora.core.evidence import recorder
        with self._lock:
            _waiting = {_id: _w for _id, _w in self._open.items() if call is None or _w[2] == call}
            for _id in _waiting:
                del self._open[_id]
        for _entry, _started, _, _offset in _waiting.values():
            recorder.update_exchange(_entry, reason=reason, error=error, stderr=self._wrote(_offset),
                                     ms=round((time.perf_counter() - _started) * 1000.0, 1))
        return len(_waiting)

    def unsent(self, what: str, error: str) -> None:
        """
        A call that never became a request: the connection had closed before
        it. Recorded all the same -- what the case tried is evidence, and
        without this a case run after the server went away showed nothing (CR38).
        """
        from ipandora.core.evidence import Exchange, recorder
        recorder.add_exchange(Exchange(
            method='MCP', url=cli._masked_text(what, self.mask), protocol=PROTOCOL, reason='not sent',
            request_headers={'server': self.target} if self.target else {}, error=error), evidence=self.evidence)


# --------------------------------------------------------------------------
# the session a test holds
# --------------------------------------------------------------------------

class Session:
    """
    `mcp.Client`, called synchronously: `server.call_tool('add', {'a': 1})`,
    `server.list_tools()`, `server.read_resource(uri)`, `server.server_info`
    -- every method and attribute of the SDK's client, its arguments and its
    results unchanged. `server.client` is the client itself.
    """

    def __init__(self, portal, client, recording: Recording, started: bool, errlog=None):
        self._portal, self.client, self._recording = portal, client, recording
        self._started, self._errlog = started, errlog
        self._gone_in: Optional[str] = None
        """Once the connection has closed: the case it closed in ('' outside one). It stays closed."""

    def __getattr__(self, name):
        _attr = getattr(self.client, name)
        if inspect.iscoroutinefunction(_attr):
            return functools.partial(self._call, _attr)
        return _attr

    def stderr(self) -> str:
        """What a server the test started has written to stderr so far ('' for any other server)."""
        return self._written(0)[0]

    def _written(self, since: Optional[int]):
        """(what the server wrote to stderr from byte `since` on, where its log ends now). `since` None: the end only."""
        if self._errlog is None:
            return '', 0
        try:
            with open(self._errlog.name, 'rb') as _f:
                _end = _f.seek(0, os.SEEK_END)
                if since is None:
                    return '', _end
                _f.seek(min(since, _end))
                return cli._masked_text(_f.read().decode('utf-8', errors='replace'), self._recording.mask), _end
        except (OSError, ValueError):
            return '', 0

    def _call(self, fn, *args, **kwargs):
        from ipandora.core.evidence import recorder
        self._recording.evidence = recorder.current()      # the case calling now: a session may outlive one
        _token = next(_CALLS)

        async def _run():
            _CALL.set(_token)                               # this call's requests: its own task, its own context
            return await fn(*args, **kwargs)
        try:
            return self._portal.call(_run)
        except MCPError as exc:
            _translated = self.translated(exc, _token)
            if _translated is exc:
                raise
            if getattr(_translated, 'unsent', False):
                _subject = next((str(_a) for _a in list(args) + list(kwargs.values()) if isinstance(_a, str)), '')
                self._recording.unsent(' '.join(filter(None, (getattr(fn, '__name__', 'call'), _subject))),
                                       str(_translated))
            raise _translated from exc

    def translated(self, error: MCPError, call: Optional[int] = None) -> MCPError:
        """The SDK's error, as the kind of failure it is; itself when it is the server's own answer."""
        from ipandora.core import faults
        _during = faults.during()
        if error.code == mcp_types.REQUEST_TIMEOUT:
            _message = 'MCP 服务在时限内没有应答：{}{}'.format(error.message, _during)
            self._recording.unanswered('timeout', _message, call)
            return _error(McpTimeoutError, error, _message)
        if error.code == mcp_types.CONNECTION_CLOSED:
            _tail = cli._stderr_hint(self.stderr())
            if self._gone_in is None:
                from ipandora.core.evidence import recorder
                self._gone_in = getattr(recorder.current(), 'nodeid', '') or ''
                _message = '{}：{}{}{}'.format(
                    'MCP 服务进程在调用期间退出' if self._started else 'MCP 服务的连接在调用期间关闭',
                    error.message, _tail, _during)
            else:
                # It went away in an earlier call, and a session does not come back. Said as what it
                # is: with a session shared by many cases, every case after the one that crashed the
                # server read "the server exited during the call" -- one defect counted many times (CR38)
                _message = '{}：它在{}更早的一次调用中就已经{}{}'.format(
                    GONE_BEFORE_MARKER, '用例 {} 里'.format(self._gone_in) if self._gone_in else '',
                    '退出' if self._started else '断开', _tail)
            _ended = self._recording.unanswered('closed', _message)
            _gone = _error(McpServerGoneError, error, _message)
            _gone.stderr = self.stderr()
            _gone.unsent = not _ended                # no request of this call was waiting: it never left
            return _gone
        return error


def _holds(error: BaseException, wanted: BaseException) -> bool:
    """`wanted` is `error`, or inside it: an exception group, however nested."""
    if error is wanted:
        return True
    return any(_holds(_e, wanted) for _e in getattr(error, 'exceptions', None) or ())


def _unwrapped(error: BaseException) -> BaseException:
    """The one error inside an exception group of one: a task group reports a single failure that way."""
    while isinstance(error, BaseException) and getattr(error, 'exceptions', None) and len(error.exceptions) == 1:
        error = error.exceptions[0]
    return error


@contextlib.contextmanager
def connect(server, *, timeout: Optional[float] = DEFAULT_TIMEOUT, env: Optional[Dict[str, str]] = None,
            cwd=None, mask=(), **client_options) -> Iterator[Session]:
    """
    A session with an MCP server, closed -- and a server started here stopped
    -- on the way out.

    `server` is one of:

    - a command as a list (`[sys.executable, 'server.py']`): started as a
      child process and spoken to over its stdin and stdout. `env` and `cwd`
      are the process's; as in the SDK, `env` is added to a small default
      environment (PATH, HOME and the like), not to the whole of this one.
    - the SDK's `StdioServerParameters`, for the same with its own options;
    - a URL: a server already running, over Streamable HTTP;
    - any transport of the SDK's.

    `timeout`: seconds to wait for each answer (DEFAULT_TIMEOUT; None waits
    for ever). `mask`: values replaced wherever they appear in the evidence.
    Everything else goes to `mcp.Client` as it is.
    """
    from ipandora.core import faults
    from ipandora.core.evidence import Exchange, recorder
    _mask = cli._secrets(mask)
    _errlog, _started = None, False
    if isinstance(server, (list, tuple)):
        _command = [os.fspath(_a) if isinstance(_a, os.PathLike) else str(_a) for _a in server]
        if not _command:
            raise ValueError('mcptest.connect(): an empty command')
        _target = cli.shown_command(_command, _mask)
        server = StdioServerParameters(command=_command[0], args=_command[1:], env=env,
                                       cwd=os.fspath(cwd) if cwd is not None else None)
    elif isinstance(server, StdioServerParameters):
        _target = cli.shown_command([server.command] + list(server.args), _mask)
    elif isinstance(server, str):
        _target = cli._masked_text(redact_text(server), _mask)
    else:
        _target = type(server).__name__
    if isinstance(server, StdioServerParameters):
        _started = True
        # the server's stderr, in a file: the SDK hands it to the process, which needs a real descriptor
        _errlog = tempfile.NamedTemporaryFile('w+', prefix='ipandora-mcp-', suffix='.stderr', encoding='utf-8',
                                              errors='replace')
        _transport = stdio_client(server, errlog=_errlog)
    elif isinstance(server, str):
        _transport = streamable_http_client(server)
    else:
        _transport = server

    _recording = Recording(_transport, _target, _mask)
    _raised_inside: List[BaseException] = []
    _reachable_by = 'process' if _started else ('url' if isinstance(server, str) else 'transport')
    _where = {'server': _target}
    if _started and env:
        _where['env'] = ', '.join(sorted(str(_k) for _k in env))
    if timeout is not None:
        _where['timeout'] = '{:g}s'.format(timeout)
    _entry = recorder.add_exchange(Exchange(method='MCP', url='connect ' + _target, protocol=PROTOCOL,
                                            request_headers=_where))
    _began = time.perf_counter()

    def _ended(reason: str, error: str = '', session: Optional[Session] = None) -> None:
        _log = session.stderr() if session is not None else ''
        recorder.update_exchange(_entry, reason=reason, error=error,
                                 ms=round((time.perf_counter() - _began) * 1000.0, 1),
                                 stderr=_log[-STDERR_KEPT:])

    def _closing(session: Session) -> None:
        # what the server wrote while the test ran; the time stays the handshake's
        recorder.update_exchange(_entry, stderr=session.stderr()[-STDERR_KEPT:])

    try:
        with contextlib.ExitStack() as _stack:
            _portal = _stack.enter_context(start_blocking_portal())
            _client = Client(_recording, read_timeout_seconds=timeout, **client_options)
            _session = Session(_portal, _client, _recording, _started, _errlog)
            if _started:
                _recording.log = _session._written
            try:
                _stack.enter_context(_portal.wrap_async_context_manager(_client))
            except BaseException as exc:
                _cause = _unwrapped(exc)
                _program = _target.split(' ')[0] if _started else _target
                if _started and isinstance(_cause, FileNotFoundError):
                    _raised: BaseException = cli.CommandNotFoundError(
                        'MCP 服务没有启动：找不到可执行文件 {!r}（不在 PATH 里，或路径不对）{}'.format(
                            _program, faults.during()), _cause)
                elif _started and isinstance(_cause, PermissionError):
                    _raised = cli.CommandNotExecutableError(
                        'MCP 服务没有启动：{!r} 不能执行（没有执行权限，或不是可执行文件）{}'.format(
                            _program, faults.during()), _cause)
                elif isinstance(_cause, MCPError) and _cause.code in (mcp_types.REQUEST_TIMEOUT,
                                                                       mcp_types.CONNECTION_CLOSED):
                    _why = '在时限内没有应答' if _cause.code == mcp_types.REQUEST_TIMEOUT else (
                        '进程已退出' if _started else '连接已关闭')
                    _recording.unanswered('timeout' if _cause.code == mcp_types.REQUEST_TIMEOUT else 'closed', _why)
                    _raised = McpNotStartedError('MCP 服务没有起来：握手期间{}（{}）{}{}'.format(
                        _why, _cause.message, cli._stderr_hint(_session.stderr()), faults.during()))
                elif _reachable_by == 'url' and isinstance(_cause, Exception):
                    # no server answered at that address: refused, no route, TLS. Whatever the HTTP
                    # client calls it, the server under test was not reached (CR36)
                    _raised = McpUnreachableError('连不上 MCP 服务 {}：{}: {}{}'.format(
                        _target, type(_cause).__name__, cli._masked_text(redact_text(str(_cause)), _mask),
                        faults.during()))
                    _recording.unanswered('not sent', str(_raised))
                else:
                    _raised = _cause
                    _recording.unanswered('not sent', '{}: {}'.format(type(_cause).__name__, _cause))
                _ended('not started', '{}: {}'.format(type(_cause).__name__, _cause) if _raised is _cause
                       else str(_raised), _session)
                if _raised is exc:
                    raise
                raise _raised from exc
            _ended('OK', session=_session)
            try:
                yield _session
            except BaseException as exc:
                _raised_inside.append(exc)
                raise
            finally:
                _closing(_session)
    except BaseException as exc:
        # What the test raised inside the `with` -- a failed judgement, pytest.skip(), require() -- came
        # out of the SDK's task group wrapped in an exception group: the report read "+-----" for the
        # failed judgements, and a skip was an error (found with decision 27). Raised again as itself.
        if _raised_inside and exc is not _raised_inside[0] and _holds(exc, _raised_inside[0]):
            _own = _raised_inside[0]
            raise _own.with_traceback(_own.__traceback__) from _own.__cause__
        raise
    finally:
        if _errlog is not None:
            _errlog.close()


# --------------------------------------------------------------------------
# judgements
# --------------------------------------------------------------------------

def _texts(result: Any) -> Optional[List[str]]:
    _content = getattr(result, 'content', None)
    if _content is None:
        return None
    return [str(_b.text) for _b in _content if getattr(_b, 'type', '') == 'text' and getattr(_b, 'text', None) is not None]


def _is_error(result: Any):
    return getattr(result, 'is_error', getattr(result, 'isError', None))


def tool_ok(result: Any, name: str = None) -> Check:
    """
    The tool did not report an error.

    Include this in every test of a tool, unless the test expects the error.
    A tool that fails still answers: the call returns, with `isError` set and
    the reason as text, and nothing else looks at that.
    """
    _flag = _is_error(result)
    if _flag is None:
        _expr = 'not the result of a tool call ({})'.format(type(result).__name__)
    else:
        _expr = 'isError = {}'.format(bool(_flag))
        if _flag:
            # masked before it is cut, and quoted: what it says of a "ConnectionError" is the tool's account (CR101)
            _expr += ': ' + said(redact_text(' | '.join(_texts(result) or [])), cli.STDERR_SHOWN)
    return Check(name=name or '工具调用成功（没有报错）', ok=_flag is False, expr=_expr,
                 src=Source.API, claim='tool result is not an error')


def tool_error(result: Any, name: str = None) -> Check:
    """The tool reported an error, as the test expects: `isError` is set. Judge the reason with `text()`."""
    _flag = _is_error(result)
    _expr = 'isError = {}'.format(bool(_flag)) if _flag is not None else \
        'not the result of a tool call ({})'.format(type(result).__name__)
    return Check(name=name or '工具报告了错误', ok=_flag is True, expr=_expr,
                 src=Source.API, claim='tool result is an error')


def text(result: Any, name: str = None) -> Field:
    """The text of a tool's result -- its text blocks, joined by line ends -- to judge: `mcptest.text(r).contains('PAID')`."""
    _blocks = _texts(result)
    if _blocks is None:
        return Field('text', MISSING, 'not the result of a tool call ({})'.format(type(result).__name__),
                     name=name, src=Source.API)
    return that('\n'.join(_blocks), 'text', name=name, src=Source.API)


def structured(result: Any, path: str = '', name: str = None) -> Field:
    """
    A value of a tool's structured result, by path: `mcptest.structured(r, 'order.status') == 'PAID'`.

    The result's `structuredContent` when it has one; otherwise its text,
    when that is a single block of JSON -- what a tool without an output
    schema returns for a dict. Neither: a failed judgement saying so.
    """
    _label = path or 'structured content'
    _data = getattr(result, 'structured_content', getattr(result, 'structuredContent', MISSING))
    if _data is MISSING:
        return Field(_label, MISSING, 'not the result of a tool call ({})'.format(type(result).__name__),
                     name=name, src=Source.API)
    if _data is None:
        _blocks = _texts(result) or []
        try:
            _data = json.loads(_blocks[0]) if len(_blocks) == 1 else MISSING
        except ValueError:
            _data = MISSING
        if _data is MISSING:
            return Field(_label, MISSING, 'the result has no structured content, and its text is not one block of JSON',
                         name=name, src=Source.API)
    _value, _reason = resolve(_data, path) if path else (_data, '')
    return Field(_label, _value, _reason, name=name, src=Source.API)


KINDS = (('tools', 'tool', 'name'), ('prompts', 'prompt', 'name'), ('resources', 'resource', 'uri'),
         ('resource_templates', 'resource template', 'uri_template'))


def _listed(listing: Any):
    """(kind, {identifier: item}) of a list result of the SDK's, or of a plain list of tools."""
    for _attr, _kind, _key in KINDS:
        _items = getattr(listing, _attr, None)
        if _items is not None:
            return _kind, {str(getattr(_i, _key, '')): _i for _i in _items}
    if isinstance(listing, (list, tuple)):
        return 'tool', {str(getattr(_i, 'name', '')): _i for _i in listing}
    return '', None


PAGES = 100
"""Pages of one listing read at most: a server whose cursor never ends does not hang the case."""


def _all_pages(method, attr: str):
    _items, _cursor = [], None
    for _ in range(PAGES):
        _result = method(cursor=_cursor) if _cursor else method()
        _items += list(getattr(_result, attr, None) or [])
        _cursor = getattr(_result, 'next_cursor', None)
        if not _cursor:
            return _items, ''
    return _items, 'more than {} pages of {}'.format(PAGES, attr)


def _dump(item) -> Dict[str, Any]:
    """An item of a listing as plain data: the SDK's model, a dict, or any object with attributes."""
    if hasattr(item, 'model_dump'):
        return item.model_dump(exclude_none=True, by_alias=True)
    return dict(item) if isinstance(item, dict) else dict(vars(item))


def surface(server, name: str = None):
    """
    Everything the server offers, as a contract.Surface for `contract.no_breaking_change()`
    (docs/design/decisions/27): its tools with their input and output schemas, its prompts and
    their arguments, its resources and resource templates -- each list the server declares in
    its capabilities, every page of it. `name` keys the baseline; by default the name the server
    gives itself when it starts (`serverInfo.name`).
    """
    from ipandora.core import contract
    _client = getattr(server, 'client', server)
    _info = getattr(_client, 'server_info', None)
    _caps = getattr(_client, 'server_capabilities', None)
    _surface = contract.Surface(kind='mcp', name=name or getattr(_info, 'name', '') or 'server')
    _lists = (('tools', 'tools', 'list_tools'), ('prompts', 'prompts', 'list_prompts'),
              ('resources', 'resources', 'list_resources'),
              ('resources', 'resource_templates', 'list_resource_templates'))
    for _capability, _attr, _method in _lists:
        if _caps is not None and getattr(_caps, _capability, None) is None:
            continue                                  # not offered: not part of the surface, not a gap
        _items, _note = _all_pages(getattr(server, _method), _attr)
        if _note:
            _surface.notes.append(_note)
        for _item in _items:
            _d = _dump(_item)
            if _attr == 'tools':
                _entry = {'description': _d.get('description', ''), 'input': _d.get('inputSchema') or {}}
                if _d.get('outputSchema'):
                    _entry['output'] = _d['outputSchema']
                _surface.items['tool ' + _d.get('name', '')] = _entry
            elif _attr == 'prompts':
                _surface.items['prompt ' + _d.get('name', '')] = {
                    'description': _d.get('description', ''),
                    'arguments': {_a.get('name', ''): {'required': bool(_a.get('required')),
                                                       'description': _a.get('description', '')}
                                  for _a in _d.get('arguments') or []}}
            elif _attr == 'resources':
                _surface.items['resource ' + str(_d.get('uri', ''))] = {
                    'description': _d.get('description', ''), 'mime': _d.get('mimeType', '')}
            else:
                _surface.items['template ' + str(_d.get('uriTemplate', ''))] = {
                    'description': _d.get('description', ''), 'mime': _d.get('mimeType', '')}
    return _surface


def offers(listing: Any, *names: str) -> List[Check]:
    """
    The server lists each of `names`: `mcptest.offers(server.list_tools(), 'add', 'order')`.
    `listing` is what `list_tools()`, `list_prompts()`, `list_resources()` or
    `list_resource_templates()` returned; resources are named by URI.

    A contract judgement, one for each name: what agents call the server
    with is written down, and a tool taken away fails as a contract change.
    """
    if not names:
        raise ValueError('mcptest.offers() needs the names to look for: with none, nothing is judged')
    _kind, _items = _listed(listing)
    _checks = []
    for _name in (str(_n) for _n in names):
        if _items is None:
            _ok, _expr = False, 'not a list of tools, prompts or resources ({})'.format(type(listing).__name__)
        else:
            _ok = bool(_name) and _name in _items
            _expr = '{} {} among: {}'.format(_name or "''", 'is' if _ok else 'is not', ', '.join(sorted(_items)) or '(none)')
        _checks.append(Check(name='服务提供 {} {}'.format(_kind or 'tool', _name), ok=_ok, expr=_expr,
                             src=Source.SCHEMA, claim='offers {} {}'.format(_kind or 'tool', _name)))
    return made.together(_checks)


_OPEN = ('additionalProperties', 'patternProperties', 'unevaluatedProperties', '$ref', '$dynamicRef', 'allOf', 'anyOf',
         'oneOf', 'if', 'dependentSchemas', 'propertyNames')


def _undescribed(schema: Dict[str, Any], arguments: Dict[str, Any]) -> List[str]:
    """
    The arguments an input schema says nothing of, one it does not name being accepted by default:
    the schema of a tool whose optional `order_id` became `id` accepts `order_id` still, and the
    tool ignores it. None when another part of the schema may speak of them.
    """
    if any(_k in schema for _k in _OPEN) or not isinstance(arguments, dict):
        return []
    _named = set(schema.get('properties') or ()) | set(schema.get('required') or ())
    return sorted(str(_a) for _a in arguments if _a not in _named)


def accepts(listing: Any, tool: str, arguments: Dict[str, Any], name: str = None) -> Check:
    """
    These arguments are valid for the tool, by the input schema it publishes:
    `mcptest.accepts(tools, 'order', {'order_id': 'A1'})`.

    A contract judgement: a call callers make today, written down. A
    parameter renamed, made required, or narrowed in type fails here as a
    contract change -- without calling the tool, so it can be asked of a
    tool with side effects.
    """
    _canonical = json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)
    _label = name or '工具 {} 接受这组参数'.format(tool)
    _claim = 'tool {} accepts {}'.format(tool, _canonical)
    _, _items = _listed(listing)
    _tool = (_items or {}).get(tool)
    if _tool is None:
        return Check(name=_label, ok=False, src=Source.SCHEMA, claim=_claim,
                     expr='no tool {} among: {}'.format(tool, ', '.join(sorted(_items or {})) or '(none)'))
    _schema = getattr(_tool, 'input_schema', getattr(_tool, 'inputSchema', None))
    if not isinstance(_schema, dict):
        return Check(name=_label, ok=False, src=Source.SCHEMA, claim=_claim,
                     expr='tool {} publishes no input schema'.format(tool))
    try:
        import jsonschema
    except ImportError:
        return Check(name=_label, ok=False, src=Source.SCHEMA, claim=_claim,
                     expr='jsonschema is not installed (pip install jsonschema)')
    try:
        _validator = jsonschema.validators.validator_for(_schema)
        _validator.check_schema(_schema)
        _errors = sorted(_validator(_schema).iter_errors(arguments), key=lambda _e: [str(_p) for _p in _e.absolute_path])
    except Exception as exc:  # noqa: BLE001 -- a schema jsonschema cannot use, in whatever way: a failed judgement
        return Check(name=_label, ok=False, src=Source.SCHEMA, claim=_claim,
                     expr='the input schema of {} is not a valid schema: {}'.format(
                         tool, getattr(exc, 'message', None) or str(exc).splitlines()[0]))
    _expr = 'valid' if not _errors else '; '.join(
        '{}{}'.format('.'.join(str(_p) for _p in _e.absolute_path) + ': ' if _e.absolute_path else '', _e.message)
        for _e in _errors[:5])
    _silent = _undescribed(_schema, arguments)
    if _silent and not _errors:
        _expr = 'the input schema of {} does not describe {}: it is accepted, and likely ignored'.format(
            tool, ', '.join(_silent))
    return Check(name=_label, ok=not _errors and not _silent, expr=_expr, src=Source.SCHEMA, claim=_claim)


__all__ = ['connect', 'Session', 'Recording', 'tool_ok', 'tool_error', 'text', 'structured', 'offers', 'accepts',
           'McpTimeoutError', 'McpServerGoneError', 'McpNotStartedError', 'McpUnreachableError', 'DEFAULT_TIMEOUT']
