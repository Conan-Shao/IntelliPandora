# -*- coding: utf-8 -*-
"""
@File  : test_a11y.py
@Time  : 2026-12-06

Accessibility as a judgement (core/a11y.py, docs/design/decisions/28): axe-core in a real
Chromium against a local site whose faults are known -- an image without alt text, a button
without a name, a field without a label, grey text on white, a page without a language.
"""
import hashlib
import os
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ipandora.core import a11y
from ipandora.core.assertion.check import Check, Kind, Source
from ipandora.core.evidence import recorder
from ipandora.core.triage.rules import Category, classify

pytest.importorskip('playwright', reason='web tests need the `web` extra')

BROKEN = '''<!doctype html><html><head><meta charset="utf-8"><title>Checkout</title></head><body style="background:#fff">
<main><h1>Checkout</h1>
<img src="hero.png" id="hero">
<p id="price" style="color:#aaaaaa">Total 42.00</p>
<form id="pay"><input type="text" id="card"><button id="go"></button></form>
</main></body></html>'''

CLEAN = '''<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Done</title></head><body>
<main><h1>Thank you</h1><img src="ok.png" alt="A parcel on its way">
<form><label for="mail">Email</label><input type="email" id="mail"><button>Send receipt</button></form>
</main></body></html>'''

DIALOG = '''<!doctype html><html lang="en"><head><title>Dialog</title></head><body><main><h1>Hi</h1></main>
<script src="dialog.js"></script></body></html>'''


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
    _root = tmp_path_factory.mktemp('a11y-site')
    for _name, _html in (('checkout.html', BROKEN), ('done.html', CLEAN), ('dialog.html', DIALOG),
                         ('dialog.js', "setTimeout(() => alert('stuck'), 100)")):
        (_root / _name).write_text(_html, encoding='utf-8')

    class _Strict(SimpleHTTPRequestHandler):
        def end_headers(self):
            # no inline script, no eval: axe-core must still get in
            self.send_header('Content-Security-Policy', "script-src 'self'")
            super().end_headers()

        def log_message(self, *args):
            pass
    _server = ThreadingHTTPServer(('127.0.0.1', 0), partial(_Strict, directory=str(_root)))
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
    _context = chromium.new_context()
    _page = _context.new_page()
    yield _page
    _context.close()


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    from ipandora.core.assertion import visual
    monkeypatch.setenv(visual.ARTIFACTS_VAR, str(tmp_path / 'artifacts'))
    monkeypatch.delenv(visual.UPDATE_VAR, raising=False)
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'conf'))
    (tmp_path / 'artifacts').mkdir()
    recorder.begin('test_a11y::case')
    yield
    recorder.end('test_a11y::case')


class TestScan:

    def test_what_a_broken_page_breaks(self, site, tab):
        tab.goto(site + '/checkout.html')
        _found = a11y.scan(tab)
        assert _found.name == '/checkout.html' and _found.engine == a11y.AXE_VERSION
        _rules = {_v.rule: (_v.impact, _v.targets) for _v in _found.violations}
        assert _rules['image-alt'] == ('critical', ['#hero'])
        assert _rules['button-name'] == ('critical', ['#go'])
        assert _rules['label'][1] == ['#card']
        assert _rules['color-contrast'] == ('serious', ['#price'])
        assert _rules['html-has-lang'][0] == 'serious'

    def test_judged(self, site, tab):
        tab.goto(site + '/checkout.html')
        _c = a11y.scan(tab).no_violations('serious')
        assert not _c.ok and _c.src == Source.A11Y == 'a11y'
        assert _c.claim == '/checkout.html 没有严重及以上的无障碍违反（axe-core {} wcag2a,wcag2aa,wcag21a,wcag21aa）'.format(
            a11y.AXE_VERSION)
        # the worst first, each with where it is
        assert _c.expr.startswith('5 条规则违反：button-name（致命，1 处：#go）；image-alt（致命，1 处：#hero）')
        assert 'color-contrast（严重，1 处：#price）' in _c.expr

    def test_a_clean_page_holds(self, site, tab):
        tab.goto(site + '/done.html')
        _c = a11y.scan(tab).no_violations('minor')
        assert _c.ok and _c.expr == '没有违反'

    def test_what_is_scanned_is_in_the_claim(self, site, tab):
        tab.goto(site + '/checkout.html')
        _part = a11y.scan(tab, exclude=['#pay'], disable=['color-contrast'], tags=['wcag2a'])
        assert {_v.rule for _v in _part.violations} == {'image-alt', 'html-has-lang'}
        assert _part.no_violations().claim.endswith('（axe-core {} wcag2a，关闭 color-contrast）'.format(a11y.AXE_VERSION))
        assert {_v.rule for _v in a11y.scan(tab, include=['#pay']).violations} == {'label', 'button-name'}
        # a rule turned off is not run, among the rule sets that would run it
        _off = a11y.scan(tab, disable=['color-contrast'])
        assert 'color-contrast' not in {_v.rule for _v in _off.violations} and len(_off.violations) == 4

    def test_a_scan_is_kept_as_evidence(self, site, tab):
        tab.goto(site + '/checkout.html')
        a11y.scan(tab, name='checkout')
        [_artifact] = [_a for _a in recorder.current().artifacts if _a['kind'] == a11y.ARTIFACT]
        assert _artifact['group'] == 'checkout' and os.path.isfile(_artifact['path'])

    def test_the_page_answers_nothing(self, site, tab, monkeypatch):
        monkeypatch.setattr(a11y, 'READ_TIMEOUT', 2000)
        tab.on('dialog', lambda _d: None)        # a listener that leaves the dialog open
        tab.goto(site + '/dialog.html')
        tab.wait_for_timeout(300)
        with pytest.raises(a11y.A11yError) as exc:
            a11y.scan(tab)
        _f = classify('t::a', 'failed', 'E   ipandora.core.a11y.A11yError: {}'.format(exc.value))
        assert (_f.category, _f.confidence) == (Category.ENVIRONMENT, 'medium') and '对话框' in str(exc.value)

    def test_not_the_admitted_engine(self, tmp_path, monkeypatch):
        _fake = tmp_path / 'axe.min.js'
        _fake.write_text('window.axe = {version: "4.14.1", run: async () => ({violations: []})}', encoding='utf-8')
        monkeypatch.setattr(a11y, 'AXE_PATH', str(_fake))
        monkeypatch.setattr(a11y, '_SOURCE', {})
        with pytest.raises(a11y.A11yError, match='不是准入的 axe-core 4.14.1') as exc:
            a11y.engine_source()
        _f = classify('t::a', 'failed', 'E   ipandora.core.a11y.A11yError: {}'.format(exc.value))
        assert (_f.category, _f.confidence) == (Category.ENVIRONMENT, 'high')

    def test_not_a_page(self):
        with pytest.raises(TypeError, match='synchronous API'):
            a11y.scan(object())


class TestImpact:

    def scan(self, *impacts):
        return a11y.Scan(name='p', url='', tags=['wcag2a'],
                         violations=[a11y.Violation(rule='r{}'.format(_i), impact=_m, targets=['#x'])
                                     for _i, _m in enumerate(impacts)])

    @pytest.mark.parametrize('impact,held', [('critical', True), ('serious', False), ('moderate', False)])
    def test_the_floor(self, impact, held):
        assert self.scan('moderate', 'serious').no_violations(impact).ok is held

    def test_milder_ones_are_said_when_none_reach_the_floor(self):
        _c = self.scan('minor').no_violations('serious')
        assert _c.ok and _c.expr == '没有达到这个程度的违反（较轻的 1 条规则见产物）'

    def test_an_unknown_impact_is_refused(self):
        with pytest.raises(ValueError, match='impact= is one of'):
            self.scan().no_violations('high')

    def test_only_the_first_eight_rules_are_written_out(self):
        _c = self.scan(*['critical'] * 10).no_violations()
        assert _c.expr.startswith('10 条规则违反：') and _c.expr.endswith('；另有 2 条')


class TestBaseline:

    def scan(self, *pairs, tags=('wcag2a',)):
        _by = {}
        for _rule, _target in pairs:
            _by.setdefault(_rule, []).append(_target)
        return a11y.Scan(name='/checkout', url='http://x/checkout', tags=list(tags),
                         violations=[a11y.Violation(rule=_r, impact='serious', targets=_t) for _r, _t in _by.items()])

    def accept(self, tmp_path, found, outcome='passed', checks=()):
        from types import SimpleNamespace
        a11y._keep(found)
        _artifacts = [_a for _a in recorder.current().artifacts if _a['kind'] == a11y.ARTIFACT][-1:]
        _case = SimpleNamespace(nodeid='t::checkout', outcome=outcome, artifacts=_artifacts, checks=list(checks))
        _path = str(tmp_path / 'conf' / a11y.BASELINE_NAME)
        a11y.save_baseline(_path, a11y.updated_baseline(a11y.load_baseline(_path), SimpleNamespace(cases=[_case])))
        return _path

    def test_no_baseline_is_a_gap(self):
        _c = a11y.no_new_violations(self.scan(('image-alt', '#hero')))
        assert _c.kind == Kind.GAP and '--update-baseline' in _c.expr

    def test_what_was_there_already_holds_what_is_new_fails(self, tmp_path):
        self.accept(tmp_path, self.scan(('image-alt', '#hero'), ('label', '#card')))
        assert a11y.no_new_violations(self.scan(('image-alt', '#hero'), ('label', '#card'))).ok
        _worse = a11y.no_new_violations(self.scan(('image-alt', '#hero'), ('label', '#card'), ('label', '#zip')))
        assert not _worse.ok and _worse.expr == '3 处违反，基准 2 处；新增 1 处：label #zip'
        _better = a11y.no_new_violations(self.scan(('image-alt', '#hero')))
        assert _better.ok and _better.expr == '1 处违反，基准 2 处；已修好 1 处'

    def test_the_claim_names_the_baseline(self, tmp_path):
        _path = self.accept(tmp_path, self.scan(('image-alt', '#hero')))
        _entry = a11y.load_baseline(_path)['pages']['/checkout']
        _c = a11y.no_new_violations(self.scan(('image-alt', '#hero')))
        assert _c.claim == '/checkout 没有新的无障碍违反（axe-core {} wcag2a，基准 {}）'.format(
            a11y.AXE_VERSION, a11y.digest(_entry))

    def test_another_rule_set_cannot_be_compared(self, tmp_path):
        self.accept(tmp_path, self.scan(('image-alt', '#hero')))
        _c = a11y.no_new_violations(self.scan(('image-alt', '#hero'), tags=('wcag2a', 'wcag2aa')))
        assert not _c.ok and '比不了' in _c.expr

    def test_while_updating_it_holds(self, monkeypatch):
        from ipandora.core.assertion import visual
        monkeypatch.setenv(visual.UPDATE_VAR, '1')
        _c = a11y.no_new_violations(self.scan(('image-alt', '#hero')))
        assert _c.ok and _c.kind != Kind.GAP

    def test_what_is_accepted(self, tmp_path):
        _a11y = [{'ok': False, 'src': 'a11y', 'kind': 'check'}]
        _api = [{'ok': False, 'src': 'api', 'kind': 'check'}]
        _path = self.accept(tmp_path, self.scan(('image-alt', '#hero')), outcome='failed', checks=_a11y)
        assert '/checkout' in a11y.load_baseline(_path)['pages']
        os.remove(_path)
        _path = self.accept(tmp_path, self.scan(('image-alt', '#hero')), outcome='failed', checks=_api)
        assert a11y.load_baseline(_path)['pages'] == {}


class TestTriageAndRegistry:

    def test_a_page_that_breaks_the_rules_is_a_defect(self):
        _c = Check(name='无障碍：/checkout', ok=False, src=Source.A11Y, expr='1 条规则违反：image-alt（致命，1 处：#hero）')
        _message = 'E   AssertionError: Assertion failed (1/1 checks failed)\n\n  [FAIL] {} (a11y) | {}'.format(_c.name, _c.expr)
        _f = classify('t::a', 'failed', _message)
        assert (_f.category, _f.confidence) == (Category.DEFECT, 'high') and '无障碍' in _f.reason

    def test_the_shipped_file_is_the_admitted_one(self):
        with open(a11y.AXE_PATH, 'rb') as _f:
            _bytes = _f.read()
        assert hashlib.sha256(_bytes).hexdigest() == a11y.AXE_SHA256
        assert _bytes.startswith('/*! axe v{}'.format(a11y.AXE_VERSION).encode())
        _dir = os.path.dirname(a11y.AXE_PATH)
        assert 'Mozilla Public License' in open(os.path.join(_dir, 'LICENSE'), encoding='utf-8').read()

    def test_the_registry_says_the_same(self):
        _repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        _text = open(os.path.join(_repo, 'docs', 'security', 'components.md'), encoding='utf-8').read()
        _row = next(_l for _l in _text.splitlines() if _l.startswith('| axe-core |'))
        assert a11y.AXE_VERSION in _row and a11y.AXE_SHA256 in _row


class TestWhatCR46Found:
    """docs/design/reviews/46-CR46.md"""

    def test_an_include_that_matches_nothing_is_the_cases_selector(self, site, tab):
        tab.goto(site + '/checkout.html')
        with pytest.raises(a11y.A11yError) as exc:
            a11y.scan(tab, include=['#no-such-form'])
        assert "include= 的选择器 ['#no-such-form'] 在页面上一个元素也没有匹配到" in str(exc.value)
        assert '对话框' not in str(exc.value)          # it read "the page did not answer, a dialog is open"
        _f = classify('t::a', 'failed', 'E   ipandora.core.a11y.A11yError: {}'.format(exc.value))
        assert _f.category == Category.HARNESS

    def test_the_report_quotes_what_was_found(self, site, tab):
        # a path to a JSON file on the machine that ran it was all the report showed
        tab.goto(site + '/checkout.html')
        a11y.scan(tab)
        [_artifact] = [_a for _a in recorder.current().artifacts if _a['kind'] == a11y.ARTIFACT]
        _text = _artifact['text']
        assert _text.startswith('axe-core {} wcag2a,wcag2aa,wcag21a,wcag21aa，5 条规则违反'.format(a11y.AXE_VERSION))
        assert '[致命] image-alt：' in _text and '修法：https://dequeuniversity.com/rules/axe/' in _text
        assert '  #hero  <img src="hero.png" id="hero">' in _text
        from ipandora.core.report import builder
        assert a11y.ARTIFACT in builder.QUOTED

    def test_what_is_quoted_is_bounded(self):
        _many = a11y.Scan(name='p', url='', tags=['wcag2a'], violations=[
            a11y.Violation(rule='r{:02d}'.format(_i), impact='serious', targets=['#e{}'.format(_j) for _j in range(7)])
            for _i in range(a11y.TEXT_RULES + 2)])
        _text = a11y.readable(_many)
        assert _text.count('  … 共 7 处') == a11y.TEXT_RULES and _text.endswith('… 另有 2 条规则')
        assert a11y.readable(a11y.Scan(name='p', url='', tags=['wcag2a'], violations=[])) == \
            '没有违反（axe-core {} wcag2a）'.format(a11y.AXE_VERSION)

