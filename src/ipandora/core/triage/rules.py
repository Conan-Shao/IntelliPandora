# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : rules.py
@Time  : 2026-08-01

Deterministic failure classification.

Rules first, model second: this runs on every failure, costs nothing, is
reproducible, and covers the cases that have a clear signature. The optional
LLM pass (see ipandora.ai.triage) only ever adds prose on top -- it never
decides a category.
"""
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from ipandora.core.triage.category import (BLAMES_SYSTEM_UNDER_TEST, Category, Confidence,
                                           NEXT_STEP)
from ipandora.utils.quoted import CLOSE, OPEN, said

# Assertion sources, emitted by the assertion layer as "[FAIL] name (src) | expr"
# Horizontal space only after '|': with \s, a check with an empty expr took
# the next line of the message as its expr. And the expr part is optional.
CHECK_LINE = re.compile(r'^[ \t]*(?:E[ \t]+)?\[FAIL\][ \t]*(?P<name>.*?)[ \t]*\((?P<src>\w+)\)(?:[ \t]*\|[ \t]*(?P<expr>.*))?$',
                        re.MULTILINE)

UNREADABLE = re.compile(r"^at '[^']*': (?:no key '[^']*'|expected an? (?:object|list), found (?!NoneType\b)\w+)")
"""
The judgement could not read what it judges, because the response is not shaped as the path says
(core/assertion/jsonpath.py): a key that is not there, an object or a list where something else is.
Not an index out of range or a null on the way: the shape is there, its content is not -- a value.
"""

TRANSPORT_TYPES = ('HttpTimeoutError', 'HttpConnectionError', 'TransportError',
                   'RpcUnavailableError', 'RpcTimeoutError', 'KafkaUnavailableError', 'KafkaTimeoutError',
                   'CommandNotFoundError', 'CommandNotExecutableError', 'CommandTimeoutError',
                   'McpTimeoutError', 'McpUnreachableError', 'McpNotStartedError',
                   'ConnectionError', 'ReadTimeout', 'ConnectTimeout',
                   # what a case gets when it opens the connection itself -- a socket, urllib, a
                   # database or cache client: the standard library's own ConnectionError subclasses,
                   # a name that does not resolve, httpx's failed connect. Each is a whole word, so
                   # ConnectionError above never matched them, and a refused connection was "unknown".
                   # Not TimeoutError: the framework raises it itself, for a shared login or a
                   # resource held by another worker, and "timed out" below catches a socket's
                   'ConnectionRefusedError', 'ConnectionResetError', 'ConnectionAbortedError',
                   'BrokenPipeError', 'gaierror', 'ConnectError')
"""Exception types that mean nothing reached the system under test, or nothing came back."""

TRANSPORT_MARKERS = TRANSPORT_TYPES + ('could not connect', 'timed out')

# A transport exception that was raised -- its type starting a line of the
# message, as an exception does -- as opposed to the same words quoted inside
# a judgement or a response body.
RAISED_TRANSPORT = re.compile(r'^(?:E\s+)?(?:[\w.]+\.)?({})\b'.format('|'.join(TRANSPORT_TYPES)), re.MULTILINE)

# The same exception types named anywhere -- inside an eventually() expr
# that recorded what each read raised. Not the bare phrases: "timed out" in
# a judgement is usually a response body quoting its own upstream. And only as
# the framework writes an error: `Type: message` (core/assertion/wait.py,
# core/auth.py) or named in brackets, `没有应答（KafkaUnavailableError）`
# (core/kafka.py). A value the case judged, `data.error = 'upstream
# ConnectionResetError'`, was read as "every read failed to connect", and a
# defect went to the environment.
TRANSPORT_TYPE = re.compile(r'\b({})(?=[:：)）])'.format('|'.join(TRANSPORT_TYPES)))

# A gRPC call the service answered with an error status (core/rpc.py): grpcio
# raises it, with the service's own details -- "upstream timed out" is what
# the service said, not a transport failure (CR22). UNAVAILABLE and
# DEADLINE_EXCEEDED are not answers: core/rpc.py raises those as its own types.
GRPC_ANSWER = re.compile(
    r'_(?:InactiveRpcError|MultiThreadedRendezvous) of RPC that terminated with:\s*(?:E\s+)?'
    r'status = StatusCode\.([A-Z_]+)')
GRPC_NO_ANSWER = ('UNAVAILABLE', 'DEADLINE_EXCEEDED')

# A command the test ran (core/cli.py). One that did not start was not tested;
# one killed at its time limit usually waited for something that did not
# answer -- but the tool is the system under test here, and a tool that hangs
# is a defect, so that verdict is held with less confidence. A non-zero exit
# code under check=True is the tool's own answer, like a gRPC error status.
CLI_NOT_STARTED = ('CommandNotFoundError', 'CommandNotExecutableError')
CLI_TIMEOUT = 'CommandTimeoutError'
# An MCP server under test (core/mcptest.py). One that did not answer in time is like a
# command that did not finish. One the test started that went away during a call crashed:
# the server's defect, as an app that crashes is. A connection to a server running
# elsewhere that closed is the environment. An error the server answered with is its answer.
MCP_TIMEOUT = 'McpTimeoutError'
MCP_NOT_STARTED = 'McpNotStartedError'
MCP_UNREACHABLE = 'McpUnreachableError'
MCP_GONE = re.compile(r'^(?:E\s+)?(?:[\w.]+\.)?McpServerGoneError: (?P<what>[^\n]*)', re.MULTILINE)
MCP_EXITED_MARKER = 'MCP 服务进程在调用期间退出'                  # core/mcptest.py
MCP_GONE_BEFORE_MARKER = 'MCP 服务已经不在了'                     # core/mcptest.py
MCP_ANSWER = re.compile(r'^(?:E\s+)?(?:[\w.]+\.)?MCPError: (?P<what>[^\n]*)', re.MULTILINE)
MCP_NO_ANSWER = re.compile(r"Request '[^']*' timed out|Connection closed")
DID_NOT_RAISE = re.compile(r"DID NOT RAISE (?:<class '(?:[\w.]+\.)?(\w+)'>|\S+)")
CLI_FAILED = re.compile(r'^(?:E\s+)?(?:[\w.]+\.)?CommandFailedError\b', re.MULTILINE)

# A case that ran out of time, or waited too long for a shared resource, says
# nothing about the system yet. Checked before everything else: a lock timeout
# fails in setup, and would otherwise read as a broken harness.
CASE_TIMEOUT_MARKER = 'Timeout (>'          # pytest-timeout: "Failed: Timeout (>5.0s) from pytest-timeout."
RESOURCE_WAIT_MARKER = 'ipandora: gave up waiting for resource'   # core/runner/plugin.py
LOGIN_MARKER = 'ipandora: login failed'                          # core/auth.py
INJECTED_MARKER = 'ipandora: during injected fault'               # core/faults.py
STACK_MARKER = 'ipandora: environment did not start'           # core/stack.py
PERF_UNSTABLE_MARKER = '测量不稳定'                                 # core/perf.py
PERF_FAILED_MARKER = '性能采集失败'                                 # core/perf.py
UNASSERTED_MARKER = 'Judgement made and never asserted'                # core/assertion/made.py HEADER
A11Y_FAILED_MARKER = '无障碍检查失败'                               # core/a11y.py
PERF_BROWSER_MARKER = '浏览器'                                       # core/perf_web.py, after the marker
PERF_LOAD_MARKER = '浏览器加载超时'                                  # core/perf_web.py: a load past the time limit
PERF_ERROR_PAGE_MARKER = '页面出错'                                  # core/perf_web.py: a load answered 4xx or 5xx
PERF_THROTTLED = '限速 '                                            # ... while throttled, said in the message

NOTHING_READ_MARKER = '每次都出错，没有读到值'                          # core/assertion/wait.py: every read of a wait raised
EXIT_CALLED_MARKER = '会直接结束整个运行'                             # core/runner/plugin.py: os._exit() in a case
PROCESS_ENDED = re.compile(r'^(?:E\s+)?这条用例运行的时候，进程(?:被 (?P<signal>\S+) 结束|以退出码 (?P<code>\d+) )', re.MULTILINE)     # core/runner/progress.py
WORKER_CRASHED = re.compile(r"^worker '[^']+' crashed while running ", re.MULTILINE)       # xdist, of the case it was running
XPASS_MARKER = '[XPASS(strict)]'                                 # pytest: marked xfail(strict=True), and it passed

# Playwright's own words for a browser that is not there, or cannot start for want of system libraries
BROWSER_MISSING = "Executable doesn't exist at"
BROWSER_LIBRARIES = 'Host system is missing dependencies'
BROWSER_BOX = re.compile(r'^(?:E\s+)?(?:[\w.]+: )*[║\s]*' + BROWSER_LIBRARIES, re.MULTILINE)      # in a frame of its own
PLAYWRIGHT_EXPECT = re.compile(r'^(?:E\s+)?AssertionError: (?:Locator|Page|Response) (?:expected|not expected)', re.MULTILINE)
PLAYWRIGHT_TIMEOUT = re.compile(r'TimeoutError: ([\w.]+): Timeout (\d+)ms exceeded')

# Python saying the case's own code is wrong. Not of a None -- `'NoneType' object has no attribute 'id'` is as often
# the system's answer lacking something -- and a TypeError only of how a function is called.
CODE_ERROR = re.compile(
    r"^(?:E\s+)?((?:NameError|UnboundLocalError|ImportError|ModuleNotFoundError|SyntaxError|IndentationError): .+"
    r"|AttributeError: (?!'NoneType'|response object has no field).+"
    r"|TypeError: .*(?:positional argument|keyword argument|required keyword-only).*)$", re.MULTILINE)
FIELD_NOT_THERE = re.compile(r"AttributeError: (response object has no field .+)$", re.MULTILINE)

HARNESS_MARKERS = ('fixture', 'not found', 'ImportError', 'ModuleNotFoundError',
                   'AttributeError', 'TypeError', 'NameError')


@dataclass
class Finding:
    nodeid: str
    category: str
    confidence: str
    reason: str
    """Why this category -- the evidence, not a restatement of the label."""
    next_step: str = ''
    check_sources: List[str] = field(default_factory=list)
    """Which assertion dimensions failed (api/schema/derived/...)."""

    @property
    def blames_system_under_test(self) -> bool:
        return self.category in BLAMES_SYSTEM_UNDER_TEST

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def failed_check_sources(message: str) -> List[str]:
    """
    The `src` of every failed check in an assert_all message.

    This is the payoff from tagging checks with a source: if everything that
    failed is `schema`, the interface drifted; if it is `derived`, business
    logic is wrong. That distinction is free here because it was recorded at
    assertion time.
    """
    _seen = []
    for _match in CHECK_LINE.finditer(message or ''):
        _src = _match.group('src')
        if _src not in _seen:
            _seen.append(_src)
    return _seen


# A message of a judgement: from here on it is names, and what the system said. An assert, assert_all(), require() and
# pytest.raises all begin with one of these.
_JUDGED = re.compile(r'\s*(?:E\s+)?(?:assert\b|(?:[\w.]+\.)?AssertionError\b|Assertion failed \(|Precondition not met \(|'
                     r'(?:Failed: )?DID NOT RAISE)')
_HEADER = re.compile(r'\s*(?:E\s+)?(?:\[FAIL\]|(?:[\w.]+: )?(?:Assertion failed\b|Precondition not met|'
                     r'Judgement made and never asserted))')
_LITERAL = re.compile(r"""(?<![\w])(?:b?'(?:[^'\\]|\\.)*(?:'|$)|b?"(?:[^"\\]|\\.)*(?:"|$))""")
_QUOTED = re.compile(re.escape(OPEN) + '[^' + OPEN + CLOSE + ']*' + re.escape(CLOSE))
_LISTED = re.compile(r'(?:\(present| among): .*$', re.DOTALL)
"""The keys a response had instead, the tools a server offers: names, and the system's."""


def _said(text: str, limit: int = 200) -> str:
    """Quoted, and masked before it is cut: half a token no longer matches its shape, and the report masks no more."""
    from ipandora.core.report.redact import redact_text
    return said(redact_text(str(text)), limit)


def _begins(message: str, marker: str) -> bool:
    """
    Whether the framework, or pytest, said this: a line of what was raised that begins with it, behind the exception's
    name at most. Anywhere in the message, a service that answered `ipandora: login failed` had its defect put down
    to the account, and 11 of 17 such answers changed the verdict on whose fault it was (37 §A4).
    """
    return re.search(r'^(?:E\s+)?(?:[\w.]+: )*' + re.escape(marker), message, re.MULTILINE) is not None


def _own_words(expr: str) -> str:
    """What a judgement says it saw, without the values: they are quoted, and are the system's."""
    _expr = _QUOTED.sub("''", expr or '')
    return _LITERAL.sub("''", _LISTED.sub('', _expr))


def _process_finding(message: str) -> Optional[tuple]:
    """Of a case whose process ended while it ran: (category, confidence, reason)."""
    if re.search(r'^(?:E\s+)?(?:Failed: )?os\._exit\([^\n]*' + EXIT_CALLED_MARKER, message, re.MULTILINE):
        return Category.HARNESS, Confidence.MEDIUM, '用例或它调用的代码要结束运行用例的进程（os._exit）：放到子进程里测'
    _ended = PROCESS_ENDED.search(message)
    if _ended is None:
        return (Category.UNKNOWN, Confidence.LOW, '运行它的 worker 进程没了：段错误、内存不足，或者有代码直接结束了进程'
                ) if WORKER_CRASHED.search(message) else None
    _signal = _ended.group('signal')
    if _signal is None:
        return Category.HARNESS, Confidence.MEDIUM, '有代码直接结束了运行用例的进程（退出码 {}）：放到子进程里测'.format(
            _ended.group('code'))
    if _signal in ('SIGKILL', 'SIGTERM', 'SIGHUP', 'SIGINT'):
        return Category.ENVIRONMENT, Confidence.MEDIUM, '运行用例的进程被外面结束了（{}）{}'.format(
            _signal, '，常见的原因是内存不足' if _signal == 'SIGKILL' else '')
    return Category.UNKNOWN, Confidence.LOW, ('运行用例的进程崩溃了（{}），出在 C 代码里：是被测的库，就是它的缺陷；'
                                              '是驱动或别的依赖，就不是'.format(_signal))


def classify(nodeid: str, outcome: str, message: str, locator_failures=None, faults=None,
             app_events=None, perf=None, raised: str = '') -> Finding:
    """
    Classify one case. Pure function of its outcome, its message and, for web
    and Android cases, what core/web.py and core/android.py found out about
    selectors that matched nothing; `faults` are the faults the case injected
    itself (core/faults.py); `app_events` the crashes, ANRs and watchdog kills
    of the mobile app under test while it ran (core/android.py, core/ios.py);
    `perf` the performance series it measured (core/perf.py); `raised` the exception that ended it, as Python
    names it (core/runner/plugin.py). By that, and not by what the message goes on to say, it is known who is
    speaking; without it -- a run stored by an earlier version -- the message has to do.
    """
    _message = message or ''
    # of a judgement nothing is the framework's but how it is laid out: no marker is looked for in it
    _judged = bool(_JUDGED.match(raised or _message))
    _raised_text = '' if _judged else raised or _message
    _head = _raised_text.split('\n', 1)[0] if raised else _raised_text
    # what met nothing (core/faults.py) broke nothing: a transport error meanwhile is not its doing
    _missed = [_f for _f in faults or () if _f.get('hit') is False]
    _unhit = bool(_missed) and len(_missed) == len(faults)

    def _finding(category, confidence, reason, sources=None):
        if _missed and outcome != 'skipped' and category != Category.INJECTED:
            reason += '。用例注入的故障没有打中（{}），失败不是它引起的：先确认被测系统走它'.format(
                '、'.join(sorted({str(_f.get('description') or _f.get('kind')) for _f in _missed})))
        return Finding(nodeid=nodeid, category=category, confidence=confidence,
                       reason=reason, next_step=NEXT_STEP.get(category, ''),
                       check_sources=sources or [])

    if _begins(_head, LOGIN_MARKER):
        # the provider could not log in: the login endpoint is down, or the
        # account is wrong -- either way the system under test was not tested
        if TRANSPORT_TYPE.search(_message) or any(_t in _message for _t in TRANSPORT_MARKERS):
            return _finding(Category.ENVIRONMENT, Confidence.HIGH,
                            '登录没有完成：登录接口连不上，用例没有执行到被测系统')
        return _finding(Category.DATA, Confidence.HIGH,
                        '登录没有完成：账号、口令或登录流程不对（见失败信息），不是被测系统的缺陷')
    if _begins(_head, STACK_MARKER):
        # compose up --wait failed: a service is unhealthy, an image did not pull,
        # a port is taken -- nothing of the system under test was exercised
        _first = next((_l for _l in _message.splitlines() if STACK_MARKER in _l), '')
        return _finding(Category.ENVIRONMENT, Confidence.HIGH,
                        '依赖环境没有起来（{}）：用例没有执行到被测系统'.format(
                            _said(_first.split(STACK_MARKER, 1)[1].lstrip(': ')) if _first.split(STACK_MARKER, 1)[1].strip(': ')
                            else 'docker compose'))
    if _begins(_head, RESOURCE_WAIT_MARKER):
        return _finding(Category.ENVIRONMENT, Confidence.HIGH,
                        '没有开始执行：它声明的共享资源在整个等待期间都被别的用例或运行占着')
    _process = _process_finding(_raised_text)
    if _process and outcome != 'skipped':
        return _finding(*_process)
    _injected = '、'.join(sorted({str(_f.get('description') or _f.get('kind')) for _f in faults or ()
                                 if _f.get('hit') is not False}))
    if _begins(_head, CASE_TIMEOUT_MARKER) and 'pytest-timeout' in _message:
        if _injected:
            return _finding(Category.INJECTED, Confidence.MEDIUM,
                            '用例超时，而它自己注入了故障（{}）：被测系统在这个故障下没有按时返回'.format(_injected))
        return _finding(Category.ENVIRONMENT, Confidence.MEDIUM,
                        '用例超过了时间上限。通常是某个依赖不再响应；如果是被测系统自己卡住，那是缺陷')

    if app_events and outcome != 'skipped':
        # the app under test died, or stopped responding, during the case: whatever else
        # failed after it -- a widget not found, a timeout -- followed from that (core/android.py, core/ios.py)
        _e = app_events[0]
        _what = {'crash': 'App 崩溃', 'hang': 'App 无响应，被系统看门狗终止'}.get(_e.get('kind'), 'App 无响应（ANR）')
        # what died and why, when the event says: without either, no empty "：" before the full stop
        _which = '{}{}'.format(_e.get('package') or '', '（{}）'.format(_said(_e['detail'], 160)) if _e.get('detail') else '')
        return _finding(Category.DEFECT, Confidence.HIGH,
                        '{}{}。用例执行期间被测 App 自己出了问题，是产品缺陷'.format(
                            _what, '：' + _which if _which else ''))

    if BROWSER_BOX.search(_raised_text) or _begins(_head, BROWSER_MISSING):
        _which = next((_b for _b in ('firefox', 'webkit') if _b + '-' in _message), 'chromium')
        return _finding(Category.ENVIRONMENT, Confidence.HIGH,
                        '浏览器没有装好，用例没有执行。在运行用例的环境里执行 python -m playwright install {}{}（浏览器的版本'
                        '跟着 Playwright 走，升级以后要重新装）'.format('--with-deps ' if BROWSER_LIBRARIES in _message else '', _which))

    if _begins(_head, XPASS_MARKER):
        return _finding(Category.HARNESS, Confidence.MEDIUM,
                        '标了 xfail(strict=True) 的用例通过了：它记着的缺陷可能已经修好，核对后去掉标记')

    if _begins(_head, UNASSERTED_MARKER) and outcome != 'skipped':
        # the case dropped a judgement that does not hold: what it says of the system is known once asserted
        return _finding(Category.HARNESS, Confidence.HIGH,
                        '用例写了判定却没有断言，而且判定不成立：先把它交给 assert_all()，再看被测系统对不对')

    if _begins(_head, PERF_FAILED_MARKER) and outcome != 'skipped':
        # a measurement could not be taken (the app crashed: app_events, above)
        _first = next((_l for _l in _message.splitlines() if PERF_FAILED_MARKER in _l), '')
        _what = _first.split(PERF_FAILED_MARKER, 1)[1].lstrip('：: ')
        if _what.startswith(PERF_LOAD_MARKER):
            # core/perf_web.py: a load did not finish in time (CR44). Throttled, that is the page being too
            # slow on that CPU and network -- held loosely: a server that does not answer looks the same
            _detail = _what[len(PERF_LOAD_MARKER):].lstrip('：: ')
            if PERF_THROTTLED in _detail:
                return _finding(Category.DEFECT, Confidence.LOW,
                                '限速下页面没有在时限内加载完（{}）：在这个 CPU 和网络下太慢。'
                                '不限速也加载不完的话，是服务没有应答，那是环境问题'.format(_said(_detail, 240)))
            return _finding(Category.ENVIRONMENT, Confidence.MEDIUM,
                            '页面没有在时限内加载完（{}）：服务没有应答，或者慢得反常'.format(_said(_detail, 240)))
        if _what.startswith(PERF_ERROR_PAGE_MARKER):
            _detail = _what[len(PERF_ERROR_PAGE_MARKER):].lstrip('：: ')
            if re.search(r'返回 5\d\d', _detail):
                return _finding(Category.DEFECT, Confidence.MEDIUM, '被测页面返回服务端错误（{}）'.format(_said(_detail, 240)))
            return _finding(Category.HARNESS, Confidence.LOW,
                            '页面没有打开（{}）：多半是用例给的地址不对，或者没有登录'.format(_said(_detail, 240)))
        if _what.startswith(PERF_BROWSER_MARKER):
            # core/perf_web.py: the page did not answer, or the action left it
            return _finding(Category.ENVIRONMENT, Confidence.MEDIUM,
                            '性能没有测成（{}）：浏览器没有给出性能条目。页面不应答（常见原因是对话框开着），'
                            '或者动作让页面跳走了'.format(_said(_what[len(PERF_BROWSER_MARKER):].lstrip('：: '))))
        return _finding(Category.ENVIRONMENT, Confidence.MEDIUM,
                        '性能没有测成（{}）：设备上的命令没有给出应有的输出。也可能是用例给的 Activity 或包名不对'.format(
                            _said(_what)))

    if _begins(_head, A11Y_FAILED_MARKER) and outcome != 'skipped':
        # axe-core could not run on the page: nothing about the page's accessibility was learnt
        _first = next((_l for _l in _message.splitlines() if A11Y_FAILED_MARKER in _l), '')
        _what = _first.split(A11Y_FAILED_MARKER, 1)[1].lstrip('：: ')
        if _what.startswith('include= 的选择器'):
            return _finding(Category.HARNESS, Confidence.MEDIUM,
                            '无障碍检查没有运行（{}）：用例的问题。页面确实没有这一块的话，那是产品的问题'.format(_said(_what, 240)))
        if _what.startswith(('没有规则可跑', '页面是空的')):
            return _finding(Category.HARNESS, Confidence.MEDIUM,
                            '无障碍检查没有运行（{}）：用例的问题。页面一直是空的话，那是产品的问题'.format(_said(_what, 240)))
        if '不是准入的 axe-core' in _what or '读不到随包分发的 axe-core' in _what:
            return _finding(Category.ENVIRONMENT, Confidence.HIGH,
                            '无障碍检查没有运行（{}）：框架安装里的 axe-core 不对，重装框架'.format(_said(_what, 240)))
        return _finding(Category.ENVIRONMENT, Confidence.MEDIUM,
                        '无障碍检查没有运行（{}）：页面没有应答，什么都没有查到'.format(_said(_what, 240)))

    _failed_checks = list(CHECK_LINE.finditer(_message)) if _HEADER.match(_message) else []
    # pytest.raises that caught nothing names the type it waited for: a judgement that
    # failed, not that error being raised -- `DID NOT RAISE <class '...ConnectionError'>`
    # was "the environment is down" (CR35)
    _not_raised = DID_NOT_RAISE.search(_message)
    _asserted = bool(_failed_checks) or bool(_not_raised) or (_judged if raised else (
        'AssertionError' in _message or any(_l.lstrip().startswith('assert ') for _l in _message.splitlines())))

    # a wait whose every read raised judged nothing: what it is about is the error
    _nothing_read = bool(_failed_checks) and all(
        NOTHING_READ_MARKER in _own_words(_m.group('expr')) for _m in _failed_checks)
    _locator = _locator_finding(locator_failures, _message, _asserted and not _nothing_read)
    if _locator:
        return _finding(*_locator)

    # Nothing reached the system under test. Only when no judgement failed:
    # a failed check means a response came back and was judged, and the words
    # "timed out" inside its expr or the body it quotes ("upstream timed
    # out") are what the system said, not a transport failure. Before, any
    # such message blamed the environment and hid a real defect. A check
    # whose every read was itself a transport error -- eventually() against
    # a node that never answered -- is still the environment.
    _exprs = [_own_words(_m.group('expr')) for _m in _failed_checks]
    _raised = RAISED_TRANSPORT.search(_head if raised else _message)
    _grpc = GRPC_ANSWER.search(_raised_text)
    _answered = _grpc.group(1) if _grpc and _grpc.group(1) not in GRPC_NO_ANSWER and not _raised else ''
    # check=True and a non-zero exit code: the tool answered, and what its stderr says --
    # "upstream timed out" -- is its own account, as a gRPC status's details are (CR35)
    _exited = bool(CLI_FAILED.search(_head)) and not _raised
    # an MCP server that went away, or answered with an error: what its stderr or its
    # message says ("timed out") is its own account too. The SDK's own two errors for
    # no answer -- not translated when the test drives the SDK itself -- are not answers
    _gone = MCP_GONE.search(_head) if not _raised else None
    _mcp_answer = MCP_ANSWER.search(_head) if not _raised else None
    _mcp_silent = ''
    if _mcp_answer and MCP_NO_ANSWER.match(_mcp_answer.group('what')):
        _mcp_silent, _mcp_answer = _mcp_answer.group('what'), None
    # the type the reason names: the one raised, else the one a judgement wrote as an error, else any
    # marker -- a bare substring, so "ConnectionError" inside "EndpointConnectionError" (CR43)
    _written = next((_m.group(1) for _m in map(TRANSPORT_TYPE.search, _exprs) if _m), None)
    _transport = _raised.group(1) if _raised else _written or \
        next((_m for _m in TRANSPORT_MARKERS if _m in _message), None)
    if _transport and not (_answered or _exited or _gone or _mcp_answer or _mcp_silent) and (
            _raised or not _asserted or (_exprs and all(
            TRANSPORT_TYPE.search(_e) for _e in _exprs))):
        _marked = None if _unhit else re.search(re.escape(INJECTED_MARKER) + r': ([^\n]*)\)', _message)
        if _marked:
            # raised while the case's own fault was in effect: what failed is
            # the system's -- or the client's -- handling of that fault. Only
            # then: a real outage after the fault was undone is the environment.
            return _finding(Category.INJECTED, Confidence.HIGH,
                            '{}（{}），发生在用例自己注入的故障（{}）期间：不是环境问题'.format(
                                '命令没有按时结束' if _transport == CLI_TIMEOUT else (
                                    'MCP 服务没有按时应答' if _transport == MCP_TIMEOUT else '传输失败'),
                                _transport, _said(_marked.group(1))))
        if _transport in CLI_NOT_STARTED:
            return _finding(Category.ENVIRONMENT, Confidence.HIGH,
                            '命令没有启动（{}）：可执行文件不存在或不能执行，被测的命令行工具实际上没有运行'.format(_transport))
        if _transport == CLI_TIMEOUT:
            return _finding(Category.ENVIRONMENT, Confidence.MEDIUM,
                            '命令在时限内没有结束，已被终止（{}）。通常是它依赖的服务没有响应；'
                            '如果是命令自己卡住，那是缺陷'.format(_transport))
        if _transport == MCP_TIMEOUT:
            return _finding(Category.ENVIRONMENT, Confidence.MEDIUM,
                            'MCP 服务在时限内没有应答（{}）。通常是它依赖的服务没有响应；'
                            '如果是服务自己卡住，那是缺陷'.format(_transport))
        if _transport == MCP_UNREACHABLE:
            return _finding(Category.ENVIRONMENT, Confidence.HIGH,
                            '连不上 MCP 服务（{}）：没有收到应答，被测服务实际上什么都没测到'.format(_transport))
        if _transport == MCP_NOT_STARTED:
            return _finding(Category.ENVIRONMENT, Confidence.MEDIUM,
                            'MCP 服务没有起来（{}）：握手没有完成，工具一个都没有调用到。'
                            '如果是服务一启动就崩溃，那是缺陷——看它的标准错误'.format(_transport))
        return _finding(Category.ENVIRONMENT, Confidence.HIGH,
                        '传输失败（{}）：没有收到响应，被测系统实际上什么都没测到'.format(_transport))

    # A skipped test is a precondition that was not met, by design -- see
    # require() in the assertion layer.
    if outcome == 'skipped':
        return _finding(Category.DATA, Confidence.HIGH,
                        '前置条件不满足，用例没有执行：{}'.format(
                            _said(_message.strip().splitlines()[0]) if _message.strip() else 'skipped'))

    # Setup or teardown blew up: the harness is broken, not the product.
    if outcome == 'error':
        _marker = next((_m for _m in HARNESS_MARKERS if _m in _message), '')
        return _finding(Category.HARNESS, Confidence.HIGH,
                        '用例在测试体之外出错{}，没有调用到被测系统'.format(
                            '（{}）'.format(_marker) if _marker else ''))

    if _nothing_read:
        _error = (_failed_checks[0].group('expr') or '').split('：', 1)[-1].strip()
        _code = CODE_ERROR.search(_error.replace(' → ', '\n'))
        if _code:
            return _finding(Category.HARNESS, Confidence.MEDIUM,
                            '等待期间每次读取都因为用例自己的代码出错（{}），没有判定到被测系统'.format(_said(_code.group(1))))
        return _finding(Category.UNKNOWN, Confidence.LOW,
                        '待确认：等待期间每次读取都出错（{}），没有读到值，谈不上对不对。'
                        '先看读取为什么出错'.format(_said(_error)))

    _sources = failed_check_sources(_message) if _failed_checks else []
    if _sources:
        # Only schema checks failed -> the shape changed, not the value.
        if set(_sources) == {'schema'}:
            return _finding(Category.CONTRACT, Confidence.HIGH,
                            '不成立的判定全是 schema 判定：响应不再符合声明的契约', _sources)
        if set(_sources) == {'perf'}:
            return _finding(*_perf_finding(_message, perf), sources=_sources)
        if set(_sources) == {'a11y'}:
            # the rules are deterministic and axe-core reports only what it is sure of as a violation
            # ("needs review" is left out): the page is what breaks them, not the case
            return _finding(Category.DEFECT, Confidence.HIGH,
                            '无障碍判定不成立：页面违反了 axe-core 的无障碍规则（判定里列出了规则和元素，'
                            '每条规则的说明链接在产物里）', _sources)
        _lines = list(CHECK_LINE.finditer(_message))
        _unread = [UNREADABLE.match((_m.group('expr') or '').strip()) for _m in _lines]
        if _unread and all(_unread):
            # Nothing to compare: what the judgements read is not in the response. Saying "the value
            # does not match" was false -- there is no value (CR40). The field went away or was renamed
            # (the interface changed), or the case's path is wrong: a new case should check its path.
            _path = (_lines[0].group('name') or '').split(' ')[0]
            return _finding(Category.CONTRACT, Confidence.MEDIUM,
                            '判定读的 {} 在响应里读不到（{}）：接口去掉、改名或改了这个字段的结构；'
                            '也可能是用例的字段路径写错了，新写的用例先核对路径{}'.format(
                                _path, _said((_lines[0].group('expr') or '').strip(), 160),
                                '（共 {} 条判定读不到）'.format(len(_lines)) if len(_lines) > 1 else ''), _sources)
        return _finding(Category.DEFECT, Confidence.HIGH,
                        '{} 上的判定不成立：被测系统返回的值与判定不符'.format('/'.join(_sources)), _sources)

    if _gone and not _failed_checks:
        _marked = None if _unhit else re.search(re.escape(INJECTED_MARKER) + r': ([^\n]*)\)', _message)
        if _marked:
            return _finding(Category.INJECTED, Confidence.HIGH,
                            'MCP 服务在调用期间断开，发生在用例自己注入的故障（{}）期间：不是环境问题'.format(
                                _said(_marked.group(1))))
        if MCP_GONE_BEFORE_MARKER in _gone.group('what'):
            # the session's server went away in an earlier case: that one is the defect, this one was not run
            return _finding(Category.ENVIRONMENT, Confidence.HIGH,
                            '这条用例没有测到：{}。先看那一次调用所在的用例'.format(_said(_gone.group('what'))))
        if MCP_EXITED_MARKER in _gone.group('what'):
            return _finding(Category.DEFECT, Confidence.HIGH,
                            'MCP 服务进程在调用期间退出：被测服务自己崩溃了，是产品缺陷（{}）'.format(
                                _said(_gone.group('what'))))
        return _finding(Category.ENVIRONMENT, Confidence.MEDIUM,
                        'MCP 服务的连接在调用期间关闭：服务不在本次运行启动的进程里，分不清是它崩溃还是网络断开')
    if _mcp_silent and not _failed_checks:
        return _finding(Category.ENVIRONMENT, Confidence.MEDIUM,
                        'MCP 服务没有应答（{}）：超时或连接关闭。如果服务是本次运行启动的而它自己退出了，那是缺陷'.format(
                            _said(_mcp_silent, 120)))
    if _mcp_answer and not _failed_checks:
        return _finding(Category.DEFECT, Confidence.MEDIUM,
                        'MCP 服务返回了错误（{}）：这是服务的应答，不是传输失败；用例没有预期这个错误'.format(
                            _said(_mcp_answer.group('what'))))

    if _not_raised and not _failed_checks:
        return _finding(Category.DEFECT, Confidence.MEDIUM,
                        '用例预期会抛出 {}，实际没有抛出：被测系统的行为和用例预期的不同'.format(_not_raised.group(1)))

    if _exited:
        return _finding(Category.DEFECT, Confidence.MEDIUM,
                        '命令以非零退出码结束（check=True）：这是被测工具自己的应答，不是环境问题；用例没有预期这个退出码')

    if _answered:
        return _finding(Category.DEFECT, Confidence.MEDIUM,
                        'gRPC 服务返回了 {}：这是服务的应答，不是传输失败；用例没有预期这个状态码'.format(_answered))

    if PLAYWRIGHT_EXPECT.match(_message.lstrip()):
        return _finding(Category.DEFECT, Confidence.MEDIUM,
                        '页面上的不是用例期望的（Playwright 的 expect 不成立）：对照失败时的页面快照和截图看实际是什么')

    # pytest writes "AssertionError:" only before an explanation of more than one line:
    # `assert total == 3` failing reads "assert 2 == 3", and was "no recognisable sign" (CR29)
    if _asserted:
        return _finding(Category.DEFECT, Confidence.MEDIUM,
                        '一条普通 assert 不成立；改用 assert_all，失败时会带上实际值和请求证据')

    _missing = FIELD_NOT_THERE.search(_head or _message)
    if _missing:
        return _finding(Category.CONTRACT, Confidence.MEDIUM,
                        '用例读的字段在响应里不存在（{}）：接口去掉、改名或改了这个字段的结构；'
                        '也可能是用例写错了字段名，新写的用例先核对'.format(_said(_missing.group(1))))
    _code = CODE_ERROR.search(_head or _message)
    if _code:
        return _finding(Category.HARNESS, Confidence.MEDIUM,
                        '用例自己的代码出错（{}），没有走到判定'.format(_said(_code.group(1))))
    _waited = PLAYWRIGHT_TIMEOUT.search(_head or _message)
    if _waited:
        return _finding(Category.UNKNOWN, Confidence.LOW,
                        '待确认：{} 等了 {:g} s 没有等到：页面没有走到用例等的那一步，也可能是用例等错了东西。'
                        '看失败时的页面快照和截图'.format(_waited.group(1), int(_waited.group(2)) / 1000))
    return _finding(Category.UNKNOWN, Confidence.LOW,
                    '失败信息里没有可识别的特征')


def _perf_finding(message: str, perf):
    """
    Only performance judgements failed (core/perf.py). A regression on a quiet, real device is
    the product's; on an emulator it may be the machine; a series too noisy to judge is the
    environment's (docs/design/decisions/20 §6).
    """
    _failed = [_m for _m in CHECK_LINE.finditer(message or '') if _m.group('src') == 'perf']
    _noisy = [_m for _m in _failed if PERF_UNSTABLE_MARKER in (_m.group('expr') or '')]
    _records = [_r for _r in perf or () if isinstance(_r, dict)]
    if _failed and len(_noisy) == len(_failed):
        return (Category.ENVIRONMENT, Confidence.HIGH,
                '测量不稳定：{} 的样本离散太大，判不了快慢。换一台空闲的设备、关掉后台任务，或多测几次'.format(
                    '、'.join(sorted({_m.group('name').strip() for _m in _noisy}))))
    _shown = '；'.join(_perf_line(_r) for _r in _records if _r.get('regressed') or (
        _r.get('budgets') and not all(_b.get('ok') or _b.get('gap') for _b in _r['budgets'])))
    if any(_r.get('emulator') for _r in _records):
        return (Category.UNKNOWN, Confidence.LOW,
                '待确认：模拟器上的性能判定不成立{}。模拟器的快慢受宿主机影响，请在真机上复测'.format(
                    '（{}）'.format(_shown) if _shown else ''))
    return (Category.DEFECT, Confidence.MEDIUM,
            '性能退化：测量稳定，中位数超出了预算或基准{}'.format('（{}）'.format(_shown) if _shown else ''))


def _perf_line(record) -> str:
    """One series as a triage reason quotes it: 冷启动 中位数 720 ms，基准 612 ms，上限 704 ms，Pixel 7 / Android 14."""
    def _v(value):
        if not isinstance(value, (int, float)):
            return '—'
        if record.get('unit') == 'score':
            return '{:.3f}'.format(value)
        return '{:.1f}%'.format(value * 100) if record.get('unit') == 'ratio' else '{:g} {}'.format(
            round(value, 1), record.get('unit', ''))
    _parts = ['{} 中位数 {}'.format(record.get('name', record.get('key', '?')), _v(record.get('median')))]
    if isinstance(record.get('baseline'), (int, float)):
        _parts.append('基准 {}，上限 {}'.format(_v(record['baseline']), _v(record.get('limit'))))
    if record.get('device'):
        _parts.append(str(record['device']))
    return '，'.join(_parts)


def _locator_finding(failures, message: str = '', asserted: bool = False):
    """
    A selector found nothing. Stale selector, or a missing element?

    Decided where the failure happened, while the page was still there
    (core/web.py): the element the selector used to point at -- its role and
    accessible name, remembered from a passing run -- was searched for.

    Only a selector the failure is about. A locator error the test caught
    and handled -- `try: page.click('#cookie-banner') except Error: pass` --
    is recorded too, and the first one recorded used to decide the verdict:
    a case failing on a wrong total was blamed on a stale cookie-banner
    selector. Playwright names the selector in its error, so the selector
    has to appear in the failure message; failing that, the latest locator
    failure is used only when no judgement failed for some other reason.
    """
    if not failures:
        return None
    # an Android lookup a failed assert names (core/android.asserted_lookup) is what it is about
    _named = [_f for _f in failures if (_f.get('selector') and _f['selector'] in (message or ''))
              or _f.get('asserted')]
    if _named:
        _f = _named[-1]
    elif not asserted:
        _f = failures[-1]
    else:
        return None
    _selector = _f.get('selector', '?')
    _identity = _f.get('identity') or {}
    _what = '{} {}'.format(_identity.get('role', '?'), _said(_identity.get('name', '?')))
    if _f.get('platform') in ('android', 'ios'):
        # core/android.py, core/ios.py: looked for by name in the element tree at the moment of failure --
        # or, for a lookup made inside an app's web view or a website in Safari (core/ios.py), in the page's HTML
        _web = _f.get('context') == 'web'
        _in, _look, _thing, _product = (
            ('网页的 HTML 里', '网页的 HTML', '元素', '网站') if _web and _f.get('browser')
            else (' App 内网页的 HTML 里', '网页的 HTML', '元素', 'App ') if _web
            else ('界面的控件树里', '控件树', '控件', 'App '))
        if _f.get('unchecked'):
            return (Category.UNKNOWN, Confidence.LOW,
                    '待确认：选择器 {} 什么也没找到，而失败时没能取到{}（页面已经不在，或服务没有返回），'
                    '分不清是选择器写错还是{}真的没了。请看截图'.format(_selector, _look, _thing))
        if _f.get('verdict') == 'stale_selector':
            return (Category.HARNESS, Confidence.MEDIUM,
                    '选择器 {} 什么也没找到，但当时{}有同名{} {}：多半是选择器写错或过时'
                    '（属性、层级或序号不对），{}没有问题。请看{}'.format(_selector, _in, _thing, _what, _product, _look))
        return (Category.UNKNOWN, Confidence.LOW,
                '待确认：选择器 {} 什么也没找到，当时{}也没有同名{}。可能{}被删掉或改了名，'
                '也可能界面还没走到这一步。请看截图和{}'.format(_selector, _in, _thing, _thing, _look))
    if _f.get('verdict') == 'stale_selector':
        return (Category.HARNESS, Confidence.HIGH,
                '选择器 {!r} 失效：它什么也没找到，但页面上仍有 {}，就是它上次通过时指向的元素。'
                '改选择器即可，产品没有问题'.format(_selector, _what))
    if _f.get('verdict') == 'missing':
        return (Category.DEFECT, Confidence.LOW,
                '待确认：{!r} 什么也没找到，页面上也没有 {}，而这条用例上次通过时它还在。'
                '可能被删掉或改了名：除非是有意的改动，否则是产品缺陷。请看截图'.format(
                    _selector, _what))
    return (Category.UNKNOWN, Confidence.LOW,
            '待确认：{!r} 什么也没找到，而且没有它在通过的运行里指向什么的记录，'
            '分不清是选择器失效还是元素真的没了。请看截图'.format(_selector))


@dataclass
class TriageReport:
    findings: List[Finding] = field(default_factory=list)
    analysis: str = ''
    """Optional natural-language root cause. Empty unless AI triage ran."""

    @property
    def by_category(self) -> Dict[str, int]:
        _counts = {}
        for _f in self.findings:
            _counts[_f.category] = _counts.get(_f.category, 0) + 1
        return _counts

    @property
    def product_failures(self) -> List[Finding]:
        """Failures that implicate the system under test rather than us."""
        return [_f for _f in self.findings if _f.blames_system_under_test]

    def headline(self) -> str:
        if not self.findings:
            return 'nothing to triage'
        _parts = ['{} {}'.format(_n, _c) for _c, _n in sorted(self.by_category.items())]
        return ', '.join(_parts)

    def to_dict(self) -> Dict[str, Any]:
        _out = {
            'headline': self.headline(),
            'by_category': self.by_category,
            'blames_system_under_test': len(self.product_failures),
            'findings': [_f.to_dict() for _f in self.findings],
        }
        if self.analysis:
            _out['analysis'] = self.analysis
        return _out


def triage(result, include_skipped: bool = False) -> TriageReport:
    """
    Classify every failure in a RunResult.

    Deterministic and offline. Accepts anything exposing `failures` with
    nodeid/outcome/message, so it does not bind the triage rules to the runner.

    :param include_skipped: also classify skipped cases. Off by default -- a
        skip is a met design goal, not a failure -- but a suite that is mostly
        skipping is worth looking at, and this surfaces that.
    """
    _cases = list(getattr(result, 'failures', []))
    if include_skipped:
        # not a failure someone wrote down as expected: there is nothing to find out
        _cases += [_c for _c in getattr(result, 'cases', [])
                   if _c.outcome == 'skipped' and not getattr(_c, 'xfail', '')]
    return TriageReport(findings=[
        classify(_c.nodeid, _c.outcome, _c.message,
                 locator_failures=getattr(_c, 'locator_failures', None),
                 faults=getattr(_c, 'faults', None),
                 app_events=getattr(_c, 'app_events', None),
                 perf=getattr(_c, 'perf', None), raised=getattr(_c, 'raised', '') or '')
        for _c in _cases])
