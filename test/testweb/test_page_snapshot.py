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
import time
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


def body(text):
    """
    A snapshot without its title and address lines. The address has the local
    server's port, a random number: "no 4111 anywhere in the snapshot" failed
    the day the port was 34111 (CR38).
    """
    return '\n'.join(_l for _l in text.splitlines() if not _l.startswith('# '))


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
        assert '4111' not in body(_text) and '123456' not in body(_text) and 'tok-abc123' not in _text
        # a field holding the very value of a secret one is hidden with it: the password typed in the wrong box
        assert '- textbox "Coupon": ' + MASK in _text
        # the same characters in the page's own words are the page's
        assert 'your password is not hunter2, is it' in _text and '- textbox "Email": ann@example.invalid' in _text
        with open(_shot['path'], encoding='utf-8') as _f:
            assert '4111' not in body(_f.read())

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

    def test_a_page_filled_in_place_is_kept_too(self, tmp_path):
        # CR76: set_content() leaves the address at about:blank, and the page was taken for an empty one
        [_case] = go(tmp_path, '''
            def test_filled(page, context):
                page.set_content('<h1>Checkout</h1><label>Card <input type="password" value="4111"></label>')
                context.new_page()                              # never given anything: still nothing to say of it
                assert False, 'look at the page'
        ''').cases
        _shots = snapshots(_case)
        assert len(_shots) == 1 and _shots[0]['group'] == 'about:blank', _shots
        assert '- heading "Checkout" [level=1]' in _shots[0]['text']
        assert '- textbox "Card": ' + MASK in _shots[0]['text'] and '4111' not in _shots[0]['text']

    def test_a_page_filled_in_place_with_a_dialog_open_does_not_hang_the_case(self, tmp_path, monkeypatch):
        # CR80: whether the page was empty was asked with page.evaluate(), which waits for ever on a page
        # a dialog is blocking: the failure hook never returned
        monkeypatch.setattr(web, 'SNAPSHOT_TIMEOUT', 700)
        _started = time.monotonic()
        [_case] = go(tmp_path, '''
            def test_blank_with_dialog(page):
                page.set_content('<h1>Checkout</h1>')
                page.on('dialog', lambda dialog: None)          # left open
                page.evaluate('setTimeout(() => alert(1), 0)')
                page.wait_for_timeout(300)
                assert False
        ''').cases
        assert _case.outcome == 'failed' and time.monotonic() - _started < 30
        _text = snapshots(_case)[0]['text']
        assert _text.startswith('# about:blank\n(no snapshot: ') and 'JavaScript 对话框' in _text, _text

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
        assert '4111 1111' not in _html and 'data:image/png;base64,' in _html      # next to the screenshot, not instead

    def test_explain_gives_an_agent_the_page(self, site, tmp_path, monkeypatch):
        site('checkout.html', CHECKOUT_PAGE)
        _result = go(tmp_path, CHECKOUT, persist=True)
        [_failure] = explain(_result.run_id)['failures']
        [_page] = _failure['pages']
        assert _page['url'] == site.url + '/checkout.html' and os.path.isfile(_page['file'])
        assert '- button "Pay 100.00" [disabled]' in _page['snapshot'] and '4111' not in body(_page['snapshot'])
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
            __module__ = 'playwright.sync_api._generated'
            __qualname__ = 'Page'

            def __init__(self, url, closed=False):
                self.url, self._closed = url, closed

            def goto(self, url):
                pass

            def is_closed(self):
                return self._closed

            def locator(self, selector):
                class _Html:
                    def evaluate(self, expression, timeout=None):
                        return False                    # an empty body
                return _Html()

        class _Context:
            __module__ = 'playwright.sync_api._generated'

            def __init__(self, pages):
                self.pages = pages

            def new_page(self):
                pass

        class _Browser:
            __module__ = 'playwright.sync_api._generated'

            def __init__(self, contexts):
                self.contexts = contexts

            def new_context(self):
                pass
        _Page.__name__, _Context.__name__, _Browser.__name__ = 'Page', 'BrowserContext', 'Browser'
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
        assert web.snapshot(_Page()) == '# http://x/a\n(no snapshot: Target page, context or browser has been closed)\n'


class TestWhatCR37Found:
    """docs/design/reviews/37-CR37.md: each of these failed before its fix."""

    def test_a_password_shown_as_text_and_fields_secret_by_name(self, site, tmp_path):
        # "show password" makes the field type=text; a CVV or a token field never was type=password
        site('account.html', '''
            <label>Password <input id="pw" name="password" type="text" value="hunter2"></label>
            <label>Answer <input name="secret_answer" value="blue-7"></label>
            <label>API token <input id="apiToken" value="tok-19"></label>
            <label>CVV <input name="cvv" value="417"></label>
            <label>Card <input name="card-number" value="4111-1111"></label>
            <label>Code <input name="otp" value="884422"></label>
            <label>Hint <textarea name="password_hint">my dog rex</textarea></label>
            <label>Search <input name="q" value="shoes"></label>
            <label>Shipping <input name="shipping" value="express"></label>
            <label>Opinion <input id="opinion" value="fine"></label>''')
        [_case] = go(tmp_path, '''
            import os

            def test_account(page):
                page.goto(os.environ['SITE'] + '/account.html')
                assert False
        ''').cases
        _text = snapshots(_case)[0]['text']
        assert not [_w for _w in ('hunter2', 'blue-7', 'tok-19', '417', '4111-1111', '884422', 'my dog rex')
                    if _w in body(_text)], _text
        # what is not secret is still there: "shipping" and "opinion" only contain the letters of "pin"
        assert '- textbox "Search": shoes' in _text and '- textbox "Shipping": express' in _text
        assert '- textbox "Opinion": fine' in _text

    def test_a_secret_value_the_snapshot_writes_with_other_spacing(self):
        # the snapshot trims a value and writes a tab as a space; the field's own value has them as typed
        _snap = '\n'.join(['- textbox "A": lead', '- textbox "B": trail', '- textbox "C": tab here', '- textbox "D": a  b'])
        _out = web.without_secrets(_snap, [' lead', 'trail ', 'tab\there', 'a  b']).splitlines()
        assert _out == ['- textbox "{}": {}'.format(_n, MASK) for _n in 'ABCD']

    def test_spacing_in_a_real_page(self, site, tmp_path):
        site('login.html', '<label>Password <input type="password" value="  my pass\tphrase "></label>')
        [_case] = go(tmp_path, '''
            import os

            def test_login(page):
                page.goto(os.environ['SITE'] + '/login.html')
                assert False
        ''').cases
        _text = snapshots(_case)[0]['text']
        assert 'phrase' not in _text and '- textbox "Password": ' + MASK in _text

    def test_a_page_with_a_dialog_open_says_what_may_be_in_the_way(self, site, tmp_path, monkeypatch):
        monkeypatch.setattr(web, 'SNAPSHOT_TIMEOUT', 700)
        site('pay.html', '<h1>Pay</h1><button>Go</button>')
        # The dialog is opened from a timer started by evaluate(), which has answered by then. Opened by
        # a click on the button it raced the click's own return: on a busy machine the dialog came
        # first, the click waited its 30 seconds, and what followed is TestWhatCR38Found's (CR38)
        [_case] = go(tmp_path, '''
            import os

            def test_pay(page):
                page.goto(os.environ['SITE'] + '/pay.html')
                page.on('dialog', lambda dialog: None)          # left open
                page.evaluate('setTimeout(() => alert(1), 0)')
                page.wait_for_timeout(300)
                assert False
        ''').cases
        _text = snapshots(_case)[0]['text']
        assert '(no snapshot: ' in _text and 'Timeout 700ms' in _text and 'JavaScript 对话框' in _text
        # one wait for the page, not one for each thing asked of it: the address is known without asking
        assert _text.startswith('# {}/pay.html\n(no snapshot: '.format(site.url)) and _text.count('Timeout') == 1

    def test_nothing_is_asked_of_a_page_without_a_time_limit(self):
        # page.title(), page.evaluate() and the like wait for ever on a page blocked by a dialog
        class _Locator:
            def __init__(self, calls):
                self.calls = calls

            def evaluate(self, expression, arg=None, timeout=None):
                self.calls.append(('evaluate', timeout))
                return {'title': 'T', 'secrets': ['pw']}

            def aria_snapshot(self, timeout=None):
                self.calls.append(('aria_snapshot', timeout))
                return '- textbox "P": pw'

        class _Frame:
            url = 'http://x/a'

            def __init__(self):
                self.calls = []

            def locator(self, selector):
                return _Locator(self.calls)

        class _Page:
            url = 'http://x/a'

            def __init__(self):
                self.main_frame = _Frame()
                self.frames = [self.main_frame]
        _page = _Page()                      # no title(), no evaluate(): asking for them would raise
        assert web.snapshot(_page) == '# T\n# http://x/a\n- textbox "P": ' + MASK + '\n'
        assert _page.main_frame.calls == [('evaluate', web.SNAPSHOT_TIMEOUT), ('aria_snapshot', web.SNAPSHOT_TIMEOUT)]


class TestWhatCR38Found:
    """docs/design/reviews/38-CR38.md: failed before its fix."""

    def test_a_fixture_that_is_not_playwrights_is_not_asked_anything(self):
        # an Appium driver's `contexts` is a property that asks the device; a mock answers yes to everything
        from unittest import mock
        _asked = []

        class _Driver:
            @property
            def contexts(self):
                _asked.append('contexts')
                raise RuntimeError('the session is gone')

            @property
            def pages(self):
                _asked.append('pages')
                return []

            def __getattr__(self, name):
                _asked.append(name)
                return lambda *args, **kwargs: None
        assert web.pages_of({'ios': _Driver(), 'client': mock.MagicMock(), 'n': 3}) == []
        assert _asked == []

    def test_the_real_objects_are_still_found(self, site, tmp_path):
        site('a.html', '<h1>A</h1>')
        [_case] = go(tmp_path, '''
            import os

            def test_a(page, context, browser):
                page.goto(os.environ['SITE'] + '/a.html')
                assert False
        ''').cases
        assert [_s['group'].rsplit('/', 1)[1] for _s in snapshots(_case)] == ['a.html']

    def test_an_action_on_a_page_with_a_dialog_left_open_fails_as_it_does_in_playwright(
            self, site, tmp_path, monkeypatch):
        # Before the fix this test did not end: looking the locator up before the click, and again to
        # diagnose the click that failed, called locator.count(), which has no time limit
        monkeypatch.setattr(web, 'COUNT_TIMEOUT', 500)
        monkeypatch.setattr(web, 'SNAPSHOT_TIMEOUT', 700)
        site('pay.html', '<h1>Pay</h1><button>Go</button>')
        _started = time.monotonic()
        [_case] = go(tmp_path, '''
            import os

            def test_pay(page):
                page.goto(os.environ['SITE'] + '/pay.html')
                page.on('dialog', lambda dialog: None)          # left open
                page.evaluate('setTimeout(() => alert(1), 0)')
                page.wait_for_timeout(300)
                page.get_by_role('button', name='Go').click(timeout=1500)
        ''').cases
        assert _case.outcome == 'failed' and 'Timeout 1500ms exceeded' in _case.message     # Playwright's own
        assert time.monotonic() - _started < 30
        assert _case.locator_failures == []              # nothing could be looked at: no verdict on the locator
        assert 'JavaScript 对话框' in snapshots(_case)[0]['text']

    def test_counting_is_limited_or_not_done_at_all(self):
        # no falling back to locator.count() for an object without Playwright's internals: that is the call that hangs
        class _Locator:
            asked = []

            def count(self):
                self.asked.append('count')
                return 1

            def aria_snapshot(self, timeout=None):
                self.asked.append('aria_snapshot')
                return '- button "Go"'
        assert web.identity_of(_Locator()) is None and _Locator.asked == []

    def test_the_limit_stands_on_two_private_names_of_playwright(self):
        # web.count() says why. The day an upgrade renames them, this says so before the locator tests do.
        # It did once: 1.65 renamed the module playwright._impl._locator to playwright._impl.locator --
        # this test's own import, not the two names web.count() uses, which are unchanged
        import importlib
        import inspect
        from playwright.sync_api import Locator
        _module = None
        for _name in ('playwright._impl.locator', 'playwright._impl._locator'):
            try:
                _module = importlib.import_module(_name)
                break
            except ImportError:
                continue
        assert _module is not None, "Playwright's implementation of Locator has moved again"
        assert callable(getattr(Locator, '_sync', None)) and inspect.iscoroutinefunction(_module.Locator.count)

    def test_a_nested_session_stands_on_a_private_name_of_playwright(self):
        # web.nested_session() sets Playwright's soft-assertion scope aside; were the module or the name
        # renamed, it would quietly do nothing and an inner run's first test fail "nested soft assertion scopes"
        from playwright._impl import _assertions
        assert hasattr(_assertions, '_soft_errors')

    def test_a_page_of_the_asynchronous_api_is_not_read(self):
        # its locator calls give coroutines: read as a page, each failing case left some never awaited
        _Page = type('Page', (), {'__module__': 'playwright.async_api._generated', 'url': 'http://x/a',
                                  'is_closed': lambda self: False})
        assert web.pages_of({'page': _Page()}) == []


class TestWithTheOtherEvidenceOfThisBatch:
    """
    A command, an MCP call and a page in one failing case. Each kind of
    evidence was built and tested on its own branch; the report template was
    changed on two of them, and nothing ran the three together (CR38).
    """

    def test_one_case_with_a_command_an_mcp_call_and_a_page(self, site, tmp_path, monkeypatch):
        pytest.importorskip('mcp')
        monkeypatch.setenv('SHOP', os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                                'testmcptest', 'shop_server.py'))
        site('a.html', '<h1>Order A1</h1><button>Refund</button>')
        _result = go(tmp_path, '''
            import os
            import sys

            from ipandora.core import cli, mcptest
            from ipandora.core.assertion import assert_all

            def test_refund(page):
                page.goto(os.environ['SITE'] + '/a.html')
                assert_all(cli.exit_ok(cli.run([sys.executable, '-c', 'print("from the command")'])))
                with mcptest.connect([sys.executable, os.environ['SHOP']], timeout=20) as shop:
                    assert_all(mcptest.tool_ok(shop.call_tool('add', {'a': 1, 'b': 2})))
                assert page.get_by_role('button', name='Refund').is_disabled()
        ''', persist=True)
        [_case] = _result.cases
        assert _case.outcome == 'failed'
        _by_protocol = {}
        for _ex in _case.exchanges:
            _by_protocol.setdefault(_ex['protocol'], []).append(_ex['url'])
        assert len(_by_protocol['cli']) == 1 and 'tools/call add' in _by_protocol['mcp']
        assert [_s['group'].rsplit('/', 1)[1] for _s in snapshots(_case)] == ['a.html']
        _html = to_html(build(_result))
        for _shown in ('标准输出', 'from the command', 'tools/call add', '<h5>参数</h5>',
                       '失败时页面上有什么（无障碍快照', '- button &#34;Refund&#34;'):
            assert _shown in _html, _shown
        [_failure] = explain(_result.run_id)['failures']
        assert '- button "Refund"' in _failure['pages'][0]['snapshot']
