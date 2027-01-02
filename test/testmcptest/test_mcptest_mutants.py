# -*- coding: utf-8 -*-
"""
core/mcptest.py, read exactly and in process: what each judgement of a
tool's result says, the surface read from a server, what the evidence
records of each message, and what an error of the SDK's is taken for.
Written against the mutants that survived the protocols suite
(docs/design/decisions/34 §A3). No server is started: the SDK's own types
stand in for what one would answer.
"""
import json
from types import SimpleNamespace as NS

import pytest

pytest.importorskip('mcp')

import mcp_types as t  # noqa: E402
from mcp import MCPError  # noqa: E402

from ipandora.core import mcptest  # noqa: E402
from ipandora.core.assertion.check import Check, Source  # noqa: E402
from ipandora.core.evidence import recorder  # noqa: E402
from ipandora.core.report.redact import MASK  # noqa: E402


@pytest.fixture
def case():
    recorder.begin('test_mcptest_mutants::case')
    yield recorder.current()
    recorder.end('test_mcptest_mutants::case')


def result(*texts, is_error=False, structured=None):
    return t.CallToolResult(content=[t.TextContent(type='text', text=_t) for _t in texts], is_error=is_error,
                            structured_content=structured)


class TestToolResults:

    def test_ok(self):
        assert mcptest.tool_ok(result('fine')) == Check(
            name='工具调用成功（没有报错）', ok=True, expr='isError = False', src=Source.API,
            claim='tool result is not an error')

    def test_an_error_says_why_on_one_line(self):
        _c = mcptest.tool_ok(result('no such\n  order', 'A1', is_error=True), name='付款')
        assert (_c.name, _c.ok, _c.expr) == ('付款', False, 'isError = True: 「no such order | A1」')

    def test_a_long_reason_is_cut(self):
        assert mcptest.tool_ok(result('x' * 400, is_error=True)).expr == 'isError = True: 「' + 'x' * 300 + '…」'

    def test_not_a_result(self):
        assert mcptest.tool_ok({'a': 1}).expr == 'not the result of a tool call (dict)'
        assert not mcptest.tool_ok({'a': 1}).ok
        assert mcptest.tool_ok(NS(isError=False)).ok                          # the wire's name, too

    def test_an_error_expected(self):
        assert mcptest.tool_error(result('bad', is_error=True)) == Check(
            name='工具报告了错误', ok=True, expr='isError = True', src=Source.API, claim='tool result is an error')
        _c = mcptest.tool_error(result('fine'), name='n')
        assert (_c.name, _c.ok, _c.expr) == ('n', False, 'isError = False')
        assert mcptest.tool_error(7).expr == 'not the result of a tool call (int)'

    def test_text(self):
        _r = t.CallToolResult(content=[t.TextContent(type='text', text='a'),
                                       t.ImageContent(type='image', data='AA==', mime_type='image/png'),
                                       t.TextContent(type='text', text='b')])
        assert (mcptest.text(_r) == 'a\nb').ok
        _c = mcptest.text(_r, name='名') == 'x'
        assert (_c.name, _c.src) == ('名', Source.API)
        _missing = mcptest.text(None) == ''
        assert not _missing.ok and _missing.src == Source.API and 'not the result of a tool call (NoneType)' in _missing.expr

    def test_structured(self):
        _r = result('{}', structured={'order': {'status': 'PAID'}})
        assert (mcptest.structured(_r, 'order.status') == 'PAID').ok
        assert (mcptest.structured(_r) == {'order': {'status': 'PAID'}}).ok
        _c = mcptest.structured(_r, 'order.status', name='状态') == 'X'
        assert (_c.name, _c.src, _c.claim) == ('状态', Source.API, "order.status == 'X'")

    def test_structured_from_one_block_of_json(self):
        assert (mcptest.structured(result('{"a": [1, 2]}'), 'a[1]') == 2).ok

    @pytest.mark.parametrize('r, says', [
        (result('{"a": 1}', '{"b": 2}'), 'the result has no structured content, and its text is not one block of JSON'),
        (result('not json'), 'the result has no structured content, and its text is not one block of JSON'),
        (result(), 'the result has no structured content, and its text is not one block of JSON'),
        ('text', 'not the result of a tool call (str)'),
    ])
    def test_structured_when_there_is_none(self, r, says):
        _c = mcptest.structured(r, 'a') == 1
        assert not _c.ok and _c.src == Source.API and says in _c.expr

    def test_structured_by_the_wires_name(self):
        assert (mcptest.structured(NS(structuredContent={'a': 1}), 'a') == 1).ok


class TestListings:

    def tools(self, *names, schema=None):
        return t.ListToolsResult(tools=[t.Tool(name=_n, input_schema=schema or {'type': 'object'}) for _n in names])

    def test_what_a_server_offers(self):
        _checks = mcptest.offers(self.tools('add', 'pay'), 'pay', 'refund', '')
        assert _checks == [
            Check(name='服务提供 tool pay', ok=True, expr='pay is among: add, pay', src=Source.SCHEMA,
                  claim='offers tool pay'),
            Check(name='服务提供 tool refund', ok=False, expr='refund is not among: add, pay', src=Source.SCHEMA,
                  claim='offers tool refund'),
            Check(name='服务提供 tool ', ok=False, expr="'' is not among: add, pay", src=Source.SCHEMA,
                  claim='offers tool ')]

    def test_each_kind_of_listing(self):
        _prompts = t.ListPromptsResult(prompts=[t.Prompt(name='greet')])
        _resources = t.ListResourcesResult(resources=[t.Resource(name='r', uri='file:///a')])
        _templates = t.ListResourceTemplatesResult(resource_templates=[
            t.ResourceTemplate(name='o', uri_template='orders://{id}')])
        assert mcptest.offers(_prompts, 'greet')[0].name == '服务提供 prompt greet'
        assert mcptest.offers(_resources, 'file:///a')[0].ok
        assert mcptest.offers(_templates, 'orders://{id}')[0].name == '服务提供 resource template orders://{id}'
        assert mcptest.offers([t.Tool(name='add', input_schema={})], 'add')[0].ok
        assert mcptest.offers(t.ListToolsResult(tools=[]), 'x')[0].expr == 'x is not among: (none)'

    def test_not_a_listing(self):
        assert mcptest.offers({'tools': []}, 'x') == [Check(
            name='服务提供 tool x', ok=False, expr='not a list of tools, prompts or resources (dict)',
            src=Source.SCHEMA, claim='offers tool x')]

    def test_a_call_written_down(self):
        _schema = {'type': 'object', 'properties': {'id': {'type': 'string'}, 'n': {'type': 'integer'}},
                   'required': ['id']}
        _c = mcptest.accepts(self.tools('order', schema=_schema), 'order', {'id': 'A1', 'n': 2})
        assert _c == Check(name='工具 order 接受这组参数', ok=True, expr='valid', src=Source.SCHEMA,
                           claim='tool order accepts {"id": "A1", "n": 2}')
        _bad = mcptest.accepts(self.tools('order', schema=_schema), 'order', {'n': '二', 'z': {'中': 1}},
                               name='旧调用')
        assert (_bad.name, _bad.ok) == ('旧调用', False)
        assert _bad.expr == "'id' is a required property; n: '二' is not of type 'integer'"
        assert _bad.claim == 'tool order accepts {"n": "二", "z": {"中": 1}}'

    def test_at_most_five_reasons(self):
        _schema = {'type': 'object', 'properties': {_k: {'type': 'integer'} for _k in 'abcdefg'}}
        _c = mcptest.accepts(self.tools('t', schema=_schema), 't', {_k: 'x' for _k in 'gfedcba'})
        assert _c.expr.count(';') == 4 and _c.expr.startswith("a: 'x' is not of type 'integer'; b:")

    def test_a_call_that_cannot_be_judged(self):
        assert mcptest.accepts(self.tools('a'), 'b', {}).expr == 'no tool b among: a'
        assert mcptest.accepts(t.ListToolsResult(tools=[]), 'b', {}).expr == 'no tool b among: (none)'
        assert mcptest.accepts([NS(name='a', inputSchema=None)], 'a', {}).expr == 'tool a publishes no input schema'
        _broken = mcptest.accepts([NS(name='a', input_schema={'type': 'no such type'})], 'a', {})
        assert not _broken.ok and _broken.expr.startswith('the input schema of a is not a valid schema: ')
        assert "'no such type' is not valid under any of the given schemas" in _broken.expr
        assert all(_c.src == Source.SCHEMA and _c.claim == 'tool a accepts {}' for _c in (
            mcptest.accepts([NS(name='a', inputSchema=None)], 'a', {}), _broken))

    def test_every_page(self):
        _pages = {None: NS(tools=[1, 2], next_cursor='p2'), 'p2': NS(tools=None, next_cursor='p3'),
                  'p3': NS(tools=[3], next_cursor='')}
        _asked = []

        def _list(cursor=None):
            _asked.append(cursor)
            return _pages[cursor]
        assert mcptest._all_pages(_list, 'tools') == ([1, 2, 3], '')
        assert _asked == [None, 'p2', 'p3']

    def test_pages_that_never_end(self, monkeypatch):
        monkeypatch.setattr(mcptest, 'PAGES', 3)
        assert mcptest._all_pages(lambda cursor=None: NS(tools=[cursor], next_cursor='again'), 'tools') == (
            [None, 'again', 'again'], 'more than 3 pages of tools')

    def test_an_item_as_data(self):
        assert mcptest._dump(t.Tool(name='a', input_schema={'type': 'object'})) == {
            'name': 'a', 'inputSchema': {'type': 'object'}}
        assert mcptest._dump({'name': 'b'}) == {'name': 'b'}
        assert mcptest._dump(NS(name='c')) == {'name': 'c'}


class _Server:
    """A Session of the SDK's client, as surface() reads it."""

    def __init__(self, caps, **lists):
        self.client = NS(server_info=NS(name='shop'), server_capabilities=caps)
        self._lists = lists

    def __getattr__(self, name):
        _items = self._lists.get(name)
        if _items is None:
            raise AttributeError(name)
        return lambda cursor=None: _items


class TestSurface:

    def caps(self, **offered):
        return NS(**{_k: (object() if _k in offered else None) for _k in ('tools', 'prompts', 'resources')})

    def test_everything_offered(self):
        _server = _Server(
            self.caps(tools=1, prompts=1, resources=1),
            list_tools=t.ListToolsResult(tools=[
                t.Tool(name='add', description='adds', input_schema={'type': 'object'},
                       output_schema={'type': 'object', 'properties': {'r': {'type': 'integer'}}}),
                t.Tool(name='bare', input_schema={})]),
            list_prompts=t.ListPromptsResult(prompts=[t.Prompt(name='greet', description='hi', arguments=[
                t.PromptArgument(name='who', description='whom', required=True), t.PromptArgument(name='how')])]),
            list_resources=t.ListResourcesResult(resources=[
                t.Resource(name='r', uri='file:///a', description='a file', mime_type='text/plain')]),
            list_resource_templates=t.ListResourceTemplatesResult(resource_templates=[
                t.ResourceTemplate(name='o', uri_template='orders://{id}', description='an order',
                                   mime_type='application/json')]))
        _s = mcptest.surface(_server)
        assert (_s.kind, _s.name, _s.notes) == ('mcp', 'shop', [])
        assert _s.items == {
            'tool add': {'description': 'adds', 'input': {'type': 'object'},
                         'output': {'type': 'object', 'properties': {'r': {'type': 'integer'}}}},
            'tool bare': {'description': '', 'input': {}},
            'prompt greet': {'description': 'hi', 'arguments': {
                'who': {'required': True, 'description': 'whom'}, 'how': {'required': False, 'description': ''}}},
            'resource file:///a': {'description': 'a file', 'mime': 'text/plain'},
            'template orders://{id}': {'description': 'an order', 'mime': 'application/json'}}

    def test_what_is_not_offered_is_not_asked(self):
        _server = _Server(self.caps(tools=1), list_tools=t.ListToolsResult(tools=[t.Tool(name='a', input_schema={})]))
        assert sorted(mcptest.surface(_server, name='mine').items) == ['tool a']
        assert mcptest.surface(_server, name='mine').name == 'mine'

    def test_a_server_that_does_not_say_what_it_offers(self):
        _server = _Server(None, list_tools=NS(tools=[], next_cursor=None), list_prompts=NS(prompts=[]),
                          list_resources=NS(resources=[]), list_resource_templates=NS(resource_templates=[]))
        _server.client.server_info = None
        _s = mcptest.surface(_server)
        assert (_s.name, _s.items) == ('server', {})


class TestRecording:

    def request(self, id_, method='tools/call', **params):
        return {'jsonrpc': '2.0', 'id': id_, 'method': method, 'params': params}

    def test_a_request_and_its_answer(self, case):
        _r = mcptest.Recording(None, 'shop', mask='s3cret')
        _r.log = lambda since: ('x' * 30000 + 'END', 99) if since is not None else ('', 7)
        _r._sent(self.request(1, name='pay', arguments={'card': 's3cret'}, _meta={'progressToken': 1}))
        assert _r._open[1][3] == 7
        _r._received({'jsonrpc': '2.0', 'id': 1, 'result': {'content': [], 'isError': True, '_meta': {}}})
        _e = case.exchanges[-1]
        assert (_e['method'], _e['url'], _e['protocol'], _e['request_headers']) == (
            'MCP', 'tools/call pay', 'mcp', {'server': 'shop'})
        assert json.loads(_e['request_body']) == {'name': 'pay', 'arguments': {'card': MASK}}
        assert (_e['reason'], json.loads(_e['response_body'])) == ('isError', {'content': [], 'isError': True})
        assert _e['stderr'].startswith('x' * 100) and _e['ms'] >= 0 and _r._open == {}
        assert _r._wrote(0) == ('x' * 30000 + 'END')[-20000:]           # the end of it: where it says why

    def test_an_answer_that_is_an_error(self, case):
        _r = mcptest.Recording(None, mask=['tok'])
        _r._sent(self.request('a', method='resources/read', uri='orders://tok'))
        _r._received({'jsonrpc': '2.0', 'id': 'a', 'error': {'code': -32602, 'message': 'bad tok',
                                                              'data': {'which': 'tok'}}})
        _e = case.exchanges[-1]
        assert (_e['url'], _e['request_headers']) == ('resources/read orders://' + MASK, {})
        assert (_e['reason'], _e['error'], json.loads(_e['response_body'])) == (
            'error -32602', 'bad ' + MASK, {'which': MASK})
        assert _e['stderr'] == ''

    def test_a_request_about_nothing_in_particular(self, case):
        _r = mcptest.Recording(None)
        _r._sent(self.request(2, method='tools/list'))
        _r._received({'jsonrpc': '2.0', 'id': 2, 'result': {}})
        assert (case.exchanges[-1]['url'], case.exchanges[-1]['reason'], case.exchanges[-1]['request_body']) == (
            'tools/list', 'OK', None)

    def test_what_is_not_recorded(self, case):
        _r = mcptest.Recording(None)
        _r._sent({'jsonrpc': '2.0', 'method': 'notifications/initialized'})            # a notification
        _r._sent({'jsonrpc': '2.0', 'id': 9, 'result': {}})                             # an answer of ours
        _r._received(ValueError('the stream broke'))
        _r._received({'jsonrpc': '2.0', 'id': 5, 'method': 'roots/list'})              # the server asking
        _r._received({'jsonrpc': '2.0', 'id': 404, 'result': {}})                       # nothing waited for it
        assert case.exchanges == []

    def test_requests_left_waiting(self, case):
        _r = mcptest.Recording(None)
        for _id, _call in ((1, 11), (2, 12), (3, 11)):
            _token = mcptest._CALL.set(_call)                     # the call each request was sent for
            _r._sent(self.request(_id, name='t{}'.format(_id)))
            mcptest._CALL.reset(_token)
        assert _r.unanswered('timeout', 'no answer', call=11) == 2
        assert sorted(_r._open) == [2]
        assert [(_e['url'], _e.get('reason'), _e.get('error')) for _e in case.exchanges] == [
            ('tools/call t1', 'timeout', 'no answer'), ('tools/call t2', '', ''),
            ('tools/call t3', 'timeout', 'no answer')]
        assert _r.unanswered('closed', 'gone') == 1 and _r._open == {}
        assert _r.unanswered('closed', 'gone') == 0

    def test_a_call_never_sent(self, case):
        mcptest.Recording(None, 'shop', mask='k').unsent('call_tool k', 'closed before')
        assert case.exchanges[-1] == dict(case.exchanges[-1], method='MCP', url='call_tool ' + MASK, protocol='mcp',
                                          reason='not sent', request_headers={'server': 'shop'}, error='closed before')
        mcptest.Recording(None).unsent('list_tools', 'e')
        assert case.exchanges[-1]['request_headers'] == {}

    def test_what_the_server_wrote_when_there_is_no_log_or_it_fails(self):
        _r = mcptest.Recording(None)
        assert _r._wrote(0) == ''
        _r.log = lambda since: 1 / 0
        assert _r._wrote(0) == ''


class TestValues:

    def test_a_message_as_it_is_on_the_wire(self):
        _request = t.JSONRPCRequest(jsonrpc='2.0', id=1, method='ping', params=None)
        assert mcptest._plain(NS(message=NS(root=_request))) == {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'}
        assert mcptest._plain({'id': 1}) == {'id': 1}
        assert mcptest._plain('text') == {}

    def test_masked_everywhere(self):
        _value = {'k': 'a-s-b', 's': ['s', ('x s',)], 1: 's', 'n': 3}
        assert mcptest._masked(_value, ['s']) == {'k': 'a-{0}-b'.format(MASK), MASK: [MASK, ['x ' + MASK]],
                                                  1: MASK, 'n': 3}
        assert mcptest._masked(_value, []) is _value

    def test_json_of_a_value(self):
        assert mcptest._json(None) is None and mcptest._json({}) is None
        assert mcptest._json({'a': '中'}) == '{"a": "中"}' and mcptest._json([]) == '[]'
        assert mcptest._json({'a': {1, 2}}) == repr({'a': {1, 2}})
        assert mcptest._without_meta({'_meta': 1, 'a': 2}) == {'a': 2} and mcptest._without_meta([1]) == [1]

    def test_an_error_of_another_kind(self):
        _original = MCPError(-32001, 'late', {'d': 1})
        _err = mcptest._error(mcptest.McpTimeoutError, _original, 'MCP 服务在时限内没有应答')
        assert (type(_err), _err.code, _err.message, _err.data, _err.original) == (
            mcptest.McpTimeoutError, -32001, 'MCP 服务在时限内没有应答', {'d': 1}, _original)

    def test_held_and_unwrapped(self):
        _e = ValueError('x')
        _group = ExceptionGroup('g', [ExceptionGroup('h', [TypeError(), _e])])
        assert mcptest._holds(_group, _e) and not mcptest._holds(_group, ValueError('x'))
        assert mcptest._unwrapped(ExceptionGroup('g', [ExceptionGroup('h', [_e])])) is _e
        assert mcptest._unwrapped(_group) is _group.exceptions[0]          # one inside: unwrapped; two: not
        assert mcptest._unwrapped(_e) is _e


class TestTranslated:

    def session(self, tmp_path, started=True, written='Traceback\nKeyError: order\n'):
        _log = tmp_path / 'stderr.log'
        _log.write_text(written, encoding='utf-8')
        return mcptest.Session(None, None, mcptest.Recording(None, mask='order'), started, NS(name=str(_log)))

    def test_a_timeout(self, case, tmp_path):
        _err = self.session(tmp_path).translated(MCPError(t.REQUEST_TIMEOUT, 'Timed out'), call=3)
        assert isinstance(_err, mcptest.McpTimeoutError) and str(_err) == 'MCP 服务在时限内没有应答：Timed out'

    def test_the_server_gone_then_gone_before(self, case, tmp_path):
        _s = self.session(tmp_path)
        _first = _s.translated(MCPError(t.CONNECTION_CLOSED, 'Connection closed'))
        assert isinstance(_first, mcptest.McpServerGoneError) and _first.unsent is True
        assert str(_first) == 'MCP 服务进程在调用期间退出：Connection closed; stderr: 「Traceback | KeyError: {}」'.format(MASK)
        assert _first.stderr == 'Traceback\nKeyError: {}\n'.format(MASK)
        _then = _s.translated(MCPError(t.CONNECTION_CLOSED, 'Connection closed'))
        assert str(_then) == '{}：它在用例 test_mcptest_mutants::case 里更早的一次调用中就已经退出; stderr: ' \
                             '「Traceback | KeyError: {}」'.format(mcptest.GONE_BEFORE_MARKER, MASK)

    def test_a_connection_the_test_did_not_start(self, tmp_path):
        _s = self.session(tmp_path, started=False, written='')
        assert str(_s.translated(MCPError(t.CONNECTION_CLOSED, 'closed'))) == 'MCP 服务的连接在调用期间关闭：closed'
        assert str(_s.translated(MCPError(t.CONNECTION_CLOSED, 'closed'))) == \
            '{}：它在更早的一次调用中就已经断开'.format(mcptest.GONE_BEFORE_MARKER)

    def test_a_request_waiting_when_it_went(self, case, tmp_path):
        _s = self.session(tmp_path)
        _s._recording._sent({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'a'}})
        assert _s.translated(MCPError(t.CONNECTION_CLOSED, 'closed')).unsent is False

    def test_the_servers_own_answer(self, tmp_path):
        _err = MCPError(-32602, 'bad params')
        assert self.session(tmp_path).translated(_err) is _err

    def test_what_it_wrote(self, tmp_path):
        _s = self.session(tmp_path, written='abc order')
        assert _s._written(None) == ('', 9) and _s._written(4) == (MASK, 9) and _s._written(99) == ('', 9)
        assert _s.stderr() == 'abc ' + MASK
        assert mcptest.Session(None, None, mcptest.Recording(None), True)._written(0) == ('', 0)
        assert mcptest.Session(None, None, mcptest.Recording(None), True, NS(name=str(tmp_path / 'none'))
                               )._written(0) == ('', 0)


class TestWhatEachJudgementSaysExactly:

    def test_text_and_structured_when_there_is_nothing_to_read(self):
        assert (mcptest.text(None, name='名') == 'x') == Check(
            name='名', ok=False, expr='not the result of a tool call (NoneType)', src=Source.API,
            claim="text == 'x'")
        assert (mcptest.text(7) == '').expr == 'not the result of a tool call (int)'
        assert (mcptest.structured(7, name='名') == 1).name == '名'
        assert (mcptest.structured(7) == 1) == Check(
            name='structured content == 1', ok=False, expr='not the result of a tool call (int)',
            src=Source.API, claim='structured content == 1')
        assert (mcptest.structured(result('x'), 'a', name='名') == 1) == Check(
            name='名', ok=False, src=Source.API, claim='a == 1',
            expr='the result has no structured content, and its text is not one block of JSON')
        _gone = mcptest.structured(result(structured={'a': 1}), 'b') == 1
        assert (_gone.ok, _gone.src, _gone.claim) == (False, Source.API, 'b == 1') and "'b'" in _gone.expr

    def test_text_blocks_and_only_those(self):
        _r = NS(content=[NS(type='text', text='a'), NS(type='html', text='<b>'), NS(type='text'),
                         NS(type='text', text=None), NS(text='no type')])
        assert (mcptest.text(_r) == 'a').ok and (mcptest.text(_r, name='n') == 'a').name == 'n'
        assert (mcptest.text(_r) == 'b').claim == "text == 'b'"

    def test_a_call_written_down_exactly(self):
        import datetime
        _schema = {'type': 'object', 'properties': {_k: {'type': 'integer'} for _k in 'gfedcba'}}
        _tools = t.ListToolsResult(tools=[t.Tool(name='t', input_schema=_schema), t.Tool(name='s', input_schema={})])
        _c = mcptest.accepts(_tools, 't', {'g': 'x', 'b': datetime.date(2026, 12, 19), 'a': '中'})
        assert _c.claim == 'tool t accepts {"a": "中", "b": "2026-12-19", "g": "x"}'
        assert _c.expr.startswith("a: '中' is not of type 'integer'; b: ")
        assert mcptest.accepts(_tools, 'u', {}) == Check(
            name='工具 u 接受这组参数', ok=False, src=Source.SCHEMA, claim='tool u accepts {}', expr='no tool u among: s, t')
        assert mcptest.accepts([NS(name='a', inputSchema=None)], 'a', {}) == Check(
            name='工具 a 接受这组参数', ok=False, src=Source.SCHEMA, claim='tool a accepts {}',
            expr='tool a publishes no input schema')
        assert mcptest.accepts([NS(name='a', inputSchema={'type': 'object'})], 'a', {}).ok

    def test_a_nested_value_is_named_by_its_path(self):
        _schema = {'type': 'object', 'properties': {'a': {'type': 'object', 'properties': {'b': {'type': 'integer'}}}}}
        assert mcptest.accepts([NS(name='t', input_schema=_schema)], 't', {'a': {'b': 'x'}}).expr == \
            "a.b: 'x' is not of type 'integer'"

    def test_a_schema_that_cannot_be_used(self, monkeypatch):
        _broken = mcptest.accepts([NS(name='a', input_schema={'type': 'no such type'})], 'a', {})
        assert _broken == Check(name='工具 a 接受这组参数', ok=False, src=Source.SCHEMA, claim='tool a accepts {}',
                                expr=_broken.expr)
        import jsonschema

        def _fails(schema):
            raise RuntimeError('first line\nsecond line')
        monkeypatch.setattr(jsonschema.validators, 'validator_for', _fails)
        assert mcptest.accepts([NS(name='a', input_schema={})], 'a', {}).expr == \
            'the input schema of a is not a valid schema: first line'

    def test_without_jsonschema(self, monkeypatch):
        import sys
        monkeypatch.setitem(sys.modules, 'jsonschema', None)
        assert mcptest.accepts([NS(name='a', input_schema={})], 'a', {}) == Check(
            name='工具 a 接受这组参数', ok=False, src=Source.SCHEMA, claim='tool a accepts {}',
            expr='jsonschema is not installed (pip install jsonschema)')

    def test_items_with_no_name(self):
        assert mcptest.offers(NS(tools=[NS(description='no name')]), 'x')[0].expr == 'x is not among: (none)'
        assert mcptest.offers([NS()], 'x')[0] == Check(name='服务提供 tool x', ok=False, src=Source.SCHEMA,
                                                      claim='offers tool x', expr='x is not among: (none)')
        assert mcptest.offers(NS(resources=[NS(name='r')]), 'x')[0].expr == 'x is not among: (none)'


class TestSurfaceExactly:

    def test_items_with_nothing_but_what_they_are(self):
        _server = NS(server_info=NS(name=''), server_capabilities=None,
                     list_tools=lambda cursor=None: NS(tools=[{}], next_cursor=None),
                     list_prompts=lambda cursor=None: NS(prompts=[{'arguments': [{}]}]),
                     list_resources=lambda cursor=None: NS(resources=[{}]),
                     list_resource_templates=lambda cursor=None: NS(resource_templates=[{}]))
        _s = mcptest.surface(_server)
        assert (_s.name, _s.notes) == ('server', [])
        assert _s.items == {'tool ': {'description': '', 'input': {}},
                            'prompt ': {'description': '', 'arguments': {'': {'required': False, 'description': ''}}},
                            'resource ': {'description': '', 'mime': ''},
                            'template ': {'description': '', 'mime': ''}}

    def test_a_server_object_that_says_nothing_of_itself(self):
        _server = NS(list_tools=lambda cursor=None: NS(tools=[]), list_prompts=lambda cursor=None: NS(),
                     list_resources=lambda cursor=None: NS(resources=None),
                     list_resource_templates=lambda cursor=None: NS(resource_templates=[]))
        assert mcptest.surface(_server).to_dict() == {'kind': 'mcp', 'name': 'server', 'items': {}, 'notes': []}

    def test_only_what_is_offered_whatever_comes_first(self):
        _asked = []

        def _lister(name):
            return lambda cursor=None: _asked.append(name) or NS(**{name: []})
        _client = NS(server_info=None, server_capabilities=NS(prompts=object()))
        _server = NS(client=_client, list_tools=_lister('tools'), list_prompts=_lister('prompts'),
                     list_resources=_lister('resources'), list_resource_templates=_lister('resource_templates'))
        mcptest.surface(_server)
        assert _asked == ['prompts']
        _server.client = NS(server_info=None, server_capabilities=NS())
        _asked.clear()
        mcptest.surface(_server)
        assert _asked == []

    def test_pages_that_never_end_are_said(self, monkeypatch):
        monkeypatch.setattr(mcptest, 'PAGES', 2)
        _server = NS(server_info=None, server_capabilities=NS(tools=object(), prompts=None, resources=None),
                     list_tools=lambda cursor=None: NS(tools=[], next_cursor='more'))
        assert mcptest.surface(_server).notes == ['more than 2 pages of tools']

    def test_the_first_page_is_asked_without_a_cursor(self):
        def _list(**kwargs):
            assert kwargs in ({}, {'cursor': 'p2'}), kwargs
            return NS(tools=[1], next_cursor=None if kwargs else 'p2')
        assert mcptest._all_pages(_list, 'tools') == ([1, 1], '')
        assert mcptest._all_pages(lambda: NS(next_cursor=None), 'tools') == ([], '')


class TestRecordingExactly:

    def test_how_long_each_took(self, case, monkeypatch):
        # core/mcptest.py's own clock, not the time module's: what else reads time.perf_counter is left alone (CR83)
        _ticks = iter([10.0, 10.1234567, 20.0, 20.5123456, 30.0, 30.25])
        import time as _time
        monkeypatch.setattr(mcptest, 'time', NS(perf_counter=lambda: next(_ticks), monotonic=_time.monotonic))
        _r = mcptest.Recording(None)
        _r.log = lambda since: ('', 0) if since is None else ('wrote {}'.format(since), 5)
        _r._sent({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'a'}})
        _r._received({'jsonrpc': '2.0', 'id': 1, 'error': {'code': 1, 'message': None, 'data': None}})
        _r._sent({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': 'b'}})
        _r.unanswered('timeout', 'late')
        _r._sent({'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'c'}})
        _r._received({'jsonrpc': '2.0', 'id': 3, 'result': {'content': []}})
        assert [(_e['ms'], _e['stderr'], _e['error'], _e['response_body']) for _e in case.exchanges[:2]] == [
            (123.5, 'wrote 0', '', None), (512.3, 'wrote 0', 'late', None)]
        assert (case.exchanges[2]['ms'], case.exchanges[2]['reason']) == (250.0, 'OK')

    def test_an_answer_is_ours_only_if_it_is_not_a_request(self, case):
        # the server numbers its own requests: one may carry the id of a request of ours still waiting
        _r = mcptest.Recording(None)
        _r._sent({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'a'}})
        _r._received({'jsonrpc': '2.0', 'id': 1, 'method': 'roots/list'})
        assert sorted(_r._open) == [1] and case.exchanges[-1].get('reason', '') == ''

    def test_recorded_in_the_case_it_was_made_in(self):
        recorder.begin('t::made-in')
        _evidence = recorder.current()
        try:
            _r = mcptest.Recording(None)
        finally:
            recorder.end('t::made-in')
        _r._sent({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})               # outside any case now
        _r.unsent('call_tool', 'closed')
        assert [_e['url'] for _e in _evidence.exchanges] == ['tools/list', 'call_tool']

    def test_a_message_of_the_sdks_as_on_the_wire(self):
        _resource = t.Resource(name='r', uri='file:///a', mime_type='text/plain')
        assert mcptest._plain(NS(message=NS(root=_resource))) == {'name': 'r', 'uri': 'file:///a',
                                                                  'mimeType': 'text/plain'}


class TestTranslatedExactly:

    def session(self, tmp_path, started=True):
        _log = tmp_path / 'stderr.log'
        _log.write_bytes(b'bad \xff byte\n')
        return mcptest.Session(None, None, mcptest.Recording(None), started, NS(name=str(_log)))

    def test_the_requests_a_timeout_and_a_close_end(self, case, tmp_path):
        _s = self.session(tmp_path)
        for _id, _call in ((1, 3), (2, 4), (3, 3)):
            _token = mcptest._CALL.set(_call)
            _s._recording._sent({'jsonrpc': '2.0', 'id': _id, 'method': 'tools/call', 'params': {'name': str(_id)}})
            mcptest._CALL.reset(_token)
        _timeout = _s.translated(MCPError(t.REQUEST_TIMEOUT, 'Timed out'), call=3)
        assert [(_e.get('reason'), _e.get('error')) for _e in case.exchanges] == [
            ('timeout', str(_timeout)), ('', ''), ('timeout', str(_timeout))]
        _gone = _s.translated(MCPError(t.CONNECTION_CLOSED, 'closed'))
        assert (case.exchanges[1]['reason'], case.exchanges[1]['error']) == ('closed', str(_gone))
        assert _gone.unsent is False

    def test_what_it_wrote_that_is_not_utf8(self, tmp_path):
        assert self.session(tmp_path).stderr() == 'bad \ufffd byte\n'
