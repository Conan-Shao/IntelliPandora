# -*- coding: utf-8 -*-
"""
@File  : test_on_emulator.py
@Time  : 2026-11-07

Android on a real device (M5b, docs/design/decisions/14 §5): the `android`
fixture, the evidence and the verdicts of core/android.py, through a whole
run, against an emulator -- CI's `android` job boots one with KVM.

The app driven is the system's own Settings, on every image: no third-party
APK is downloaded. Its crash is real: `am crash` makes the system kill it
with a FATAL EXCEPTION, as a bug would.

Skipped unless IPANDORA_REQUIRE_EMULATOR (CI: fails without a device) or
IPANDORA_ANDROID_DEVICE (a device you attached) is set -- elsewhere it does
not even touch adb.
"""
import os
import re
import textwrap

import pytest

pytest.importorskip('uiautomator2', reason='the `android` extra is not installed')

SETTINGS = 'com.android.settings'
REQUIRED = bool(os.environ.get('IPANDORA_REQUIRE_EMULATOR'))

pytestmark = pytest.mark.skipif(not (REQUIRED or os.environ.get('IPANDORA_ANDROID_DEVICE')),
                                reason='no device: set IPANDORA_ANDROID_DEVICE=1 with one attached')

SUITE = '''
import time
import xml.etree.ElementTree as ET

SETTINGS = 'com.android.settings'


def _what_the_tree_shows(android):
    try:
        _nodes = list(ET.fromstring(android.dump_hierarchy()).iter('node'))
    except Exception as exc:  # noqa: BLE001 -- a diagnosis, not the failure
        return 'no tree: {}'.format(exc)
    return '{} nodes, packages {}'.format(len(_nodes), sorted({_n.get('package') for _n in _nodes}))


def _on_screen(android):
    # what is in front instead -- the launcher, a "not responding" dialog -- and what the tree holds:
    # once (2026-12-01) Settings was in front and the tree showed none of it for 30s
    assert android(packageName=SETTINGS).wait(timeout=30), 'Settings did not come up; in front: {}; tree: {}'.format(
        android.app_current(), _what_the_tree_shows(android))
    return ET.fromstring(android.dump_hierarchy())


def _a_name_only_as_text(android):
    # a widget name shown as text and as no content-desc. Settings is up as soon as its window is,
    # before its list is laid out: a tree taken then had no such name, next() raised StopIteration
    # and the case failed before reaching its selector (CI on main, 2026-11-08/09)
    _deadline = time.monotonic() + 30
    while True:
        _root = _on_screen(android)
        _descs = {_n.get('content-desc') for _n in _root.iter('node')}
        _names = [_n.get('text') for _n in _root.iter('node') if _n.get('package') == SETTINGS
                  and (_n.get('text') or '').strip() and _n.get('text') not in _descs]
        if _names:
            return _names[0]
        assert time.monotonic() < _deadline, 'Settings showed no text-only widget in 30s'
        time.sleep(1)


def test_settings_opens(android):
    _on_screen(android)
    assert android.app_current()['package'] == SETTINGS


def test_a_stale_selector(android):
    # a name on the screen, looked for through the wrong attribute: no widget matches, one has that name
    android(description=_a_name_only_as_text(android)).click(timeout=3)


def test_a_widget_gone(android):
    _on_screen(android)
    android(text='ipandora-no-such-widget').click(timeout=3)


def test_an_assert_on_a_stale_selector(android):
    # CR19: the same mistake through `assert ... .exists` -- it was judged a plain assert, a product defect
    _name = _a_name_only_as_text(android)
    assert android(description=_name).exists


def test_the_app_crashed(android):
    _on_screen(android)
    android.shell(['am', 'crash', SETTINGS])
    time.sleep(3)
    assert android.app_current()['package'] == SETTINGS, 'Settings is gone'
'''


def _device():
    import uiautomator2
    try:
        _d = uiautomator2.connect(os.environ.get('ANDROID_SERIAL') or None)
        _d.info
        return _d
    except Exception as exc:  # noqa: BLE001 -- the reason goes into the skip or the failure
        if REQUIRED:
            pytest.fail('IPANDORA_REQUIRE_EMULATOR is set and no device answers: {}'.format(exc))
        pytest.skip('no device answers: {}'.format(exc))


def test_a_run_on_the_device(tmp_path, monkeypatch):
    from ipandora.core.runner import run
    from ipandora.core.schedule import config
    from ipandora.core.schedule.runtime import Runtime
    from ipandora.core.triage import triage
    _d = _device()
    # the log window opens to the millisecond (CR19): the device's `date` must print nanoseconds
    from ipandora.core import android
    assert re.fullmatch(r'\d+\.\d{9}', android._shell(_d, ['date', '+%s.%N']).strip())
    assert re.fullmatch(r'\d+\.\d{3}', android._device_time(_d))
    monkeypatch.setattr(Runtime, 'settings', config.deep_merge(Runtime.settings, {'android': {
        'serial': getattr(_d, 'serial', '') or '', 'package': SETTINGS}}))
    monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
    _suite = tmp_path / 'suite'
    _suite.mkdir()
    (_suite / 'test_settings.py').write_text(textwrap.dedent(SUITE), encoding='utf-8')
    _result = run(str(_suite), persist=False, quiet=True, baseline='')
    _by = {_c.nodeid.split('::')[-1]: _c for _c in _result.cases}
    assert _by['test_settings_opens'].outcome == 'passed', _by['test_settings_opens'].message
    _verdicts = {_f.nodeid.split('::')[-1]: _f for _f in triage(_result).findings}

    def _why(_name):
        # the verdict's reason and the case's own failure: "unknown" alone said nothing of what failed
        return '{}\n--- {} failed with:\n{}'.format(_verdicts[_name].reason, _name, _by[_name].message)
    assert set(_verdicts) == {'test_a_stale_selector', 'test_a_widget_gone', 'test_the_app_crashed',
                              'test_an_assert_on_a_stale_selector'}, {
        _k: _v.reason for _k, _v in _verdicts.items()}
    assert (_verdicts['test_a_stale_selector'].category, _verdicts['test_a_stale_selector'].confidence) == (
        'harness', 'medium'), _why('test_a_stale_selector')
    assert _verdicts['test_a_widget_gone'].category == 'unknown', _why('test_a_widget_gone')
    assert (_verdicts['test_an_assert_on_a_stale_selector'].category,
            _verdicts['test_an_assert_on_a_stale_selector'].confidence) == ('harness', 'medium'), \
        _why('test_an_assert_on_a_stale_selector')
    assert (_verdicts['test_the_app_crashed'].category, _verdicts['test_the_app_crashed'].confidence) == (
        'defect', 'high'), _why('test_the_app_crashed')
    assert _by['test_the_app_crashed'].app_events[0]['kind'] == 'crash'
    assert _by['test_the_app_crashed'].app_events[0]['package'] == SETTINGS
    for _name in ('test_a_widget_gone', 'test_the_app_crashed'):
        _kinds = {_a['kind']: _a for _a in _by[_name].artifacts}
        assert {'screenshot', 'hierarchy', 'device-log'} <= set(_kinds), (_name, list(_kinds))
        with open(_kinds['screenshot']['path'], 'rb') as _f:
            assert _f.read(8) == b'\x89PNG\r\n\x1a\n'
        with open(_kinds['hierarchy']['path'], encoding='utf-8') as _f:
            assert '<hierarchy' in _f.read()
    assert 'FATAL EXCEPTION' in {_a['kind']: _a for _a in _by['test_the_app_crashed'].artifacts}['device-log']['text']
    assert _by['test_settings_opens'].artifacts == []
