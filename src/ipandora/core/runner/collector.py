# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : collector.py
@Time  : 2026-08-01
"""
import os
import textwrap
from typing import Dict, List

import pytest

from ipandora.core.assertion import made
from ipandora.core.runner import left_out, plugin, selection
from ipandora.core.runner.progress import NO_RESULT
from ipandora.core.runner.result import CaseResult, ERROR, FAILED, PASSED, SKIPPED

# Kept importable from here: they moved to plugin.py, which is where a case
# actually runs.
OPAQUE_ITEMS = plugin.OPAQUE_ITEMS

ARTIFACT_PREFIX = 'playwright_'
"""pytest-playwright's user_properties keys: playwright_screenshot, _trace, _video."""


def skip_reason(report) -> str:
    """
    The message from a skip.

    pytest reports a skip as the tuple (file, lineno, 'Skipped: <message>').
    The file and line point at whatever called skip() -- for require() that is
    always the same line inside the assertion collector, which tells a reader
    nothing. Only the message is worth keeping.
    """
    _raw = getattr(report, 'longrepr', None)
    _message = ''
    if isinstance(_raw, tuple) and len(_raw) == 3:
        _message = str(_raw[2])
    else:
        _message = str(_raw or '')
    return _message.split('Skipped: ', 1)[-1].strip()


def short_reason(report) -> str:
    """
    A one-or-few-line reason from a pytest report.

    pytest's longreprtext is the whole traceback. What a reader (or an agent)
    needs first is the assertion message, which sits at the end -- and for
    assert_all that message is already structured, listing every failed check.
    """
    _text = getattr(report, 'longreprtext', '') or str(getattr(report, 'longrepr', ''))
    if not _text:
        return ''

    _lines = [_l for _l in _text.splitlines() if _l.strip()]
    if not _lines:
        return ''

    # pytest prefixes the assertion body with 'E   ' and indents it to line up
    # under the source. That indentation is noise once the source is gone.
    _error_lines = [_l[1:] for _l in _lines if _l.startswith('E ')]
    if not _error_lines:
        # raised by the plugin with no traceback: from its first line on, all of it is the message.
        # Not always the report's first line: xdist puts the worker's above it
        _made = next((_i for _i, _l in enumerate(_lines) if _l.startswith(made.HEADER)), None)
        return '\n'.join(_lines[_made:]) if _made is not None else _lines[-1].strip()

    return textwrap.dedent('\n'.join(_error_lines)).strip()


class ResultCollector:
    """
    The main-process half of the runner: turns reports into CaseResult objects.

    This is why the runner can be called as a library: pytest hands us
    structured reports, so nothing has to shell out and scrape stdout.

    It reads reports and nothing else. What a case judged, requested and
    declared is recorded where the case runs -- plugin.py, in every xdist
    worker -- and arrives here inside the teardown report. Reading the case
    directly would work serially and see nothing in parallel, which is the
    bug this split exists to remove.
    """

    def __init__(self):
        self.cases = {}  # type: Dict[str, CaseResult]
        self._order = []  # type: List[str]
        self._index = {}  # type: Dict[str, int]
        self.collect_errors = []  # type: List[str]
        self._coverage = {}  # type: Dict[str, tuple]
        self.deselected = []  # type: List[str]
        self._called = set()
        self._raised = {}  # type: Dict[str, dict]
        self._known = set()
        self.given = ()
        """The arguments of the command line, without the framework's own: set by run()."""
        self.given_env = selection.environment()
        self._noted = []  # type: List[list]
        self._resolved = (-1, [])
        self._config = None
        self.rootdir = ''
        self.root_for_imports = ''
        """The same, and known already when a conftest.py could not be imported."""
        self.collected = []  # type: List[str]
        """Every case that was to run, in collection order: one with no result did not run (progress.py)."""
        self.stopped = ''
        """Why pytest stopped before the last case, in its words. Empty when it did not."""

    def _slot(self, nodeid: str) -> CaseResult:
        if nodeid not in self.cases:
            self.cases[nodeid] = CaseResult(nodeid=nodeid, outcome=PASSED)
            self._order.append(nodeid)
        return self.cases[nodeid]

    @pytest.hookimpl(tryfirst=True)
    def pytest_load_initial_conftests(self, early_config):
        # before they are imported: when one of them fails there is no pytest_configure, and what it had imported by
        # then stayed in this process, for every run after it (api._forget_project_modules)
        self.root_for_imports = str(getattr(early_config, 'rootpath', '') or '')

    def pytest_configure(self, config):
        self.rootdir = str(getattr(config, 'rootpath', '') or '')
        self._config = config
        # xdist runs collection, and so deselection, in the workers and does
        # not forward pytest_deselected. Each worker reports what it removed
        # when it shuts down; the hook for that only exists when xdist does,
        # so the implementation is marked optional. (Testing for the hook with
        # hasattr(config.hook, ...) stopped working in pytest 9.2, which
        # answers yes for any name: without xdist installed, every run then
        # died with "unknown hook 'pytest_testnodedown'".)
        config.pluginmanager.register(_WorkerOutput(self))

    # -- what the case itself sent --------------------------------------------

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_logreport(self, report):
        _case = self._slot(report.nodeid)
        self._take_evidence(_case, report)
        _case.duration += getattr(report, 'duration', 0.0) or 0.0

        if report.when == 'call':
            self._called.add(report.nodeid)
            if report.outcome == FAILED:
                _case.outcome = FAILED
            elif report.outcome == SKIPPED:
                _case.outcome = SKIPPED
            # a passed call leaves the default, so a later teardown error can
            # still mark the case
        elif report.outcome == FAILED:
            # setup or teardown blew up: that is an error, not a test failure
            _case.outcome = ERROR
        elif report.when == 'setup' and report.outcome == SKIPPED:
            _case.outcome = SKIPPED

        if report.outcome == FAILED:
            _case.detail = getattr(report, 'longreprtext', '') or _case.detail
            _case.message = short_reason(report) or _case.message
        elif report.outcome == SKIPPED and not _case.message:
            _case.message = skip_reason(report)

        # pytest reports a failure that was expected as a skip: but it ran, and what it judged did not hold
        _expected = getattr(report, 'wasxfail', None)
        if _expected is not None:
            _case.xfail = str(_expected).replace('reason: ', '', 1).strip() or '没有写理由'
            if report.outcome == SKIPPED:
                _case.message = '预期失败（xfail）：{}'.format(_case.xfail)

    def settle(self, case: CaseResult) -> None:
        """
        What the case comes to, once all of its reports are here: a plugin that runs it again sends those of every go.

        Setup passed and then nothing: the process died, or the run was interrupted, before the test body
        reported. The default outcome is PASSED so that a later teardown error can still mark a passed case;
        left alone, a case that never ran would count as a pass.

        A case that failed has failed, whatever a hook made of its report (plugin._note_raised). Turned into a
        pass it is red; into a skip it stays one -- "no environment here" is often written that way -- and is said.
        """
        _raised = self._raised.pop(case.nodeid, None)
        if case.outcome == PASSED and case.nodeid not in self._called:
            case.outcome, case.message = ERROR, case.message or NO_RESULT
        if case.outcome in (FAILED, ERROR) or _raised:
            case.swallowed = []                     # it was heard: here, or by what follows
            if _raised:
                case.raised = _raised['what'].get('call') or next(iter(_raised['what'].values()))
        if not _raised or case.outcome in (FAILED, ERROR):
            return
        if case.outcome == SKIPPED:
            if not (_raised['expected'] and case.xfail):
                case.overruled = {'into': SKIPPED, 'by': _raised['by'], 'raised': '\n'.join(_raised['what'].values())}
                case.xfail, case.message = '', '失败了，被钩子改成跳过：{}'.format(case.overruled['raised'])
            return
        case.outcome = FAILED if 'call' in _raised['what'] else ERROR
        case.overruled = {'into': PASSED, 'by': _raised['by'], 'raised': '\n'.join(_raised['what'].values())}
        # with the message, for whoever reads only that: JUnit, explain(). pytest's own lines say "passed"
        case.message = '{}\n（钩子把这次失败改成了通过，按失败算：{}）'.format(case.overruled['raised'], _raised['by'] or '不知道是哪个')

    def _take_evidence(self, case: CaseResult, report):
        """
        Move the plugin's entry out of the report into the case.

        Out, not just read: tryfirst puts this ahead of pytest's own junitxml,
        which writes every user_properties entry as an XML property -- a
        user's `--junitxml` would otherwise carry every request body of the
        run. Their own record_property entries are left alone.
        """
        _props = getattr(report, 'user_properties', None) or []
        # pytest-playwright's screenshots and traces arrive the same way, on
        # the teardown report, relative to the directory pytest started in
        for _k, _v in _props:
            if isinstance(_k, str) and _k.startswith(ARTIFACT_PREFIX):
                _entry = {'kind': _k[len(ARTIFACT_PREFIX):], 'path': os.path.abspath(str(_v))}
                if _entry not in case.artifacts:
                    case.artifacts.append(_entry)
        _ours = [_v for _k, _v in _props if _k == plugin.KEY]
        if not _ours:
            return
        report.user_properties = [(_k, _v) for _k, _v in _props if _k != plugin.KEY]
        for _payload in _ours:
            # extend rather than assign: a case that somehow files evidence
            # twice should accumulate it, and this collector is per-run so
            # nothing older can be here
            case.checks.extend(_payload.get('checks') or [])
            case.exchanges.extend(_payload.get('exchanges') or [])
            case.locators.update(_payload.get('locators') or {})
            case.locator_failures.extend(_payload.get('locator_failures') or [])
            case.faults.extend(_payload.get('faults') or [])
            case.app_events.extend(_payload.get('app_events') or [])
            case.perf.extend(_payload.get('perf') or [])
            case.unasserted.extend(_payload.get('unasserted') or [])
            case.swallowed = [{'claim': _c, 'accepted': False} for _c in _payload.get('swallowed') or []]
            case.retried = int(_payload.get('retried') or 0)
            self._raised.pop(case.nodeid, None)         # of a go before this one
            if _payload.get('raised'):
                self._raised[case.nodeid] = {'what': _payload['raised'], 'by': _payload.get('hooks') or '',
                                             'expected': bool(_payload.get('raised_expected'))}
            if _payload.get('trace_id'):
                case.trace_id = _payload['trace_id']
            for _artifact in _payload.get('artifacts') or []:
                if _artifact not in case.artifacts:
                    case.artifacts.append(_artifact)
            case.judgeable = bool(_payload.get('judgeable', case.judgeable))
            if 'dims' in _payload:
                case.dims = dict(_payload['dims'])
            if 'flaky' in _payload:
                case.flaky = _payload['flaky']
            if 'title' in _payload:
                case.title = _payload['title']
            if 'index' in _payload:
                self._index[case.nodeid] = _payload['index']
            _coverage = _payload.get('coverage')
            if _coverage:
                # one entry per module, placed at the first of its cases in
                # collection order -- not at whichever worker reported first
                _module = _coverage.get('module')
                _at = _payload.get('index', len(self._index) + len(self._coverage) + 10 ** 9)
                if _module not in self._coverage or _at < self._coverage[_module][0]:
                    self._coverage[_module] = (_at, list(_coverage.get('axes') or []))

    # -- what the run as a whole reports --------------------------------------

    def pytest_deselected(self, items):
        """
        Remember what --exclude-flaky removed.

        Without this the excluded cases vanish from the run entirely -- and a
        flaky marker nobody is reminded of is a failure that has been parked.
        They are deselected, not forgotten.

        Only those: what `-k` or the user's own `-m` leaves out is outside the
        run, not excluded from it (plugin.pytest_collection_modifyitems), and
        is in `left_out`.
        """
        self.add_deselected(_i.nodeid for _i in items or () if plugin.excluded(_i))

    def add_deselected(self, nodeids):
        for _nodeid in nodeids:
            if _nodeid not in self.deselected:
                self.deselected.append(_nodeid)

    def add_left_out(self, noted):
        self._noted.extend(noted)

    @property
    def left_out(self) -> List[Dict]:
        """What was not run besides, and who left it out: RunResult.left_out."""
        if self._config is None:
            return []
        _noted = selection.noted(self._config) + self._noted
        _size = sum(len(_n[-1]) for _n in _noted)
        if _size != self._resolved[0]:
            self._resolved = (_size, selection.resolve(self._config, _noted, self.given, self.given_env))
        _out = list(self._resolved[1])
        if self.deselected:
            _out.append(left_out.entry(left_out.EXCLUDE_FLAKY, '', left_out.COMMAND, left_out.CASE, self.deselected))
        return _out

    @property
    def narrowed(self) -> bool:
        return self._config is not None and selection.chosen(self._config, self.left_out, self.given, self.given_env)

    @property
    def scope(self) -> List[str]:
        return selection.scope(self._config, self.given) if self._config is not None else []

    def pytest_collection_finish(self, session):
        if not session.config.getoption('collectonly', False):
            self.add_collected(_i.nodeid for _i in session.items)

    def add_collected(self, nodeids):
        _new = [_n for _n in nodeids if _n not in self._known]
        self._known.update(_new)
        self.collected.extend(_new)

    def pytest_keyboard_interrupt(self, excinfo):
        self.stopped = str(excinfo.value) or excinfo.typename

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(self, session):
        self.stopped = self.stopped or str(session.shouldfail or session.shouldstop or '')

    def pytest_collectreport(self, report):
        if report.outcome == FAILED:
            _text = getattr(report, 'longreprtext', '') or str(report.longrepr)
            # every xdist worker collects the whole suite and may report the
            # same broken module
            if _text not in self.collect_errors:
                self.collect_errors.append(_text)
        elif report.outcome == SKIPPED:
            # skipped at the top of the file: none of its cases is anywhere in the run
            self.add_left_out([[left_out.SKIP, skip_reason(report), '', left_out.FILE, [report.nodeid]]])

    @property
    def coverage(self) -> List[Dict]:
        """Each module's COVERAGE axes, in collection order."""
        return [_axis for _at, _axes in sorted(self._coverage.values(), key=lambda v: v[0])
                for _axis in _axes]

    def results(self) -> List[CaseResult]:
        """
        In collection order, whatever order they finished in.

        Serially the two are the same. In parallel, arrival order depends on
        which worker was faster, and the report, the JSON and the judgement
        inventory would differ between two runs of the same suite for no
        reason. A case with no index -- its worker died before it could send
        one -- goes last, in arrival order.
        """
        _arrival = {_n: _i for _i, _n in enumerate(self._order)}
        _late = len(_arrival) + max(self._index.values(), default=0) + 1
        for _case in self.cases.values():
            self.settle(_case)
        return [self.cases[_n] for _n in sorted(
            self._order, key=lambda n: (self._index.get(n, _late + _arrival[n])))]


class _WorkerOutput:
    """What xdist workers report on shutdown. Its hook exists only with xdist."""

    def __init__(self, collector: ResultCollector):
        self._collector = collector

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_node_collection_finished(self, node, ids):
        self._collector.add_collected(ids)

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node, error):
        _output = getattr(node, 'workeroutput', None) or {}
        self._collector.add_deselected(_output.get(plugin.DESELECTED_KEY) or ())
        self._collector.add_left_out(_output.get(plugin.LEFT_OUT_KEY) or ())
