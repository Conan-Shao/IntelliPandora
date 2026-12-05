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
import json
import os
import platform
from typing import Any, Callable, Dict, List, Optional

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
            _why = nothing.get(_key, '')
            if not _why:
                continue
        _out[_key] = perf.Samples(key=prefix + _key, name='{}{}'.format(label, _name), unit=_unit,
                                  values=[] if _why else values[_key], device=info, unavailable=_why)
    return _out


def _taken(prefix: str, keys) -> None:
    """Two measurements of one case under the same keys would share -- and overwrite -- one baseline."""
    from ipandora.core.evidence import recorder
    _evidence = recorder.current()
    _have = {_r.get('key') for _r in getattr(_evidence, 'perf', None) or () if isinstance(_r, dict)}
    _clash = sorted(_have & {prefix + _k for _k in keys})
    if _clash:
        raise ValueError('perf: this case has already measured {} -- give each measurement its own prefix= '
                         '(prefix=\'home_\')'.format(', '.join(_clash)))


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
              label: str = '', warmup: int = 1, wait_until: str = 'load', settle: float = SETTLE):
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
    """
    perf = _perf()
    _runs = perf.SCENARIO_RUNS if runs is None else runs
    perf._check_runs(_runs, warmup)
    if cache not in ('cold', 'warm'):
        raise ValueError("perf: cache= is 'cold' or 'warm'")
    _url = url or page.url
    if not _url or _url == 'about:blank':
        raise ValueError('perf: no address to load -- pass url= or open the page first')
    _taken(prefix, [_m[0] for _m in LOAD_METRICS])
    _info = browser_info(page)
    _cdp = None
    if cache == 'cold':
        if _info.get('browser') != 'chromium':
            raise ValueError("perf: cache='cold' turns the cache off through the Chrome DevTools Protocol, which "
                             "only Chromium has -- on {} use cache='warm'".format(_info.get('browser') or 'this browser'))
        _cdp = page.context.new_cdp_session(page)
        _cdp.send('Network.enable')
        _cdp.send('Network.setCacheDisabled', {'cacheDisabled': True})
        # a service worker answers from a cache of its own, which the HTTP cache setting does not reach:
        # an offline-first site loaded "cold" transferred 0.5 KB a load, its stylesheet alone being 68 (CR39)
        _cdp.send('Network.setBypassServiceWorker', {'bypass': True})
    _values: Dict[str, List[float]] = {}
    _raw: List[Dict[str, Any]] = []
    _supported: List[str] = []
    try:
        for _i in range(_runs):
            page.goto(_url, wait_until=wait_until)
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
            if _i < warmup:
                continue
            for _k, _v in load_values(_reading).items():
                _values.setdefault(_k, []).append(_v)
    finally:
        if _cdp is not None:
            try:
                # detaching ends the session's overrides as well (CR39: the mutant that skips these
                # two lines survives); said here all the same, so what is turned back on is written down
                _cdp.send('Network.setCacheDisabled', {'cacheDisabled': False})
                _cdp.send('Network.setBypassServiceWorker', {'bypass': False})
                _cdp.detach()
            except Exception as exc:  # noqa: BLE001 -- a page closed by the case takes its session with it
                logger.debug('perf: the cache of a page that is gone is not turned back on: %s', exc)
    _series_ = _series(LOAD_METRICS, _values, _supported, _info, prefix, label,
                       {'fcp': '页面没有画出任何内容（文字、图片、非空白的画布）',
                        'lcp': '页面没有给出最大内容绘制：没有可见的文字或图片，或者加载期间有输入'})
    _group = (prefix or 'page_load').rstrip('_')
    _keep(perf, _series_, _raw, _group)
    for _s in _series_.values():
        _s.record['url'] = _url
        _s.record['cache'] = cache
    return perf.Scenario(_series_)


def _keep_failed(perf, raw, group: str) -> None:
    from ipandora.core.evidence import recorder
    _path = perf._raw_file(group, json.dumps(raw, ensure_ascii=False, indent=1))
    if _path:
        recorder.add_artifact({'kind': 'perf-raw', 'path': _path, 'group': group})


def interaction(page, action: Callable[[], Any], runs: Optional[int] = None, prefix: str = '', label: str = '',
                warmup: int = 1, settle: float = SETTLE, reset: Optional[Callable[[], Any]] = None):
    """
    Run `action` -- a click, a key press, a fill -- `runs` times on the case's page, the first
    `warmup` not counted, and measure each: `.inp`, the latency of the interaction as INP counts
    it (from the input to the next paint, the longest event of the longest interaction), and
    `.blocking`, what its long tasks spent past 50 ms. `reset`, when given, runs before each action
    and is not measured (to close the dialog the action opened). An action that leaves the page
    takes the measurement with it: measure navigations with page_load().
    """
    perf = _perf()
    _runs = perf.SCENARIO_RUNS if runs is None else runs
    perf._check_runs(_runs, warmup)
    _taken(prefix, [_m[0] for _m in INTERACTION_METRICS])
    _info = browser_info(page)
    _values: Dict[str, List[float]] = {}
    _raw: List[Dict[str, Any]] = []
    _supported: List[str] = []
    _group = (prefix or 'interaction').rstrip('_')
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


__all__ = ['page_load', 'interaction', 'browser_info', 'is_page', 'cls', 'blocking', 'load_values',
           'interaction_values', 'LOAD_METRICS', 'INTERACTION_METRICS', 'EVENT_THRESHOLD', 'LONG_TASK']
