# -*- coding: utf-8 -*-
"""
@File  : test_perf_mutants.py
@Time  : 2026-12-27

core/perf.py, read exactly: the commands a device is sent, the numbers taken
from what it answers, and how a judgement and a baseline word them.
Written with the measured mutation suite (docs/design/decisions/35 §A4).
"""
import json
import math
import os
from datetime import date
from types import SimpleNamespace as NS

import pytest

from ipandora.core import android, perf, perf_ios, perf_web
from ipandora.core.assertion import visual
from ipandora.core.assertion.check import Kind, Source
from ipandora.core.evidence import recorder

from test.testandroid.fake_device import PACKAGE
from test.testandroid.fake_perf import NOT_STARTED, PerfDevice

COMP = PACKAGE + '/.MainActivity'
PIXEL = {'signature': 'Google Pixel 7 / Android 14', 'emulator': False}


@pytest.fixture(autouse=True)
def slept(tmp_path, monkeypatch):
    _clock, _slept = {'t': 100.0}, []

    def _monotonic():
        _clock['t'] += .5
        return _clock['t']
    monkeypatch.setattr(perf, 'time', NS(sleep=_slept.append, monotonic=_monotonic, time=lambda: 1.2345))
    monkeypatch.setenv(visual.ARTIFACTS_VAR, str(tmp_path / 'artifacts'))
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'conf'))
    monkeypatch.delenv(visual.UPDATE_VAR, raising=False)
    return _slept


@pytest.fixture(autouse=True)
def case():
    recorder.begin('t.py::test_a')
    yield recorder.current()
    recorder.end('t.py::test_a')


@pytest.fixture
def device(monkeypatch):
    monkeypatch.setattr(PerfDevice, 'starts', [612, 640, 598, 605, 630, 615, 620])
    return PerfDevice()


def series(*values, key='cold_start', name='冷启动', unit='ms', device=PIXEL, **more):
    return perf.Samples(key=key, name=name, unit=unit, values=list(values), device=dict(device), **more)


def said(check):
    return check.name, check.ok, check.kind, check.src, check.expr, check.claim


class TestWhatIsRead:

    def test_a_launch(self):
        _start = perf.parse_start
        assert _start('Status: ok\nLaunchState: cold\nTotalTime: 61') == {'total': 61.0, 'state': 'COLD'}
        assert _start('x\nTotalTime: 61') == {'total': 61.0, 'state': ''} and _start('Status: OK\nTotalTime: 1')['total'] == 1

    @pytest.mark.parametrize('output, why', [
        (None, ''), ('', ''), ('Status: timeout\nTotalTime: 9', ' (Status: timeout)'),
        ('Status: timeout', ' (Status: timeout)'), ('Error type 3\n  Error: no such', ' (Error: no such)'),
        ('x\n Error type 3', ' (Error type 3)'), ('nothing of use', '')])
    def test_one_that_did_not_happen(self, output, why):
        with pytest.raises(perf.PerfError) as _e:
            perf.parse_start(output)
        assert str(_e.value) == '性能采集失败: am start gave no launch time' + why

    def test_a_launch_in_no_time_was_none(self):
        """
        `am start -W` of an activity in front already: Status ok, TotalTime 0. It was a sample of 0 ms,
        and 0 ms is within any budget (35 §A4).
        """
        with pytest.raises(perf.PerfError) as _e:
            perf.parse_start('Warning: Activity not started, its current task has been brought to the front\n'
                             'Status: ok\nLaunchState: UNKNOWN (0)\nTotalTime: 0\nWaitTime: 3\nComplete')
        assert str(_e.value) == ('性能采集失败: am start launched nothing: the activity was in front already '
                                 '(TotalTime: 0)')

    def test_the_launcher(self):
        assert perf.parse_activity('priority=0 a/b=1\n  p/.A  \n p/.B \nx') == 'p/.B'
        assert perf.parse_activity(None) == '' == perf.parse_activity('none')

    def test_frames(self):
        _f = perf.parse_frames
        assert _f(None) == {} == _f('Total frames rendered: 0') and _f(' Total frames rendered: 1') == {'frames': 1.0}
        assert _f('Total frames rendered: 8\n Janky frames (legacy): 9\n Janky frames: 2 (25%)\n 50th percentile: 5ms\n'
                  '90th percentile: 7.5ms\n95th percentile: 8ms\n99th percentile: 9ms') == {
            'frames': 8.0, 'janky': 2.0, 'janky_ratio': .25, 'frame_p50': 5.0, 'frame_p90': 7.5, 'frame_p99': 9.0}

    def test_memory_and_cpu(self):
        _m, _c = perf.parse_memory, perf.parse_cpu_ticks
        assert _m('TOTAL PSS: 5 TOTAL RSS: 7') == 5 and _m('  TOTAL: 6') == 6 and _m('  TOTAL   8 1') == 8
        assert _m('TOTAL 8\nTOTAL PSS: 5') == 5 and _m('TOTAL 8\nTOTAL: 6') == 6 and _m(None) is None is _m('none')
        _stat = '42 (a ) b) ' + ' '.join(str(_i) for _i in range(3, 20))
        assert _c(_stat) == 14 + 15 and _c(None) is None is _c('42 a') and _c('1 (a) S 1') is None
        assert _c('1 (a) ' + 'x ' * 20) is None

    def test_a_value(self):
        assert [perf.shown(_v, _u) for _v, _u in ((.0834, 'ratio'), (.04251, 'score'), (612.04, 'ms'), (8.26, 'MB'))] == [
            '8.3%', '0.043', '612 ms', '8.3 MB']


class TestTheDevice:

    def test_which(self, device):
        assert perf.device_info(device) == PIXEL and len([_c for _c in device.calls if _c[1][0] == 'getprop']) == 5
        assert set(device.timeouts) == {10} and perf.device_info(device) == PIXEL and len(device.calls) == 5

    @pytest.mark.parametrize('answers, signature, emulator', [
        ({}, 'unknown device / Android ?', False), ({'ro.product.model': 'M'}, 'M / Android ?', False),
        ({'ro.kernel.qemu': '1', 'ro.product.manufacturer': 'G', 'ro.build.version.release': '9'}, 'emulator G / Android 9', True),
        ({'ro.boot.qemu': '1'}, 'emulator unknown device / Android ?', True)])
    def test_one_that_says_little(self, answers, signature, emulator):
        class Slots:
            __slots__ = ()

            def shell(self, args, timeout):
                if args[1] in answers:
                    return NS(output=answers[args[1]] + '\n')
                raise OSError('no such property')
        assert perf.device_info(Slots()) == {'signature': signature, 'emulator': emulator}

    def test_an_iphone(self, monkeypatch):
        _asked = []
        monkeypatch.setattr(perf_ios, 'is_ios', lambda d: True)
        monkeypatch.setattr(perf_ios, 'device_info', lambda d: _asked.append(d) or {'signature': 'iPhone'})
        _d = NS()
        assert perf.device_info(_d) == {'signature': 'iPhone'} == perf.device_info(_d) and _asked == [_d]
        assert perf.device_info(()) == {'signature': 'iPhone'}      # takes no attribute: asked again next time

    def test_the_app(self, device, monkeypatch):
        monkeypatch.setattr(android, 'current', lambda: None)
        monkeypatch.setattr(android, 'settings', lambda: {'package': 'com.conf'})
        assert perf._package('com.mine') == 'com.mine' and perf._package('') == 'com.conf'
        monkeypatch.setattr(android, 'current', lambda: NS(package='com.case'))
        assert perf._package('') == 'com.case'
        monkeypatch.setattr(android, 'current', lambda: NS(package=''))
        monkeypatch.setattr(android, 'settings', lambda: {})
        with pytest.raises(ValueError, match=r'^perf: no app to measure -- configure `android.package` or pass package=$'):
            perf._package('')

    def test_its_version(self, device):
        assert perf.app_version(device, PACKAGE) == '3.2.1'
        assert device.calls[-1] == ('shell', ('dumpsys', 'package', PACKAGE)) and device.timeouts[-1] == 20
        assert perf.app_version(NS(shell=lambda a, timeout: 'none'), 'p') == '' == perf.app_version(None, 'p')

    def test_its_launcher(self, device):
        assert perf._launcher(device, PACKAGE) == COMP and device.timeouts[-1] == 20
        assert device.calls[-1][1] == ('cmd', 'package', 'resolve-activity', '--brief', '-c',
                                       'android.intent.category.LAUNCHER', PACKAGE)
        with pytest.raises(perf.PerfError, match='no launcher activity for p; pass activity=$'):
            perf._launcher(NS(shell=lambda a, timeout: ''), 'p')

    def test_its_new_process_is_followed(self, device, monkeypatch):
        _s = NS(package=PACKAGE, pids=())
        monkeypatch.setattr(android, 'current', lambda: _s)
        monkeypatch.setattr(android, '_pids', lambda d, p: (d, p))
        perf._followed(device, 'other')
        assert _s.pids == ()
        perf._followed(device, PACKAGE)
        assert _s.pids == (device, PACKAGE)


class TestASeries:

    def test_its_figures(self):
        _s = series(1, 2, 3, 10)
        assert (_s.n, _s.median, _s.low, _s.high, _s.iqr, _s.spread) == (4, 2.5, 1, 10, 3.0, 1.2)
        _e = series()
        assert (_e.n, _e.median, _e.low, _e.high, _e.iqr, _e.spread, _e.stable) == (0, None, None, None, None, None, False)
        assert series(1).iqr is None and series(1, 3).iqr == 1 and series(1, 3).spread is None
        assert series(0, 0, 0).spread == 0 and series(0, 0, 9).spread == math.inf and series(-1, -2, -3).spread == .5
        assert series(1, key='x').floor == 0 and series(1, key='a_cpu').floor == 5

    def test_steady(self):
        assert series(100, 100, 150, key='x').stable and not series(100, 100, 151, key='x').stable
        assert series(10, 10, 110).stable and not series(10, 10, 111).stable        # an interquartile range of the floor

    def test_which_tolerance(self):
        assert series(1).kind == 'device' and series(1, device={'emulator': True}).kind == 'emulator'
        assert series(1, device={'kind': 'browser', 'emulator': True}).kind == 'browser'

    def test_how_it_reads(self):
        assert series(100, 120, 130).evidence() == '中位数 120 ms（3 次，100 ms–130 ms，离散 12%）'
        assert series(100, 120).evidence() == '中位数 110 ms（2 次，100 ms–120 ms，离散 —）' and series().evidence() == '没有样本'

    def test_within_a_budget(self):
        _s = series(100, 120, 130)
        assert said(_s.at_most(120)) == ('冷启动中位数', True, Kind.ASSERT, Source.PERF,
                                         _s.evidence() + '，预算 120 ms', '冷启动中位数（ms） <= 120')
        assert said(_s.at_most(119.5, label='首屏')) == ('首屏中位数', False, Kind.ASSERT, Source.PERF,
                                                       _s.evidence() + '，预算 119.5 ms', '首屏中位数（ms） <= 119.5')
        assert _s.record['budgets'][:2] == [{'budget': 120, 'ok': True, 'gap': False}, {'budget': 119.5, 'ok': False, 'gap': False}]
        assert _s.at_most(1e6).claim == '冷启动中位数（ms） <= 1e+06'
        assert series(.1, .1, .1, key='cls', unit='score').at_most(100).claim == '冷启动中位数（分值） <= 100'

    def test_a_budget_no_ratio_can_break(self):
        """at_most(5) meant as 5% is 500% of the frames: held whatever was measured (35 §A4)."""
        _s = series(.9, .9, .9, key='janky_ratio', name='卡顿帧比例', unit='ratio')
        assert _s.at_most(.05).claim == '卡顿帧比例中位数（比例） <= 0.05' and not _s.at_most(.05) and _s.at_most(.99)
        for _budget in (1, 5):
            with pytest.raises(ValueError) as _e:
                _s.at_most(_budget)
            assert str(_e.value) == ('perf: a budget for 卡顿帧比例 is a ratio, below 1 (0.05 is 5%): {} holds whatever '
                                     'is measured'.format(_budget))

    def test_no_judgement(self):
        assert said(series(unavailable='why').at_most(5)) == (
            '冷启动：没有测到', True, Kind.GAP, Source.PERF, 'why', '冷启动中位数（ms） <= 5')
        assert said(series(9, 9).at_most(5)) == (
            '冷启动：样本太少（2 次，至少 3 次）', True, Kind.GAP, Source.PERF, series(9, 9).evidence(), '冷启动中位数（ms） <= 5')
        _s = series(100, 200, 400)
        assert said(_s.at_most(300)) == (
            '冷启动中位数', False, Kind.ASSERT, Source.PERF,
            '测量不稳定：四分位距 150 ms，是中位数的 75%，超过 25%，也超过这项指标的下限 50 ms；' + _s.evidence(),
            '冷启动中位数（ms） <= 300')
        _s = series(1, 2, 4, key='x')
        assert _s.at_most(2).expr == '测量不稳定：四分位距 1.5 ms，是中位数的 75%，超过 25%；' + _s.evidence()


class TestTheBaseline:

    def _kept(self, tmp_path, median, key='cold_start', signature=PIXEL['signature'], nodeid='t.py::test_a'):
        _path = str(tmp_path / 'conf' / perf.BASELINE_NAME)
        return perf.save_baseline(_path, {'devices': {signature: {nodeid: {key: {'median': median}}}}})

    def test_no_worse_than_it(self, tmp_path):
        self._kept(tmp_path, 1000)
        _s = series(1150, 1150, 1150)
        _claim = '冷启动中位数 <= max(基准 1000 ms x 1.15, 基准 + 50 ms)（Google Pixel 7 / Android 14）'
        assert said(perf.no_regression(_s)) == ('冷启动中位数', True, Kind.ASSERT, Source.PERF,
                                                _s.evidence() + '，基准 1000 ms，上限 1150 ms', _claim)
        assert (_s.record['baseline'], _s.record['limit'], _s.record['regressed']) == (1000, 1150, False)
        _s = series(1151, 1151, 1151)
        assert not perf.no_regression(_s) and _s.record['regressed'] is True
        _s = series(1000, 3000, 9000)
        assert perf.no_regression(_s).claim == _claim and not perf.no_regression(_s) and _s.record['regressed'] is False

    @pytest.mark.parametrize('more, limit', [({}, 150), ({'floor': 5}, 115), ({'tolerance': 1}, 200),
                                             ({'tolerance': 0, 'floor': 0}, 100)])
    def test_the_limit(self, tmp_path, more, limit):
        self._kept(tmp_path, 100)
        for _v in (limit, limit + 1):
            assert perf.no_regression(series(_v, _v, _v), **more).ok is (_v == limit)

    @pytest.mark.parametrize('device, times', [({'emulator': True}, '1.3'), ({'kind': 'browser'}, '1.2'), ({'kind': 'x'}, '1.15')])
    def test_the_tolerance_of_each_kind(self, tmp_path, device, times):
        self._kept(tmp_path, 100, signature='s')
        assert ' x {},'.format(times) in perf.no_regression(series(1, 1, 1, device=dict(device, signature='s'))).claim

    def test_none(self, tmp_path):
        _s = series(1, 1, 1)
        assert said(perf.no_regression(_s)) == (
            '冷启动：本设备没有基准', True, Kind.GAP, Source.PERF,
            _s.evidence() + '；用 ipandora run --update-baseline 录入（Google Pixel 7 / Android 14）',
            '冷启动不比基准差（Google Pixel 7 / Android 14）')
        assert _s.record['baseline'] is None and perf.no_regression(series(1, device={})).claim.endswith('（unknown device）')
        _s = series(unavailable='why')
        assert said(perf.no_regression(_s)) == ('冷启动：没有测到', True, Kind.GAP, Source.PERF, 'why',
                                                '冷启动不比基准差（Google Pixel 7 / Android 14）')
        assert _s.record['baseline'] is None
        _other = self._kept(tmp_path, 1, nodeid='other')
        assert perf.no_regression(series(9, 9, 9), path=_other).is_gap

    def test_a_tolerance_meant_as_a_percentage(self):
        """tolerance=15 allowed 16 times the baseline (CR89)."""
        with pytest.raises(ValueError) as _e:
            perf.no_regression(series(1, 1, 1), tolerance=15)
        assert str(_e.value) == 'perf: tolerance= is a ratio (0.15 is 15%): 15 allows 16 times the baseline'
        assert perf.no_regression(series(1, 1, 1), tolerance=1).is_gap

    def test_outside_a_case(self, tmp_path):
        _path = self._kept(tmp_path, 1, nodeid='')
        recorder.end('t.py::test_a')
        assert not perf.no_regression(series(99, 99, 99), path=_path)

    def test_its_own_median_while_updating(self, tmp_path, monkeypatch):
        self._kept(tmp_path, 1)
        monkeypatch.setenv(visual.UPDATE_VAR, '1')
        assert perf.updating() and '基准 99.1 ms' in perf.no_regression(series(99.12345, 99.12345, 99.12345)).claim
        assert perf.no_regression(series(*[99.12345] * 3)) and perf.stored(99.12345) == 99.123
        assert perf.no_regression(series()).is_gap

    def test_the_file(self, tmp_path):
        assert perf.baseline_path() == str(tmp_path / 'conf' / 'perf_baseline.json')
        assert perf.load_baseline() == {'devices': {}} == perf.load_baseline(str(tmp_path / 'none'))
        _path = str(tmp_path / 'a' / 'b' / 'x.json')
        assert perf.save_baseline(_path, {'devices': {'é': {}}, 'a': 1}) == _path
        with open(_path, encoding='utf-8') as _f:
            assert _f.read() == '{\n  "a": 1,\n  "devices": {\n    "é": {}\n  }\n}\n'
        assert perf.save_baseline(_path, {'devices': {}}) and perf.load_baseline(_path) == {'devices': {}}
        for _text in ('[]', '{}', '{"devices": []}'):
            (tmp_path / 'bad.json').write_text(_text)
            with pytest.raises(ValueError, match=r'bad.json is not a performance baseline$'):
                perf.load_baseline(str(tmp_path / 'bad.json'))
        (tmp_path / 'bad.json').write_text('{')
        with pytest.raises(ValueError, match=r'bad.json is not a performance baseline: Expecting'):
            perf.load_baseline(str(tmp_path / 'bad.json'))

    def test_an_entry(self):
        _s = series(1)

        def _of(data):
            return perf.baseline_of(_s, 'n', data)
        _sig = PIXEL['signature']
        assert _of({}) is None is _of({'devices': None}) and _of({'devices': {_sig: None}}) is None is _of({'devices': {_sig: {'n': None}}})
        assert _of({'devices': {_sig: {'n': {'cold_start': [1]}}}}) is None
        assert _of({'devices': {_sig: {'n': {'cold_start': {'median': '1'}}}}}) is None
        assert _of({'devices': {_sig: {'n': {'cold_start': {'median': 1}}}}}) == {'median': 1}
        assert perf.baseline_of(series(1, device={}), 'n', {'devices': {'': {'n': {'cold_start': {'median': 1}}}}}) == {'median': 1}

    def test_accepting_a_run(self):
        def _case(nodeid, outcome='passed', perf_=(), checks=()):
            return NS(nodeid=nodeid, outcome=outcome, perf=list(perf_), checks=list(checks))
        _r = {'key': 'k', 'median': 1.23456, 'stable': True, 'device': 'd', 'values': [1, 2], 'unit': 'ms', 'app_version': '1'}
        _bad, _gap = {'ok': False, 'src': Source.PERF}, {'ok': False, 'src': 'x', 'kind': Kind.GAP}
        _old = {'devices': {'d': {'a': {'k': {'median': 9}, 'j': {'median': 8}}}}}
        _new = {'median': 1.235, 'n': 2, 'unit': 'ms', 'recorded': date.today().isoformat(), 'app_version': '1'}
        _got = perf.updated_baseline(_old, NS(cases=[
            _case('skipped', 'skipped', [_r]), _case('a', perf_=[dict(_r, stable=False), _r]),
            _case('c', perf_=[dict(_r, median=None), {'key': 'k', 'median': 2, 'stable': True}]),
            _case('perf', 'failed', [_r], [_bad, _gap, {'ok': True, 'src': 'x'}]), _case('gap', 'failed', [_r], [_gap]),
            _case('other', 'failed', [_r], [_bad, {'ok': False, 'src': 'x'}]), _case('error', 'error', [_r], [_bad]),
            NS(nodeid='bare', outcome='passed'), NS(nodeid='bare', outcome='failed')]))
        assert _got == {'devices': {
            'd': {'a': {'k': _new, 'j': {'median': 8}}, 'perf': {'k': _new}},
            'unknown device': {'c': {'k': dict(_new, median=2.0, n=0, unit='', app_version='')}}}}
        assert _old['devices']['d']['a']['k'] == {'median': 9} and perf.updated_baseline(None, None) == {'devices': {}}

    def test_the_metric_a_key_names(self):
        assert perf._suffix('login_frame_p90') == 'frame_p90' == perf._suffix('frame_p90')
        assert perf._suffix('xframe_p90') == 'xframe_p90' and perf._suffix('login') == 'login'


class TestLaunches:

    def _starts(self, device):
        return [(_c[1], _t) for _c, _t in zip(device.calls, device.timeouts) if _c[1][:2] == ('am', 'start') or _c[1][0] == 'input']

    def test_cold(self, device, case, slept):
        _s = perf.cold_start(device, runs=3, package=PACKAGE)
        assert self._starts(device) == [(('am', 'start', '-W', '-S', '-n', COMP), 60)] * 3 and slept == [1.0] * 3
        assert (_s.key, _s.name, _s.unit, _s.values, _s.device) == ('cold_start', '冷启动', 'ms', [640, 598], PIXEL)
        _r = case.perf[0]
        _raw = _r.pop('raw')
        assert _r == {'app_version': '3.2.1', 'key': 'cold_start', 'name': '冷启动', 'unit': 'ms', 'values': [640, 598],
                      'median': 619.0, 'low': 598, 'high': 640, 'spread': None, 'stable': False,
                      'device': PIXEL['signature'], 'emulator': False, 'kind': 'device'}
        assert case.artifacts == [{'kind': 'perf-raw', 'path': _raw, 'group': 'cold_start'}]
        assert os.path.isabs(_raw) and _raw.endswith('-cold_start-1234.txt') and 't.py' in os.path.basename(_raw)
        with open(_raw, encoding='utf-8') as _f:
            assert _f.read().count('$ am start -W -S -n {}\nStarting: '.format(COMP)) == 3

    def test_warm(self, device, slept):
        _s = perf.warm_start(device, runs=3, warmup=2, package=PACKAGE, activity='.Other', settle=.2)
        _am, _home = (('am', 'start', '-W', '-n', PACKAGE + '/.Other'), 60), (('input', 'keyevent', 'KEYCODE_HOME'), 10)
        assert self._starts(device) == [_am] + [_home, _am] * 3 and slept == [.2] * 6
        assert (_s.key, _s.name, _s.values) == ('warm_start', '温启动', [605])

    def test_what_is_asked_for_by_default(self, device):
        assert perf.cold_start(device, package=PACKAGE).n == 6
        assert perf.warm_start(device, package=PACKAGE, activity='x/.Y').n == 6
        assert device.calls[-2][1][-1] == 'x/.Y'
        assert perf.cold_start(device, runs=2, package=PACKAGE, activity='x/.Z', key='z').n == 1
        assert device.calls[-2][1] == ('am', 'start', '-W', '-S', '-n', 'x/.Z')
        _s = perf.cold_start(device, runs=2, package=PACKAGE, key='k', name='N')
        assert (_s.key, _s.name) == ('k', 'N') and (perf.warm_start(device, runs=2, package=PACKAGE, key='w', name='W').name) == 'W'

    def test_one_that_fails_leaves_what_the_device_said(self, device, case):
        device.fail_start = True
        with pytest.raises(perf.PerfError, match='Error: Activity class'):
            perf.cold_start(device, package=PACKAGE)
        assert [(_a['kind'], _a['group']) for _a in case.artifacts] == [('perf-raw', 'cold_start')] and case.perf == []
        with open(case.artifacts[0]['path'], encoding='utf-8') as _f:
            assert _f.read() == '$ am start -W -S -n {}\n{}'.format(COMP, NOT_STARTED)

    @pytest.mark.parametrize('measure, cold, name', [(perf.cold_start, True, '冷启动（黑盒计时）'),
                                                     (perf.warm_start, False, '温启动（黑盒计时）')])
    def test_on_an_iphone(self, monkeypatch, measure, cold, name):
        monkeypatch.setattr(perf_ios, 'is_ios', lambda d: True)
        monkeypatch.setattr(perf_ios, 'launches', lambda *a: a)
        assert measure('d', 9, 'b', '', 'k', '', .5, 2, ('id', 'x')) == ('d', 'k', name, cold, 9, 2, 'b', ('id', 'x'), .5)
        assert measure('d', name='N')[2] == 'N' and measure('d')[4:] == (perf.RUNS, 1, '', None, perf.SETTLE)

    @pytest.mark.parametrize('measure', [perf.cold_start, perf.warm_start])
    def test_mistakes(self, device, measure):
        with pytest.raises(ValueError, match=r'^perf: until= is for iOS; on Android the launch ends at the first frame'):
            measure(device, until=('id', 'x'))
        for _runs, _warmup in ((1, 1), (3, 0), (2, 3)):
            with pytest.raises(ValueError) as _e:
                measure(device, runs=_runs, warmup=_warmup, package=PACKAGE)
            assert str(_e.value) == ('perf: runs ({}) must be more than warmup ({}), and warmup at least 1 -- the first run is '
                                     'always a warm-up'.format(_runs, _warmup))

    def test_two_of_a_case_need_a_key_each(self, device):
        """
        They shared one baseline, and the later one's median was kept for both: with one at 300 ms and
        the other at 900, the first could triple unnoticed (35 §A4).
        """
        perf.cold_start(device, runs=2, package=PACKAGE)
        with pytest.raises(ValueError) as _e:
            perf.cold_start(device, runs=2, package=PACKAGE, activity='.Other')
        assert str(_e.value) == ('perf: this case has already measured cold_start -- give each measurement its own key= '
                                 "(key='login_cold_start')")
        assert perf.cold_start(device, runs=2, package=PACKAGE, key='other_cold_start').n == 1


class TestAScenario:

    def test_what_is_asked_and_what_comes_back(self, device, case):
        _s = perf.scenario(device, lambda: device.calls.append('act'), runs=3, package=PACKAGE)
        _run = [('dumpsys', 'gfxinfo', PACKAGE, 'reset'), ('pidof', PACKAGE), ('cat', '/proc/4242/stat'), 'act',
                ('cat', '/proc/4242/stat'), ('dumpsys', 'gfxinfo', PACKAGE), ('dumpsys', 'meminfo', PACKAGE)]
        _calls = [_c if _c == 'act' else _c[1] for _c in device.calls]
        assert _calls[5:] == [('getconf', 'CLK_TCK')] + _run + (_run + [('pidof', PACKAGE)]) * 2 + [('dumpsys', 'package', PACKAGE)]
        assert device.timeouts[5:13] == [10, 20, 10, 10, 10, 20, 30, 20]
        assert {_k: (_v.name, _v.unit, _v.values) for _k, _v in _s.series.items()} == {
            'janky_ratio': ('卡顿帧比例', 'ratio', [10 / 120] * 2), 'frame_p50': ('帧耗时 p50', 'ms', [8, 8]),
            'frame_p90': ('帧耗时 p90', 'ms', [14, 14]), 'frame_p99': ('帧耗时 p99', 'ms', [32, 32]),
            'cpu': ('CPU 占用', '%', [50, 50]), 'memory': ('内存（PSS）', 'MB', [50, 50])}
        assert [_r['key'] for _r in case.perf] == [_m[0] for _m in perf.Scenario.METRICS]
        assert {(_r['raw'], _r['app_version']) for _r in case.perf} == {(case.artifacts[0]['path'], '3.2.1')}
        assert [(_a['kind'], _a['group']) for _a in case.artifacts] == [('perf-raw', 'scenario')]
        with open(case.artifacts[0]['path'], encoding='utf-8') as _f:
            _raw = _f.read()
        assert _raw.startswith('# run 1\n$ dumpsys gfxinfo {}\nApplications Graphics'.format(PACKAGE))
        assert _raw.count('\n$ dumpsys meminfo {}\nApplications Memory'.format(PACKAGE)) == 3 and '\n# run 3\n' in _raw

    def test_a_metric_that_is_missing_takes_no_other_with_it(self, device, monkeypatch, case):
        monkeypatch.setattr(PerfDevice, 'frames', dict(PerfDevice.frames, total=0))
        _s = perf.scenario(device, lambda: None, runs=2, package=PACKAGE)
        assert sorted(_s.series) == ['cpu', 'memory'] and _s.cpu.device == PIXEL
        assert os.path.basename(case.artifacts[0]['path']).endswith('-scenario-1234.txt')
        perf.scenario(device, lambda: None, runs=2, package=PACKAGE, prefix='feed_')
        assert os.path.basename(case.artifacts[1]['path']).endswith('-feed-1234.txt')

    def test_defaults_and_names(self, device, case):
        _s = perf.scenario(device, lambda: None, package=PACKAGE, prefix='feed_', label='列表 ')
        assert _s.cpu.n == 4 and (_s.cpu.key, _s.cpu.name) == ('feed_cpu', '列表 CPU 占用')
        assert case.artifacts[0]['group'] == 'feed'
        with pytest.raises(ValueError, match=r"^perf: this case has already measured feed_cpu, feed_frame_p50, .* its own prefix= "
                                             r"\(prefix='feed_'\)$"):
            perf.scenario(device, lambda: None, package=PACKAGE, prefix='feed_')
        with pytest.raises(AttributeError) as _e:
            _s.nothing
        assert str(_e.value) == 'nothing: not measured -- cpu, frame_p50, frame_p90, frame_p99, janky_ratio, memory'
        with pytest.raises(AttributeError, match='^x: not measured -- nothing$'):
            perf.Scenario({}).x

    def test_no_cpu_time_from_a_process_that_changed_or_cannot_be_read(self, device):
        device.restarting = True
        assert 'cpu' not in perf.scenario(device, lambda: None, runs=2, package=PACKAGE).series
        device.restarting, device.stat_readable = False, False
        assert 'cpu' not in perf.scenario(device, lambda: None, runs=2, package=PACKAGE, prefix='b_').series
        assert perf._pid(NS(shell=lambda a, timeout: '7 8'), 'p') == '7' and perf._pid(NS(shell=lambda a, timeout: ''), 'p') == ''
        assert perf._ticks(None, '') is None
        assert perf._hz(NS(shell=lambda a, timeout: ' 250\n')) == 250 and perf._hz(None) == 100

    def test_an_app_that_is_not_running(self, device, case):
        device.running = False
        for _prefix, _group in (('', 'scenario'), ('a_', 'a')):
            with pytest.raises(perf.PerfError) as _e:
                perf.scenario(device, lambda: None, runs=2, package=PACKAGE, prefix=_prefix)
            assert str(_e.value) == '性能采集失败: {} gave no frames, CPU time or memory -- is the app running?'.format(PACKAGE)
            assert case.artifacts[-1]['path'].endswith('-{}-1234.txt'.format(_group))
            assert case.artifacts[-1]['group'] == _group and case.artifacts[-1]['kind'] == 'perf-raw'
            assert os.path.isfile(case.artifacts[-1]['path'])

    def test_on_an_iphone(self, monkeypatch):
        monkeypatch.setattr(perf_ios, 'is_ios', lambda d: True)
        monkeypatch.setattr(perf_ios, 'scenario', lambda *a: a)
        assert perf.scenario('d', 'act', 4, 'b', 'p_', 'L', 2, ['t']) == ('d', 'act', 4, 2, 'b', 'p_', 'L', ['t'])
        assert perf.scenario('d', 'act') == ('d', 'act', perf.SCENARIO_RUNS, 1, '', '', '', None)

    def test_mistakes(self, device):
        with pytest.raises(ValueError, match=r'^perf: templates= is for iOS \(Instruments templates\)$'):
            perf.scenario(device, None, templates=[])
        with pytest.raises(ValueError, match='more than warmup'):
            perf.scenario(device, None, runs=1)


class TestWhatIsKept:

    def test_a_series(self, case):
        _s = perf._record(series(0, 0, 9, unavailable='why'))
        assert _s.record['spread'] is None and _s.record['unavailable'] == 'why' and 'raw' not in _s.record
        assert json.dumps(_s.record, allow_nan=False) and case.artifacts == [] and case.perf == [_s.record]
        assert perf._record(series(1, 1, 2)).record['spread'] == .5 and 'unavailable' not in case.perf[-1]

    def test_a_file_that_cannot_be_written(self, monkeypatch, tmp_path, case):
        monkeypatch.setattr(android, '_artifacts_dir', lambda: str(tmp_path / 'no' / 'such'))
        assert perf._raw_file('k', 'x') == '' and 'raw' not in perf._record(series(1), 'x').record and case.artifacts == []

    def test_outside_a_case(self):
        recorder.end('t.py::test_a')
        assert os.path.basename(perf._raw_file('k', 'x')) == 'case-k-1234.txt'

    def test_web_pages(self, monkeypatch):
        monkeypatch.setattr(perf_web, 'page_load', lambda *a: a)
        monkeypatch.setattr(perf_web, 'interaction', lambda *a: a)
        assert perf.page_load('p') == ('p', '', 5, 'cold', '', '', 1, 'load', perf_web.SETTLE, None)
        assert perf.page_load('p', 'u', 6, 'warm', 'x', 'l', 2, 'w', 0, 't') == ('p', 'u', 6, 'warm', 'x', 'l', 2, 'w', 0, 't')
        assert perf.interaction('p', 'a') == ('p', 'a', 5, '', '', 1, perf_web.SETTLE, None, None)
        assert perf.interaction('p', 'a', 6, 'x', 'l', 2, 0, 'r', 't') == ('p', 'a', 6, 'x', 'l', 2, 0, 'r', 't')
