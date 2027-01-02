# -*- coding: utf-8 -*-
"""
@File  : test_mcptest.py
@Time  : 2026-12-03

An MCP server as the system under test (core/mcptest.py, decision 23): the
SDK's client called synchronously, every request in the case's evidence, a
server that did not start, did not answer or went away told from one that
answered with an error, and the contract judgements.

The server is test/testmcptest/shop_server.py, built with the official SDK
and started as a process; the last class tests this framework's own MCP
server (`ipandora mcp`) the way a user would test theirs.
"""
import os
import sys
import tempfile
import textwrap
import time
import traceback

import pytest

pytest.importorskip('mcp')

from mcp import MCPError  # noqa: E402

from ipandora.core import cli, faults, mcptest  # noqa: E402
from ipandora.core.assertion import assert_all  # noqa: E402
from ipandora.core.evidence import Exchange, recorder  # noqa: E402
from ipandora.core.report.redact import MASK  # noqa: E402
from ipandora.core.triage.rules import Category, Confidence, classify  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SHOP = [sys.executable, os.path.join(HERE, 'shop_server.py')]


@pytest.fixture
def case():
    recorder.begin('test_mcptest::case')
    yield recorder.current()
    recorder.end('test_mcptest::case')


@pytest.fixture(scope='module')
def shop():
    """One server for the tests that only ask: starting one takes a second."""
    with mcptest.connect(SHOP, timeout=20) as _server:
        yield _server


@pytest.fixture(scope='module')
def tools(shop):
    return shop.list_tools()


def raised(exc) -> str:
    """The failure as pytest's report gives it to triage."""
    return 'E   ' + ''.join(traceback.format_exception_only(type(exc), exc)).strip()


def failure(*checks) -> str:
    with pytest.raises(AssertionError) as _e:
        assert_all(*checks)
    return str(_e.value)


def plain(check):
    return (check.name, check.ok, check.expr, check.src, check.claim)


class TestSession:

    def test_it_is_the_sdks_client_called_synchronously(self, shop):
        from mcp import Client, types
        assert isinstance(shop.client, Client)
        _result = shop.call_tool('add', {'a': 1, 'b': 2})
        assert isinstance(_result, types.CallToolResult) and _result.structured_content == {'result': 3}
        assert shop.server_info.name == 'shop' and shop.protocol_version
        assert [_t.name for _t in shop.list_tools().tools] == ['add', 'order', 'echo', 'slow', 'crash']
        assert shop.read_resource('shop://orders/A7').contents[0].text == '{"id": "A7"}'
        assert [_p.name for _p in shop.list_prompts().prompts] == ['greet']
        assert 'hello to Ann' in shop.get_prompt('greet', {'name': 'Ann'}).messages[0].content.text
        with pytest.raises(AttributeError):
            shop.no_such_method

    def test_keyword_arguments_reach_the_client(self, shop):
        assert shop.call_tool(name='add', arguments={'a': 2, 'b': 2}).structured_content == {'result': 4}

    def test_env_reaches_a_started_server_and_is_recorded_by_name(self, case):
        with mcptest.connect(SHOP, env={'SHOP_REGION': 'eu', 'SHOP_TOKEN': 's3cr3t-value'}, timeout=20) as _server:  # pragma: allowlist secret
            assert mcptest.text(_server.call_tool('echo', {'text': 'hi'}))._value == 'hi (region=eu)'
        _connect = case.exchanges[0]
        assert _connect['request_headers']['env'] == 'SHOP_REGION, SHOP_TOKEN' and 's3cr3t-value' not in str(case.exchanges)

    def test_the_sdks_own_parameters(self, case):
        from mcp import StdioServerParameters
        with mcptest.connect(StdioServerParameters(command=SHOP[0], args=SHOP[1:]), timeout=20) as _server:
            assert _server.call_tool('add', {'a': 1, 'b': 1}).structured_content == {'result': 2}
        assert case.exchanges[0]['url'] == 'connect ' + cli.shown_command(SHOP)

    def test_an_empty_command(self):
        with pytest.raises(ValueError):
            with mcptest.connect([]):
                pass


class TestEvidence:

    def test_every_request_is_recorded_next_to_the_others(self, case):
        with mcptest.connect(SHOP, timeout=20) as _server:
            _server.list_tools()
            _server.call_tool('add', {'a': 1, 'b': 2})
            _server.call_tool('order', {'order_id': 'missing'})
            _server.read_resource('shop://orders/A7')
        _shown = [(_e['url'], _e['reason']) for _e in case.exchanges]
        assert _shown[0] == ('connect ' + cli.shown_command(SHOP), 'OK')
        assert _shown[2:] == [('tools/list', 'OK'), ('tools/call add', 'OK'), ('tools/call order', 'isError'),
                              ('resources/read shop://orders/A7', 'OK')]
        assert _shown[1][1] == 'OK'                                    # the handshake, whatever the version calls it
        _connect, _call = case.exchanges[0], case.exchanges[3]
        assert all(_e['method'] == 'MCP' and _e['protocol'] == 'mcp' and _e['ms'] > 0 for _e in case.exchanges)
        assert _connect['request_headers'] == {'server': cli.shown_command(SHOP), 'timeout': '20s'}
        assert _call['request_headers'] == {'server': cli.shown_command(SHOP)}
        assert '"a": 1' in _call['request_body'] and '"name": "add"' in _call['request_body']
        assert '"structuredContent"' in _call['response_body'] and '_meta' not in _call['request_body'] + _call['response_body']
        assert Exchange(**_call).ok and not Exchange(**case.exchanges[4]).ok
        # what the server wrote to stderr while the test ran: the tool's failure, logged by the SDK
        assert 'no such order: missing' in _connect['stderr'] and _connect['ms'] < 20000

    def test_a_session_that_outlives_a_case_records_in_the_case_that_calls(self, shop):
        # After a session's first call_tool the SDK lists the tools by itself, to check results against their
        # schemas. That request belongs to whichever case calls first: made here, outside a case, so that what
        # the two cases below record does not depend on which test used the session before this one.
        shop.call_tool('add', {'a': 0, 'b': 0})
        recorder.begin('one')
        shop.call_tool('add', {'a': 1, 'b': 1})
        _one = recorder.end('one')
        recorder.begin('two')
        shop.call_tool('add', {'a': 2, 'b': 2})
        shop.list_tools()
        _two = recorder.end('two')
        assert [_e['url'] for _e in _one.exchanges] == ['tools/call add']
        assert [_e['url'] for _e in _two.exchanges] == ['tools/call add', 'tools/list']

    def test_outside_a_case_nothing_is_recorded_and_nothing_fails(self, shop):
        assert recorder.current() is None
        assert shop.call_tool('add', {'a': 1, 'b': 1}).structured_content == {'result': 2}

    def test_values_the_test_names_are_replaced(self, case):
        _secret = 's3cr3t-Value-91'  # pragma: allowlist secret
        with mcptest.connect(SHOP + ['--token', _secret, 'pos-' + _secret], mask=['pos-' + _secret, 'hunter2'], timeout=20) as _server:
            _result = _server.call_tool('echo', {'text': 'hunter2'})
            assert 'hunter2' in _result.content[0].text               # the test reads what the server said
        assert _secret not in str(case.exchanges) and 'hunter2' not in str(case.exchanges)
        assert case.exchanges[0]['url'].endswith('--token {0} {0}'.format(MASK))
        _call = next(_e for _e in case.exchanges if _e['url'] == 'tools/call echo')
        assert MASK in _call['request_body'] and MASK in _call['response_body']

    def test_the_report_redacts_credentials_in_arguments_and_results(self, case, shop):
        from ipandora.core.report.builder import _redact_exchange
        shop.call_tool('echo', {'text': 'token=abc123'})  # pragma: allowlist secret
        _call = next(_e for _e in case.exchanges if _e['url'] == 'tools/call echo')
        assert 'abc123' in str(_call) and 'abc123' not in str(_redact_exchange(_call))

    def test_a_transport_recorded_for_a_session_the_test_opens_itself(self, case):
        import anyio
        from mcp import Client, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def _main(errlog):
            # the server's stderr to a file of its own: the SDK's default, sys.stderr, may be one the test
            # runner has closed or replaced -- mutation testing's does
            _transport = mcptest.Recording(stdio_client(StdioServerParameters(command=SHOP[0], args=SHOP[1:]),
                                                        errlog=errlog), 'shop')
            async with Client(_transport) as _client:
                return await _client.call_tool('add', {'a': 5, 'b': 5})
        with tempfile.TemporaryFile('w+') as _errlog:
            assert anyio.run(_main, _errlog).structured_content == {'result': 10}
        _call = next(_e for _e in case.exchanges if _e['url'] == 'tools/call add')
        assert _call['reason'] == 'OK' and _call['request_headers'] == {'server': 'shop'}
        # what the SDK sends by itself is there too: the handshake, and the tool list it reads to check a result
        assert {_e['url'] for _e in case.exchanges} >= {'tools/call add', 'tools/list'}


class TestNoAnswer:

    def test_no_answer_within_the_limit(self, case):
        with mcptest.connect(SHOP, timeout=1.5) as _server:
            _started = time.monotonic()
            with pytest.raises(MCPError) as _e:
                _server.call_tool('slow', {'seconds': 30})
            assert time.monotonic() - _started < 15
            _err = _e.value
            assert isinstance(_err, mcptest.McpTimeoutError) and _err.code == -32001
            assert str(_err) == "MCP 服务在时限内没有应答：Request 'tools/call' timed out"
            assert isinstance(_err.__cause__, MCPError) and _err.original is _err.__cause__
        _ex = case.exchanges[-1]
        assert (_ex['url'], _ex['reason'], _ex['error']) == ('tools/call slow', 'timeout', str(_err)) and _ex['ms'] >= 1500
        _finding = classify('t::c', 'failed', raised(_err))
        assert (_finding.category, _finding.confidence) == (Category.ENVIRONMENT, Confidence.MEDIUM), _finding
        assert 'MCP 服务在时限内没有应答' in _finding.reason and '那是缺陷' in _finding.reason

    def test_a_started_server_that_goes_away_crashed(self, case):
        with mcptest.connect(SHOP, timeout=20) as _server:
            with pytest.raises(MCPError) as _e:
                _server.call_tool('crash', {})
            _err = _e.value
            assert isinstance(_err, mcptest.McpServerGoneError) and _err.code == -32000
            assert str(_err).startswith('MCP 服务进程在调用期间退出：Connection closed; stderr: ')
            assert str(_err).endswith('fatal: out of cheese」') and _err.stderr.endswith('fatal: out of cheese\n')
            with pytest.raises(mcptest.McpServerGoneError):
                _server.call_tool('add', {'a': 1, 'b': 1})             # and stays gone
        _crash = next(_e for _e in case.exchanges if _e['url'] == 'tools/call crash')
        assert _crash['reason'] == 'closed' and _crash['error'] == str(_err)
        assert case.exchanges[0]['stderr'].endswith('fatal: out of cheese\n')
        _finding = classify('t::c', 'failed', raised(_err))
        assert (_finding.category, _finding.confidence) == (Category.DEFECT, Confidence.HIGH), _finding
        assert '崩溃' in _finding.reason and 'out of cheese' in _finding.reason

    def test_a_connection_to_a_server_elsewhere_that_closes_is_not_called_a_crash(self):
        _session = mcptest.Session(None, None, mcptest.Recording(None, 'remote'), started=False)
        _err = _session.translated(MCPError(-32000, 'Connection closed'))
        assert isinstance(_err, mcptest.McpServerGoneError) and str(_err) == 'MCP 服务的连接在调用期间关闭：Connection closed'
        _finding = classify('t::c', 'failed', raised(_err))
        assert (_finding.category, _finding.confidence) == (Category.ENVIRONMENT, Confidence.MEDIUM), _finding

    def test_an_error_the_server_answers_with_is_its_answer(self, shop, case):
        with pytest.raises(MCPError) as _e:
            shop.read_resource('shop://nothing/here')
        _err = _e.value
        assert type(_err) is MCPError and not isinstance(_err, (mcptest.McpTimeoutError, mcptest.McpServerGoneError))
        _ex = case.exchanges[-1]
        assert _ex['reason'] == 'error {}'.format(_err.code) and _ex['error'] == _err.message
        _finding = classify('t::c', 'failed', raised(_err))
        assert (_finding.category, _finding.confidence) == (Category.DEFECT, Confidence.MEDIUM), _finding
        assert 'MCP 服务返回了错误' in _finding.reason

    def test_what_the_server_says_does_not_make_its_answer_the_environments(self):
        for _said in ('upstream timed out', 'could not connect to the ledger'):
            assert classify('t::c', 'failed', raised(MCPError(-32603, _said))).category == Category.DEFECT
        # the SDK's own two errors for no answer, when a test drives the SDK itself
        for _none in ("Request 'tools/call' timed out", 'Connection closed'):
            _finding = classify('t::c', 'failed', raised(MCPError(-32001, _none)))
            assert (_finding.category, _finding.confidence) == (Category.ENVIRONMENT, Confidence.MEDIUM), _finding
            assert 'MCP 服务没有应答' in _finding.reason

    def test_the_fault_the_case_injected_is_named(self, case, monkeypatch, tmp_path):
        class _Nothing(faults.Backend):
            name = 'nothing'

            def where(self):
                return 'in-process'

            def apply(self, fault):
                pass

            def undo(self, fault):
                pass

            def clean(self):
                return []
        monkeypatch.setattr(faults, '_BACKENDS', dict(faults._BACKENDS))
        faults.register('nothing', _Nothing)
        monkeypatch.setattr(faults, '_settings', lambda: {'allowed': True, 'backends': ['nothing']})
        monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
        with mcptest.connect(SHOP, timeout=1.5) as _server:
            with faults.injected(faults.Fault('ledger', 'down', {}, backend='nothing')):
                with pytest.raises(mcptest.McpTimeoutError) as _e:
                    _server.call_tool('slow', {'seconds': 30})
        assert str(_e.value).endswith('({}: down(ledger))'.format(faults.INJECTED_MARKER))
        _finding = classify('t::c', 'failed', raised(_e.value), faults=case.faults)
        assert _finding.category == Category.INJECTED and 'MCP 服务没有按时应答' in _finding.reason, _finding


class TestNotStarted:

    def test_a_command_that_is_not_there(self, case):
        with pytest.raises(FileNotFoundError) as _e:
            with mcptest.connect(['no-such-server-ipandora', '--stdio']):
                pass
        assert isinstance(_e.value, cli.CommandNotFoundError)
        assert str(_e.value) == "MCP 服务没有启动：找不到可执行文件 'no-such-server-ipandora'（不在 PATH 里，或路径不对）"
        [_ex] = case.exchanges
        assert (_ex['url'], _ex['reason'], _ex['error']) == ('connect no-such-server-ipandora --stdio', 'not started', str(_e.value))
        _finding = classify('t::c', 'failed', raised(_e.value))
        assert (_finding.category, _finding.confidence) == (Category.ENVIRONMENT, Confidence.HIGH), _finding

    def test_a_server_that_exits_before_the_handshake(self, case):
        _dies = [sys.executable, '-c', 'import sys; print("config: no such file shop.toml", file=sys.stderr); sys.exit(2)']
        with pytest.raises(mcptest.McpNotStartedError) as _e:
            with mcptest.connect(_dies, timeout=20):
                pass
        assert str(_e.value) == ('MCP 服务没有起来：握手期间进程已退出（Connection closed）; '
                                 'stderr: 「config: no such file shop.toml」')
        assert case.exchanges[0]['reason'] == 'not started' and case.exchanges[0]['error'] == str(_e.value)
        assert case.exchanges[0]['stderr'] == 'config: no such file shop.toml\n'
        assert case.exchanges[1]['reason'] == 'closed'                  # the handshake request, never answered
        _finding = classify('t::c', 'failed', raised(_e.value))
        assert (_finding.category, _finding.confidence) == (Category.ENVIRONMENT, Confidence.MEDIUM), _finding
        assert 'MCP 服务没有起来' in _finding.reason and '标准错误' in _finding.reason

    def test_a_server_that_never_answers_the_handshake(self, case):
        _silent = [sys.executable, '-c', 'import time; time.sleep(60)']
        _started = time.monotonic()
        with pytest.raises(mcptest.McpNotStartedError) as _e:
            with mcptest.connect(_silent, timeout=1.5):
                pass
        assert time.monotonic() - _started < 20 and '握手期间在时限内没有应答' in str(_e.value)
        assert case.exchanges[1]['reason'] == 'timeout'


class TestJudgements:

    def test_a_tool_that_worked(self, shop):
        _r = shop.call_tool('add', {'a': 1, 'b': 2})
        assert plain(mcptest.tool_ok(_r)) == ('工具调用成功（没有报错）', True, 'isError = False', 'api',
                                              'tool result is not an error')
        assert plain(mcptest.tool_error(_r)) == ('工具报告了错误', False, 'isError = False', 'api',
                                                 'tool result is an error')
        assert plain(mcptest.text(_r) == '3') == ("text == '3'", True, "text = '3' (expected '3')", 'api', "text == '3'")
        assert plain(mcptest.structured(_r, 'result') == 3)[1:] == (True, 'result = 3 (expected 3)', 'api', 'result == 3')
        assert (mcptest.structured(_r) == {'result': 3}).claim == "structured content == {'result': 3}"
        assert mcptest.tool_ok(_r, name='n').name == 'n' and mcptest.tool_error(_r, name='n').name == 'n'
        assert (mcptest.text(_r, name='n') == 0).name == 'n' and (mcptest.structured(_r, 'result', name='n') == 0).name == 'n'

    def test_a_tool_that_reported_an_error(self, shop):
        _r = shop.call_tool('order', {'order_id': 'missing'})
        _ok = mcptest.tool_ok(_r)
        assert (_ok.ok, _ok.expr) == (False, 'isError = True: 「Error executing tool order」')
        assert mcptest.tool_error(_r).ok and mcptest.text(_r).contains('Error executing').ok
        _finding = classify('t::c', 'failed', failure(_ok))
        assert (_finding.category, _finding.confidence) == (Category.DEFECT, Confidence.HIGH), _finding
        # a tool that does not exist answers the same way: an error result, not an exception
        assert not mcptest.tool_ok(shop.call_tool('no_such_tool', {})).ok

    def test_a_dict_without_an_output_schema_is_read_from_its_text(self, shop):
        _r = shop.call_tool('order', {'order_id': 'A1'})
        assert _r.structured_content is None
        assert_all(mcptest.tool_ok(_r), mcptest.structured(_r, 'status') == 'PAID', mcptest.structured(_r, 'total') > 0,
                   mcptest.structured(_r, 'lines').each('qty') > 0, mcptest.structured(_r, 'lines.0.sku') == 'A')
        _missing = mcptest.structured(_r, 'refund.amount') == 1
        assert not _missing.ok and 'refund' in _missing.expr

    def test_nothing_structured_to_read(self, shop):
        _failed = shop.call_tool('order', {'order_id': 'missing'})       # an error: its text is the reason, in words
        _check = mcptest.structured(_failed, 'x') == 1
        assert plain(_check)[1:] == (False, 'the result has no structured content, and its text is not one block of JSON',
                                     'api', 'x == 1')

    def test_only_a_tool_result_is_judged(self):
        _not = 'not the result of a tool call (object)'
        assert plain(mcptest.tool_ok(object()))[1:3] == (False, _not) and plain(mcptest.tool_error(object()))[1:3] == (False, _not)
        assert plain(mcptest.text(object(), name='n') == '') == ('n', False, _not, 'api', "text == ''")
        assert plain(mcptest.structured(object(), 'a', name='n') == 1) == ('n', False, _not, 'api', 'a == 1')

    def test_only_text_blocks_are_text(self):
        from mcp import types
        _r = types.CallToolResult(content=[types.TextContent(type='text', text='one'),
                                           types.ImageContent(type='image', data='aGk=', mime_type='image/png'),
                                           types.TextContent(type='text', text='two')], is_error=True)
        assert mcptest.text(_r)._value == 'one\ntwo' and mcptest.tool_ok(_r).expr == 'isError = True: 「one | two」'
        assert not (mcptest.structured(_r) == 1).ok                     # two blocks: not one block of JSON


class TestContract:

    def test_the_server_lists_what_callers_use(self, shop, tools):
        _checks = assert_all(mcptest.offers(tools, 'add', 'order'), mcptest.offers(shop.list_prompts(), 'greet'),
                             mcptest.offers(shop.list_resource_templates(), 'shop://orders/{order_id}'))
        assert [plain(_c) for _c in _checks][0] == (
            '服务提供 tool add', True, 'add is among: add, crash, echo, order, slow', 'schema', 'offers tool add')
        assert [_c.claim for _c in _checks][2:] == ['offers prompt greet', 'offers resource template shop://orders/{order_id}']
        assert mcptest.offers(tools.tools, 'add')[0].ok                 # the list itself will do

    def test_a_tool_taken_away_is_a_contract_change(self, tools):
        _refund, _empty = mcptest.offers(tools, 'refund', '')
        assert plain(_refund) == ('服务提供 tool refund', False, 'refund is not among: add, crash, echo, order, slow',
                                  'schema', 'offers tool refund')
        assert not _empty.ok
        _finding = classify('t::c', 'failed', failure(_refund))
        assert (_finding.category, _finding.confidence) == (Category.CONTRACT, Confidence.HIGH), _finding
        _not = mcptest.offers(object(), 'add')[0]
        assert (_not.ok, _not.expr, _not.claim) == (False, 'not a list of tools, prompts or resources (object)', 'offers tool add')

    def test_a_call_written_down_is_still_valid(self, tools):
        _check = mcptest.accepts(tools, 'order', {'verbose': True, 'order_id': 'A1'})
        assert plain(_check) == ('工具 order 接受这组参数', True, 'valid', 'schema',
                                 'tool order accepts {"order_id": "A1", "verbose": true}')
        assert mcptest.accepts(tools, 'order', {'order_id': 'A1'}, name='n').name == 'n'

    def test_a_call_the_schema_no_longer_takes(self, tools):
        _check = mcptest.accepts(tools, 'add', {'a': 'x'})
        assert (_check.ok, _check.expr) == (False, "'b' is a required property; a: 'x' is not of type 'integer'")
        assert classify('t::c', 'failed', failure(_check)).category == Category.CONTRACT
        _gone = mcptest.accepts(tools, 'refund', {})
        assert (_gone.ok, _gone.expr) == (False, 'no tool refund among: add, crash, echo, order, slow')
        assert _gone.claim == 'tool refund accepts {}'

    def test_a_tool_without_a_usable_schema(self):
        from mcp import types
        _odd = [types.Tool(name='odd', input_schema={'type': 'no-such-type'})]
        assert 'not a valid schema' in mcptest.accepts(_odd, 'odd', {}).expr
        assert not mcptest.accepts(object(), 'add', {}).ok


class TestReport:

    @staticmethod
    def _steps(exchanges):
        import re
        from ipandora.core.report import to_html
        from ipandora.core.report.model import ReportCase, ReportData
        _html = to_html(ReportData(cases=[ReportCase(name='x', status='FAIL', exchanges=exchanges)]))
        return _html, re.findall(r'<details class="step"\s*(open)?>(.*?)</details>', _html, re.S)

    @staticmethod
    def _mcp(url, reason, error='', stderr='', result='{"isError": false}'):
        return {'method': 'MCP', 'url': url, 'protocol': 'mcp', 'status': 0, 'reason': reason, 'ms': 3,
                'request_headers': {'server': 'python shop.py'}, 'request_body': '{"name": "add"}',
                'response_headers': {}, 'response_body': result, 'stderr': stderr, 'error': error}

    def test_a_request_shows_its_outcome(self):
        _html, _steps = self._steps([
            self._mcp('connect python shop.py', 'OK', stderr='warn: <slow> start'), self._mcp('tools/call add', 'OK'),
            self._mcp('tools/call order', 'isError'), self._mcp('tools/call slow', 'timeout', error='MCP 服务在时限内没有应答', result=None),
            self._mcp('resources/read x', 'error -32602', error='Unknown resource')])
        assert 'MCP · 5 次请求' in _html
        assert [bool(_o) for _o, _ in _steps] == [False, False, True, True, True]
        assert 'code-n ok">OK<' in _steps[1][1] and 'code-n bad">isError<' in _steps[2][1]
        assert 'code-n bad">error -32602<' in _steps[4][1] and 'Unknown resource' in _steps[4][1]
        assert '服务的标准错误' in _steps[0][1] and 'warn: &lt;slow&gt; start' in _steps[0][1] and '服务的标准错误' not in _steps[1][1]
        assert all('复制为 curl' not in _b and '响应头' not in _b and 'server: python shop.py' in _b and '>参数<' in _b
                   and '>结果<' in _b for _, _b in _steps)


class TestAWholeRun:

    def test_cases_against_a_server(self, tmp_path):
        from ipandora.core.runner import run
        from ipandora.core.triage import triage
        _suite = tmp_path / 'suite'
        _suite.mkdir()
        (_suite / 'test_shop.py').write_text(textwrap.dedent('''
            import pytest
            from ipandora.core import mcptest
            from ipandora.core.assertion import assert_all

            SHOP = {shop!r}

            @pytest.fixture(scope='module')
            def shop():
                with mcptest.connect(SHOP, timeout=20) as server:
                    yield server

            def test_add(shop):
                assert_all(mcptest.tool_ok(shop.call_tool('add', {{'a': 1, 'b': 2}})))

            def test_missing(shop):
                assert_all(mcptest.tool_ok(shop.call_tool('order', {{'order_id': 'missing'}})))

            def test_contract(shop):
                assert_all(mcptest.offers(shop.list_tools(), 'add', 'refund'))

            def test_zz_crash(shop):
                shop.call_tool('crash', {{}})
        ''').format(shop=SHOP), encoding='utf-8')
        _result = run(str(_suite), persist=False, quiet=True, baseline='')
        _cases = {_c.nodeid.split('::')[-1]: _c for _c in _result.cases}
        assert [_cases[_n].outcome for _n in ('test_add', 'test_missing', 'test_contract', 'test_zz_crash')] == [
            'passed', 'failed', 'failed', 'failed']
        assert [_e['url'] for _e in _cases['test_missing'].exchanges] == ['tools/call order']
        assert _cases['test_missing'].exchanges[0]['reason'] == 'isError'
        _found = {_f.nodeid.split('::')[-1]: _f.category for _f in triage(_result).findings}
        assert _found == {'test_missing': Category.DEFECT, 'test_contract': Category.CONTRACT, 'test_zz_crash': Category.DEFECT}


class TestThisFrameworksOwnServer:
    """`ipandora mcp`, tested the way a user tests their server: started as a process, asked what it offers."""

    @pytest.fixture
    def ipandora(self, tmp_path_factory):
        _root = os.path.dirname(os.path.dirname(HERE))
        _env = {'PYTHONPATH': os.path.join(_root, 'src')}
        with mcptest.connect([sys.executable, '-m', 'ipandora.run', 'mcp'], env=_env,
                             cwd=tmp_path_factory.mktemp('project'), timeout=60) as _server:
            yield _server

    def test_the_four_tools_and_the_calls_agents_make(self, ipandora):
        _tools = ipandora.list_tools()
        assert_all(
            mcptest.offers(_tools, 'run_tests', 'explain_failure', 'list_runs', 'build_report'),
            mcptest.accepts(_tools, 'run_tests', {}),
            mcptest.accepts(_tools, 'run_tests', {'selector': 'tests/test_x.py', 'env': 'staging', 'workers': 4}),
            mcptest.accepts(_tools, 'explain_failure', {'run_id': 'r1'}),
            mcptest.accepts(_tools, 'list_runs', {'limit': 5}),
            mcptest.accepts(_tools, 'build_report', {'run_id': 'r1', 'directory': 'out'}),
        )
        # there is no tool that writes tests or accepts a baseline: those stay with people (decision 21)
        assert sorted(_t.name for _t in _tools.tools) == ['build_report', 'explain_failure', 'list_runs', 'run_tests']
        assert not mcptest.accepts(_tools, 'run_tests', {'workers': 'many'}).ok
        _runs = ipandora.call_tool('list_runs', {'limit': 3})
        assert_all(mcptest.tool_ok(_runs), mcptest.structured(_runs, 'runs').len() >= 0)


def free_port() -> int:
    import socket
    with socket.socket() as _s:
        # test-pattern ok: handed to the HTTP server the fixture starts, which binds it itself and listens on it
        _s.bind(('127.0.0.1', 0))
        return _s.getsockname()[1]


@pytest.fixture(scope='module')
def http_shop():
    """The same server over Streamable HTTP, as a process listening on 127.0.0.1."""
    import socket
    import subprocess
    _port = free_port()
    _process = subprocess.Popen(SHOP + ['--http', str(_port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        _deadline = time.monotonic() + 30
        while True:
            try:
                socket.create_connection(('127.0.0.1', _port), timeout=0.5).close()
                break
            except OSError:
                if time.monotonic() > _deadline or _process.poll() is not None:
                    pytest.skip('the HTTP server did not come up')
                time.sleep(0.1)
        yield 'http://127.0.0.1:{}/mcp'.format(_port)
    finally:
        _process.kill()
        _process.wait(timeout=10)


class TestWhatCR36Found:
    """docs/design/reviews/36-CR36.md: each of these failed before its fix."""

    def test_a_masked_value_that_json_escapes(self, case):
        _values = ['pa"ss\\word', 'line\nbreak']
        with mcptest.connect(SHOP, mask=_values, timeout=20) as _server:
            _result = _server.call_tool('echo', {'text': 'pa"ss\\word and line\nbreak'})
            assert 'pa"ss\\word and line\nbreak' in _result.content[0].text
        _call = next(_e for _e in case.exchanges if _e['url'] == 'tools/call echo')
        _recorded = _call['request_body'] + _call['response_body']
        assert not [_w for _w in ('pa\\"ss', 'ss\\\\word', 'line\\nbreak') if _w in _recorded], _recorded
        assert '"text": "{0} and {0}"'.format(MASK) in _call['request_body']

    def test_one_calls_timeout_is_not_anothers(self, case):
        import threading
        with mcptest.connect(SHOP, timeout=20) as _server:
            _other = {}

            def _slow():
                recorder.bind(case)
                _other['result'] = _server.call_tool('slow', {'seconds': 3})
            _thread = threading.Thread(target=_slow)
            _thread.start()
            time.sleep(0.5)
            with pytest.raises(mcptest.McpTimeoutError):
                _server.call_tool('slow', {'seconds': 30}, read_timeout_seconds=1)
            _thread.join(30)
        assert _other['result'].structured_content == {'result': 'done'}
        assert sorted(_e['reason'] for _e in case.exchanges if _e['url'] == 'tools/call slow') == ['OK', 'timeout']

    def test_what_the_server_wrote_during_a_call_is_on_that_call(self, shop):
        with mcptest.connect(SHOP, timeout=20) as _server:
            recorder.begin('first')
            _server.call_tool('add', {'a': 1, 'b': 1})
            _first = recorder.end('first')
            recorder.begin('later')
            _server.call_tool('order', {'order_id': 'missing'})
            with pytest.raises(mcptest.McpServerGoneError):
                _server.call_tool('crash', {})
            _later = recorder.end('later')
        _said = {_e['url']: _e['stderr'] for _e in _later.exchanges}
        # the case that crashed the server has what it wrote, though another case opened the session
        assert _said['tools/call crash'].endswith('fatal: out of cheese\n')
        assert 'no such order: missing' in _said['tools/call order'] and 'cheese' not in _said['tools/call order']
        assert next(_e for _e in _first.exchanges if _e['url'] == 'tools/call add')['stderr'] == ''

    def test_a_server_elsewhere_that_cannot_be_reached(self, case):
        _url = 'http://127.0.0.1:{}/mcp'.format(free_port())
        with pytest.raises(mcptest.McpNotStartedError) as _e:
            with mcptest.connect(_url, timeout=5):
                pass
        assert isinstance(_e.value, mcptest.McpUnreachableError)
        assert str(_e.value).startswith('连不上 MCP 服务 {}：ConnectError: '.format(_url))
        assert [(_x['url'], _x['reason']) for _x in case.exchanges][0] == ('connect ' + _url, 'not started')
        assert all(_x['reason'] for _x in case.exchanges), case.exchanges      # nothing left "unfinished"
        _finding = classify('t::c', 'failed', raised(_e.value))
        assert (_finding.category, _finding.confidence) == (Category.ENVIRONMENT, Confidence.HIGH), _finding
        assert '连不上' in _finding.reason

    def test_over_streamable_http(self, http_shop, case):
        with mcptest.connect(http_shop, timeout=20) as _server:
            _tools = _server.list_tools()
            _result = _server.call_tool('add', {'a': 20, 'b': 22})
            _failed = _server.call_tool('order', {'order_id': 'missing'})
            with pytest.raises(mcptest.McpTimeoutError):
                _server.call_tool('slow', {'seconds': 30}, read_timeout_seconds=1)
            assert _server.call_tool('add', {'a': 1, 'b': 1}).structured_content == {'result': 2}    # still there
        assert_all(mcptest.offers(_tools, 'add', 'order'), mcptest.tool_ok(_result),
                   mcptest.structured(_result, 'result') == 42, mcptest.tool_error(_failed))
        _shown = [(_e['url'], _e['reason']) for _e in case.exchanges]
        assert _shown[0] == ('connect ' + http_shop, 'OK') and case.exchanges[0]['stderr'] == ''
        assert ('tools/call add', 'OK') in _shown and ('tools/call order', 'isError') in _shown
        assert ('tools/call slow', 'timeout') in _shown
        assert case.exchanges[0]['request_headers'] == {'server': http_shop, 'timeout': '20s'}

    def test_credentials_in_a_url_are_not_shown(self, case):
        _url = 'http://deploy:hunter2@127.0.0.1:{}/mcp?token=abc123'.format(free_port())  # pragma: allowlist secret
        with pytest.raises(mcptest.McpNotStartedError) as _e:
            with mcptest.connect(_url, timeout=5):
                pass
        assert 'hunter2' not in str(_e.value) + str(case.exchanges) and 'abc123' not in str(_e.value) + str(case.exchanges)


class TestWhatCR38Found:
    """docs/design/reviews/38-CR38.md: failed before its fix."""

    def test_only_the_case_that_crashed_the_server_is_a_defect(self):
        with mcptest.connect(SHOP, timeout=20) as _server:
            recorder.begin('suite/test_shop.py::test_refund')
            with pytest.raises(mcptest.McpServerGoneError) as _first:
                _server.call_tool('crash', {})
            recorder.end('suite/test_shop.py::test_refund')
            recorder.begin('suite/test_shop.py::test_later')
            with pytest.raises(mcptest.McpServerGoneError) as _later:
                _server.call_tool('add', {'a': 1, 'b': 1})
            _evidence = recorder.end('suite/test_shop.py::test_later')
        assert str(_first.value).startswith('MCP 服务进程在调用期间退出：')
        assert str(_later.value).startswith(
            'MCP 服务已经不在了：它在用例 suite/test_shop.py::test_refund 里更早的一次调用中就已经退出; stderr: ')
        assert _later.value.code == -32000 and _later.value.stderr.endswith('fatal: out of cheese\n')
        # the call never became a request -- the connection was closed -- and is in the case's evidence all the same
        [_ex] = _evidence.exchanges
        assert (_ex['url'], _ex['reason'], _ex['error']) == ('call_tool add', 'not sent', str(_later.value))
        assert _ex['protocol'] == 'mcp' and _ex['request_headers'] == {'server': cli.shown_command(SHOP)}
        _found = [classify('t::c', 'failed', raised(_e.value)) for _e in (_first, _later)]
        assert [(_f.category, _f.confidence) for _f in _found] == [
            (Category.DEFECT, Confidence.HIGH), (Category.ENVIRONMENT, Confidence.HIGH)], _found
        assert '这条用例没有测到' in _found[1].reason and 'test_refund' in _found[1].reason

    def test_a_whole_run_counts_the_crash_once(self, tmp_path):
        from ipandora.core.runner import run
        from ipandora.core.triage import triage
        _suite = tmp_path / 'suite'
        _suite.mkdir()
        (_suite / 'test_shop.py').write_text(textwrap.dedent('''
            import pytest
            from ipandora.core import mcptest
            from ipandora.core.assertion import assert_all

            SHOP = {shop!r}

            @pytest.fixture(scope='module')
            def shop():
                with mcptest.connect(SHOP, timeout=20) as server:
                    yield server

            def test_1_crash(shop):
                shop.call_tool('crash', {{}})

            def test_2_add(shop):
                assert_all(mcptest.tool_ok(shop.call_tool('add', {{'a': 1, 'b': 2}})))

            def test_3_order(shop):
                assert_all(mcptest.tool_ok(shop.call_tool('order', {{'order_id': 'A1'}})))
        ''').format(shop=SHOP), encoding='utf-8')
        _result = run(str(_suite), persist=False, quiet=True, baseline='')
        _found = {_f.nodeid.split('::')[-1]: _f.category for _f in triage(_result).findings}
        assert _found == {'test_1_crash': Category.DEFECT, 'test_2_add': Category.ENVIRONMENT,
                          'test_3_order': Category.ENVIRONMENT}

    def test_a_connection_elsewhere_that_stays_closed(self):
        _session = mcptest.Session(None, None, mcptest.Recording(None, 'remote'), started=False)
        _session.translated(MCPError(-32000, 'Connection closed'))
        _again = _session.translated(MCPError(-32000, 'Connection closed'))
        assert str(_again) == 'MCP 服务已经不在了：它在更早的一次调用中就已经断开'
        assert classify('t::c', 'failed', raised(_again)).category == Category.ENVIRONMENT


class TestWhatIsRaisedInsideTheBlock:
    """
    What a test raises inside `with mcptest.connect(...)` comes out as itself. It came out of the
    SDK's task group wrapped in an exception group: a failed judgement read "+-----" in the report,
    and pytest.skip() was an error (found while building contract baselines, decision 27).
    """

    def test_a_failed_judgement(self):
        with pytest.raises(AssertionError) as _raised:
            with mcptest.connect(SHOP, timeout=20) as _server:
                assert_all(mcptest.tool_ok(_server.call_tool('echo', {'text': 'x'})),
                           mcptest.text(_server.call_tool('echo', {'text': 'x'})) == 'y')
        assert type(_raised.value) is AssertionError and '[FAIL]' in str(_raised.value)

    def test_a_skip(self):
        # pytest takes a group of skips for a skip, so pytest.raises cannot tell: the type itself is asserted
        _raised = None
        try:
            with mcptest.connect(SHOP, timeout=20):
                pytest.skip('no data for this case')
        except BaseException as exc:  # noqa: BLE001 -- whatever comes out is what is checked
            _raised = exc
        assert type(_raised) is pytest.skip.Exception, repr(_raised)

    def test_in_a_run_the_report_has_the_judgement(self, tmp_path):
        from ipandora.core.runner import run
        _suite = tmp_path / 'suite'
        _suite.mkdir()
        (_suite / 'test_shop.py').write_text(textwrap.dedent('''
            import pytest
            from ipandora.core import mcptest
            from ipandora.core.assertion import assert_all

            SHOP = {shop!r}

            def test_inside():
                with mcptest.connect(SHOP, timeout=20) as shop:
                    assert_all(mcptest.text(shop.call_tool('echo', {{'text': 'x'}})) == 'y')

            def test_skipped_inside():
                with mcptest.connect(SHOP, timeout=20):
                    pytest.skip('no data')
        ''').format(shop=SHOP), encoding='utf-8')
        _result = run(str(_suite), persist=False, quiet=True, baseline='')
        _by = {_c.nodeid.split('::')[-1]: _c for _c in _result.cases}
        assert _by['test_inside'].outcome == 'failed' and '[FAIL]' in _by['test_inside'].message
        assert _by['test_skipped_inside'].outcome == 'skipped'

