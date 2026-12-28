# -*- coding: utf-8 -*-
"""
@File  : test_a11y_mutants.py
@Time  : 2026-12-27

core/a11y.py, read exactly: what a judgement says and leaves out, what is asked
of a page and of its iframes, how a baseline is kept and compared, and what
the report quotes. The page is a stand-in: test_a11y.py and test_browsers.py
run the real axe-core. Written with the measured mutation suite
(docs/design/decisions/35 §A4).
"""
import hashlib
import json
import os
from types import SimpleNamespace as NS

import pytest

from ipandora.core import a11y, web
from ipandora.core.a11y import A11yError, Scan, Violation
from ipandora.core.assertion import visual
from ipandora.core.assertion.check import Kind, Source
from ipandora.core.evidence import recorder
from test.nothing import nothing_to_judge

RULES = 'axe-core {} wcag2a,wcag2aa'.format(a11y.AXE_VERSION)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv(visual.ARTIFACTS_VAR, str(tmp_path / 'artifacts'))
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'conf'))
    monkeypatch.delenv(visual.UPDATE_VAR, raising=False)
    (tmp_path / 'artifacts').mkdir()


@pytest.fixture
def case():
    recorder.begin('t.py::test_a')
    yield recorder.current()
    recorder.end('t.py::test_a')


def found(*rules, **more):
    """A Scan from (rule, impact, *targets)."""
    return Scan(**dict({'name': '/pay', 'url': 'http://h/pay', 'tags': ['wcag2a', 'wcag2aa'],
                        'violations': [Violation(_r, _i, targets=list(_t)) for _r, _i, *_t in rules]}, **more))


class TestNoViolations:

    @pytest.mark.parametrize('impact, bad', [('minor', 4), ('moderate', 3), ('serious', 2), ('critical', 1)])
    def test_at_least_as_bad_as_asked(self, impact, bad):
        _s = found(('a', 'minor', '#a'), ('b', 'moderate', '#b'), ('c', 'serious', '#c'), ('d', 'critical', '#d'))
        _c = _s.no_violations(impact)
        assert not _c.ok and _c.expr.startswith('{} 条规则违反：d（'.format(bad)) and len(_s.at_least(impact)) == bad

    @pytest.mark.parametrize('impact', ['', None, 'catastrophic'])
    def test_an_impact_nobody_knows_is_not_passed_over(self, impact):
        """It was left out of every level: the rule was broken and the judgement held (35 §A4)."""
        _s = found(('custom', impact, '#x'))
        assert not _s.no_violations().ok and not _s.no_violations('critical').ok
        assert 'custom（{}，1 处：#x）'.format(impact) in _s.no_violations().expr

    def test_what_it_says(self):
        _c = found().no_violations()
        assert (_c.name, _c.ok, _c.src, _c.expr, _c.claim) == (
            '无障碍：/pay', True, Source.A11Y, '没有违反', '/pay 没有严重及以上的无障碍违反（{}）'.format(RULES))
        assert found(('a', 'minor', '#a')).no_violations().expr == '没有达到这个程度的违反（较轻的 1 条规则见产物）'
        with pytest.raises(ValueError, match='^a11y: impact= is one of minor, moderate, serious, critical$'):
            found().no_violations('bad')

    def test_what_was_checked_is_in_the_claim(self):
        assert found(disabled=['z', 'b']).rules == RULES + '，关闭 b,z'
        assert found(frames=False).rules == RULES + '，不含 iframe'
        assert found(engine='1.0', tags=['x'], disabled=['q'], frames=False).rules == 'axe-core 1.0 x，关闭 q，不含 iframe'

    def test_the_worst_first_and_no_more_than_shown(self):
        _s = found(*[('m{:02d}'.format(_i), 'serious', '#x') for _i in range(a11y.SHOWN)], ('z', 'critical', '#z'))
        _e = _s.no_violations().expr
        assert _e.startswith('{} 条规则违反：z（'.format(a11y.SHOWN + 1)) and _e.endswith('；另有 1 条')
        assert _e.index('m00') < _e.index('m01') and 'm{:02d}（'.format(a11y.SHOWN - 1) not in _e
        assert '另有' not in found(*[('m', 'serious', '#x')] * a11y.SHOWN).no_violations().expr

    def test_the_elements_of_a_rule(self):
        assert Violation('r', 'serious', targets=list('abc')).shown() == 'r（严重，3 处：a、b、c）'
        assert Violation('r', 'odd', targets=list('abcd')).shown() == 'r（odd，4 处：a、b、c…）'

    def test_what_is_said_and_not_judged(self):
        _s = found(incomplete=[Violation('i', 'serious')], notes=['iframe x 没有查到'])
        assert _s.no_violations().ok
        assert _s.no_violations().expr == '没有违反；另有 1 条规则需要人看（不进判定，见报告）；iframe x 没有查到'


class TestNoNewViolations:

    def _base(self, *pairs, rules=RULES, name='/pay'):
        a11y.save_baseline(a11y.baseline_path(), {'pages': {name: {'rules': rules, 'pairs': [list(_p) for _p in pairs]}}})
        return a11y.digest({'rules': rules, 'pairs': [list(_p) for _p in pairs]})

    @nothing_to_judge('ipandora.core.a11y:no_new_violations')
    def test_no_baseline_is_a_gap(self):
        """Nothing to compare with is not "nothing new"."""
        for _given in (None, {'pages': {}}, {'pages': {'/pay': 5}}, {'pages': {'/pay': {'rules': RULES}}},
                       {'pages': {'/other': {'rules': RULES, 'pairs': []}}}):
            if _given is not None:
                a11y.save_baseline(a11y.baseline_path(), _given)
            _c = a11y.no_new_violations(found(('a', 'minor', '#a')))
            assert (_c.name, _c.ok, _c.kind, _c.src, _c.expr, _c.claim) == (
                '无障碍：/pay：没有基准', True, Kind.GAP, Source.A11Y,
                '1 条规则违反；用 ipandora run --update-baseline 录入', '/pay 没有新的无障碍违反（{}）'.format(RULES))

    def test_one_that_was_not_there(self):
        _d = self._base(('a', '#a'), ('gone', '#g'))
        _c = a11y.no_new_violations(found(('a', 'minor', '#a', '#a2'), ('b', 'serious', '#b')))
        assert (_c.name, _c.ok, _c.src, _c.is_gap) == ('无障碍：/pay', False, Source.A11Y, False)
        assert _c.expr == '3 处违反，基准 2 处；新增 2 处：a #a2；b #b；已修好 1 处'
        assert _c.claim == '/pay 没有新的无障碍违反（{}，基准 {}）'.format(RULES, _d)

    def test_nothing_new(self):
        self._base(('a', '#a'))
        assert a11y.no_new_violations(found(('a', 'minor', '#a'))).expr == '1 处违反，基准 1 处，没有变化'
        _fixed = a11y.no_new_violations(found(incomplete=[Violation('i', '')]))
        assert _fixed.ok and _fixed.expr == '0 处违反，基准 1 处；已修好 1 处；另有 1 条规则需要人看（不进判定，见报告）'

    def test_many_new_ones(self):
        self._base()
        _n = a11y.SHOWN
        assert '…' not in a11y.no_new_violations(found(('a', 'minor', *map(str, range(_n))))).expr
        _e = a11y.no_new_violations(found(('a', 'minor', *map(str, range(_n + 1))))).expr
        assert _e.count('a ') == _n and _e.endswith('…')

    def test_a_baseline_of_other_rules_cannot_be_compared(self):
        self._base(rules='axe-core 1 x')
        _c = a11y.no_new_violations(found())
        assert not _c.ok and _c.src == Source.A11Y and _c.name == '无障碍：/pay'
        assert _c.expr == '基准是按 axe-core 1 x 录的，这次检查的是 {}：比不了，确认后重新录基准'.format(RULES)
        assert _c.claim.startswith('/pay 没有新的无障碍违反（{}，基准 '.format(RULES))

    def test_updating_compares_with_itself(self, monkeypatch):
        monkeypatch.setenv(visual.UPDATE_VAR, '1')
        _c = a11y.no_new_violations(found(('a', 'minor', '#a')))
        assert _c.ok and _c.expr == '1 处违反，基准 1 处，没有变化'
        assert a11y.digest({'rules': RULES, 'pairs': [['a', '#a']]}) in _c.claim

    def test_another_file(self, tmp_path):
        _path = str(tmp_path / 'deep' / 'er' / 'b.json')
        assert a11y.save_baseline(_path, {'pages': {'/pay': {'rules': RULES, 'pairs': []}}}) == _path
        assert a11y.no_new_violations(found(('a', 'minor', '#a')), path=_path).expr.startswith('1 处违反，基准 0 处；新增 1 处')


class TestTheFile:

    def test_it_reads_as_a_diff(self):
        _p = a11y.save_baseline(a11y.baseline_path(), {'pages': {'b': 1, 'a': 'é'}})
        with open(_p, encoding='utf-8') as _f:
            assert _f.read() == '{\n  "pages": {\n    "a": "é",\n    "b": 1\n  }\n}\n'
        assert os.path.basename(_p) == a11y.BASELINE_NAME

    def test_what_is_not_one(self, tmp_path):
        assert a11y.load_baseline(str(tmp_path / 'none.json')) == {'pages': {}} == a11y.load_baseline()
        _p = tmp_path / 'b.json'
        _p.write_text('{', encoding='utf-8')
        with pytest.raises(ValueError, match='^{} is not an accessibility baseline: Expecting'.format(_p)):
            a11y.load_baseline(str(_p))
        for _text in ('[]', '{}', '{"pages": []}'):
            _p.write_text(_text, encoding='utf-8')
            with pytest.raises(ValueError, match='^{} is not an accessibility baseline$'.format(_p)):
                a11y.load_baseline(str(_p))

    def test_the_fingerprint(self):
        assert a11y.digest({'pairs': [['é', 'b']], 'rules': 'r'}) == hashlib.sha256(
            b'{"pairs": [["\\u00e9", "b"]], "rules": "r"}').hexdigest()[:12]
        assert a11y.digest({}) == hashlib.sha256(b'{"pairs": [], "rules": ""}').hexdigest()[:12]

    def test_a_scan_is_read_back_as_it_was(self):
        _s = found(('a', 'minor', '#a'), incomplete=[Violation('i', 'serious', why=['w'])], disabled=['d'], frames=False,
                   notes=['n'], engine='9')
        assert Scan.from_dict(json.loads(json.dumps(_s.to_dict()))) == _s
        _less = Scan.from_dict({'name': 'x'})
        assert (_less.url, _less.tags, _less.engine, _less.disabled, _less.frames, _less.notes, _less.violations,
                _less.incomplete) == ('', [], '', [], True, [], [], [])


class TestAccepting:

    def _case(self, outcome, *checks, name='/pay', artifacts=None):
        a11y._keep(found(('a', 'minor', '#a'), name=name))
        _all = recorder.current().artifacts
        return NS(outcome=outcome, checks=[dict(_c) for _c in checks], nodeid='n::' + name,
                  artifacts=artifacts if artifacts is not None else _all[-1:])

    BAD = {'ok': False, 'src': Source.A11Y, 'kind': 'assert'}

    @pytest.mark.parametrize('outcome, checks, taken', [
        ('passed', [], True), ('skipped', [], False), ('error', [BAD], False), ('failed', [], False),
        ('failed', [BAD], True), ('failed', [BAD, dict(BAD, src='api')], False),
        ('failed', [BAD, {'ok': True, 'src': 'api'}], True),
        ('failed', [dict(BAD, kind=Kind.GAP)], False), ('failed', [BAD, dict(BAD, src='api', kind=Kind.GAP)], True)])
    def test_which_cases_are_taken(self, case, outcome, checks, taken):
        _new = a11y.updated_baseline({'pages': {}}, NS(cases=[self._case(outcome, *checks)]))
        assert ('/pay' in _new['pages']) is taken

    def test_what_is_written(self, case):
        from datetime import date
        _old = {'pages': {'/kept': {'rules': 'k'}, '/pay': {'rules': 'old'}}}
        _new = a11y.updated_baseline(_old, NS(cases=[self._case('skipped', name='/no'), self._case('passed')]))
        assert _new == {'pages': {'/kept': {'rules': 'k'}, '/pay': {
            'rules': RULES, 'pairs': [['a', '#a']], 'url': 'http://h/pay', 'recorded': date.today().isoformat(),
            'from': 'n::/pay'}}}
        assert _old['pages']['/pay'] == {'rules': 'old'}

    def test_other_artifacts_are_passed_over(self, case, tmp_path):
        _case = self._case('passed')
        _mine = _case.artifacts[0]
        _case.artifacts = [{'kind': 'screenshot', 'path': _mine['path']}, {'kind': a11y.ARTIFACT, 'path': str(tmp_path / 'x')},
                           {'kind': a11y.ARTIFACT}]
        assert a11y.updated_baseline(None, NS(cases=[_case])) == {'pages': {}}
        _case.artifacts.append(_mine)
        assert list(a11y.updated_baseline(None, NS(cases=[_case]))['pages']) == ['/pay']
        assert a11y.updated_baseline(None, NS()) == {'pages': {}} == a11y.updated_baseline({}, NS(cases=None))


class Html:
    """The `html` locator of a frame: answers evaluate() by what it is asked."""

    def __init__(self, frame):
        self.frame = frame

    def evaluate(self, script, arg=None, timeout=None):
        _f = self.frame
        assert timeout == a11y.READ_TIMEOUT                 # never without a limit
        if 'window.origin' in script:
            _what = 'origin'
        elif script.startswith('() =>'):
            _what = 'have'
        elif script == a11y.RUN:
            _what = 'run'
        else:
            _what = 'put'
        _f.asked.append((_what, script, arg))
        _answer = _f.answers.get(_what)
        if isinstance(_answer, Exception):
            raise _answer
        return _answer


class Frame:
    def __init__(self, url='http://h/f', origin='http://h', **answers):
        self.url, self.asked, self.answers = url, [], dict({'origin': origin, 'have': ''}, **answers)

    def locator(self, selector):
        assert selector == 'html'
        return Html(self)

    def did(self, what):
        return [_a[1:] for _a in self.asked if _a[0] == what]


RESULT = {'violations': [{'rule': 'image-alt', 'impact': 'critical', 'help': 'h', 'url': 'u', 'targets': [['#a'], [['#host', 'b']]],
                          'html': ['<img>'], 'why': ['w']}],
          'incomplete': [{'rule': 'c', 'impact': '', 'targets': []}], 'ran': 57}


@pytest.fixture
def page(monkeypatch):
    monkeypatch.setattr(web, '_playwright', lambda p: 'Page' if isinstance(p, Frame) else '')
    monkeypatch.setattr(a11y, 'engine_source', lambda: 'AXE')
    _page = Frame('http://h/pay?x=1', run=RESULT)
    _page.main_frame = _page
    _page.frames = [_page]
    return _page


class TestScan:

    def test_what_comes_back(self, page, case):
        _s = a11y.scan(page)
        assert (_s.name, _s.url, _s.tags, _s.engine, _s.disabled, _s.frames, _s.notes) == (
            '/pay', 'http://h/pay?x=1', list(a11y.TAGS), a11y.AXE_VERSION, [], True, [])
        assert _s.violations == [Violation('image-alt', 'critical', 'h', 'u', ['#a', '#host >>> b'], ['<img>'], ['w'])]
        assert _s.incomplete == [Violation('c', '')]
        assert [_a['kind'] for _a in case.artifacts] == [a11y.ARTIFACT]

    def test_what_is_asked(self, page):
        a11y.scan(page, name='n', tags=['t'], disable=['r'])
        (_script, _arg), = page.did('run')
        assert _arg == {'context': None, 'run': {
            'runOnly': {'type': 'tag', 'values': ['t']}, 'resultTypes': ['violations', 'incomplete'],
            'rules': {'r': {'enabled': False}}, 'iframes': True}}
        (_put, _origins), = page.did('put')
        assert _origins == {'origins': ['http://h']} and '\nAXE\n' in _put

    @pytest.mark.parametrize('status, notes', [(500, ['这个页面的响应是 500：查的可能是错误页']),
                                               (400, ['这个页面的响应是 400：查的可能是错误页']), (399, []), (0, []), (None, [])])
    def test_an_error_page_is_said(self, page, status, notes):
        """A 500 page has little to break a rule: "no violations", and nothing said which page it was (CR89)."""
        page.answers['run'] = dict(RESULT, status=status)
        _s = a11y.scan(page)
        assert _s.notes == notes and _s.no_violations().expr.endswith(''.join('；' + _n for _n in notes))

    @nothing_to_judge('ipandora.core.a11y:Scan.no_violations')
    def test_an_empty_page_is_not_a_page_without_violations(self, page):
        page.answers['run'] = {'empty': True}
        with pytest.raises(A11yError) as _e:
            a11y.scan(page).no_violations()
        assert str(_e.value) == ('无障碍检查失败：页面是空的：没有文字，也没有图片和控件，没有东西可查。等页面渲染完再扫描')

    def test_a_part_of_the_page(self, page):
        a11y.scan(page, include=['#a', '#b'], exclude=['#c'])
        a11y.scan(page, exclude=['#c'])
        a11y.scan(page, include=['#a'])
        assert [_a['context'] for _, _a in page.did('run')] == [
            {'include': [['#a'], ['#b']], 'exclude': [['#c']]}, {'include': [['html']], 'exclude': [['#c']]},
            {'include': [['#a']], 'exclude': []}]

    def test_the_parts_checked_are_in_the_claim(self, page):
        """They were in none: a scan narrowed until it passed made the claim it made before (35 §A4)."""
        _s = a11y.scan(page, include=['#b', '#a'], exclude='nav', disable='label', tags='wcag2a', frames=False)
        assert _s.rules == 'axe-core {} wcag2a，关闭 label，只查 #a、#b，跳过 nav，不含 iframe'.format(a11y.AXE_VERSION)
        assert _s.no_violations().claim.endswith('（{}）'.format(_s.rules)) and Scan.from_dict(_s.to_dict()) == _s
        assert (_s.include, _s.exclude, _s.disabled, _s.tags) == (['#b', '#a'], ['nav'], ['label'], ['wcag2a'])
        _s = a11y.scan(page)
        assert _s.include == [] == _s.exclude and Scan.from_dict({'name': 'x'}).include == []

    def test_axe_core_that_is_there_is_not_put_in_again(self, page):
        page.answers['have'] = a11y.AXE_VERSION
        a11y.scan(page)
        assert 'AXE' not in page.did('put')[0][0] and 'allowedOrigins: args.origins' in page.did('put')[0][0]

    def test_its_iframes(self, page):
        _same, _other = Frame(), Frame('https://o/f', origin='https://o')
        page.frames += [_same, _other]
        _s = a11y.scan(page)
        for _f in (page, _same, _other):
            assert _f.did('put')[0][1] == {'origins': ['http://h', 'https://o']}
        assert _s.notes == []

    def test_an_iframe_that_was_not_checked_is_said(self, page):
        """Each way one is missed: a page with an iframe left out does not read as a page without violations."""
        _boom = RuntimeError('x' * 200 + '\nmore')
        page.frames += [Frame('http://a/', origin=_boom), Frame('', origin=_boom), Frame('', origin='null'),
                        Frame('http://s/', origin='null'), Frame('http://p/', put=_boom), Frame('', put=_boom), Frame()]
        _s = a11y.scan(page)
        _cut = '（{}）'.format('x' * 120)
        assert _s.notes == ['iframe http://a/ 没有查到' + _cut, 'iframe (about:blank) 没有查到' + _cut,
                            a11y.SANDBOXED.format('about:srcdoc'), a11y.SANDBOXED.format('http://s/'),
                            'iframe http://p/ 没有查到' + _cut, 'iframe (about:blank) 没有查到' + _cut]
        assert page.frames[-1].did('put') and not page.frames[3].did('put')
        assert page.did('put')[0][1] == {'origins': ['http://h']}           # 'null' is nobody's to allow

    def test_without_its_iframes(self, page):
        _f = Frame()
        page.frames.append(_f)
        _s = a11y.scan(page, frames=False)
        assert _f.asked == [] and _s.frames is False and page.did('run')[0][1]['run']['iframes'] is False

    def test_mistakes(self, page):
        with pytest.raises(TypeError, match=r"^a11y.scan\(\) takes a page of Playwright's synchronous API$"):
            a11y.scan(object())
        with pytest.raises(ValueError, match='^a11y: tags= names the rule sets to check, e.g. a11y.TAGS$'):
            a11y.scan(page, tags=[])

    def test_a_page_that_does_not_answer_is_an_error_not_a_pass(self, page, case):
        page.answers['run'] = RuntimeError('y' * 300 + '\nmore')
        with pytest.raises(A11yError) as _e:
            a11y.scan(page)
        assert str(_e.value) == '{}：页面没有应答（{}）。常见原因是对话框开着'.format(a11y.FAILED_MARKER, 'y' * 200)
        page.answers['run'] = {'missed': ['#gone']}
        with pytest.raises(A11yError) as _e:
            a11y.scan(page, include=['#a', '#gone'])
        assert str(_e.value) == ("{}：{} ['#gone'] 在页面上一个元素也没有匹配到：选择器写错了，或者页面还没走到那一步".format(
            a11y.FAILED_MARKER, a11y.INCLUDE_MISSED))
        assert case.artifacts == []

    def test_a_scan_that_checked_nothing_is_an_error_not_a_pass(self, page, case):
        page.answers['run'] = {'violations': [], 'incomplete': [], 'ran': 1}
        assert a11y.scan(page).no_violations().ok
        for _answer, _why in ((None, '页面没有给出检查结果'), ({'violations': [], 'ran': 0}, '没有规则可跑：tags= 选中的规则都被 disable= 关掉了'),
                              ({'violations': []}, '没有规则可跑：tags= 选中的规则都被 disable= 关掉了')):
            page.answers['run'] = _answer
            with pytest.raises(A11yError) as _e:
                a11y.scan(page)
            assert str(_e.value) == '{}：{}'.format(a11y.FAILED_MARKER, _why)
        assert len(case.artifacts) == 1

    def test_a_name_axe_core_does_not_have(self, page):
        page.answers['run'] = {'unknown': ['wcag2AA', 'x']}
        with pytest.raises(ValueError) as _e:
            a11y.scan(page, tags=['wcag2AA', 'x'])
        assert str(_e.value) == (
            'a11y: tags= names no rule of axe-core {}: wcag2AA, x -- nothing would be checked for it. The names are '
            'lower case: wcag2a, wcag2aa, wcag21a, wcag21aa, best-practice, ...'.format(a11y.AXE_VERSION))
        page.answers['run'] = RuntimeError('Error: unknown rule `image-altt` in options.rules')
        with pytest.raises(ValueError) as _e:
            a11y.scan(page, disable=['image-altt'])
        assert str(_e.value) == ('a11y: disable= names a rule axe-core {} does not have (Error: unknown rule `image-altt` '
                                 'in options.rules)'.format(a11y.AXE_VERSION))

    @pytest.mark.parametrize('url, name', [
        ('https://h/a/b?q#f', '/a/b'), ('http://h', '/'), ('file:///x', 'file:///x'), ('', 'page'), (None, 'page'),
        ('about:blank', 'about:blank')])
    def test_the_name_of_a_page(self, url, name):
        assert a11y._default_name(url) == name


class TestTheEngine:

    @pytest.fixture(autouse=True)
    def forget(self, monkeypatch):
        monkeypatch.setattr(a11y, '_SOURCE', {})

    def test_the_admitted_file_is_read_once(self, monkeypatch):
        _text = a11y.engine_source()
        assert a11y.AXE_VERSION in _text[:200]
        monkeypatch.setattr(a11y, 'AXE_PATH', '/nowhere')
        assert a11y.engine_source() is _text

    def test_another_file_is_refused(self, monkeypatch, tmp_path):
        _p = tmp_path / 'axe.min.js'
        _p.write_bytes(b'evil')
        monkeypatch.setattr(a11y, 'AXE_PATH', str(_p))
        with pytest.raises(A11yError) as _e:
            a11y.engine_source()
        assert str(_e.value) == '{}：{} 不是准入的 axe-core {}（SHA-256 {}，应为 {}）'.format(
            a11y.FAILED_MARKER, _p, a11y.AXE_VERSION, hashlib.sha256(b'evil').hexdigest(), a11y.AXE_SHA256)
        _p.unlink()
        with pytest.raises(A11yError, match='读不到随包分发的 axe-core（{}）：'.format(_p)):
            a11y.engine_source()


class TestTheReport:

    def test_what_it_quotes(self):
        _s = found(notes=['n1'], violations=[
            Violation('low', 'minor', 'Low', '', ['#l']),
            Violation('alt', 'critical', 'Images', 'http://fix', ['#a', '#b', '#c'], ['<img\n  src>', 'z' * 200], ['no alt', ''])],
            incomplete=[Violation('maybe', '', 'Look', targets=['#m'])])
        assert a11y.readable(_s).split('\n') == [
            RULES + '，2 条规则违反', '（n1）', '', '[致命] alt：Images', '  修法：http://fix', '  #a  <img src>', '    no alt',
            '  #b  ' + 'z' * 160, '  #c', '', '[轻微] low：Low', '  #l', '',
            '需要人看（axe-core 判断不了，不进判定）：1 条规则', '', '[—] maybe：Look', '  #m']
        assert a11y.readable(found()) == RULES + '，没有违反'

    def test_how_much_of_it(self):
        _t = a11y.TEXT_TARGETS
        _full = a11y._listed([Violation('r', 'minor', targets=['#'] * _t)])
        assert len(_full) == 2 + _t and '共' not in _full[-1]
        assert a11y._listed([Violation('r', 'minor', targets=['#'] * (_t + 1))])[-1] == '  … 共 {} 处'.format(_t + 1)
        _rules = [Violation('r{:03d}'.format(_i), 'minor') for _i in range(a11y.TEXT_RULES + 2)]
        assert a11y._listed(_rules)[-2:] == ['', '… 另有 2 条规则'] and len(a11y._listed(_rules)) == 2 * a11y.TEXT_RULES + 2
        assert '另有' not in a11y._listed(_rules[:-2])[-1]

    def test_the_file(self, case, monkeypatch):
        monkeypatch.setattr(a11y, 'time', NS(time=lambda: 1.5))
        _s = found(('a', 'minor', '#é'))
        a11y._keep(_s)
        _a, = case.artifacts
        assert (_a['kind'], _a['group'], _a['text']) == (a11y.ARTIFACT, '/pay', a11y.readable(_s))
        assert os.path.basename(_a['path']).endswith('-1500.json') and '-a11y-' in _a['path'] and os.path.isabs(_a['path'])
        with open(_a['path'], encoding='utf-8') as _f:
            _text = _f.read()
        assert '#é' in _text and Scan.from_dict(json.loads(_text)) == _s and _text.startswith('{\n "disabled"')

    def test_a_file_that_cannot_be_written_does_not_cost_the_scan(self, case, monkeypatch, tmp_path):
        monkeypatch.setenv(visual.ARTIFACTS_VAR, str(tmp_path / 'artifacts'))
        from ipandora.core import android
        monkeypatch.setattr(android, '_artifacts_dir', lambda: str(tmp_path / 'gone'))
        a11y._keep(found())
        assert case.artifacts == []
