# -*- coding: utf-8 -*-
"""
@File  : test_on_simulator.py
@Time  : 2026-11-24

iOS on a real simulator (M6c, docs/design/decisions/14 §6): the `ios`
fixture, the evidence and the verdicts of core/ios.py, through a whole run,
against an Appium server with the XCUITest driver -- the `iOS acceptance`
workflow boots a simulator on a macOS runner and starts the server from
bench/ios.

The app driven is the system's own Settings (com.apple.Preferences), on every
simulator: no app is downloaded or built. Its crash is real: a simulator's
apps are processes of the Mac, and SIGSEGV to its pid crashes it as a bug
would, with a crash report.

Skipped unless IPANDORA_REQUIRE_SIMULATOR (CI: fails without a server) or
IPANDORA_IOS_DEVICE (a simulator and a server you started) is set --
elsewhere it does not even open a connection.
"""
import json
import os
import textwrap
import urllib.request

import pytest

pytest.importorskip('appium', reason='the `ios` extra is not installed')

SETTINGS = 'com.apple.Preferences'
SERVER = os.environ.get('IPANDORA_APPIUM_SERVER') or 'http://127.0.0.1:4723'
REQUIRED = bool(os.environ.get('IPANDORA_REQUIRE_SIMULATOR'))

pytestmark = pytest.mark.skipif(not (REQUIRED or os.environ.get('IPANDORA_IOS_DEVICE')),
                                reason='no simulator: set IPANDORA_IOS_DEVICE=1 with one booted and Appium running')

SUITE = '''
import os
import signal
import time

from appium.webdriver.common.appiumby import AppiumBy

SETTINGS = 'com.apple.Preferences'
GENERAL = 'label == "General"'
# "General" is a cell of the list; as a switch it is not there: a name on the screen, through the wrong locator
WRONG = '**/XCUIElementTypeSwitch[`label == "General"`]'


def _on_screen(ios):
    # Settings is in front as soon as its window is, before its list is laid out
    _deadline = time.monotonic() + 60
    while not ios.find_elements(AppiumBy.IOS_PREDICATE, GENERAL):
        assert time.monotonic() < _deadline, 'Settings showed no "General" in 60s'
        time.sleep(1)


def test_settings_opens(ios):
    _on_screen(ios)
    assert ios.execute_script('mobile: activeAppInfo')['bundleId'] == SETTINGS


def test_a_stale_locator(ios):
    _on_screen(ios)
    ios.find_element(AppiumBy.IOS_CLASS_CHAIN, WRONG).click()


def test_an_element_gone(ios):
    _on_screen(ios)
    ios.find_element(AppiumBy.ACCESSIBILITY_ID, 'ipandora-no-such-element').click()


def test_an_assert_on_a_stale_locator(ios):
    _on_screen(ios)
    assert ios.find_elements(AppiumBy.IOS_CLASS_CHAIN, WRONG)


def test_the_app_crashed(ios):
    _on_screen(ios)
    _pid = int(ios.execute_script('mobile: activeAppInfo')['pid'])
    os.kill(_pid, signal.SIGSEGV)
    # the crash report is written by the Mac's ReportCrash, some seconds after
    _reports = os.path.expanduser('~/Library/Logs/DiagnosticReports')
    _deadline = time.monotonic() + 90
    _start = time.time() - 5
    while time.monotonic() < _deadline:
        if any(os.path.getmtime(os.path.join(_reports, _f)) > _start and 'Preferences' in _f
               for _f in (os.listdir(_reports) if os.path.isdir(_reports) else [])):
            break
        time.sleep(2)
    assert ios.query_app_state(SETTINGS) == 4, 'Settings is not in front: it crashed'
'''


def _server_up():
    try:
        # bandit B310: a fixed http URL of the local Appium server, not one a user gives
        with urllib.request.urlopen(SERVER.rstrip('/') + '/status', timeout=10) as _r:  # nosec B310
            return json.loads(_r.read().decode('utf-8'))
    except Exception as exc:  # noqa: BLE001 -- the reason goes into the skip or the failure
        if REQUIRED:
            pytest.fail('IPANDORA_REQUIRE_SIMULATOR is set and no Appium server answers at {}: {}'.format(SERVER, exc))
        pytest.skip('no Appium server answers at {}: {}'.format(SERVER, exc))


def test_a_run_on_the_simulator(tmp_path, monkeypatch):
    from ipandora.core.runner import run
    from ipandora.core.schedule import config
    from ipandora.core.schedule.runtime import Runtime
    from ipandora.core.triage import triage
    _server_up()
    monkeypatch.setattr(Runtime, 'settings', config.deep_merge(Runtime.settings, {'ios': {
        'server': SERVER, 'udid': os.environ.get('IOS_UDID', ''), 'bundle_id': SETTINGS,
        # the first session builds WebDriverAgent with xcodebuild: minutes on a fresh runner
        'capabilities': {'appium:wdaLaunchTimeout': 600000, 'appium:wdaConnectionTimeout': 600000,
                         'appium:newCommandTimeout': 600}}}))
    monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
    _suite = tmp_path / 'suite'
    _suite.mkdir()
    (_suite / 'test_settings.py').write_text(textwrap.dedent(SUITE), encoding='utf-8')
    _result = run(str(_suite), persist=False, quiet=True, baseline='')
    _by = {_c.nodeid.split('::')[-1]: _c for _c in _result.cases}
    assert _by['test_settings_opens'].outcome == 'passed', _by['test_settings_opens'].message
    _verdicts = {_f.nodeid.split('::')[-1]: _f for _f in triage(_result).findings}

    def _why(_name):
        return '{}\n--- {} failed with:\n{}'.format(_verdicts[_name].reason, _name, _by[_name].message)
    assert set(_verdicts) == {'test_a_stale_locator', 'test_an_element_gone', 'test_an_assert_on_a_stale_locator',
                              'test_the_app_crashed'}, {_k: _v.reason for _k, _v in _verdicts.items()}
    assert (_verdicts['test_a_stale_locator'].category, _verdicts['test_a_stale_locator'].confidence) == (
        'harness', 'medium'), _why('test_a_stale_locator')
    assert _verdicts['test_an_element_gone'].category == 'unknown', _why('test_an_element_gone')
    assert (_verdicts['test_an_assert_on_a_stale_locator'].category,
            _verdicts['test_an_assert_on_a_stale_locator'].confidence) == ('harness', 'medium'), \
        _why('test_an_assert_on_a_stale_locator')
    assert (_verdicts['test_the_app_crashed'].category, _verdicts['test_the_app_crashed'].confidence) == (
        'defect', 'high'), _why('test_the_app_crashed')
    assert _by['test_the_app_crashed'].app_events[0]['package'] == SETTINGS
    for _name in ('test_an_element_gone', 'test_the_app_crashed'):
        _kinds = {_a['kind']: _a for _a in _by[_name].artifacts}
        assert {'screenshot', 'hierarchy'} <= set(_kinds), (_name, list(_kinds))
        with open(_kinds['screenshot']['path'], 'rb') as _f:
            assert _f.read(8) == b'\x89PNG\r\n\x1a\n'
        with open(_kinds['hierarchy']['path'], encoding='utf-8') as _f:
            assert 'XCUIElementType' in _f.read()
    assert _by['test_settings_opens'].artifacts == []
