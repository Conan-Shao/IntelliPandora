# -*- coding: utf-8 -*-
"""
@File  : a11y.py
@Time  : 2026-12-06

Accessibility as a judgement (docs/design/decisions/28): the case's own Playwright page checked
with axe-core, the rule engine most accessibility tools are built on, and the result judged like
any other check -- what it found is evidence, a page that breaks the rules fails, and a baseline
of what an existing page already breaks lets a team gate on "nothing new" while it fixes the rest.

    from ipandora.core import a11y
    from ipandora.core.assertion import assert_all

    def test_checkout_is_accessible(page):
        page.goto('https://shop.example/checkout')
        found = a11y.scan(page)
        assert_all(found.no_violations('serious'), a11y.no_new_violations(found))

axe-core ships inside the package (conf/static/vendor/axe-core, MPL-2.0, unmodified), pinned by
version and SHA-256: nothing is downloaded, and a file that is not the admitted one refuses to
run. It is put into the page through the DevTools channel Playwright already has, so a page's
Content-Security-Policy does not stop it, and every call into the page has a time limit (CR38).
"""
import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import urlsplit

from ipandora.core.assertion.check import Check, Kind, Source

AXE_VERSION = '4.14.1'
AXE_SHA256 = '29348999450cdf2849a8e70b7912fc2da85a849da39c0d0d5394f51d4a9ed95c'
"""axe.min.js of axe-core 4.14.1, as npm serves it and as Deque's own sri-history.json lists it."""
AXE_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        'conf', 'static', 'vendor', 'axe-core', 'axe.min.js')

TAGS = ('wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa')
"""The rules checked by default: WCAG 2.0 and 2.1, levels A and AA -- what most laws and contracts ask for."""

IMPACTS = ('minor', 'moderate', 'serious', 'critical')
IMPACT_NAMES = {'minor': '轻微', 'moderate': '中等', 'serious': '严重', 'critical': '致命'}

READ_TIMEOUT = 60000
"""Milliseconds a call into the page may take: putting axe in, and one run of its rules."""

BASELINE_NAME = 'a11y_baseline.json'
ARTIFACT = 'a11y-violations'
SHOWN = 8
"""Rules written out in a judgement's expr; the rest are counted, all are in the artifact."""

FAILED_MARKER = '无障碍检查失败'
"""Starts the message of a scan that could not run: triage reads it (core/triage/rules.py)."""
INCLUDE_MISSED = 'include= 的选择器'
"""Starts the reason when the case's include= matched nothing: the case's mistake, not the page's."""
TEXT_RULES, TEXT_TARGETS = 40, 5
"""What the report quotes of a scan: rules, and elements of each. All are in the artifact's file."""


class A11yError(RuntimeError):
    """A scan could not run: the page did not answer, or axe-core is not the admitted file."""

    def __init__(self, message: str):
        super().__init__('{}：{}'.format(FAILED_MARKER, message))


_SOURCE: Dict[str, str] = {}


def engine_source() -> str:
    """axe.min.js, once its SHA-256 is the admitted one."""
    if 'js' not in _SOURCE:
        try:
            with open(AXE_PATH, 'rb') as _f:
                _bytes = _f.read()
        except OSError as exc:
            raise A11yError('读不到随包分发的 axe-core（{}）：{}'.format(AXE_PATH, exc)) from exc
        _actual = hashlib.sha256(_bytes).hexdigest()
        if _actual != AXE_SHA256:
            raise A11yError('{} 不是准入的 axe-core {}（SHA-256 {}，应为 {}）'.format(
                AXE_PATH, AXE_VERSION, _actual, AXE_SHA256))
        _SOURCE['js'] = _bytes.decode('utf-8')
    return _SOURCE['js']


@dataclass
class Violation:
    rule: str
    impact: str
    help: str = ''
    url: str = ''
    targets: List[str] = field(default_factory=list)
    """Each element that breaks the rule, as axe-core's selector for it."""
    html: List[str] = field(default_factory=list)
    why: List[str] = field(default_factory=list)
    """For a result axe-core could not decide: why, for each element (a background image under text)."""

    def shown(self) -> str:
        _where = '、'.join(self.targets[:3]) + ('…' if len(self.targets) > 3 else '')
        return '{}（{}，{} 处：{}）'.format(self.rule, IMPACT_NAMES.get(self.impact, self.impact),
                                         len(self.targets), _where)


@dataclass
class Scan:
    """What one run of axe-core found on a page. `name` is what its baseline is kept under."""
    name: str
    url: str
    tags: List[str]
    violations: List[Violation]
    engine: str = AXE_VERSION
    disabled: List[str] = field(default_factory=list)
    frames: bool = True
    """Whether the page's iframes were checked too (decision 28, phase 2)."""
    incomplete: List[Violation] = field(default_factory=list)
    """What axe-core could not decide and a person should look at: reported, never judged."""
    notes: List[str] = field(default_factory=list)
    """What was not checked: an iframe axe-core could not be put into."""
    include: List[str] = field(default_factory=list)
    exclude: List[str] = field(default_factory=list)
    """The parts of the page checked and left out (CSS selectors); none: the whole of it."""

    @property
    def rules(self) -> str:
        """The rule set, as a claim names it: what was checked is part of the judgement."""
        _text = '{} {}'.format('axe-core ' + self.engine, ','.join(self.tags))
        _text += '，关闭 {}'.format(','.join(sorted(self.disabled))) if self.disabled else ''
        # a scan narrowed to a part made the claim of the whole page, and the inventory did not see it (35 §A4)
        _text += '，只查 {}'.format('、'.join(sorted(self.include))) if self.include else ''
        _text += '，跳过 {}'.format('、'.join(sorted(self.exclude))) if self.exclude else ''
        return _text + ('' if self.frames else '，不含 iframe')

    def aside(self) -> str:
        """What a judgement's expr adds and does not judge: results to look at, iframes not checked."""
        _parts = ['另有 {} 条规则需要人看（不进判定，见报告）'.format(len(self.incomplete))] if self.incomplete else []
        return ''.join('；' + _p for _p in _parts + self.notes)

    def at_least(self, impact: str) -> List[Violation]:
        """The violations at `impact` or worse, and those axe-core gave no impact it is known to give: not passed over."""
        _floor = IMPACTS.index(impact)
        return [_v for _v in self.violations if _v.impact not in IMPACTS or IMPACTS.index(_v.impact) >= _floor]

    def no_violations(self, impact: str = 'serious') -> Check:
        """No rule broken at `impact` or worse ('minor', 'moderate', 'serious', 'critical')."""
        if impact not in IMPACTS:
            raise ValueError('a11y: impact= is one of {}'.format(', '.join(IMPACTS)))
        _bad = self.at_least(impact)
        _claim = '{} 没有{}及以上的无障碍违反（{}）'.format(self.name, IMPACT_NAMES[impact], self.rules)
        return Check(name='无障碍：{}'.format(self.name), ok=not _bad, src=Source.A11Y, claim=_claim,
                     expr=_described(_bad, len(self.violations)) + self.aside())

    def pairs(self) -> List[List[str]]:
        return sorted([_v.rule, _t] for _v in self.violations for _t in _v.targets)

    def to_dict(self) -> Dict[str, Any]:
        return {'name': self.name, 'url': self.url, 'tags': list(self.tags), 'engine': self.engine,
                'disabled': list(self.disabled), 'include': list(self.include), 'exclude': list(self.exclude),
                'frames': self.frames, 'notes': list(self.notes),
                'violations': [vars(_v) for _v in self.violations],
                'incomplete': [vars(_v) for _v in self.incomplete]}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'Scan':
        return cls(name=data['name'], url=data.get('url', ''), tags=list(data.get('tags') or ()),
                   engine=data.get('engine', ''), disabled=list(data.get('disabled') or ()),
                   frames=bool(data.get('frames', True)), notes=list(data.get('notes') or ()),
                   include=list(data.get('include') or ()), exclude=list(data.get('exclude') or ()),
                   violations=[Violation(**_v) for _v in data.get('violations') or ()],
                   incomplete=[Violation(**_v) for _v in data.get('incomplete') or ()])


def _described(bad: List[Violation], total: int) -> str:
    if not bad:
        return '没有违反' if not total else '没有达到这个程度的违反（较轻的 {} 条规则见产物）'.format(total)
    _order = sorted(bad, key=lambda _v: (-IMPACTS.index(_v.impact) if _v.impact in IMPACTS else 0, _v.rule))
    _text = '{} 条规则违反：{}'.format(len(bad), '；'.join(_v.shown() for _v in _order[:SHOWN]))
    return _text + ('；另有 {} 条'.format(len(bad) - SHOWN) if len(bad) > SHOWN else '')


def _target(value) -> str:
    """axe-core's selector for an element: a list, nested for iframes and shadow roots."""
    if isinstance(value, (list, tuple)):
        return ' >>> '.join(_target(_v) for _v in value)
    return str(value)


def _default_name(url: str) -> str:
    """The page's path: the same page on dev and on staging shares a baseline."""
    _parts = urlsplit(url or '')
    return (_parts.path or '/') if _parts.scheme in ('http', 'https') else (url or 'page')


# A tag no rule has makes axe-core run nothing for it, and say nothing: `wcag2AA` for `wcag2aa` found no
# violation on any page (35 §A4). So the tags are checked against its rules, and the rules it ran counted.
# Of several include= selectors it passes over one that matches nothing, as long as another does: asked too.
RUN = '''async (_, options) => {
  const known = new Set(window.axe.getRules().flatMap((r) => r.tags));
  const unknown = options.run.runOnly.values.filter((t) => !known.has(t));
  if (unknown.length) return {unknown};
  const missed = (options.context ? options.context.include : []).map((s) => s[0]).filter((s) => !document.querySelector(s));
  if (missed.length) return {missed};
  // text, or anything that shows without it; a custom element may keep its content where this cannot look
  const shows = 'img,svg,canvas,video,audio,object,embed,iframe,input,button,select,textarea,[role],[aria-label]';
  if (!(document.body && document.body.innerText || '').trim() && !document.querySelector(shows)
      && ![...document.querySelectorAll('*')].some((e) => e.shadowRoot || e.localName.includes('-'))) return {empty: true};
  const status = ((performance.getEntriesByType('navigation')[0] || {}).responseStatus) || 0;
  const result = await window.axe.run(options.context || document, options.run);
  const one = (v) => ({rule: v.id, impact: v.impact || '', help: v.help, url: v.helpUrl,
    targets: v.nodes.map((n) => n.target), html: v.nodes.map((n) => (n.html || '').slice(0, 300)),
    why: v.nodes.map((n) => ((n.any[0] || n.all[0] || n.none[0] || {}).message || '').slice(0, 300))});
  const ran = ['violations', 'incomplete', 'passes', 'inapplicable'].reduce((n, k) => n + (result[k] || []).length, 0);
  return {violations: result.violations.map(one), incomplete: result.incomplete.map(one), ran, status};
}'''


SANDBOXED = ('沙箱 iframe {} 没有查到（sandbox 没有 allow-same-origin，来源不透明：'
             'axe-core 在里面读不了父页面，结果交不回来）')


def _frame_origin(target) -> str:
    """The frame's own origin, as it says: an srcdoc iframe has its parent's, a sandboxed one 'null'."""
    return target.locator('html').evaluate('() => window.origin', timeout=READ_TIMEOUT)


def _put(target, source: str, origins: List[str]) -> None:
    """
    axe-core into one frame, once (a function body, not eval(): the page's CSP does not apply).
    The copy in the top frame then talks to those in the iframes with postMessage, and from axe-core
    4.2 only to its own origin: a cross-origin iframe answered nothing and was skipped in silence.
    Allowed: the origins of this page's own frames, each given a copy here -- not every origin.
    """
    _html = target.locator('html')
    _have = _html.evaluate('() => (window.axe && window.axe.version) || ""', timeout=READ_TIMEOUT)
    _body = '' if _have == AXE_VERSION else source
    _html.evaluate('(_, args) => {\n' + _body + '\n;window.axe.configure({allowedOrigins: args.origins}); '
                   'return window.axe.version }', {'origins': origins}, timeout=READ_TIMEOUT)


def _several(names) -> List[str]:
    """One name written as a string is one name: exclude='nav' left out every <a>, letter by letter."""
    return [names] if isinstance(names, str) else list(names or ())


def scan(page, name: str = '', include: Optional[Sequence[str]] = None, exclude: Optional[Sequence[str]] = None,
         tags: Sequence[str] = TAGS, disable: Sequence[str] = (), frames: bool = True) -> Scan:
    """
    Check the page as it is now with axe-core: the rules of `tags` (WCAG 2.0 and 2.1, A and AA by
    default), over the whole document or the parts `include` names, less those `exclude` names,
    and inside its iframes unless `frames=False`. `disable` turns rules off by id. What was checked
    -- the tags, the rules turned off, the parts and iframes left out -- is written into every claim.

    What axe-core could not decide (text over a background image, say) is kept as `incomplete`:
    quoted in the report for a person to look at, never judged.
    """
    from ipandora.core import web
    if web._playwright(page) != 'Page':
        raise TypeError('a11y.scan() takes a page of Playwright\'s synchronous API')
    include, exclude, tags, disable = _several(include), _several(exclude), _several(tags), _several(disable)
    if not tags:
        raise ValueError('a11y: tags= names the rule sets to check, e.g. a11y.TAGS')
    _source = engine_source()
    _notes: List[str] = []
    try:
        _frames = list(page.frames) if frames else [page.main_frame]
        _origin_of = {}
        for _frame in _frames[1:]:
            try:
                _origin_of[id(_frame)] = _frame_origin(_frame)
            except Exception as exc:  # noqa: BLE001 -- that iframe is said as not checked
                _notes.append('iframe {} 没有查到（{}）'.format(_frame.url or '(about:blank)',
                                                            str(exc).splitlines()[0][:120]))
        # asked of each frame, not parsed from its address: an srcdoc iframe shares its parent's origin
        _origins = sorted({_o for _o in [_frame_origin(page.main_frame)] + list(_origin_of.values())
                           if _o and _o != 'null'})
        _put(page, _source, _origins)
        for _frame in _frames[1:]:
            if id(_frame) not in _origin_of:
                continue
            if _origin_of[id(_frame)] == 'null':
                # sandboxed without allow-same-origin: axe-core in it reads the parent and is refused, and
                # its answer, from origin "null", was dropped -- the frame skipped in silence (CR47)
                _notes.append(SANDBOXED.format(_frame.url or 'about:srcdoc'))
                continue
            try:
                _put(_frame, _source, _origins)
            except Exception as exc:  # noqa: BLE001 -- that iframe is said as not checked
                _notes.append('iframe {} 没有查到（{}）'.format(_frame.url or '(about:blank)',
                                                            str(exc).splitlines()[0][:120]))
        _context = None
        if include or exclude:
            _context = {'include': [[_s] for _s in include or ['html']], 'exclude': [[_s] for _s in exclude]}
        _run = {'runOnly': {'type': 'tag', 'values': list(tags)}, 'resultTypes': ['violations', 'incomplete'],
                'rules': {_r: {'enabled': False} for _r in disable}, 'iframes': bool(frames)}
        _found = page.locator('html').evaluate(RUN, {'context': _context, 'run': _run}, timeout=READ_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 -- said as a scan that could not run
        _first = str(exc).splitlines()[0][:200]
        if 'unknown rule' in _first:
            raise ValueError('a11y: disable= names a rule axe-core {} does not have ({})'.format(
                AXE_VERSION, _first)) from exc
        raise A11yError('页面没有应答（{}）。常见原因是对话框开着'.format(_first)) from exc
    if not isinstance(_found, dict):
        raise A11yError('页面没有给出检查结果')
    if _found.get('unknown'):
        raise ValueError('a11y: tags= names no rule of axe-core {}: {} -- nothing would be checked for it. The names are '
                         'lower case: {}, best-practice, ...'.format(
                             AXE_VERSION, ', '.join(map(str, _found['unknown'])), ', '.join(TAGS)))
    if _found.get('missed'):
        # the case's selector, not the page: it read "the page did not answer, a dialog is open" (CR46)
        raise A11yError('{} {} 在页面上一个元素也没有匹配到：选择器写错了，或者页面还没走到那一步'.format(
            INCLUDE_MISSED, list(_found['missed'])))
    if _found.get('empty'):
        # an application that has not rendered yet has nothing to break a rule: it read "no violations" (CR89)
        raise A11yError('页面是空的：没有文字，也没有图片和控件，没有东西可查。等页面渲染完再扫描')
    if not _found.get('ran'):
        raise A11yError('没有规则可跑：tags= 选中的规则都被 disable= 关掉了')
    if (_found.get('status') or 0) >= 400:
        # said, not refused: an error page is a page too, and a case may mean to check it (CR89)
        _notes.append('这个页面的响应是 {}：查的可能是错误页'.format(_found['status']))

    def _results(items):
        return [Violation(rule=_v['rule'], impact=_v['impact'], help=_v.get('help', ''), url=_v.get('url', ''),
                          targets=[_target(_t) for _t in _v['targets']], html=list(_v.get('html') or ()),
                          why=list(_v.get('why') or ()))
                for _v in items or ()]
    _scan = Scan(name=name or _default_name(page.url), url=page.url, tags=list(tags), disabled=list(disable),
                 include=include, exclude=exclude, frames=bool(frames), notes=_notes, violations=_results(_found.get('violations')),
                 incomplete=_results(_found.get('incomplete')))
    _keep(_scan)
    return _scan


# -- the baseline ---------------------------------------------------------------------------------------

def baseline_path() -> str:
    from ipandora.core.schedule import config
    return os.path.join(config.project_conf_dir(), BASELINE_NAME)


def load_baseline(path: str = '') -> Dict[str, Any]:
    _path = path or baseline_path()
    if not os.path.isfile(_path):
        return {'pages': {}}
    with open(_path, 'r', encoding='utf-8') as _f:
        try:
            _data = json.load(_f)
        except ValueError as exc:
            raise ValueError('{} is not an accessibility baseline: {}'.format(_path, exc)) from exc
    if not isinstance(_data, dict) or not isinstance(_data.get('pages'), dict):
        raise ValueError('{} is not an accessibility baseline'.format(_path))
    return _data


def save_baseline(path: str, data: Dict[str, Any]) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as _f:
        json.dump(data, _f, ensure_ascii=False, indent=2, sort_keys=True)
        _f.write('\n')
    return os.path.abspath(path)


def updating() -> bool:
    """`ipandora run --update-baseline`: this run's scans become the baselines."""
    from ipandora.core.assertion import visual
    return bool(os.environ.get(visual.UPDATE_VAR))


def digest(entry: Dict[str, Any]) -> str:
    """A short fingerprint of a baseline entry: in the claim, so editing the baseline by hand changes it."""
    _text = json.dumps({'rules': entry.get('rules', ''), 'pairs': entry.get('pairs', [])}, sort_keys=True)
    return hashlib.sha256(_text.encode('utf-8')).hexdigest()[:12]


def _keep(found: Scan) -> None:
    """The scan into a file beside the case's other artifacts: evidence, and what --update-baseline reads."""
    from ipandora.core import android
    from ipandora.core.evidence import recorder
    _evidence = recorder.current()
    _nodeid = getattr(_evidence, 'nodeid', '') or 'case'
    _path = os.path.join(android._artifacts_dir(), '{}-a11y-{}-{}.json'.format(
        android._slug(_nodeid), android._slug(found.name), int(time.time() * 1000)))
    try:
        with open(_path, 'w', encoding='utf-8') as _f:
            json.dump(found.to_dict(), _f, ensure_ascii=False, indent=1, sort_keys=True)
    except OSError:
        return
    recorder.add_artifact({'kind': ARTIFACT, 'path': os.path.abspath(_path), 'group': found.name,
                           'text': readable(found)})


def readable(found: Scan) -> str:
    """
    The scan as the report quotes it: each rule with its impact, what it asks, where to read how to
    fix it, and the elements; then what axe-core could not decide, with why, for a person to look
    at. The report travels without the run's files: a path to a JSON file on the machine that ran
    it was all it showed (CR46).
    """
    _lines = ['{}，{}'.format(found.rules, '{} 条规则违反'.format(len(found.violations)) if found.violations
                              else '没有违反')]
    _lines += ['（{}）'.format(_n) for _n in found.notes]
    _lines += _listed(found.violations)
    if found.incomplete:
        _lines += ['', '需要人看（axe-core 判断不了，不进判定）：{} 条规则'.format(len(found.incomplete))]
        _lines += _listed(found.incomplete)
    return '\n'.join(_lines)


def _listed(results: List[Violation]) -> List[str]:
    _order = sorted(results, key=lambda _v: (-IMPACTS.index(_v.impact) if _v.impact in IMPACTS else 0, _v.rule))
    _lines: List[str] = []
    for _v in _order[:TEXT_RULES]:
        _lines.append('')
        _lines.append('[{}] {}：{}'.format(IMPACT_NAMES.get(_v.impact, _v.impact or '—'), _v.rule, _v.help))
        if _v.url:
            _lines.append('  修法：{}'.format(_v.url))
        for _i, _target in enumerate(_v.targets[:TEXT_TARGETS]):
            _snippet = ' '.join((_v.html[_i] if _i < len(_v.html) else '').split())[:160]
            _lines.append('  {}  {}'.format(_target, _snippet).rstrip())
            if _i < len(_v.why) and _v.why[_i]:
                _lines.append('    {}'.format(_v.why[_i]))
        if len(_v.targets) > TEXT_TARGETS:
            _lines.append('  … 共 {} 处'.format(len(_v.targets)))
    if len(_order) > TEXT_RULES:
        _lines.append('')
        _lines.append('… 另有 {} 条规则'.format(len(_order) - TEXT_RULES))
    return _lines


def no_new_violations(found: Scan, path: str = '') -> Check:
    """
    Nothing broken on the page that its baseline (conf/a11y_baseline.json) did not already list:
    each rule broken by each element. What the baseline listed and is gone now is said, and holds.
    No baseline is a gap; a baseline taken with another rule set cannot be compared and fails.
    """
    if updating():
        _base: Optional[Dict[str, Any]] = {'rules': found.rules, 'pairs': found.pairs()}
    else:
        _base = (load_baseline(path).get('pages') or {}).get(found.name)
    _what = '{} 没有新的无障碍违反'.format(found.name)
    if not isinstance(_base, dict) or not isinstance(_base.get('pairs'), list):
        return Check(name='无障碍：{}：没有基准'.format(found.name), ok=True, src=Source.A11Y, kind=Kind.GAP,
                     expr='{} 条规则违反；用 ipandora run --update-baseline 录入'.format(len(found.violations)),
                     claim='{}（{}）'.format(_what, found.rules))
    _claim = '{}（{}，基准 {}）'.format(_what, found.rules, digest(_base))
    if _base.get('rules') != found.rules:
        return Check(name='无障碍：{}'.format(found.name), ok=False, src=Source.A11Y, claim=_claim,
                     expr='基准是按 {} 录的，这次检查的是 {}：比不了，确认后重新录基准'.format(_base.get('rules'), found.rules))
    _old = {tuple(_p) for _p in _base['pairs']}
    _now = {tuple(_p) for _p in found.pairs()}
    _new = sorted(_now - _old)
    _gone = sorted(_old - _now)
    _parts = []
    if _new:
        _parts.append('新增 {} 处：{}'.format(len(_new), '；'.join('{} {}'.format(*_p) for _p in _new[:SHOWN])
                                           + ('…' if len(_new) > SHOWN else '')))
    if _gone:
        _parts.append('已修好 {} 处'.format(len(_gone)))
    _expr = '{} 处违反，基准 {} 处{}'.format(len(_now), len(_old), '；' + '；'.join(_parts) if _parts else '，没有变化')
    _expr += found.aside()
    return Check(name='无障碍：{}'.format(found.name), ok=not _new, src=Source.A11Y, claim=_claim, expr=_expr)


def _accepted(case) -> bool:
    """A case whose scans --update-baseline takes: it passed, or failed on accessibility judgements alone."""
    if case.outcome == 'passed':
        return True
    if case.outcome != 'failed':
        return False
    _failed = [_c for _c in getattr(case, 'checks', []) or [] if not _c.get('ok') and _c.get('kind') != Kind.GAP]
    return bool(_failed) and all(_c.get('src') == Source.A11Y for _c in _failed)


def updated_baseline(old: Dict[str, Any], result) -> Dict[str, Any]:
    """The baseline after accepting `result`: each accepted case's scans replace their pages' entries."""
    _data = {'pages': {_k: dict(_v) for _k, _v in ((old or {}).get('pages') or {}).items()}}
    _today = date.today().isoformat()
    for _case in getattr(result, 'cases', []) or []:
        if not _accepted(_case):
            continue
        for _artifact in getattr(_case, 'artifacts', []) or []:
            if _artifact.get('kind') != ARTIFACT or not os.path.isfile(_artifact.get('path', '')):
                continue
            with open(_artifact['path'], encoding='utf-8') as _f:
                _scan = Scan.from_dict(json.load(_f))
            _data['pages'][_scan.name] = {'rules': _scan.rules, 'pairs': _scan.pairs(), 'url': _scan.url,
                                          'recorded': _today, 'from': _case.nodeid}
    return _data


__all__ = ['scan', 'no_new_violations', 'readable', 'Scan', 'Violation', 'A11yError', 'engine_source',
           'load_baseline', 'save_baseline', 'updated_baseline', 'baseline_path', 'updating', 'digest',
           'TAGS', 'IMPACTS', 'AXE_VERSION', 'AXE_SHA256', 'AXE_PATH', 'BASELINE_NAME', 'ARTIFACT',
           'FAILED_MARKER']
