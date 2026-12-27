# -*- coding: utf-8 -*-
"""
@File  : perf_web.py
@Time  : 2026-12-05

Web performance (docs/design/decisions/25): the Core Web Vitals and their lab
companions, measured in the case's own Playwright page and judged with the
rules of App performance (core/perf.py) -- several runs, the median, too
noisy is no verdict, a baseline per machine and browser, the baseline in the
claim.

    from ipandora.core import perf

    def test_home(page):
        home = perf.page_load(page, 'https://shop.test/')       # 5 loads, the first a warm-up
        assert_all(home.lcp.at_most(2500), home.cls.at_most(0.1), perf.no_regression(home.lcp))

    def test_add_to_cart(page):
        page.goto('https://shop.test/item/1')
        add = perf.interaction(page, lambda: page.get_by_role('button', name='加入购物车').click())
        assert_all(add.inp.at_most(200), perf.no_regression(add.inp))

Every number comes from the browser's own interfaces -- the Navigation and
Resource Timing entries, the Paint, Largest Contentful Paint, Layout Shift,
Long Tasks and Event Timing entries of the performance timeline -- read with
PerformanceObserver. Nothing is installed in the page or the browser. An
interface the browser does not have (Firefox has no layout-shift or longtask
entries) is a gap saying so, not a zero.

Every read of the page is a locator call with a time limit: a page with a
JavaScript dialog left open answers nothing, and an unlimited call waited
for ever (CR38).
"""
import contextlib
import json
import os
import platform
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Union

from ipandora.utils.log import logger

READ_TIMEOUT = 10000
"""Milliseconds a read of the page's performance entries may take."""

IDLE_TIMEOUT = 5000
"""Milliseconds a load waits for the network to go quiet before it is read anyway (long polling never does)."""

SETTLE = 0.5
"""Seconds after a load is quiet, or after an interaction, before the entries are read: the last paint has happened."""

LONG_TASK = 50.0
"""Milliseconds of a task past which it blocks (the Total Blocking Time counts what is past it)."""

EVENT_THRESHOLD = 16
"""The least event duration the browser reports (Event Timing's minimum). A shorter interaction counts as this."""

CLS_GAP, CLS_WINDOW = 1000.0, 5000.0
"""Layout shifts are summed in session windows: a gap of 1 s ends one, and none is longer than 5 s."""

LOAD_METRICS = (('ttfb', '首字节（TTFB）', 'ms', 'navigation'),
                ('fcp', '首次内容绘制（FCP）', 'ms', 'paint'),
                ('lcp', '最大内容绘制（LCP）', 'ms', 'largest-contentful-paint'),
                ('cls', '累积布局偏移（CLS）', 'score', 'layout-shift'),
                ('tbt', '总阻塞时间（TBT）', 'ms', 'longtask'),
                ('load', 'load 事件', 'ms', 'navigation'),
                ('transfer', '传输量', 'KB', 'resource'))
"""What a load gives: key, name, unit, and the entry type it is read from."""

INTERACTION_METRICS = (('inp', '交互延迟（INP）', 'ms', 'event'),
                       ('blocking', '阻塞时间（长任务）', 'ms', 'longtask'))

KIND = 'browser'
"""The kind of a browser's signature: its own tolerance (core/perf.py TOLERANCE)."""

# The entries of the document now in the page. Buffered observers see what happened before they
# were made (measured: Chromium buffers paint, largest-contentful-paint, layout-shift and longtask
# entries); a type the browser does not have is reported as such, not as nothing.
READ_LOAD = '''(_, threshold) => new Promise((resolve) => {
  const supported = PerformanceObserver.supportedEntryTypes || [];
  const kept = {};
  const observers = ['paint', 'largest-contentful-paint', 'layout-shift', 'longtask'].filter((t) => supported.includes(t))
    .map((type) => {
      kept[type] = [];
      const o = new PerformanceObserver((list) => kept[type].push(...list.getEntries()));
      o.observe({type, buffered: true});
      return [type, o];
    });
  setTimeout(() => {
    for (const [type, o] of observers) { kept[type].push(...o.takeRecords()); o.disconnect(); }
    const nav = performance.getEntriesByType('navigation')[0];
    const resources = performance.getEntriesByType('resource');
    resolve({
      url: location.href, supported,
      navigation: nav ? {ttfb: nav.responseStart, load: nav.loadEventEnd, transfer: nav.transferSize} : null,
      resources: resources.length, transfer: resources.reduce((sum, r) => sum + (r.transferSize || 0), 0),
      fcp: (kept['paint'] || []).filter((e) => e.name === 'first-contentful-paint').map((e) => e.startTime)[0],
      lcp: (kept['largest-contentful-paint'] || []).map((e) => e.startTime),
      shifts: (kept['layout-shift'] || []).map((e) => [e.startTime, e.value, e.hadRecentInput]),
      tasks: (kept['longtask'] || []).map((e) => [e.startTime, e.duration]),
    });
  }, 0);
})'''

# Before an interaction: observers for its events and long tasks, and a count of the input events
# themselves -- an interaction faster than the least duration the browser reports has no entry.
START_INTERACTION = '''(_, threshold) => {
  const supported = PerformanceObserver.supportedEntryTypes || [];
  const kept = {t0: performance.now(), events: [], tasks: [], inputs: 0, observers: [], supported};
  if (supported.includes('event')) {
    const o = new PerformanceObserver((list) => kept.events.push(
      ...list.getEntries().filter((e) => e.interactionId).map((e) => [e.interactionId, e.duration, e.name])));
    o.observe({type: 'event', durationThreshold: threshold});
    kept.observers.push(o);
  }
  if (supported.includes('longtask')) {
    const o = new PerformanceObserver((list) => kept.tasks.push(
      ...list.getEntries().map((e) => [e.startTime, e.duration])));
    o.observe({type: 'longtask'});
    kept.observers.push(o);
  }
  kept.count = () => { kept.inputs += 1; };
  for (const name of ['pointerdown', 'keydown', 'click']) addEventListener(name, kept.count, {capture: true});
  window.__ipandora_interaction = kept;
  return supported;
}'''

READ_INTERACTION = '''() => new Promise((resolve) => {
  const kept = window.__ipandora_interaction;
  if (!kept) { resolve(null); return; }
  // entries are delivered after the next paint: two frames, then what is queued
  requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => {
    for (const o of kept.observers) {
      const records = o.takeRecords();
      for (const e of records) {
        if (e.entryType === 'event' && e.interactionId) kept.events.push([e.interactionId, e.duration, e.name]);
        if (e.entryType === 'longtask') kept.tasks.push([e.startTime, e.duration]);
      }
      o.disconnect();
    }
    for (const name of ['pointerdown', 'keydown', 'click']) removeEventListener(name, kept.count, {capture: true});
    delete window.__ipandora_interaction;
    resolve({url: location.href, supported: kept.supported, events: kept.events, tasks: kept.tasks,
             inputs: kept.inputs, t0: kept.t0});
  }, 0)));
})'''


@dataclass(frozen=True)
class Throttle:
    """
    A slower machine and network for a measurement (decision 25, phase 2), through the Chrome
    DevTools Protocol, so Chromium only. `cpu`: how many times slower the page's main thread runs
    (1 is the machine's own speed); `latency`: milliseconds added to each request; `download` and
    `upload`: kilobits per second, 0 for no limit.

    The CPU is slowed relative to the machine the browser runs on: 4x on a fast CI machine and 4x
    on a laptop are not the same speed. That is why the machine stays in the signature.
    """
    cpu: float = 1.0
    latency: float = 0.0
    download: float = 0.0
    upload: float = 0.0

    def __post_init__(self):
        if self.cpu < 1:
            raise ValueError('perf: Throttle(cpu=) is how many times slower, 1 or more')
        if min(self.latency, self.download, self.upload) < 0:
            raise ValueError('perf: Throttle latency, download and upload are 0 or more (0: no limit)')
        if self.cpu == 1 and not (self.latency or self.download or self.upload):
            raise ValueError('perf: a Throttle that slows nothing -- leave throttle= out')

    @property
    def spec(self) -> str:
        """What it slows, as a signature and a metric's name carry it: a changed throttle reads differently."""
        _parts = ['CPU {}x'.format(_number(self.cpu))] if self.cpu != 1 else []
        if self.latency or self.download or self.upload:
            _parts.append('网络 {} ms / 下行 {} / 上行 {}'.format(
                _number(self.latency), '{} kbps'.format(_number(self.download)) if self.download else '不限',
                '{} kbps'.format(_number(self.upload)) if self.upload else '不限'))
        return '，'.join(_parts)


def _number(value: float) -> str:
    """
    As written, not rounded: two throttles must not read alike. '{:g}' keeps six significant digits --
    12345.6 and 12345.64 kbps were one signature, one baseline (CR44).
    """
    return repr(float(value)) if float(value) != int(value) else str(int(value))


THROTTLES = {
    # Lighthouse's default for mobile, applied in the browser as DevTools throttling does: slow 4G --
    # a 150 ms round trip, 1.6 Mbps down, 750 Kbps up, scaled as Lighthouse scales them to throttle a
    # real connection (latency x 3.75, throughput x 0.9: 562.5 ms, 1.6 x 1024 x 0.9, 750 x 0.9) --
    # and a CPU four times slower. Written out: the products are not exact in floating point
    'mobile': Throttle(cpu=4, latency=562.5, download=1474.56, upload=675),
}
"""Named throttles: throttle='mobile'."""


def throttle_of(value: Union[None, str, Throttle]) -> Optional[Throttle]:
    if value is None or isinstance(value, Throttle):
        return value
    if value in THROTTLES:
        return THROTTLES[value]
    raise ValueError('perf: throttle= is one of {} or a perf.Throttle(...)'.format(', '.join(sorted(THROTTLES))))


@contextlib.contextmanager
def _overrides(page, info: Dict[str, Any], cold: bool, throttle: Optional[Throttle]):
    """
    The cache turned off and the throttle applied for the measurement, then put back: through one
    session of the Chrome DevTools Protocol, which only Chromium has.
    """
    if not (cold or throttle):
        yield
        return
    if info.get('browser') != 'chromium':
        _browser = info.get('browser') or 'this browser'
        if cold:
            raise ValueError("perf: cache='cold' turns the cache off through the Chrome DevTools Protocol, which "
                             "only Chromium has -- on {} use cache='warm'".format(_browser))
        raise ValueError('perf: throttle= slows the page through the Chrome DevTools Protocol, which only '
                         'Chromium has -- {} cannot be throttled'.format(_browser))
    _cdp = page.context.new_cdp_session(page)
    try:
        _cdp.send('Network.enable')
        if cold:
            _cdp.send('Network.setCacheDisabled', {'cacheDisabled': True})
            # a service worker answers from a cache of its own, which the HTTP cache setting does not reach:
            # an offline-first site loaded "cold" transferred 0.5 KB a load, its stylesheet alone being 68 (CR39)
            _cdp.send('Network.setBypassServiceWorker', {'bypass': True})
        if throttle is not None:
            if throttle.latency or throttle.download or throttle.upload:
                _cdp.send('Network.emulateNetworkConditions', {
                    'offline': False, 'latency': throttle.latency,
                    # bytes per second, from kilobits as Lighthouse converts them; -1 is no limit
                    'downloadThroughput': throttle.download * 1024 / 8 if throttle.download else -1,
                    'uploadThroughput': throttle.upload * 1024 / 8 if throttle.upload else -1})
            if throttle.cpu != 1:
                _cdp.send('Emulation.setCPUThrottlingRate', {'rate': throttle.cpu})
        yield
    finally:
        try:
            # detaching ends the session's overrides as well (CR39: the mutant that skips these
            # lines survives); said here all the same, so what is turned back on is written down
            if cold:
                _cdp.send('Network.setCacheDisabled', {'cacheDisabled': False})
                _cdp.send('Network.setBypassServiceWorker', {'bypass': False})
            if throttle is not None:
                _cdp.send('Network.emulateNetworkConditions',
                          {'offline': False, 'latency': 0, 'downloadThroughput': -1, 'uploadThroughput': -1})
                _cdp.send('Emulation.setCPUThrottlingRate', {'rate': 1})
            _cdp.detach()
        except Exception as exc:  # noqa: BLE001 -- a page closed by the case takes its session with it
            logger.debug('perf: the overrides of a page that is gone are not put back: %s', exc)


def _throttled(info: Dict[str, Any], throttle: Optional[Throttle]) -> Dict[str, Any]:
    """The signature of a throttled measurement: its own baseline, never compared with the machine's own speed."""
    if throttle is None:
        return info
    return dict(info, signature='{} / 限速 {}'.format(info['signature'], throttle.spec), throttle=throttle.spec)


WARM = '暖缓存'
ERROR_PAGE_MARKER = '页面出错'
"""Starts the reason of a load that was answered with an error status: triage reads it (core/triage/rules.py)."""


def _warmed(info: Dict[str, Any], cache: str) -> Dict[str, Any]:
    """
    The same for a load from a warm cache: an easier measurement than the cold one, under a name and a
    baseline of its own. With one name for both, a case changed from cold to warm made the same claim,
    and the judgement inventory saw nothing get weaker (35 §A4).
    """
    return dict(info, signature='{} / {}'.format(info['signature'], WARM), cache=WARM) if cache == 'warm' else info


def _perf():
    from ipandora.core import perf
    return perf


def is_page(target) -> bool:
    """A page of Playwright's synchronous API (core/web.py tells them by type, not by attributes)."""
    from ipandora.core import web
    return web._playwright(target) == 'Page'


def _read(page, script: str, arg=None):
    """One read of the page, given up at READ_TIMEOUT (a locator call: page.evaluate has no limit)."""
    return page.locator('html').evaluate(script, arg, timeout=READ_TIMEOUT)


def browser_info(page) -> Dict[str, Any]:
    """
    {'signature', 'emulator', 'kind', 'browser'}: what a baseline is kept for -- the browser and
    its major version, headless or not, the viewport, and the machine (system, architecture,
    processors). Not the host name: CI's machines are new each run and alike. Asked at each
    measurement, not kept on the page: a case may resize the viewport between two.
    """
    _browser = getattr(page.context, 'browser', None)
    _name = _browser.browser_type.name if _browser is not None else ''
    _version = (_browser.version if _browser is not None else '').split('.')[0]
    try:
        _agent = str(_read(page, '() => navigator.userAgent') or '')
    except Exception:  # noqa: BLE001 -- the signature reads without it
        _agent = ''
    if not _name:
        _name = 'firefox' if 'Firefox/' in _agent else ('chromium' if 'Chrome/' in _agent else 'webkit')
    _size = page.viewport_size
    _parts = ['{} {}{}'.format(_name, _version or '?', ' headless' if 'Headless' in _agent else '').strip(),
              '{}x{}'.format(_size['width'], _size['height']) if _size else 'no viewport',
              '{} {}, {} CPU'.format(platform.system(), platform.machine(), os.cpu_count() or '?')]
    return {'signature': ' / '.join(_parts), 'emulator': False, 'kind': KIND, 'browser': _name}


def cls(shifts: List[list]) -> float:
    """
    Cumulative Layout Shift: the largest session window of the shifts not caused by input --
    a window ends at a gap of CLS_GAP ms or once it is CLS_WINDOW ms long.
    """
    _best = _current = 0.0
    _first = _last = None
    for _start, _value, _input in sorted((_s for _s in shifts or () if not _s[2]), key=lambda _s: _s[0]):
        if _first is None or _start - _last > CLS_GAP or _start - _first > CLS_WINDOW:
            _first, _current = _start, 0.0
        _current += float(_value or 0)
        _last = _start
        _best = max(_best, _current)
    return _best


def blocking(tasks: List[list], after: float = 0.0) -> float:
    """Total Blocking Time: what each long task starting at or after `after` spent past LONG_TASK ms."""
    return sum(max(0.0, float(_d) - LONG_TASK) for _s, _d in tasks or () if float(_s) >= after)


def load_values(reading: Dict[str, Any]) -> Dict[str, float]:
    """The metrics of one load, from what READ_LOAD gave. A metric the page gave nothing for is left out."""
    _out: Dict[str, float] = {}
    _nav = reading.get('navigation') or {}
    _supported = reading.get('supported') or []
    if isinstance(_nav.get('ttfb'), (int, float)) and _nav['ttfb'] > 0:
        _out['ttfb'] = float(_nav['ttfb'])
    if isinstance(_nav.get('load'), (int, float)) and _nav['load'] > 0:
        _out['load'] = float(_nav['load'])
    if isinstance(reading.get('fcp'), (int, float)):
        _out['fcp'] = float(reading['fcp'])
    if reading.get('lcp'):
        _out['lcp'] = float(reading['lcp'][-1])               # the last candidate is the largest
    if 'layout-shift' in _supported:
        _out['cls'] = cls(reading.get('shifts') or [])
    if 'longtask' in _supported:
        _out['tbt'] = blocking(reading.get('tasks') or [], after=_out.get('fcp', 0.0))
    if isinstance(_nav.get('transfer'), (int, float)):
        _out['transfer'] = (float(_nav['transfer']) + float(reading.get('transfer') or 0)) / 1024.0
    return _out


def interaction_values(reading: Dict[str, Any]) -> Dict[str, float]:
    """
    The metrics of one interaction: its latency -- the longest event that belongs to an
    interaction (it has an interactionId), which is what INP takes from one action -- and the long
    tasks in it. Input events but no entry: faster than the browser reports, counted as
    EVENT_THRESHOLD ms. No input event at all: no latency. (The events were grouped by interaction
    first; the longest of the longest is the longest, and the grouping changed nothing: CR39.)
    """
    _out: Dict[str, float] = {}
    _supported = reading.get('supported') or []
    _durations = [float(_duration) for _, _duration, _ in reading.get('events') or ()]
    if 'event' in _supported:
        if _durations:
            _out['inp'] = max(max(_durations), float(EVENT_THRESHOLD))
        elif reading.get('inputs'):
            _out['inp'] = float(EVENT_THRESHOLD)
    if 'longtask' in _supported:
        _out['blocking'] = blocking(reading.get('tasks') or [], after=float(reading.get('t0') or 0.0))
    return _out


def _missing(name: str, entry_type: str, browser: str, supported: List[str]) -> str:
    if supported and entry_type not in supported:
        return '{} 不提供 {} 条目，这个浏览器上测不了{}'.format(browser or '浏览器', entry_type, name)
    return ''


def _series(metrics, values: Dict[str, List[float]], supported: List[str], info: Dict[str, Any],
            prefix: str, label: str, nothing: Dict[str, str]):
    perf = _perf()
    _out = {}
    for _key, _name, _unit, _type in metrics:
        _why = _missing(_name, _type, info.get('browser', ''), supported)
        if not _why and _key not in values:
            # never left out: a metric that is not there reads as a mistake in the case, a gap as what it is
            _why = nothing.get(_key) or '浏览器没有给出{}'.format(_name)
        # the throttle in the name, so in every claim: at_most(2500) without it is an easier judgement
        _named = '{}{}'.format(label, _name)
        if info.get('cache'):
            _named = '{}（{}）'.format(_named, info['cache'])
        if info.get('throttle'):
            _named = '{}（限速 {}）'.format(_named, info['throttle'])
        _out[_key] = perf.Samples(key=prefix + _key, name=_named, unit=_unit,
                                  values=[] if _why else values[_key], device=info, unavailable=_why)
    return _out


def _keep(perf, series, raw: List[Dict[str, Any]], group: str) -> None:
    from ipandora.core.evidence import recorder
    _path = perf._raw_file(group, json.dumps(raw, ensure_ascii=False, indent=1)) if series else ''
    if _path:
        recorder.add_artifact({'kind': 'perf-raw', 'path': _path, 'group': group})
    for _s in series.values():
        perf._record(_s)
        if _path:
            _s.record['raw'] = _path


def page_load(page, url: str = '', runs: Optional[int] = None, cache: str = 'cold', prefix: str = '',
              label: str = '', warmup: int = 1, wait_until: str = 'load', settle: float = SETTLE,
              throttle: Union[None, str, Throttle] = None):
    """
    Load `url` (by default the page's own address) `runs` times in the case's page, the first
    `warmup` not counted, and read each load's metrics once the network is quiet: `.ttfb`, `.fcp`,
    `.lcp`, `.cls`, `.tbt` (long tasks after the first contentful paint, past 50 ms), `.load`
    (the load event's end) and `.transfer` (KB over the network: the document and its resources;
    a cross-origin resource that does not send Timing-Allow-Origin counts as 0).

    `cache='cold'`: the HTTP cache is off for these loads and service workers are bypassed
    (through the Chrome DevTools Protocol, so Chromium only) -- the cookies, storage and login
    of the page stay. `cache='warm'`: the
    cache stays on, and the warm-up fills it. The page is left on `url`.

    `throttle='mobile'` (or a `perf.Throttle(...)`) loads on a slower CPU and network -- Chromium
    only. The throttle is in the signature, so in the baseline, and in every metric's name.
    """
    perf = _perf()
    _runs = perf.SCENARIO_RUNS if runs is None else runs
    perf._check_runs(_runs, warmup)
    if cache not in ('cold', 'warm'):
        raise ValueError("perf: cache= is 'cold' or 'warm'")
    _url = url or page.url
    if not _url or _url == 'about:blank':
        raise ValueError('perf: no address to load -- pass url= or open the page first')
    perf._taken([prefix + _m[0] for _m in LOAD_METRICS], "prefix= (prefix='home_')")
    _throttle = throttle_of(throttle)
    _info = _throttled(_warmed(browser_info(page), cache), _throttle)
    _values: Dict[str, List[float]] = {}
    _raw: List[Dict[str, Any]] = []
    _supported: List[str] = []
    with _overrides(page, _info, cache == 'cold', _throttle):
        for _i in range(_runs):
            try:
                _answer = page.goto(_url, wait_until=wait_until)
            except Exception as exc:  # noqa: BLE001 -- said as a load that did not finish, with what was read
                if 'Timeout' not in type(exc).__name__ and 'Timeout' not in str(exc):
                    raise
                # throttled, a page past the navigation time limit is the page being too slow on that CPU
                # and network; the raw error said only "Timeout 30000ms exceeded", triaged "unknown" (CR44)
                _keep_failed(perf, _raw, prefix or 'page_load')
                raise perf.PerfError('浏览器加载超时：第 {} 次加载没有在导航时限内完成{}（{}）'.format(
                    _i + 1, '（限速 {}）'.format(_throttle.spec) if _throttle else '',
                    str(exc).splitlines()[0][:160])) from exc
            # an error page is quick to paint, and any budget held (35 §A4). None: the address changed only its #part
            _status = getattr(_answer, 'status', None) or 0
            if _status >= 400:
                _keep_failed(perf, _raw, prefix or 'page_load')
                raise perf.PerfError('{}：第 {} 次加载返回 {}，量到的是错误页：{}'.format(
                    ERROR_PAGE_MARKER, _i + 1, _status, _url))
            try:
                page.wait_for_load_state('networkidle', timeout=IDLE_TIMEOUT)
                _quiet = True
            except Exception:  # noqa: BLE001 -- a page that keeps a connection open is read all the same
                _quiet = False
            page.wait_for_timeout(settle * 1000)
            try:
                _reading = _read(page, READ_LOAD, EVENT_THRESHOLD) or {}
            except Exception as exc:  # noqa: BLE001 -- said as a measurement that failed, with what was read
                _keep_failed(perf, _raw, prefix or 'page_load')
                raise perf.PerfError('浏览器：读不到第 {} 次加载的性能条目（{}）'.format(
                    _i + 1, str(exc).splitlines()[0][:160])) from exc
            _reading.update({'run': _i + 1, 'warmup': _i < warmup, 'quiet': _quiet})
            _raw.append(_reading)
            _supported = _reading.get('supported') or _supported
            _landed = _landed_on(page, _answer)
            if _i < warmup:
                continue
            for _k, _v in load_values(_reading).items():
                _values.setdefault(_k, []).append(_v)
    _series_ = _series(LOAD_METRICS, _values, _supported, _info, prefix, label,
                       {'ttfb': '浏览器没有给出响应开始的时间（responseStart 是 0）',
                        'load': '页面的 load 事件还没有结束，见 wait_until=',
                        'fcp': '页面没有画出任何内容（文字、图片、非空白的画布）',
                        'lcp': '页面没有给出最大内容绘制：没有可见的文字或图片，或者加载期间有输入'})
    _group = (prefix or 'page_load').rstrip('_')
    _keep(perf, _series_, _raw, _group)
    for _s in _series_.values():
        _s.record['url'] = _url
        _s.record['cache'] = cache
        if _landed:
            _s.record['landed'] = _landed
        if _throttle is not None:
            _s.record['throttle'] = _throttle.spec
    return perf.Scenario(_series_)


def _landed_on(page, answer) -> str:
    """
    Where a load ended when that is not where it was sent: by the server's redirect or the page's own
    script. '' otherwise. Without the query, which may carry a credential, and the #part.
    """
    _request = getattr(answer, 'request', None)
    if _request is None:
        return ''
    while _request.redirected_from is not None:
        _request = _request.redirected_from
    _to, _from = (_u.split('#')[0].split('?')[0] for _u in (page.url, _request.url))
    return _to if _to != _from else ''


def _keep_failed(perf, raw, group: str) -> None:
    from ipandora.core.evidence import recorder
    _path = perf._raw_file(group, json.dumps(raw, ensure_ascii=False, indent=1))
    if _path:
        recorder.add_artifact({'kind': 'perf-raw', 'path': _path, 'group': group})


def interaction(page, action: Callable[[], Any], runs: Optional[int] = None, prefix: str = '', label: str = '',
                warmup: int = 1, settle: float = SETTLE, reset: Optional[Callable[[], Any]] = None,
                throttle: Union[None, str, Throttle] = None):
    """
    Run `action` -- a click, a key press, a fill -- `runs` times on the case's page, the first
    `warmup` not counted, and measure each: `.inp`, the latency of the interaction as INP counts
    it (from the input to the next paint, the longest event of the longest interaction), and
    `.blocking`, what its long tasks spent past 50 ms. `reset`, when given, runs before each action
    and is not measured (to close the dialog the action opened). An action that leaves the page
    takes the measurement with it: measure navigations with page_load(). `throttle=` as for
    page_load(); `reset` runs throttled too.
    """
    perf = _perf()
    _runs = perf.SCENARIO_RUNS if runs is None else runs
    perf._check_runs(_runs, warmup)
    perf._taken([prefix + _m[0] for _m in INTERACTION_METRICS], "prefix= (prefix='home_')")
    _throttle = throttle_of(throttle)
    _info = _throttled(browser_info(page), _throttle)
    _values: Dict[str, List[float]] = {}
    _raw: List[Dict[str, Any]] = []
    _supported: List[str] = []
    _group = (prefix or 'interaction').rstrip('_')
    with _overrides(page, _info, False, _throttle):
        for _i in range(_runs):
            if reset is not None:
                reset()
            try:
                _supported = list(_read(page, START_INTERACTION, EVENT_THRESHOLD) or _supported)
            except Exception as exc:  # noqa: BLE001 -- the page did not answer before the action
                _keep_failed(perf, _raw, _group)
                raise perf.PerfError('浏览器：第 {} 次交互之前页面没有应答（{}）'.format(
                    _i + 1, str(exc).splitlines()[0][:160])) from exc
            try:
                action()
            except BaseException:
                # the observers and listeners would stay on the page for the rest of the case
                try:
                    _read(page, READ_INTERACTION)
                except Exception as exc:  # noqa: BLE001 -- the action's own error is the one raised
                    logger.debug('perf: the observers of a failed action were not removed: %s', exc)
                raise
            page.wait_for_timeout(settle * 1000)
            try:
                _reading = _read(page, READ_INTERACTION)
            except Exception as exc:  # noqa: BLE001 -- said as a measurement that failed, with what was read
                _keep_failed(perf, _raw, _group)
                raise perf.PerfError('浏览器：读不到第 {} 次交互的性能条目（{}）'.format(
                    _i + 1, str(exc).splitlines()[0][:160])) from exc
            if _reading is None:
                _keep_failed(perf, _raw, _group)
                raise perf.PerfError('浏览器：第 {} 次交互之后页面换了（{}），交互的计时随原来的页面一起没了；'
                                     '测页面跳转请用 page_load()'.format(_i + 1, page.url))
            _reading.update({'run': _i + 1, 'warmup': _i < warmup})
            _raw.append(_reading)
            if _i < warmup:
                continue
            for _k, _v in interaction_values(_reading).items():
                _values.setdefault(_k, []).append(_v)
    _series_ = _series(INTERACTION_METRICS, _values, _supported, _info, prefix, label,
                       {'inp': '动作里没有输入事件（点击、按键），没有交互延迟可测'})
    _keep(perf, _series_, _raw, _group)
    return perf.Scenario(_series_)


__all__ = ['page_load', 'interaction', 'Throttle', 'THROTTLES', 'throttle_of', 'browser_info', 'is_page', 'cls',
           'blocking', 'load_values', 'interaction_values', 'LOAD_METRICS', 'INTERACTION_METRICS', 'EVENT_THRESHOLD', 'LONG_TASK']
