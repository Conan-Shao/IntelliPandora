# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : result.py
@Time  : 2026-08-01
"""
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List

from ipandora.core.runner.left_out import CASE, COMMAND, FILE, count, unasked

PASSED = 'passed'
FAILED = 'failed'
SKIPPED = 'skipped'
ERROR = 'error'

# How much of a failure message travels in the agent-facing summary. The full
# text is kept in the run store and fetched deliberately -- dumping thousands
# of lines of traceback into an agent's context is the classic mistake here.
SUMMARY_MESSAGE_CHARS = 400

# How many nodeids a summary list carries before it stops; the run store has all.
SUMMARY_LIST_MAX = 20


@dataclass
class CaseResult:
    nodeid: str
    outcome: str
    duration: float = 0.0
    message: str = ''
    """Short, human-readable reason. Empty when the case passed."""
    detail: str = ''
    """Full traceback. Kept out of summaries on purpose."""
    checks: List[Dict[str, Any]] = field(default_factory=list)
    """Every judgement the case made, as the assertion layer produced it."""
    exchanges: List[Dict[str, Any]] = field(default_factory=list)
    """Every HTTP call the case made, request and response."""
    dims: Dict[str, str] = field(default_factory=dict)
    flaky: str = ''
    """Why this case is known-unstable. Empty means it is not."""
    """Coverage coordinates, from @pytest.mark.dims."""
    title: str = ''
    """Human-readable intent, from the test's docstring."""
    judgeable: bool = True
    """
    Whether the runner can see this case's judgements. False for unittest
    and doctest items, whose assertEqual / expected-output checks are not
    `assert` statements -- calling those unverified would be a false alarm.
    """
    artifacts: List[Dict[str, str]] = field(default_factory=list)
    """Files a failure left behind: {'kind': 'screenshot'|'trace'|'video', 'path': ...}."""
    locators: Dict[str, Dict[str, str]] = field(default_factory=dict)
    """Web: selector -> what it pointed at. Remembered from passing runs (core/web.py)."""
    locator_failures: List[Dict[str, Any]] = field(default_factory=list)
    """Web: selectors that found nothing -- stale, missing, or unknown. Read by triage."""
    faults: List[Dict[str, Any]] = field(default_factory=list)
    """Faults the case injected (core/faults.py). Read by triage."""
    app_events: List[Dict[str, Any]] = field(default_factory=list)
    """Android and iOS: the app's crashes, ANRs and watchdog kills while the case ran (core/android.py, core/ios.py). Read by triage."""
    trace_id: str = ''
    """The case's trace, when it went out on requests the exchanges do not list -- a browser's (core/tracing.py)."""
    # added after v1.13.0, so last: a call that passed the earlier fields by position still works
    perf: List[Dict[str, Any]] = field(default_factory=list)
    """App performance series the case measured (core/perf.py): samples, median, spread, baseline, limit."""
    unasserted: List[Dict[str, Any]] = field(default_factory=list)
    """Judgements the case made and never asserted, with where (core/assertion/made.py)."""
    xfail: str = ''
    """Why it is expected to fail (@pytest.mark.xfail), when it did -- outcome skipped -- or passed after all."""
    overruled: Dict[str, str] = field(default_factory=dict)
    """
    It failed and a pytest hook made something else of it: `into` ('passed': it counts as failed all the same, or
    'skipped'), `by` (where the hooks that can are), what it `raised`. Empty: nothing did.
    """
    retried: int = 0
    """How many goes at it failed before the one that counts."""
    raised: str = ''
    """The exception that ended it, type first, as Python writes it: who is speaking is known by that (core/triage/rules.py)."""
    swallowed: List[Dict[str, Any]] = field(default_factory=list)
    """Judgements that did not hold, asserted, whose failure went no further -- and it passed: `claim`, and whether the baseline has it so."""

    @property
    def unverified(self) -> bool:
        """
        Passed without making a single judgement the runner could see.

        pytest counts `def test_x(): call_api()` as a pass. Nothing was
        checked except that no exception escaped, and the report should say
        so instead of adding it to the pass rate. A declared gap counts as a
        statement about the case, so a case with only gaps is not this: see
        `gap_only`.
        """
        return self.outcome == PASSED and self.judgeable and not self._stated

    @property
    def gap_only(self) -> bool:
        """
        Passed with gaps and nothing else: a history in which nothing was read, a device with no
        baseline yet, a gap() written down. It judged nothing either, and is no pass.
        """
        return self.outcome == PASSED and bool(self._stated) and not self.missed_faults and all(_c.get('kind') == 'gap' for _c in self._stated)

    @property
    def missed_faults(self) -> List[str]:
        """
        Faults it injected that nothing met (core/faults.py), when it passed: what held, held without
        them, so the case says nothing of how the system takes the fault.
        """
        return [str(_f.get('description') or _f.get('kind')) for _f in self.faults if _f.get('missed')] \
            if self.outcome == PASSED else []

    @property
    def _stated(self) -> List[Dict[str, Any]]:
        """What the case said of the system: an empty assert_all() says nothing (core/assertion/collector.py)."""
        from ipandora.core.assertion.collector import EMPTY
        return [_c for _c in self.own_checks if not (_c.get('kind') == 'gap' and _c.get('name') == EMPTY)]

    @property
    def own_checks(self) -> List[Dict[str, Any]]:
        """Its judgements without those of a session's or a module's fixture it was the first to use."""
        return [_c for _c in self.checks if not _c.get('fixture')]

    @property
    def name(self) -> str:
        """The test name without its file path."""
        return self.nodeid.split('::')[-1] if '::' in self.nodeid else self.nodeid

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class RunResult:
    run_id: str
    selector: str = ''
    env: str = ''
    duration: float = 0.0
    exit_code: int = 0
    cases: List[CaseResult] = field(default_factory=list)
    coverage: List[Dict[str, Any]] = field(default_factory=list)
    """Coverage axes declared by the suite, for the matrix. See COVERAGE."""
    collect_error: str = ''
    deselected: List[str] = field(default_factory=list)
    """Cases marked flaky that --exclude-flaky left out. Not what a selector left out."""
    narrowed: bool = False
    """Whoever started the run chose a part of it: a `-k` or `-m` on the command line left cases out."""
    baseline: str = ''
    """The judgement inventory this run was compared with. Empty: none."""
    judgement_changes: List[Dict[str, Any]] = field(default_factory=list)
    """What changed in what the suite judges, vs the baseline. See inventory.py."""
    against_baseline: Dict[str, List[str]] = field(default_factory=dict)
    """This run's failures split by the baseline: see inventory.against. Empty: no baseline."""
    # added after v1.13.0, so last: a call that passed the earlier fields by position still works
    unfinished: Dict[str, Any] = field(default_factory=dict)
    """
    The run stopped before its last case: `why`, how many did `not_run`, the first of them (`cases`), and those
    `running` when its process went (progress.py). Empty: every case that was collected has a result.
    """
    left_out: List[Dict[str, Any]] = field(default_factory=list)
    """
    What was there and did not run, an entry for each who left it out: `by` what (`addopts = -k smoke`), `where`
    (`pytest.ini:2`), `origin` ('command', 'environment', 'config', 'code', 'skip'), `kind` ('case', 'file'), `count`
    and the `cases` themselves -- the first of them, when it was asked for on the command line. See left_out.py.
    """
    scope: List[str] = field(default_factory=list)
    """What the run was asked to run, from the root the case names start at. Empty: not known. See selection.scope."""

    @property
    def weakened(self) -> List[Dict[str, Any]]:
        """The changes that make this pass weaker than the baseline's."""
        return [_c for _c in self.judgement_changes if _c.get('weakening')]

    def _count(self, outcome: str) -> int:
        return sum(1 for _c in self.cases if _c.outcome == outcome)

    @property
    def total(self) -> int:
        return len(self.cases)

    @property
    def passed(self) -> int:
        return self._count(PASSED)

    @property
    def failed(self) -> int:
        return self._count(FAILED)

    @property
    def skipped(self) -> int:
        return self._count(SKIPPED)

    @property
    def errors(self) -> int:
        return self._count(ERROR)

    @property
    def unverified(self) -> List[CaseResult]:
        """Passed, but judged nothing. Still counted in `passed`; see CaseResult."""
        return [_c for _c in self.cases if _c.unverified]

    @property
    def missed_fault(self) -> List[CaseResult]:
        """Passed, and a fault they injected was met by nothing. Still counted in `passed` too."""
        return [_c for _c in self.cases if _c.missed_faults]

    @property
    def overruled(self) -> List[CaseResult]:
        """Failed, and a hook of pytest's made something else of it: see CaseResult.overruled."""
        return [_c for _c in self.cases if _c.overruled]

    @property
    def retried(self) -> List[CaseResult]:
        """Passed, and not at the first go."""
        return [_c for _c in self.cases if _c.retried and _c.outcome == PASSED]

    @property
    def gap_only(self) -> List[CaseResult]:
        """Passed with nothing but gaps. Still counted in `passed` too."""
        return [_c for _c in self.cases if _c.gap_only]

    @property
    def ok(self) -> bool:
        return not self.collect_error and not self.unfinished and self.failed == 0 and self.errors == 0

    @property
    def failures(self) -> List[CaseResult]:
        return [_c for _c in self.cases if _c.outcome in (FAILED, ERROR)]

    def headline(self) -> str:
        _parts = []
        for _label, _count in (('passed', self.passed), ('failed', self.failed),
                               ('skipped', self.skipped), ('error', self.errors)):
            if _count:
                _parts.append('{} {}'.format(_count, _label))
        if self.unverified:
            # said next to "passed" because that is where it hides
            _parts.append('{} unverified'.format(len(self.unverified)))
        if self.gap_only:
            _parts.append('{} with only gaps'.format(len(self.gap_only)))
        if self.overruled:
            _parts.append('{} of these failed, and reported otherwise by a hook'.format(len(self.overruled)))
        if self.retried:
            _parts.append('{} only after a retry'.format(len(self.retried)))
        if self.missed_fault:
            _parts.append('{} whose fault was never hit'.format(len(self.missed_fault)))
        if self.unfinished:
            _parts.append('stopped before the end, {} did not run'.format(self.unfinished.get('not_run', 0)))
        _parts = _parts or ['no tests ran']
        _aside = unasked(self.left_out)
        if _aside:
            _parts.append(' and '.join(
                '{} {}'.format(_n, _what) for _n, _what in ((count(_aside), 'cases'), (count(_aside, FILE), 'test files'))
                if _n) + ' left out, not by the command line')
        return ', '.join(_parts)

    def summary(self) -> Dict[str, Any]:
        """
        The agent-facing view: enough to decide what to do next, not the whole
        run log. Full detail stays behind `explain_failure(run_id)`.
        """
        # what an agent reads goes on to a model provider: masked like the report,
        # and masked before it is cut (a cut token no longer matches its shape)
        from ipandora.core.report.redact import redact_text
        _out = {
            'run_id': self.run_id,
            'selector': self.selector,
            'env': self.env,
            'ok': self.ok,
            'summary': self.headline(),
            'duration': round(self.duration, 3),
            'totals': {'total': self.total, 'passed': self.passed,
                       'failed': self.failed, 'skipped': self.skipped,
                       'error': self.errors, 'unverified': len(self.unverified)},
        }
        if self.gap_only:
            _out['totals']['gap'] = len(self.gap_only)
            _out['gap_only'] = [_c.nodeid for _c in self.gap_only][:SUMMARY_LIST_MAX]
            _out['gap_only_hint'] = 'these passed with nothing but gaps -- they judged nothing, and are not in the pass rate'
        if self.unverified:
            _out['unverified'] = [_c.nodeid for _c in self.unverified][:SUMMARY_LIST_MAX]
            _out['unverified_hint'] = (
                'these passed without making any judgement -- add assertions, '
                'or declare gap() if the omission is deliberate')
        if self.missed_fault:
            _out['missed_fault'] = [_c.nodeid for _c in self.missed_fault][:SUMMARY_LIST_MAX]
            _out['missed_fault_hint'] = ('no traffic met the fault these injected: the system under test does not go '
                                         'through it. Not passes -- see `faults` in each case')
        if self.overruled:
            _out['overruled'] = [{'nodeid': redact_text(_c.nodeid), 'into': _c.overruled['into'],
                                  'by': _c.overruled['by']} for _c in self.overruled][:SUMMARY_LIST_MAX]
            _out['overruled_hint'] = ('these failed, and a pytest hook in the project reported them as something else. '
                                      'Turned into a pass they count as failed: fix what failed, or the hook')
        if self.retried:
            _out['retried'] = [redact_text(_c.nodeid) for _c in self.retried][:SUMMARY_LIST_MAX]
            _out['retried_hint'] = 'these failed first and passed when run again: say so, a retry hides what is unstable'
        _swallowed = [(_c, _s) for _c in self.cases for _s in _c.swallowed if not _s['accepted']]
        if _swallowed:
            _out['swallowed'] = [redact_text('{}: {}'.format(_c.nodeid, _s['claim']))[:SUMMARY_MESSAGE_CHARS]
                                 for _c, _s in _swallowed][:SUMMARY_LIST_MAX]
            _out['swallowed_hint'] = ('asserted, did not hold, and the case passed: an `except` or a hook took the failure. '
                                      'Nothing was judged there')
        if self.judgement_changes:
            _out['judgements_weakened'] = bool(self.weakened)
            _out['judgement_changes'] = [
                _c['line'] for _c in (self.weakened or self.judgement_changes)][:SUMMARY_LIST_MAX]
            if self.weakened:
                _out['judgement_hint'] = (
                    'judgements got weaker than the baseline ({}). If that is '
                    'intended, a person should review it and accept it with '
                    '`ipandora run --update-baseline`; otherwise restore '
                    'them.'.format(self.baseline))
        if self.against_baseline.get('newly_failing'):
            # what an agent most needs to know: which of these it just broke
            _out['newly_failing'] = self.against_baseline['newly_failing'][:SUMMARY_LIST_MAX]
            _out['newly_failing_hint'] = (
                'these passed in the committed baseline and fail now')
        if self.against_baseline.get('no_passing_record'):
            # the terminal marks these (CR42); an agent on MCP saw only the ones it broke
            _out['no_passing_record'] = self.against_baseline['no_passing_record'][:SUMMARY_LIST_MAX]
            _out['no_passing_record_hint'] = (
                'the committed baseline never saw these pass -- most likely cases just written. '
                'Triage cannot see a wrong expectation: check it against the requirement, not '
                'against what the system returned')
        if self.failures and not self.baseline:
            _out['no_baseline_hint'] = (
                'no judgement baseline to tell which of these ever passed. Triage cannot see a wrong expectation: '
                'for a case just written, check it against the requirement, not against what the system returned')
        _left = sorted(((_c, _m) for _c in self.cases for _m in _c.unasserted), key=lambda _p: bool(_p[1].get('ok')))
        if _left:
            _out['unasserted'] = [
                redact_text('{} [{}] {}{}'.format(_m.get('at') or _c.nodeid, 'holds' if _m.get('ok') else 'does NOT hold',
                                                  _m.get('claim', ''),
                                                  ' | ' + _m['expr'] if _m.get('expr') else ''))[:SUMMARY_MESSAGE_CHARS]
                for _c, _m in _left][:SUMMARY_LIST_MAX]
            _out['unasserted_hint'] = (
                'the case made these judgements and never asserted them, so they decided nothing -- '
                'pass them to assert_all(), or drop the line')
        if self.left_out:
            _asked = [_e for _e in self.left_out if _e['origin'] == COMMAND]
            if _asked:
                _out['not_selected'] = count(_asked)
            if len(_asked) < len(self.left_out):
                _out['left_out'] = [
                    {'by': redact_text(_e['by'])[:SUMMARY_MESSAGE_CHARS], 'where': _e['where'], 'count': _e['count'],
                     'what': 'cases' if _e['kind'] == CASE else 'test files', 'first': [redact_text(_c) for _c in _e['cases'][:3]]}
                    for _e in unasked(self.left_out)][:SUMMARY_LIST_MAX]
                _out['left_out_hint'] = ('these are there and did not run, and nobody asked for that on the command '
                                         'line: say so when you report this run, and do not call the suite green')
        if self.unfinished:
            _out['unfinished'] = redact_text(self.unfinished.get('why', ''))[:SUMMARY_MESSAGE_CHARS]
            _out['not_run'] = self.unfinished.get('not_run', 0)
            _out['unfinished_hint'] = 'the run stopped before its last case: what did not run is neither passed nor failed'
        if self.collect_error:
            _out['collect_error'] = redact_text(self.collect_error)[:SUMMARY_MESSAGE_CHARS]
            return _out
        if self.failures:
            _out['failures'] = [
                {'case': redact_text(_c.name),
                 'nodeid': redact_text(_c.nodeid),
                 'outcome': _c.outcome,
                 'message': redact_text(_c.message)[:SUMMARY_MESSAGE_CHARS]}
                for _c in self.failures]
            _out['detail_hint'] = (
                'call explain_failure("{}") for the full context'.format(self.run_id))
        return _out

    def to_dict(self) -> Dict[str, Any]:
        """Everything, including full tracebacks. For the run store, not agents."""
        return {
            'run_id': self.run_id,
            'selector': self.selector,
            'env': self.env,
            'duration': self.duration,
            'exit_code': self.exit_code,
            'collect_error': self.collect_error,
            'deselected': list(self.deselected),
            'narrowed': self.narrowed,
            'coverage': list(self.coverage),
            'baseline': self.baseline,
            'judgement_changes': list(self.judgement_changes),
            'against_baseline': dict(self.against_baseline),
            'unfinished': dict(self.unfinished),
            'left_out': [dict(_e) for _e in self.left_out],
            'scope': list(self.scope),
            'totals': {'total': self.total, 'passed': self.passed,
                       'failed': self.failed, 'skipped': self.skipped,
                       'error': self.errors},
            'cases': [_c.to_dict() for _c in self.cases],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'RunResult':
        return cls(
            run_id=data.get('run_id', ''),
            selector=data.get('selector', ''),
            env=data.get('env', ''),
            duration=data.get('duration', 0.0),
            exit_code=data.get('exit_code', 0),
            collect_error=data.get('collect_error', ''),
            deselected=list(data.get('deselected', []) or []),
            narrowed=bool(data.get('narrowed', False)),
            coverage=list(data.get('coverage', []) or []),
            baseline=data.get('baseline', ''),
            judgement_changes=list(data.get('judgement_changes', []) or []),
            against_baseline=dict(data.get('against_baseline', {}) or {}),
            unfinished=dict(data.get('unfinished', {}) or {}),
            left_out=list(data.get('left_out', []) or []),
            scope=list(data.get('scope', []) or []),
            cases=[CaseResult(**_c) for _c in data.get('cases', [])])
