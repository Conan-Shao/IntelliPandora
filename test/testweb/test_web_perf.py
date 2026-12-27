# -*- coding: utf-8 -*-
"""
@File  : test_web_perf.py
@Time  : 2026-12-05

Web performance (core/perf_web.py, docs/design/decisions/25): a page loaded
and an action repeated in a real Chromium against a local site, the metrics
read from the browser's own performance entries and judged with the rules of
App performance -- the median, too noisy is no verdict, a baseline per
browser and machine, the baseline in the claim.

The site is built so its numbers are known: a script that keeps the main
thread busy for a set time after the first paint (a long task of known
length), a banner pushed in after load (a layout shift), a button whose
handler is busy for a set time (an interaction of known latency), files of
known size.
"""
import json
import os
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ipandora.core import perf, perf_web
from ipandora.core.assertion.check import Kind
from ipandora.core.evidence import recorder
from ipandora.core.triage.rules import Category, classify
from test.ports import closed_port

pytest.importorskip('playwright', reason='web tests need the `web` extra')
pytest.importorskip('pytest_playwright', reason='web tests need the `web` extra')

BUSY_CLICK = 120
"""Milliseconds the button's handler keeps the main thread: the interaction's latency is at least this."""

BUSY_AFTER_PAINT = 150
"""Milliseconds of a task started after the first paint: 100 ms of it past the long-task line."""

BUSY_BEFORE_PAINT = 120
"""Milliseconds of a script in the head, before anything is painted: not blocking time, which counts after FCP."""

LATE_BLOCK = 300
"""Milliseconds after load that a block larger than anything before it appears: the last LCP candidate."""

SHOP = '''<!doctype html><html><head><meta charset="utf-8"><title>Shop</title>
<link rel="stylesheet" href="s.css">
<script>const t0 = performance.now(); while (performance.now() - t0 < {before}) {{}}</script></head><body>
<h1>Shop</h1><p id="p">Hero image and three items</p>
<button id="add" onclick="const t = performance.now(); while (performance.now() - t < {click}) {{}}; this.textContent = 'Added'">Add</button>
<button id="quick" onclick="this.dataset.n = (+this.dataset.n || 0) + 1">Quick</button>
<a id="away" href="other.html">Other page</a>
<script>
  // after the first paint: a long task of known length, then a banner that pushes the page down
  requestAnimationFrame(() => setTimeout(() => {{
    const t = performance.now(); while (performance.now() - t < {busy}) {{}}
  }}, 50));
  addEventListener('load', () => setTimeout(() => {{
    const d = document.createElement('div'); d.style.height = '150px'; d.textContent = 'Sale';
    document.body.insertBefore(d, document.body.firstChild);
  }}, 100));
  // later, at the end of the page (nothing moves): a block larger than everything before it
  addEventListener('load', () => setTimeout(() => {{
    const p = document.createElement('p'); p.style.font = '40px sans-serif';
    p.textContent = 'Winter sale on every tea and every cup in the shop, this week only. '.repeat(3);
    document.body.appendChild(p);
  }}, {late}));
</script></body></html>'''.format(click=BUSY_CLICK, busy=BUSY_AFTER_PAINT, before=BUSY_BEFORE_PAINT, late=LATE_BLOCK)

OFFLINE = '''<!doctype html><html><head><meta charset="utf-8"><title>Offline first</title>
<link rel="stylesheet" href="s.css"></head><body><h1>Offline-first shop</h1>
<script>navigator.serviceWorker.register('sw.js')</script></body></html>'''

WORKER = '''
self.addEventListener('install', (e) => {{ self.skipWaiting(); e.waitUntil(caches.open('v1').then((c) => c.addAll(['s.css']))); }});
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', (e) => e.respondWith(caches.match(e.request).then((r) => r || fetch(e.request))));
'''.replace('{{', '{').replace('}}', '}')

CSS = 'body { font: 16px sans-serif; margin: 2em }\n' * 300          # 13 KB

# A fixed amount of work, not a fixed time: a loop that runs until a time is up does less under a slowed
# CPU, it does not take longer. ?n= is how many rounds -- calibrated on the machine (TestThrottle.rounds).
WORK = '''<!doctype html><html><head><meta charset="utf-8"><title>Work</title></head><body><h1>Work</h1>
<button id="work" onclick="window.spin(); this.textContent = 'Done'">Work</button>
<script>
  window.spin = () => {{ let x = 0; const n = +new URLSearchParams(location.search).get('n'); for (let i = 0; i < n; i++) {{ x += Math.sqrt(i) }} return x }};
  requestAnimationFrame(() => setTimeout(window.spin, 50));
</script></body></html>'''.replace('{{', '{').replace('}}', '}')


def _browser_or_skip():
    from playwright.sync_api import sync_playwright
    try:
        with sync_playwright() as _p:
            _p.chromium.launch().close()
    except Exception as exc:  # noqa: BLE001
        if os.environ.get('IPANDORA_REQUIRE_BROWSER'):
            raise
        pytest.skip('no Chromium for Playwright here ({})'.format(str(exc).splitlines()[0][:80]))


@pytest.fixture(scope='module')
def site(tmp_path_factory):
    _browser_or_skip()
    _root = tmp_path_factory.mktemp('site')
    (_root / 'shop.html').write_text(SHOP, encoding='utf-8')
    (_root / 'other.html').write_text('<!doctype html><title>Other</title><h1>Other</h1>', encoding='utf-8')
    (_root / 's.css').write_text(CSS, encoding='utf-8')
    (_root / 'offline.html').write_text(OFFLINE, encoding='utf-8')
    (_root / 'sw.js').write_text(WORKER, encoding='utf-8')
    (_root / 'empty.html').write_text('<!doctype html><title>Empty</title><body></body>', encoding='utf-8')
    (_root / 'work.html').write_text(WORK, encoding='utf-8')
    (_root / 'old').mkdir()
    (_root / 'old' / 'index.html').write_text('<!doctype html><title>Old</title><h1>Old</h1>', encoding='utf-8')
    (_root / 'gone.html').write_text('<!doctype html><script>location.replace("other.html?t=1")</script>', encoding='utf-8')

    class _Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass
    _server = ThreadingHTTPServer(('127.0.0.1', 0), partial(_Quiet, directory=str(_root)))
    _server.daemon_threads = True
    threading.Thread(target=_server.serve_forever, daemon=True).start()
    yield 'http://127.0.0.1:{}'.format(_server.server_address[1])
    _server.shutdown()
    _server.server_close()


@pytest.fixture(scope='module')
def chromium(site):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as _p:
        _b = _p.chromium.launch()
        yield _b
        _b.close()


@pytest.fixture
def tab(chromium):
    _context = chromium.new_context(viewport={'width': 1000, 'height': 700})
    _page = _context.new_page()
    yield _page
    _context.close()


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    from ipandora.core.assertion import visual
    monkeypatch.setenv(visual.ARTIFACTS_VAR, str(tmp_path / 'artifacts'))
    monkeypatch.delenv(visual.UPDATE_VAR, raising=False)
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'conf'))
    monkeypatch.setenv('IPANDORA_RUNS_DIR', str(tmp_path / 'home' / 'runs'))
    monkeypatch.setattr(perf_web, 'SETTLE', 0.3)
    (tmp_path / 'artifacts').mkdir()


@pytest.fixture
def case():
    recorder.begin('test_web_perf::case')
    yield recorder.current()
    recorder.end('test_web_perf::case')


class TestPageLoad:

    def test_the_metrics_of_a_load(self, site, tab, case):
        _load = perf.page_load(tab, site + '/shop.html', runs=4)
        assert sorted(_load.series) == ['cls', 'fcp', 'lcp', 'load', 'tbt', 'transfer', 'ttfb']
        for _s in _load.series.values():
            assert _s.n == 3 and not _s.unavailable, _s.key                   # the first load is a warm-up
        # the task after the first paint: 150 ms, 100 of it past the line (timers are coarse: a few ms);
        # the head script's 120 ms come before anything is painted and are not counted (with them: ~170)
        assert 80 <= _load.tbt.median <= 140, _load.tbt.values
        # the largest contentful paint is the last candidate: the block that comes 300 ms after load
        assert _load.lcp.median >= _load.fcp.median + LATE_BLOCK - 50, (_load.fcp.values, _load.lcp.values)
        # a banner 150 px high pushed in above everything: a shift, the same every time
        assert _load.cls.median > 0.01 and _load.cls.spread == 0
        assert _load.ttfb.median <= _load.fcp.median <= _load.lcp.median
        # cold: the document and the stylesheet over the network each time
        _size = (len(SHOP.encode()) + len(CSS)) / 1024.0
        assert all(_size <= _v <= _size + 2 for _v in _load.transfer.values), _load.transfer.values
        assert tab.url == site + '/shop.html'

    def test_what_the_case_keeps(self, site, tab, case):
        _load = perf.page_load(tab, site + '/shop.html', runs=4)
        _records = {_r['key']: _r for _r in case.perf}
        assert sorted(_records) == sorted(_load.series)
        _lcp = _records['lcp']
        assert _lcp['kind'] == 'browser' and _lcp['url'] == site + '/shop.html' and _lcp['cache'] == 'cold'
        assert _lcp['device'].startswith('chromium ') and ' headless / 1000x700 / ' in _lcp['device']
        # what the browser gave, every run including the warm-up, kept as a file next to the other artifacts
        [_artifact] = [_a for _a in case.artifacts if _a['kind'] == 'perf-raw']
        _raw = json.loads(open(_artifact['path'], encoding='utf-8').read())
        assert [(_r['run'], _r['warmup']) for _r in _raw] == [(1, True), (2, False), (3, False), (4, False)]
        assert 'largest-contentful-paint' in _raw[0]['supported'] and _raw[0]['url'] == site + '/shop.html'

    def test_warm_loads_take_the_stylesheet_from_the_cache(self, site, tab, case):
        _cold = perf.page_load(tab, site + '/shop.html', runs=3)
        _warm = perf.page_load(tab, site + '/shop.html', runs=3, cache='warm', prefix='warm_')
        assert _warm.transfer.median < _cold.transfer.median - len(CSS) / 1024.0 / 2
        assert _warm.lcp.key == 'warm_lcp'

    def test_cold_is_cold_behind_a_service_worker_too(self, site, tab, case):
        # the worker keeps the stylesheet in a cache of its own, which the HTTP cache setting does not reach:
        # cold, each load transferred half a kilobyte (CR39)
        tab.goto(site + '/offline.html')
        tab.wait_for_function('navigator.serviceWorker.controller !== null', timeout=10000)
        _cold = perf.page_load(tab, site + '/offline.html', runs=3)
        assert all(_v >= len(CSS) / 1024.0 for _v in _cold.transfer.values), _cold.transfer.values
        # and the worker is in use again afterwards
        tab.goto(site + '/offline.html')
        _css = tab.evaluate("performance.getEntriesByType('resource').filter(r => r.name.endsWith('s.css'))[0]")
        assert _css['transferSize'] < len(CSS) / 2

    def test_the_cache_is_turned_back_on(self, site, tab, case):
        perf.page_load(tab, site + '/shop.html', runs=2)
        tab.goto(site + '/shop.html')
        tab.goto(site + '/shop.html')
        _css = tab.evaluate("performance.getEntriesByType('resource').filter(r => r.name.endsWith('s.css'))[0]")
        assert _css['transferSize'] < len(CSS) / 2          # served from the cache again

    def test_the_viewport_of_each_measurement(self, site, tab, case):
        _first = perf.page_load(tab, site + '/shop.html', runs=2)
        tab.set_viewport_size({'width': 400, 'height': 800})
        _second = perf.page_load(tab, site + '/shop.html', runs=2, prefix='narrow_')
        assert ' / 1000x700 / ' in _first.lcp.device['signature'] and ' / 400x800 / ' in _second.lcp.device['signature']

    def test_a_page_with_nothing_on_it(self, site, tab, case, tmp_path):
        _empty = perf.page_load(tab, site + '/empty.html', runs=2)
        assert '没有画出任何内容' in _empty.fcp.unavailable and _empty.lcp.unavailable
        assert _empty.fcp.at_most(1000).is_gap and _empty.load.n == 1

    def test_its_own_address_by_default(self, site, tab, case):
        tab.goto(site + '/shop.html')
        assert perf.page_load(tab, runs=2).lcp.record['url'] == site + '/shop.html'

    def test_what_it_refuses(self, site, tab, case):
        with pytest.raises(ValueError, match='no address'):
            perf.page_load(tab, runs=2)
        with pytest.raises(ValueError, match='more than warmup'):
            perf.page_load(tab, site + '/shop.html', runs=1)
        with pytest.raises(ValueError, match="'cold' or 'warm'"):
            perf.page_load(tab, site + '/shop.html', cache='hot')

    def test_two_measurements_under_one_name_are_refused(self, site, tab, case):
        # they would share -- and overwrite -- one baseline
        perf.page_load(tab, site + '/shop.html', runs=2)
        with pytest.raises(ValueError, match="already measured .*prefix="):
            perf.page_load(tab, site + '/other.html', runs=2)
        assert perf.page_load(tab, site + '/other.html', runs=2, prefix='other_').lcp.key == 'other_lcp'

    def test_cold_needs_chromium(self, site, tab, case, monkeypatch):
        monkeypatch.setattr(perf_web, 'browser_info', lambda _p: {'signature': 'firefox 157 / 1000x700', 'browser':
                                                                    'firefox', 'kind': 'browser', 'emulator': False})
        with pytest.raises(ValueError, match="only Chromium has -- on firefox use cache='warm'"):
            perf.page_load(tab, site + '/shop.html')


class TestInteraction:

    def test_the_latency_of_a_click(self, site, tab, case):
        tab.goto(site + '/shop.html')
        _add = perf.interaction(tab, lambda: tab.click('#add'), runs=4)
        assert sorted(_add.series) == ['blocking', 'inp']
        assert _add.inp.n == 3 and BUSY_CLICK <= _add.inp.median <= BUSY_CLICK + 60, _add.inp.values
        assert BUSY_CLICK - 50 - 10 <= _add.blocking.median <= BUSY_CLICK, _add.blocking.values

    def test_an_interaction_faster_than_the_browser_reports(self, site, tab, case):
        # no event entry under 16 ms: counted as 16, not as "no interaction"
        tab.goto(site + '/shop.html')
        tab.wait_for_timeout(500)
        _quick = perf.interaction(tab, lambda: tab.click('#quick'), runs=4)
        assert _quick.inp.median <= 40 and not _quick.inp.unavailable
        assert _quick.blocking.median == 0

    def test_an_action_without_input_has_no_latency(self, site, tab, case):
        tab.goto(site + '/shop.html')
        _none = perf.interaction(tab, lambda: tab.evaluate('1 + 1'), runs=3)
        assert _none.inp.unavailable and '没有输入事件' in _none.inp.unavailable
        _c = _none.inp.at_most(200)
        assert _c.is_gap and _c.ok

    def test_an_action_that_leaves_the_page(self, site, tab, case):
        tab.goto(site + '/shop.html')
        with pytest.raises(perf.PerfError) as _raised:
            perf.interaction(tab, lambda: tab.click('#away'), runs=3)
        assert '页面换了' in str(_raised.value) and 'page_load()' in str(_raised.value)
        _f = classify('t::c', 'failed', 'E   ipandora.core.perf.PerfError: {}'.format(_raised.value))
        assert _f.category == Category.ENVIRONMENT and '浏览器没有给出性能条目' in _f.reason

    def test_a_dialog_left_open_is_a_measurement_that_failed_not_a_hang(self, site, tab, case, monkeypatch):
        # a page with alert() open answers nothing; every read has a time limit (CR38)
        import time
        monkeypatch.setattr(perf_web, 'READ_TIMEOUT', 700)
        tab.goto(site + '/shop.html')
        tab.on('dialog', lambda dialog: None)                  # left open
        _started = time.monotonic()
        with pytest.raises(perf.PerfError) as _raised:
            perf.interaction(tab, lambda: tab.evaluate('setTimeout(() => alert(1), 0)'), runs=3)
        assert time.monotonic() - _started < 15
        assert '读不到第 1 次交互的性能条目' in str(_raised.value) and 'Timeout 700ms' in str(_raised.value)
        _f = classify('t::c', 'failed', 'E   ipandora.core.perf.PerfError: {}'.format(_raised.value))
        assert _f.category == Category.ENVIRONMENT and '对话框' in _f.reason

    def test_an_action_that_fails_leaves_nothing_on_the_page(self, site, tab, case):
        tab.goto(site + '/shop.html')

        def _broken():
            tab.click('#quick')
            raise RuntimeError('the case\'s own error')
        with pytest.raises(RuntimeError, match="the case's own error"):
            perf.interaction(tab, _broken, runs=3)
        assert tab.evaluate('window.__ipandora_interaction === undefined')

    def test_reset_runs_before_each_action_unmeasured(self, site, tab, case):
        tab.goto(site + '/shop.html')
        _resets = []
        perf.interaction(tab, lambda: tab.click('#quick'), runs=3, reset=lambda: _resets.append(tab.url))
        assert len(_resets) == 3


class TestJudged:

    def test_budgets(self, site, tab, case):
        _load = perf.page_load(tab, site + '/shop.html', runs=4)
        _cls = _load.cls.at_most(0.01)
        assert not _cls.ok and _cls.claim == '累积布局偏移（CLS）中位数（分值） <= 0.01'
        assert '中位数 0.' in _cls.expr and '预算 0.010' in _cls.expr
        assert _load.lcp.at_most(10000).ok and _load.lcp.at_most(10000).claim == '最大内容绘制（LCP）中位数（ms） <= 10000'

    def test_against_the_baseline_of_this_browser_and_machine(self, site, tab, case, tmp_path):
        _load = perf.page_load(tab, site + '/shop.html', runs=4)
        _signature = _load.lcp.device['signature']
        _gap = perf.no_regression(_load.tbt)
        assert _gap.is_gap and _signature in _gap.expr
        perf.save_baseline(str(tmp_path / 'conf' / 'perf_baseline.json'),
                           {'devices': {_signature: {case.nodeid: {'tbt': {'median': 40.0}}}}})
        _c = perf.no_regression(_load.tbt)
        # a browser's tolerance: 20%, and the floor of 50 ms
        assert _c.claim == '总阻塞时间（TBT）中位数 <= max(基准 40 ms x 1.2, 基准 + 50 ms)（{}）'.format(_signature)
        # on a busy machine the series may be too noisy to judge, and then it does not hold whatever the median
        assert _c.ok == (_load.tbt.stable and _load.tbt.median <= 90)

    def test_a_metric_the_browser_does_not_have_is_a_gap(self):
        _info = {'signature': 'firefox 157 / 1000x700 / Linux x86_64, 4 CPU', 'browser': 'firefox',
                 'kind': 'browser', 'emulator': False}
        _reading = {'supported': ['navigation', 'paint', 'largest-contentful-paint', 'resource', 'event'],
                    'navigation': {'ttfb': 2.0, 'load': 117.0, 'transfer': 7000}, 'fcp': 117.0, 'lcp': [117.0],
                    'resources': 1, 'transfer': 0}
        _values = {_k: [_v] * 3 for _k, _v in perf_web.load_values(_reading).items()}
        assert sorted(_values) == ['fcp', 'lcp', 'load', 'transfer', 'ttfb']
        _series = perf_web._series(perf_web.LOAD_METRICS, _values, _reading['supported'], _info, '', '', {})
        assert _series['cls'].unavailable == 'firefox 不提供 layout-shift 条目，这个浏览器上测不了累积布局偏移（CLS）'
        assert _series['tbt'].unavailable and _series['tbt'].at_most(200).is_gap
        assert perf.no_regression(_series['cls']).kind == Kind.GAP

    def test_a_time_the_browser_did_not_give_is_a_gap(self):
        """Firefox gives responseStart 0 now and then: the metric was left out, and `home.ttfb` an error (CR86)."""
        _reading = {'navigation': {'ttfb': 0, 'load': 0, 'transfer': 610}, 'supported': [], 'fcp': 40, 'lcp': [40]}
        _values = {_k: [_v] * 3 for _k, _v in perf_web.load_values(_reading).items()}
        assert 'ttfb' not in _values and 'load' not in _values          # 0 is "not given", not a fast answer
        _series = perf_web._series(perf_web.LOAD_METRICS, _values, _reading['supported'],
                                   {'browser': 'firefox', 'signature': 'x'}, '', '', {})
        assert set(_series) == {_m[0] for _m in perf_web.LOAD_METRICS}
        assert '没有给出' in _series['ttfb'].unavailable and _series['ttfb'].at_most(200).is_gap
        assert _series['load'].unavailable and _series['fcp'].median == 40

    def test_a_noisy_series_is_no_verdict(self):
        _s = perf.Samples(key='lcp', name='最大内容绘制（LCP）', unit='ms', values=[16, 108, 20, 112, 16, 108],
                          device={'signature': 'chromium 158', 'kind': 'browser'})
        _c = _s.at_most(100)
        assert not _c.ok and perf.UNSTABLE_MARKER in _c.expr
        assert _s.at_most(2500).ok          # no median of these is past it, whatever the noise


class TestTheMetricsAsDefined:

    def test_cls_is_the_largest_session_window(self):
        # windows end at a gap of 1 s or after 5 s; shifts right after input do not count
        assert perf_web.cls([]) == 0
        assert perf_web.cls([[100, 0.1, False], [600, 0.05, False]]) == pytest.approx(0.15)
        assert perf_web.cls([[100, 0.1, False], [1200, 0.05, False]]) == pytest.approx(0.1)
        assert perf_web.cls([[100, 0.1, True], [600, 0.05, False]]) == pytest.approx(0.05)
        _steady = [[_t, 0.01, False] for _t in range(0, 7000, 500)]           # never a 1 s gap, 14 shifts
        assert perf_web.cls(_steady) == pytest.approx(0.11)                  # 0..5000 ms: 11 of them

    def test_blocking_time_counts_what_is_past_50_ms(self):
        assert perf_web.blocking([[10, 40], [100, 120], [500, 51]]) == pytest.approx(71)
        assert perf_web.blocking([[10, 300], [100, 120]], after=50) == pytest.approx(70)

    def test_the_latency_is_the_longest_event_of_the_longest_interaction(self):
        _reading = {'supported': ['event', 'longtask'], 'inputs': 3, 't0': 0,
                    'events': [[7, 40, 'pointerdown'], [7, 136, 'click'], [8, 24, 'keydown']], 'tasks': []}
        assert perf_web.interaction_values(_reading) == {'inp': 136.0, 'blocking': 0.0}
        assert perf_web.interaction_values(dict(_reading, events=[]))['inp'] == perf_web.EVENT_THRESHOLD
        assert 'inp' not in perf_web.interaction_values(dict(_reading, events=[], inputs=0))


class TestThrottle:
    """Decision 25, phase 2: a slower CPU and network, through the Chrome DevTools Protocol."""

    @staticmethod
    def rounds(tab, site, ms):
        """How many rounds of the work page's loop take `ms` on this machine, unthrottled: the median of 5 windows."""
        tab.goto(site + '/work.html?n=0')
        _per_ms = tab.evaluate('''() => { const rates = []; let x = 0;
            for (let w = 0; w < 5; w++) { const t = performance.now(); let i = 0;
                while (performance.now() - t < 50) { for (let j = 0; j < 1000; j++, i++) x += Math.sqrt(i) }
                rates.push(i / (performance.now() - t)) }
            return rates.sort((a, b) => a - b)[2] }''')
        return int(_per_ms * ms)

    def test_the_network_latency_is_in_the_first_byte(self, site, tab, case):
        _slow = perf.page_load(tab, site + '/other.html', runs=3, throttle=perf.Throttle(latency=300))
        assert min(_slow.ttfb.values) >= 280, _slow.ttfb.values
        _own = perf.page_load(tab, site + '/other.html', runs=3, prefix='own_')
        assert max(_own.ttfb.values) < 200, _own.ttfb.values       # and put back afterwards

    def test_the_download_is_limited(self, site, tab, case):
        # shop.html and its 13 KB stylesheet at 100 kbit/s: well over a second
        _slow = perf.page_load(tab, site + '/shop.html', runs=2, throttle=perf.Throttle(download=100))
        assert min(_slow.load.values) >= 1000, _slow.load.values

    def test_the_cpu_is_slowed(self, site, tab, case):
        # A 20 ms task blocks nothing; thirty times slower, about 600 ms, of which some 550 past the line.
        # It was 40 ms and six times, sized from one 100 ms window: with two runs of the suite on the machine,
        # that window had a part of a core, the task came out at 12 ms, and six times that was 50-90 ms of
        # blocking where 100 was asserted (A4 of decision 33). Now the task may run 4 times longer or shorter
        # than it was sized and both bounds hold.
        _url = '{}/work.html?n={}'.format(site, self.rounds(tab, site, 20))
        _own = perf.page_load(tab, _url, runs=3)
        _slow = perf.page_load(tab, _url, runs=3, prefix='slow_', throttle=perf.Throttle(cpu=30))
        assert _own.tbt.median < 30 and _slow.tbt.median >= 100, (_own.tbt.values, _slow.tbt.values)

    def test_an_interaction_on_a_slower_cpu(self, site, tab, case):
        tab.goto('{}/work.html?n={}'.format(site, self.rounds(tab, site, 40)))
        _button = tab.locator('#work')
        _own = perf.interaction(tab, _button.click, runs=3)
        _slow = perf.interaction(tab, _button.click, runs=3, prefix='slow_', throttle=perf.Throttle(cpu=6))
        assert _slow.inp.median >= 2 * _own.inp.median, (_own.inp.values, _slow.inp.values)
        assert _slow.inp.name == '交互延迟（INP）（限速 CPU 6x）' and _slow.inp.record['device'].endswith('/ 限速 CPU 6x')

    def test_its_own_baseline_and_its_own_claim(self, site, tab, case, tmp_path):
        _own = perf.page_load(tab, site + '/other.html', runs=4)
        _slow = perf.page_load(tab, site + '/other.html', runs=4, prefix='slow_', throttle='mobile')
        _spec = 'CPU 4x，网络 562.5 ms / 下行 1474.56 kbps / 上行 675 kbps'
        assert _slow.load.device['signature'] == '{} / 限速 {}'.format(_own.load.device['signature'], _spec)
        assert _slow.load.record['throttle'] == _spec and 'throttle' not in _own.load.record
        # taking the throttle away changes the claim: --fail-on-weakened sees it
        assert _slow.load.at_most(5000).claim == 'load 事件（限速 {}）中位数（ms） <= 5000'.format(_spec)
        assert _own.load.at_most(5000).claim == 'load 事件中位数（ms） <= 5000'
        # a baseline of the machine's own speed is not one for the throttled measurement
        perf.save_baseline(str(tmp_path / 'conf' / 'perf_baseline.json'), {'devices': {
            _own.load.device['signature']: {case.nodeid: {'load': {'median': 50.0}, 'slow_load': {'median': 50.0}}}}})
        assert not perf.no_regression(_own.load).is_gap
        assert perf.no_regression(_slow.load).is_gap

    def test_what_a_throttle_is(self):
        assert perf_web.throttle_of('mobile') == perf.Throttle(cpu=4, latency=562.5, download=1474.56, upload=675)
        assert perf_web.throttle_of(None) is None
        assert perf.Throttle(cpu=2).spec == 'CPU 2x'
        assert perf.Throttle(latency=40, upload=500).spec == '网络 40 ms / 下行 不限 / 上行 500 kbps'
        with pytest.raises(ValueError, match="one of mobile or a perf.Throttle"):
            perf_web.throttle_of('3g')
        with pytest.raises(ValueError, match='slows nothing'):
            perf.Throttle()
        with pytest.raises(ValueError, match='1 or more'):
            perf.Throttle(cpu=0.5)
        with pytest.raises(ValueError, match='0 or more'):
            perf.Throttle(latency=-1)

    def test_chromium_only(self, site, tab, case, monkeypatch):
        monkeypatch.setattr(perf_web, 'browser_info', lambda _p: {'signature': 'firefox 157 / 1000x700', 'browser':
                                                                    'firefox', 'kind': 'browser', 'emulator': False})
        with pytest.raises(ValueError, match='only Chromium has -- firefox cannot be throttled'):
            perf.page_load(tab, site + '/shop.html', cache='warm', throttle='mobile')
        tab.goto(site + '/shop.html')
        with pytest.raises(ValueError, match='firefox cannot be throttled'):
            perf.interaction(tab, tab.locator('#quick').click, throttle='mobile')



class TestWhatCR44Found:
    """docs/design/reviews/44-CR44.md"""

    def test_a_throttled_load_past_the_time_limit_says_so(self, site, tab, case):
        # 13 KB of stylesheet at 20 kbit/s: seconds, past a 2 s navigation limit
        tab.set_default_navigation_timeout(2000)
        with pytest.raises(perf.PerfError) as exc:
            perf.page_load(tab, site + '/shop.html', runs=2, throttle=perf.Throttle(download=20))
        _message = 'E   ipandora.core.perf.PerfError: {}'.format(exc.value)
        assert '浏览器加载超时：第 1 次加载没有在导航时限内完成（限速 网络 0 ms / 下行 20 kbps / 上行 不限）' in _message
        _finding = classify('t::a', 'failed', _message)
        assert (_finding.category, _finding.confidence) == (Category.DEFECT, 'low') and '太慢' in _finding.reason
        tab.set_default_navigation_timeout(30000)
        assert max(perf.page_load(tab, site + '/other.html', runs=3, prefix='after_').ttfb.values) < 200  # put back

    def test_unthrottled_it_is_the_environment(self, site, tab, case):
        tab.set_default_navigation_timeout(1)
        with pytest.raises(perf.PerfError) as exc:
            perf.page_load(tab, site + '/shop.html', runs=2)
        _finding = classify('t::a', 'failed', 'E   ipandora.core.perf.PerfError: {}'.format(exc.value))
        assert (_finding.category, _finding.confidence) == (Category.ENVIRONMENT, 'medium')
        assert '限速' not in str(exc.value)

    def test_a_load_that_fails_otherwise_is_raised_as_it_is(self, tab, case):
        _port = closed_port()
        with pytest.raises(Exception) as exc:
            perf.page_load(tab, 'http://127.0.0.1:{}/'.format(_port), runs=2, throttle=perf.Throttle(cpu=2))
        assert not isinstance(exc.value, perf.PerfError) and 'ERR_CONNECTION_REFUSED' in str(exc.value)

    def test_two_throttles_never_read_alike(self):
        # '{:g}' kept six significant digits: these two shared one signature, one baseline
        assert perf.Throttle(download=12345.6).spec != perf.Throttle(download=12345.64).spec
        assert perf.Throttle(latency=1234567).spec == '网络 1234567 ms / 下行 不限 / 上行 不限'
        assert perf.Throttle(cpu=2.5).spec == 'CPU 2.5x'


class TestWhatCR89Found:
    """docs/design/reviews/89-CR89.md"""

    @pytest.mark.parametrize('sent, landed', [('/old', '/old/'), ('/gone.html', '/other.html'), ('/shop.html', '')])
    def test_a_page_that_sends_the_browser_on_is_said(self, site, tab, sent, landed):
        """By the server and by the page's own script: what was measured is where it ended."""
        _s = perf.page_load(tab, site + sent, runs=2, settle=.1)
        assert _s.lcp.record.get('landed', '') == (site + landed if landed else '')
        assert ('页面跳转到了 ' + site + landed in _s.lcp.evidence()) is bool(landed)
