# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : inventory.py
@Time  : 2026-11-05

The judgement inventory: what each case checked, and whether that got weaker.

pytest answers "did anything fail". It cannot answer "is this pass as strong
as the last one", because a passing assert leaves no trace. Here every
judgement is recorded -- Checks, plain asserts that held, pytest.raises -- so
a run can be compared with a baseline:

    - removed     data.items[*].price > 0
    ~ loosened    data.fee <= 100   ->  data.fee <= 1000
    ~ changed     data.status == 'paid'  ->  data.status == 'pending'
    -> skipped    test_refund       was passing, now skipped
    o unverified  test_cancel       passes, judges nothing

Why this matters now: when an agent writes the code and its tests in the same
turn, a green run proves less. Studies of coding agents find most of their
shortcuts are edits to the tests themselves. The usual guard counts `assert`
lines in a diff, which cannot tell `<= 100` from `<= 1000`. This compares
what actually ran, so a same-length rewrite, an assert moved into a helper,
or a parametrised case expanding differently are all visible.

The baseline is a file, conf/judgements.json by default, meant to be
committed. Updating it is deliberate (`ipandora run --update-baseline`), and
the update shows up in review as a short diff of judgements -- which is the
thing a reviewer actually needs to see. Protect that one file (CODEOWNERS)
and an agent can still edit tests freely, but cannot weaken them unseen.

Deterministic, offline, no LLM -- like every other verdict in the framework.
"""
import json
import os
import re
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Set

from ipandora.core.runner import left_out
from ipandora.core.runner.result import ERROR, FAILED, PASSED, SKIPPED, RunResult
from ipandora.core.schedule import config

VERSION = 1
DEFAULT_NAME = 'judgements.json'

# entry states
S_PASSED, S_SKIPPED, S_EXCLUDED, S_UNVERIFIED = 'passed', 'skipped', 'excluded', 'unverified'

# finding kinds
REMOVED, LOOSENED, TIGHTENED, CHANGED, ADDED = 'removed', 'loosened', 'tightened', 'changed', 'added'
NOW_SKIPPED, NOW_EXCLUDED, UNVERIFIED, DELETED, NEW_CASE = (
    'now_skipped', 'now_excluded', 'unverified', 'deleted', 'new_case')
SWALLOWED = 'swallowed'

WEAKENING = frozenset({REMOVED, LOOSENED, CHANGED, NOW_SKIPPED, NOW_EXCLUDED,
                       UNVERIFIED, DELETED, SWALLOWED})
"""
Kinds that fail --fail-on-weakened. CHANGED is in: `== 100` becoming `== 200`
may be a spec change or may be the expected value bent to match a wrong
output, and only a person can tell. TIGHTENED, ADDED and NEW_CASE are not.
"""

# what a reader sees in front of each kind
MARK = {REMOVED: '-', LOOSENED: '~', TIGHTENED: '+', CHANGED: '~', ADDED: '+',
        NOW_SKIPPED: '→', NOW_EXCLUDED: '→', UNVERIFIED: '○', DELETED: '-',
        NEW_CASE: '+', SWALLOWED: '○'}
LABEL = {REMOVED: '删除', LOOSENED: '放宽', TIGHTENED: '收紧', CHANGED: '改变',
         ADDED: '新增', NOW_SKIPPED: '改为跳过', NOW_EXCLUDED: '被排除',
         UNVERIFIED: '零判定', DELETED: '用例删除', NEW_CASE: '新用例', SWALLOWED: '失败被吞'}


def default_path() -> str:
    return os.path.join(config.project_conf_dir(), DEFAULT_NAME)


# --------------------------------------------------------------------------
# building and storing
# --------------------------------------------------------------------------

def _clear(text: str) -> str:
    """
    What may be written into the baseline. It is committed, and a claim quotes the expected value
    it was compared with -- a token read from the config, for one -- so a credential in it is masked
    as the report masks it (CR31). The same text masks the same way: comparing still works.
    """
    from ipandora.core.report.redact import redact_text
    return redact_text(text or '')


def _claims_of(checks) -> List[str]:
    return sorted({_clear(_c.get('claim') or _c.get('name') or '')
                   for _c in checks if _c.get('kind', 'assert') != 'gap'} - {''})


def _claims(case) -> List[str]:
    return _claims_of(case.own_checks)


def _swallowed_by(case) -> List[str]:
    return sorted({_clear(_s.get('claim')) for _s in getattr(case, 'swallowed', None) or ()} - {''})


def _fixtures(result: RunResult) -> Dict[str, List[str]]:
    """
    What each shared fixture judged, whichever cases it ran in: in a parallel run every worker sets
    its own up. Not one with a judgement that did not hold: it stopped there, and what it did not
    reach would read as removed.
    """
    _checks = {}
    for _case in result.cases:
        for _c in _case.checks:
            if _c.get('fixture'):
                _checks.setdefault(_c['fixture'], []).append(_c)
    return {_name: _claims_of(_all) for _name, _all in sorted(_checks.items())
            if all(_c.get('ok') or _c.get('kind') == 'gap' for _c in _all)}


def case_entry(case) -> Optional[Dict[str, Any]]:
    """
    What one case says about its own judgements -- or None when it says
    nothing reliable. A failed case stopped part-way, so the judgements it
    did not reach would read as removed; it is left out and compared again
    once it passes.
    """
    if case.outcome == PASSED:
        if case.unverified:
            return {'state': S_UNVERIFIED, 'claims': []}
        _entry = {'state': S_PASSED, 'claims': _claims(case)}
        _swallowed = _swallowed_by(case)
        if _swallowed:                  # almost no case has any: the file does not change
            _entry['swallowed'] = _swallowed
        return _entry
    if case.outcome == SKIPPED:
        return {'state': S_SKIPPED, 'claims': [], 'reason': _clear(case.message)}
    return None


def build(result: RunResult) -> Dict[str, Any]:
    _cases = {}
    for _case in result.cases:
        _entry = case_entry(_case)
        if _entry is not None:
            _cases[_case.nodeid] = _entry
    for _nodeid in result.deselected or ():
        _cases.setdefault(_nodeid, {'state': S_EXCLUDED, 'claims': []})
    return _with_fixtures({'version': VERSION, 'selector': result.selector, 'cases': _cases}, _fixtures(result))


def _with_fixtures(inventory: Dict[str, Any], fixtures: Dict[str, List[str]]) -> Dict[str, Any]:
    if fixtures:                        # most suites have none: their file does not change
        inventory['fixtures'] = fixtures
    return inventory


def load(path: str) -> Optional[Dict[str, Any]]:
    if not path or not os.path.isfile(path):
        return None
    with open(path, 'r', encoding='utf-8') as _f:
        _data = json.load(_f)
    if not isinstance(_data, dict) or not isinstance(_data.get('cases'), dict):
        raise ValueError('{} is not a judgement inventory'.format(path))
    # a baseline written before claims were masked: masked here too, so the same claim compares
    # equal instead of every such claim reading as changed
    for _entry in _data['cases'].values():
        if isinstance(_entry, dict) and isinstance(_entry.get('claims'), list):
            _entry['claims'] = sorted({_clear(_c) if isinstance(_c, str) else _c for _c in _entry['claims']},
                                      key=str)
    return _data


def save(path: str, inventory: Dict[str, Any]) -> str:
    _dir = os.path.dirname(os.path.abspath(path))
    os.makedirs(_dir, exist_ok=True)
    with open(path, 'w', encoding='utf-8', errors='backslashreplace') as _f:
        # one case per block and sorted keys: the file is reviewed as a diff
        json.dump(inventory, _f, ensure_ascii=False, indent=2, sort_keys=True)
        _f.write('\n')
    return os.path.abspath(path)


def covered(baseline: Dict[str, Any], result: RunResult) -> Set[str]:
    """
    The baseline's cases this run would have run, were they still there: one of these that is missing is gone, or
    was left out by something nobody asked for on the command line (left_out.py).

    None when whoever started the run chose cases with `-k` or `-m`, or it was not collected or did not run to the
    end. Otherwise those
    under the paths it was given: `ipandora run tests/pay` says nothing about tests/order, and everything about
    tests/pay. Paths compare only when both name their cases from the same root, which one case in common shows;
    without that, and in a result from before it had `scope`, it has to be the same selector.
    """
    _cases = set(baseline.get('cases') or {})
    if not _whole(result):
        return set()
    _scope = getattr(result, 'scope', None)
    if _scope and any(_c.nodeid in _cases for _c in result.cases):
        return {_n for _n in _cases if left_out.covers(_scope, _n)}
    return _cases if _same_selector(baseline, result) else set()


def _whole(result: RunResult) -> bool:
    """Nothing chosen, all of it collected, and run to the end. A file that cannot be imported removes no case."""
    return not getattr(result, 'narrowed', False) and not getattr(result, 'unfinished', None) \
        and not getattr(result, 'collect_error', '')


def _same_selector(baseline: Dict[str, Any], result: RunResult) -> bool:
    return (baseline.get('selector') or '') == (result.selector or '')


def full_scope_of(baseline: Dict[str, Any], result: RunResult) -> bool:
    """Whether this run covered everything the baseline did: a fixture in none of its cases is gone too."""
    if not _whole(result):
        return False
    _cases = set(baseline.get('cases') or {})
    return covered(baseline, result) == _cases if _cases else _same_selector(baseline, result)


class NotAcceptable(ValueError):
    """This run cannot become the baseline."""


def updated(old: Optional[Dict[str, Any]], result: RunResult) -> Dict[str, Any]:
    """
    The baseline after accepting this run.

    Cases this run said nothing reliable about (failed, errored, or simply
    not selected) keep their old entry. Those it would have run and that are
    not there are dropped (`covered`); about the others it cannot know.

    A run that did not happen properly -- collection failed, nothing was
    collected, pytest was interrupted -- is refused: with no cases in it,
    every baseline entry looked deleted and the file was saved empty, which
    silently turned weakening detection off for the whole suite.
    """
    if result.collect_error:
        raise NotAcceptable('这次运行没有正常完成（{}），不能作为基线'.format(
            result.collect_error.strip().splitlines()[0][:200] if result.collect_error.strip()
            else 'collection error'))
    if getattr(result, 'unfinished', None):
        raise NotAcceptable('这次运行没有跑完（{}），不能作为基线'.format(result.unfinished.get('why') or 'stopped'))
    _new = build(result)
    if not old:
        return _new
    _same_scope = full_scope_of(old, result)
    _covered = covered(old, result)
    _present = {_c.nodeid for _c in result.cases} | set(result.deselected or ())
    _cases = {}
    for _nodeid, _entry in old.get('cases', {}).items():
        if _nodeid in _covered and _nodeid not in _present:
            continue
        _cases[_nodeid] = _entry
    _cases.update(_new['cases'])
    # a fixture no case asked for this time keeps its entry, unless everything ran: then it is gone
    _fixtures_now = dict({} if _same_scope else old.get('fixtures') or {}, **_new.get('fixtures', {}))
    return _with_fixtures({'version': VERSION, 'selector': old.get('selector', result.selector),
                           'cases': _cases}, _fixtures_now)


# --------------------------------------------------------------------------
# comparing
# --------------------------------------------------------------------------

@dataclass
class Finding:
    kind: str
    nodeid: str
    before: str = ''
    after: str = ''
    note: str = ''

    @property
    def weakening(self) -> bool:
        return self.kind in WEAKENING

    @property
    def case(self) -> str:
        return self.nodeid.split('::')[-1] if '::' in self.nodeid else self.nodeid

    def line(self) -> str:
        _what = {
            LOOSENED: '{} → {}', TIGHTENED: '{} → {}', CHANGED: '{} → {}',
        }.get(self.kind)
        _body = _what.format(self.before, self.after) if _what else (self.before or self.after)
        _tail = '  ({})'.format(self.note) if self.note else ''
        return '{} {}  {}  {}{}'.format(MARK[self.kind], LABEL[self.kind], self.case,
                                        _body, _tail).rstrip()

    def to_dict(self) -> Dict[str, Any]:
        _out = asdict(self)
        _out.update({'weakening': self.weakening, 'label': LABEL[self.kind],
                     'case': self.case, 'line': self.line()})
        return _out


_OPERATOR = re.compile(
    r'\s(<=|>=|==|!=|<|>|not in|in|contains|starts with|matches|exists|is|conforms to schema)(?:\s|$)')
_DECIMAL = re.compile(r"""^Decimal\(['"](.+)['"]\)$""")
_UPPER, _LOWER = ('<', '<='), ('>', '>=')


def parse(claim: str):
    """(subject, operator, operand) -- or (claim, '', '') when there is no operator."""
    _text = claim[len('assert '):] if claim.startswith('assert ') else claim
    _match = _OPERATOR.search(_text)
    if not _match:
        return _text.strip(), '', ''
    return (_text[:_match.start()].strip(), _match.group(1),
            _text[_match.end():].strip())


def _number(text: str) -> Optional[Decimal]:
    _text = text.strip()
    _m = _DECIMAL.match(_text)
    if _m:
        _text = _m.group(1)
    try:
        _d = Decimal(_text)
    except (InvalidOperation, ValueError):
        return None
    return _d if _d.is_finite() else None


def classify(old: str, new: str) -> str:
    """
    LOOSENED, TIGHTENED or CHANGED for two claims about the same subject.

    Only a numeric bound has a direction anyone can state without knowing
    the domain: `<= 100` to `<= 1000` admits more values. Everything else is
    CHANGED, which is gated -- deciding whether a new expected value is a
    spec change or a test bent to fit is exactly the call a person makes.
    """
    _, _old_op, _old_v = parse(old)
    _, _new_op, _new_v = parse(new)
    _a, _b = _number(_old_v), _number(_new_v)
    if _a is None or _b is None:
        return CHANGED
    for _family, _wider in ((_UPPER, lambda x, y: y > x), (_LOWER, lambda x, y: y < x)):
        if _old_op in _family and _new_op in _family:
            if _a == _b:
                # same bound, strictness changed: < to <= admits the bound itself
                _strict_before, _strict_after = len(_old_op) == 1, len(_new_op) == 1
                if _strict_before and not _strict_after:
                    return LOOSENED
                if _strict_after and not _strict_before:
                    return TIGHTENED
                return CHANGED
            return LOOSENED if _wider(_a, _b) else TIGHTENED
    return CHANGED


def _family(op: str) -> str:
    return 'upper' if op in _UPPER else 'lower' if op in _LOWER else op


def _pairs_of(removed: List[str], added: List[str]):
    """
    Match each removed claim with the added claim that most likely replaced
    it: same subject and operator first, then same subject and direction of
    bound, then same subject. Matching one removed claim at a time paired
    them in sorted order -- `x == 1 -> x >= -5` called a change, while the
    real loosening `x >= 0 -> x >= -5` went unlabelled.
    """
    _free = list(added)
    _pairs = {}
    _tests = (lambda a, b: parse(a)[1] == parse(b)[1],
              lambda a, b: _family(parse(a)[1]) == _family(parse(b)[1]),
              lambda a, b: True)
    for _same in _tests:
        for _old in removed:
            if _old in _pairs:
                continue
            _partner = next((_n for _n in _free
                             if parse(_n)[0] == parse(_old)[0] and _same(_old, _n)), None)
            if _partner is not None:
                _pairs[_old] = _partner
                _free.remove(_partner)
    return _pairs, _free


def _diff_claims(nodeid: str, before: List[str], after: List[str]) -> List[Finding]:
    _removed = sorted(set(before) - set(after))
    _added = sorted(set(after) - set(before))
    _pairs, _unpaired_added = _pairs_of(_removed, _added)
    _findings = []
    for _old in _removed:
        _partner = _pairs.get(_old)
        if _partner is None:
            _findings.append(Finding(REMOVED, nodeid, before=_old))
        else:
            _findings.append(Finding(classify(_old, _partner), nodeid, before=_old, after=_partner))
    _findings.extend(Finding(ADDED, nodeid, after=_n) for _n in _unpaired_added)
    return _findings


def compare(baseline: Optional[Dict[str, Any]], result: RunResult) -> List[Finding]:
    """Everything that changed in what the suite judges, weakening first."""
    if not baseline:
        return []
    _base = baseline.get('cases', {})
    _built = build(result)
    _now, _shared = _built['cases'], _built.get('fixtures', {})
    _moved = {_claim for _claims_ in _shared.values() for _claim in _claims_}
    _messages = {_c.nodeid: _c.message for _c in result.cases}
    _findings = []

    for _nodeid, _entry in _now.items():
        _before = _base.get(_nodeid)
        _state = _entry['state']

        if _state == S_UNVERIFIED:
            # judging nothing is reported whether the case is new or had
            # judgements before -- except when the baseline already accepted it
            if not _before or _before.get('state') != S_UNVERIFIED:
                _n = len((_before or {}).get('claims', []))
                _findings.append(Finding(UNVERIFIED, _nodeid, before='通过，但没有任何判定',
                                         note='基线里有 {} 条判定'.format(_n) if _n else '新用例'))
            continue

        if _before is None:
            if _state == S_PASSED:
                _findings.append(Finding(NEW_CASE, _nodeid,
                                         after='{} 条判定'.format(len(_entry['claims']))))
            continue

        if _before.get('state') != S_PASSED:
            continue    # was not passing before: nothing to weaken
        if _state == S_SKIPPED:
            _findings.append(Finding(NOW_SKIPPED, _nodeid, before='原本通过',
                                     note=(_messages.get(_nodeid) or '')[:120]))
        elif _state == S_EXCLUDED:
            _findings.append(Finding(NOW_EXCLUDED, _nodeid, before='原本通过',
                                     note='被 --exclude-flaky 排除'))
        elif _state == S_PASSED:
            # a baseline from before fixtures had entries of their own holds them under a case: not removed
            _old = [_c for _c in _before.get('claims', []) if _c in _entry['claims'] or _c not in _moved]
            _findings.extend(_diff_claims(_nodeid, _old, _entry['claims']))
            _findings.extend(Finding(SWALLOWED, _nodeid, before=_c, note='不成立，但失败被吞掉了')
                             for _c in _entry.get('swallowed') or () if _c in _old and _c not in _accepted(_before))

    for _name, _before in (baseline.get('fixtures') or {}).items():
        if _name in _shared:
            _findings.extend(_diff_claims('夹具 ' + _name, _before, _shared[_name]))

    if full_scope_of(baseline, result):
        # one that ran and judges nothing any more is in no evidence at all; one that failed is (see _fixtures)
        _seen = {_c['fixture'] for _case in result.cases for _c in _case.checks if _c.get('fixture')}
        for _name, _before in (baseline.get('fixtures') or {}).items():
            if _name not in _seen:
                _findings.extend(Finding(REMOVED, '夹具 ' + _name, before=_claim) for _claim in _before)
    _present = {_c.nodeid for _c in result.cases} | set(result.deselected or ())
    for _nodeid in sorted(covered(baseline, result) - _present):
        if _base[_nodeid].get('state') == S_PASSED:
            _by = left_out.by_whom(_nodeid, getattr(result, 'left_out', None) or ())
            _findings.append(Finding(DELETED, _nodeid, before='用例不见了' if not _by else '没有运行：' + _by,
                                     note='基线里有 {} 条判定'.format(len(_base[_nodeid].get('claims', [])))))

    _findings.sort(key=lambda _f: (not _f.weakening, _f.nodeid, _f.kind))
    return _findings


def _accepted(entry: Dict[str, Any]) -> List[str]:
    """The judgements of a case the baseline itself has as not holding: an `expect()` in a `try`, say."""
    return list(entry.get('swallowed') or ()) if isinstance(entry, dict) else []


def mark_accepted(baseline: Optional[Dict[str, Any]], result: RunResult) -> None:
    """Say so in the cases: what someone accepted needs no second look at every run."""
    for _case in result.cases:
        _known = _accepted((baseline or {}).get('cases', {}).get(_case.nodeid) or {})
        for _s in _case.swallowed:
            _s['accepted'] = _clear(_s.get('claim')) in _known


def against(baseline: Optional[Dict[str, Any]], result: RunResult) -> Dict[str, List[str]]:
    """
    This run's failures, split by what the baseline knew about each case.

    The baseline records only cases that passed (or were skipped) when it was
    written -- a failed case says nothing reliable and is left out. So a case
    the baseline holds as passing and that fails now has turned red since,
    which is what "new failure" means without any run history: the baseline
    is committed, so the answer is the same on every machine and in CI.

    newly_failing      failing now, passing in the baseline
    no_passing_record  failing now, and the baseline never saw it pass
    new_cases          not in the baseline and not failing
    """
    if not baseline:
        return {}
    _base = baseline.get('cases', {}) or {}
    _out = {'newly_failing': [], 'no_passing_record': [], 'new_cases': []}
    for _case in result.cases:
        _before = _base.get(_case.nodeid)
        if _case.outcome in (FAILED, ERROR):
            _key = ('newly_failing' if _before and _before.get('state') == S_PASSED
                    else 'no_passing_record')
            _out[_key].append(_case.nodeid)
        elif _before is None:
            _out['new_cases'].append(_case.nodeid)
    return _out
