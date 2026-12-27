# -*- coding: utf-8 -*-
"""
@File  : perf.py
@Time  : 2026-12-02

App performance, measured inside the end-to-end cases and written as
judgements (docs/design/decisions/20). Phase 1: Android, through the shell
commands the system itself has -- `am start -W`, `dumpsys gfxinfo`,
`dumpsys meminfo`, /proc -- run by uiautomator2 on the case's device.
Nothing is installed on the device.

    from ipandora.core import perf

    def test_cold_start(android):
        starts = perf.cold_start(android)                  # 7 launches, the first a warm-up
        assert_all(starts.at_most(800), perf.no_regression(starts))

    def test_feed(android):
        feed = perf.scenario(android, lambda: android.swipe_ext('up'), runs=5)
        assert_all(feed.janky_ratio.at_most(0.05), perf.no_regression(feed.frame_p90))

What it adds to the numbers:

1. **Never one measurement.** Every metric is a series of samples; the
   judgement is on the median, and the spread (interquartile range over the
   median) decides whether the series says anything. Over UNSTABLE_SPREAD, and
   over the metric's floor (FLOOR, the least change that counts), it is "测量不稳定": the judgement fails with that marker and triage blames the
   environment, not the product. Fewer than MIN_SAMPLES samples are no
   judgement at all: a gap.
2. **Baselines per device.** conf/perf_baseline.json holds, per device
   signature (maker, model, Android version; an emulator is its own kind),
   per case, per metric, the median a reviewed run accepted
   (`ipandora run --update-baseline`). `no_regression` compares with the
   baseline of the device the case runs on; there is none, it is a gap, not
   a pass. A regression is past the relative tolerance (15% on a device, 30%
   on an emulator) *and* past the metric's absolute floor.
3. **The baseline is in the claim.** `冷启动中位数 <= max(基准 612 ms x 1.15,
   基准 + 50 ms)（Google Pixel 7 / Android 14）`: a baseline raised or a
   tolerance widened changes the claim, and --fail-on-weakened stops it like
   any changed judgement. The measured median is in the evidence (`expr`),
   which the judgement inventory does not compare.
4. **Evidence.** Each series is recorded with the case (the report shows a
   performance table), and the raw output of every command is kept as a file.
"""
import json
import math
import os
import re
import statistics
import threading
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Dict, List, Optional, Union

from ipandora.core.assertion.check import Check, Kind, Source
from ipandora.core.evidence import recorder
from ipandora.core.perf_web import Throttle  # perf.Throttle(...): a web measurement's throttle

SOURCE = Source.PERF
"""The judgement dimension of every performance check (Check.src)."""

RUNS = 7
"""Cold and warm starts measured by default; the first is a warm-up and is not counted."""

SCENARIO_RUNS = 5
"""Times a scenario runs by default; the first is a warm-up and is not counted."""

MIN_SAMPLES = 3
"""Fewer counted samples than this are no judgement: a gap."""

UNSTABLE_SPREAD = 0.25
"""Interquartile range over the median past which a series is too noisy to judge."""

TOLERANCE = {'device': 0.15, 'emulator': 0.30, 'browser': 0.20}
"""How much slower than the baseline's median still holds, by kind of device (a browser: core/perf_web.py)."""

FLOOR = {'cold_start': 50.0, 'warm_start': 50.0, 'frame_p50': 2.0, 'frame_p90': 2.0, 'frame_p99': 4.0,
         'hitch_ratio': 2.0, 'hitches': 2.0,
         'janky_ratio': 0.02, 'memory': 5.0, 'cpu': 5.0,
         'ttfb': 50.0, 'fcp': 50.0, 'lcp': 50.0, 'load': 50.0, 'tbt': 50.0, 'inp': 16.0, 'blocking': 50.0, 'cls': 0.01,
         'transfer': 10.0}
"""The least change, in the metric's unit, that counts as a regression however small the baseline."""

UNSTABLE_MARKER = '测量不稳定'
FAILED_MARKER = '性能采集失败'
"""In a PerfError: a command did not give what it should. Triage: not a performance verdict."""

BASELINE_NAME = 'perf_baseline.json'
SETTLE = 1.0
"""Seconds between two launches, so the previous one has finished its work."""


UNIT_NAMES = {'ratio': '比例', 'score': '分值'}
"""How a unit reads in a claim, where it is not a unit of measure."""


def shown(value: float, unit: str) -> str:
    """A value as judgements and the report write it: 8.3% for a ratio, 0.042 for a score, 612 ms."""
    if unit == 'ratio':
        return '{:.1f}%'.format(value * 100)
    if unit == 'score':
        return '{:.3f}'.format(value)
    return '{:g} {}'.format(round(value, 1), unit)


class PerfError(RuntimeError):
    """A measurement could not be taken: the command failed, or its output is not what it should be."""

    def __init__(self, message: str):
        super().__init__('{}: {}'.format(FAILED_MARKER, message))


# -- what the commands print -------------------------------------------------------------------------

def parse_start(output: str) -> Dict[str, Any]:
    """`am start -W`: {'total': ms, 'state': COLD|WARM|HOT|''}. PerfError when it did not start."""
    _status = re.search(r'^Status:\s*(\S+)', output or '', re.M)
    _total = re.search(r'^TotalTime:\s*(\d+)', output or '', re.M)
    if not _total or (_status and _status.group(1).lower() != 'ok'):
        _lines = [_l.strip() for _l in (output or '').splitlines()]
        # "Error: Activity class {...} does not exist." says why; "Error type 3" does not
        _first = next((_l for _l in _lines if _l.startswith('Error:')), '') or \
            next((_l for _l in _lines if _l.startswith(('Error', 'Status'))), '')
        raise PerfError('am start gave no launch time{}'.format(' ({})'.format(_first.strip()) if _first else ''))
    if int(_total.group(1)) == 0:
        # what the system answers when the activity was in front already: 0 ms is within any budget (35 §A4)
        raise PerfError('am start launched nothing: the activity was in front already (TotalTime: 0)')
    _state = re.search(r'^LaunchState:\s*(\S+)', output, re.M)
    return {'total': float(_total.group(1)), 'state': _state.group(1).upper() if _state else ''}


def parse_activity(output: str) -> str:
    """`cmd package resolve-activity --brief`: the component on its last line, '' when none."""
    _lines = [_l.strip() for _l in (output or '').splitlines() if '/' in _l and ' ' not in _l.strip()]
    return _lines[-1] if _lines else ''


def parse_frames(output: str) -> Dict[str, float]:
    """
    `dumpsys gfxinfo <package>`: total frames, janky frames, and the 50th / 90th / 99th
    percentile frame times (ms), of the first process listed. {} when it rendered nothing.
    """
    _total = re.search(r'^\s*Total frames rendered:\s*(\d+)', output or '', re.M)
    if not _total or int(_total.group(1)) == 0:
        return {}
    _out = {'frames': float(_total.group(1))}
    # "Janky frames: 10 (8.33%)" -- not "Janky frames (legacy):"
    _janky = re.search(r'^\s*Janky frames:\s*(\d+)', output, re.M)
    if _janky:
        _out['janky'] = float(_janky.group(1))
        _out['janky_ratio'] = _out['janky'] / _out['frames']
    for _p in ('50', '90', '99'):
        _m = re.search(r'^\s*{}th percentile:\s*(\d+(?:\.\d+)?)ms'.format(_p), output, re.M)
        if _m:
            _out['frame_p' + _p] = float(_m.group(1))
    return _out


def parse_memory(output: str) -> Optional[float]:
    """
    `dumpsys meminfo <package>`: the process's total PSS, in KB. Newer systems print it in the
    App Summary (`TOTAL PSS:` or `TOTAL:`), all of them in the table's `TOTAL` row. None: no process.
    """
    for _pattern in (r'TOTAL PSS:\s*(\d+)', r'^\s*TOTAL:\s*(\d+)', r'^\s*TOTAL\s+(\d+)'):
        _m = re.search(_pattern, output or '', re.M)
        if _m:
            return float(_m.group(1))
    return None


def parse_cpu_ticks(stat: str) -> Optional[int]:
    """/proc/<pid>/stat: utime + stime in clock ticks. The name (field 2) may hold spaces: read after it."""
    _rest = (stat or '').rsplit(')', 1)
    if len(_rest) != 2:
        return None
    _fields = _rest[1].split()
    # after the name: state is field 3, utime 14 and stime 15 -- indexes 11 and 12 here
    try:
        return int(_fields[11]) + int(_fields[12])
    except (IndexError, ValueError):
        return None


# -- the device ----------------------------------------------------------------------------------------

def _shell(device, args: List[str], timeout: float = 60) -> str:
    _out = device.shell(args, timeout=timeout)
    return str(getattr(_out, 'output', _out) or '')


INFO_ATTR = '_ipandora_perf_device'
_lock = threading.Lock()


def device_info(device) -> Dict[str, Any]:
    """
    {'signature', 'emulator'} of the device: what a baseline is kept for. Asked once per
    connection and kept on it, not in a table keyed by serial (CR33): a process that serves
    many runs -- the MCP server -- saw another device under the same serial (`emulator-5554`
    is every first emulator) and compared it with the first one's baselines.
    """
    with _lock:
        _cached = getattr(device, INFO_ATTR, None)
    if isinstance(_cached, dict):
        return _cached
    from ipandora.core import perf_ios
    if perf_ios.is_ios(device):
        _info = perf_ios.device_info(device)
        with _lock:
            try:
                setattr(device, INFO_ATTR, _info)
            except (AttributeError, TypeError):
                pass
        return _info

    def _prop(name):
        try:
            return _shell(device, ['getprop', name], timeout=10).strip()
        except Exception:  # noqa: BLE001 -- an unknown property is an empty one
            return ''
    _emulator = '1' in (_prop('ro.kernel.qemu'), _prop('ro.boot.qemu'))
    _maker, _model, _release = _prop('ro.product.manufacturer'), _prop('ro.product.model'), \
        _prop('ro.build.version.release')
    _name = ' '.join(_p for _p in (_maker, _model) if _p) or 'unknown device'
    _info = {'signature': '{}{} / Android {}'.format('emulator ' if _emulator else '', _name, _release or '?'),
             'emulator': _emulator}
    with _lock:
        try:
            setattr(device, INFO_ATTR, _info)
        except (AttributeError, TypeError):
            pass                     # a device object that takes no attribute is asked again next time
    return _info


def _package(package: str) -> str:
    if package:
        return package
    from ipandora.core import android
    _s = android.current()
    if _s is not None and _s.package:
        return _s.package
    _configured = str(android.settings().get('package') or '')
    if not _configured:
        raise ValueError('perf: no app to measure -- configure `android.package` or pass package=')
    return _configured


def app_version(device, package: str) -> str:
    """The app's versionName (`dumpsys package`): kept with a baseline, never compared."""
    try:
        _out = _shell(device, ['dumpsys', 'package', package], timeout=20)
    except Exception:  # noqa: BLE001 -- recorded for the reader only
        return ''
    _m = re.search(r'versionName=(\S+)', _out)
    return _m.group(1) if _m else ''


def _launcher(device, package: str) -> str:
    _out = _shell(device, ['cmd', 'package', 'resolve-activity', '--brief', '-c',
                           'android.intent.category.LAUNCHER', package], timeout=20)
    _component = parse_activity(_out)
    if not _component:
        raise PerfError('no launcher activity for {}; pass activity='.format(package))
    return _component


def _component(package: str, activity: str) -> str:
    if '/' in activity:
        return activity
    return '{}/{}'.format(package, activity)


def _followed(device, package: str) -> None:
    """The app's process changed: the crash evidence of the case follows the new one (core/android.py)."""
    from ipandora.core import android
    _s = android.current()
    if _s is not None and _s.package == package:
        _s.pids = android._pids(device, package)


# -- a series of samples -------------------------------------------------------------------------------

@dataclass
class Samples:
    """One metric, measured several times on one device."""
    key: str
    """What the baseline keeps it under, within the case: cold_start, frame_p90, ..."""
    name: str
    """How it reads in a judgement: 冷启动, 帧耗时 p90, ..."""
    unit: str
    values: List[float]
    device: Dict[str, Any] = field(default_factory=dict)
    record: Dict[str, Any] = field(default_factory=dict, repr=False)
    """What the case's evidence holds for it; judgements made from it add to it."""
    unavailable: str = ''
    """Why this metric could not be measured here (iOS: no Mac to read the trace, no such data in it): a gap."""

    @property
    def n(self) -> int:
        return len(self.values)

    @property
    def median(self) -> Optional[float]:
        return statistics.median(self.values) if self.values else None

    @property
    def low(self) -> Optional[float]:
        return min(self.values) if self.values else None

    @property
    def high(self) -> Optional[float]:
        return max(self.values) if self.values else None

    @property
    def iqr(self) -> Optional[float]:
        if self.n < 2:
            return None
        _q = statistics.quantiles(self.values, n=4, method='inclusive')
        return _q[2] - _q[0]

    @property
    def spread(self) -> Optional[float]:
        """Interquartile range over the median; None with fewer than MIN_SAMPLES samples."""
        if self.n < MIN_SAMPLES:
            return None
        _m = self.median
        if not _m:
            return 0.0 if self.iqr == 0 else float('inf')
        return self.iqr / abs(_m)

    @property
    def floor(self) -> float:
        """The least change of this metric that counts (FLOOR), in its unit."""
        return FLOOR.get(_suffix(self.key), 0.0)

    @property
    def stable(self) -> bool:
        """
        The interquartile range within UNSTABLE_SPREAD of the median, or within the metric's
        floor -- the shape of the regression limit, max(baseline x tolerance, baseline + floor).
        A spread smaller than the least change that counts cannot hide one: 16, 16, 32 ms of a
        page that paints in a frame or two is one frame apart, and read as 50% (CR39).
        """
        if self.spread is None:
            return False
        return self.spread <= UNSTABLE_SPREAD or self.iqr <= self.floor

    @property
    def emulator(self) -> bool:
        return bool(self.device.get('emulator'))

    @property
    def kind(self) -> str:
        """What TOLERANCE it is judged with: device, emulator, or browser."""
        return self.device.get('kind') or ('emulator' if self.emulator else 'device')

    def _value(self, value: float) -> str:
        return shown(value, self.unit)

    def evidence(self) -> str:
        """The measurement, for a judgement's expr."""
        if not self.values:
            return '没有样本'
        _text = '中位数 {}（{} 次，{}–{}，离散 {}）'.format(
            self._value(self.median), self.n, self._value(self.low), self._value(self.high),
            '{:.0%}'.format(self.spread) if self.spread is not None else '—')
        # a page that sent the browser on -- to a login page, say -- is what was measured (CR89)
        return _text + ('，页面跳转到了 {}'.format(self.record['landed']) if self.record.get('landed') else '')

    def _unmeasured(self, claim: str) -> Optional[Check]:
        if not self.unavailable:
            return None
        return Check(name='{}：没有测到'.format(self.name), ok=True, expr=self.unavailable, src=SOURCE,
                     kind=Kind.GAP, claim=claim)

    def _blocked(self, claim: str) -> Optional[Check]:
        """No judgement from this series: not measured or too few samples (a gap), or too noisy (failed, marked)."""
        if self.unavailable:
            return self._unmeasured(claim)
        if self.n < MIN_SAMPLES:
            return Check(name='{}：样本太少（{} 次，至少 {} 次）'.format(self.name, self.n, MIN_SAMPLES), ok=True,
                         expr=self.evidence(), src=SOURCE, kind=Kind.GAP, claim=claim)
        if not self.stable:
            return Check(name='{}中位数'.format(self.name), ok=False, src=SOURCE, claim=claim,
                         expr='{}：四分位距 {}，是中位数的 {:.0%}，超过 {:.0%}{}；{}'.format(
                             UNSTABLE_MARKER, self._value(self.iqr), self.spread, UNSTABLE_SPREAD,
                             '，也超过这项指标的下限 {}'.format(self._value(self.floor)) if self.floor else '',
                             self.evidence()))
        return None

    def at_most(self, budget: float, label: str = '') -> Check:
        """The median within an absolute budget, in the metric's unit (a ratio for janky_ratio)."""
        # the unit in the subject and a bare number after the operator, so the judgement inventory reads the
        # bound: with `<= 800 ms` it could not, and a budget tightened to 700 was gated as changed (CR33)
        if self.unit == 'ratio' and budget >= 1:
            raise ValueError('perf: a budget for {} is a ratio, below 1 (0.05 is 5%): {:g} holds whatever is measured'
                             .format(self.name, float(budget)))
        _claim = '{}中位数（{}） <= {:g}'.format(label or self.name, UNIT_NAMES.get(self.unit, self.unit),
                                            float(budget))
        # not `or`: a Check is falsy when it does not hold
        _check = self._blocked(_claim)
        # noise leaves open which side of the budget the median is on -- not when every sample is on one side
        _all = not self.unavailable and self.n >= MIN_SAMPLES and (self.high <= budget or self.low > budget)
        if _check is None or _all:
            _check = Check(name='{}中位数'.format(label or self.name), ok=self.median <= budget,
                           expr='{}，预算 {}{}'.format(
                               self.evidence(), self._value(budget),
                               '' if self.stable else '（离散大，但每一次都在预算{}）'.format(
                                   '以内' if self.high <= budget else '以外')), src=SOURCE, claim=_claim)
        self.record.setdefault('budgets', []).append({'budget': budget, 'ok': _check.ok, 'gap': _check.is_gap})
        return _check


def _record(samples: Samples, raw: str = '') -> Samples:
    """The series into the case's evidence, the raw output into a file next to the other artifacts."""
    samples.record.update({
        'key': samples.key, 'name': samples.name, 'unit': samples.unit, 'values': list(samples.values),
        'median': samples.median, 'low': samples.low, 'high': samples.high,
        # an infinite spread (a median of 0 with runs that were not) is unstable all the same; written as
        # Infinity it made the report's JSON something a strict parser rejects (CR33)
        'spread': samples.spread if samples.spread is None or math.isfinite(samples.spread) else None,
        'stable': samples.stable, 'device': samples.device.get('signature', ''), 'emulator': samples.emulator,
        'kind': samples.kind})
    if samples.unavailable:
        samples.record['unavailable'] = samples.unavailable
    if raw:
        _path = _raw_file(samples.key, raw)
        if _path:
            samples.record['raw'] = _path
            recorder.add_artifact({'kind': 'perf-raw', 'path': _path, 'group': samples.key})
    recorder.add_perf(samples.record)
    return samples


def _raw_file(key: str, raw: str) -> str:
    from ipandora.core import android
    _evidence = recorder.current()
    _nodeid = getattr(_evidence, 'nodeid', '') or 'case'
    _path = os.path.join(android._artifacts_dir(), '{}-{}-{}.txt'.format(
        android._slug(_nodeid), key, int(time.time() * 1000)))
    try:
        with open(_path, 'w', encoding='utf-8') as _f:
            _f.write(raw)
    except OSError:
        return ''
    return os.path.abspath(_path)


# -- measurements --------------------------------------------------------------------------------------

def _check_runs(runs: int, warmup: int) -> None:
    if warmup < 1 or runs <= warmup:
        raise ValueError('perf: runs ({}) must be more than warmup ({}), and warmup at least 1 -- '
                         'the first run is always a warm-up'.format(runs, warmup))


def _taken(keys, how: str) -> None:
    """
    Two measurements of one case under one key share one baseline, and the later one's median is what is
    kept: the page or launch that got slower is compared with the other's (35 §A4; for the web, CR39).
    """
    _have = {_r.get('key') for _r in getattr(recorder.current(), 'perf', None) or () if isinstance(_r, dict)}
    _clash = sorted(_have & set(keys))
    if _clash:
        raise ValueError('perf: this case has already measured {} -- give each measurement its own {}'.format(
            ', '.join(_clash), how))


def _starts(device, key: str, name: str, cold: bool, runs: int, package: str, activity: str,
            settle: float, warmup: int = 1) -> Samples:
    _check_runs(runs, warmup)
    _taken([key], "key= (key='login_cold_start')")
    _pkg = _package(package)
    _comp = _component(_pkg, activity) if activity else _launcher(device, _pkg)
    _info = device_info(device)
    _values, _raw = [], []
    try:
        if not cold:
            # warm: the process is there, the activity is not in front
            _shell(device, ['am', 'start', '-W', '-n', _comp])
        for _i in range(runs):
            if cold:
                _args = ['am', 'start', '-W', '-S', '-n', _comp]
            else:
                _shell(device, ['input', 'keyevent', 'KEYCODE_HOME'], timeout=10)
                time.sleep(settle)
                _args = ['am', 'start', '-W', '-n', _comp]
            _out = _shell(device, _args)
            _raw.append('$ {}\n{}'.format(' '.join(_args), _out))
            _start = parse_start(_out)
            if _i >= warmup:
                _values.append(_start['total'])
            time.sleep(settle)
    except PerfError:
        # what the device answered is the evidence of why it could not be measured
        _path = _raw_file(key, '\n'.join(_raw))
        if _path:
            recorder.add_artifact({'kind': 'perf-raw', 'path': _path, 'group': key})
        raise
    finally:
        _followed(device, _pkg)
    _samples = Samples(key=key, name=name, unit='ms', values=_values, device=_info)
    _samples.record['app_version'] = app_version(device, _pkg)
    return _record(_samples, '\n'.join(_raw))


def cold_start(device, runs: int = RUNS, package: str = '', activity: str = '', key: str = 'cold_start',
               name: str = '', settle: float = SETTLE, warmup: int = 1, until=None) -> Samples:
    """
    `runs` cold launches of the app, the first a warm-up (the first `warmup`: a device just
    booted is slower for its first few launches); the launch times in ms. The app is left running.

    Android: `am start -W -S` (the process killed first). `package` defaults to the case's app,
    `activity` to its launcher activity.

    iOS (an Appium driver): black-box timing -- `terminate_app`, then `activate_app` until the
    app is in front, or until the element `until` = (by, value) appears. `package` is the
    bundle id, by default the case's (core/perf_ios.py).
    """
    from ipandora.core import perf_ios
    if perf_ios.is_ios(device):
        return perf_ios.launches(device, key, name or '冷启动（黑盒计时）', True, runs, warmup, package, until, settle)
    if until is not None:
        raise ValueError('perf: until= is for iOS; on Android the launch ends at the first frame (am start -W)')
    return _starts(device, key, name or '冷启动', True, runs, package, activity, settle, warmup)


def warm_start(device, runs: int = RUNS, package: str = '', activity: str = '', key: str = 'warm_start',
               name: str = '', settle: float = SETTLE, warmup: int = 1, until=None) -> Samples:
    """
    `runs` warm launches: the app sent to the background (the Home button) and started again with
    its process alive. The first is a warm-up. Android may report these as HOT; on iOS they are
    timed black-box, as cold_start.
    """
    from ipandora.core import perf_ios
    if perf_ios.is_ios(device):
        return perf_ios.launches(device, key, name or '温启动（黑盒计时）', False, runs, warmup, package, until, settle)
    if until is not None:
        raise ValueError('perf: until= is for iOS; on Android the launch ends at the first frame (am start -W)')
    return _starts(device, key, name or '温启动', False, runs, package, activity, settle, warmup)


def _pid(device, package: str) -> str:
    _out = _shell(device, ['pidof', package], timeout=10).split()
    return _out[0] if _out else ''


def _ticks(device, pid: str) -> Optional[int]:
    if not pid:
        return None
    return parse_cpu_ticks(_shell(device, ['cat', '/proc/{}/stat'.format(pid)], timeout=10))


def _hz(device) -> int:
    try:
        return int(_shell(device, ['getconf', 'CLK_TCK'], timeout=10).strip())
    except (ValueError, Exception):  # noqa: BLE001 -- Linux's USER_HZ is 100 nearly everywhere
        return 100


class Scenario:
    """The metrics of a scenario run several times: each a Samples."""

    METRICS = (('janky_ratio', '卡顿帧比例', 'ratio'), ('frame_p50', '帧耗时 p50', 'ms'),
               ('frame_p90', '帧耗时 p90', 'ms'), ('frame_p99', '帧耗时 p99', 'ms'),
               ('cpu', 'CPU 占用', '%'), ('memory', '内存（PSS）', 'MB'))

    def __init__(self, series: Dict[str, Samples]):
        self.series = series

    def __getattr__(self, key):
        _series = self.__dict__.get('series', {})
        if key in _series:
            return _series[key]
        raise AttributeError('{}: not measured -- {}'.format(key, ', '.join(sorted(_series)) or 'nothing'))


def scenario(device, action: Callable[[], Any], runs: int = SCENARIO_RUNS, package: str = '',
             prefix: str = '', label: str = '', warmup: int = 1, templates=None) -> Scenario:
    """
    Run `action` `runs` times (the first a warm-up) and measure each run: its frames
    (`dumpsys gfxinfo`, reset before), the app's CPU over it (/proc, utime + stime over the
    run's wall time, in % of one core) and its PSS after it (MB). Each metric is a Samples:
    `.janky_ratio`, `.frame_p50`, `.frame_p90`, `.frame_p99`, `.cpu`, `.memory`. A metric
    the app gave no data for (no frame rendered) is left out. `prefix` keeps two scenarios
    of one case apart in the baseline; `label` prefixes their names.

    iOS (an Appium driver): each run is recorded with Instruments' templates (`templates`; by
    default Activity Monitor and Animation Hitches on a device): `.cpu` (mean %), `.memory` (peak
    physical footprint, MB), `.hitch_ratio` (ms of hitches per second) and `.hitches`. On a
    simulator, which Activity Monitor cannot record, CPU and memory come from the app's process
    on the Mac (`ps`: CPU time over the run, resident memory after it). A metric that could not
    be read -- no Mac here to export the trace, no hitches on a simulator -- is a gap saying why
    (core/perf_ios.py).
    """
    from ipandora.core import perf_ios
    if perf_ios.is_ios(device):
        return perf_ios.scenario(device, action, runs, warmup, package, prefix, label, templates)
    if templates is not None:
        raise ValueError('perf: templates= is for iOS (Instruments templates)')
    _check_runs(runs, warmup)
    _taken([prefix + _m[0] for _m in Scenario.METRICS], "prefix= (prefix='feed_')")
    _pkg = _package(package)
    _info = device_info(device)
    _hz_ = _hz(device)
    _values: Dict[str, List[float]] = {}
    _raw = []
    for _i in range(runs):
        _shell(device, ['dumpsys', 'gfxinfo', _pkg, 'reset'], timeout=20)
        _pid_ = _pid(device, _pkg)
        _t0, _c0 = time.monotonic(), _ticks(device, _pid_)
        action()
        _t1, _c1 = time.monotonic(), _ticks(device, _pid_)
        _frames_out = _shell(device, ['dumpsys', 'gfxinfo', _pkg], timeout=20)
        _mem_out = _shell(device, ['dumpsys', 'meminfo', _pkg], timeout=30)
        _raw.append('# run {}\n$ dumpsys gfxinfo {}\n{}\n$ dumpsys meminfo {}\n{}'.format(
            _i + 1, _pkg, _frames_out, _pkg, _mem_out))
        if _i < warmup:
            continue
        _run = dict(parse_frames(_frames_out))
        if _c0 is not None and _c1 is not None and _t1 > _t0 and _pid_ == _pid(device, _pkg):
            _run['cpu'] = 100.0 * (_c1 - _c0) / _hz_ / (_t1 - _t0)
        _pss = parse_memory(_mem_out)
        if _pss is not None:
            _run['memory'] = _pss / 1024.0
        for _k, _v in _run.items():
            _values.setdefault(_k, []).append(_v)
    _raw_path_text = '\n'.join(_raw)
    if not _values:
        # no frame, no CPU time, no PSS in any counted run: the app had no process to measure
        _path = _raw_file((prefix or 'scenario').rstrip('_'), _raw_path_text)
        if _path:
            recorder.add_artifact({'kind': 'perf-raw', 'path': _path, 'group': (prefix or 'scenario').rstrip('_')})
        raise PerfError('{} gave no frames, CPU time or memory -- is the app running?'.format(_pkg))
    _series = {}
    for _key, _name, _unit in Scenario.METRICS:
        if _key not in _values:
            continue
        _series[_key] = Samples(key=prefix + _key, name='{}{}'.format(label, _name), unit=_unit,
                                values=_values[_key], device=_info)
    # one raw file for the scenario, linked from each of its series
    _path = _raw_file((prefix or 'scenario').rstrip('_'), _raw_path_text) if _series else ''
    if _path:
        recorder.add_artifact({'kind': 'perf-raw', 'path': _path, 'group': (prefix or 'scenario').rstrip('_')})
    _version = app_version(device, _pkg) if _series else ''
    for _s in _series.values():
        _s.record['app_version'] = _version
        _record(_s)
        if _path:
            _s.record['raw'] = _path
    return Scenario(_series)


# -- web pages ------------------------------------------------------------------------------------------

def page_load(page, url: str = '', runs: int = SCENARIO_RUNS, cache: str = 'cold', prefix: str = '', label: str = '',
              warmup: int = 1, wait_until: str = 'load', settle: Optional[float] = None,
              throttle: Union[None, str, Throttle] = None) -> Scenario:
    """
    A web page loaded `runs` times in the case's Playwright page (the first a warm-up): `.ttfb`,
    `.fcp`, `.lcp`, `.cls`, `.tbt`, `.load`, `.transfer`. `cache='cold'` (Chromium) turns the HTTP
    cache off for the loads, `'warm'` keeps it. `throttle='mobile'` or a `Throttle(...)` (Chromium)
    loads on a slower CPU and network. Read from the browser's own performance entries; one the
    browser does not have is a gap (core/perf_web.py, docs/design/decisions/25).
    """
    from ipandora.core import perf_web
    return perf_web.page_load(page, url, runs, cache, prefix, label, warmup, wait_until,
                              perf_web.SETTLE if settle is None else settle, throttle)


def interaction(page, action: Callable[[], Any], runs: int = SCENARIO_RUNS, prefix: str = '', label: str = '',
                warmup: int = 1, settle: Optional[float] = None, reset: Optional[Callable[[], Any]] = None,
                throttle: Union[None, str, Throttle] = None) -> Scenario:
    """
    `action` on the case's Playwright page `runs` times (the first a warm-up): `.inp`, its latency
    from the input to the next paint as INP counts it, and `.blocking`, its long tasks past 50 ms
    (core/perf_web.py). `throttle=` as for page_load().
    """
    from ipandora.core import perf_web
    return perf_web.interaction(page, action, runs, prefix, label, warmup,
                                perf_web.SETTLE if settle is None else settle, reset, throttle)


# -- baselines -----------------------------------------------------------------------------------------

def baseline_path() -> str:
    from ipandora.core.schedule import config
    return os.path.join(config.project_conf_dir(), BASELINE_NAME)


def load_baseline(path: str = '') -> Dict[str, Any]:
    _path = path or baseline_path()
    if not os.path.isfile(_path):
        return {'devices': {}}
    with open(_path, 'r', encoding='utf-8') as _f:
        try:
            _data = json.load(_f)
        except ValueError as exc:
            raise ValueError('{} is not a performance baseline: {}'.format(_path, exc)) from exc
    if not isinstance(_data, dict) or not isinstance(_data.get('devices'), dict):
        raise ValueError('{} is not a performance baseline'.format(_path))
    return _data


def baseline_of(samples: Samples, nodeid: str, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    _entry = (((data.get('devices') or {}).get(samples.device.get('signature', '')) or {}).get(nodeid) or {}) \
        .get(samples.key)
    return _entry if isinstance(_entry, dict) and isinstance(_entry.get('median'), (int, float)) else None


def updating() -> bool:
    """`ipandora run --update-baseline`: this run's medians become the baselines (as with goldens)."""
    from ipandora.core.assertion import visual
    return bool(os.environ.get(visual.UPDATE_VAR))


def no_regression(samples: Samples, tolerance: Optional[float] = None, floor: Optional[float] = None,
                  path: str = '') -> Check:
    """
    The median no worse than this device's baseline for this case: past `tolerance` (default
    15% on a device, 30% on an emulator) *and* past `floor` (the metric's FLOOR) is a regression.
    No baseline for this device is a gap. Too few samples is a gap; too noisy fails, marked.

    Under `ipandora run --update-baseline` the baseline is this run's own median, as
    matches_golden() takes the current image: the judgement (and its claim) is the one the
    next run will make, so the judgement inventory and the baseline file change together.
    """
    if tolerance is not None and tolerance > 1:
        raise ValueError('perf: tolerance= is a ratio (0.15 is 15%): {:g} allows {:g} times the baseline'.format(
            float(tolerance), 1 + float(tolerance)))
    _evidence = recorder.current()
    _nodeid = getattr(_evidence, 'nodeid', '') or ''
    _signature = samples.device.get('signature', '') or 'unknown device'
    _tol = TOLERANCE.get(samples.kind, TOLERANCE['device']) if tolerance is None else float(tolerance)
    _floor = FLOOR.get(_suffix(samples.key), 0.0) if floor is None else float(floor)
    _unmeasured = samples._unmeasured('{}不比基准差（{}）'.format(samples.name, _signature))
    if _unmeasured is not None:
        samples.record['baseline'] = None
        return _unmeasured
    if updating() and samples.median is not None:
        _base: Optional[Dict[str, Any]] = {'median': stored(samples.median)}
    else:
        _base = baseline_of(samples, _nodeid, load_baseline(path))
    if _base is None:
        _check = Check(name='{}：本设备没有基准'.format(samples.name), ok=True, src=SOURCE, kind=Kind.GAP,
                       expr='{}；用 ipandora run --update-baseline 录入（{}）'.format(samples.evidence(), _signature),
                       claim='{}不比基准差（{}）'.format(samples.name, _signature))
        samples.record['baseline'] = None
        return _check
    _median = float(_base['median'])
    # rounded: 100 x 1.15 is 114.99999999999999, and 115 ms failed a limit written as 115 ms
    _limit = round(max(_median * (1 + _tol), _median + _floor), 6)
    _claim = '{}中位数 <= max(基准 {} x {:g}, 基准 + {})（{}）'.format(
        samples.name, samples._value(_median), round(1 + _tol, 4), samples._value(_floor), _signature)
    _check = samples._blocked(_claim)
    if _check is None:
        _check = Check(name='{}中位数'.format(samples.name), ok=samples.median <= _limit, src=SOURCE, claim=_claim,
                       expr='{}，基准 {}，上限 {}'.format(samples.evidence(), samples._value(_median),
                                                     samples._value(_limit)))
    samples.record.update({'baseline': _median, 'limit': _limit, 'regressed': not _check.ok and samples.stable})
    return _check


def stored(median: float) -> float:
    """A median as the baseline file keeps it -- and as the claim made from it reads."""
    return round(float(median), 3)


def _suffix(key: str) -> str:
    """The metric a (possibly prefixed) key names: login_frame_p90 -> frame_p90."""
    for _k in FLOOR:
        if key == _k or key.endswith('_' + _k):
            return _k
    return key


def updated_baseline(old: Dict[str, Any], result) -> Dict[str, Any]:
    """
    The baseline after accepting `result`: every stable series of every case that passed, or
    failed on performance judgements alone, replaces its entry; the rest stays as it was.
    """
    _data = {'devices': {_k: {_n: dict(_m) for _n, _m in _v.items()}
                         for _k, _v in ((old or {}).get('devices') or {}).items()}}
    _today = date.today().isoformat()
    for _case in getattr(result, 'cases', []) or []:
        if not _accepted(_case):
            continue
        for _r in getattr(_case, 'perf', []) or []:
            if not _r.get('stable') or _r.get('median') is None:
                continue
            _cases = _data['devices'].setdefault(_r.get('device') or 'unknown device', {})
            _cases.setdefault(_case.nodeid, {})[_r['key']] = {
                'median': stored(_r['median']), 'n': len(_r.get('values') or []),
                'unit': _r.get('unit', ''), 'recorded': _today, 'app_version': _r.get('app_version', '')}
    return _data


def _accepted(case) -> bool:
    if case.outcome == 'passed':
        return True
    if case.outcome != 'failed':
        return False
    _failed = [_c for _c in getattr(case, 'checks', []) or [] if not _c.get('ok') and _c.get('kind') != Kind.GAP]
    return bool(_failed) and all(_c.get('src') == SOURCE for _c in _failed)


def save_baseline(path: str, data: Dict[str, Any]) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as _f:
        json.dump(data, _f, ensure_ascii=False, indent=2, sort_keys=True)
        _f.write('\n')
    return os.path.abspath(path)


__all__ = ['Samples', 'Scenario', 'PerfError', 'cold_start', 'warm_start', 'scenario', 'page_load', 'interaction', 'Throttle',
           'no_regression', 'updating', 'shown',
           'device_info', 'load_baseline', 'updated_baseline', 'save_baseline', 'baseline_path',
           'parse_start', 'parse_frames', 'parse_memory', 'parse_cpu_ticks', 'parse_activity',
           'SOURCE', 'RUNS', 'SCENARIO_RUNS', 'MIN_SAMPLES', 'UNSTABLE_SPREAD', 'TOLERANCE', 'FLOOR',
           'UNSTABLE_MARKER', 'FAILED_MARKER']
