# -*- coding: utf-8 -*-
"""
How long taking a failure's evidence may wait on what it asks.

Evidence is taken when a case has already failed, from things that may be
the reason it failed: a device that stopped answering, a page a dialog
blocks, a server that hangs. Asked without a limit, one of them kept the run
waiting in the failure hook for ever -- no evidence, no verdict, only a CI
job that timed out (decision 34 §A2). Every call evidence makes is bounded.
"""
import contextlib
import time
from typing import Any, Iterator, Optional

EVIDENCE_TIMEOUT = 30.0
"""Seconds one request of a Selenium-protocol driver (Appium, chromedriver) may take while evidence is taken."""

EVIDENCE_BUDGET = 60.0
"""Seconds all of them together may take: a server that stopped answering is not asked six more times."""


class Bound:
    """What `bounded()` saw: `exhausted` once the budget ran out or a request gave up waiting."""

    def __init__(self):
        self.exhausted = False
        self.reason = ''


class EvidenceTimeout(TimeoutError):
    """The evidence's time budget is used up: the request was not sent."""


@contextlib.contextmanager
def bounded(driver: Any, seconds: Optional[float] = None, budget: Optional[float] = None) -> Iterator[Bound]:
    """
    Within this block, each HTTP request `driver` makes gives up after `seconds`, and all of them
    together after `budget`: once it is used up, a request is not sent at all (EvidenceTimeout).

    Selenium's client waits as long as the socket's default, which is no limit, unless the driver was
    made with a ClientConfig that says otherwise; the framework's iOS session and Android WebView driver
    were not, and a case's own commands -- a long xctrace recording -- may take long. So the limit is set
    for the evidence only and put back afterwards. A driver without Selenium's client config (another
    client, a stand-in) is left as it is.
    """
    seconds = EVIDENCE_TIMEOUT if seconds is None else seconds
    budget = EVIDENCE_BUDGET if budget is None else budget
    _bound = Bound()
    _executor = getattr(driver, 'command_executor', None)
    _config = getattr(_executor, '_client_config', None)
    if _config is None or not hasattr(_config, 'timeout') or not callable(getattr(_executor, 'execute', None)):
        yield _bound
        return
    _before = _config.timeout
    _deadline = time.monotonic() + budget
    _execute = _executor.execute
    _own_execute = _has_own(_executor, 'execute')

    def _limited(command, params):
        _left = _deadline - time.monotonic()
        if _bound.exhausted or _left <= 0:
            _bound.exhausted = True
            _bound.reason = _bound.reason or 'the evidence took its {:g} s'.format(budget)
            raise EvidenceTimeout('not asked: {}'.format(_bound.reason))
        _config.timeout = min(seconds, _left) if _before is None else min(_before, seconds, _left)
        try:
            return _execute(command, params)
        except Exception as exc:
            if _timed_out(exc):
                # a server that did not answer one request will not answer the next: stop asking
                _bound.exhausted = True
                _bound.reason = 'no answer in {:g} s to {}'.format(_config.timeout, command)
            raise

    # urllib3 sends a GET that timed out three more times: one request that does not answer would take four
    # times the limit. No retries while evidence is taken -- on the kept-alive connection, and on the one
    # made for each request when the client does not keep it alive.
    _conn = getattr(_executor, '_conn', None)
    _request = getattr(_conn, 'request', None)
    _own_request = _has_own(_conn, 'request')
    if callable(_request):
        _conn.request = lambda *args, **kwargs: _request(*args, **dict(kwargs, retries=False))
    _pool_args = getattr(_config, 'init_args_for_pool_manager', None)
    _own_args = isinstance(_pool_args, dict) and 'init_args_for_pool_manager' not in _pool_args
    if isinstance(_pool_args, dict):
        _pool_args.setdefault('init_args_for_pool_manager', {})
        _retries_before = _pool_args['init_args_for_pool_manager'].get('retries', _UNSET)
        _pool_args['init_args_for_pool_manager']['retries'] = False
    _executor.execute = _limited
    try:
        yield _bound
    finally:
        _restore(_executor, 'execute', _execute, _own_execute)
        if callable(_request):
            _restore(_conn, 'request', _request, _own_request)
        if isinstance(_pool_args, dict):
            if _own_args:
                del _pool_args['init_args_for_pool_manager']
            elif _retries_before is _UNSET:
                del _pool_args['init_args_for_pool_manager']['retries']
            else:
                _pool_args['init_args_for_pool_manager']['retries'] = _retries_before
        _config.timeout = _before


_UNSET = object()


def _has_own(owner: Any, name: str) -> bool:
    """Whether `name` is the instance's own attribute -- set on it, not its class's method."""
    return name in getattr(owner, '__dict__', {})


def _restore(owner: Any, name: str, original: Any, own: bool) -> None:
    """
    Take away the replacement: the instance's own attribute, when it had one -- a wrapper someone put on
    it, kept as it was (CR82) -- else the class's method shows again.
    """
    if own:
        setattr(owner, name, original)
    else:
        delattr(owner, name)


def _timed_out(exc: Optional[BaseException]) -> bool:
    """A read or connect timeout, from urllib3 or the socket, however deep it was wrapped."""
    _seen = 0
    while exc is not None and _seen < 8:
        if isinstance(exc, TimeoutError) or 'Timeout' in type(exc).__name__:
            return True
        exc = exc.__cause__ or exc.__context__
        _seen += 1
    return False
