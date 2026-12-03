# -*- coding: utf-8 -*-
"""
@File  : test_page_snapshot.py
@Time  : 2026-12-03

What was on the page when a web case failed, as text (core/web.py,
docs/design/decisions/21 §4 item 5): an accessibility snapshot of each page
the case has open, kept as a file, quoted in the report and returned by
explain() -- without the values of password, card and one-time-code fields.

Pages are served by a local HTTP server; every suite runs through run().
"""
import os
import textwrap
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ipandora.core import web
from ipandora.core.report import build
from ipandora.core.report.redact import MASK
from ipandora.core.report.render import to_html
from ipandora.core.runner import explain, run

pytest.importorskip('playwright', reason='web tests need the `web` extra')
pytest.importorskip('pytest_playwright', reason='web tests need the `web` extra')


@pytest.fixture(scope='module', autouse=True)
def browser_available():
    from playwright.sync_api import sync_playwright
    try:
        with sync_playwright() as _p:
            _p.chromium.launch().close()
    except Exception as exc:  # noqa: BLE001
        _why = 'no browser for the locked Playwright: python -m playwright install chromium ({})'.format(
            str(exc).splitlines()[0][:120])
        if os.environ.get('IPANDORA_REQUIRE_BROWSER'):
            pytest.fail(_why)
        pytest.skip(_why)


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture
def site(tmp_path, monkeypatch):
    _root = tmp_path / 'www'
    _root.mkdir()
    _server = ThreadingHTTPServer(('127.0.0.1', 0), partial(_Quiet, directory=str(_root)))
    _server.daemon_threads = True
    threading.Thread(target=_server.serve_forever, daemon=True).start()
    _url = 'http://127.0.0.1:{}'.format(_server.server_address[1])
    monkeypatch.setenv('SITE', _url)

    def _page(name, body, title='Shop'):
        (_root / name).write_text('<!doctype html><html><head><meta charset="utf-8"><title>{}</title></head>'
                                  '<body>{}</body></html>'.format(title, body), encoding='utf-8')
    _page.url = _url
    yield _page
    _server.shutdown()
    _server.server_close()


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'no-conf'))
    monkeypatch.setenv('IPANDORA_RUNS_DIR', str(tmp_path / 'home' / 'runs'))
    monkeypatch.setenv(web.MEMORY_VAR, str(tmp_path / 'home' / 'locators.json'))


def go(tmp_path, body, **kwargs):
    _dir = tmp_path / 'suite'
    _dir.mkdir(exist_ok=True)
    (_dir / 'test_pages.py').write_text(textwrap.dedent(body), encoding='utf-8')
    kwargs.setdefault('persist', False)
    return run(str(_dir), quiet=True, baseline='', **kwargs)


CHECKOUT_PAGE = '''
    <h1>Checkout</h1>
    <nav><a href="/cart.html">Cart (2)</a></nav>
    <form>
      <label>Email <input type="email" value="ann@example.invalid"></label>
      <label>Password <input type="password" value="hunter2"></label>
      <label>Card <input autocomplete="cc-number" value="4111 1111 1111 1111"></label>
      <label>Code <input autocomplete="one-time-code" value="123456"></label>
      <label>Coupon <input name="coupon" value="hunter2"></label>
      <input type="hidden" name="csrf" value="tok-abc123">
      <button disabled>Pay 100.00</button>
    </form>
    <div role="alert">Payment service unavailable</div>
    <p>your password is not hunter2, is it</p>
'''

CHECKOUT = '''
    import os
    from playwright.sync_api import expect

    def test_pay(page):
        page.goto(os.environ['SITE'] + '/checkout.html')
        expect(page.get_by_role('button', name='Pay 100.00')).to_be_enabled(timeout=500)
'''


def snapshots(case):
    return [_a for _a in case.artifacts if _a['kind'] == 'a11y-snapshot']


class TestWhatIsKept:

    def test_a_failed_case_has_what_was_on_its_page(self, site, tmp_path):
        site('checkout.html', CHECKOUT_PAGE, title='Checkout – Shop')
        _result = go(tmp_path, CHECKOUT)
        [_case] = _result.cases
        assert _case.outcome == 'failed'
        [_shot] = snapshots(_case)
        assert _shot['group'] == site.url + '/checkout.html' and _shot['path'].endswith('-page1.aria.yaml')
        _text = _shot['text']
        assert _text.startswith('# Checkout – Shop\n# {}/checkout.html\n- heading "Checkout" [level=1]\n'.format(site.url))
        # why the case failed is there to read: the button is disabled, and the page says why
        assert '- button "Pay 100.00" [disabled]' in _text and '- alert: Payment service unavailable' in _text
        assert '- textbox "Email": ann@example.invalid' in _text and '- link "Cart (2)"' in _text
        with open(_shot['path'], encoding='utf-8') as _f:
            assert _f.read() == _text
        assert os.path.basename(os.path.dirname(_shot['path'])) == _result.run_id      # with the run's other files

    def test_the_values_of_secret_fields_are_not_kept(self, site, tmp_path):
        site('checkout.html', CHECKOUT_PAGE)
        [_shot] = snapshots(go(tmp_path, CHECKOUT).cases[0])
        _text = _shot['text']
        assert '- textbox "Password": ' + MASK in _text and '- textbox "Card": ' + MASK in _text  # pragma: allowlist secret
        assert '- textbox "Code": ' + MASK in _text
        assert '4111' not in _text and '123456' not in _text and 'tok-abc123' not in _text
        # a field holding the very value of a secret one is hidden with it: the password typed in the wrong box
        assert '- textbox "Coupon": ' + MASK in _text
        # the same characters in the page's own words are the page's
        assert 'your password is not hunter2, is it' in _text and '- textbox "Email": ann@example.invalid' in _text
        with open(_shot['path'], encoding='utf-8') as _f:
            assert '4111' not in _f.read()

    def test_a_passing_case_keeps_nothing(self, site, tmp_path):
        site('checkout.html', CHECKOUT_PAGE.replace('<button disabled>', '<button>'))
        [_case] = go(tmp_path, CHECKOUT).cases
        assert _case.outcome == 'passed' and _case.artifacts == []

    def test_a_case_without_a_page_keeps_nothing(self, tmp_path):
        [_case] = go(tmp_path, '''
            def test_plain():
                assert 1 == 2
        ''').cases
        assert _case.outcome == 'failed' and snapshots(_case) == []

    def test_every_page_the_case_has_open_and_what_is_in_a_frame(self, site, tmp_path):
        site('orders.html', '<h1>Orders</h1><iframe src="/help.html" title="help"></iframe>')
        site('help.html', '<h2>Help</h2><button>Call me</button>')
        site('admin.html', '<h1>Admin</h1><label>Key <input type="password" value="s3cr3t"></label>')
        [_case] = go(tmp_path, '''
            import os

            def test_two(page, context):
                page.goto(os.environ['SITE'] + '/orders.html')
                page.frame_locator('iframe').get_by_role('button', name='Call me').wait_for()
                other = context.new_page()
                other.goto(os.environ['SITE'] + '/admin.html')
                blank = context.new_page()                      # never navigated: nothing to say of it
                assert False, 'look at both pages'
        ''').cases
        _shots = snapshots(_case)
        assert [_s['group'].rsplit('/', 1)[1] for _s in _shots] == ['orders.html', 'admin.html']
        assert [_s['path'][-16:] for _s in _shots] == ['-page1.aria.yaml', '-page2.aria.yaml']
        _orders, _admin = _shots[0]['text'], _shots[1]['text']
        assert '- heading "Orders" [level=1]' in _orders
        assert '# frame {}/help.html\n- heading "Help" [level=2]\n- button "Call me"'.format(site.url) in _orders
        assert '- textbox "Key": ' + MASK in _admin and 's3cr3t' not in _admin

    def test_a_failure_in_a_fixture_with_the_page_open(self, site, tmp_path):
        site('login.html', '<h1>Sign in</h1><div role="alert">Too many attempts</div>')
        [_case] = go(tmp_path, '''
            import os
            import pytest

            @pytest.fixture
            def signed_in(page):
                page.goto(os.environ['SITE'] + '/login.html')
                raise RuntimeError('could not sign in')

            def test_orders(signed_in):
                pass
        ''').cases
        assert _case.outcome == 'error'
        assert '- alert: Too many attempts' in snapshots(_case)[0]['text']

    def test_a_long_page_is_quoted_up_to_a_length_and_kept_whole_in_the_file(self, site, tmp_path, monkeypatch):
        monkeypatch.setattr(web, 'SNAPSHOT_QUOTED', 400)
        site('list.html', '<h1>Orders</h1><ul>' + ''.join('<li>order {}</li>'.format(_i) for _i in range(200)) + '</ul>')
        [_case] = go(tmp_path, '''
            import os

            def test_list(page):
                page.goto(os.environ['SITE'] + '/list.html')
                assert False
        ''', workers=0).cases
        [_shot] = snapshots(_case)
        with open(_shot['path'], encoding='utf-8') as _f:
            _whole = _f.read()
        assert '- listitem: order 199' in _whole and len(_whole) > 3000
        assert len(_shot['text']) < 500 and _shot['text'].endswith('… (truncated, {} chars in the file)\n'.format(len(_whole)))
        assert _shot['text'].count('\n') >= 5 and '- listitem: order 0' in _shot['text']


class TestWhereItIsRead:

    def test_in_the_report(self, site, tmp_path):
        site('checkout.html', CHECKOUT_PAGE)
        _html = to_html(build(go(tmp_path, CHECKOUT)))
        assert '失败时页面上有什么（无障碍快照' in _html and '页面 {}/checkout.html'.format(site.url) in _html
        assert '- button &#34;Pay 100.00&#34; [disabled]' in _html and '- alert: Payment service unavailable' in _html
        assert '4111' not in _html and 'data:image/png;base64,' in _html           # next to the screenshot, not instead

    def test_explain_gives_an_agent_the_page(self, site, tmp_path, monkeypatch):
        site('checkout.html', CHECKOUT_PAGE)
        _result = go(tmp_path, CHECKOUT, persist=True)
        [_failure] = explain(_result.run_id)['failures']
        [_page] = _failure['pages']
        assert _page['url'] == site.url + '/checkout.html' and os.path.isfile(_page['file'])
        assert '- button "Pay 100.00" [disabled]' in _page['snapshot'] and '4111' not in _page['snapshot']
        # an API failure is as it was: no key that says nothing
        _plain = go(tmp_path, '''
            def test_plain():
                assert 1 == 2
        ''', persist=True)
        assert 'pages' not in explain(_plain.run_id)['failures'][0]

    def test_explain_gives_the_beginning_of_a_long_page(self, site, tmp_path, monkeypatch):
        from ipandora.core.runner import api
        monkeypatch.setattr(api, 'PAGE_SHOWN', 300)
        site('list.html', '<h1>Orders</h1><ul>' + ''.join('<li>order {}</li>'.format(_i) for _i in range(200)) + '</ul>')
        _result = go(tmp_path, '''
            import os

            def test_list(page):
                page.goto(os.environ['SITE'] + '/list.html')
                assert False
        ''', persist=True)
        _snapshot = explain(_result.run_id)['failures'][0]['pages'][0]['snapshot']
        assert len(_snapshot) < 400 and _snapshot.endswith('… (truncated; all of it is in the file)')
        assert '- heading "Orders" [level=1]' in _snapshot

    def test_four_workers_keep_the_same_snapshots(self, site, tmp_path):
        site('checkout.html', CHECKOUT_PAGE)
        _body = CHECKOUT + '''
    def test_pay_again(page):
        page.goto(os.environ['SITE'] + '/checkout.html')
        assert page.get_by_role('alert').count() == 0
'''
        _serial = go(tmp_path, _body)
        _parallel = go(tmp_path, _body, workers=4)

        def _texts(result):
            return sorted((_c.nodeid, [_s['text'] for _s in snapshots(_c)]) for _c in result.cases)
        assert _texts(_serial) == _texts(_parallel) and len(_texts(_serial)) == 2
        assert all(len(_t) == 1 for _, _t in _texts(_serial))


class TestTheParts:

    def test_only_a_fields_whole_value_is_replaced(self):
        _snap = '\n'.join(['- textbox "Password": hunter2', '  - textbox "PIN": "0042"', "- textbox 'It''s': 'a b'",
                           '- text: hunter2', '- textbox "Note": hunter2 is my password', '- combobox "Plan": gold',
                           '- button "hunter2"', '- textbox "Empty"'])
        _out = web.without_secrets(_snap, ['hunter2', '0042', 'gold', '', None]).splitlines()
        assert _out == ['- textbox "Password": ' + MASK, '  - textbox "PIN": ' + MASK, "- textbox 'It''s': 'a b'",  # pragma: allowlist secret
                        '- text: hunter2', '- textbox "Note": hunter2 is my password', '- combobox "Plan": ' + MASK,
                        '- button "hunter2"', '- textbox "Empty"']
        assert web.without_secrets(_snap, []) == _snap and web.without_secrets(_snap, None) == _snap

    def test_pages_are_found_among_the_fixtures_whatever_they_are_called(self):
        class _Page:
            def __init__(self, url, closed=False):
                self.url, self._closed = url, closed

            def goto(self, url):
                pass

            def is_closed(self):
                return self._closed

        class _Context:
            def __init__(self, pages):
                self.pages = pages

            def new_page(self):
                pass

        class _Browser:
            def __init__(self, contexts):
                self.contexts = contexts

            def new_context(self):
                pass
        _a, _b, _c = _Page('http://x/a'), _Page('http://x/b'), _Page('http://x/c')
        _closed, _blank = _Page('http://x/closed', closed=True), _Page('about:blank')
        assert web.pages_of({'buyer': _a, 'n': 3, 'name': 'x'}) == [_a]
        assert web.pages_of({'ctx': _Context([_a, _closed, _blank, _b])}) == [_a, _b]
        assert web.pages_of({'browser': _Browser([_Context([_a]), _Context([_b])]), 'page': _a, 'other': _c}) == [_a, _b, _c]
        assert web.pages_of({}) == [] and web.pages_of(None) == [] and web.pages_of({'x': object()}) == []
        _many = [_Page('http://x/{}'.format(_i)) for _i in range(9)]
        assert web.pages_of({'ctx': _Context(_many)}) == _many[:web.SNAPSHOT_PAGES] and web.SNAPSHOT_PAGES == 4

    def test_a_page_that_cannot_be_read_says_so(self):
        class _Frame:
            url = 'http://x/a'

            def locator(self, selector):
                raise RuntimeError('Target page, context or browser has been closed\nCall log: ...')

        class _Page:
            url = 'http://x/a'
            main_frame = _Frame()
            frames = [main_frame]

            def title(self):
                return 'A'
        assert web.snapshot(_Page()) == '# A\n# http://x/a\n(no snapshot: Target page, context or browser has been closed)\n'
