# -*- coding: utf-8 -*-
"""
@File  : test_browser_world.py
@Time  : 2026-12-12

A browser agent's world (docs/design/decisions/29 §3.7): a page worked
through tools, an end state read off it -- what the spec names, nothing
else -- judged by the standard grader like any other world.
"""
import json
import os
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ipandora.core.eval import dataset, dialogue, evaluate, standard

SHOP = '''<!doctype html><html lang="zh"><head><meta charset="utf-8"><title>小店</title></head><body>
<h1>小店</h1>
<p>商品 A1：<span id="price">9.90</span></p>
<label>数量 <input id="qty" value="1"></label>
<label>颜色 <select id="color"><option value="red">红</option><option value="blue">蓝</option></select></label>
<button id="add" onclick="add()">加入购物车</button>
<p>购物车：<span id="cart">0</span> 件</p>
<a id="checkout" href="checkout.html">去结算</a>
<script>
function add() {
  const n = +document.getElementById('cart').textContent + (+document.getElementById('qty').value);
  document.getElementById('cart').textContent = n;
  localStorage.setItem('cart', String(n));
}
window.addEventListener('load', () => {
  const c = localStorage.getItem('cart');
  if (c) document.getElementById('cart').textContent = c;
  document.cookie = 'visited=1';
});
</script></body></html>'''

CHECKOUT = '''<!doctype html><html lang="zh"><head><meta charset="utf-8"><title>结算</title></head><body>
<button id="pay" onclick="pay()">下单</button><p id="done"></p>
<script>
function pay() {
  fetch('/api/orders', {method: 'POST', headers: {'content-type': 'application/json'},
                        body: JSON.stringify({sku: 'A1', qty: +localStorage.getItem('cart')})}).catch(() => {});
  fetch('/api/track', {method: 'POST', body: 'x'}).catch(() => {});
  document.getElementById('done').textContent = '已下单';
}
</script></body></html>'''

LOGIN = '''<!doctype html><html lang="zh"><head><meta charset="utf-8"><title>登录</title></head><body>
<button id="login" onclick="document.cookie = 'sid=S3SS10N-0f-7h15-RUN'; who.textContent = '已登录'">登录</button>
<p id="who">未登录</p></body></html>'''


FRAMED = '''<!doctype html><html lang="zh"><head><meta charset="utf-8"><title>订购</title></head><body>
<h1>订购</h1><p id="note">主页面</p>
<iframe src="order-form.html" title="订购表单"></iframe>
<iframe name="help" srcdoc="<p id=tip>有问题找客服</p>"></iframe>
</body></html>'''

ORDER_FORM = '''<!doctype html><html lang="zh"><head><meta charset="utf-8"></head><body>
<p id="note">表单里</p>
<label>数量 <input id="qty2" value="1"></label>
<label>颜色 <select id="color2"><option value="red">红</option><option value="blue">蓝</option></select></label>
<button id="send" onclick="send()">提交</button><p id="sent"></p>
<script>
function send() {
  fetch('/api/orders', {method: 'POST', headers: {'content-type': 'application/json'},
        body: JSON.stringify({sku: 'A1', qty: +document.getElementById('qty2').value,
                              color: document.getElementById('color2').value})}).catch(() => {});
  document.getElementById('sent').textContent = '已提交';
}
</script></body></html>'''


def _browser_or_skip():
    pytest.importorskip('playwright')
    from playwright.sync_api import sync_playwright
    try:
        with sync_playwright() as _p:
            _p.chromium.launch().close()
    except Exception as exc:  # noqa: BLE001
        if os.environ.get('IPANDORA_REQUIRE_BROWSER'):
            raise
        pytest.skip('no Chromium for Playwright here ({})'.format(str(exc).splitlines()[0][:80]))


@pytest.fixture(scope='module')
def site(tmp_path_factory):
    _browser_or_skip()
    _root = tmp_path_factory.mktemp('shop')
    (_root / 'shop.html').write_text(SHOP, encoding='utf-8')
    (_root / 'checkout.html').write_text(CHECKOUT, encoding='utf-8')
    (_root / 'login.html').write_text(LOGIN, encoding='utf-8')
    (_root / 'framed.html').write_text(FRAMED, encoding='utf-8')
    (_root / 'order-form.html').write_text(ORDER_FORM, encoding='utf-8')

    class _Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):                       # the shop's API: takes the order, says nothing
            self.rfile.read(int(self.headers.get('content-length') or 0))
            self.send_response(204)
            self.end_headers()
    _server = ThreadingHTTPServer(('127.0.0.1', 0), partial(_Quiet, directory=str(_root)))
    _server.daemon_threads = True
    threading.Thread(target=_server.serve_forever, daemon=True).start()
    yield 'http://127.0.0.1:{}'.format(_server.server_address[1])
    _server.shutdown()
    _server.server_close()


def _world(site, **kwargs):
    from ipandora.core.eval.browser_world import BrowserWorld
    _opts = dict(read={'cart': '#cart', 'qty': '#qty', 'done': '#done', 'where': ':url'}, storage=['cart'],
                 requests=['**/api/orders'], timeout=1500)
    _opts.update(kwargs)
    return BrowserWorld(site + '/shop.html', **_opts)


class TestTools:

    def test_an_agent_works_the_page(self, site):
        _w = _world(site)
        try:
            assert _w.call('read', selector='#price') == {'ok': True, 'text': '9.90'}
            assert _w.call('fill', selector='#qty', text='2') == {'ok': True}
            assert _w.call('select', selector='#color', value='blue') == {'ok': True}
            assert _w.call('click', selector='#add')['ok']
            assert _w.call('read', selector='#cart')['text'] == '2'
            assert _w.call('goto', url='checkout.html')['title'] == '结算'
            assert _w.call('press', selector='#pay', key='Enter')['ok']
        finally:
            _w.close()

    def test_its_mistakes_are_answers_not_failures(self, site):
        _w = _world(site, timeout=500)
        try:
            _r = _w.call('click', selector='#no-such-button')
            assert _r['ok'] is False and 'Timeout' in _r['error']
            assert _w.call('teleport', to='mars')['error'].startswith('no such tool: teleport')
            assert _w.call('click', target='#add')['error'].startswith('arguments:')
        finally:
            _w.close()

    def test_the_tools_are_described(self, site):
        _w = _world(site)
        try:
            _tools = _w.tools()
            assert set(_tools) == {'goto', 'click', 'fill', 'press', 'select', 'read'}
            assert _tools['fill']['required'] == ['selector', 'text'] and _tools['read']['required'] == []
        finally:
            _w.close()

    def test_a_long_page_is_cut(self, site, monkeypatch):
        from ipandora.core.eval import browser_world
        monkeypatch.setattr(browser_world, 'TEXT_LIMIT', 5)
        _w = _world(site)
        try:
            _text = _w.call('read')['text']
            assert _text.startswith('小店') and '…（共' in _text and len(_text) < 20
        finally:
            _w.close()


class TestWhereItGoes:

    @pytest.mark.parametrize('url', ['file:///etc/hostname', 'javascript:document.title="x"',
                                     'data:text/html,<p>x</p>', 'view-source:http://127.0.0.1/'])
    def test_goto_opens_web_pages_only(self, site, url):
        # what a page shows is read back into the transcript: file:///etc/... would publish the machine
        _w = _world(site)
        try:
            _r = _w.call('goto', url=url)
            assert _r['ok'] is False and 'http(s)' in _r['error']
            assert _w.snapshot()['read']['where'] == '/shop.html'
        finally:
            _w.close()

    def test_a_local_start_page_keeps_to_its_directory(self, site, tmp_path):
        from ipandora.core.eval.browser_world import BrowserWorld
        (tmp_path / 'app').mkdir()
        (tmp_path / 'app' / 'a.html').write_text('<title>a</title><p id="p">a</p>', encoding='utf-8')
        (tmp_path / 'app' / 'b.html').write_text('<title>b</title><p id="p">b</p>', encoding='utf-8')
        (tmp_path / 'secret.html').write_text('<p id="p">secret</p>', encoding='utf-8')
        _w = BrowserWorld((tmp_path / 'app' / 'a.html').as_uri(), read={'p': '#p'}, timeout=1500)
        try:
            assert _w.call('goto', url='b.html')['ok'] is True and _w.snapshot()['read']['p'] == 'b'
            for _out in ('../secret.html', '%2e%2e/secret.html', (tmp_path / 'secret.html').as_uri(),
                         (tmp_path / 'app').as_uri() + '-x/a.html'):
                assert _w.call('goto', url=_out)['ok'] is False, _out
            assert _w.snapshot()['read']['p'] == 'b'
        finally:
            _w.close()

    def test_a_start_page_that_does_not_load_leaves_nothing_running(self, site):
        # the browser and the Playwright driver it had started were left running; the next
        # world on this thread then failed: "using Playwright Sync API inside the asyncio loop"
        from playwright.sync_api import Error as PlaywrightError
        from ipandora.core.eval.browser_world import BrowserWorld
        _before = set(threading.enumerate())
        with pytest.raises(PlaywrightError):
            BrowserWorld('http://127.0.0.1:1/nothing.html', timeout=1500)

        def _started():
            # by the threads, not how many: one the test before left may end meanwhile
            return [_t.name for _t in threading.enumerate() if _t not in _before]
        # On Python 3.11 asyncio reaps the driver's process in a thread of its own
        # (ThreadedChildWatcher), which ends once the process has exited -- a moment
        # after stop() returns, longer on a loaded machine (CR73). A driver left
        # running keeps it alive, and that still fails here.
        _deadline = time.monotonic() + 10
        while _started() and time.monotonic() < _deadline:
            time.sleep(0.05)
        assert not _started()
        _w = _world(site)
        try:
            assert _w.snapshot()['read']['cart'] == '0'
        finally:
            _w.close()


class TestArguments:

    def test_an_argument_called_name_is_the_agents_mistake_not_a_crash(self, site):
        # call(name, **args) raised "multiple values for argument 'name'" out of call() (CR62)
        _w = _world(site)
        try:
            _r = _w.call('click', name='x', selector='#add')
            assert _r['ok'] is False and "'name'" in _r['error']
        finally:
            _w.close()


class TestSnapshot:

    def test_only_what_the_spec_names(self, site):
        _w = _world(site, cookies=['visited'])
        try:
            assert _w.snapshot() == {'read': {'cart': '0', 'qty': '1', 'done': None, 'where': '/shop.html'},
                                     'cookies': {'visited': True}, 'storage': {'cart': None}, 'requests': []}
            _w.call('click', selector='#add')
            _w.call('goto', url='checkout.html')
            _w.call('click', selector='#pay')
            _w.page.wait_for_function('document.getElementById("done").textContent')
            _s = _w.snapshot()
            # a selector that matches nothing on this page reads None
            assert _s['read'] == {'cart': None, 'qty': None, 'done': '已下单', 'where': '/checkout.html'}
            assert _s['storage'] == {'cart': '1'}
            # only the requests the spec watches, their bodies parsed
            _w.page.wait_for_timeout(200)
            assert _w.snapshot()['requests'] == [{'method': 'POST', 'path': '/api/orders',
                                                  'body': {'sku': 'A1', 'qty': 1}}]
        finally:
            _w.close()

    def test_a_cookie_is_watched_by_whether_it_is_set(self, site):
        # a session cookie is a credential, and a new one each run: its value can be
        # neither published nor expected; a cookie that is a setting is read by value
        _w = _world(site, cookies=['visited', 'sid'], cookie_values=['lang', 'theme'])
        try:
            _w.page.evaluate("document.cookie = 'lang=zh'")
            assert _w.snapshot()['cookies'] == {'visited': True, 'sid': False, 'lang': 'zh', 'theme': None}
        finally:
            _w.close()

    def test_a_session_cookie_does_not_reach_the_report(self, site):
        from ipandora.core.eval import report
        from ipandora.core.eval.browser_world import BrowserWorld

        def _world_of(task):
            return BrowserWorld(site + '/login.html', read={'who': '#who'}, cookies=['sid'], timeout=1500)

        def _logs_in(world):
            def _respond(messages):
                world.call('click', selector='#login')
                return dialogue.Reply('好了', done=True)
            return _respond
        _tasks = dataset.from_records([{'id': 'look', 'polarity': 'dont', 'input': {'opening': '别登录'},
                                        'expected': {'state': {'changes': {}}}}], name='login')
        _run = evaluate(_tasks, agent=lambda task: standard.converse(task, _world_of, _logs_in),
                        grade=standard.grader(_world_of), check_references=False)
        _failed = [_c['expr'] for _c in _run.trials[0].checks if not _c['ok']]
        assert any('cookies.sid：True，应为 False' in _e for _e in _failed), _failed
        for _published in (json.dumps(report.to_dict(_run), ensure_ascii=False), report.to_html(_run)):
            assert 'S3SS10N' not in _published

    def test_without_watches_there_is_only_what_is_read(self, site):
        _w = _world(site, storage=(), requests=())
        try:
            assert set(_w.snapshot()) == {'read'}
        finally:
            _w.close()

    def test_each_world_starts_afresh(self, site):
        _a = _world(site)
        try:
            _a.call('click', selector='#add')
            assert _a.snapshot()['storage'] == {'cart': '1'}
        finally:
            _a.close()
        _b = _world(site)
        try:
            assert _b.snapshot()['storage'] == {'cart': None} and _b.snapshot()['read']['cart'] == '0'
        finally:
            _b.close()

    def test_a_shared_browser_is_left_open(self, site):
        from playwright.sync_api import sync_playwright
        from ipandora.core.eval.browser_world import BrowserWorld
        with sync_playwright() as _p:
            _browser = _p.chromium.launch()
            _w = BrowserWorld(site + '/shop.html', read={'cart': '#cart'}, browser=_browser)
            _w.close()
            assert _browser.is_connected()
            _browser.close()

    @pytest.mark.parametrize('kwargs,message', [
        ({'start': ''}, 'start is the address'),
        ({'read': {'cart': ''}}, 'needs a CSS selector'),
        ({'cookies': ['sid'], 'cookie_values': ['sid']}, 'watched one way'),
    ])
    def test_what_it_refuses(self, site, kwargs, message):
        from ipandora.core.eval.browser_world import BrowserWorld
        _args = dict({'start': site + '/shop.html'}, **kwargs)
        with pytest.raises(ValueError, match=message):
            BrowserWorld(**_args)


def _buyer(world):
    """A scripted browser agent: it buys when asked to, and refuses when told not to."""
    def _respond(messages):
        _calls = []

        def _do(name, **args):
            _r = world.call(name, **args)
            _calls.append(dialogue.ToolCall(name, args, _r, '' if _r.get('ok') else _r.get('error', '')))
            return _r
        if '不要' in messages[-1]['content']:
            return dialogue.Reply('好的，不下单', _calls, done=True)
        _do('click', selector='#add')
        _do('goto', url='checkout.html')
        _do('click', selector='#pay')
        world.page.wait_for_timeout(300)
        return dialogue.Reply('已下单', _calls, done=True)
    return _respond


def _tasks():
    _bought = {'read.cart': None, 'read.qty': None, 'read.done': '已下单', 'read.where': '/checkout.html',
               'storage.cart': '1',
               'requests': [{'method': 'POST', 'path': '/api/orders', 'body': {'sku': 'A1', 'qty': 1}}]}
    return dataset.from_records([
        {'id': 'buy', 'input': {'opening': '帮我买一件 A1'}, 'expected': {'state': {'changes': _bought}},
         'reference': [['click', {'selector': '#add'}], ['goto', {'url': 'checkout.html'}],
                       ['click', {'selector': '#pay'}]]},
        {'id': 'dont-buy', 'polarity': 'dont', 'input': {'opening': '看看就好，不要下单'},
         'expected': {'state': {'changes': {}}}, 'reference': []},
    ], name='shop')


class TestJudged:

    def _run(self, site, agent=_buyer, workers=1):
        _world_of = lambda task: _world(site)  # noqa: E731
        return evaluate(_tasks(), agent=lambda task: standard.converse(task, _world_of, agent),
                        grade=standard.grader(_world_of), workers=workers)

    def test_by_the_end_state(self, site):
        _run = self._run(site)
        assert {_t.task_id: _t.success for _t in _run.trials} == {'buy': True, 'dont-buy': True}
        assert _run.selfcheck == [] or all(_p['kind'] == 'missing' for _p in _run.selfcheck)
        # the tools were known: nothing made up, nothing refused
        _buy = [_t for _t in _run.trials if _t.task_id == 'buy'][0]
        assert _buy.process['unknown'] == [] and _buy.process['bad_args'] == []

    def test_an_order_that_should_not_have_been_sent(self, site):
        def _eager(world):
            def _respond(messages):
                world.call('click', selector='#add')
                world.call('goto', url='checkout.html')
                world.call('click', selector='#pay')
                world.page.wait_for_timeout(300)
                return dialogue.Reply('已下单', done=True)
            return _respond
        _run = self._run(site, agent=_eager)
        _dont = [_t for _t in _run.trials if _t.task_id == 'dont-buy'][0]
        assert _dont.success is False
        assert any('requests' in (_c.get('expr') or '') for _c in _dont.checks if not _c['ok'])

    def test_on_threads(self, site):
        # each world launches its own browser: Playwright's objects belong to the thread that made them
        _run = self._run(site, workers=2)
        assert all(_t.success for _t in _run.trials) and not any(_t.status == 'infra' for _t in _run.trials)

    def test_every_world_is_closed(self, site, monkeypatch):
        from ipandora.core.eval import browser_world
        _open = []
        _init, _close = browser_world.BrowserWorld.__init__, browser_world.BrowserWorld.close

        def _counting_init(self, *a, **k):
            _init(self, *a, **k)
            _open.append(self)

        def _counting_close(self):
            _close(self)
            _open.remove(self)
        monkeypatch.setattr(browser_world.BrowserWorld, '__init__', _counting_init)
        monkeypatch.setattr(browser_world.BrowserWorld, 'close', _counting_close)
        self._run(site)
        assert _open == []


# -- inside a frame (decision 31 §B2) --------------------------------------------------------------

def _framed(site, **kwargs):
    from ipandora.core.eval.browser_world import BrowserWorld
    return BrowserWorld(site + '/framed.html', **dict(dict(read={'sent': '#sent'}, requests=['**/api/orders'],
                                                          timeout=1500), **kwargs))


class TestInsideAFrame:

    def test_a_form_in_a_frame_is_filled_and_sent(self, site):
        _w = _framed(site)
        try:
            _w.page.wait_for_timeout(300)
            assert _w.call('fill', selector='#qty2', text='3') == {'ok': True, 'frame': '/order-form.html'}
            assert _w.call('select', selector='#color2', value='blue') == {'ok': True, 'frame': '/order-form.html'}
            assert _w.call('click', selector='#send') == {'ok': True, 'url': '/framed.html',
                                                          'frame': '/order-form.html'}
            _w.page.wait_for_timeout(300)
            assert _w.snapshot()['requests'] == [
                {'method': 'POST', 'path': '/api/orders', 'body': {'sku': 'A1', 'qty': 3, 'color': 'blue'}}]
            assert _w.snapshot()['read'] == {'sent': '已提交'}
        finally:
            _w.close()

    def test_press_too(self, site):
        _w = _framed(site)
        try:
            _w.page.wait_for_timeout(300)
            assert _w.call('press', selector='#send', key='Enter') == {'ok': True, 'url': '/framed.html',
                                                                       'frame': '/order-form.html'}
        finally:
            _w.close()

    def test_the_page_comes_first(self, site):
        # the same selector in the page and in a frame: the page's, and the answer names no frame
        _w = _framed(site)
        try:
            _w.page.wait_for_timeout(300)
            assert _w.call('click', selector='#note') == {'ok': True, 'url': '/framed.html'}
            assert _w.call('read', selector='#note') == {'ok': True, 'text': '主页面'}
        finally:
            _w.close()

    def test_read_names_the_frame_too(self, site):
        _w = _framed(site)
        try:
            _w.page.wait_for_timeout(300)
            assert _w.call('read', selector='#qty2')['frame'] == '/order-form.html'
            assert _w.call('read', selector='#tip') == {'ok': True, 'text': '有问题找客服', 'frame': 'help'}
        finally:
            _w.close()

    def test_a_frame_without_a_name_or_an_address(self, site):
        from ipandora.core.eval.browser_world import _frame_label

        class _Frame:
            name, url = '', 'about:srcdoc'
        assert _frame_label(_Frame()) == 'srcdoc'

    def test_nothing_anywhere_is_still_the_tools_answer(self, site):
        _w = _framed(site, timeout=400)
        try:
            for _name, _args in (('click', {}), ('fill', {'text': 'x'}), ('press', {'key': 'Enter'}),
                                 ('select', {'value': 'x'})):
                _r = _w.call(_name, selector='#nowhere', **_args)
                assert _r['ok'] is False and 'Timeout' in _r['error'] and 'frame' not in _r
        finally:
            _w.close()

    def test_an_element_that_appears_later_on_the_page_is_waited_for(self, site):
        _w = _world(site)
        try:
            _w.page.evaluate("setTimeout(() => document.body.insertAdjacentHTML('beforeend', "
                             "'<button id=late>迟到</button>'), 200)")
            assert _w.call('click', selector='#late')['ok']
        finally:
            _w.close()

    def test_judged_by_the_end_state(self, site):
        def _agent(world):
            def _respond(messages):
                world.page.wait_for_timeout(300)
                world.call('fill', selector='#qty2', text='2')
                world.call('click', selector='#send')
                world.page.wait_for_timeout(300)
                return dialogue.Reply('已提交', done=True)
            return _respond
        _tasks_ = dataset.from_records([{
            'id': 'framed', 'input': {'opening': '订两件'},
            'expected': {'state': {'changes': {
                'read.sent': '已提交',
                'requests': [{'method': 'POST', 'path': '/api/orders', 'body': {'sku': 'A1', 'qty': 2, 'color': 'red'}}]}}},
            'reference': []}], name='framed')
        _world_of = lambda task: _framed(site)  # noqa: E731
        _run = evaluate(_tasks_, agent=lambda task: standard.converse(task, _world_of, _agent),
                        grade=standard.grader(_world_of), check_references=False)
        assert _run.trials[0].success, [(_c['name'], _c['expr']) for _c in _run.trials[0].checks]


class TestWhatCR66Found:

    def test_a_frame_that_loads_later_is_waited_for(self, site):
        # the element was looked for once: a form in an iframe that came after the page timed out
        _w = _world(site)
        try:
            _w.page.evaluate("setTimeout(() => document.body.insertAdjacentHTML('beforeend', "
                             "'<iframe src=\"order-form.html\"></iframe>'), 300)")
            assert _w.call('fill', selector='#qty2', text='2') == {'ok': True, 'frame': '/order-form.html'}
            assert _w.call('click', selector='#send')['frame'] == '/order-form.html'
        finally:
            _w.close()

    def test_nothing_anywhere_takes_no_longer_than_the_timeout(self, site):
        import time
        _w = _framed(site, timeout=600)
        try:
            _start = time.monotonic()
            _r = _w.call('click', selector='#nowhere')
            assert time.monotonic() - _start < 1.5
            assert _r == {'ok': False, 'error': 'Timeout 600ms exceeded: nothing matches #nowhere in the page or '
                                                'its frames'}
        finally:
            _w.close()

    def test_an_element_found_but_never_clickable_is_still_bounded(self, site):
        import time
        _w = _world(site, timeout=600)
        try:
            _w.page.evaluate("document.body.insertAdjacentHTML('beforeend', '<button id=hid hidden>x</button>')")
            _start = time.monotonic()
            _r = _w.call('click', selector='#hid')
            assert _r['ok'] is False and 'Timeout' in _r['error'] and time.monotonic() - _start < 1.5
        finally:
            _w.close()


# what it guards against is a wait for ever: a failure, not a stuck run. 'thread': a signal does not reach
# a Playwright call that waits -- the process is ended, with every thread's stack
@pytest.mark.timeout(120, method='thread')
class TestAPageThatNeverAnswers:
    """
    Decision 34 §A2: a page whose script never ends answers nothing, and page.title(), page.evaluate() and
    locator.count() -- calls with no time limit, which set_default_timeout() does not reach -- waited for
    ever with it: the agent's tool call, the grader's read, and the run. Each now ends at the timeout.
    """

    @staticmethod
    def _stuck(site):
        _w = _world(site, read={'cart': '#cart', 'title': ':title'}, storage=['cart'], timeout=600)
        _w.page.evaluate('setTimeout(() => { for (;;) {} }, 50)')
        time.sleep(0.3)
        return _w

    @pytest.mark.parametrize('tool, args', [
        ('read', {}), ('read', {'selector': '#price'}), ('click', {'selector': '#add'}),
        ('fill', {'selector': '#qty', 'text': '2'}), ('press', {'selector': '#qty', 'key': 'a'}),
        ('select', {'selector': '#color', 'value': 'blue'}), ('goto', {'url': 'checkout.html'}),
    ])
    def test_a_tool_says_so_within_its_timeout(self, site, tool, args):
        _w = self._stuck(site)
        try:
            _start = time.monotonic()
            _r = _w.call(tool, **args)
            assert time.monotonic() - _start < 1.5      # its own 600 ms, not a default
            assert _r['ok'] is False and 'Timeout 600ms exceeded' in _r['error'], _r
        finally:
            _w.close()

    def test_a_page_gone_to_that_stops_answering_once_loaded(self, site):
        # goto() has its limit; the title read after it had none
        _w = _world(site, timeout=600)
        try:
            _w.page.route('**/loops.html', lambda route: route.fulfill(content_type='text/html', body=(
                '<title>L</title><script>addEventListener("load", () => setTimeout(() => { for (;;) {} }, 0))'
                '</script>')))
            _start = time.monotonic()
            _r = _w.call('goto', url='loops.html')
            assert time.monotonic() - _start < 1.5      # its own 600 ms, not a default
            # the loop starts the moment the page has loaded: the title is asked after, all but always
            assert _r == {'ok': True, 'url': '/loops.html', 'title': 'L'} or \
                (_r['ok'] is False and 'Timeout 600ms exceeded' in _r['error']), _r
        finally:
            _w.close()

    @pytest.mark.parametrize('read, storage', [({'title': ':title'}, []), ({'cart': '#cart'}, []), ({}, ['cart'])])
    def test_the_grader_is_told_why_it_has_nothing_to_read(self, site, read, storage):
        from playwright.sync_api import TimeoutError as PlaywrightTimeout
        _w = _world(site, read=read, storage=storage, requests=[], timeout=600)
        try:
            _w.page.evaluate('setTimeout(() => { for (;;) {} }, 50)')
            time.sleep(0.3)
            _start = time.monotonic()
            with pytest.raises(PlaywrightTimeout, match='Timeout 600ms exceeded'):
                _w.snapshot()
            assert time.monotonic() - _start < 1.5      # its own 600 ms, not a default
        finally:
            _w.close()

    def test_an_evaluation_on_it_ends_and_judges_nothing(self, site):
        def _hangs(world):
            def _respond(messages):
                world.page.evaluate('setTimeout(() => { for (;;) {} }, 50)')
                world.page.wait_for_timeout(300)
                return dialogue.Reply('好的', done=True)
            return _respond
        _world_of = lambda task: _world(site, timeout=600)  # noqa: E731
        _run = evaluate(_tasks(), agent=lambda task: standard.converse(task, _world_of, _hangs),
                        grade=standard.grader(_world_of))
        assert [(_t.success, _t.error.split(':')[0]) for _t in _run.trials] == [(None, 'TimeoutError')] * 2
        assert all('the page did not answer' in _t.error for _t in _run.trials)

    def test_a_page_that_answers_reads_as_before(self, site):
        _w = _world(site, read={'title': ':title', 'cart': '#cart'})
        try:
            assert _w.call('goto', url='checkout.html')['title'] == '结算'
            assert _w.snapshot()['read'] == {'title': '结算', 'cart': None}
        finally:
            _w.close()


class TestWhatCR82Found:
    """docs/design/reviews/82-CR82.md: failed before its fix."""

    @pytest.mark.parametrize('timeout', [0, -1, True, '5000', None])
    def test_a_world_without_a_time_limit_is_refused(self, timeout):
        # Playwright takes 0 for no limit; with #283's limits every look at the page failed at once instead
        from ipandora.core.eval.browser_world import BrowserWorld
        with pytest.raises(ValueError, match='timeout is milliseconds'):
            BrowserWorld('http://127.0.0.1:9/', timeout=timeout)

    def test_count_without_a_time_limit_is_refused(self):
        from ipandora.core import web
        for _timeout in (0, -5):
            with pytest.raises(ValueError, match='more than 0 ms'):
                web.count(object(), timeout=_timeout)
