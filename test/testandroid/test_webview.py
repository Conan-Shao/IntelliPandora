# -*- coding: utf-8 -*-
"""
@File  : test_webview.py
@Time  : 2026-11-28

H5 inside an Android app (docs/design/decisions/14, M5d): Selenium's Chrome
driver attached through chromedriver to the app's WebView, and the evidence
and verdicts of core/android.py for what fails there. chromedriver is a
stand-in (fake_webview.py) whose only part not from Selenium is the answer to
each command.
"""
import textwrap

import pytest

pytest.importorskip('uiautomator2', reason='the `android` extra is not installed')
pytest.importorskip('selenium', reason='Selenium is not installed')

from selenium.common.exceptions import NoSuchElementException, WebDriverException  # noqa: E402
from selenium.webdriver.common.by import By  # noqa: E402

from ipandora.core import android  # noqa: E402
from ipandora.core.evidence import recorder  # noqa: E402
from ipandora.core.triage import classify  # noqa: E402

from test.testandroid import fake_webview  # noqa: E402
from test.testandroid.fake_device import PACKAGE, FakeDevice  # noqa: E402


@pytest.fixture
def on_device(monkeypatch, tmp_path):
    """A case in progress on the stand-in device, its evidence slot open, a WebView attached."""
    from ipandora.core.assertion.visual import ARTIFACTS_VAR
    monkeypatch.setenv(ARTIFACTS_VAR, str(tmp_path))
    assert android.install()
    _d = FakeDevice('emulator-5554')
    recorder.begin('t::case')
    _s = android.begin(_d, 'emulator-5554', PACKAGE, 't::case')
    monkeypatch.setattr(android, '_connect', lambda path, options: fake_webview.webview(options))
    _view = android.attach_webview(_s, '/opt/chromedriver', timeout=0)
    yield _view
    android.end()
    recorder.end('t::case')


class TestAttaching:

    def test_the_options_name_the_running_app(self):
        _caps = android.webview_options(PACKAGE, 'emulator-5554', PACKAGE + ':web').to_capabilities()
        assert _caps['goog:chromeOptions']['androidPackage'] == PACKAGE
        assert _caps['goog:chromeOptions']['androidUseRunningApp'] is True
        assert _caps['goog:chromeOptions']['androidDeviceSerial'] == 'emulator-5554'
        assert _caps['goog:chromeOptions']['androidProcess'] == PACKAGE + ':web'
        assert _caps['goog:loggingPrefs'] == {'browser': 'ALL'}
        _bare = android.webview_options(PACKAGE).to_capabilities()['goog:chromeOptions']
        assert 'androidDeviceSerial' not in _bare and 'androidProcess' not in _bare

    def test_it_waits_for_the_webview_to_come_up(self, monkeypatch):
        _tries = []

        def connect(path, options):
            _tries.append(path)
            if len(_tries) < 3:
                raise WebDriverException('unknown error: Failed to get sockets matching: @webview_devtools_remote_.*')
            return fake_webview.webview(options)
        monkeypatch.setattr(android, '_connect', connect)
        _slept = []
        monkeypatch.setattr(android.time, 'sleep', _slept.append)
        _s = android.Session(device=FakeDevice('emulator-5554'), serial='emulator-5554', package=PACKAGE)
        _view = android.attach_webview(_s, '/opt/chromedriver', timeout=30, process=PACKAGE + ':web')
        assert _tries == ['/opt/chromedriver'] * 3 and _s.web == [_view] and _slept == [1, 1]
        _chrome = _view.options.to_capabilities()['goog:chromeOptions']
        assert (_chrome['androidPackage'], _chrome['androidDeviceSerial'], _chrome['androidProcess']) == (
            PACKAGE, 'emulator-5554', PACKAGE + ':web')

    def test_no_webview_in_time_says_why(self, monkeypatch):
        def connect(path, options):
            raise WebDriverException('unknown error: Failed to get sockets matching: @webview_devtools_remote_.*')
        monkeypatch.setattr(android, '_connect', connect)
        _s = android.Session(device=FakeDevice('emulator-5554'), serial='emulator-5554', package=PACKAGE)
        with pytest.raises(RuntimeError) as _e:
            android.attach_webview(_s, '/opt/chromedriver', timeout=0)
        assert str(_e.value).startswith('no WebView of {} to attach to in 0s (is it on screen, and debuggable?)'.format(
            PACKAGE)) and 'webview_devtools_remote' in str(_e.value)
        assert _s.web == []
        with pytest.raises(ValueError, match='android.package'):
            android.attach_webview(android.Session(device=None, serial='x'), '/opt/chromedriver', timeout=0)

    @pytest.mark.parametrize('error, says', [
        (WebDriverException('session not created: This version of ChromeDriver only supports Chrome version 120\n'
                            'Current browser version is 118.0.5993.80'), 'does not match the WebView'),
        (None, 'could not be started'),
    ])
    def test_a_chromedriver_that_cannot_work_fails_at_once(self, monkeypatch, error, says):
        # CR32: every WebDriverException was taken for "no WebView yet": a chromedriver of the wrong
        # version waited the whole timeout on every case, and the message said to check the screen
        from selenium.common.exceptions import NoSuchDriverException
        _tries = []

        def connect(path, options):
            _tries.append(path)
            raise error or NoSuchDriverException('Unable to obtain driver for chrome')
        monkeypatch.setattr(android, '_connect', connect)
        monkeypatch.setattr(android.time, 'sleep', lambda s: pytest.fail('waited'))
        _s = android.Session(device=FakeDevice('emulator-5554'), serial='emulator-5554', package=PACKAGE)
        with pytest.raises(RuntimeError) as _e:
            android.attach_webview(_s, '/opt/chromedriver', timeout=30)
        assert _tries == ['/opt/chromedriver'] and says in str(_e.value) and '/opt/chromedriver' in str(_e.value)

    def test_only_the_webview_drivers_are_watched(self):
        from selenium.webdriver import Chrome
        assert issubclass(android.webview_class(), Chrome)
        assert android.webview_class().find_element is not Chrome.find_element
        assert 'find_element' not in vars(Chrome)        # Selenium's own class is left as it is

    @pytest.mark.parametrize('by, value, names', [
        (By.CSS_SELECTOR, 'button[aria-label="Pay"].primary', ['Pay']),
        (By.CSS_SELECTOR, '#pay-now > span', ['pay-now']),
        (By.ID, 'pay-now', ['pay-now']),
        (By.NAME, 'coupon', ['coupon']),
        (By.LINK_TEXT, 'Refund', ['Refund']),
        (By.PARTIAL_LINK_TEXT, 'Refu', ['Refu']),
        (By.XPATH, '//button[text()="Pay now"]', ['Pay now']),
        (By.TAG_NAME, 'button', []),
        (By.ID, None, []),
        (By.CSS_SELECTOR, '', []),
    ])
    def test_what_a_lookup_calls_the_element(self, by, value, names):
        assert android.web_names(by, value) == names


class TestTheEvidence:

    def test_a_lookup_that_raised_is_looked_for_in_the_page(self, on_device, tmp_path):
        with pytest.raises(NoSuchElementException):
            on_device.find_element(By.CSS_SELECTOR, 'button[aria-label="Pay"].primary')
        _out = android.keep_evidence('t::case', lookup_failed=True)
        _f, = recorder.current().locator_failures
        assert (_f['verdict'], _f['context'], _f['platform'], _f['identity'], _f['found']) == (
            'stale_selector', 'web', 'android', {'role': 'button', 'name': 'Pay'}, 1)
        assert _f['selector'] == 'css selector=button[aria-label="Pay"].primary'
        _finding = classify('t', 'failed', 'NoSuchElementException', locator_failures=[_f])
        assert (_finding.category, _finding.confidence) == ('harness', 'medium')
        assert '当时 App 内网页的 HTML 里有同名元素 button "Pay"' in _finding.reason
        _kinds = {_a['kind']: _a for _a in _out}
        assert _kinds['webview']['group'] == 'webview' and _kinds['webview']['path'].endswith('-webview.html')
        assert _kinds['webview']['path'].startswith(str(tmp_path) + '/t_case-')
        _c = _kinds['console-log']
        assert _c['group'] == 'webview' and _c['path'] == _kinds['webview']['path'][:-len('.html')] + '.console.log'
        with open(_c['path'], encoding='utf-8') as _f3:
            assert _f3.read() == _c['text'] + '\n'
        with open(_kinds['webview']['path'], encoding='utf-8') as _f2:
            assert 'pay-now' in _f2.read()
        _console = _kinds['console-log']['text'].splitlines()
        assert _console[0].startswith('[info] http://127.0.0.1:8000/cart 10:2 "cart loaded"')
        assert _console[1].startswith('[error] http://127.0.0.1:8000/cart 42:7 Uncaught TypeError')
        assert 'abc123secret' not in _kinds['console-log']['text']           # redacted

    def test_an_element_gone_from_the_page(self, on_device):
        with pytest.raises(NoSuchElementException):
            on_device.find_element(By.LINK_TEXT, 'Refund')
        android.keep_evidence('t::case', lookup_failed=True)
        _f, = recorder.current().locator_failures
        assert (_f['verdict'], _f['names'], _f['asserted']) == ('unknown', ['Refund'], False)

    def test_an_assert_naming_a_lookup(self, on_device):
        assert not on_device.find_elements(By.CSS_SELECTOR, 'input[name="coupon"].big')
        assert not on_device.find_elements(By.LINK_TEXT, 'Allow')                # an optional dialog, not named
        android.keep_evidence('t::case', failure='assert []\n +  where [] = find_elements('
                                                 '\'css selector\', \'input[name="coupon"].big\')')
        _f, = recorder.current().locator_failures
        assert (_f['verdict'], _f['names'], _f['asserted']) == ('stale_selector', ['coupon'], True)

    def test_an_assert_naming_a_link_in_single_quotes(self, on_device):
        assert not on_device.find_elements(By.LINK_TEXT, 'Checkout')
        assert not on_device.find_elements(By.LINK_TEXT, 'Allow')
        android.keep_evidence('t::case', failure="assert []\n +  where [] = find_elements('link text', 'Checkout')")
        _f, = recorder.current().locator_failures
        assert (_f['verdict'], _f['names'], _f['asserted']) == ('stale_selector', ['Checkout'], True)

    def test_a_failure_that_is_not_about_a_lookup(self, on_device):
        assert not on_device.find_elements(By.LINK_TEXT, 'Allow')
        _out = android.keep_evidence('t::case', failure='assert 2 == 3')
        assert recorder.current().locator_failures == []
        assert {_a['kind'] for _a in _out} >= {'webview', 'console-log'}       # the page is kept all the same

    def test_a_page_that_cannot_be_read(self, on_device):
        from selenium.webdriver.remote.command import Command
        with pytest.raises(NoSuchElementException):
            on_device.find_element(By.CSS_SELECTOR, '#refund')
        on_device.broken.add(Command.GET_PAGE_SOURCE)
        _out = android.keep_evidence('t::case', lookup_failed=True)
        _f, = recorder.current().locator_failures
        assert (_f['verdict'], _f['unchecked']) == ('unknown', True)
        assert 'webview' not in {_a['kind'] for _a in _out}
        assert '没能取到网页的 HTML' in classify('t', 'failed', 'x', locator_failures=[_f]).reason

    def test_each_lookup_is_judged_in_its_own_webview(self, on_device, monkeypatch):
        # the second WebView (another screen) does not have the coupon field; the first does
        _second = android.attach_webview(android.current(), '/opt/chromedriver', timeout=0)
        _second.html = '<html><body><p>Thanks</p></body></html>'
        assert not on_device.find_elements(By.CSS_SELECTOR, 'input[name="coupon"].big')
        _out = android.keep_evidence('t::case', failure='"coupon"')
        _f, = recorder.current().locator_failures
        assert _f['verdict'] == 'stale_selector'
        assert sorted(_a['group'] for _a in _out if _a['kind'] == 'webview') == ['webview-1', 'webview-2']

    def test_a_lookup_that_finds_is_not_remembered(self, on_device):
        assert on_device.find_element(By.ID, 'cart-title') is not None
        assert on_device.find_elements(By.ID, 'cart-title')
        assert android.current().missed_web == []
        assert on_device.calls[-2:] == [('find', 'css selector', '[id="cart-title"]'),
                                        ('finds', 'css selector', '[id="cart-title"]')]

    def test_a_wait_polling_one_lookup_is_remembered_once(self, on_device):
        for _ in range(5):
            on_device.find_elements(By.CSS_SELECTOR, '#refund')
        on_device.find_elements(By.CSS_SELECTOR, '#later')
        assert [_m['selector'] for _m in android.current().missed_web] == ['css selector=#refund',
                                                                            'css selector=#later']
        for _i in range(android.EMPTY_KEPT + 5):
            on_device.find_elements(By.CSS_SELECTOR, '#x{}'.format(_i))
        assert len(android.current().missed_web) == android.EMPTY_KEPT

    def test_outside_a_case_nothing_is_remembered(self, on_device):
        android.end()
        assert not on_device.find_elements(By.CSS_SELECTOR, '#refund')
        assert android.current() is None


SUITE = '''
import pytest
from selenium.webdriver.common.by import By


def test_the_page_is_there(android, android_webview):
    assert android(text='Welcome').exists          # the native screen first, as uiautomator2 has it
    web = android_webview()
    assert web.find_elements(By.ID, 'cart-title')


def test_a_stale_selector_in_the_page(android, android_webview):
    android_webview().find_element(By.CSS_SELECTOR, 'button[aria-label="Pay"].primary').click()


def test_an_element_gone_from_the_page(android, android_webview):
    android_webview().find_element(By.LINK_TEXT, 'Refund').click()


def test_no_chromedriver_there(android, android_webview):
    import os
    os.remove(%(chromedriver)r)
    android_webview()
'''

CONFTEST = '''
import uiautomator2

from ipandora.core import android
from test.testandroid import fake_webview
from test.testandroid.fake_device import FakeDevice

uiautomator2.connect = lambda serial=None: FakeDevice(serial or 'emulator-5554')
android._connect = lambda path, options: fake_webview.webview(options)
'''


class TestARunWithAWebView:

    def test_the_verdicts_the_evidence_and_the_sessions_ended(self, tmp_path, monkeypatch):
        import uiautomator2
        from ipandora.core.runner import run
        from ipandora.core.schedule import config
        from ipandora.core.schedule.runtime import Runtime
        from ipandora.core.triage import triage
        (tmp_path / 'chromedriver').write_text('#!/bin/sh\n')
        monkeypatch.setattr(Runtime, 'settings', config.deep_merge(Runtime.settings, {'android': {
            'serial': 'emulator-5554', 'package': PACKAGE, 'chromedriver': str(tmp_path / 'chromedriver')}}))
        monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
        monkeypatch.setattr(uiautomator2, 'connect', uiautomator2.connect)       # restored after the run
        monkeypatch.setattr(android, '_connect', android._connect)
        _s = tmp_path / 'suite'
        _s.mkdir()
        (_s / 'test_cart.py').write_text(textwrap.dedent(SUITE) % {'chromedriver': str(tmp_path / 'chromedriver')},
                                         encoding='utf-8')
        (_s / 'conftest.py').write_text(textwrap.dedent(CONFTEST), encoding='utf-8')
        del fake_webview.VIEWS[:]
        _result = run(str(_s), persist=False, quiet=True, baseline='')
        _by = {_c.nodeid.split('::')[-1]: _c for _c in _result.cases}
        assert _by['test_the_page_is_there'].outcome == 'passed', _by['test_the_page_is_there'].message
        _verdicts = {_f.nodeid.split('::')[-1]: (_f.category, _f.confidence) for _f in triage(_result).findings}
        assert _verdicts['test_a_stale_selector_in_the_page'] == ('harness', 'medium')
        assert _verdicts['test_an_element_gone_from_the_page'] == ('unknown', 'low')
        assert 'android.chromedriver: no such file' in _by['test_no_chromedriver_there'].message
        _kinds = {_a['kind'] for _a in _by['test_a_stale_selector_in_the_page'].artifacts}
        assert {'screenshot', 'hierarchy', 'webview', 'console-log'} <= _kinds
        # one WebView session a case, each quit when its case ended
        assert len(fake_webview.VIEWS) == 3 and all(('quit',) in _v.calls for _v in fake_webview.VIEWS)


class TestAWebsiteInChrome:
    """`android.browser: Chrome`: a website in the phone's own browser, started afresh for each case."""

    def test_the_config_is_checked(self, monkeypatch):
        from ipandora.core.schedule.runtime import Runtime
        for _bad, _message in (
                ({'browser': 'Firefox'}, "`android.browser`: 'Firefox' -- chromedriver drives Chrome on Android"),
                ({'browser': 'Chrome', 'package': PACKAGE},
                 "`android.browser` tests a website in the phone's browser: leave out package and app_path, "
                 "which name an app"),
                ({'browser': 'Chrome', 'app_path': 'shop.apk'}, None)):
            monkeypatch.setitem(Runtime.settings, 'android', _bad)
            with pytest.raises(ValueError) as _e:
                android.settings()
            assert _message is None or str(_e.value) == _message
        monkeypatch.setitem(Runtime.settings, 'android', {'browser': 'Chrome', 'serial': 'emulator-5554'})
        assert android.settings()['browser'] == 'Chrome'

    def test_chrome_is_started_not_attached_to(self, monkeypatch):
        _chrome = android.webview_options('com.android.chrome', 'emulator-5554', browser=True).to_capabilities()
        assert _chrome['goog:chromeOptions']['androidPackage'] == 'com.android.chrome'
        assert 'androidUseRunningApp' not in _chrome['goog:chromeOptions']        # afresh: its data cleared
        monkeypatch.setattr(android, '_connect', lambda path, options: fake_webview.webview(options))
        _s = android.Session(device=FakeDevice('emulator-5554'), serial='emulator-5554',
                             browser=android.BROWSERS['Chrome'])
        _view = android.attach_webview(_s, '/opt/chromedriver', timeout=0)
        _opts = _view.options.to_capabilities()['goog:chromeOptions']
        assert _opts['androidPackage'] == 'com.android.chrome' and 'androidUseRunningApp' not in _opts

    def test_the_verdict_names_the_website(self):
        _f = android.diagnose_web('css selector=#pay-now.primary', ['pay-now'], fake_webview.PAGE_HTML, browser=True)
        assert _f['browser'] is True
        _finding = classify('t', 'failed', 'NoSuchElementException', locator_failures=[_f])
        assert '当时网页的 HTML 里有同名元素' in _finding.reason and '网站没有问题' in _finding.reason
        assert 'App' not in _finding.reason
        assert 'browser' not in android.diagnose_web('id=x', ['x'], '')


SITE_SUITE = '''
from selenium.webdriver.common.by import By


def test_the_site_opens(android_webview):
    web = android_webview()
    web.get('https://shop.example/cart')
    assert web.find_elements(By.ID, 'cart-title')


def test_a_stale_selector_on_the_site(android_webview):
    web = android_webview()
    web.get('https://shop.example/cart')
    web.find_element(By.CSS_SELECTOR, '[data-testid="pay"].primary').click()
'''


class TestARunOnAWebsiteInChrome:

    def test_no_app_a_fresh_chrome_each_case_and_the_website_named(self, tmp_path, monkeypatch):
        import uiautomator2
        from ipandora.core.runner import run
        from ipandora.core.schedule import config
        from ipandora.core.schedule.runtime import Runtime
        from ipandora.core.triage import triage
        from test.testandroid import fake_device
        (tmp_path / 'chromedriver').write_text('#!/bin/sh\n')
        monkeypatch.setattr(Runtime, 'settings', config.deep_merge(Runtime.settings, {'android': {
            'serial': 'emulator-5554', 'browser': 'Chrome', 'chromedriver': str(tmp_path / 'chromedriver')}}))
        monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
        monkeypatch.setattr(uiautomator2, 'connect', uiautomator2.connect)
        monkeypatch.setattr(android, '_connect', android._connect)
        _s = tmp_path / 'suite'
        _s.mkdir()
        (_s / 'test_site.py').write_text(textwrap.dedent(SITE_SUITE), encoding='utf-8')
        (_s / 'conftest.py').write_text(textwrap.dedent(CONFTEST), encoding='utf-8')
        del fake_webview.VIEWS[:]
        del fake_device.DEVICES[:]
        _result = run(str(_s), persist=False, quiet=True, baseline='')
        _by = {_c.nodeid.split('::')[-1]: _c for _c in _result.cases}
        assert _by['test_the_site_opens'].outcome == 'passed', _by['test_the_site_opens'].message
        _finding, = triage(_result).findings
        assert (_finding.category, _finding.confidence) == ('harness', 'medium') and '网站没有问题' in _finding.reason
        # a fresh Chrome for each case, quit at its end; no app started or stopped
        assert [_v.options.to_capabilities()['goog:chromeOptions']['androidPackage'] for _v in fake_webview.VIEWS] == [
            'com.android.chrome'] * 2
        assert all(('quit',) in _v.calls for _v in fake_webview.VIEWS)
        assert not [_c for _c in fake_device.DEVICES[0].calls if _c[0] in ('start', 'stop', 'clear')]
