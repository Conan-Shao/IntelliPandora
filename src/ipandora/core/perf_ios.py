# -*- coding: utf-8 -*-
"""
@File  : perf_ios.py
@Time  : 2026-12-03

App performance on iOS (docs/design/decisions/20 phase 2), behind the same
functions as Android: `perf.cold_start(ios)`, `perf.warm_start(ios)`,
`perf.scenario(ios, action)` -- core/perf.py hands an Appium driver here.

Launches are timed black-box: `terminate_app` (cold) or the Home button
(warm), then `activate_app`, until the app is in front -- or until an element
the case names appears. That includes the round trips to Appium and
WebDriverAgent (tens of milliseconds), so it is only good for comparing
with itself; the judgement says "黑盒计时".

A scenario is recorded with Instruments' templates through the XCUITest
driver (`mobile: startPerfRecord` / `stopPerfRecord`, which run `xctrace
record` on the Mac; a simulator needs the Appium server started with
`--allow-insecure perf_record`):

- Activity Monitor: the app's CPU (mean %, of one core) and memory
  (peak physical footprint, MB);
- Animation Hitches: the hitch time ratio (ms of hitches per second of the
  scenario) and the number of hitches -- a simulator records none.

Each recording's .trace is kept as evidence. Reading it takes `xctrace
export`, which only runs on a Mac: when the case does not run on the Mac
the Appium server runs on, the traces are kept and every metric is a gap
saying why. A metric a trace does not have (no hitches on a simulator) is
a gap too. Never a pass.
"""
import base64
import logging
import os
import re
import shutil
import statistics
import sys
import tempfile
import time
import zipfile
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

_log = logging.getLogger(__name__)

ACTIVITY_MONITOR = 'Activity Monitor'
HITCHES = 'Animation Hitches'
TEMPLATES = (ACTIVITY_MONITOR, HITCHES)

ACTIVITY_TABLES = ('activity-monitor-process-live', 'sysmon-process')
"""The table of per-process samples, by the name Xcode gives it (newer first)."""
HITCH_TABLES = ('hitches',)

RECORD_TIMEOUT_MS = 10 * 60 * 1000
"""How long a recording may run before xctrace ends it itself: longer than any scenario."""

EXPORT_TIMEOUT = 120
LAUNCH_TIMEOUT = 30.0
LOCAL_HOSTS = ('127.0.0.1', 'localhost', '::1', '')

METRICS = (('cpu', 'CPU 占用', '%'), ('memory', '内存（物理占用，峰值）', 'MB'),
           ('hitch_ratio', '卡顿时长比', 'ms/s'), ('hitches', '卡顿次数', '次'))
FROM_TEMPLATE = {'cpu': ACTIVITY_MONITOR, 'memory': ACTIVITY_MONITOR, 'hitch_ratio': HITCHES, 'hitches': HITCHES}


def is_ios(device) -> bool:
    """An Appium driver (core/ios.py), not a uiautomator2 device."""
    return callable(getattr(device, 'execute_script', None)) and callable(getattr(device, 'activate_app', None))


def _perf():
    from ipandora.core import perf
    return perf


# -- what xctrace export prints ------------------------------------------------------------------------

def _xml(text: str):
    # bandit B405: the XML is what xctrace on this Mac exported from a trace this case recorded
    import xml.etree.ElementTree as ET  # nosec B405
    try:
        # bandit B314: expat resolves no external entities, and Python's expat limits entity expansion
        return ET.fromstring(text)  # nosec B314
    except ET.ParseError as exc:
        raise _perf().PerfError('xctrace export gave no XML: {}'.format(exc)) from exc


def toc_tables(toc: str) -> List[str]:
    """`xctrace export --toc`: the schemas of the first run's tables, in order."""
    _root = _xml(toc)
    _run = _root.find('.//run')
    return [str(_t.get('schema')) for _t in (_run if _run is not None else _root).iter('table') if _t.get('schema')]


def parse_table(text: str) -> Tuple[List[Dict[str, str]], List[Dict[str, Dict[str, Any]]]]:
    """
    One exported table: its columns ({mnemonic, name, type}) and its rows, each
    {mnemonic: {'value', 'fmt', 'pid'}}. xctrace writes a value once with an `id`
    and refers back to it with `ref`; a row's cells are in the columns' order, an
    empty one a <sentinel/>.
    """
    _root = _xml(text)
    _schema = _root.find('.//schema')
    if _schema is None:
        return [], []
    _cols = [{'mnemonic': (_c.findtext('mnemonic') or '').strip(), 'name': (_c.findtext('name') or '').strip(),
              'type': (_c.findtext('engineering-type') or '').strip()} for _c in _schema.findall('col')]
    _ids = {_e.get('id'): _e for _e in _root.iter() if _e.get('id') is not None}

    def _resolve(element):
        return _ids.get(element.get('ref'), element) if element.get('ref') is not None else element

    _rows = []
    for _row in _root.iter('row'):
        _cells = {}
        for _i, _child in enumerate(list(_row)):
            if _i >= len(_cols):
                break
            _e = _resolve(_child)
            if _e.tag == 'sentinel':
                continue
            _pid = None
            _nested = _e.find('.//pid')
            if _nested is not None:
                _nested = _resolve(_nested)
                _pid = (_nested.text or _nested.get('fmt') or '').strip() or None
            if _pid is None and _e.tag == 'process':
                _m = re.search(r'\((\d+)\)\s*$', _e.get('fmt') or '')
                _pid = _m.group(1) if _m else None
            _cells[_cols[_i]['mnemonic'] or _cols[_i]['name']] = {
                'value': (_e.text or '').strip() or None, 'fmt': _e.get('fmt') or '', 'pid': _pid}
        _rows.append(_cells)
    return _cols, _rows


def _column(cols: List[Dict[str, str]], mnemonics=(), names=(), types=()) -> Optional[str]:
    """The key of the first column matching, by mnemonic, then name, then engineering type."""
    for _want, _field in ((mnemonics, 'mnemonic'), (names, 'name'), (types, 'type')):
        for _w in _want:
            for _c in cols:
                if _c[_field].lower() == _w.lower():
                    return _c['mnemonic'] or _c['name']
    return None


def _columns_seen(cols) -> str:
    return ', '.join('{}/{}/{}'.format(_c['mnemonic'], _c['name'], _c['type']) for _c in cols) or 'none'


def _number(cell) -> Optional[float]:
    if not cell:
        return None
    for _text in (cell.get('value'), cell.get('fmt')):
        _m = re.match(r'\s*(-?\d+(?:\.\d+)?)', _text or '')
        if _m:
            return float(_m.group(1))
    return None


def _percent(cell) -> Optional[float]:
    """
    A percentage, from the formatted value (`10.5%`) when it has the sign: the raw value's unit is
    not documented, and a raw fraction (0.105) read as percent was 100 times too small (CR34).
    """
    _m = re.match(r'\s*(-?\d+(?:\.\d+)?)\s*%', (cell or {}).get('fmt') or '')
    return float(_m.group(1)) if _m else _number(cell)


DURATIONS = {'ns': 1e-6, 'µs': 1e-3, 'us': 1e-3, 'ms': 1.0, 's': 1000.0, 'min': 60000.0}


def _milliseconds(cell) -> Optional[float]:
    """A duration in ms: from its formatted value with its unit (`25.00 ms`); failing that, its raw value in ns."""
    if not cell:
        return None
    _m = re.match(r'\s*(\d+(?:\.\d+)?)\s*(ns|µs|us|ms|s|min)\b', cell.get('fmt') or '')
    if _m:
        return float(_m.group(1)) * DURATIONS[_m.group(2)]
    _raw = _number({'value': cell.get('value')})
    return _raw / 1e6 if _raw is not None else None


def _ours(rows, process_key: Optional[str], pid: str) -> List[Dict[str, Any]]:
    if not process_key:
        return rows
    return [_r for _r in rows if (_r.get(process_key) or {}).get('pid') == str(pid)]


def activity_metrics(cols, rows, pid: str) -> Dict[str, float]:
    """Activity Monitor's samples of the app: mean CPU (%), peak memory (MB). PerfError naming the columns seen."""
    _perf_ = _perf()
    _process = _column(cols, ('process',), ('Process',), ('process',))
    _cpu = _column(cols, ('cpu-percent', 'cpu'), ('% CPU', 'CPU %', 'CPU'), ('system-cpu-percent', 'percent'))
    _memory = _column(cols, ('memory-physical-footprint', 'physical-footprint', 'memory-footprint', 'footprint',
                             'memory-real', 'real-memory', 'memory'),
                      ('Physical Footprint', 'Memory', 'Real Mem', 'Real Memory'))
    if not (_process and _cpu and _memory):
        raise _perf_.PerfError('Activity Monitor table without the columns expected (process, % CPU, memory); '
                               'columns: {}'.format(_columns_seen(cols)))
    _mine = _ours(rows, _process, pid)
    if not _mine:
        _seen = sorted({(_r.get(_process) or {}).get('fmt') for _r in rows} - {None, ''})[:10]
        raise _perf_.PerfError('Activity Monitor has no sample of process {}; processes: {}'.format(
            pid, ', '.join(_seen) or 'none'))
    _out = {}
    _cpus = [_v for _v in (_percent(_r.get(_cpu)) for _r in _mine) if _v is not None]
    if _cpus:
        _out['cpu'] = statistics.mean(_cpus)
    _mems = [_v for _v in (_megabytes(_r.get(_memory)) for _r in _mine) if _v is not None]
    if _mems:
        _out['memory'] = max(_mems)
    return _out


UNITS = {'b': 1.0, 'bytes': 1.0, 'kb': 1024.0, 'kib': 1024.0, 'mb': 1024.0 ** 2, 'mib': 1024.0 ** 2,
         'gb': 1024.0 ** 3, 'gib': 1024.0 ** 3}


def _megabytes(cell) -> Optional[float]:
    """A size-in-bytes cell in MB: its raw value is bytes; failing that, its fmt (`50.00 MiB`) read with its unit."""
    if not cell:
        return None
    _m = re.fullmatch(r'\s*(\d+)\s*', cell.get('value') or '')
    if _m:
        return int(_m.group(1)) / 1024.0 ** 2
    _m = re.match(r'\s*(\d+(?:\.\d+)?)\s*([A-Za-z]+)', cell.get('fmt') or '')
    if _m and _m.group(2).lower() in UNITS:
        return float(_m.group(1)) * UNITS[_m.group(2).lower()] / 1024.0 ** 2
    return None


def hitch_metrics(cols, rows, pid: str, seconds: float) -> Dict[str, float]:
    """Animation Hitches: the app's hitch time ratio (ms per second of the scenario) and number of hitches."""
    _perf_ = _perf()
    _duration = _column(cols, ('duration',), ('Duration',), ('duration',))
    if not _duration:
        raise _perf_.PerfError('hitches table without a duration column; columns: {}'.format(_columns_seen(cols)))
    _process = _column(cols, ('process',), ('Process',), ('process',))
    if not _process:
        # without it every process's hitches -- SpringBoard's too -- would be counted as the app's (CR34)
        raise _perf_.PerfError('hitches table without a process column; columns: {}'.format(_columns_seen(cols)))
    _mine = _ours(rows, _process, pid)
    _total_ms = sum(_v for _v in (_milliseconds(_r.get(_duration)) for _r in _mine) if _v is not None)
    return {'hitch_ratio': _total_ms / seconds if seconds > 0 else 0.0, 'hitches': float(len(_mine))}


# -- the Mac -------------------------------------------------------------------------------------------

def exportable() -> str:
    """'' when this process can read traces (a Mac, xcrun, the Appium server here); else why not."""
    from ipandora.core import ios
    if sys.platform != 'darwin':
        return 'xctrace export only runs on a Mac, and this case runs on {}'.format(sys.platform)
    if not shutil.which('xcrun'):
        return 'xcrun is not on the PATH (Xcode command line tools)'
    _server = str(ios.settings().get('server') or ios.DEFAULT_SERVER)
    if (urlparse(_server).hostname or '') not in LOCAL_HOSTS:
        return 'the Appium server ({}) is on another machine: its traces are kept, not read'.format(
            urlparse(_server).hostname)
    return ''


def xctrace_export(trace: str, toc: bool = False, xpath: str = '') -> str:
    """`xcrun xctrace export` of `trace`, to stdout: its table of contents, or the table `xpath` names."""
    # bandit B404: xctrace is Xcode's own tool, run as a child process, never through a shell
    import subprocess  # nosec B404
    _cmd = ['xcrun', 'xctrace', 'export', '--input', trace] + (['--toc'] if toc else ['--xpath', xpath])
    try:
        # bandit B603: xcrun from Xcode on the PATH, our own arguments and file; no shell
        _done = subprocess.run(_cmd, capture_output=True, text=True, timeout=EXPORT_TIMEOUT)  # nosec B603
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise _perf().PerfError('xctrace export failed: {}'.format(exc)) from exc
    if _done.returncode != 0:
        raise _perf().PerfError('xctrace export exited {}: {}'.format(
            _done.returncode, (_done.stderr or _done.stdout or '').strip()[:300]))
    return _done.stdout


def table_xpath(schema: str) -> str:
    return '/trace-toc/run[@number="1"]/data/table[@schema="{}"]'.format(schema)


def _unpacked(zipped: str, into: str) -> str:
    """The .trace bundle inside the zip the driver returned."""
    with zipfile.ZipFile(zipped) as _z:
        for _name in _z.namelist():
            _target = os.path.realpath(os.path.join(into, _name))
            if not _target.startswith(os.path.realpath(into) + os.sep):
                raise _perf().PerfError('the trace archive names a path outside it: {}'.format(_name))
        _z.extractall(into)
    for _root, _dirs, _files in os.walk(into):
        for _d in _dirs:
            if _d.endswith('.trace'):
                return os.path.join(_root, _d)
    raise _perf().PerfError('the archive the driver returned holds no .trace')


def read_trace(zipped: str, template: str, pid: str, seconds: float, keep: Callable[[str, str], None]) \
        -> Tuple[Dict[str, float], str]:
    """
    The metrics of one recording, and why one is missing ('' when none is). `keep(name, text)` is
    given what xctrace exported, to be kept as evidence.
    """
    _work = tempfile.mkdtemp(prefix='ipandora-trace-')
    try:
        _trace = _unpacked(zipped, _work)
        _toc = xctrace_export(_trace, toc=True)
        _tables = toc_tables(_toc)
        _wanted = ACTIVITY_TABLES if template == ACTIVITY_MONITOR else HITCH_TABLES
        _schema = next((_t for _t in _wanted if _t in _tables), '')
        if not _schema:
            keep('toc', _toc)
            if template == HITCHES:
                # a simulator's trace (CI 2026-12-03, iOS 26.2) has hitches-summary and hitches-*-interval
                # tables but not this one, the hitches themselves
                return {}, 'this trace has no hitches table (on a simulator xctrace writes only hitches-summary and ' \
                           'interval tables, not read); tables: {}'.format(', '.join(sorted(set(_tables))) or 'none')
            raise _perf().PerfError('this trace has no Activity Monitor table ({}); tables: {}'.format(
                ' / '.join(_wanted), ', '.join(_tables) or 'none'))
        _text = xctrace_export(_trace, xpath=table_xpath(_schema))
        keep(_schema, _text)
        _cols, _rows = parse_table(_text)
        if template == ACTIVITY_MONITOR:
            return activity_metrics(_cols, _rows, pid), ''
        return hitch_metrics(_cols, _rows, pid, seconds), ''
    finally:
        shutil.rmtree(_work, ignore_errors=True)


# -- the device ----------------------------------------------------------------------------------------

def device_info(driver) -> Dict[str, Any]:
    """`simulator iPhone 16 / iOS 18.2`: WebDriverAgent's device info, the session's capabilities."""
    try:
        _info = driver.execute_script('mobile: deviceInfo') or {}
    except Exception:  # noqa: BLE001 -- an older WebDriverAgent: the capabilities say enough
        _info = {}
    _caps = dict(getattr(driver, 'capabilities', None) or {})

    def _cap(name):
        return str(_caps.get(name) or _caps.get('appium:' + name) or '')
    _simulator = _info.get('isSimulator')
    if _simulator is None:
        # a simulator's udid is a UUID; a device's is 40 hex digits or 0000XXXX-XXXXXXXXXXXXXXXX
        _simulator = bool(re.fullmatch(r'[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}',
                                       _cap('udid')))
    _simulator = _simulator in (True, 1, '1', 'true', 'True')
    _name = str(_info.get('name') or _cap('deviceName') or _info.get('model') or 'unknown device')
    _version = _cap('platformVersion') or str(_info.get('osVersion') or '') or '?'
    return {'signature': '{}{} / iOS {}'.format('simulator ' if _simulator else '', _name, _version),
            'emulator': _simulator}


def _bundle(bundle_id: str) -> str:
    if bundle_id:
        return bundle_id
    from ipandora.core import ios
    _s = ios.current()
    if _s is not None and _s.bundle_id:
        return _s.bundle_id
    _configured = str(ios.settings().get('bundle_id') or '')
    if not _configured:
        raise ValueError('perf: no app to measure -- configure `ios.bundle_id` or pass package=')
    return _configured


def _followed(driver) -> None:
    """The app was restarted: the case's crash evidence follows its new process (core/ios.py)."""
    from ipandora.core import ios
    _s = ios.current()
    if _s is not None and _s.driver is driver:
        ios.app_started(_s)


def _app_pid(driver, bundle_id: str) -> str:
    try:
        _info = driver.execute_script('mobile: activeAppInfo') or {}
    except Exception as exc:  # noqa: BLE001
        raise _perf().PerfError('could not ask which app is in front: {}'.format(exc)) from exc
    if _info.get('bundleId') not in (None, bundle_id) or not _info.get('pid'):
        raise _perf().PerfError('{} is not the app in front ({}): nothing to record'.format(
            bundle_id, _info.get('bundleId') or 'none'))
    return str(_info['pid'])


def _appeared(driver, until, timeout: float) -> bool:
    _by, _value = until
    _deadline = time.monotonic() + timeout
    while True:
        try:
            if driver.find_elements(_by, _value):
                return True
        except Exception as exc:  # noqa: BLE001 -- the app is still coming up
            _log.debug('looking for %s while the app comes up: %s', _value, exc)
        if time.monotonic() >= _deadline:
            return False
        time.sleep(0.05)


def _raw_evidence(group: str, raw: List[str]) -> str:
    """What was measured or exported so far, into a file of the case's evidence."""
    if not raw:
        return ''
    _path = _perf()._raw_file(group, '\n\n'.join(raw))
    if _path:
        from ipandora.core.evidence import recorder
        recorder.add_artifact({'kind': 'perf-raw', 'path': _path, 'group': group})
    return _path


def launches(driver, key: str, name: str, cold: bool, runs: int, warmup: int, package: str, until,
             settle: float, timeout: float = LAUNCH_TIMEOUT):
    """Black-box launch times (ms): `runs` launches, the first `warmup` not counted."""
    _perf_ = _perf()
    _perf_._check_runs(runs, warmup)
    _perf_._taken([key], "key= (key='login_cold_start')")
    _bundle_ = _bundle(package)
    _info = _perf_.device_info(driver)
    _values, _raw = [], []
    try:
        if not cold:
            driver.activate_app(_bundle_)
        for _i in range(runs):
            if cold:
                driver.terminate_app(_bundle_)
            else:
                driver.execute_script('mobile: pressButton', {'name': 'home'})
            time.sleep(settle)
            _t0 = time.monotonic()
            driver.activate_app(_bundle_)
            if until is not None and not _appeared(driver, until, timeout):
                _raw.append('{} {} {}: {} not there after {:g}s'.format(
                    'cold' if cold else 'warm', _i + 1, _bundle_, until[1], timeout))
                # the launches before this one are the evidence: kept before the case fails (CR34)
                _raw_evidence(key, _raw)
                raise _perf_.PerfError('{} did not appear within {:g}s of launching {}'.format(
                    until[1], timeout, _bundle_))
            _ms = (time.monotonic() - _t0) * 1000.0
            _raw.append('{} {} {}: {:.1f} ms{}'.format('cold' if cold else 'warm', _i + 1, _bundle_, _ms,
                                                       ' (warm-up)' if _i < warmup else ''))
            if _i >= warmup:
                _values.append(round(_ms, 1))
    finally:
        _followed(driver)
    _samples = _perf_.Samples(key=key, name=name, unit='ms', values=_values, device=_info)
    _samples.record['method'] = 'black-box'
    return _perf_._record(_samples, '\n'.join(_raw))


def _keep_trace(data: Any, template: str, run: int, prefix: str) -> str:
    """The base64 zip the driver returned, saved next to the case's other evidence."""
    _perf_ = _perf()
    from ipandora.core import android
    from ipandora.core.evidence import recorder
    _evidence = recorder.current()
    _nodeid = getattr(_evidence, 'nodeid', '') or 'case'
    _path = os.path.join(android._artifacts_dir(), '{}-{}{}-{}-{}.trace.zip'.format(
        android._slug(_nodeid), prefix, re.sub(r'\W+', '-', template).lower(), run + 1, int(time.time() * 1000)))
    try:
        _bytes = base64.b64decode(data if isinstance(data, (str, bytes)) else '')
    except ValueError as exc:
        raise _perf_.PerfError('the driver returned no trace for {}: {}'.format(template, exc)) from exc
    if not _bytes:
        raise _perf_.PerfError('the driver returned no trace for {}'.format(template))
    with open(_path, 'wb') as _f:
        _f.write(_bytes)
    _path = os.path.abspath(_path)
    recorder.add_artifact({'kind': 'perf-trace', 'path': _path, 'group': template})
    return _path


def parse_cputime(text: str) -> Optional[float]:
    """`ps -o time=`: CPU time in seconds -- `0:01.23`, `1:02:03.45` or `2-01:02:03`."""
    _text = (text or '').strip()
    _m = re.fullmatch(r'(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)', _text)
    if not _m:
        return None
    _days, _hours, _minutes, _seconds = _m.groups()
    return ((int(_days or 0) * 24 + int(_hours or 0)) * 60 + int(_minutes)) * 60 + float(_seconds)


def host_process(pid: str) -> Optional[Tuple[float, float]]:
    """
    (CPU seconds, resident KB) of a process of this Mac -- a simulator's app is one -- by `ps`;
    None when it is not there.
    """
    # bandit B404: ps, run as a child process, never through a shell
    import subprocess  # nosec B404
    try:
        _cmd = ['/bin/ps', '-o', 'time=,rss=', '-p', str(int(pid))]
        # bandit B603: the system's /bin/ps, our own arguments; no shell
        _done = subprocess.run(_cmd, capture_output=True, text=True, timeout=10)  # nosec B603
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    _fields = (_done.stdout or '').split()
    if _done.returncode != 0 or len(_fields) != 2:
        return None
    _cpu = parse_cputime(_fields[0])
    try:
        _rss = float(_fields[1])
    except ValueError:
        return None
    return (_cpu, _rss) if _cpu is not None else None


SIMULATOR_NOTE = ('Instruments\' Activity Monitor needs a device (on a simulator xctrace says "Activity monitoring '
                  'service not available"); on a simulator, CPU and memory are read from the Mac\'s process')


def _first_line(exc: Exception) -> str:
    _text = str(exc).strip()
    # selenium's message: "Message: <the driver's error>\nStacktrace: ..."
    _text = _text.split('Stacktrace:', 1)[0].replace('Message:', '').strip()
    return (_text.splitlines()[0][:300] if _text else type(exc).__name__)


def scenario(driver, action: Callable[[], Any], runs: int, warmup: int, package: str, prefix: str, label: str,
             templates=None):
    """
    `templates` None: on a device, Activity Monitor and Animation Hitches; on a simulator, Animation
    Hitches alone, with CPU and memory read from the app's process on the Mac (`ps`) when this case
    runs there -- Activity Monitor cannot record a simulator.
    """
    _perf_ = _perf()
    _perf_._check_runs(runs, warmup)
    _perf_._taken([prefix + _m[0] for _m in METRICS], "prefix= (prefix='feed_')")
    _bundle_ = _bundle(package)
    _info = _perf_.device_info(driver)
    _why_not = exportable()
    _simulator = bool(_info.get('emulator'))
    _host_metrics = _simulator and templates is None
    _host = _host_metrics and not _why_not
    _templates = tuple(templates) if templates is not None else ((HITCHES,) if _simulator else TEMPLATES)
    # Activity Monitor last to start and first to stop, so its samples are the action's: started first, its
    # window took in the seconds the next recorder needed to start, the app idle (CI 2026-12-03: 2.95 s
    # of a 7 s scenario), and the mean CPU was diluted (CR34)
    _templates = tuple(sorted(_templates, key=lambda _t: _t == ACTIVITY_MONITOR))
    _values: Dict[str, List[float]] = {}
    _reasons: Dict[str, str] = {}
    _raw: List[str] = []
    for _i in range(runs):
        _pid = _app_pid(driver, _bundle_)
        _started = []
        for _t in _templates:
            try:
                driver.execute_script('mobile: startPerfRecord', {
                    'profileName': _t, 'pid': int(_pid), 'timeout': RECORD_TIMEOUT_MS})
                _started.append(_t)
            except Exception as exc:  # noqa: BLE001 -- that template's metrics become gaps, saying why
                _reasons[_t] = 'could not record {}: {}'.format(_t, _first_line(exc))
        if not _started and not _host:
            raise _perf_.PerfError('no recording started: {}'.format('; '.join(_reasons.values())))
        _before = host_process(_pid) if _host else None
        _t0 = time.monotonic()
        try:
            action()
        finally:
            _seconds = time.monotonic() - _t0
            _after = host_process(_pid) if _host else None
            _zips = {}
            # each recording stopped on its own: one that failed is that template's gap, not the case's end
            for _t in reversed(_started):
                try:
                    _data = driver.execute_script('mobile: stopPerfRecord', {'profileName': _t})
                    _zips[_t] = _keep_trace(_data, _t, _i, prefix)
                except Exception as exc:  # noqa: BLE001
                    _reasons[_t] = 'the recording of {} gave no trace: {}{}'.format(
                        _t, _first_line(exc), ' -- ' + SIMULATOR_NOTE if _simulator and _t == ACTIVITY_MONITOR
                        else '')
        _raw.append('# run {}{}: pid {}, {:.2f} s{}'.format(
            _i + 1, ' (warm-up)' if _i < warmup else '', _pid, _seconds,
            ', ps before {} after {}'.format(_before, _after) if _host else ''))
        if _i < warmup:
            continue
        if _host and _before and _after and _seconds > 0:
            _values.setdefault('cpu', []).append(100.0 * (_after[0] - _before[0]) / _seconds)
            _values.setdefault('memory', []).append(_after[1] / 1024.0)
        if _why_not:
            continue
        for _t, _zip in _zips.items():
            def _keep(name, text, _t=_t, _run=_i):
                _raw.append('# run {} · {} · {}\n{}'.format(_run + 1, _t, name, text))
            try:
                _metrics, _missing = read_trace(_zip, _t, _pid, _seconds, _keep)
            except _perf_.PerfError as exc:
                if not _host and _t == ACTIVITY_MONITOR:
                    # what xctrace exported is what shows why: kept before the case fails (CR34)
                    _raw_evidence((prefix or 'scenario').rstrip('_'), _raw)
                    raise
                _metrics, _missing = {}, str(exc)
            if _missing:
                _reasons[_t] = _missing
            for _k, _v in _metrics.items():
                _values.setdefault(_k, []).append(_v)
    _series = {}
    _path = _raw_evidence((prefix or 'scenario').rstrip('_'), _raw)
    for _key, _name, _unit in METRICS:
        _template = FROM_TEMPLATE[_key]
        _by_host = _host_metrics and _template == ACTIVITY_MONITOR
        if _template not in _templates and not _by_host:
            continue
        if _by_host and _key == 'memory':
            _name = '内存（常驻，RSS）'
        _s = _perf_.Samples(key=prefix + _key, name='{}{}'.format(label, _name), unit=_unit,
                            values=_values.get(_key, []), device=_info)
        if _key not in _values:
            _s.unavailable = _why_not or _reasons.get(_template) or (
                'the app\'s process was not found on the Mac' if _by_host else 'the trace had no {} data'.format(_name))
        _s.record['method'] = 'ps (simulator process on the Mac)' if _by_host else 'xctrace'
        _perf_._record(_s)
        if _path:
            _s.record['raw'] = _path
        _series[_key] = _s
    return _perf_.Scenario(_series)


__all__ = ['is_ios', 'parse_table', 'toc_tables', 'activity_metrics', 'hitch_metrics', 'exportable', 'host_process',
           'parse_cputime',
           'xctrace_export', 'read_trace', 'device_info', 'launches', 'scenario', 'ACTIVITY_MONITOR', 'HITCHES',
           'TEMPLATES', 'ACTIVITY_TABLES', 'HITCH_TABLES']
