# -*- coding: utf-8 -*-
"""
@File  : test_perf.py
@Time  : 2026-12-02

App performance on Android (core/perf.py, docs/design/decisions/20 phase 1):
what the device's commands print, the noise rules, baselines per device and
the judgements made against them, triage, and a whole run -- first run a
gap, --update-baseline accepts, a raised baseline is caught as a weakened
judgement, a slower app fails as a regression. The device is a stand-in
(fake_perf.py) answering in the form a real device prints; an emulator runs
the same in CI (test_on_emulator.py).
"""
import json
import os
import textwrap
from datetime import date
from types import SimpleNamespace

import pytest

pytest.importorskip('uiautomator2', reason='the `android` extra is not installed')

from ipandora.core import perf  # noqa: E402
from ipandora.core.evidence import recorder  # noqa: E402
from ipandora.core.triage import classify  # noqa: E402

from test.testandroid import fake_perf  # noqa: E402
from test.testandroid.fake_device import PACKAGE  # noqa: E402
from test.testandroid.fake_perf import PerfDevice  # noqa: E402

DEVICE = {'signature': 'Google Pixel 7 / Android 14', 'emulator': False}
EMULATOR = {'signature': 'emulator Google sdk_gphone64 / Android 14', 'emulator': True}


@pytest.fixture(autouse=True)
def _quiet(tmp_path, monkeypatch):
    """No waiting between launches; artifacts and the baseline in this test's folder."""
    from ipandora.core.assertion import visual
    _clock = {'t': 100.0}

    def _monotonic():
        _clock['t'] += 0.5
        return _clock['t']
    monkeypatch.setattr(perf, 'time', SimpleNamespace(sleep=lambda _s: None, monotonic=_monotonic,
                                                      time=lambda: _clock['t']))
    monkeypatch.setenv(visual.ARTIFACTS_VAR, str(tmp_path / 'artifacts'))
    monkeypatch.delenv(visual.UPDATE_VAR, raising=False)
    (tmp_path / 'artifacts').mkdir()
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'conf'))
    # what a case changes of them is put back when it ends: another file's case may be next in this process (CR93)
    for _name, _value in (('starts', [612, 640, 598, 605, 630, 615, 620]), ('emulator', False),
                          ('frames', {'total': 120, 'janky': 10, 'p50': 8, 'p90': 14, 'p99': 32})):
        monkeypatch.setattr(PerfDevice, _name, _value)
    yield


def _samples(values, key='cold_start', name='冷启动', unit='ms', device=None):
    return perf.Samples(key=key, name=name, unit=unit, values=list(values), device=dict(device or DEVICE))


def _baseline(tmp_path, nodeid, key, median, signature=DEVICE['signature']):
    _path = tmp_path / 'conf' / perf.BASELINE_NAME
    perf.save_baseline(str(_path), {'devices': {signature: {nodeid: {key: {'median': median, 'n': 6}}}}})
    return str(_path)


class TestWhatTheDevicePrints:

    def test_a_launch(self):
        _out = fake_perf.START.format(comp=fake_perf.ACTIVITY, state='COLD', ms=612, wait=620)
        assert perf.parse_start(_out) == {'total': 612.0, 'state': 'COLD'}
        # Android 9 and earlier: no LaunchState line
        assert perf.parse_start(_out.replace('LaunchState: COLD\n', '')) == {'total': 612.0, 'state': ''}

    def test_a_launch_that_did_not_happen(self):
        with pytest.raises(perf.PerfError, match='性能采集失败.*does not exist'):
            perf.parse_start(fake_perf.NOT_STARTED)
        # a status other than ok is no launch time, whatever else is printed
        _timeout = fake_perf.START.format(comp='a/.b', state='COLD', ms=5, wait=5).replace('Status: ok', 'Status: timeout')
        with pytest.raises(perf.PerfError):
            perf.parse_start(_timeout)

    def test_the_launcher_activity(self):
        assert perf.parse_activity(fake_perf.RESOLVED) == fake_perf.ACTIVITY
        assert perf.parse_activity('No activity found\n') == ''

    def test_frames(self):
        _out = fake_perf.FRAMES.format(total=120, janky=10, p50=8, p90=14, p99=32)
        assert perf.parse_frames(_out) == {'frames': 120.0, 'janky': 10.0, 'janky_ratio': 10 / 120,
                                           'frame_p50': 8.0, 'frame_p90': 14.0, 'frame_p99': 32.0}
        # nothing rendered: no frame metric, rather than a ratio of zero frames
        assert perf.parse_frames(_out.replace('rendered: 120', 'rendered: 0')) == {}
        assert perf.parse_frames('') == {}

    def test_memory_in_each_form_systems_print_it(self):
        _new = fake_perf.MEMINFO.format(pss=51200)
        assert perf.parse_memory(_new) == 51200.0
        # Android 8-9: the summary reads "TOTAL PSS:"
        assert perf.parse_memory('  TOTAL PSS:    48000            TOTAL RSS:    80000\n') == 48000.0
        # only the table
        assert perf.parse_memory('        TOTAL    47000    40160     3012\n') == 47000.0
        # the swap line of the summary is not the total
        assert perf.parse_memory('   TOTAL SWAP PSS:        9\n') is None
        assert perf.parse_memory('No process found for: com.example.shop\n') is None

    def test_cpu_ticks(self):
        assert perf.parse_cpu_ticks(fake_perf.STAT.format(utime=150, stime=50)) == 200
        # a process name may hold spaces and brackets: the fields are read after the last ')'
        assert perf.parse_cpu_ticks('4242 (my (odd) app) S 1 1 0 0 -1 0 0 0 0 0 7 3 0 0') == 10
        assert perf.parse_cpu_ticks('') is None and perf.parse_cpu_ticks('4242 (x) S 1') is None


class TestNoise:

    def test_the_median_and_the_spread(self):
        _s = _samples([600, 610, 620, 630, 640, 650])
        assert _s.median == 625 and (_s.low, _s.high) == (600, 650)
        assert _s.iqr == pytest.approx(25.0) and _s.spread == pytest.approx(25 / 625)
        assert _s.stable

    def test_too_noisy_fails_marked_and_says_why(self):
        _s = _samples([300, 600, 900, 1200, 400, 1500])
        assert not _s.stable
        _c = _s.at_most(800)
        assert not _c.ok and not _c.is_gap and perf.UNSTABLE_MARKER in _c.expr and _c.src == 'perf'

    def test_too_few_samples_is_no_judgement(self):
        _c = _samples([600, 610]).at_most(800)
        assert _c.is_gap and '样本太少' in _c.name
        assert _samples([600, 610]).spread is None

    def test_the_spread_threshold_is_inclusive_up_to_it_only(self):
        # IQR/median exactly at the threshold still judges; past it does not
        _at = _samples([750, 1000, 1250])       # quartiles 875 / 1125: IQR 250 = 25% of 1000
        assert _at.spread == pytest.approx(perf.UNSTABLE_SPREAD) and _at.stable
        assert not _samples([740, 1000, 1260]).stable

    def test_a_spread_within_the_floor_is_stable(self):
        # a spread under the least change that counts cannot hide a regression (CR39): the cold start's
        # floor is 50 ms, so 74 / 100 / 126 (IQR 26 ms, 26% of the median) judges
        assert _samples([74, 100, 126]).stable
        _wide = _samples([40, 100, 160])         # IQR 60 ms: past 25% and past 50 ms
        assert not _wide.stable
        assert '四分位距 60 ms，是中位数的 60%，超过 25%，也超过这项指标的下限 50 ms' in _wide.at_most(90).expr
        # a key without a floor is judged on the ratio alone
        assert not _samples([74, 100, 126], key='custom').stable

    def test_a_zero_median(self):
        assert _samples([0, 0, 0], key='janky_ratio', unit='ratio').stable
        assert not _samples([0, 0, 0.5, 0.6], key='janky_ratio', unit='ratio').stable


class TestBudgets:

    def test_within_and_over(self):
        assert _samples([600, 610, 620]).at_most(800).ok
        assert not _samples([900, 910, 920]).at_most(800).ok

    def test_the_claim_holds_the_budget_not_the_measurement(self):
        # what the inventory compares: the same budget measured twice reads the same
        _a, _b = _samples([600, 610, 620]).at_most(800), _samples([700, 710, 720]).at_most(800)
        assert _a.claim == _b.claim == '冷启动中位数（ms） <= 800'
        assert '610 ms' in _a.expr and '610' not in _a.claim
        assert _samples([600, 610, 620]).at_most(900).claim != _a.claim

    def test_a_ratio_reads_as_a_percentage(self):
        _c = _samples([0.04, 0.05, 0.06], key='janky_ratio', name='卡顿帧比例', unit='ratio').at_most(0.05)
        assert _c.ok and _c.claim == '卡顿帧比例中位数（比例） <= 0.05'

    def test_the_budget_is_kept_with_the_series(self):
        _s = _samples([900, 910, 920])
        _s.at_most(800)
        assert _s.record['budgets'] == [{'budget': 800, 'ok': False, 'gap': False}]


class TestAgainstTheBaseline:

    @pytest.fixture
    def case(self):
        recorder.begin('test_shop.py::test_start')
        yield 'test_shop.py::test_start'
        recorder.end('test_shop.py::test_start')

    def test_no_baseline_on_this_device_is_a_gap(self, case, tmp_path):
        _baseline(tmp_path, case, 'cold_start', 600, signature='Samsung SM-A515F / Android 13')
        _c = perf.no_regression(_samples([600, 610, 620]))
        assert _c.is_gap and 'Google Pixel 7 / Android 14' in _c.expr and '--update-baseline' in _c.expr

    def test_within_tolerance_or_floor_holds(self, case, tmp_path):
        _baseline(tmp_path, case, 'cold_start', 600)
        assert perf.no_regression(_samples([680, 690, 685])).ok          # 600 x 1.15 = 690
        assert not perf.no_regression(_samples([695, 700, 705])).ok

    def test_the_floor_guards_a_small_baseline(self, case, tmp_path):
        # 100 ms x 1.15 is 115; +50 ms is the least that counts
        _baseline(tmp_path, case, 'cold_start', 100)
        assert perf.no_regression(_samples([148, 150, 149])).ok
        assert not perf.no_regression(_samples([152, 155, 153])).ok

    def test_an_emulator_is_given_more_room(self, case, tmp_path):
        _baseline(tmp_path, case, 'cold_start', 600, signature=EMULATOR['signature'])
        assert perf.no_regression(_samples([770, 775, 780], device=EMULATOR)).ok      # 600 x 1.3 = 780
        assert not perf.no_regression(_samples([785, 790, 795], device=EMULATOR)).ok

    def test_the_claim_carries_baseline_tolerance_floor_and_device(self, case, tmp_path):
        _baseline(tmp_path, case, 'cold_start', 612)
        _c = perf.no_regression(_samples([600, 610, 620]))
        assert _c.claim == '冷启动中位数 <= max(基准 612 ms x 1.15, 基准 + 50 ms)（Google Pixel 7 / Android 14）'
        assert '610 ms' in _c.expr and '上限 703.8 ms' in _c.expr
        # a raised baseline or a wider tolerance is a different claim: --fail-on-weakened sees it
        _baseline(tmp_path, case, 'cold_start', 700)
        assert perf.no_regression(_samples([600, 610, 620])).claim != _c.claim
        _baseline(tmp_path, case, 'cold_start', 612)
        assert perf.no_regression(_samples([600, 610, 620]), tolerance=0.3).claim != _c.claim

    def test_a_prefixed_metric_keeps_its_floor(self, case, tmp_path):
        _baseline(tmp_path, case, 'login_frame_p90', 10)
        _c = perf.no_regression(_samples([11.8, 11.9, 12.0], key='login_frame_p90', name='帧耗时 p90'))
        assert _c.ok and '基准 + 2 ms' in _c.claim                         # 10 x 1.15 = 11.5; +2 ms = 12

    def test_noisy_or_thin_series_are_not_compared(self, case, tmp_path):
        _baseline(tmp_path, case, 'cold_start', 600)
        assert perf.UNSTABLE_MARKER in perf.no_regression(_samples([300, 600, 900, 1200, 400])).expr
        assert perf.no_regression(_samples([600, 610])).is_gap

    def test_what_the_comparison_used_is_in_the_evidence(self, case, tmp_path):
        _baseline(tmp_path, case, 'cold_start', 600)
        _s = _samples([800, 805, 810])
        perf.no_regression(_s)
        assert (_s.record['baseline'], _s.record['limit'], _s.record['regressed']) == (600.0, 690.0, True)

    def test_update_mode_judges_against_its_own_median(self, case, tmp_path, monkeypatch):
        # as matches_golden() writes the image: the claim is the one the next run will make
        from ipandora.core.assertion import visual
        _baseline(tmp_path, case, 'cold_start', 300)
        monkeypatch.setenv(visual.UPDATE_VAR, '1')
        _c = perf.no_regression(_samples([600, 610.12345, 620]))
        assert _c.ok and '基准 610.1 ms' in _c.claim
        monkeypatch.delenv(visual.UPDATE_VAR)
        _baseline(tmp_path, case, 'cold_start', perf.stored(610.12345))
        assert perf.no_regression(_samples([600, 610, 620])).claim == _c.claim


def _case(nodeid, outcome, perf_records, checks=()):
    return SimpleNamespace(nodeid=nodeid, outcome=outcome, perf=perf_records, checks=list(checks))


def _record(key='cold_start', median=610.0, stable=True, device=DEVICE['signature'], values=(600, 610, 620)):
    return {'key': key, 'name': '冷启动', 'unit': 'ms', 'values': list(values), 'median': median,
            'stable': stable, 'device': device, 'app_version': '3.2.1'}


class TestUpdatingTheBaseline:

    def test_what_is_accepted(self):
        _perf_only = [{'ok': False, 'kind': 'assert', 'src': 'perf'}, {'ok': True, 'kind': 'assert', 'src': 'api'}]
        _functional = [{'ok': False, 'kind': 'assert', 'src': 'perf'}, {'ok': False, 'kind': 'assert', 'src': 'api'}]
        _result = SimpleNamespace(cases=[
            _case('a::passed', 'passed', [_record()]),
            _case('a::slower', 'failed', [_record(median=900.0)], _perf_only),
            _case('a::broken', 'failed', [_record(median=50.0)], _functional),
            _case('a::errored', 'error', [_record(median=50.0)]),
            _case('a::noisy', 'passed', [_record(stable=False)])])
        _old = {'devices': {DEVICE['signature']: {'a::broken': {'cold_start': {'median': 600}},
                                                 'a::other': {'cold_start': {'median': 1}}}}}
        _new = perf.updated_baseline(_old, _result)['devices'][DEVICE['signature']]
        assert set(_new) == {'a::passed', 'a::slower', 'a::broken', 'a::other'}
        assert _new['a::passed']['cold_start'] == {'median': 610.0, 'n': 3, 'unit': 'ms', 'app_version': '3.2.1',
                                                   'recorded': _new['a::passed']['cold_start']['recorded']}
        assert _new['a::slower']['cold_start']['median'] == 900.0
        assert _new['a::broken'] == {'cold_start': {'median': 600}}                # kept as it was
        assert 'cold_start' not in _new.get('a::noisy', {})
        assert _old['devices'][DEVICE['signature']]['a::broken'] == {'cold_start': {'median': 600}}

    def test_a_failure_that_is_only_a_gap_is_not_a_performance_failure(self):
        _result = SimpleNamespace(cases=[_case('a::x', 'failed', [_record()],
                                               [{'ok': False, 'kind': 'gap', 'src': 'perf'}])])
        assert perf.updated_baseline({}, _result) == {'devices': {}}

    def test_saved_and_loaded(self, tmp_path):
        _path = str(tmp_path / 'conf' / perf.BASELINE_NAME)
        assert perf.load_baseline(_path) == {'devices': {}}
        perf.save_baseline(_path, {'devices': {'d': {'n': {'k': {'median': 1.0}}}}})
        assert perf.load_baseline(_path) == {'devices': {'d': {'n': {'k': {'median': 1.0}}}}}
        with open(_path, 'w', encoding='utf-8') as _f:
            json.dump([1, 2], _f)
        with pytest.raises(ValueError, match='not a performance baseline'):
            perf.load_baseline(_path)


class TestMeasuring:

    def test_cold_starts(self):
        _d = PerfDevice()
        _s = perf.cold_start(_d, package=PACKAGE)
        assert _s.values == [640.0, 598.0, 605.0, 630.0, 615.0, 620.0]        # the warm-up left out
        _starts = [_c[1] for _c in _d.calls if _c[1][:2] == ('am', 'start')]
        assert _starts == [('am', 'start', '-W', '-S', '-n', fake_perf.ACTIVITY)] * 7
        assert _s.device == DEVICE and _s.record['app_version'] == '3.2.1'

    def test_warm_starts_keep_the_process(self):
        _d = PerfDevice()
        _s = perf.warm_start(_d, runs=3, package=PACKAGE, activity='.MainActivity')
        _shell = [_c[1] for _c in _d.calls]
        assert not any('-S' in _c for _c in _shell if _c[:2] == ('am', 'start'))
        assert _shell.count(('input', 'keyevent', 'KEYCODE_HOME')) == 3
        # the first start brings the process up and is not a sample; then a warm-up, then two
        assert _s.n == 2 and _s.key == 'warm_start'
        assert ('cmd', 'package', 'resolve-activity') not in [_c[:3] for _c in _shell]

    def test_an_emulator_is_its_own_kind_of_device(self):
        _d = PerfDevice()
        _d.emulator = True
        assert perf.device_info(_d) == {'signature': 'emulator Google Pixel 7 / Android 14', 'emulator': True}

    def test_a_failed_launch_is_a_perf_error_with_the_output_kept(self, tmp_path):
        _d = PerfDevice()
        _d.fail_start = True
        recorder.begin('test_shop.py::test_start')
        try:
            with pytest.raises(perf.PerfError, match='does not exist'):
                perf.cold_start(_d, package=PACKAGE)
        finally:
            _evidence = recorder.end('test_shop.py::test_start')
        _raw = [_a for _a in _evidence.artifacts if _a['kind'] == 'perf-raw']
        assert len(_raw) == 1 and 'does not exist' in open(_raw[0]['path'], encoding='utf-8').read()

    def test_runs_below_two_are_refused(self):
        with pytest.raises(ValueError, match='warm-up'):
            perf.cold_start(PerfDevice(), runs=1, package=PACKAGE)
        with pytest.raises(ValueError, match='warm-up'):
            perf.scenario(PerfDevice(), lambda: None, runs=1, package=PACKAGE)
        with pytest.raises(ValueError, match=r'runs \(3\) must be more than warmup \(3\)'):
            perf.cold_start(PerfDevice(), runs=3, warmup=3, package=PACKAGE)
        with pytest.raises(ValueError, match='warmup at least 1'):
            perf.warm_start(PerfDevice(), runs=3, warmup=0, package=PACKAGE)

    def test_more_warm_up_runs(self):
        # CI's emulator, just booted: the first two cold starts were 1165 and 1177 ms, the rest 694-1010
        PerfDevice.starts = [1165, 1177, 782, 694, 772, 1010, 760]
        assert perf.cold_start(PerfDevice(), runs=7, warmup=2, package=PACKAGE).values == [782, 694, 772, 1010, 760]
        _d = PerfDevice()
        _d.frame_step = 1
        assert perf.scenario(_d, lambda: None, runs=4, warmup=2, package=PACKAGE).frame_p90.values == [16.0, 17.0]

    def test_a_scenario(self):
        _d = PerfDevice()
        _ran = []
        _f = perf.scenario(_d, lambda: _ran.append(1), runs=4, package=PACKAGE)
        assert len(_ran) == 4
        assert _f.janky_ratio.values == [10 / 120] * 3 and _f.frame_p90.values == [14.0] * 3
        assert _f.memory.values == [50.0] * 3 and _f.memory.unit == 'MB'
        # 25 ticks at 100 Hz over the action's 0.5 s: half a core
        assert _f.cpu.values == [pytest.approx(50.0)] * 3
        _resets = [_c[1] for _c in _d.calls if _c[1] == ('dumpsys', 'gfxinfo', PACKAGE, 'reset')]
        assert len(_resets) == 4
        with pytest.raises(AttributeError, match='not measured'):
            _f.battery

    def test_a_scenario_that_rendered_nothing_has_no_frame_metrics(self):
        PerfDevice.frames = {'total': 0, 'janky': 0, 'p50': 0, 'p90': 0, 'p99': 0}
        _f = perf.scenario(PerfDevice(), lambda: None, runs=3, package=PACKAGE)
        assert sorted(_f.series) == ['cpu', 'memory']

    def test_a_scenario_with_no_process_is_a_measurement_that_failed(self):
        _d = PerfDevice()
        _d.running = False
        recorder.begin('test_shop.py::test_feed')
        try:
            with pytest.raises(perf.PerfError, match='性能采集失败.*is the app running'):
                perf.scenario(_d, lambda: None, runs=3, package=PACKAGE)
        finally:
            _evidence = recorder.end('test_shop.py::test_feed')
        assert [_a['kind'] for _a in _evidence.artifacts] == ['perf-raw'] and _evidence.perf == []

    def test_two_scenarios_of_a_case_are_kept_apart(self):
        _f = perf.scenario(PerfDevice(), lambda: None, runs=3, package=PACKAGE, prefix='login_', label='登录 ')
        assert _f.frame_p90.key == 'login_frame_p90' and _f.frame_p90.name == '登录 帧耗时 p90'

    def test_the_series_go_into_the_cases_evidence(self):
        recorder.begin('test_shop.py::test_feed')
        try:
            _f = perf.scenario(PerfDevice(), lambda: None, runs=3, package=PACKAGE)
            perf.no_regression(_f.frame_p90)
        finally:
            _evidence = recorder.end('test_shop.py::test_feed')
        assert [_r['key'] for _r in _evidence.perf] == ['janky_ratio', 'frame_p50', 'frame_p90', 'frame_p99',
                                                        'cpu', 'memory']
        _p90 = _evidence.perf[2]
        # the record is the one the judgement added to
        assert _p90['baseline'] is None and _p90['median'] == 14.0 and _p90['device'] == DEVICE['signature']
        _raw = [_a for _a in _evidence.artifacts if _a['kind'] == 'perf-raw']
        assert len(_raw) == 1 and _p90['raw'] == _raw[0]['path'] and os.path.isfile(_raw[0]['path'])

    def test_outside_a_case_nothing_is_recorded_and_nothing_breaks(self):
        assert recorder.current() is None
        assert perf.cold_start(PerfDevice(), runs=3, package=PACKAGE).n == 2


class TestTriage:

    @staticmethod
    def _message(*checks):
        return 'AssertionError: Assertion failed ({0}/{0} checks failed)\n\n'.format(len(checks)) + '\n'.join(str(_c) for _c in checks)

    def test_a_stable_regression_on_a_device_is_the_products(self):
        _s = _samples([800, 805, 810])
        _s.record.update(_record(median=805.0), baseline=600.0, limit=690.0, regressed=True, name='冷启动')
        _f = classify('a::x', 'failed', self._message(_samples([800, 805, 810]).at_most(700)), perf=[_s.record])
        assert (_f.category, _f.confidence) == ('defect', 'medium') and _f.check_sources == ['perf']
        assert '冷启动 中位数 805 ms' in _f.reason and '基准 600 ms，上限 690 ms' in _f.reason \
            and 'Pixel 7' in _f.reason

    def test_on_an_emulator_it_is_to_be_confirmed(self):
        _r = dict(_record(device=EMULATOR['signature']), emulator=True, regressed=True, baseline=600, limit=780)
        _f = classify('a::x', 'failed', self._message(_samples([800, 805, 810], device=EMULATOR).at_most(700)),
                      perf=[_r])
        assert (_f.category, _f.confidence) == ('unknown', 'low') and '真机' in _f.reason

    def test_noise_is_the_environments(self):
        _c = _samples([300, 600, 900, 1200, 400]).at_most(700)
        _f = classify('a::x', 'failed', self._message(_c), perf=[])
        assert (_f.category, _f.confidence) == ('environment', 'high') and '冷启动' in _f.reason

    def test_noise_all_on_one_side_of_the_budget_leaves_nothing_open(self):
        _values = [300, 600, 900, 1200, 400]
        assert not _samples(_values).stable
        for _budget, _ok, _said in ((1200, True, '以内'), (1199, False, None), (300, False, None), (299, False, '以外')):
            _c = _samples(_values).at_most(_budget)
            assert (_c.ok, _c.claim) == (_ok, '冷启动中位数（ms） <= {}'.format(_budget)), _budget
            assert _c.expr.endswith('（离散大，但每一次都在预算{}）'.format(_said)) if _said else '测量不稳定' in _c.expr
        _f = classify('a::x', 'failed', self._message(_samples(_values).at_most(299)), perf=[])
        assert _f.category == 'defect'
        # too few of them is still no judgement, and nor is nothing measured
        assert _samples([10, 11]).at_most(800).is_gap
        # against a baseline there is no such line
        assert '离散大' not in _samples([600, 605, 610]).at_most(800).expr

    def test_noise_next_to_a_real_regression_is_not_hidden(self):
        _noisy = _samples([300, 600, 900, 1200, 400]).at_most(700)
        _slow = _samples([800, 805, 810], key='warm_start', name='温启动').at_most(700)
        assert classify('a::x', 'failed', self._message(_noisy, _slow), perf=[]).category == 'defect'

    def test_a_functional_failure_next_to_a_performance_one_is_judged_as_usual(self):
        from ipandora.core.assertion.check import Check
        _f = classify('a::x', 'failed', self._message(Check('total', False, src='derived'),
                                                       _samples([800, 805, 810]).at_most(700)), perf=[])
        assert _f.category == 'defect' and _f.confidence == 'high'

    def test_a_measurement_that_failed(self):
        _f = classify('a::x', 'failed', 'ipandora.core.perf.PerfError: 性能采集失败: am start gave no launch time '
                                       '(Error: Activity class {x} does not exist.)')
        assert _f.category == 'environment' and 'does not exist' in _f.reason

    def test_a_crash_while_measuring_is_the_crash(self):
        _f = classify('a::x', 'failed', 'PerfError: 性能采集失败: am start gave no launch time',
                      app_events=[{'kind': 'crash', 'package': PACKAGE, 'detail': 'NPE'}])
        assert (_f.category, _f.confidence) == ('defect', 'high')

    def test_the_markers_are_the_ones_perf_writes(self):
        from ipandora.core.triage import rules
        assert (rules.PERF_UNSTABLE_MARKER, rules.PERF_FAILED_MARKER) == (perf.UNSTABLE_MARKER, perf.FAILED_MARKER)


SUITE = '''
from ipandora.core import perf
from ipandora.core.assertion import assert_all


def test_cold_start(android):
    starts = perf.cold_start(android)
    assert_all(starts.at_most(800), perf.no_regression(starts))
'''

CONFTEST = '''
import uiautomator2

from test.testandroid.fake_perf import PerfDevice

uiautomator2.connect = lambda serial=None: PerfDevice(serial or 'emulator-5554')
'''


class TestARun:

    @pytest.fixture
    def suite(self, tmp_path, monkeypatch):
        import uiautomator2
        from ipandora.core.schedule import config
        from ipandora.core.schedule.runtime import Runtime
        monkeypatch.setattr(Runtime, 'settings', config.deep_merge(Runtime.settings, {'android': {
            'serial': 'emulator-5554', 'package': PACKAGE}}))
        monkeypatch.setenv('IPANDORA_LOCK_DIR', str(tmp_path / 'locks'))
        monkeypatch.setattr(uiautomator2, 'connect', uiautomator2.connect)      # restored after the run
        _s = tmp_path / 'suite'
        _s.mkdir()
        (_s / 'test_shop.py').write_text(textwrap.dedent(SUITE), encoding='utf-8')
        (_s / 'conftest.py').write_text(textwrap.dedent(CONFTEST), encoding='utf-8')
        return _s

    def test_gap_then_accepted_then_guarded(self, suite, tmp_path, monkeypatch):
        from ipandora.core.report.builder import build_from_run
        from ipandora.core.report.render import to_html
        from ipandora.core.runner import inventory, run
        from ipandora.core.triage import triage
        monkeypatch.setattr(perf, 'SETTLE', 0.0)
        _inventory = str(tmp_path / 'conf' / 'judgements.json')
        _perf = perf.baseline_path()

        # 1. a device seen for the first time: the budget judged, the comparison a gap
        _first = run(str(suite), persist=False, quiet=True, baseline='')
        _case = _first.cases[0]
        assert _case.outcome == 'passed', _case.message
        assert [(_c['ok'], _c['kind']) for _c in _case.checks] == [(True, 'assert'), (True, 'gap')]
        assert _case.perf[0]['values'] == [640.0, 598.0, 605.0, 630.0, 615.0, 620.0]
        _html = to_html(build_from_run(_first))
        assert '性能 · 1 项指标 · Google Pixel 7 / Android 14' in _html and '617.5 ms（598 ms–640 ms）' in _html

        # 2. --update-baseline: accepted, the judgement and the baseline written together
        _accepted = run(str(suite), persist=False, quiet=True, baseline='', update_goldens=True)
        assert _accepted.cases[0].outcome == 'passed'
        inventory.save(_inventory, inventory.updated(None, _accepted))
        perf.save_baseline(_perf, perf.updated_baseline(perf.load_baseline(_perf), _accepted))
        _nodeid = _accepted.cases[0].nodeid           # as pytest names it: relative to the rootdir
        _entry = perf.load_baseline(_perf)['devices']['Google Pixel 7 / Android 14'][_nodeid]
        assert _entry['cold_start']['median'] == 617.5

        # 3. the next run makes the same judgement: nothing weakened
        _again = run(str(suite), persist=False, quiet=True, baseline=_inventory)
        assert _again.cases[0].outcome == 'passed' and not _again.weakened, _again.weakened

        # 4. someone raises the baseline: a changed judgement, caught
        _raised = json.loads(open(_perf, encoding='utf-8').read())
        _raised['devices']['Google Pixel 7 / Android 14'][_nodeid]['cold_start']['median'] = 900
        perf.save_baseline(_perf, _raised)
        _loosened = run(str(suite), persist=False, quiet=True, baseline=_inventory)
        assert _loosened.cases[0].outcome == 'passed' and any('基准 617.5 ms' in str(_w) for _w in _loosened.weakened), \
            _loosened.weakened
        perf.save_baseline(_perf, perf.updated_baseline({}, _accepted))

        # 5. the app got slower: a regression, the product's
        PerfDevice.starts = [760, 770, 765, 768, 772, 766, 769]
        _slower = run(str(suite), persist=False, quiet=True, baseline=_inventory)
        assert _slower.cases[0].outcome == 'failed'
        _finding = triage(_slower).findings[0]
        assert (_finding.category, _finding.confidence) == ('defect', 'medium'), _finding.reason
        assert _slower.cases[0].perf[0]['regressed'] and _slower.cases[0].perf[0]['baseline'] == 617.5


class TestWhatMutationTestingFound:
    """Pinned after mutation testing of core/perf.py."""

    @pytest.fixture
    def case(self):
        recorder.begin('test_shop.py::test_start')
        yield 'test_shop.py::test_start'
        recorder.end('test_shop.py::test_start')

    def test_two_runs_are_enough_to_measure_one_sample(self):
        _s = perf.cold_start(PerfDevice(), runs=2, package=PACKAGE)
        assert _s.values == [640.0] and _s.at_most(800).is_gap
        assert perf.scenario(PerfDevice(), lambda: None, runs=2, package=PACKAGE).memory.n == 1

    def test_the_scenarios_warm_up_is_left_out(self):
        _d = PerfDevice()
        _d.frame_step = 1
        assert perf.scenario(_d, lambda: None, runs=4, package=PACKAGE).frame_p90.values == [15.0, 16.0, 17.0]

    def test_no_cpu_figure_across_a_restart_or_without_proc(self):
        _d = PerfDevice()
        _d.restarting = True
        assert 'cpu' not in perf.scenario(_d, lambda: None, runs=3, package=PACKAGE).series
        _d = PerfDevice()
        _d.stat_readable = False
        assert 'cpu' not in perf.scenario(_d, lambda: None, runs=3, package=PACKAGE).series

    def test_the_devices_clock_rate(self):
        _d = PerfDevice()
        _d.hz = '250\n'
        assert perf.scenario(_d, lambda: None, runs=3, package=PACKAGE).cpu.values == [pytest.approx(20.0)] * 2
        _d = PerfDevice()
        _d.hz = 'getconf: unknown\n'
        assert perf.scenario(_d, lambda: None, runs=3, package=PACKAGE).cpu.values == [pytest.approx(50.0)] * 2

    def test_an_emulator_by_either_property_and_each_device_asked_once(self):
        _d = PerfDevice('emulator-5556')
        _d.emulator, _d.qemu_prop = True, 'ro.boot.qemu'
        assert perf.device_info(_d)['emulator']
        _other = PerfDevice('R5CN30ABCDE')
        assert perf.device_info(_other) == {'signature': 'Google Pixel 7 / Android 14', 'emulator': False}
        _asked = len(_other.calls)
        assert perf.device_info(_other)['signature'] == 'Google Pixel 7 / Android 14' and len(_other.calls) == _asked
        assert perf.device_info(_d)['emulator']

    def test_at_the_limit_holds(self, case, tmp_path):
        _baseline(tmp_path, case, 'cold_start', 600)
        assert perf.no_regression(_samples([690, 690, 690])).ok

    def test_noise_is_not_a_regression(self, case, tmp_path):
        _baseline(tmp_path, case, 'cold_start', 600)
        _s = _samples([300, 900, 1500, 1200, 400])
        assert not perf.no_regression(_s).ok and _s.record['regressed'] is False

    def test_a_floor_given_by_the_case(self, case, tmp_path):
        _baseline(tmp_path, case, 'cold_start', 100)
        _c = perf.no_regression(_samples([125, 125, 125]), floor=20)
        assert not _c.ok and '基准 + 20 ms' in _c.claim

    def test_an_entry_without_a_median_is_no_baseline(self, case, tmp_path):
        _path = tmp_path / 'conf' / perf.BASELINE_NAME
        perf.save_baseline(str(_path), {'devices': {DEVICE['signature']: {case: {'cold_start': {'median': 'x'}}}}})
        assert perf.no_regression(_samples([600, 610, 620])).is_gap

    def test_the_gap_says_which_device_and_metric(self, case):
        _c = perf.no_regression(_samples([600, 610, 620]))
        assert (_c.src, _c.claim, _c.ok) == ('perf', '冷启动不比基准差（Google Pixel 7 / Android 14）', True)
        assert _c.name == '冷启动：本设备没有基准' and '610 ms' in _c.expr

    def test_blocked_judgements_keep_their_claim(self):
        _thin = _samples([600, 610]).at_most(800)
        assert (_thin.claim, _thin.src, _thin.ok) == ('冷启动中位数（ms） <= 800', 'perf', True)
        assert '2 次' in _thin.name and '至少 3 次' in _thin.name and '600 ms–610 ms' in _thin.expr
        _noisy = _samples([300, 600, 900, 1200, 400]).at_most(800)
        assert (_noisy.claim, _noisy.ok) == ('冷启动中位数（ms） <= 800', False)
        assert '中位数 600 ms（5 次，300 ms–1200 ms' in _noisy.expr

    def test_the_evidence_of_a_series(self):
        assert _samples([598, 640, 605]).evidence() == '中位数 605 ms（3 次，598 ms–640 ms，离散 3%）'
        assert _samples([598, 640]).evidence() == '中位数 619 ms（2 次，598 ms–640 ms，离散 —）'
        assert _samples([]).evidence() == '没有样本'

    def test_what_is_kept_with_a_series(self):
        _s = perf.cold_start(PerfDevice(), runs=3, package=PACKAGE)
        assert {_k: _s.record[_k] for _k in ('key', 'name', 'unit', 'device', 'emulator')} == {
            'key': 'cold_start', 'name': '冷启动', 'unit': 'ms', 'device': DEVICE['signature'], 'emulator': False}
        assert os.path.isfile(_s.record['raw']) and '$ am start -W -S' in open(_s.record['raw'], encoding='utf-8').read()

    def test_cold_and_warm_start_take_the_activity_and_name(self):
        _d = PerfDevice()
        _s = perf.cold_start(_d, runs=2, package=PACKAGE, activity='.Splash', name='首页冷启动')
        assert _s.name == '首页冷启动' and ('am', 'start', '-W', '-S', '-n', PACKAGE + '/.Splash') in [_c[1] for _c in _d.calls]
        assert perf.warm_start(PerfDevice(), runs=2, package=PACKAGE).name == '温启动'

    def test_the_app_to_measure(self, monkeypatch):
        from ipandora.core import android
        monkeypatch.setattr(android, 'current', lambda: SimpleNamespace(package='com.from.session', pids=[]))
        assert perf._package('') == 'com.from.session' and perf._package('com.given') == 'com.given'
        monkeypatch.setattr(android, 'current', lambda: None)
        monkeypatch.setattr(android, 'settings', lambda: {'package': 'com.from.config'})
        assert perf._package('') == 'com.from.config'
        monkeypatch.setattr(android, 'settings', lambda: {})
        with pytest.raises(ValueError, match='android.package'):
            perf._package('')

    def test_the_process_followed_after_launches(self, monkeypatch):
        from ipandora.core import android
        _session = SimpleNamespace(package=PACKAGE, pids=['1'])
        monkeypatch.setattr(android, 'current', lambda: _session)
        perf.cold_start(PerfDevice(), runs=2)
        assert _session.pids == ['4242']

    def test_the_baseline_file_reads_well_in_a_diff(self, tmp_path):
        _path = str(tmp_path / perf.BASELINE_NAME)
        perf.save_baseline(_path, {'devices': {'b': {'n': {'冷启动': 1}}, 'a': {}}})
        assert open(_path, encoding='utf-8').read() == (
            '{\n  "devices": {\n    "a": {},\n    "b": {\n      "n": {\n        "冷启动": 1\n      }\n    }\n  }\n}\n')
        assert perf.stored(610.12345) == 610.123

    def test_updating_goes_on_past_a_case_or_series_it_leaves_out(self):
        _result = SimpleNamespace(cases=[
            _case('a::errored', 'error', [_record()]),
            _case('a::later', 'passed', [_record(stable=False), _record(key='warm_start', median=300.0)])])
        _new = perf.updated_baseline(None, _result)['devices'][DEVICE['signature']]
        assert list(_new) == ['a::later'] and list(_new['a::later']) == ['warm_start']
        assert _new['a::later']['warm_start']['recorded'] == date.today().isoformat()


class TestWhatCR33Found:
    """docs/design/reviews/33-CR33.md"""

    def test_another_device_under_the_same_serial_is_another_device(self):
        # the MCP server serves many runs: the second emulator-5554 was compared with the first one's baselines
        _first = PerfDevice('emulator-5554')
        assert perf.device_info(_first)['signature'] == 'Google Pixel 7 / Android 14'
        _second = PerfDevice('emulator-5554')
        _second.model = 'Pixel 8'
        assert perf.device_info(_second)['signature'] == 'Google Pixel 8 / Android 14'
        _asked = len(_first.calls)
        assert perf.device_info(_first)['signature'] == 'Google Pixel 7 / Android 14' and len(_first.calls) == _asked

    def test_an_infinite_spread_is_written_as_no_figure(self):
        # a smooth device: most runs no janky frame, a few with some -- the median is 0
        _s = _samples([0, 0, 0, 0.3, 0.4], key='janky_ratio', name='卡顿帧比例', unit='ratio')
        assert _s.spread == float('inf') and not _s.stable
        perf._record(_s)
        assert _s.record['spread'] is None and _s.record['stable'] is False

        def _strict(constant):
            raise ValueError(constant)
        json.loads(json.dumps(_s.record), parse_constant=_strict)

    def test_a_baseline_that_is_not_json_names_the_file(self, tmp_path):
        _path = tmp_path / perf.BASELINE_NAME
        _path.write_text('{oops', encoding='utf-8')
        with pytest.raises(ValueError, match='perf_baseline.json is not a performance baseline'):
            perf.load_baseline(str(_path))

    def test_the_command_says_so_and_fails_when_the_baseline_cannot_be_updated(self, tmp_path, capsys):
        from ipandora.run.commands.run import Command
        (tmp_path / 'conf').mkdir()
        (tmp_path / 'conf' / perf.BASELINE_NAME).write_text('{oops', encoding='utf-8')
        _result = SimpleNamespace(cases=[_case('a::x', 'passed', [_record()])])
        assert Command._update_perf_baseline(_result) is False
        assert '性能基准没有更新' in capsys.readouterr().out
        (tmp_path / 'conf' / perf.BASELINE_NAME).write_text('{"devices": {}}', encoding='utf-8')
        assert Command._update_perf_baseline(_result) is True
        assert perf.load_baseline()['devices'][DEVICE['signature']]['a::x']['cold_start']['median'] == 610.0
        assert Command._update_perf_baseline(SimpleNamespace(cases=[_case('a::y', 'passed', [])])) is True

    def test_a_budget_moved_reads_as_loosened_or_tightened(self):
        # the inventory compares the bound: tightening a budget is not weakening it
        from ipandora.core.runner import inventory
        _at = {_b: _samples([600, 610, 620]).at_most(_b).claim for _b in (700, 800, 900)}
        assert inventory.classify(_at[800], _at[900]) == inventory.LOOSENED
        assert inventory.classify(_at[800], _at[700]) == inventory.TIGHTENED
        _ratio = {_b: _samples([0.01, 0.02, 0.03], key='janky_ratio', unit='ratio').at_most(_b).claim for _b in (0.05, 0.1)}
        assert inventory.classify(_ratio[0.05], _ratio[0.1]) == inventory.LOOSENED
