# -*- coding: utf-8 -*-
"""
@File  : test_ios.py
@Time  : 2026-11-24

iOS through Appium's XCUITest driver (docs/design/decisions/14 §6, M6b): the
fixture's lifecycle and lock, the evidence of a failure, and the verdict --
a crash report of the app is a product defect, a lookup that finds nothing
is looked for by name in the element tree. The Appium session is a stand-in
(fake_driver.py) whose only part not from the Appium client is the answer
to each command; the client's own lookup, log and app code runs.
"""
import textwrap

import pytest

pytest.importorskip('appium', reason='the `ios` extra is not installed')

from appium.webdriver.common.appiumby import AppiumBy  # noqa: E402
from selenium.common.exceptions import NoSuchElementException  # noqa: E402

from ipandora.core import ios  # noqa: E402
from ipandora.core.evidence import recorder  # noqa: E402
from ipandora.core.triage import classify  # noqa: E402

from test.testios.fake_driver import (BUNDLE, CRASH_IPS, CRASH_TEXT, HANG_IPS, PAGE_SOURCE, SYSLOG, UDID,  # noqa: E402
                                      FakeDriver)


@pytest.fixture
def on_device(monkeypatch, tmp_path):
    """A case in progress on the stand-in, with its evidence slot open."""
    from ipandora.core.assertion.visual import ARTIFACTS_VAR
    monkeypatch.setenv(ARTIFACTS_VAR, str(tmp_path))
    assert ios.install()
    _d = FakeDriver()
    recorder.begin('t::case')
    ios.begin(_d, UDID, BUNDLE, 't::case')
    yield _d
    ios.end()
    recorder.end('t::case')


class TestTheCrashReports:

    def test_an_uncaught_exception(self):
        assert ios.crash_events([CRASH_IPS], BUNDLE) == [{
            'kind': 'crash', 'package': BUNDLE,
            'detail': 'NSInvalidArgumentException: -[Cart total]: unrecognized selector sent to instance 0x6000'}]

    def test_the_watchdog_killing_a_hung_app(self):
        assert ios.crash_events([HANG_IPS], BUNDLE) == [
            {'kind': 'hang', 'package': BUNDLE, 'detail': 'EXC_CRASH SIGKILL'}]
        _hex = HANG_IPS.replace(str(0x8BADF00D), '"0x8badf00d"')
        assert ios.crash_events([_hex], BUNDLE)[0]['kind'] == 'hang'

    def test_the_older_text_form(self):
        assert ios.crash_events([CRASH_TEXT], BUNDLE) == [
            {'kind': 'crash', 'package': BUNDLE, 'detail': 'EXC_BAD_ACCESS (SIGSEGV)'}]
        _uncaught = CRASH_TEXT + ("Application Specific Information:\n*** Terminating app due to uncaught exception "
                                  "'NSRangeException', reason: 'index 3 beyond bounds'\n")
        assert ios.crash_events([_uncaught], BUNDLE)[0]['detail'] == 'NSRangeException: index 3 beyond bounds'
        assert ios.crash_events([CRASH_TEXT + 'Termination Reason: FRONTBOARD 0x8badf00d\n'], BUNDLE)[0]['kind'] == 'hang'

    def test_another_apps_report_is_not_this_cases(self):
        assert ios.crash_events([CRASH_IPS.replace(BUNDLE, 'com.other.app')], BUNDLE) == []
        assert ios.crash_events([CRASH_TEXT.replace(BUNDLE, 'com.other.app')], BUNDLE) == []
        assert ios.crash_events([CRASH_IPS], '') == []                  # no app configured: no app's crash
        assert ios.crash_events(['not a report', '{"bundleID": 3}\nnot json'], BUNDLE) == []

    def test_the_bundle_id_from_the_body(self):
        _ips = '{"app_name": "Shop"}\n{"bundleInfo": {"CFBundleIdentifier": "%s"}, ' \
               '"exception": {"type": "EXC_BAD_ACCESS", "signal": "SIGSEGV"}}' % BUNDLE
        assert ios.crash_events([_ips], BUNDLE) == [{'kind': 'crash', 'package': BUNDLE,
                                                     'detail': 'EXC_BAD_ACCESS SIGSEGV'}]


class TestTheLog:

    def test_the_apps_own_lines_and_every_crash_line(self):
        _lines = SYSLOG + ['Nov 24 12:00:03 sim SpringBoard[90] <Error>: *** Terminating app due to uncaught exception']
        _kept = ios.relevant(_lines, BUNDLE, 'Shop', '4242').splitlines()
        assert len(_kept) == 3 and not any('OtherApp' in _l for _l in _kept) and 'Terminating app' in _kept[-1]
        # by pid alone, or by the bundle id alone
        assert ios.relevant(['x Foo[4242] <Notice>: a', 'y Bar[1] <Notice>: b'], BUNDLE, '', '4242') == \
            'x Foo[4242] <Notice>: a'
        assert ios.relevant(['launch {} pid 1'.format(BUNDLE), 'other'], BUNDLE) == 'launch {} pid 1'.format(BUNDLE)
        # a process name is matched as the name of a process, not inside another word
        assert ios.relevant(['ShopKeeper[7] <Notice>: no'], BUNDLE, 'Shop') == ''

    def test_crash_lines_survive_a_flood(self):
        _flood = ['Nov 24 sim Shop[4242] <Notice>: line {}'.format(_i) for _i in range(1000)]
        _lines = ['Nov 24 sim Shop[4242] <Error>: EXC_BAD_ACCESS at 0x0'] + _flood
        _kept = ios.relevant(_lines, BUNDLE, 'Shop').splitlines()
        assert len(_kept) == ios.LOG_LINES and 'EXC_BAD_ACCESS' in _kept[0] and _kept[-1].endswith('line 999')


class TestTheElementTree:

    @pytest.mark.parametrize('names, found', [
        (['Login'], [{'role': 'Button', 'name': 'Login', 'attribute': 'label'}]),
        (['sign_in'], [{'role': 'Button', 'name': 'sign_in', 'attribute': 'name'}]),
        (['welcome'], [{'role': 'StaticText', 'name': 'Welcome', 'attribute': 'label'}]),
        (['Checkout'], []),
        ([], []),
    ])
    def test_same_name(self, names, found):
        assert ios.same_name(PAGE_SOURCE, names) == found

    def test_a_tree_that_does_not_parse(self):
        assert ios.same_name('<AppiumAUT', ['Login']) == [] and ios.same_name('', ['Login']) == []

    @pytest.mark.parametrize('by, value, names', [
        (AppiumBy.ACCESSIBILITY_ID, 'Login', ['Login']),
        (AppiumBy.ID, 'sign_in', ['sign_in']),
        (AppiumBy.NAME, ' Pay ', ['Pay']),
        (AppiumBy.IOS_PREDICATE, 'label == "Login" AND visible == 1', ['Login']),
        (AppiumBy.IOS_CLASS_CHAIN, "**/XCUIElementTypeButton[`label == 'Pay'`]", ['Pay']),
        (AppiumBy.XPATH, '//*[@name="Login" or @label=\'Sign in\']', ['Login', 'Sign in']),
        (AppiumBy.CLASS_NAME, 'XCUIElementTypeButton', []),
        (AppiumBy.ACCESSIBILITY_ID, '', []),
        (AppiumBy.ACCESSIBILITY_ID, None, []),
    ])
    def test_what_a_locator_calls_the_element(self, by, value, names):
        assert ios.names_of(by, value) == names

    def test_the_verdict(self):
        assert ios.diagnose('accessibility id=Login', ['Login'], PAGE_SOURCE) == {
            'selector': 'accessibility id=Login', 'platform': 'ios', 'names': ['Login'], 'verdict': 'stale_selector',
            'identity': {'role': 'Button', 'name': 'Login'}, 'found': 1}
        assert ios.diagnose('accessibility id=Checkout', ['Checkout'], PAGE_SOURCE) == {
            'selector': 'accessibility id=Checkout', 'platform': 'ios', 'names': ['Checkout'], 'verdict': 'unknown'}


class TestALookupThatFindsNothing:

    def test_it_is_remembered_and_still_raises(self, on_device):
        with pytest.raises(NoSuchElementException):
            on_device.find_element(AppiumBy.ACCESSIBILITY_ID, 'Checkout')
        assert ios.current().missed == [{'selector': 'accessibility id=Checkout', 'names': ['Checkout'],
                                         'raised': True}]

    def test_an_empty_find_elements_is_remembered_not_raised(self, on_device):
        assert on_device.find_elements(AppiumBy.ACCESSIBILITY_ID, 'Allow') == []
        assert ios.current().missed[-1]['raised'] is False

    def test_an_element_that_is_there_is_not_remembered(self, on_device):
        on_device.find_element(AppiumBy.ID, 'sign_in')
        assert on_device.find_elements(AppiumBy.ID, 'title')
        assert ios.current().missed == []

    def test_a_lookup_inside_an_element(self, on_device):
        _window = on_device.find_element(AppiumBy.ID, 'title')
        with pytest.raises(NoSuchElementException):
            _window.find_element(AppiumBy.ACCESSIBILITY_ID, 'Badge')
        assert _window.find_elements(AppiumBy.ACCESSIBILITY_ID, 'Badge') == []
        assert [_m['selector'] for _m in ios.current().missed] == ['accessibility id=Badge']   # the same lookup again

    def test_a_wait_polling_one_lookup_is_one_record(self, on_device):
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait
        from selenium.common.exceptions import TimeoutException
        with pytest.raises(TimeoutException):
            WebDriverWait(on_device, 0.3, poll_frequency=0.05).until(
                EC.presence_of_element_located((AppiumBy.ACCESSIBILITY_ID, 'Checkout')))
        assert len([_c for _c in on_device.calls if _c[0] == 'find']) > 1
        assert [_m['selector'] for _m in ios.current().missed] == ['accessibility id=Checkout']

    def test_at_most_the_latest_are_kept(self, on_device):
        for _i in range(ios.MISSED_KEPT + 5):
            on_device.find_elements(AppiumBy.ACCESSIBILITY_ID, 'n{}'.format(_i))
        _missed = ios.current().missed
        assert len(_missed) == ios.MISSED_KEPT and _missed[-1]['names'] == ['n{}'.format(ios.MISSED_KEPT + 4)]

    def test_outside_a_case_nothing_is_remembered(self):
        assert ios.install()
        _d = FakeDriver()
        with pytest.raises(NoSuchElementException):
            _d.find_element(AppiumBy.ACCESSIBILITY_ID, 'Checkout')
        assert ios.current() is None

    def test_uninstall_restores_the_client(self):
        from appium.webdriver.webdriver import WebDriver
        from appium.webdriver.webelement import WebElement
        assert ios.install()
        assert 'find_element' in WebDriver.__dict__ and 'find_elements' in WebElement.__dict__
        ios.uninstall()
        try:
            assert 'find_element' not in WebDriver.__dict__ and 'find_elements' not in WebElement.__dict__
            assert WebDriver.find_element is WebDriver.__mro__[1].find_element
        finally:
            assert ios.install()


class TestTheEvidence:

    def test_screenshot_tree_and_the_apps_log(self, on_device, tmp_path):
        on_device.logs['syslog'].extend(SYSLOG)
        on_device.logs['crashlog'].append(CRASH_IPS)
        ios.app_started(ios.current())
        _out = ios.keep_evidence('t::case')
        assert [_a['kind'] for _a in _out] == ['screenshot', 'hierarchy', 'device-log']
        assert all(_a['path'].startswith(str(tmp_path)) for _a in _out)
        assert open(_out[1]['path'], encoding='utf-8').read() == PAGE_SOURCE
        _log = _out[2]['text']
        assert 'OtherApp' not in _log and 'viewDidLoad' in _log
        assert 'sk-live-should-not-leak' not in _log                 # redacted like every report artifact
        _evidence = recorder.current()
        assert [_a['kind'] for _a in _evidence.artifacts] == ['screenshot', 'hierarchy', 'device-log']
        assert _evidence.app_events[0]['kind'] == 'crash'

    def test_what_the_previous_case_left_is_not_this_cases(self):
        _d = FakeDriver()
        _d.logs['crashlog'].append(CRASH_IPS)                         # the previous case's crash
        _d.logs['syslog'].append('Nov 24 sim Shop[1] <Error>: EXC_BAD_ACCESS earlier')
        recorder.begin('t::next')
        try:
            ios.begin(_d, UDID, BUNDLE, 't::next')
            ios.keep_evidence('t::next')
            assert recorder.current().app_events == []
            assert not any(_a['kind'] == 'device-log' for _a in recorder.current().artifacts)
        finally:
            ios.end()
            recorder.end('t::next')

    def test_each_piece_on_its_own(self, on_device):
        from selenium.webdriver.remote.command import Command
        on_device.broken = {Command.SCREENSHOT, Command.GET_PAGE_SOURCE}
        ios.app_started(ios.current())
        on_device.logs['syslog'].extend(SYSLOG)
        on_device.logs['crashlog'].append(HANG_IPS)
        _out = ios.keep_evidence('t::case')
        assert [_a['kind'] for _a in _out] == ['device-log']
        assert recorder.current().app_events[0]['kind'] == 'hang'

    def test_a_failed_lookup_is_diagnosed_against_the_tree(self, on_device):
        on_device.find_elements(AppiumBy.IOS_PREDICATE, 'label == "Allow"')       # an optional dialog, not there
        with pytest.raises(NoSuchElementException):
            on_device.find_element(AppiumBy.IOS_PREDICATE, 'label == "Login"')
        on_device.find_elements(AppiumBy.ACCESSIBILITY_ID, 'Later')               # empty, after the one that raised
        ios.keep_evidence('t::case', lookup_failed=True)
        assert recorder.current().locator_failures == [{
            'selector': '-ios predicate string=label == "Login"', 'platform': 'ios', 'names': ['Login'],
            'verdict': 'stale_selector', 'identity': {'role': 'Button', 'name': 'Login'}, 'found': 1,
            'asserted': False}]

    def test_an_assert_on_an_empty_lookup_names_it(self, on_device):
        on_device.find_elements(AppiumBy.ACCESSIBILITY_ID, 'Checkout')
        on_device.find_elements(AppiumBy.ACCESSIBILITY_ID, 'Allow')
        ios.keep_evidence('t::case', "assert []\n where [] = find_elements('accessibility id', 'Checkout')")
        assert [(_f['names'], _f['verdict'], _f['asserted']) for _f in recorder.current().locator_failures] == [
            (['Checkout'], 'unknown', True)]

    def test_an_assert_about_something_else_diagnoses_nothing(self, on_device):
        on_device.find_elements(AppiumBy.ACCESSIBILITY_ID, 'Allow')
        ios.keep_evidence('t::case', 'assert 2 == 3')
        assert recorder.current().locator_failures == []

    def test_no_case_on_a_device_no_evidence(self):
        assert ios.keep_evidence('t::nothing') == []


class TestTheVerdict:

    def test_a_crash_is_a_product_defect_whatever_failed_after(self):
        _f = classify('t', 'failed', 'NoSuchElementException', locator_failures=[{'platform': 'ios'}],
                      app_events=[{'kind': 'crash', 'package': BUNDLE, 'detail': 'NSInvalidArgumentException: x'}])
        assert (_f.category, _f.confidence) == ('defect', 'high') and 'App 崩溃' in _f.reason

    def test_a_watchdog_kill_says_so(self):
        _f = classify('t', 'failed', 'TimeoutException', app_events=[{'kind': 'hang', 'package': BUNDLE}])
        assert (_f.category, _f.confidence) == ('defect', 'high') and '看门狗' in _f.reason

    def test_a_locator_with_an_element_of_that_name_on_screen_is_the_tests(self):
        _diag = ios.diagnose('accessibility id=Login', ['Login'], PAGE_SOURCE)
        _f = classify('t', 'failed', 'NoSuchElementException: An element could not be located', locator_failures=[_diag])
        assert (_f.category, _f.confidence) == ('harness', 'medium') and 'Button "Login"' in _f.reason

    def test_none_of_that_name_is_to_be_confirmed(self):
        _diag = ios.diagnose('accessibility id=Checkout', ['Checkout'], PAGE_SOURCE)
        _f = classify('t', 'failed', 'NoSuchElementException', locator_failures=[_diag])
        assert (_f.category, _f.confidence) == ('unknown', 'low')


class TestTheOptions:

    def test_from_the_config(self, tmp_path, monkeypatch):
        monkeypatch.delenv('IOS_UDID', raising=False)
        (tmp_path / 'Shop.app').mkdir()
        _o = ios.options({'udid': UDID, 'bundle_id': BUNDLE, 'app_path': 'Shop.app', 'device_name': 'iPhone 16',
                          'platform_version': '18.2', 'capabilities': {'appium:wdaLaunchTimeout': 120000}},
                         str(tmp_path)).to_capabilities()
        assert _o['platformName'] == 'iOS' and _o['automationName'] == 'XCUITest'
        assert (_o['appium:udid'], _o['appium:bundleId'], _o['appium:deviceName'], _o['appium:platformVersion']) == (
            UDID, BUNDLE, 'iPhone 16', '18.2')
        assert _o['appium:app'] == str(tmp_path / 'Shop.app') and _o['appium:noReset'] is True
        assert _o['appium:wdaLaunchTimeout'] == 120000

    def test_the_udid_from_the_environment_and_a_missing_app(self, tmp_path, monkeypatch):
        monkeypatch.setenv('IOS_UDID', 'SIM-ENV')
        assert ios.options({}, str(tmp_path)).to_capabilities()['appium:udid'] == 'SIM-ENV'
        with pytest.raises(FileNotFoundError, match='ios.app_path'):
            ios.options({'app_path': 'missing.app'}, str(tmp_path))

    def test_the_config_is_checked(self, monkeypatch):
        from ipandora.core.schedule import config
        from ipandora.core.schedule.runtime import Runtime
        for _bad, _match in (({'udid': 'x', 'serial': 'y'}, 'unknown key'), ('x', 'is a mapping'),
                             ({'capabilities': ['a']}, 'capabilities')):
            monkeypatch.setattr(Runtime, 'settings', config.deep_merge(Runtime.settings, {'ios': None}))
            monkeypatch.setitem(Runtime.settings, 'ios', _bad)
            with pytest.raises(ValueError, match=_match):
                ios.settings()


SUITE = '''
import pytest
from appium.webdriver.common.appiumby import AppiumBy
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait


def test_the_app_is_there(ios):
    assert ios.find_elements(AppiumBy.ID, 'title')


def test_a_stale_locator(ios):
    ios.find_element(AppiumBy.ACCESSIBILITY_ID, 'Login').click()


def test_an_element_gone(ios):
    ios.find_element(AppiumBy.ACCESSIBILITY_ID, 'Checkout').click()


def test_a_wait_that_runs_out(ios):
    WebDriverWait(ios, 0.2, poll_frequency=0.05).until(
        EC.presence_of_element_located((AppiumBy.IOS_PREDICATE, 'label == "Login"')))


def test_an_assert_on_a_stale_locator(ios):
    assert ios.find_elements(AppiumBy.ACCESSIBILITY_ID, 'Login')


def test_an_optional_dialog_is_not_what_failed(ios):
    for _b in ios.find_elements(AppiumBy.ACCESSIBILITY_ID, 'Allow'):
        _b.click()
    assert ios.find_elements(AppiumBy.ID, 'title') and 1 + 1 == 3


def test_the_app_crashed(ios):
    from test.testios.fake_driver import CRASH_IPS
    ios.logs['crashlog'].append(CRASH_IPS)
    ios.find_element(AppiumBy.ACCESSIBILITY_ID, 'Pay').click()
'''

CONFTEST = '''
from appium import webdriver

from test.testios.fake_driver import FakeDriver

webdriver.Remote = lambda server, options=None: FakeDriver(server, options)
'''


class TestARun:

    @pytest.fixture
    def suite(self, tmp_path, monkeypatch):
        from appium import webdriver
        from ipandora.core.schedule import config
        from ipandora.core.schedule.runtime import Runtime
        (tmp_path / 'Shop.app').mkdir()
        monkeypatch.setattr(Runtime, 'settings', config.deep_merge(Runtime.settings, {'ios': {
            'server': 'http://mac.example:4723', 'udid': UDID, 'bundle_id': BUNDLE,
            'app_path': str(tmp_path / 'Shop.app')}}))
        monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
        monkeypatch.setattr(webdriver, 'Remote', webdriver.Remote)      # restored after the run
        _s = tmp_path / 'suite'
        _s.mkdir()
        (_s / 'test_shop.py').write_text(textwrap.dedent(SUITE), encoding='utf-8')
        (_s / 'conftest.py').write_text(textwrap.dedent(CONFTEST), encoding='utf-8')
        return _s

    def test_the_lifecycle_the_evidence_and_the_verdicts(self, suite, tmp_path):
        from ipandora.core.runner import run
        from ipandora.core.runner.plugin import ResourceLock, lock_path
        from ipandora.core.triage import triage
        from test.testios import fake_driver
        del fake_driver.DRIVERS[:]
        _result = run(str(suite), persist=False, quiet=True, baseline='')
        _by = {_c.nodeid.split('::')[-1]: _c for _c in _result.cases}
        assert _by['test_the_app_is_there'].outcome == 'passed', _by['test_the_app_is_there'].message
        _verdicts = {_f.nodeid.split('::')[-1]: (_f.category, _f.confidence) for _f in triage(_result).findings}
        assert _verdicts == {'test_a_stale_locator': ('harness', 'medium'),
                             'test_an_element_gone': ('unknown', 'low'),
                             'test_a_wait_that_runs_out': ('harness', 'medium'),
                             'test_an_assert_on_a_stale_locator': ('harness', 'medium'),
                             # an empty lookup the assert does not name is not the cause: the plain
                             # assert is judged as any plain assert is, not blamed on the locator
                             'test_an_optional_dialog_is_not_what_failed': ('unknown', 'low'),
                             'test_the_app_crashed': ('defect', 'high')}
        assert _by['test_the_app_crashed'].app_events[0]['detail'].startswith('NSInvalidArgumentException')
        assert {_a['kind'] for _a in _by['test_an_element_gone'].artifacts} >= {'screenshot', 'hierarchy'}
        assert _by['test_the_app_is_there'].artifacts == []           # no failure, no evidence taken
        assert _by['test_an_optional_dialog_is_not_what_failed'].locator_failures == []
        # one Appium session for the run, on the configured server, ended at the end
        assert len(fake_driver.DRIVERS) == 1
        _d = fake_driver.DRIVERS[0]
        assert _d.server == 'http://mac.example:4723'
        assert _d.options.to_capabilities()['appium:app'] == str(tmp_path / 'Shop.app')
        _app = [_c for _c in _d.calls if _c[0] in ('terminateApp', 'activateApp', 'quit')]
        assert _app == [('terminateApp', BUNDLE), ('activateApp', BUNDLE), ('terminateApp', BUNDLE)] * 7 + [('quit',)]
        assert _d.calls[-2:] == [('stopped',), ('closed',)]                      # the client's own quit ran to its end
        # the device was held for each case, and is free again
        _lock = ResourceLock(lock_path('device:{}'.format(UDID)))
        assert _lock.acquire(0.1)
        _lock.release()


def test_the_fixtures_do_not_take_names_other_plugins_use():
    _names = {_n for _n in vars(ios.Fixtures) if not _n.startswith('_')}
    assert _names == {'ios', 'ios_driver'}
    try:
        import pytest_playwright.pytest_playwright as _pw
    except ImportError:
        return
    assert not _names & {_n for _n in vars(_pw) if not _n.startswith('_')}
