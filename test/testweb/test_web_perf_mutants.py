# -*- coding: utf-8 -*-
"""
@File  : test_web_perf_mutants.py
@Time  : 2026-12-27

core/perf_web.py, read exactly: what is asked of the browser, what a load that
went wrong leaves, and how what the entries say becomes a metric or a gap. The
page is a stand-in; test_web_perf.py and test_browsers.py measure real ones.
Written with the measured mutation suite (docs/design/decisions/35 §A4).
"""
import json
import os
import platform
from types import SimpleNamespace as NS

import pytest

from ipandora.core import perf, perf_web as pw
from ipandora.core.assertion import visual
from ipandora.core.assertion.check import Kind
from ipandora.core.evidence import recorder
from ipandora.core.triage.rules import Category, classify

URL = 'http://h/shop'
FOUND = {'supported': ['navigation', 'paint', 'largest-contentful-paint', 'layout-shift', 'longtask', 'resource'],
         'navigation': {'ttfb': 5, 'load': 90, 'transfer': 1024},
         'transfer': 512, 'fcp': 30, 'lcp': [30, 35, 40], 'shifts': [[1, .5, False]], 'tasks': [[10, 150], [40, 80]]}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv(visual.ARTIFACTS_VAR, str(tmp_path / 'artifacts'))
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'conf'))
    monkeypatch.delenv(visual.UPDATE_VAR, raising=False)


@pytest.fixture(autouse=True)
def case():
    recorder.begin('t.py::test_a')
    yield recorder.current()
    recorder.end('t.py::test_a')


class Page:
    """A Playwright page: `did` is what it was asked, in order."""

    def __init__(self, name='chromium', version='159.0.1', url=URL, size=(1000, 700), agent='HeadlessChrome/159', **answers):
        self.did, self.url, self.answers = [], url, answers
        self.viewport_size = {'width': size[0], 'height': size[1]} if size else None
        self.agent = agent
        _browser = NS(browser_type=NS(name=name), version=version) if name else None
        self.context = NS(browser=_browser, new_cdp_session=self._session)

    def _session(self, page):
        assert page is self
        return NS(send=self._send, detach=lambda: self.did.append(('detach',)))

    def _send(self, method, params=None):
        self.did.append((method, params))
        _raise = self.answers.get(method)
        if _raise:
            raise _raise

    def _answer(self, what, default=None):
        _a = self.answers.get(what, default)
        if isinstance(_a, list):
            _a = _a.pop(0)
        if isinstance(_a, Exception):
            raise _a
        return _a

    def goto(self, url, wait_until):
        self.did.append(('goto', url, wait_until))
        return self._answer('goto', NS(status=200))

    def wait_for_load_state(self, state, timeout):
        self.did.append(('idle', state, timeout))
        self._answer('idle')

    def wait_for_timeout(self, ms):
        self.did.append(('wait', ms))

    def locator(self, selector):
        assert selector == 'html'
        return self

    def evaluate(self, script, arg=None, timeout=None):
        assert timeout == pw.READ_TIMEOUT                   # never without a limit
        if 'userAgent' in script:
            return self._answer('agent', self.agent)
        _what = {pw.READ_LOAD: 'read', pw.START_INTERACTION: 'start', pw.READ_INTERACTION: 'inp'}[script]
        self.did.append((_what, arg))
        _a = self._answer(_what, FOUND if _what == 'read' else None)
        return dict(_a) if isinstance(_a, dict) else _a

    def asked(self, what):
        return [_d for _d in self.did if _d[0] == what]


MACHINE = '{} {}, {} CPU'.format(platform.system(), platform.machine(), os.cpu_count())


class TestTheBrowser:

    def test_what_a_baseline_is_kept_for(self):
        assert pw.browser_info(Page()) == {
            'signature': 'chromium 159 headless / 1000x700 / ' + MACHINE, 'emulator': False, 'kind': 'browser',
            'browser': 'chromium'}
        assert pw.browser_info(Page('firefox', '', size=None, agent='x'))['signature'] == (
            'firefox ? / no viewport / ' + MACHINE)

    @pytest.mark.parametrize('agent, name', [('Mozilla Firefox/1', 'firefox'), ('x Chrome/9', 'chromium'), ('Safari', 'webkit'),
                                             (None, 'webkit'), (RuntimeError('gone'), 'webkit')])
    def test_a_context_without_its_browser(self, agent, name):
        """launch_persistent_context: told by its user agent."""
        assert pw.browser_info(Page(None, agent=agent))['browser'] == name

    def test_a_warm_cache_is_a_measurement_of_its_own(self):
        """
        One name and one baseline for both: a case changed from cold to warm made the same claim, and
        the judgement inventory did not see it get easier (35 §A4).
        """
        _cold, _warm = perf.page_load(Page(), runs=4), perf.page_load(Page(), runs=4, cache='warm', prefix='w_')
        assert _cold.lcp.name == '最大内容绘制（LCP）' and _warm.lcp.name == '最大内容绘制（LCP）（暖缓存）'
        assert _warm.lcp.at_most(99).claim == '最大内容绘制（LCP）（暖缓存）中位数（ms） <= 99'
        assert _warm.lcp.device['signature'] == _cold.lcp.device['signature'] + ' / 暖缓存'
        _both = perf.page_load(Page(), runs=4, cache='warm', throttle=perf.Throttle(cpu=2), prefix='b_', label='首页 ')
        assert _both.lcp.name == '首页 最大内容绘制（LCP）（暖缓存）（限速 CPU 2x）'
        assert _both.lcp.device['signature'] == _cold.lcp.device['signature'] + ' / 暖缓存 / 限速 CPU 2x'


class TestALoad:

    def test_what_is_asked_and_what_comes_back(self, case):
        _p = Page()
        _s = perf.page_load(_p, runs=3, wait_until='domcontentloaded', settle=.25)
        assert [_d for _d in _p.did if _d[0] in ('goto', 'idle', 'wait', 'read')] == [
            ('goto', URL, 'domcontentloaded'), ('idle', 'networkidle', 5000), ('wait', 250.0), ('read', 16)] * 3
        assert {_k: _v.values for _k, _v in _s.series.items()} == {
            'ttfb': [5, 5], 'fcp': [30, 30], 'lcp': [40, 40], 'cls': [.5, .5], 'tbt': [30, 30], 'load': [90, 90],
            'transfer': [1.5, 1.5]}
        _r = _s.lcp.record
        assert (_r['url'], _r['cache'], 'throttle' in _r) == (URL, 'cold', False) and os.path.isfile(_r['raw'])
        with open(_r['raw'], encoding='utf-8') as _f:
            _raw = json.load(_f)
        assert [(_x['run'], _x['warmup'], _x['quiet']) for _x in _raw] == [(1, True, True), (2, False, True), (3, False, True)]
        assert [(_a['kind'], _a['group'], _a['path']) for _a in case.artifacts] == [('perf-raw', 'page_load', _r['raw'])]

    def test_defaults(self):
        _p = Page()
        perf.page_load(_p, 'http://h/other')
        assert len(_p.asked('goto')) == perf.SCENARIO_RUNS and _p.did[-1] == ('detach',)
        assert _p.asked('goto')[0][1:] == ('http://h/other', 'load') and _p.asked('wait')[0] == ('wait', 500.0)
        _p = Page()
        assert perf.page_load(_p, runs=5, warmup=2, prefix='p_', throttle='mobile').lcp.n == 3
        assert recorder.current().perf[-1]['throttle'] == pw.THROTTLES['mobile'].spec
        assert _p.asked('Emulation.setCPUThrottlingRate')[0][1] == {'rate': 4}

    def test_called_without_perf(self, case):
        _p = Page()
        _s = pw.page_load(_p)
        assert (_s.lcp.n, _s.lcp.key, _s.lcp.name) == (perf.SCENARIO_RUNS - 1, 'lcp', '最大内容绘制（LCP）')
        assert _p.asked('goto')[0] == ('goto', URL, 'load') and _p.asked('Network.setCacheDisabled')
        _s = pw.interaction(Page(inp=READ), lambda: None)
        assert (_s.inp.n, _s.inp.key, _s.inp.name) == (perf.SCENARIO_RUNS - 1, 'inp', '交互延迟（INP）')
        assert [_a['group'] for _a in case.artifacts] == ['page_load', 'interaction']

    def test_what_this_browser_does_not_have(self):
        _s = perf.page_load(Page('firefox', read=dict(FOUND, supported=['navigation', 'paint'])), runs=2, cache='warm')
        assert _s.cls.unavailable == 'firefox 不提供 layout-shift 条目，这个浏览器上测不了累积布局偏移（CLS）'
        assert _s.cls.values == [] and _s.ttfb.values == [5]

    def test_a_page_that_gives_nothing(self, case):
        _s = perf.page_load(Page(read={}), runs=2)
        assert _s.load.unavailable == "页面的 load 事件还没有结束，见 wait_until=" and len(_s.series) == len(pw.LOAD_METRICS)

    @pytest.mark.parametrize('sent, chain, at, landed', [
        ('http://h/shop', [], 'http://h/shop#top', ''), ('http://h/shop?a=1', [], 'http://h/shop?b=2', ''),
        ('http://h/shop', ['http://h/m', 'http://h/login?next=/shop'], 'http://h/login?next=/shop', 'http://h/login'),
        ('http://h/shop', [], 'http://h/login?t=1#x', 'http://h/login')])
    def test_where_a_load_ended(self, sent, chain, at, landed):
        """A login page is quick: the budget held, and nothing said it was not the page asked for (CR89)."""
        _request = NS(url=sent, redirected_from=None)
        for _url in chain:
            _request = NS(url=_url, redirected_from=_request)
        _s = perf.page_load(Page(url=at, goto=NS(status=200, request=_request)), sent, runs=4)
        assert _s.lcp.record.get('landed', '') == landed and _s.lcp.record['url'] == sent
        assert ('，页面跳转到了 {}，预算'.format(landed) in _s.lcp.at_most(99).expr) is bool(landed)
        assert '跳转' not in _s.lcp.at_most(99).claim

    def test_a_page_that_never_rests_is_read_all_the_same(self):
        _p = Page(idle=RuntimeError('Timeout'))
        _s = perf.page_load(_p, runs=2)
        with open(_s.lcp.record['raw'], encoding='utf-8') as _f:
            assert [_x['quiet'] for _x in json.load(_f)] == [False, False]

    @pytest.mark.parametrize('url', ['', 'about:blank'])
    def test_no_address(self, url):
        with pytest.raises(ValueError, match='^perf: no address to load -- pass url= or open the page first$'):
            perf.page_load(Page(url=url))

    @pytest.mark.parametrize('status, category', [(500, Category.DEFECT), (503, Category.DEFECT), (404, Category.HARNESS),
                                                  (400, Category.HARNESS)])
    def test_an_error_page_is_not_measured(self, case, status, category):
        """It paints at once, so every budget held on a site that was down (35 §A4)."""
        _p = Page(goto=[NS(status=200), NS(status=status)])
        with pytest.raises(perf.PerfError) as _e:
            perf.page_load(_p, runs=4)
        assert str(_e.value) == '性能采集失败: 页面出错：第 2 次加载返回 {}，量到的是错误页：{}'.format(status, URL)
        assert case.perf == [] and [_a['group'] for _a in case.artifacts] == ['page_load'] and _p.did[-1] == ('detach',)
        assert classify('t::a', 'failed', 'E   ipandora.core.perf.PerfError: {}'.format(_e.value)).category == category

    @pytest.mark.parametrize('answer', [NS(status=304), NS(status=399), None])
    def test_an_answer_that_is_not_an_error(self, answer):
        assert perf.page_load(Page(goto=answer or NS(status=200)), runs=2).lcp.n == 1
        assert perf.page_load(Page(goto=[NS(status=200), None]), runs=2, prefix='n_').lcp.n == 1        # only the #part changed

    def test_past_the_time_limit(self, case):
        class TimeoutError_(Exception):
            pass
        TimeoutError_.__name__ = 'TimeoutError'
        with pytest.raises(perf.PerfError) as _e:
            perf.page_load(Page(goto=[NS(status=200), TimeoutError_('t' * 200 + '\nlog')]), runs=3, prefix='home_')
        assert str(_e.value) == '性能采集失败: 浏览器加载超时：第 2 次加载没有在导航时限内完成（{}）'.format('t' * 160)
        assert [_a['group'] for _a in case.artifacts] == ['home_']
        with pytest.raises(perf.PerfError) as _e:
            perf.page_load(Page(goto=Exception('Timeout 30ms exceeded')), runs=3, throttle=perf.Throttle(cpu=2))
        assert '没有在导航时限内完成（限速 CPU 2x）（Timeout 30ms exceeded）' in str(_e.value)
        _boom = Exception('net::ERR')
        with pytest.raises(Exception) as _e:
            perf.page_load(Page(goto=_boom))
        assert _e.value is _boom

    def test_a_page_that_does_not_answer(self, case):
        with pytest.raises(perf.PerfError) as _e:
            perf.page_load(Page(read=[FOUND, Exception('r' * 200 + '\nlog')]), runs=3)
        assert str(_e.value) == '性能采集失败: 浏览器：读不到第 2 次加载的性能条目（{}）'.format('r' * 160)
        assert [_a['group'] for _a in case.artifacts] == ['page_load']
        with open(case.artifacts[0]['path'], encoding='utf-8') as _f:
            _text = _f.read()
        assert len(json.loads(_text)) == 1 and _text.startswith('[\n {\n  "supported": [')      # what was read before it

    def test_the_same_metrics_twice(self):
        perf.page_load(Page(), runs=2)
        with pytest.raises(ValueError) as _e:
            perf.page_load(Page(), runs=2)
        assert str(_e.value) == ('perf: this case has already measured cls, fcp, lcp, load, tbt, transfer, ttfb -- give each '
                                 "measurement its own prefix= (prefix='home_')")
        assert perf.page_load(Page(), runs=2, prefix='b_').lcp.key == 'b_lcp'

    def test_mistakes(self):
        with pytest.raises(ValueError, match="^perf: cache= is 'cold' or 'warm'$"):
            perf.page_load(Page(), cache='hot')
        with pytest.raises(ValueError, match='more than warmup'):
            perf.page_load(Page(), runs=1)


class TestWhatItOverrides:

    OFF = [('Network.setCacheDisabled', {'cacheDisabled': False}), ('Network.setBypassServiceWorker', {'bypass': False})]
    FULL = [('Network.emulateNetworkConditions', {'offline': False, 'latency': 0, 'downloadThroughput': -1, 'uploadThroughput': -1}),
            ('Emulation.setCPUThrottlingRate', {'rate': 1})]

    def _around(self, **kwargs):
        _p = Page()
        with pw._overrides(_p, {'browser': 'chromium'}, **kwargs):
            _p.did.append('measured')
        return _p.did

    def test_the_cache(self):
        assert self._around(cold=True, throttle=None) == [
            ('Network.enable', None), ('Network.setCacheDisabled', {'cacheDisabled': True}),
            ('Network.setBypassServiceWorker', {'bypass': True}), 'measured'] + self.OFF + [('detach',)]

    def test_nothing(self):
        assert self._around(cold=False, throttle=None) == ['measured']

    @pytest.mark.parametrize('throttle, sent', [
        (dict(cpu=2), [('Emulation.setCPUThrottlingRate', {'rate': 2})]),
        (dict(latency=5), [('Network.emulateNetworkConditions', {'offline': False, 'latency': 5, 'downloadThroughput': -1,
                                                                 'uploadThroughput': -1})]),
        (dict(download=8), [('Network.emulateNetworkConditions', {'offline': False, 'latency': 0, 'downloadThroughput': 1024,
                                                                  'uploadThroughput': -1})]),
        (dict(upload=16), [('Network.emulateNetworkConditions', {'offline': False, 'latency': 0, 'downloadThroughput': -1,
                                                                 'uploadThroughput': 2048})])])
    def test_a_throttle(self, throttle, sent):
        assert self._around(cold=False, throttle=perf.Throttle(**throttle)) == [
            ('Network.enable', None)] + sent + ['measured'] + self.FULL + [('detach',)]

    def test_put_back_after_an_error_and_a_page_that_is_gone_hides_nothing(self):
        _p = Page(**{'Network.setBypassServiceWorker': None})
        with pytest.raises(KeyError):
            with pw._overrides(_p, {'browser': 'chromium'}, True, None):
                _p.answers['Network.setCacheDisabled'] = RuntimeError('closed')
                raise KeyError
        assert _p.did[-1] == ('Network.setCacheDisabled', {'cacheDisabled': False})

    def test_only_chromium(self):
        for _info, _name in (({'browser': 'firefox'}, 'firefox'), ({}, 'this browser')):
            with pytest.raises(ValueError, match="only Chromium has -- on {} use cache='warm'$".format(_name)):
                with pw._overrides(Page(), _info, True, None):
                    pass
            with pytest.raises(ValueError, match='only Chromium has -- {} cannot be throttled$'.format(_name)):
                with pw._overrides(Page(), _info, False, perf.Throttle(cpu=2)):
                    pass


class TestAThrottle:

    def test_mistakes(self):
        for _kw, _why in (({'cpu': .5}, r'^perf: Throttle\(cpu=\) is how many times slower, 1 or more$'),
                          ({'latency': -1}, r'^perf: Throttle latency, download and upload are 0 or more \(0: no limit\)$'),
                          ({'download': -1}, 'are 0 or more'), ({'upload': -1}, 'are 0 or more'), ({}, '^perf: a Throttle that slows nothing -- leave throttle= out$')):
            with pytest.raises(ValueError, match=_why):
                perf.Throttle(**_kw)
        with pytest.raises(ValueError, match=r'^perf: throttle= is one of mobile or a perf.Throttle\(...\)$'):
            pw.throttle_of('desktop')

    @pytest.mark.parametrize('kwargs, spec', [
        ({'cpu': 4}, 'CPU 4x'), ({'cpu': 1.5, 'latency': 20}, 'CPU 1.5x，网络 20 ms / 下行 不限 / 上行 不限'),
        ({'download': 12345.64}, '网络 0 ms / 下行 12345.64 kbps / 上行 不限'),
        ({'upload': 100}, '网络 0 ms / 下行 不限 / 上行 100 kbps')])
    def test_how_it_reads(self, kwargs, spec):
        assert perf.Throttle(**kwargs).spec == spec
        assert pw._throttled({'signature': 's', 'a': 1}, perf.Throttle(**kwargs)) == {
            'signature': 's / 限速 ' + spec, 'a': 1, 'throttle': spec}

    def test_one_by_name(self):
        assert pw.throttle_of('mobile') is pw.THROTTLES['mobile'] and pw.throttle_of(None) is None
        _t = perf.Throttle(cpu=2)
        assert pw.throttle_of(_t) is _t


class TestTheMetrics:

    @pytest.mark.parametrize('shifts, score', [
        ([], 0), (None, 0), ([[0, .1, False], [500, .2, False]], .3), ([[0, .1, False], [500, .2, True]], .1),
        ([[0, .1, False], [1000, .2, False]], .3), ([[0, .1, False], [1001, .2, False]], .2),      # a gap of a second
        ([[1001, .1, False], [0, .4, False]], .4), ([[1200, .1, False], [600, .2, False], [0, .3, False]], .6),
        ([[9000, .1, False], [9500, .1, False]], .2), ([[0, None, False], [1, .2, False]], .2),
        ([[_t, .1, False] for _t in range(0, 5001, 1000)], .6), ([[_t, .1, False] for _t in range(0, 6001, 1000)], .6),
        ([[0, .1, False], [2000, .2, False], [2500, .2, False]], .4)])
    def test_layout_shift(self, shifts, score):
        assert pw.cls(shifts) == pytest.approx(score)

    def test_blocking_time(self):
        assert pw.blocking([[0, 50], [10, 51], [20, 150]]) == 101 and pw.blocking([[9, 100], [10, 100]], after=10) == 50
        assert pw.blocking(None) == 0

    def test_a_load(self):
        _v = pw.load_values
        assert _v({}) == {} and _v({'navigation': None, 'supported': None}) == {}
        assert _v({'navigation': {'ttfb': 0, 'load': 0, 'transfer': 0}}) == {'transfer': 0.0}
        assert _v({'navigation': {'ttfb': 1, 'load': 1}, 'fcp': 0, 'lcp': []}) == {'ttfb': 1.0, 'load': 1.0, 'fcp': 0.0}
        assert _v({'navigation': {'ttfb': None, 'load': 'x', 'transfer': None}, 'fcp': None}) == {}
        assert _v({'supported': ['layout-shift', 'longtask']}) == {'cls': 0.0, 'tbt': 0}
        assert _v({'supported': ['longtask'], 'tasks': [[5, 100], [9, 100]], 'fcp': 9})['tbt'] == 50    # from the first paint on
        assert _v({'navigation': {'transfer': 1024}, 'transfer': None}) == {'transfer': 1.0}

    @pytest.mark.parametrize('reading, values', [
        ({}, {}), ({'supported': ['event']}, {}), ({'supported': ['event'], 'inputs': 1}, {'inp': 16.0}),
        ({'supported': ['event'], 'events': [[1, 24, 'c'], [2, 104, 'c']], 'inputs': 2}, {'inp': 104.0}),
        ({'supported': ['event'], 'events': [[1, 8, 'c']]}, {'inp': 16.0}), ({'inputs': 1}, {}),
        ({'supported': ['longtask'], 'tasks': [[1, 100], [5, 100]], 't0': 5}, {'blocking': 50.0}),
        ({'supported': ['longtask']}, {'blocking': 0})])
    def test_an_interaction(self, reading, values):
        assert pw.interaction_values(reading) == values

    def test_one_that_was_not_measured_is_a_gap_whatever_the_reason(self):
        """Never a pass, never missing: not the browser's to give, or not given this time."""
        _s = pw._series(pw.LOAD_METRICS, {'fcp': [3.0]}, ['paint', 'navigation'], {'browser': 'firefox'}, 'p_', 'L ', {'lcp': 'why'})
        assert set(_s) == {_m[0] for _m in pw.LOAD_METRICS} and _s['fcp'].values == [3.0] and not _s['fcp'].unavailable
        assert _s['cls'].unavailable == 'firefox 不提供 layout-shift 条目，这个浏览器上测不了累积布局偏移（CLS）'
        assert _s['ttfb'].unavailable == '浏览器没有给出首字节（TTFB）'
        assert (_s['fcp'].key, _s['fcp'].name) == ('p_fcp', 'L 首次内容绘制（FCP）')
        for _k, _x in _s.items():
            if _k != 'fcp':
                assert _x.values == [] and _x.at_most(1e9).kind == Kind.GAP == perf.no_regression(_x).kind
        assert pw._missing('N', 'x', '', ['y']) == '浏览器 不提供 x 条目，这个浏览器上测不了N'
        assert pw._missing('N', 'x', 'b', []) == '' == pw._missing('N', 'x', 'b', ['x'])


READ = {'supported': ['event', 'longtask'], 'events': [[1, 40, 'click']], 'tasks': [], 'inputs': 1, 't0': 0}


class TestAnInteraction:

    def test_what_is_asked_and_what_comes_back(self, case):
        _p = Page(inp=READ)
        _s = perf.interaction(_p, lambda: _p.did.append('act'), runs=3, reset=lambda: _p.did.append('reset'), settle=.25)
        assert _p.did == ['reset', ('start', 16), 'act', ('wait', 250.0), ('inp', None)] * 3
        assert {_k: _v.values for _k, _v in _s.series.items()} == {'inp': [40, 40], 'blocking': [0, 0]}
        assert [_a['group'] for _a in case.artifacts] == ['interaction']
        with open(_s.inp.record['raw'], encoding='utf-8') as _f:
            assert [(_x['run'], _x['warmup']) for _x in json.load(_f)] == [(1, True), (2, False), (3, False)]

    def test_defaults(self):
        _p = Page(inp=READ)
        _s = perf.interaction(_p, lambda: None, prefix='pay_', label='付款 ', throttle=perf.Throttle(cpu=2))
        assert len(_p.asked('inp')) == perf.SCENARIO_RUNS and _s.inp.n == perf.SCENARIO_RUNS - 1
        assert (_s.inp.key, _s.inp.name) == ('pay_inp', '付款 交互延迟（INP）（限速 CPU 2x）')
        assert _p.asked('Emulation.setCPUThrottlingRate')[0][1] == {'rate': 2} and not _p.asked('Network.setCacheDisabled')

    def test_an_action_without_input(self):
        _s = perf.interaction(Page(inp=dict(READ, events=[], inputs=0)), lambda: None, runs=2)
        assert _s.inp.unavailable == '动作里没有输入事件（点击、按键），没有交互延迟可测' and _s.blocking.values == [0]

    def test_what_the_browser_supports_is_what_it_said_at_the_start(self):
        _s = perf.interaction(Page(start=('event',), inp=dict(READ, supported=['event'])), lambda: None, runs=2)
        assert _s.inp.values and _s.blocking.unavailable == 'chromium 不提供 longtask 条目，这个浏览器上测不了阻塞时间（长任务）'

    def test_failures(self, case):
        with pytest.raises(perf.PerfError) as _e:
            perf.interaction(Page(start=Exception('s' * 200 + '\nx'), inp=READ), lambda: None, runs=2)
        assert str(_e.value) == '性能采集失败: 浏览器：第 1 次交互之前页面没有应答（{}）'.format('s' * 160)
        with pytest.raises(perf.PerfError) as _e:
            perf.interaction(Page(inp=[READ, Exception('i' * 200 + '\nx')]), lambda: None, runs=3, prefix='a_')
        assert str(_e.value) == '性能采集失败: 浏览器：读不到第 2 次交互的性能条目（{}）'.format('i' * 160)
        with pytest.raises(perf.PerfError) as _e:
            perf.interaction(Page(inp=None), lambda: None, runs=2, prefix='b_')
        assert str(_e.value) == ('性能采集失败: 浏览器：第 1 次交互之后页面换了（{}），交互的计时随原来的页面一起没了；'
                                 '测页面跳转请用 page_load()'.format(URL))
        assert [_a['group'] for _a in case.artifacts] == ['interaction', 'a', 'b']

    def test_an_action_that_fails_is_its_own_error_and_the_page_is_cleaned(self):
        for _inp in (READ, Exception('gone')):
            _p = Page(inp=_inp)
            with pytest.raises(ZeroDivisionError):
                perf.interaction(_p, lambda: 1 / 0, runs=2)
            assert _p.did == [('start', 16), ('inp', None)]


def test_what_is_a_page(monkeypatch):
    from ipandora.core import web
    monkeypatch.setattr(web, '_playwright', lambda t: t)
    assert pw.is_page('Page') and not pw.is_page('Locator')
