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
            'detail': 'NSInvalidArgumentException: -[Cart total]: unrecognized selector sent to instance 0x6000',
            'pid': '4242'}]

    def test_the_watchdog_killing_a_hung_app(self):
        assert ios.crash_events([HANG_IPS], BUNDLE) == [
            {'kind': 'hang', 'package': BUNDLE, 'detail': 'EXC_CRASH SIGKILL'}]
        _hex = HANG_IPS.replace(str(0x8BADF00D), '"0x8badf00d"')
        assert ios.crash_events([_hex], BUNDLE)[0]['kind'] == 'hang'

    def test_the_older_text_form(self):
        assert ios.crash_events([CRASH_TEXT], BUNDLE) == [
            {'kind': 'crash', 'package': BUNDLE, 'detail': 'EXC_BAD_ACCESS (SIGSEGV)', 'pid': '4242'}]
        _uncaught = CRASH_TEXT + ("Application Specific Information:\n*** Terminating app due to uncaught exception "
                                  "'NSRangeException', reason: 'index 3 beyond bounds'\n")
        assert ios.crash_events([_uncaught], BUNDLE)[0]['detail'] == 'NSRangeException: index 3 beyond bounds'
        assert ios.crash_events([CRASH_TEXT + 'Termination Reason: FRONTBOARD 0x8badf00d\n'], BUNDLE)[0]['kind'] == 'hang'

    def test_another_apps_report_is_not_this_cases(self):
        assert ios.crash_events([CRASH_IPS.replace(BUNDLE, 'com.other.app')], BUNDLE) == []
        assert ios.crash_events([CRASH_TEXT.replace(BUNDLE, 'com.other.app')], BUNDLE) == []
        assert ios.crash_events([CRASH_IPS], '') == []                  # no app configured: no app's crash
        assert ios.crash_events(['not a report', '{"bundleID": 3}\nnot json'], BUNDLE) == []

    def test_a_process_the_framework_ended_is_not_this_cases(self):
        assert ios.crash_events([CRASH_IPS], BUNDLE, ended={'4242'}) == []
        assert ios.crash_events([CRASH_TEXT], BUNDLE, ended=['4242']) == []
        # another process of the app -- the one the case started, or one it restarted -- still counts
        assert [_e['kind'] for _e in ios.crash_events([CRASH_IPS], BUNDLE, ended={'4241', '4243'})] == ['crash']
        assert [_e['kind'] for _e in ios.crash_events([CRASH_TEXT], BUNDLE, ended={'424'})] == ['crash']
        # a report without a pid: the app's, as before
        assert [_e['kind'] for _e in ios.crash_events([HANG_IPS], BUNDLE, ended={'4242'})] == ['hang']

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
                                         'raised': True, 'web': False, 'context': 'NATIVE_APP'}]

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
        with pytest.raises(NoSuchElementException):
            on_device.find_element(AppiumBy.IOS_PREDICATE, 'label == "Login"')
        ios.keep_evidence('t::case', lookup_failed=True)
        assert recorder.current().locator_failures == [{
            'selector': '-ios predicate string=label == "Login"', 'platform': 'ios', 'names': ['Login'],
            'verdict': 'stale_selector', 'identity': {'role': 'Button', 'name': 'Login'}, 'found': 1,
            'asserted': False}]

    def test_a_caught_optional_lookup_is_not_what_failed(self, on_device):
        # CR29: an optional dialog looked for in a try, then a wait over find_elements runs out --
        # the wait's lookup is what failed; preferring the latest that raised blamed the dialog
        try:
            on_device.find_element(AppiumBy.ACCESSIBILITY_ID, 'Allow').click()
        except NoSuchElementException:
            pass
        on_device.find_elements(AppiumBy.ACCESSIBILITY_ID, 'Checkout')
        ios.keep_evidence('t::case', lookup_failed=True)
        assert [(_f['names'], _f['verdict']) for _f in recorder.current().locator_failures] == [
            (['Checkout'], 'unknown')]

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

    def test_a_website_in_safari(self, tmp_path, monkeypatch):
        from ipandora.core.schedule import config
        from ipandora.core.schedule.runtime import Runtime
        monkeypatch.setattr(Runtime, 'settings', config.deep_merge(Runtime.settings, {'ios': {
            'udid': UDID, 'browser': 'Safari'}}))
        _o = ios.options(ios.settings(), str(tmp_path)).to_capabilities()
        assert _o['browserName'] == 'Safari' and 'appium:bundleId' not in _o and 'appium:app' not in _o
        assert 'browserName' not in ios.options({'udid': UDID, 'bundle_id': BUNDLE}).to_capabilities()

    def test_the_udid_from_the_environment_and_a_missing_app(self, tmp_path, monkeypatch):
        monkeypatch.setenv('IOS_UDID', 'SIM-ENV')
        assert ios.options({}, str(tmp_path)).to_capabilities()['appium:udid'] == 'SIM-ENV'
        with pytest.raises(FileNotFoundError, match='ios.app_path'):
            ios.options({'app_path': 'missing.app'}, str(tmp_path))

    def test_the_config_is_checked(self, monkeypatch):
        from ipandora.core.schedule import config
        from ipandora.core.schedule.runtime import Runtime
        for _bad, _match in (({'udid': 'x', 'serial': 'y'}, 'unknown key'), ('x', 'is a mapping'),
                             ({'capabilities': ['a']}, 'capabilities'), ({'browser': 'Chrome'}, 'drives Safari'),
                             ({'browser': 'safari'}, 'drives Safari'),
                             ({'browser': 'Safari', 'bundle_id': BUNDLE}, 'leave out bundle_id'),
                             ({'browser': 'Safari', 'app_path': 'Shop.app'}, 'leave out bundle_id')):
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
    ios.logs['crashlog'].append(CRASH_IPS.replace('"pid": 4242', '"pid": {}'.format(ios.app_pid)))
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
                             # an empty lookup the assert does not name is not the cause
                             'test_an_optional_dialog_is_not_what_failed': ('defect', 'medium'),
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


GUARD_SUITE = '''
import time

from appium.webdriver.common.appiumby import AppiumBy


def test_first(ios):
    assert ios.find_element(AppiumBy.ID, 'title')


def test_a_stale_locator_after_the_app_was_ended(ios):
    ios.find_element(AppiumBy.ACCESSIBILITY_ID, 'Login').click()


def test_a_crash_after_the_case_restarted_the_app(ios):
    from test.testios.fake_driver import CRASH_IPS
    ios.terminate_app('com.example.shop')
    ios.activate_app('com.example.shop')
    ios.logs['crashlog'].append(CRASH_IPS.replace('"pid": 4242', '"pid": {}'.format(ios.app_pid)))
    ios.find_element(AppiumBy.ACCESSIBILITY_ID, 'Pay').click()
'''


class TestTheFrameworksOwnEnding:
    """
    On the simulator, Safari ended between cases left an EXC_GUARD crash report, read in the next case's
    window: the next case was judged a crash of the app (first CI run, M6d). What the framework ends is not
    the case's crash; what the case itself does to the app still is.
    """

    def test_a_report_the_framework_left_is_not_the_next_cases_crash(self, tmp_path, monkeypatch):
        from appium import webdriver
        from ipandora.core.runner import run
        from ipandora.core.schedule import config
        from ipandora.core.schedule.runtime import Runtime
        from ipandora.core.triage import triage
        from test.testios import fake_driver
        monkeypatch.setattr(Runtime, 'settings', config.deep_merge(Runtime.settings, {'ios': {
            'server': 'http://mac.example:4723', 'udid': UDID, 'bundle_id': BUNDLE}}))
        monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
        monkeypatch.setattr(webdriver, 'Remote', webdriver.Remote)
        _s = tmp_path / 'suite'
        _s.mkdir()
        (_s / 'test_shop.py').write_text(textwrap.dedent(GUARD_SUITE), encoding='utf-8')
        (_s / 'conftest.py').write_text(textwrap.dedent(CONFTEST + '''
_made = FakeDriver


def _guarded(server, options=None):
    _d = _made(server, options)
    _d.guard_on_terminate = True
    return _d


webdriver.Remote = _guarded
'''), encoding='utf-8')
        del fake_driver.DRIVERS[:]
        _result = run(str(_s), persist=False, quiet=True, baseline='')
        _by = {_c.nodeid.split('::')[-1]: _c for _c in _result.cases}
        assert _by['test_first'].outcome == 'passed', _by['test_first'].message
        _verdicts = {_f.nodeid.split('::')[-1]: (_f.category, _f.confidence) for _f in triage(_result).findings}
        assert _verdicts == {'test_a_stale_locator_after_the_app_was_ended': ('harness', 'medium'),
                             'test_a_crash_after_the_case_restarted_the_app': ('defect', 'high')}, _verdicts
        assert _by['test_a_stale_locator_after_the_app_was_ended'].app_events == []
        _events = _by['test_a_crash_after_the_case_restarted_the_app'].app_events
        assert [_e['detail'] for _e in _events] == [
            'NSInvalidArgumentException: -[Cart total]: unrecognized selector sent to instance 0x6000'], _events
        # the guard reports were there to be read: the stand-in did leave them
        _d = fake_driver.DRIVERS[0]
        assert _d.launches == 4 and _d.app_pid == 0
        # and the session's record is gone with the session
        assert ios.ended_pids(UDID) == frozenset()

    def test_the_test_ending_its_app_is_recorded_only_in_a_case(self):
        from appium.webdriver.webdriver import WebDriver
        assert ios.install()
        _d = FakeDriver()
        _d.terminate_app(BUNDLE)                                   # no case running: nothing to record against
        assert ios.ended_pids(UDID) == frozenset()
        _d.activate_app(BUNDLE)
        _s = ios.begin(_d, UDID, BUNDLE, 't::case')
        try:
            _d.terminate_app('com.other.app')                     # another app: the one in front is not it
            assert ios.ended_pids(UDID) == frozenset()
            FakeDriver().terminate_app(BUNDLE)                    # another session's driver
            assert ios.ended_pids(UDID) == frozenset()
            _pid = _d.app_pid
            assert _d.terminate_app(BUNDLE) is True               # the client's own answer comes back
            assert ios.ended_pids(UDID) == frozenset({str(_pid)}) and _s.udid == UDID
            # no pid to name: nothing recorded -- an empty one would pass over every report without a pid
            ios.ended(UDID, '')
            ios.ended(UDID, None)
            assert ios.ended_pids(UDID) == frozenset({str(_pid)})
        finally:
            ios.end()
            with ios._lock:
                ios._ended.clear()
        ios.uninstall()
        try:
            assert 'terminate_app' not in WebDriver.__dict__      # inherited: put back by deleting
        finally:
            assert ios.install()


def test_the_fixtures_do_not_take_names_other_plugins_use():
    _names = {_n for _n in vars(ios.Fixtures) if not _n.startswith('_')}
    assert _names == {'ios', 'ios_driver'}
    try:
        import pytest_playwright.pytest_playwright as _pw
    except ImportError:
        return
    assert not _names & {_n for _n in vars(_pw) if not _n.startswith('_')}


class TestWhatMutationTestingFound:
    """Pinned after mutation testing of core/ios.py (77.5% before these)."""

    def test_the_app_in_front_names_its_log_lines(self):
        _d = FakeDriver()
        _s = ios.Session(driver=_d, udid=UDID, bundle_id=BUNDLE)
        ios.app_started(_s)
        assert (_s.process, _s.pid) == ('Shop', '4242')
        # another app in front (a system alert, the home screen): its name is not the app's
        _other = ios.Session(driver=_d, udid=UDID, bundle_id='com.other.app', process='Kept', pid='7')
        ios.app_started(_other)
        assert (_other.process, _other.pid) == ('Kept', '7')
        # no answer from the server: what was known stays
        _d.broken = {'w3cExecuteScript'}
        _known = ios.Session(driver=_d, udid=UDID, bundle_id=BUNDLE, process='Shop', pid='4242')
        ios.app_started(_known)
        assert (_known.process, _known.pid) == ('Shop', '4242')
        # no bundle id configured: whatever is in front
        _any = ios.Session(driver=FakeDriver(), udid=UDID)
        ios.app_started(_any)
        assert (_any.process, _any.pid) == ('Shop', '4242')

    def test_log_entries_as_the_server_gives_them(self):
        class _Logs:
            def __init__(self, entries):
                self.entries = entries

            def get_log(self, _type):
                return self.entries
        assert ios._entries(_Logs([{'message': 'a'}, {'level': 'ALL'}, 'plain line', 3]), 'syslog') == \
            ['a', '', 'plain line', '3']
        assert ios._entries(_Logs(None), 'syslog') == []

    def test_every_report_is_read(self):
        _two = [CRASH_IPS.replace(BUNDLE, 'com.other.app'), CRASH_TEXT.replace(BUNDLE, 'com.other.app'), CRASH_IPS]
        assert [_e['kind'] for _e in ios.crash_events(_two, BUNDLE)] == ['crash']
        assert [_e['kind'] for _e in ios.crash_events([CRASH_TEXT.replace(BUNDLE, 'x'), CRASH_TEXT], BUNDLE)] == ['crash']

    def test_the_reason_in_any_form(self):
        import json
        _head = json.dumps({'bundleID': BUNDLE})
        _one = _head + '\n' + json.dumps({'asi': {'libc': "*** Terminating app due to uncaught exception 'E', "
                                                         "reason: 'one string, not a list'"}})
        assert ios.crash_events([_one], BUNDLE)[0]['detail'] == 'E: one string, not a list'
        _plain = _head + '\n' + json.dumps({'asi': {'libc': ['abort() called']}})
        assert ios.crash_events([_plain], BUNDLE)[0]['detail'] == 'abort() called'
        _bare = _head + '\n' + json.dumps({'termination': {'code': 0x8BADF00D}})
        assert ios.crash_events([_bare], BUNDLE) == [{'kind': 'hang', 'package': BUNDLE, 'detail': 'watchdog'}]
        _indicated = _head + '\n' + json.dumps({'termination': {'code': '0x8BADF00D', 'indicator': 'scene-create'}})
        assert ios.crash_events([_indicated], BUNDLE)[0]['detail'] == 'scene-create'
        assert ios.crash_events([_head], BUNDLE) == [{'kind': 'crash', 'package': BUNDLE, 'detail': ''}]
        assert ios.crash_events([_head + '\n[1, 2]'], BUNDLE) == []         # a body that is not an object

    def test_each_way_a_line_is_the_apps(self):
        _lines = ['a Shop[9] <Notice>: by name', 'b Other[4242] <Notice>: by pid',
                  'c launchd <Notice>: {} by bundle id'.format(BUNDLE), 'd Other[1] <Notice>: none']
        assert ios.relevant(_lines, BUNDLE, 'Shop', '4242').splitlines() == _lines[:3]
        assert ios.relevant(_lines, '', 'Shop', '').splitlines() == _lines[:1]
        assert ios.relevant(_lines, '', '', '4242').splitlines() == _lines[1:2]
        assert ios.relevant(['x EXC_BAD_ACCESS', 'y 0x8BADF00D', 'z nothing'], '') == 'x EXC_BAD_ACCESS\ny 0x8BADF00D'

    def test_the_artifacts_exactly(self, on_device, tmp_path):
        _s = ios.current()
        ios.app_started(_s)
        on_device.logs['syslog'].append('Nov 24 sim Shop[4242] <Notice>: 购物车 ok')
        _out = ios.keep_evidence('test/x.py::test a/b')
        _base = _out[0]['path'][:-len('.png')]
        assert _base.startswith(str(tmp_path / 'test_x.py_test_a_b-')) and _base.rsplit('-', 1)[1].isdigit()
        assert _out == [
            {'kind': 'screenshot', 'path': _base + '.png', 'group': UDID},
            {'kind': 'hierarchy', 'path': _base + '.xml', 'group': UDID},
            {'kind': 'device-log', 'path': _base + '.log', 'group': BUNDLE,
             'text': 'Nov 24 sim Shop[4242] <Notice>: 购物车 ok'}]
        assert open(_base + '.png', 'rb').read() == b'\x89PNG fake'
        assert open(_base + '.log', 'rb').read() == 'Nov 24 sim Shop[4242] <Notice>: 购物车 ok\n'.encode('utf-8')
        assert open(_base + '.xml', 'rb').read() == PAGE_SOURCE.encode('utf-8')
        # a case-time stamp in milliseconds: two failures of one case do not overwrite each other
        import time
        assert abs(int(_base.rsplit('-', 1)[1]) - time.time() * 1000) < 60000

    def test_the_group_without_a_udid(self, tmp_path, monkeypatch):
        from ipandora.core.assertion.visual import ARTIFACTS_VAR
        monkeypatch.setenv(ARTIFACTS_VAR, str(tmp_path))
        recorder.begin('t::g')
        try:
            for _udid, _bundle, _group in (('', BUNDLE, BUNDLE), ('', '', 'ios')):
                ios.begin(FakeDriver(), _udid, _bundle, 't::g')
                assert ios.keep_evidence('t::g')[0]['group'] == _group
                ios.end()
        finally:
            ios.end()
            recorder.end('t::g')

    def test_the_session_records_what_it_was_given(self):
        _s = ios.begin(FakeDriver(), UDID, BUNDLE, 't::session')
        try:
            assert (_s.udid, _s.bundle_id, _s.nodeid, ios.current()) == (UDID, BUNDLE, 't::session', _s)
        finally:
            ios.end()
        assert ios.current() is None and not ios.active()

    def test_a_wait_over_find_elements_is_diagnosed_too(self, on_device):
        # nothing raised: the latest empty lookup is the one the wait ran out on
        on_device.find_elements(AppiumBy.ACCESSIBILITY_ID, 'Login')
        ios.keep_evidence('t::case', lookup_failed=True)
        assert [(_f['names'], _f['verdict']) for _f in recorder.current().locator_failures] == [
            (['Login'], 'stale_selector')]

    def test_the_lookup_reaches_the_client_as_written(self, on_device):
        on_device.find_element(AppiumBy.ACCESSIBILITY_ID, 'sign_in')
        on_device.find_elements(AppiumBy.IOS_PREDICATE, 'name == "title"')
        assert on_device.calls[-2:] == [('find', 'accessibility id', 'sign_in'),
                                        ('finds', '-ios predicate string', 'name == "title"')]

    def test_install_once_and_a_method_of_the_class_itself_is_put_back(self):
        assert ios.install() and ios.install()
        assert len(ios._originals) == 6                           # patched once, not wrapped twice

        class _Own:
            def find_element(self):
                return 'own'
        _original = _Own.find_element
        _before = list(ios._originals)
        ios._patch(_Own, 'find_element', _original, lambda self: 'patched')
        assert _Own().find_element() == 'patched'
        ios.uninstall()
        try:
            assert _Own.__dict__['find_element'] is _original and _Own().find_element() == 'own'
        finally:
            assert ios.install() and len(ios._originals) == len(_before)

    def test_an_absolute_app_path_and_no_udid(self, tmp_path, monkeypatch):
        monkeypatch.delenv('IOS_UDID', raising=False)
        (tmp_path / 'Shop.app').mkdir()
        _caps = ios.options({'app_path': str(tmp_path / 'Shop.app')}, '/elsewhere').to_capabilities()
        assert _caps['appium:app'] == str(tmp_path / 'Shop.app') and 'appium:udid' not in _caps
        with pytest.raises(FileNotFoundError) as _e:
            ios.options({'app_path': 'nope.app'}, str(tmp_path))
        assert str(_e.value) == 'ios.app_path: no such file or directory {}'.format(tmp_path / 'nope.app')

    def test_the_config_messages(self, monkeypatch):
        from ipandora.core.schedule.runtime import Runtime
        for _bad, _message in (
                ({'udid': 'x', 'serial': 'y', 'package': 'z'}, '`ios` in the config: unknown key(s) package, serial'),
                ('x', '`ios` in the config is a mapping: ' + ', '.join(ios.KEYS)),
                ({'capabilities': ['a']}, '`ios.capabilities` is a mapping of capability name to value'),
                ({'browser': 'Chrome'}, "`ios.browser`: 'Chrome' -- the XCUITest driver drives Safari"),
                ({'browser': 'Safari', 'app_path': 'x.app'},
                 '`ios.browser` tests a website in Safari: leave out bundle_id and app_path, which name an app')):
            monkeypatch.setitem(Runtime.settings, 'ios', _bad)
            with pytest.raises(ValueError) as _e:
                ios.settings()
            assert str(_e.value) == _message
        monkeypatch.setitem(Runtime.settings, 'ios', {'udid': 'x', 'capabilities': {'a': 1}})
        assert ios.settings() == {'udid': 'x', 'capabilities': {'a': 1}}


class TestTheWebView:
    """H5 inside the app (M6d): a WKWebView the test switches into with Appium's own switch_to.context()."""

    def test_the_switch_is_followed(self, on_device):
        from test.testios.fake_driver import WEBVIEW
        assert ios.current().context == ios.NATIVE
        on_device.switch_to.context(WEBVIEW)
        assert ios.current().context == WEBVIEW
        on_device.switch_to.context(None)                  # Appium: None is the native context
        assert ios.current().context == ios.NATIVE

    def test_another_drivers_switch_is_not_this_cases(self, on_device):
        from test.testios.fake_driver import WEBVIEW
        FakeDriver().switch_to.context(WEBVIEW)
        assert ios.current().context == ios.NATIVE

    def test_a_session_that_starts_in_a_web_view(self):
        from test.testios.fake_driver import WEBVIEW
        _d = FakeDriver()
        _d.in_context = WEBVIEW                            # autoWebview, or Safari
        try:
            assert ios.begin(_d, UDID, BUNDLE, 't::web').context == WEBVIEW
        finally:
            ios.end()

    def test_a_lookup_in_the_page_is_remembered_as_one(self, on_device):
        from test.testios.fake_driver import WEBVIEW
        on_device.find_elements(AppiumBy.ACCESSIBILITY_ID, 'Allow')
        on_device.switch_to.context(WEBVIEW)
        with pytest.raises(NoSuchElementException):
            on_device.find_element(AppiumBy.CSS_SELECTOR, 'button[aria-label="Pay"].primary')
        assert [(_m['names'], _m['web']) for _m in ios.current().missed] == [(['Allow'], False), (['Pay'], True)]

    @pytest.mark.parametrize('by, value, names', [
        (AppiumBy.CSS_SELECTOR, '#pay-now', ['pay-now']),
        (AppiumBy.CSS_SELECTOR, 'button[data-testid="pay"], [aria-label=\'Pay\'] > span', ['pay', 'Pay']),
        (AppiumBy.CSS_SELECTOR, 'input[name=coupon]', ['coupon']),
        (AppiumBy.CSS_SELECTOR, '[class*="btn"]', ['btn']),
        (AppiumBy.CSS_SELECTOR, 'div.cart > button', []),
        (AppiumBy.LINK_TEXT, 'Checkout', ['Checkout']),
        (AppiumBy.PARTIAL_LINK_TEXT, 'Check', ['Check']),
    ])
    def test_what_a_web_locator_calls_the_element(self, by, value, names):
        assert ios.names_of(by, value) == names

    @pytest.mark.parametrize('names, found', [
        (['Pay'], [{'role': 'button', 'name': 'Pay', 'attribute': 'aria-label'}]),
        (['pay-now'], [{'role': 'button', 'name': 'pay-now', 'attribute': 'id'}]),
        (['pay now'], [{'role': 'button', 'name': 'Pay now', 'attribute': 'text'}]),
        (['coupon code'], [{'role': 'input', 'name': 'Coupon code', 'attribute': 'placeholder'}]),
        (['Checkout'], [{'role': 'a', 'name': 'Checkout', 'attribute': 'text'}]),
        (['Login'], []),                                   # only inside a <script>
        (['Refund'], []),
        ([], []),
    ])
    def test_same_name_in_the_page(self, names, found):
        from test.testios.fake_driver import PAGE_HTML
        assert ios.same_name_html(PAGE_HTML, names) == found

    def test_a_page_that_is_not_well_formed(self):
        assert ios.same_name_html('<div><p>Pay<br></p><span>x</div>', ['pay']) == [
            {'role': 'p', 'name': 'Pay', 'attribute': 'text'}]
        assert ios.same_name_html('', ['pay']) == []

    def test_the_console(self):
        from test.testios.fake_driver import CONSOLE
        assert ios.console_text(CONSOLE).splitlines() == [
            '[log] cart loaded',
            '[error] Uncaught TypeError: price is undefined (https://shop.example/app.js:42)',
            '[warning] Failed to load resource: 404 (https://shop.example/x.png:)']
        _flood = ['{"level": "log", "text": "tick %d"}' % _i for _i in range(500)]
        _kept = ios.console_text(['{"level": "error", "text": "first"}'] + _flood).splitlines()
        assert len(_kept) == ios.CONSOLE_LINES and _kept[0] == '[error] first' and _kept[-1] == '[log] tick 499'
        assert ios.console_text(['', '  ', 'plain text', '{"level": "info", "text": ""}']) == 'plain text'

    def test_the_evidence_of_a_case_that_failed_in_the_page(self, on_device, tmp_path):
        from test.testios.fake_driver import CONSOLE, PAGE_HTML, PAGE_SOURCE, WEBVIEW
        on_device.switch_to.context(WEBVIEW)
        on_device.logs['safariConsole'].extend(CONSOLE)
        with pytest.raises(NoSuchElementException):
            on_device.find_element(AppiumBy.CSS_SELECTOR, 'button[aria-label="Pay"].primary')
        _out = ios.keep_evidence('t::case', lookup_failed=True)
        assert [_a['kind'] for _a in _out] == ['screenshot', 'webview', 'hierarchy', 'console-log']
        _by = {_a['kind']: _a for _a in _out}
        assert open(_by['webview']['path'], encoding='utf-8').read() == PAGE_HTML and _by['webview']['group'] == WEBVIEW
        assert open(_by['hierarchy']['path'], encoding='utf-8').read() == PAGE_SOURCE   # read in the native context
        assert _by['console-log']['text'].splitlines()[1].startswith('[error] Uncaught TypeError')
        # back in the page the test was in
        assert on_device.in_context == WEBVIEW and on_device.calls[-2:] == [('context', 'NATIVE_APP'),
                                                                           ('context', WEBVIEW)]
        assert recorder.current().locator_failures == [{
            'selector': 'css selector=button[aria-label="Pay"].primary', 'platform': 'ios', 'names': ['Pay'],
            'context': 'web', 'verdict': 'stale_selector', 'identity': {'role': 'button', 'name': 'Pay'},
            'found': 1, 'asserted': False}]

    def test_a_native_lookup_is_diagnosed_in_the_native_tree_even_from_the_page(self, on_device):
        from test.testios.fake_driver import WEBVIEW
        with pytest.raises(NoSuchElementException):
            on_device.find_element(AppiumBy.ACCESSIBILITY_ID, 'Login')
        on_device.switch_to.context(WEBVIEW)
        ios.keep_evidence('t::case', lookup_failed=True)
        assert [(_f['verdict'], _f.get('context')) for _f in recorder.current().locator_failures] == [
            ('stale_selector', None)]

    def test_no_page_and_no_console_in_the_native_context(self, on_device):
        on_device.logs['safariConsole'].append('{"level": "error", "text": "stale, from before"}')
        _kinds = [_a['kind'] for _a in ios.keep_evidence('t::case')]
        assert 'webview' not in _kinds and _kinds[:2] == ['screenshot', 'hierarchy']

    def test_the_console_of_the_previous_case_is_not_this_ones(self):
        _d = FakeDriver()
        _d.logs['safariConsole'].append('{"level": "error", "text": "from the previous case"}')
        recorder.begin('t::next')
        try:
            ios.begin(_d, UDID, BUNDLE, 't::next')
            assert not any(_a['kind'] == 'console-log' for _a in ios.keep_evidence('t::next'))
        finally:
            ios.end()
            recorder.end('t::next')

    def test_a_page_that_cannot_be_read_still_leaves_the_rest(self, on_device):
        from selenium.webdriver.remote.command import Command
        from test.testios.fake_driver import WEBVIEW
        on_device.switch_to.context(WEBVIEW)
        on_device.broken = {Command.GET_PAGE_SOURCE}
        assert [_a['kind'] for _a in ios.keep_evidence('t::case')] == ['screenshot']
        assert on_device.in_context == WEBVIEW                 # switched back all the same

    def test_the_verdict_names_the_page(self):
        from test.testios.fake_driver import PAGE_HTML
        _stale = classify('t', 'failed', 'NoSuchElementException', locator_failures=[
            ios.diagnose('css selector=#pay', ['Pay'], PAGE_HTML, web=True)])
        assert (_stale.category, _stale.confidence) == ('harness', 'medium')
        assert '当时 App 内网页的 HTML 里有同名元素 button "Pay"' in _stale.reason and _stale.reason.endswith('请看网页的 HTML')
        _gone = classify('t', 'failed', 'NoSuchElementException', locator_failures=[
            ios.diagnose('css selector=#refund', ['refund'], PAGE_HTML, web=True)])
        assert (_gone.category, _gone.confidence) == ('unknown', 'low') and '当时 App 内网页的 HTML 里也没有同名元素' in _gone.reason


WEB_SUITE = '''
import pytest
from appium.webdriver.common.appiumby import AppiumBy

from test.testios.fake_driver import WEBVIEW


def test_the_page_is_there(ios):
    ios.switch_to.context(WEBVIEW)
    assert ios.find_elements(AppiumBy.CSS_SELECTOR, '#cart-title')


def test_the_next_case_starts_in_the_app(ios):
    # the case before ended in the web view of an app that has been restarted since
    assert ios.current_context == 'NATIVE_APP'
    assert ios.find_elements(AppiumBy.ID, 'title')


def test_a_stale_selector_in_the_page(ios):
    ios.switch_to.context(WEBVIEW)
    ios.find_element(AppiumBy.CSS_SELECTOR, 'button[aria-label="Pay"].primary').click()


def test_an_element_gone_from_the_page(ios):
    ios.switch_to.context(WEBVIEW)
    ios.find_element(AppiumBy.LINK_TEXT, 'Refund').click()


def test_an_assert_on_the_page(ios):
    from test.testios.fake_driver import CONSOLE
    ios.switch_to.context(WEBVIEW)
    ios.logs['safariConsole'].extend(CONSOLE)
    assert ios.find_elements(AppiumBy.CSS_SELECTOR, 'input[name="coupon"]')
'''


class TestARunInTheWebView:

    def test_the_verdicts_and_the_evidence(self, tmp_path, monkeypatch):
        import textwrap
        from appium import webdriver
        from ipandora.core.runner import run
        from ipandora.core.schedule import config
        from ipandora.core.schedule.runtime import Runtime
        from ipandora.core.triage import triage
        monkeypatch.setattr(Runtime, 'settings', config.deep_merge(Runtime.settings, {'ios': {
            'udid': UDID, 'bundle_id': BUNDLE}}))
        monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
        monkeypatch.setattr(webdriver, 'Remote', webdriver.Remote)
        _s = tmp_path / 'suite'
        _s.mkdir()
        (_s / 'test_cart.py').write_text(textwrap.dedent(WEB_SUITE), encoding='utf-8')
        (_s / 'conftest.py').write_text(textwrap.dedent(CONFTEST), encoding='utf-8')
        _result = run(str(_s), persist=False, quiet=True, baseline='')
        _by = {_c.nodeid.split('::')[-1]: _c for _c in _result.cases}
        assert _by['test_the_page_is_there'].outcome == 'passed', _by['test_the_page_is_there'].message
        assert _by['test_the_next_case_starts_in_the_app'].outcome == 'passed', \
            _by['test_the_next_case_starts_in_the_app'].message
        _verdicts = {_f.nodeid.split('::')[-1]: (_f.category, _f.confidence) for _f in triage(_result).findings}
        assert _verdicts == {'test_a_stale_selector_in_the_page': ('harness', 'medium'),
                             'test_an_element_gone_from_the_page': ('unknown', 'low'),
                             # the coupon field is there, under name="coupon": the selector is the test's
                             'test_an_assert_on_the_page': ('harness', 'medium')}
        _kinds = {_a['kind']: _a for _a in _by['test_an_assert_on_the_page'].artifacts}
        assert {'screenshot', 'webview', 'hierarchy', 'console-log'} <= set(_kinds)
        assert 'Uncaught TypeError' in _kinds['console-log']['text']
        assert [_f['context'] for _f in _by['test_a_stale_selector_in_the_page'].locator_failures] == ['web']


class TestWhereACaseStarts:

    def test_an_app_case_in_the_native_context(self):
        from test.testios.fake_driver import WEBVIEW
        _d = FakeDriver()
        _d.in_context = WEBVIEW
        ios.fresh_start(_d)
        assert _d.in_context == 'NATIVE_APP' and _d.calls == [('context', 'NATIVE_APP')]
        ios.fresh_start(_d)                                   # already there: nothing sent
        assert _d.calls == [('context', 'NATIVE_APP')]

    def test_a_website_case_in_the_page_its_cookies_cleared_then_blank(self):
        from test.testios.fake_driver import WEBVIEW
        _d = FakeDriver()                                     # in the native context: into the page first
        ios.fresh_start(_d, browser=True)
        assert _d.in_context == WEBVIEW
        assert _d.calls == [('context', WEBVIEW), ('deleteAllCookies', {}), ('get', {'url': 'about:blank'})]

    def test_a_step_that_fails_is_logged_not_raised(self, caplog):
        _d = FakeDriver()
        _d.in_context = 'WEBVIEW_1'
        _d.broken.add('switchToContext')
        with caplog.at_level('WARNING', logger='ipandora.core.ios'):
            ios.fresh_start(_d)
        assert [_r.getMessage() for _r in caplog.records] == [
            'could not start the case clean (native context): switchToContext failed on the stand-in']
        _d.broken = {'deleteAllCookies'}
        caplog.clear()
        with caplog.at_level('WARNING', logger='ipandora.core.ios'):
            ios.fresh_start(_d, browser=True)
        assert [_r.getMessage() for _r in caplog.records] == [
            'could not start the case clean (Safari): deleteAllCookies failed on the stand-in']
        assert ('get', {'url': 'about:blank'}) not in _d.calls


class TestTheVerdictOnAWebsite:

    def test_it_names_the_website(self):
        from test.testios.fake_driver import PAGE_HTML
        _entry = ios.diagnose('css selector=#pay-now.primary', ['pay-now'], PAGE_HTML, web=True, browser=True)
        assert _entry['browser'] is True and _entry['context'] == 'web'
        _stale = classify('t', 'failed', 'NoSuchElementException', locator_failures=[_entry])
        assert (_stale.category, _stale.confidence) == ('harness', 'medium')
        assert '当时网页的 HTML 里有同名元素 button "pay-now"' in _stale.reason and '网站没有问题' in _stale.reason
        assert 'App' not in _stale.reason
        _gone = classify('t', 'failed', 'NoSuchElementException', locator_failures=[
            ios.diagnose('link text=Refund', ['Refund'], PAGE_HTML, web=True, browser=True)])
        assert _gone.category == 'unknown' and '当时网页的 HTML 里也没有同名元素' in _gone.reason
        assert 'browser' not in ios.diagnose('id=x', ['x'], PAGE_SOURCE)
        _app = classify('t', 'failed', 'NoSuchElementException', locator_failures=[
            ios.diagnose('css selector=#pay-now.primary', ['pay-now'], PAGE_HTML, web=True)])
        assert 'App 没有问题' in _app.reason


SAFARI_SUITE = '''
from appium.webdriver.common.appiumby import AppiumBy


def test_the_site_opens(ios):
    assert ios.current_context.startswith('WEBVIEW')
    ios.get('https://shop.example/cart')
    assert ios.find_elements(AppiumBy.CSS_SELECTOR, '#cart-title')


def test_a_stale_selector_on_the_site(ios):
    ios.get('https://shop.example/cart')
    ios.find_element(AppiumBy.CSS_SELECTOR, '[data-testid="pay"].primary').click()


def test_an_element_gone_from_the_site(ios):
    ios.get('https://shop.example/cart')
    ios.find_element(AppiumBy.LINK_TEXT, 'Refund').click()
'''


class TestARunOnAWebsite:

    def test_safari_the_fresh_start_the_verdicts_and_the_evidence(self, tmp_path, monkeypatch):
        from appium import webdriver
        from ipandora.core.runner import run
        from ipandora.core.schedule import config
        from ipandora.core.schedule.runtime import Runtime
        from ipandora.core.triage import triage
        from test.testios import fake_driver
        del fake_driver.DRIVERS[:]
        monkeypatch.setattr(Runtime, 'settings', config.deep_merge(Runtime.settings, {'ios': {
            'udid': UDID, 'browser': 'Safari'}}))
        monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
        monkeypatch.setattr(webdriver, 'Remote', webdriver.Remote)
        _s = tmp_path / 'suite'
        _s.mkdir()
        (_s / 'test_site.py').write_text(textwrap.dedent(SAFARI_SUITE), encoding='utf-8')
        (_s / 'conftest.py').write_text(textwrap.dedent(CONFTEST), encoding='utf-8')
        _result = run(str(_s), persist=False, quiet=True, baseline='')
        _by = {_c.nodeid.split('::')[-1]: _c for _c in _result.cases}
        assert _by['test_the_site_opens'].outcome == 'passed', _by['test_the_site_opens'].message
        _findings = {_f.nodeid.split('::')[-1]: _f for _f in triage(_result).findings}
        assert {_k: (_f.category, _f.confidence) for _k, _f in _findings.items()} == {
            'test_a_stale_selector_on_the_site': ('harness', 'medium'),
            'test_an_element_gone_from_the_site': ('unknown', 'low')}
        assert '网站没有问题' in _findings['test_a_stale_selector_on_the_site'].reason
        _kinds = {_a['kind'] for _a in _by['test_an_element_gone_from_the_site'].artifacts}
        assert {'screenshot', 'webview', 'hierarchy'} <= _kinds
        _d, = fake_driver.DRIVERS
        assert _d.options.to_capabilities()['browserName'] == 'Safari'
        # no app to start or stop; each case on a blank page, the cookies of the one before cleared first
        assert not [_c for _c in _d.calls if _c[0] in ('terminateApp', 'activateApp')]
        _starts = [_c for _c in _d.calls if _c[0] in ('deleteAllCookies', 'get')]
        assert _starts == [('deleteAllCookies', {}), ('get', {'url': 'about:blank'}),
                           ('get', {'url': 'https://shop.example/cart'})] * 3


class TestWhatMutationTestingFoundInThePage:
    """Pinned after mutation testing of the web view code of core/ios.py (86.3% before these)."""

    def test_the_html_however_it_is_written(self):
        _page = ('<p><span id="x"></span>Refund</p>'          # an element named by its id holds its place
                 '<input name="Coupon"/>'                      # self-closing, XHTML style
                 '<button>Pay <b>now</b></button>'             # text across nested elements
                 '<a href="/t">Terms &amp; conditions</a>'     # a character reference, as the page shows it
                 '<script>var Login = 1;</script><style>Login</style>')
        _found = ios.same_name_html(_page, ['x', 'Refund', 'coupon', 'Pay now', 'Terms & conditions',
                                            'var Login = 1;', 'Login'])
        assert _found == [{'role': 'span', 'name': 'x', 'attribute': 'id'},
                          {'role': 'p', 'name': 'Refund', 'attribute': 'text'},
                          {'role': 'input', 'name': 'Coupon', 'attribute': 'name'},
                          {'role': 'button', 'name': 'Pay now', 'attribute': 'text'},
                          {'role': 'a', 'name': 'Terms & conditions', 'attribute': 'text'}]
        assert ios.same_name_html('<b title="  ">x</b>', ['']) == []

    def test_an_id_of_any_case_in_a_css_selector(self):
        assert ios.names_of('css selector', 'div#PayNow > button') == ['PayNow']

    def test_the_console_entries_however_they_come(self):
        import json as _json
        assert ios.console_text([_json.dumps({'text': 'no level'}), _json.dumps({'level': 'info', 'message': 'old key'}),
                                 'plain text']) == '[log] no level\n[info] old key\nplain text'
        # past the room: errors, warnings and uncaught exceptions are kept first, the rest is the latest
        _loud = [_json.dumps({'level': 'warning', 'text': 'w'})] + ['Uncaught ReferenceError'] + [
            _json.dumps({'level': 'error', 'text': 'e{}'.format(_i)}) for _i in range(ios.CONSOLE_LINES - 3)]
        _quiet = [_json.dumps({'level': 'log', 'text': 'q{}'.format(_i)}) for _i in range(5)]
        _lines = ios.console_text(_loud + _quiet).splitlines()
        assert len(_lines) == ios.CONSOLE_LINES
        assert _lines[:2] == ['[warning] w', 'Uncaught ReferenceError'] and _lines[-1] == '[log] q4'
        assert '[log] q3' not in _lines                       # one line of room left: the latest of the rest

    def test_the_console_artifact(self, on_device):
        from test.testios.fake_driver import CONSOLE, WEBVIEW
        on_device.logs['safariConsole'].extend(CONSOLE)
        on_device.in_context = WEBVIEW
        _a = {_x['kind']: _x for _x in ios.keep_evidence('t::case')}['console-log']
        assert _a['group'] == WEBVIEW and _a['path'].endswith('.console.log')
        with open(_a['path'], encoding='utf-8') as _f:
            assert _f.read() == _a['text'] + '\n'
        on_device.logs['safariConsole'].extend(CONSOLE)
        on_device.in_context = 'NATIVE_APP'                   # back in the app when it failed
        _a = {_x['kind']: _x for _x in ios.keep_evidence('t::case')}['console-log']
        assert _a['group'] == 'webview'

    def test_the_device_log_by_process_pid_and_bundle(self, on_device):
        ios.app_started(ios.current())
        on_device.logs['syslog'].extend(SYSLOG + ['Nov 24 12:00:03 sim runningboardd[9] <Notice>: {} launched'.format(BUNDLE),
                                                  'Nov 24 12:00:04 sim kernel[0] <Notice>: pid [4242] exited',
                                                  'Nov 24 12:00:05 sim Shop[5555] <Notice>: restarted'])
        _text = {_x['kind']: _x for _x in ios.keep_evidence('t::case')}['device-log']['text']
        # each line here is the app's by one mark alone: its bundle id, its pid, its executable name
        assert 'launched' in _text and 'pid [4242] exited' in _text and 'Shop[5555] <Notice>: restarted' in _text
        assert 'OtherApp' not in _text


class TestWhatCR30Found:
    """docs/design/reviews/30-CR30.md"""

    def test_a_web_lookup_is_checked_in_its_own_page_after_the_test_went_back(self, on_device):
        from test.testios.fake_driver import WEBVIEW
        # els = find_elements(css) in the page, back to the app, `assert els`: fails in the native context
        on_device.switch_to.context(WEBVIEW)
        assert not on_device.find_elements(AppiumBy.CSS_SELECTOR, 'input[name="coupon"].big')
        on_device.switch_to.context('NATIVE_APP')
        del on_device.calls[:]
        _out = ios.keep_evidence('t::case', failure='assert []\n +  where [] = find_elements('
                                                    '\'css selector\', \'input[name="coupon"].big\')')
        _f, = recorder.current().locator_failures
        assert (_f['verdict'], _f['context'], _f['identity']) == ('stale_selector', 'web',
                                                                   {'role': 'input', 'name': 'coupon'})
        assert [_a['group'] for _a in _out if _a['kind'] == 'webview'] == [WEBVIEW]
        assert [_c for _c in on_device.calls if _c[0] == 'context'] == [('context', WEBVIEW), ('context', 'NATIVE_APP')]
        assert on_device.in_context == 'NATIVE_APP'

    def test_a_page_that_cannot_be_read_is_not_said_to_lack_the_element(self, on_device):
        from test.testios.fake_driver import WEBVIEW
        on_device.switch_to.context(WEBVIEW)
        with pytest.raises(NoSuchElementException):
            on_device.find_element(AppiumBy.CSS_SELECTOR, '#refund')
        on_device.broken.add('getPageSource')
        _out = ios.keep_evidence('t::case', lookup_failed=True)
        _f, = recorder.current().locator_failures
        assert (_f['verdict'], _f['unchecked']) == ('unknown', True)
        assert not [_a for _a in _out if _a['kind'] in ('webview', 'hierarchy')]
        _reason = classify('t', 'failed', 'NoSuchElementException', locator_failures=[_f]).reason
        assert '没能取到网页的 HTML' in _reason and '也没有' not in _reason
        _native = ios.diagnose('id=x', ['x'], None)
        assert _native['unchecked'] is True and '没能取到控件树' in classify(
            't', 'failed', 'NoSuchElementException', locator_failures=[_native]).reason

    def test_the_native_tree_is_kept_when_the_page_is_gone(self, on_device):
        from appium.webdriver.mobilecommand import MobileCommand
        from test.testios.fake_driver import WEBVIEW
        on_device.switch_to.context(WEBVIEW)
        _execute = on_device.execute

        def execute(command, params=None):
            # the app crashed in the page: the native context answers, the web view is gone
            if command == MobileCommand.SWITCH_TO_CONTEXT and (params or {}).get('name') == WEBVIEW:
                raise RuntimeError('No such context found')
            return _execute(command, params)
        on_device.execute = execute
        _kinds = {_a['kind']: _a for _a in ios.keep_evidence('t::case')}
        assert {'webview', 'hierarchy'} <= set(_kinds)
        with open(_kinds['hierarchy']['path'], encoding='utf-8') as _f:
            assert 'XCUIElementTypeButton' in _f.read()
