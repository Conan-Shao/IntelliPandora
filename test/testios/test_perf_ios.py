# -*- coding: utf-8 -*-
"""
@File  : test_perf_ios.py
@Time  : 2026-12-03

App performance on iOS (core/perf_ios.py, docs/design/decisions/20 phase 2):
what `xctrace export` prints, read; black-box launch timing; a scenario
recorded with Instruments' templates through the XCUITest driver; and the
gaps -- no Mac to read the trace, no hitches on a simulator, a template the
device cannot record. The driver is a stand-in (fake_perf_driver.py) and
`xctrace export` answers with samples in its format; a simulator runs the
same in CI (test_perf_on_simulator.py).
"""
import os
from types import SimpleNamespace

import pytest

pytest.importorskip('appium', reason='the `ios` extra is not installed')

from appium.webdriver.common.appiumby import AppiumBy  # noqa: E402

from ipandora.core import perf, perf_ios  # noqa: E402
from ipandora.core.evidence import recorder  # noqa: E402

from test.testios import fake_perf_driver as samples  # noqa: E402
from test.testios.fake_driver import BUNDLE  # noqa: E402
from test.testios.fake_perf_driver import PerfDriver  # noqa: E402

SIGNATURE = 'simulator iPhone 16 / iOS 18.2'


@pytest.fixture(autouse=True)
def _quiet(tmp_path, monkeypatch):
    """No waiting; a clock that moves 0.5 s per reading; artifacts in this test's folder; xctrace answering."""
    from ipandora.core.assertion import visual
    _clock = {'t': 100.0}

    def _monotonic():
        _clock['t'] += 0.5
        return _clock['t']
    monkeypatch.setattr(perf_ios, 'time', SimpleNamespace(sleep=lambda _s: None, monotonic=_monotonic,
                                                          time=lambda: _clock['t']))
    monkeypatch.setenv(visual.ARTIFACTS_VAR, str(tmp_path / 'artifacts'))
    monkeypatch.delenv(visual.UPDATE_VAR, raising=False)
    (tmp_path / 'artifacts').mkdir()
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'conf'))
    monkeypatch.setattr(perf_ios, 'exportable', lambda: '')
    _exports = []

    def _export(trace, toc=False, xpath=''):
        _exports.append((os.path.basename(trace), toc, xpath))
        assert trace.endswith('.trace') and os.path.isdir(trace)
        if toc:
            return samples.TOC.format(schema='activity-monitor-process-live') if 'Activity' in trace \
                else samples.TOC.format(schema='hitches')
        return samples.HITCHES if 'hitches' in xpath else samples.ACTIVITY.format(schema='activity-monitor-process-live')
    monkeypatch.setattr(perf_ios, 'xctrace_export', _export)
    # a simulator's app on the Mac: 0.25 s of CPU between two readings, 50 MB resident
    _cpu = {'s': 10.0}

    def _host(pid):
        _cpu['s'] += 0.25
        return (_cpu['s'], 51200.0) if pid == '4242' else None
    monkeypatch.setattr(perf_ios, 'host_process', _host)
    return _exports


def _device():
    """A real iPhone: Activity Monitor records it."""
    _d = PerfDriver()
    _d.device['isSimulator'] = False
    _d.caps['udid'] = '00008110-001A2B3C4D5E801E'
    return _d


def _hitch_trace(monkeypatch):
    """stopPerfRecord's archive named after the template, as the driver names its .trace files."""
    _real = PerfDriver.execute

    def _execute(self, driver_command, params=None):
        params = params or {}
        if (params.get('script') == 'mobile: stopPerfRecord'
                and (params.get('args') or [{}])[0].get('profileName') == perf_ios.HITCHES):
            self.calls.append(('stopPerfRecord', perf_ios.HITCHES))
            self.recording.pop(perf_ios.HITCHES, None)
            return {'value': samples.zipped_trace('appium_perf__Animation_Hitches__1.trace')}
        return _real(self, driver_command, params)
    monkeypatch.setattr(PerfDriver, 'execute', _execute)


class TestWhatXctracePrints:

    def test_the_tables_of_a_trace(self):
        assert perf_ios.toc_tables(samples.TOC.format(schema='sysmon-process')) == [
            'sysmon-process', 'activity-monitor-system']

    def test_a_table_with_refs_and_empty_cells(self):
        _cols, _rows = perf_ios.parse_table(samples.ACTIVITY.format(schema='activity-monitor-process-live'))
        assert [_c['mnemonic'] for _c in _cols] == ['start', 'process', 'cpu-percent', 'memory-physical-footprint']
        assert len(_rows) == 4
        # the second row's process is a ref to the first row's, pid and all
        assert _rows[1]['process'] == {'value': None, 'fmt': 'Shop (4242)', 'pid': '4242'}
        # a ref to a value, and an empty cell
        assert _rows[3]['cpu-percent']['value'] == '10.0' and 'memory-physical-footprint' not in _rows[3]

    def test_activity_monitor(self):
        _cols, _rows = perf_ios.parse_table(samples.ACTIVITY.format(schema='sysmon-process'))
        assert perf_ios.activity_metrics(_cols, _rows, '4242') == {
            'cpu': pytest.approx((10.0 + 30.0 + 10.0) / 3), 'memory': pytest.approx(60.0)}

    def test_activity_monitor_without_the_columns_names_the_ones_it_has(self):
        _cols, _rows = perf_ios.parse_table(samples.HITCHES)
        with pytest.raises(perf.PerfError, match='without the columns expected.*duration/Duration/duration'):
            perf_ios.activity_metrics(_cols, _rows, '4242')

    def test_activity_monitor_without_the_app_names_the_processes_it_has(self):
        _cols, _rows = perf_ios.parse_table(samples.ACTIVITY.format(schema='sysmon-process'))
        with pytest.raises(perf.PerfError, match='no sample of process 7; processes: Shop \\(4242\\), SpringBoard \\(99\\)'):
            perf_ios.activity_metrics(_cols, _rows, '7')

    def test_columns_found_by_name_when_the_mnemonic_differs(self):
        _xml = samples.ACTIVITY.format(schema='sysmon-process').replace(
            '<mnemonic>cpu-percent</mnemonic>', '<mnemonic>cpu-total</mnemonic>').replace(
            '<mnemonic>memory-physical-footprint</mnemonic>', '<mnemonic>mem</mnemonic>')
        _cols, _rows = perf_ios.parse_table(_xml)
        assert perf_ios.activity_metrics(_cols, _rows, '4242')['memory'] == pytest.approx(60.0)

    def test_memory_from_its_fmt_when_there_is_no_raw_value(self):
        assert perf_ios._megabytes({'value': None, 'fmt': '1.50 GiB'}) == pytest.approx(1536.0)
        assert perf_ios._megabytes({'value': '1048576', 'fmt': ''}) == pytest.approx(1.0)
        assert perf_ios._megabytes({'value': None, 'fmt': 'n/a'}) is None

    def test_hitches(self):
        _cols, _rows = perf_ios.parse_table(samples.HITCHES)
        # the app's two hitches, 25 + 15 ms, over 2 s; SpringBoard's is not the app's
        assert perf_ios.hitch_metrics(_cols, _rows, '4242', 2.0) == {'hitch_ratio': 20.0, 'hitches': 2.0}
        assert perf_ios.hitch_metrics(_cols, _rows, '1', 2.0) == {'hitch_ratio': 0.0, 'hitches': 0.0}

    def test_not_xml(self):
        with pytest.raises(perf.PerfError, match='no XML'):
            perf_ios.parse_table('Error: the trace is damaged')


class TestTheDevice:

    def test_a_simulator(self):
        assert perf.device_info(PerfDriver()) == {'signature': SIGNATURE, 'emulator': True}

    def test_a_device_without_device_info_by_its_udid(self):
        _d = PerfDriver()
        _d.device = {}
        _d.caps['udid'] = '00008110-001A2B3C4D5E801E'
        assert perf_ios.device_info(_d) == {'signature': 'iPhone 16 / iOS 18.2', 'emulator': False}
        _d.caps['udid'] = '5B0D3E12-6C4A-4F7E-9A1B-2C3D4E5F6A7B'
        assert perf_ios.device_info(_d)['emulator'] is True

    def test_an_appium_driver_is_ios(self):
        assert perf_ios.is_ios(PerfDriver())
        from test.testandroid.fake_device import FakeDevice
        assert not perf_ios.is_ios(FakeDevice())


class TestLaunches:

    def test_cold_starts_black_box(self):
        _d = PerfDriver()
        _s = perf.cold_start(_d, runs=4, package=BUNDLE)
        assert _s.values == [500.0, 500.0, 500.0] and _s.name == '冷启动（黑盒计时）' and _s.unit == 'ms'
        assert _s.record['method'] == 'black-box' and _s.device['signature'] == SIGNATURE
        _launch = [_c for _c in _d.calls if _c[0] in ('terminateApp', 'activateApp')]
        assert _launch == [('terminateApp', BUNDLE), ('activateApp', BUNDLE)] * 4

    def test_warm_starts_press_home(self):
        _d = PerfDriver()
        _s = perf.warm_start(_d, runs=3, package=BUNDLE)
        assert _s.name == '温启动（黑盒计时）' and _s.n == 2
        assert ('terminateApp', BUNDLE) not in _d.calls
        assert [_c for _c in _d.calls if _c[0] == 'pressButton'] == [('pressButton', 'home')] * 3

    def test_until_an_element_appears(self):
        _d = PerfDriver(present=('Inbox',))
        _s = perf.cold_start(_d, runs=2, package=BUNDLE, until=(AppiumBy.ACCESSIBILITY_ID, 'Inbox'))
        assert _s.values == [1000.0]                     # one more reading of the clock: the deadline
        with pytest.raises(perf.PerfError, match='Nowhere did not appear within 30s'):
            perf.cold_start(PerfDriver(), runs=2, package=BUNDLE, until=(AppiumBy.ACCESSIBILITY_ID, 'Nowhere'))

    def test_until_is_for_ios(self):
        from test.testandroid.fake_device import FakeDevice
        with pytest.raises(ValueError, match='until= is for iOS'):
            perf.cold_start(FakeDevice(), package='x', until=('id', 'y'))

    def test_the_bundle_from_the_case_or_the_config(self, monkeypatch):
        from ipandora.core import ios
        monkeypatch.setattr(ios, 'current', lambda: SimpleNamespace(bundle_id='com.from.case', driver=None))
        assert perf_ios._bundle('') == 'com.from.case'
        monkeypatch.setattr(ios, 'current', lambda: None)
        monkeypatch.setattr(ios, 'settings', lambda: {'bundle_id': 'com.from.config'})
        assert perf_ios._bundle('') == 'com.from.config'
        monkeypatch.setattr(ios, 'settings', lambda: {})
        with pytest.raises(ValueError, match='ios.bundle_id'):
            perf_ios._bundle('')

    def test_the_case_follows_the_new_process(self, monkeypatch):
        from ipandora.core import ios
        _d = PerfDriver()
        _session = ios.Session(driver=_d, udid='SIM', bundle_id=BUNDLE)
        monkeypatch.setattr(ios, 'current', lambda: _session)
        perf.cold_start(_d, runs=2)
        assert (_session.process, _session.pid) == ('Shop', '4242')


class TestScenarios:

    def test_recorded_and_read(self, monkeypatch, _quiet):
        _hitch_trace(monkeypatch)
        _d = _device()
        _ran = []
        recorder.begin('test_shop.py::test_feed')
        try:
            _f = perf.scenario(_d, lambda: _ran.append(1), runs=3, package=BUNDLE)
            perf.no_regression(_f.cpu)
        finally:
            _evidence = recorder.end('test_shop.py::test_feed')
        assert len(_ran) == 3
        assert _f.cpu.values == [pytest.approx(50.0 / 3)] * 2 and _f.memory.values == [pytest.approx(60.0)] * 2
        # the action took 0.5 s on the clock: 40 ms of hitches is 80 ms/s
        assert _f.hitch_ratio.values == [80.0, 80.0] and _f.hitches.values == [2.0, 2.0]
        assert _f.memory.name == '内存（物理占用，峰值）' and _f.hitch_ratio.unit == 'ms/s'
        _starts = [_c for _c in _d.calls if _c[0] == 'startPerfRecord']
        assert _starts == [('startPerfRecord', perf_ios.HITCHES, 4242),
                           ('startPerfRecord', perf_ios.ACTIVITY_MONITOR, 4242)] * 3 and not _d.recording
        # every recording kept; what xctrace exported for the counted runs kept as text
        _kinds = [_a['kind'] for _a in _evidence.artifacts]
        assert _kinds.count('perf-trace') == 6 and _kinds.count('perf-raw') == 1
        assert all(os.path.getsize(_a['path']) > 0 for _a in _evidence.artifacts)
        assert [_r['key'] for _r in _evidence.perf] == ['cpu', 'memory', 'hitch_ratio', 'hitches']
        assert _evidence.perf[0]['method'] == 'xctrace' and _evidence.perf[0]['baseline'] is None
        # the warm-up run is recorded but not read
        assert len([_e for _e in _quiet if _e[1]]) == 4

    def test_a_simulator_cpu_and_memory_from_the_mac_and_no_hitches(self, monkeypatch):
        # CI 2026-12-03: Activity Monitor cannot record a simulator; its app is a process of the Mac
        _d = PerfDriver()
        _f = perf.scenario(_d, lambda: None, runs=3, package=BUNDLE)
        assert {_c[1] for _c in _d.calls if _c[0] == 'startPerfRecord'} == {perf_ios.HITCHES}
        # 0.25 s of CPU over the action's 0.5 s: half a core; 51200 KB resident
        assert _f.cpu.values == [pytest.approx(50.0)] * 2 and _f.memory.values == [pytest.approx(50.0)] * 2
        assert _f.memory.name == '内存（常驻，RSS）' and _f.cpu.record['method'].startswith('ps')
        # the hitches template records, but a simulator's trace has no hitches table
        _c = _f.hitch_ratio.at_most(5)
        assert _c.is_gap and _c.name == '卡顿时长比：没有测到' and 'no hitches table' in _c.expr and 'hitches-summary' in _c.expr
        assert perf.no_regression(_f.hitches).is_gap

    def test_a_template_the_device_cannot_record(self):
        _d = _device()
        _d.unsupported = {perf_ios.HITCHES}
        _f = perf.scenario(_d, lambda: None, runs=3, package=BUNDLE)
        assert _f.cpu.n == 2 and 'could not record Animation Hitches' in _f.hitches.unavailable
        _d.unsupported = set(perf_ios.TEMPLATES)
        with pytest.raises(perf.PerfError, match='no recording started'):
            perf.scenario(_d, lambda: None, runs=2, package=BUNDLE)

    @pytest.mark.parametrize('simulator', [False, True])
    def test_not_on_the_mac_keeps_the_traces_and_judges_nothing(self, monkeypatch, _quiet, simulator):
        monkeypatch.setattr(perf_ios, 'exportable', lambda: 'xctrace export only runs on a Mac, and this case '
                                                            'runs on linux')
        recorder.begin('test_shop.py::test_feed')
        try:
            _f = perf.scenario(PerfDriver() if simulator else _device(), lambda: None, runs=2, package=BUNDLE)
        finally:
            _evidence = recorder.end('test_shop.py::test_feed')
        assert all(_s.unavailable.startswith('xctrace export only runs on a Mac') for _s in _f.series.values())
        assert sorted(_f.series) == ['cpu', 'hitch_ratio', 'hitches', 'memory']
        assert _f.cpu.at_most(50).is_gap and perf.no_regression(_f.memory).is_gap
        assert [_a['kind'] for _a in _evidence.artifacts].count('perf-trace') == (2 if simulator else 4)
        assert _quiet == []
        assert _evidence.perf[0]['unavailable'].startswith('xctrace export only runs on a Mac')

    def test_only_the_templates_asked_for(self):
        _d = _device()
        _f = perf.scenario(_d, lambda: None, runs=2, package=BUNDLE, templates=(perf_ios.ACTIVITY_MONITOR,))
        assert sorted(_f.series) == ['cpu', 'memory']
        assert {_c[1] for _c in _d.calls if _c[0] == 'startPerfRecord'} == {perf_ios.ACTIVITY_MONITOR}

    def test_templates_are_for_ios(self):
        from test.testandroid.fake_device import FakeDevice
        with pytest.raises(ValueError, match='templates= is for iOS'):
            perf.scenario(FakeDevice(), lambda: None, package='x', templates=('Activity Monitor',))

    def test_another_app_in_front_is_nothing_to_record(self):
        _d = PerfDriver()
        _d.front = 'com.apple.springboard'
        with pytest.raises(perf.PerfError, match='com.example.shop is not the app in front'):
            perf.scenario(_d, lambda: None, runs=2, package=BUNDLE)

    def test_the_recording_stops_when_the_action_fails(self):
        _d = PerfDriver()

        def _broken():
            raise RuntimeError('the button is gone')
        with pytest.raises(RuntimeError, match='the button is gone'):
            perf.scenario(_d, _broken, runs=2, package=BUNDLE)
        assert not _d.recording and [_c for _c in _d.calls if _c[0] == 'stopPerfRecord']


class TestTheMac:

    def test_where_traces_can_be_read(self, monkeypatch):
        monkeypatch.undo()
        from ipandora.core import ios
        monkeypatch.setattr(perf_ios.sys, 'platform', 'linux')
        assert 'only runs on a Mac' in perf_ios.exportable()
        monkeypatch.setattr(perf_ios.sys, 'platform', 'darwin')
        monkeypatch.setattr(perf_ios.shutil, 'which', lambda _n: None)
        assert 'xcrun is not on the PATH' in perf_ios.exportable()
        monkeypatch.setattr(perf_ios.shutil, 'which', lambda _n: '/usr/bin/xcrun')
        monkeypatch.setattr(ios, 'settings', lambda: {'server': 'http://mac-mini.local:4723'})
        assert 'is on another machine' in perf_ios.exportable()
        monkeypatch.setattr(ios, 'settings', lambda: {'server': 'http://127.0.0.1:4723'})
        assert perf_ios.exportable() == ''

    def test_an_archive_that_escapes_its_folder_is_refused(self, tmp_path):
        import zipfile
        _zip = tmp_path / 'evil.zip'
        with zipfile.ZipFile(_zip, 'w') as _z:
            _z.writestr('../outside.trace/data', b'x')
        with pytest.raises(perf.PerfError, match='outside it'):
            perf_ios._unpacked(str(_zip), str(tmp_path / 'work'))

    def test_the_export_command(self, monkeypatch):
        monkeypatch.undo()
        import subprocess
        _ran = []

        def _run(cmd, **kwargs):
            _ran.append(cmd)
            return SimpleNamespace(returncode=0 if '--toc' in cmd else 3, stdout='<trace-toc/>', stderr='bad xpath')
        monkeypatch.setattr(subprocess, 'run', _run)
        assert perf_ios.xctrace_export('/t/x.trace', toc=True) == '<trace-toc/>'
        with pytest.raises(perf.PerfError, match='exited 3: bad xpath'):
            perf_ios.xctrace_export('/t/x.trace', xpath=perf_ios.table_xpath('hitches'))
        assert _ran == [['xcrun', 'xctrace', 'export', '--input', '/t/x.trace', '--toc'],
                        ['xcrun', 'xctrace', 'export', '--input', '/t/x.trace', '--xpath',
                         '/trace-toc/run[@number="1"]/data/table[@schema="hitches"]']]


class TestWhatTheSimulatorRunTaught:
    """CI, 2026-12-03: the first run on a simulator."""

    def test_a_recording_that_gave_no_trace_is_that_templates_gap(self, monkeypatch):
        # Activity Monitor started on the simulator, then stopPerfRecord said "There is no .trace file found":
        # the case failed and the hitches recording was never stopped
        _d = _device()
        _real = PerfDriver.execute

        def _execute(self, driver_command, params=None):
            params = params or {}
            if (params.get('script') == 'mobile: stopPerfRecord'
                    and (params.get('args') or [{}])[0].get('profileName') == perf_ios.ACTIVITY_MONITOR):
                self.recording.pop(perf_ios.ACTIVITY_MONITOR, None)
                raise RuntimeError("Message: There is no .trace file found for performance profile 'Activity "
                                   "Monitor' and device X. Make sure the selected profile is supported on this device"
                                   "\nStacktrace:\nUnknownError: ...")
            return _real(self, driver_command, params)
        monkeypatch.setattr(PerfDriver, 'execute', _execute)
        _f = perf.scenario(_d, lambda: None, runs=2, package=BUNDLE)
        assert not _d.recording                                       # the hitches recording was stopped too
        assert _f.cpu.unavailable.startswith("the recording of Activity Monitor gave no trace: There is no .trace")
        assert 'Stacktrace' not in _f.cpu.unavailable

    def test_cpu_time_as_ps_prints_it(self):
        assert perf_ios.parse_cputime('0:01.23') == pytest.approx(1.23)
        assert perf_ios.parse_cputime('1:02:03.50') == pytest.approx(3723.5)
        assert perf_ios.parse_cputime('2-01:02:03') == pytest.approx(2 * 86400 + 3723)
        assert perf_ios.parse_cputime('n/a') is None

    def test_the_process_on_the_mac(self, monkeypatch):
        monkeypatch.undo()
        import subprocess
        _answers = iter([SimpleNamespace(returncode=0, stdout='   0:02.50  51200\n'),
                         SimpleNamespace(returncode=1, stdout='')])
        _ran = []

        def _run(cmd, **kwargs):
            _ran.append(cmd)
            return next(_answers)
        monkeypatch.setattr(subprocess, 'run', _run)
        assert perf_ios.host_process('4242') == (2.5, 51200.0)
        assert perf_ios.host_process('4242') is None
        assert _ran[0] == ['/bin/ps', '-o', 'time=,rss=', '-p', '4242']
        assert perf_ios.host_process('not a pid') is None


class TestWhatCR34Found:
    """docs/design/reviews/34-CR34.md"""

    def test_activity_monitor_starts_last_and_stops_first(self):
        # started first, its window took in the seconds the hitches recorder needed to start (CI: 2.95 s)
        _d = _device()
        perf.scenario(_d, lambda: None, runs=2, package=BUNDLE)
        _order = [(_c[0], _c[1]) for _c in _d.calls if _c[0] in ('startPerfRecord', 'stopPerfRecord')][:4]
        assert _order == [('startPerfRecord', perf_ios.HITCHES), ('startPerfRecord', perf_ios.ACTIVITY_MONITOR),
                          ('stopPerfRecord', perf_ios.ACTIVITY_MONITOR), ('stopPerfRecord', perf_ios.HITCHES)]

    def test_a_percentage_is_read_where_it_says_percent(self):
        _xml = samples.ACTIVITY.format(schema='sysmon-process').replace(
            'fmt="10.0%">10.0<', 'fmt="10.0%">0.100<').replace('fmt="30.0%">30.0<', 'fmt="30.0%">0.300<')
        _cols, _rows = perf_ios.parse_table(_xml)
        assert perf_ios.activity_metrics(_cols, _rows, '4242')['cpu'] == pytest.approx(50.0 / 3)
        assert perf_ios._percent({'value': '12.5', 'fmt': ''}) == 12.5

    def test_a_duration_is_read_with_its_unit(self):
        assert perf_ios._milliseconds({'value': '25000000', 'fmt': '25.00 ms'}) == 25.0
        assert perf_ios._milliseconds({'value': '999', 'fmt': '1.5 s'}) == 1500.0
        assert perf_ios._milliseconds({'value': '999', 'fmt': '250 µs'}) == pytest.approx(0.25)
        assert perf_ios._milliseconds({'value': '25000000', 'fmt': ''}) == 25.0

    def test_hitches_without_a_process_column_are_not_counted_as_the_apps(self):
        _xml = samples.HITCHES.replace(
            '<col><mnemonic>process</mnemonic><name>Process</name><engineering-type>process</engineering-type></col>\n',
            '')
        for _cell in ('<process id="3" fmt="Shop (4242)"><pid id="4" fmt="4242">4242</pid></process>',
                      '<process ref="3"/>', '<process id="8" fmt="SpringBoard (99)"><pid id="9" fmt="99">99</pid></process>'):
            _xml = _xml.replace(_cell, '')
        _cols, _rows = perf_ios.parse_table(_xml)
        with pytest.raises(perf.PerfError, match='without a process column'):
            perf_ios.hitch_metrics(_cols, _rows, '4242', 2.0)

    def test_what_xctrace_exported_is_kept_when_the_columns_are_not_there(self, monkeypatch, _quiet):
        # the first run on a real device: the export that shows the real columns must survive the failure
        monkeypatch.setattr(perf_ios, 'xctrace_export', lambda trace, toc=False, xpath='': (
            samples.TOC.format(schema='activity-monitor-process-live') if toc else samples.HITCHES))
        recorder.begin('test_shop.py::test_feed')
        try:
            with pytest.raises(perf.PerfError, match='without the columns expected'):
                perf.scenario(_device(), lambda: None, runs=2, package=BUNDLE,
                              templates=(perf_ios.ACTIVITY_MONITOR,))
        finally:
            _evidence = recorder.end('test_shop.py::test_feed')
        _raw = [_a for _a in _evidence.artifacts if _a['kind'] == 'perf-raw']
        assert len(_raw) == 1 and '<mnemonic>duration</mnemonic>' in open(_raw[0]['path'], encoding='utf-8').read()

    def test_the_launches_are_kept_when_the_element_never_appears(self):
        recorder.begin('test_shop.py::test_start')
        try:
            with pytest.raises(perf.PerfError, match='did not appear'):
                perf.cold_start(PerfDriver(), runs=2, package=BUNDLE, until=(AppiumBy.ACCESSIBILITY_ID, 'Nowhere'))
        finally:
            _evidence = recorder.end('test_shop.py::test_start')
        _raw = [_a for _a in _evidence.artifacts if _a['kind'] == 'perf-raw']
        assert len(_raw) == 1 and 'Nowhere not there after 30s' in open(_raw[0]['path'], encoding='utf-8').read()
