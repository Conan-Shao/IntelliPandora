# -*- coding: utf-8 -*-
"""
@File  : test_perf_on_simulator.py
@Time  : 2026-12-03

App performance on a real simulator (core/perf_ios.py, docs/design/decisions/20
phase 2 acceptance), against the system Settings app, through whole runs:

1. cold and warm starts are timed black-box, and measurable;
2. a scrolled list is recorded with Instruments' Animation Hitches template
   through the XCUITest driver -- the server runs with `--allow-insecure
   xcuitest:perf_record` -- and the trace read with `xctrace export` on this
   Mac: the hitches are measured, or a gap that says why (a simulator records
   none). The app's CPU and memory come from its process on the Mac: Activity
   Monitor cannot record a simulator (the first CI run: "Activity monitoring
   service not available on this device");
3. `--update-baseline` accepts the stable series, and the next run judges
   against them, nothing weakened; a noisy series is called unstable, the
   environment's, and not recorded.

What xctrace exported is written to $IPANDORA_XCTRACE_DUMP before anything is
asserted, so the workflow shows the real tables whichever way it ends.

Skipped unless IPANDORA_REQUIRE_SIMULATOR (CI) or IPANDORA_IOS_DEVICE is set.
"""
import json
import os
import textwrap

import pytest

pytest.importorskip('appium', reason='the `ios` extra is not installed')

from test.testios.test_on_simulator import REQUIRED, SERVER, SETTINGS, _server_up  # noqa: E402

pytestmark = pytest.mark.skipif(not (REQUIRED or os.environ.get('IPANDORA_IOS_DEVICE')),
                                reason='no simulator: set IPANDORA_IOS_DEVICE=1 with one booted and Appium running')

SUITE = '''
from ipandora.core import perf
from ipandora.core.assertion import assert_all


def test_cold_start(ios):
    starts = perf.cold_start(ios, runs=6, warmup=2)
    assert_all(perf.no_regression(starts))


def test_warm_start(ios):
    starts = perf.warm_start(ios, runs=6, warmup=2)
    assert_all(perf.no_regression(starts))


def _scroll(ios):
    for _direction in ('up', 'down', 'up', 'down'):
        ios.execute_script('mobile: swipe', {'direction': _direction})


def test_scroll(ios):
    feed = perf.scenario(ios, lambda: _scroll(ios), runs=4)
    assert_all(perf.no_regression(feed.cpu), perf.no_regression(feed.memory), perf.no_regression(feed.hitch_ratio))
'''


def _records(result):
    return json.dumps({_c.nodeid.split('::')[-1]: [{_k: _r.get(_k) for _k in (
        'key', 'values', 'median', 'spread', 'stable', 'baseline', 'limit', 'unavailable', 'method')} for _r in _c.perf]
        for _c in result.cases}, ensure_ascii=False, indent=1)


def _dump(result, label):
    """What xctrace exported and the series measured, for the workflow to print."""
    _to = os.environ.get('IPANDORA_XCTRACE_DUMP')
    if not _to:
        return
    with open(_to, 'a', encoding='utf-8') as _f:
        _f.write('==== {}\n{}\n'.format(label, _records(result)))
        for _c in result.cases:
            if _c.outcome != 'passed':
                _f.write('---- {} {}\n{}\n'.format(_c.nodeid, _c.outcome, _c.message[-3000:]))
            for _path in sorted({_r.get('raw') for _r in _c.perf if _r.get('raw')}):
                try:
                    _text = open(_path, encoding='utf-8').read()
                except OSError as exc:
                    _text = str(exc)
                # the table of contents and the first rows of each table are enough to read a schema
                _f.write('---- {}\n{}\n'.format(_path, _text[:20000]))


def test_performance_on_the_simulator(tmp_path, monkeypatch):
    from ipandora.core import perf
    from ipandora.core.runner import inventory, run
    from ipandora.core.schedule import config
    from ipandora.core.schedule.runtime import Runtime
    from ipandora.core.triage import triage
    _server_up()
    monkeypatch.setattr(Runtime, 'settings', config.deep_merge(Runtime.settings, {'ios': {
        'server': SERVER, 'udid': os.environ.get('IOS_UDID', ''), 'bundle_id': SETTINGS,
        'capabilities': {'appium:wdaLaunchTimeout': 600000, 'appium:wdaConnectionTimeout': 600000,
                         'appium:newCommandTimeout': 600}}}))
    monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'conf'))
    _suite = tmp_path / 'suite'
    _suite.mkdir()
    (_suite / 'test_settings_perf.py').write_text(textwrap.dedent(SUITE), encoding='utf-8')
    _inventory = str(tmp_path / 'conf' / 'judgements.json')

    # 1-2. measurable; no baseline yet, so every comparison is a gap
    _first = run(str(_suite), persist=False, quiet=True, baseline='')
    _dump(_first, 'first run')
    _by = {_c.nodeid.split('::')[-1]: _c for _c in _first.cases}
    assert all(_c.outcome == 'passed' for _c in _first.cases), [(_c.nodeid, _c.message) for _c in _first.cases]
    for _name in ('test_cold_start', 'test_warm_start'):
        _s = _by[_name].perf[0]
        assert len(_s['values']) == 4 and all(_v > 0 for _v in _s['values']), _records(_first)
        assert _s['device'].startswith('simulator ') and _s['emulator'] and _s['method'] == 'black-box', _s
    _scroll = {_r['key']: _r for _r in _by['test_scroll'].perf}
    for _key in ('cpu', 'memory'):
        assert len(_scroll[_key]['values']) == 3 and not _scroll[_key].get('unavailable'), _records(_first)
        assert _scroll[_key]['method'].startswith('ps'), _scroll[_key]
    assert _scroll['memory']['median'] > 1, _records(_first)          # Settings takes more than 1 MB
    # hitches: measured, or a gap saying why -- never silently absent
    assert len(_scroll['hitch_ratio']['values']) == 3 or _scroll['hitch_ratio'].get('unavailable'), \
        _records(_first)
    assert {_a['kind'] for _a in _by['test_scroll'].artifacts} >= {'perf-trace', 'perf-raw'}

    # 3. accepted: stable series into the baseline; noisy ones called so, the environment's, not recorded
    _accepted = run(str(_suite), persist=False, quiet=True, baseline='', update_goldens=True)
    _dump(_accepted, '--update-baseline')
    _findings = {_f.nodeid: _f for _f in triage(_accepted).findings}
    for _c in _accepted.cases:
        _noisy = [_r for _r in _c.perf if not _r['stable'] and not _r.get('unavailable')
                  and len(_r['values']) >= perf.MIN_SAMPLES]
        if _noisy:
            assert _c.outcome == 'failed' and perf.UNSTABLE_MARKER in _c.message, _c.message
            assert _findings[_c.nodeid].category in ('environment', 'unknown'), _findings[_c.nodeid].reason
        else:
            assert _c.outcome == 'passed', (_c.nodeid, _c.message, _records(_accepted))
    inventory.save(_inventory, inventory.updated(None, _accepted))
    _perf = perf.baseline_path()
    perf.save_baseline(_perf, perf.updated_baseline(perf.load_baseline(_perf), _accepted))
    _stable = {(_c.nodeid, _r['key']) for _c in _accepted.cases if _c.outcome == 'passed' for _r in _c.perf
               if _r['stable']}
    assert _stable, _records(_accepted)
    _saved = {(_n, _k) for _cases in perf.load_baseline(_perf)['devices'].values()
              for _n, _metrics in _cases.items() for _k in _metrics}
    assert _stable <= _saved, (_stable, _saved)

    # the next run judges against the baseline: those comparisons are no longer gaps, nothing weakened
    _again = run(str(_suite), persist=False, quiet=True, baseline=_inventory)
    _dump(_again, 'against the baseline')
    _compared = {(_c.nodeid, _r['key']) for _c in _again.cases for _r in _c.perf if _r.get('baseline') is not None}
    assert _stable <= _compared, (_stable, _compared, _records(_again))
    assert not _again.weakened, _again.weakened
