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
        assert _part.no_violations().claim.endswith('（axe-core {} wcag2a，关闭 color-contrast，跳过 #pay）'.format(a11y.AXE_VERSION))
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

    @pytest.mark.parametrize('kwargs, said', [
        ({'tags': ['wcag2AA']}, 'tags= names no rule of axe-core .*: wcag2AA --'),
        ({'tags': ['wcag2a', 'wcag2AA']}, ': wcag2AA --'),
        ({'disable': ['image-altt']}, 'disable= names a rule axe-core .* does not have')])
    def test_a_mistyped_name_is_not_a_page_without_violations(self, site, tab, kwargs, said):
        """axe-core runs nothing for a tag it does not know, and the page read as clean (35 §A4)."""
        tab.goto(site + '/checkout.html')
        with pytest.raises(ValueError, match=said):
            a11y.scan(tab, **kwargs)

    def test_every_rule_turned_off(self, site, tab):
        tab.goto(site + '/checkout.html')
        with pytest.raises(a11y.A11yError, match='没有规则可跑'):
            a11y.scan(tab, tags=['wcag134'], disable=['css-orientation-lock'])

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

    def test_what_to_look_at_is_said_against_the_baseline_too(self, tmp_path):
        self.accept(tmp_path, self.scan(('image-alt', '#hero')))
        _found = self.scan(('image-alt', '#hero'))
        _found.incomplete = [a11y.Violation(rule='color-contrast', impact='serious', targets=['#over'])]
        assert a11y.no_new_violations(_found).expr == '1 处违反，基准 1 处，没有变化；另有 1 条规则需要人看（不进判定，见报告）'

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

    def test_one_include_of_two_that_matches_nothing(self, site, tab):
        """axe-core checked the other one and said nothing (35 §A4)."""
        tab.goto(site + '/checkout.html')
        with pytest.raises(a11y.A11yError, match=r"include= 的选择器 \['#gone'\]"):
            a11y.scan(tab, include=['form', '#gone'])
        assert a11y.scan(tab, include=['form', 'main'], exclude=['#gone']).violations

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
            'axe-core {} wcag2a，没有违反'.format(a11y.AXE_VERSION)


FRAMED = '''<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Framed</title></head><body>
<main><h1>Order</h1>
<iframe id="same" src="/inner.html" title="Gallery"></iframe>
<iframe id="cross" src="{other}/pay.html" title="Payment"></iframe>
</main></body></html>'''

INNER = '''<!doctype html><html lang="en"><head><title>Inner</title></head><body><main>
<img src="pic.png" id="pic"></main></body></html>'''

PAY = '''<!doctype html><html lang="en"><head><title>Pay</title></head><body><main>
<input type="text" id="card"></main></body></html>'''

UNSURE = '''<!doctype html><html lang="en"><head><title>Unsure</title></head><body><main><h1>Sale</h1>
<p id="over" style="background-image:url(stripes.png);color:#777">Text over a picture</p>
<p id="also" style="background-image:url(dots.png);color:#888">More text over a picture</p></main></body></html>'''


MORE = '''<!doctype html><html lang="en"><head><title>More</title></head><body><main><h1>More</h1>
<iframe id="nest" src="/framed.html" title="Order"></iframe>
<iframe id="doc" title="Note" srcdoc="<html lang=en><title>n</title><main><img src=a.png id=inlinepic></main></html>"></iframe>
<iframe id="box" title="Ad" sandbox="allow-scripts"
  srcdoc="<html lang=en><title>a</title><main><input id=boxed></main></html>"></iframe>
</main></body></html>'''


@pytest.fixture(scope='module')
def framed(site, tmp_path_factory):
    """A page with a same-origin iframe and a cross-origin one: two servers, two origins."""
    _servers, _urls = [], []
    for _pages in ({'pay.html': PAY}, None):
        _root = tmp_path_factory.mktemp('a11y-frames')
        if _pages is None:
            _pages = {'framed.html': FRAMED.format(other=_urls[0]), 'inner.html': INNER, 'unsure.html': UNSURE,
                      'more.html': MORE}
        for _name, _html in _pages.items():
            (_root / _name).write_text(_html, encoding='utf-8')

        class _Quiet(SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass
        _server = ThreadingHTTPServer(('127.0.0.1', 0), partial(_Quiet, directory=str(_root)))
        _server.daemon_threads = True
        threading.Thread(target=_server.serve_forever, daemon=True).start()
        _servers.append(_server)
        _urls.append('http://127.0.0.1:{}'.format(_server.server_address[1]))
    yield _urls[1]
    for _server in _servers:
        _server.shutdown()
        _server.server_close()


class TestPhaseTwo:
    """Decision 28, phase 2: inside iframes, and what axe-core could not decide."""

    def test_inside_iframes_same_origin_and_not(self, framed, tab):
        tab.goto(framed + '/framed.html')
        tab.wait_for_load_state('load')
        _found = a11y.scan(tab)
        _rules = {_v.rule: _v.targets for _v in _found.violations}
        assert _rules['image-alt'] == ['#same >>> #pic']
        # cross-origin: axe-core answers only its own origin unless told the page's frame origins
        assert _rules['label'] == ['#cross >>> #card']
        assert _found.frames and not _found.notes

    def test_iframes_left_out_are_in_the_claim(self, framed, tab):
        tab.goto(framed + '/framed.html')
        tab.wait_for_load_state('load')
        _found = a11y.scan(tab, frames=False)
        assert {_v.rule for _v in _found.violations} == set()
        # left out even when the iframes already have axe-core from an earlier scan of the page
        a11y.scan(tab, name='with')
        assert {_v.rule for _v in a11y.scan(tab, name='without', frames=False).violations} == set()
        assert _found.no_violations().claim.endswith('wcag21aa，不含 iframe）')

    def test_an_iframe_not_checked_is_said(self, framed, tab, monkeypatch):
        tab.goto(framed + '/framed.html')
        tab.wait_for_load_state('load')
        _real = a11y._put

        def _refuse_pay(target, source, origins):
            if 'pay.html' in getattr(target, 'url', ''):
                raise RuntimeError('Frame was detached')
            return _real(target, source, origins)
        monkeypatch.setattr(a11y, '_put', _refuse_pay)
        _found = a11y.scan(tab)
        [_note] = _found.notes
        assert _note.startswith('iframe http://127.0.0.1:') and _note.endswith('/pay.html 没有查到（Frame was detached）')
        assert '没有查到' in _found.no_violations().expr and '没有查到' in a11y.readable(_found)
        assert 'label' not in {_v.rule for _v in _found.violations}

    def test_what_axe_could_not_decide_is_reported_not_judged(self, framed, tab):
        tab.goto(framed + '/unsure.html')
        _found = a11y.scan(tab)
        assert _found.violations == []
        [_unsure] = [_v for _v in _found.incomplete if _v.rule == 'color-contrast']
        # every element, not only the first: what is asked for in detail
        assert _unsure.targets == ['#over', '#also'] and 'background' in _unsure.why[0] and _unsure.why[1]
        _c = _found.no_violations('minor')
        assert _c.ok and _c.expr == '没有违反；另有 {} 条规则需要人看（不进判定，见报告）'.format(len(_found.incomplete))
        _text = a11y.readable(_found)
        assert '需要人看（axe-core 判断不了，不进判定）' in _text and '    Element' in _text
        assert _found.pairs() == []                                  # nor in a baseline

    def test_a_scan_round_trips(self):
        _s = a11y.Scan(name='p', url='u', tags=['wcag2a'], frames=False, notes=['n'],
                       violations=[a11y.Violation(rule='r', impact='serious', targets=['#a'])],
                       incomplete=[a11y.Violation(rule='c', impact='serious', targets=['#b'], why=['w'])])
        assert a11y.Scan.from_dict(_s.to_dict()) == _s


class TestWhatCR47Found:
    """docs/design/reviews/47-CR47.md"""

    def test_nested_and_inline_iframes_are_reached(self, framed, tab):
        tab.goto(framed + '/more.html')
        tab.wait_for_load_state('load')
        _rules = {_v.rule: _v.targets for _v in a11y.scan(tab).violations}
        # three levels down, the last one cross-origin; and an srcdoc iframe, which shares its parent's origin
        assert _rules['label'] == ['#nest >>> #cross >>> #card']
        assert sorted(_rules['image-alt']) == ['#doc >>> #inlinepic', '#nest >>> #same >>> #pic']

    def test_a_sandboxed_iframe_is_said_not_checked(self, framed, tab):
        # its origin is opaque: axe-core in it is refused the parent, and it was skipped in silence
        tab.goto(framed + '/more.html')
        tab.wait_for_load_state('load')
        _found = a11y.scan(tab)
        assert '#box' not in ' '.join(_t for _v in _found.violations for _t in _v.targets)
        assert _found.notes == [a11y.SANDBOXED.format('about:srcdoc')]
        assert '沙箱 iframe about:srcdoc 没有查到' in _found.no_violations().expr


class TestWhatCR89Found:
    """docs/design/reviews/89-CR89.md"""

    @pytest.mark.parametrize('body, empty', [
        ('<div id="root"></div>', True), ('<p style="display: none">later</p>', True), ('', True),
        ('<main><h1>x</h1></main>', False), ('<img src="x" alt="a">', False), ('<button aria-label="x"></button>', False),
        ('<my-app></my-app>', False)])
    def test_an_application_that_has_not_rendered(self, site, tab, body, empty):
        tab.set_content('<!doctype html><html lang="en"><title>t</title><body>{}</body></html>'.format(body))
        if not empty:
            assert a11y.scan(tab).rules
            return
        with pytest.raises(a11y.A11yError, match='页面是空的') as exc:
            a11y.scan(tab)
        assert classify('t::a', 'failed', 'E   ipandora.core.a11y.A11yError: {}'.format(exc.value)).category == Category.HARNESS

    def test_an_error_page(self, site, tab):
        tab.goto(site + '/no-such-page.html')
        assert '这个页面的响应是 404：查的可能是错误页' in a11y.scan(tab).no_violations().expr
        tab.goto(site + '/checkout.html')
        assert '的响应是' not in a11y.scan(tab).no_violations().expr
