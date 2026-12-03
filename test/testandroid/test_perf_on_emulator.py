# -*- coding: utf-8 -*-
"""
@File  : test_perf_on_emulator.py
@Time  : 2026-12-02

App performance on a real device (core/perf.py, docs/design/decisions/20
phase 1 acceptance), against CI's emulator and the system Settings app:

1. a cold start is measurable -- and when its launches spread too wide (on
   CI's shared emulator they often do), the judgement says "measurement
   unstable" and triage blames the environment;
2. a scrolled list gives frame statistics, stable enough to judge;
3. `--update-baseline` accepts them, judgement and baseline together;
4. load on the device (busy loops competing with the app for the CPU) makes
   the frame statistics worse, and the comparison with the baseline fails;
5. a raised baseline is a changed judgement, which --fail-on-weakened stops.

Skipped unless IPANDORA_REQUIRE_EMULATOR (CI: fails without a device) or
IPANDORA_ANDROID_DEVICE (a device you attached) is set.
"""
import json
import os
import textwrap

import pytest

pytest.importorskip('uiautomator2', reason='the `android` extra is not installed')

from test.testandroid.test_on_emulator import REQUIRED, SETTINGS, _device  # noqa: E402

pytestmark = pytest.mark.skipif(not (REQUIRED or os.environ.get('IPANDORA_ANDROID_DEVICE')),
                                reason='no device: set IPANDORA_ANDROID_DEVICE=1 with one attached')

SUITE = '''
import os

from ipandora.core import perf
from ipandora.core.assertion import assert_all

HOG = 'while :; do :; done'


def _scroll(android):
    for _ in range(3):
        android.swipe_ext('up', scale=0.8)
    for _ in range(3):
        android.swipe_ext('down', scale=0.8)


def test_cold_start(android):
    # the emulator was just booted: its first cold starts of Settings are slower (CI 2026-12-03:
    # 1165 and 1177 ms, then 694-1010), so three are warm-up
    starts = perf.cold_start(android, runs=10, warmup=3)
    assert_all(perf.no_regression(starts))


def test_warm_start(android):
    starts = perf.warm_start(android, runs=6)
    assert_all(perf.no_regression(starts))


def test_scroll(android):
    assert android(packageName='com.android.settings').wait(timeout=30)
    loaded = bool(os.environ.get('IPANDORA_PERF_LOAD'))
    if loaded:
        # busy loops at the app's priority, more than the emulator has cores: its threads wait for the CPU
        # each ends by itself after 90 s: on a device this busy, the kill afterwards may not get through
        android.shell(['sh', '-c', 'for i in 1 2 3 4 5 6 7 8; do nohup timeout 90 sh -c "{}" >/dev/null 2>&1 & done'.format(
            HOG)])
    try:
        feed = perf.scenario(android, lambda: _scroll(android), runs=6)
    finally:
        if loaded:
            try:
                android.shell(['pkill', '-f', HOG], timeout=30)
            except Exception:  # noqa: BLE001 -- they end by themselves
                pass
    assert_all(perf.no_regression(feed.frame_p90))
'''


def _records(result):
    return json.dumps({_c.nodeid.split('::')[-1]: [{_k: _r.get(_k) for _k in (
        'key', 'values', 'median', 'spread', 'stable', 'baseline', 'limit', 'regressed')} for _r in _c.perf]
        for _c in result.cases}, ensure_ascii=False, indent=1)


def test_performance_on_the_device(tmp_path, monkeypatch):
    from ipandora.core import perf
    from ipandora.core.runner import inventory, run
    from ipandora.core.schedule import config
    from ipandora.core.schedule.runtime import Runtime
    from ipandora.core.triage import triage
    _d = _device()
    monkeypatch.setattr(Runtime, 'settings', config.deep_merge(Runtime.settings, {'android': {
        'serial': getattr(_d, 'serial', '') or '', 'package': SETTINGS}}))
    monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'conf'))
    monkeypatch.delenv('IPANDORA_PERF_LOAD', raising=False)
    _suite = tmp_path / 'suite'
    _suite.mkdir()
    (_suite / 'test_settings_perf.py').write_text(textwrap.dedent(SUITE), encoding='utf-8')
    _inventory = str(tmp_path / 'conf' / 'judgements.json')

    # 1-2. measurable; with no baseline yet the comparison is a gap, whatever the spread
    _first = run(str(_suite), persist=False, quiet=True, baseline='')
    _by = {_c.nodeid.split('::')[-1]: _c for _c in _first.cases}
    assert all(_c.outcome == 'passed' for _c in _first.cases), [(_c.nodeid, _c.message) for _c in _first.cases]
    _start = _by['test_cold_start'].perf[0]
    assert len(_start['values']) == 7 and all(_v > 0 for _v in _start['values']), _records(_first)
    assert _start['device'].startswith('emulator ') and _start['emulator'], _start['device']
    assert {_r['key'] for _r in _by['test_scroll'].perf} >= {'frame_p90', 'janky_ratio', 'cpu', 'memory'}, \
        _records(_first)
    assert [_c['kind'] for _c in _by['test_cold_start'].checks] == ['gap']
    # CR33: warm starts had never run on a device -- HOME, then `am start -W` with the process alive
    _warm = _by['test_warm_start'].perf[0]
    assert len(_warm['values']) == 5 and all(_v > 0 for _v in _warm['values']), _records(_first)

    # 3. accepted: the judgement inventory and the performance baseline written together. The frames'
    # p90 is stable on this emulator; its cold starts often are not (CI, 2026-12-03: 764-1656 ms,
    # spread 26%; 694-1177 ms, 39%), and then the noise rule must say so -- failed, marked, the environment
    _accepted = run(str(_suite), persist=False, quiet=True, baseline='', update_goldens=True)
    _by = {_c.nodeid.split('::')[-1]: _c for _c in _accepted.cases}
    _scroll = _by['test_scroll']
    assert _scroll.outcome == 'passed' and next(_r for _r in _scroll.perf if _r['key'] == 'frame_p90')['stable'], \
        (_scroll.message, _records(_accepted))
    _findings = {_f.nodeid: _f for _f in triage(_accepted).findings}
    for _name in ('test_cold_start', 'test_warm_start'):
        _start = _by[_name]
        if not _start.perf[0]['stable']:
            assert _start.outcome == 'failed' and perf.UNSTABLE_MARKER in _start.message, _start.message
            _noise = _findings[_start.nodeid]
            assert (_noise.category, _noise.check_sources) == ('environment', ['perf']), _noise.reason
        else:
            assert _start.outcome == 'passed', _start.message
    inventory.save(_inventory, inventory.updated(None, _accepted))
    _perf = perf.baseline_path()
    perf.save_baseline(_perf, perf.updated_baseline(perf.load_baseline(_perf), _accepted))
    _saved = [_m for _cases in perf.load_baseline(_perf)['devices'].values() for _m in _cases.values()]
    assert any('frame_p90' in _m for _m in _saved)
    for _name, _key in (('test_cold_start', 'cold_start'), ('test_warm_start', 'warm_start')):
        assert any(_key in _m for _m in _saved) == _by[_name].perf[0]['stable']      # noise is not recorded

    # 4. under load the frames get worse: a regression, to be confirmed (an emulator)
    monkeypatch.setenv('IPANDORA_PERF_LOAD', '1')
    _loaded = run(str(_suite), persist=False, quiet=True, baseline=_inventory, extra_args=['-k', 'test_scroll'])
    monkeypatch.delenv('IPANDORA_PERF_LOAD')
    _case = _loaded.cases[0]
    _p90 = next(_r for _r in _case.perf if _r['key'] == 'frame_p90')
    assert _case.outcome == 'failed' and _p90.get('regressed'), (_case.message, _records(_loaded))
    _finding = triage(_loaded).findings[0]
    assert (_finding.category, _finding.check_sources) == ('unknown', ['perf']), _finding.reason

    # 5. someone raises the baseline: the judgement changed, --fail-on-weakened would stop it
    _raised = perf.load_baseline(_perf)
    for _cases in _raised['devices'].values():
        for _metrics in _cases.values():
            if 'frame_p90' in _metrics:
                _metrics['frame_p90']['median'] *= 2
    perf.save_baseline(_perf, _raised)
    _again = run(str(_suite), persist=False, quiet=True, baseline=_inventory, extra_args=['-k', 'test_scroll'])
    assert _again.cases[0].outcome == 'passed' and any('帧耗时 p90' in str(_w) for _w in _again.weakened), \
        (_again.cases[0].message, _again.weakened, _records(_again))
