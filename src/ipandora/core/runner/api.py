# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : api.py
@Time  : 2026-08-01
"""
import importlib.util
import io
import os
import re
import sys
import time
from contextlib import redirect_stderr, redirect_stdout
from typing import List, Optional, Sequence, Union

from ipandora.core.runner import plugin as _plugin
from ipandora.core.runner.collector import ResultCollector
from ipandora.core.runner.result import RunResult
from ipandora.core.runner import bytecode, inventory, progress, store
from ipandora.core.schedule import config as _config
from ipandora.core.schedule.runtime import Runtime
from ipandora.core.triage import hooks, triage
from ipandora.utils import journal
from ipandora.utils.log import logger

# Quiet, and no cache writes -- the caller gets structure from the collector,
# not from stdout.
#
# --import-mode=importlib matters for a library entry point. Under the default
# 'prepend' mode pytest keys imported test modules by basename in sys.modules,
# so a second in-process run over a different directory containing, say,
# another test_api.py aborts collection with "import file mismatch". Since
# run() is meant to be called repeatedly in one process (that is the whole
# point of not shelling out), the default mode is unusable here.
#
# enable_assertion_pass_hook makes pytest report every plain `assert` that
# held, which is how a suite written with bare asserts still gets a judgement
# inventory. See _bytecode_cache() for the catch.
#
# `-p ipandora.core.runner.plugin` loads the half of the runner that records
# judgements and evidence. As a -p argument it reaches every xdist worker; see
# plugin.py for why a plugin object would not.
#
# Every option the runner adds is written with its value attached (`-pNAME`,
# `--opt=value`). pytest takes each argument that does not start with `-` for
# a possible path when it decides the rootdir, and an existing one joins the
# common ancestor: `--output /root/.ipandora/artifacts/run-...` made the rootdir
# `/` whenever that folder already existed, so the same case was named
# `tmp/x/test_a.py::test_ok` in one run and `x/test_a.py::test_ok` in the
# next -- serial and parallel disagreed, and the judgement baseline, keyed by
# those names, saw a case vanish and a new one appear.
BASE_ARGS = ('-q', '--no-header', '-pno:cacheprovider', '--import-mode=importlib',
             '--override-ini=enable_assertion_pass_hook=true', '-pipandora.core.runner.plugin')

EXITED = '有代码调用了 sys.exit({!r})，pytest 没有收尾：多半在 conftest.py 里，不在用例里'

# pytest exit codes that mean the run did not happen properly. 0 (all passed)
# and 1 (tests failed) are the two where the case results tell the story;
# for the rest there is nothing to report per-case, so the run must not read
# as ok just because no failures were recorded.
EXIT_CODE_REASONS = {
    2: 'the run was interrupted',
    3: 'pytest hit an internal error',
    4: 'pytest usage error -- check the selector',
    5: 'no tests were collected',
}


def new_run_id() -> str:
    from ipandora.utils.ids import new_id
    return new_id('run')


def _apply_env(env: str):
    """
    Overlay this env's yaml onto Runtime.settings for one run.

    Returns (settings before, file loaded or ''). The caller restores the
    first when the run ends -- see run(). Without that restore the overlay
    stayed in place for the life of the process: in the MCP server, which
    calls run() repeatedly, a run with `env=staging` followed by `env=prod`
    (no prod.yaml) or `env=''` still ran with staging's settings.
    """
    _before = Runtime.settings
    _file = _config.find_env_file(env)
    if _file:
        Runtime.settings = _config.deep_merge(_before, _config.read_yaml(_file))
        # config values memoise on first read, so previously-read ones would
        # keep the old environment's value without this
        Runtime.reset()
    return _before, _file


def _forget_project_modules(before: set, rootdir: str) -> None:
    """
    Drop the modules this run imported from the project under test.

    Only files under pytest's rootdir, and never the framework, the standard
    library or anything installed: those are shared with the caller, and
    re-importing them would split class identities -- a Check from before and
    a Check from after would no longer be the same type.
    """
    if not rootdir:
        return
    import pytest
    import ipandora
    _root = os.path.abspath(rootdir) + os.sep
    _shared = [os.path.abspath(_p) + os.sep for _p in (
        os.path.dirname(ipandora.__file__), os.path.dirname(pytest.__file__),
        sys.prefix, sys.base_prefix)]

    def _of_the_project(name: str) -> bool:
        _module = sys.modules.get(name)
        # a directory without an __init__.py has no file, and is where its modules are looked for the next time. One
        # shared with an installed package -- a company's namespace -- is not the project's to drop
        _paths = [getattr(_module, '__file__', None)] if getattr(_module, '__file__', None) \
            else list(getattr(_module, '__path__', None) or ())
        return bool(_paths) and all(
            os.path.abspath(_p).startswith(_root) and 'site-packages' not in os.path.abspath(_p)
            and not any(os.path.abspath(_p).startswith(_s) for _s in _shared) for _p in _paths)

    # all of them found before the first is dropped: where a directory's modules are is asked of its parent
    for _name in [_n for _n in set(sys.modules) - before if _of_the_project(_n)]:
        sys.modules.pop(_name, None)


def _bytecode_cache() -> str:
    """
    Where rewritten test modules are cached during a run.

    The assertion-pass hook is compiled into the rewritten bytecode. pytest
    caches that bytecode in __pycache__ and reuses it without checking which
    options produced it, so a module first run by plain `pytest` keeps the
    hook-less version and its asserts silently go unrecorded -- every case
    would then read as unverified. Verified on pytest 9.2. A separate cache
    keeps the two from ever sharing a file.
    """
    _dir = os.environ.get('IPANDORA_PYCACHE_DIR') or os.path.join(
        os.path.dirname(store.runs_dir()), 'pycache')
    os.makedirs(_dir, exist_ok=True)
    return _dir


class MissingExtra(RuntimeError):
    """An option was asked for whose optional dependency is not installed."""


def _workers_args(workers) -> List[str]:
    """
    `-n` for pytest-xdist, or nothing for a serial run.

    Asking for workers without xdist installed is an error, not a quiet
    serial run: the caller asked for something specific, and a suite that
    takes four times as long without saying why is how a pipeline's timeout
    gets raised instead of the dependency installed.
    """
    if workers in (None, '', 0, 1, '0', '1'):
        return []
    _n = str(workers).strip().lower()
    if _n != 'auto' and not (_n.isdigit() and int(_n) > 1):
        raise ValueError('workers must be a number or "auto", got {!r}'.format(workers))
    if importlib.util.find_spec('xdist') is None:
        raise MissingExtra('--workers needs pytest-xdist: pip install intellipandora[parallel]')
    return ['--numprocesses=' + _n]


def _timeout_args(timeout) -> List[str]:
    """
    `--timeout` for pytest-timeout. One case that hangs holds its worker for
    good, and in a parallel run nobody notices the run has quietly lost a
    worker until the job's own limit kills everything with no report at all.
    """
    if not timeout:
        return []
    _seconds = float(timeout)
    if _seconds <= 0:
        raise ValueError('timeout must be positive, got {!r}'.format(timeout))
    if importlib.util.find_spec('pytest_timeout') is None:
        raise MissingExtra('--timeout needs pytest-timeout: pip install intellipandora[parallel]')
    return ['--timeout={:g}'.format(_seconds)]


def _process_environment(env: str) -> dict:
    """
    What workers need to start the way this process already is.

    An xdist worker is a new interpreter: it inherits environment variables,
    not this process's state. Two things matter. The bytecode cache: without
    it a worker reuses a __pycache__ written by plain pytest, which has no
    assertion-pass hook compiled in, and every case reads as unverified again
    (plugin.pytest_load_initial_conftests applies it). And the env overlay,
    which run() applies to this process only (plugin._apply_worker_env).
    """
    from ipandora.core import web
    return {_plugin.PYCACHE_VAR: _bytecode_cache(), _plugin.ENV_VAR: env or '',
            web.MEMORY_VAR: web.memory_path()}


def _image_environment(run_id: str, update_goldens: bool) -> dict:
    """Where image verdicts put their files, and whether they rewrite goldens."""
    from ipandora.core import web
    from ipandora.core.assertion import visual
    return {visual.ARTIFACTS_VAR: web.artifacts_dir(run_id),
            visual.UPDATE_VAR: '1' if update_goldens else ''}


def run(selector: Union[str, Sequence[str]] = '', env: str = '', extra_args: Sequence[str] = (),
        persist: bool = True, quiet: bool = False, baseline: Optional[str] = None,
        workers=None, timeout: Optional[float] = None,
        update_goldens: bool = False, exclude_flaky: bool = False) -> RunResult:
    """
    Execute tests and return a structured result.

    This is the single execution entry point. The pytest CLI and the MCP
    `run_tests` tool both come through here rather than each growing their own
    logic -- and specifically, MCP does not shell out to pytest and scrape
    stdout, which loses structure and floods an agent's context.

    :param selector: what to run -- a path, a nodeid, or a `-k` expression.
                     Empty means the whole suite. Several paths or nodeids as a list.
    :param env:      environment name; overlays <env>.yaml for this run only,
                     found as described in core/schedule/config.py.
    :param extra_args: extra pytest arguments.
    :param persist:  archive the full run so explain_failure can retrieve it.
    :param quiet:    swallow pytest's own stdout/stderr. Required when the
                     caller is speaking a protocol over stdout -- an MCP stdio
                     server would otherwise interleave pytest's progress dots
                     into its JSON-RPC stream and break the connection.
    :param baseline: judgement inventory to compare against (inventory.py).
                     None uses conf/judgements.json when it exists; '' turns
                     the comparison off. Comparing never changes `ok` -- a
                     weaker pass is reported in `judgement_changes`, and
                     gating on it is the caller's decision.
    :param workers:  run in parallel with pytest-xdist: a number, or 'auto'
                     for one per CPU. None, 0 or 1 is serial. Results, the
                     judgement inventory and the report are the same either
                     way -- see plugin.py. Needs the `parallel` extra.
    :param timeout:  seconds a single case may take before it is failed, with
                     pytest-timeout. Needs the `parallel` extra.
    :param update_goldens: matches_golden() writes the current image as the
                     golden instead of comparing. `ipandora run --update-baseline`
                     sets it, so goldens and the judgement baseline move together.
    :param exclude_flaky: leave out cases marked flaky and name them in
                     `deselected`. Combines with any `-m` in extra_args.

    Note: pytest runs in-process. The project modules a run imports -- test
    files, conftest.py, the suite's own helpers -- are dropped from
    sys.modules when it ends, so the next run imports them afresh. Without
    that, a long-lived caller kept executing the first version of every test
    file: an agent editing a test through the MCP server and re-running it
    got the old result back. See _forget_project_modules.
    """
    try:
        import pytest
    except ImportError as exc:
        raise RuntimeError('pytest is required to run tests: {}'.format(exc))

    _targets = [selector] if isinstance(selector, str) else [str(_s) for _s in selector]
    if len(_targets) > 1 and not all(looks_like_path(_t) for _t in _targets):
        raise ValueError('several targets have to be paths or path::nodes; not one of these is: {}. A -k expression '
                         'is given alone'.format(', '.join(repr(_t) for _t in _targets if not looks_like_path(_t))))
    selector = ' '.join(_targets)           # as the report and the baseline name it
    _baseline = _read_baseline(baseline)    # before the run: the suite's own code can write to the file, or move it
    _run_id = new_run_id()
    # validated before anything is changed, so a bad option leaves no trace
    _args = _build_args(_targets, extra_args) + _workers_args(workers) + _timeout_args(timeout)
    if exclude_flaky:
        _args.append(_plugin.EXCLUDE_FLAKY_OPTION)
    _collector = ResultCollector()
    _collector.given = ['-k' + _t for _t in _targets if _t and not looks_like_path(_t)] + list(extra_args or ())
    _plugins, _journal = [_collector], journal.take()
    if _journal is not None:
        # after the collector: it writes down what that has made of the reports
        _plugins.append(progress.Progress(_journal, _collector))
    _sink = io.StringIO()
    _bytecode_before = None
    _modules_before = set(sys.modules)
    _env_name_before = getattr(Runtime.Option, 'env', '')
    _environ_before = {}
    _settings_before, _env_file = Runtime.settings, ''
    _start = time.perf_counter()
    from ipandora.core import web
    # Every change to this process from here on is inside the try, so an
    # error halfway through (a bad <env>.yaml, web settings that do not
    # parse) cannot leave the caller -- the MCP server, a test calling run()
    # -- with another run's settings, bytecode cache or environment.
    try:
        _settings_before, _env_file = _apply_env(env)
        # The same in this process as in a worker (plugin._apply_worker_env):
        # a case reading Runtime.Option.env saw '' serially and the env in
        # parallel when run() was called as a library.
        Runtime.Option.env = env or ''
        # after the env overlay: web.base_url is usually per environment
        _args += web.pytest_args(_args, web.artifacts_dir(_run_id))
        logger.info('run %s: pytest %s', _run_id, ' '.join(_args))
        _bytecode_before = bytecode.redirect(_bytecode_cache())
        _environ = dict(_process_environment(env), **_image_environment(_run_id, update_goldens))
        _environ_before = {_k: os.environ.get(_k) for _k in _environ}
        os.environ.update(_environ)
        if _journal is not None:
            _journal.write('run', run_id=_run_id, selector=selector, env=env or '', started=time.time(),
                           workers=bool(_workers_args(workers)))
        with web.nested_session():
            try:
                if quiet:
                    with redirect_stdout(_sink), redirect_stderr(_sink):
                        _exit = pytest.main(list(_args), plugins=_plugins)
                else:
                    _exit = pytest.main(list(_args), plugins=_plugins)
            except SystemExit as exc:
                # a conftest.py that calls sys.exit(0) while the run is set up or closed: it went past pytest,
                # and past the report, and the shell saw a success
                _exit, _collector.stopped = 3, EXITED.format(exc.code)
    finally:
        for _k, _v in _environ_before.items():
            if _v is None:
                os.environ.pop(_k, None)
            else:
                os.environ[_k] = _v
        if _bytecode_before is not None:
            bytecode.restore(_bytecode_before)
        _forget_project_modules(_modules_before, _collector.root_for_imports)
        _duration = time.perf_counter() - _start
        Runtime.Option.env = _env_name_before
        if _env_file:
            Runtime.settings = _settings_before
            Runtime.reset()

    _start_dir = _collector.rootdir or (
        os.path.dirname(os.path.abspath(_targets[0].split('::', 1)[0]))
        if selector and looks_like_path(_targets[0]) else os.getcwd())
    _collect_error = local_import_hint('\n'.join(_collector.collect_errors), _start_dir)
    _not_run, _unfinished = progress.left_out(_collector.collected, _collector.cases), {}
    if not _collect_error and _collector.collected and (_not_run or int(_exit) in (2, 3)):
        # stopped among the cases: they have results, and the ones after them have none
        _unfinished = progress.unfinished(_collector.stopped or EXIT_CODE_REASONS.get(int(_exit), ''), _not_run)
    if not _collect_error and not _unfinished and int(_exit) in EXIT_CODE_REASONS:
        # Asking to run something and having nothing run is a failed request,
        # not a clean run. Without this a typo'd selector or a missing file
        # reads as "everything passed".
        _reason = _collector.stopped or EXIT_CODE_REASONS[int(_exit)]
        _collect_error = ('{} (selector {!r})'.format(_reason, selector)
                          if selector else _reason)
        if int(_exit) in (3, 4):
            # a conftest.py that fails to import stops pytest before
            # collection: no collect report, only an exit code
            _said = _conftest_error(_sink.getvalue())
            _collect_error = local_import_hint(_said or _collect_error, _start_dir, probe=not _said)

    _result = RunResult(
        run_id=_run_id,
        selector=selector,
        env=env,
        duration=_duration,
        exit_code=int(_exit),
        cases=_collector.results(),
        coverage=list(_collector.coverage),
        deselected=list(_collector.deselected),
        narrowed=_collector.narrowed,
        collect_error=_collect_error,
        unfinished=_unfinished,
        left_out=_collector.left_out,
        scope=_collector.scope)

    _compare_with_baseline(_result, *_baseline)
    try:
        web.remember(_result)
    except OSError as exc:
        # locator memory is a convenience for the next run's triage; a full
        # disk or a read-only home must not turn a finished run into a crash
        logger.warning('could not save locator memory: %s', exc)

    if persist:
        store.save(_result)
    return _result


def _conftest_error(output: str) -> str:
    """
    Why a conftest.py could not be imported, of what pytest printed in a quiet run: whoever asked for one -- an agent
    on MCP -- read "check the selector", and nothing of the import that failed. '' when pytest said nothing of it.

    What was raised comes first: a summary keeps the beginning, and with a long path that was all it kept.
    """
    _at = output.find('ImportError while loading conftest')
    if _at < 0:
        return ''
    _said = output[_at:].strip()[:CONFTEST_ERROR_CHARS]
    _raised = re.findall(r'^E   (?=\S)(.+)$', _said, re.M)
    return '{}\n{}'.format(_raised[-1], _said) if _raised else _said


CONFTEST_ERROR_CHARS = 2000


def _read_baseline(baseline: Optional[str]) -> tuple:
    """(path, what is in it, why it cannot be read). ('', None, '') when there is none to compare with."""
    _path = os.path.abspath(inventory.default_path()) if baseline is None else baseline
    if not _path:
        return '', None, ''
    try:
        _base = inventory.load(_path)
    except (OSError, ValueError) as exc:
        logger.warning('judgement baseline %s unreadable: %s', _path, exc)
        return _path, None, str(exc)
    if _base is None and baseline:
        logger.warning('judgement baseline %s does not exist', _path)
    return _path if _base is not None else '', _base, ''


def _compare_with_baseline(result: RunResult, path: str, base: Optional[dict], unreadable: str) -> None:
    if not path:
        return
    result.baseline = path
    if unreadable:
        # an unreadable baseline must not pass for "nothing changed"
        result.judgement_changes = [inventory.Finding(
            inventory.CHANGED, '<baseline>', before=unreadable,
            note='基线文件无法读取').to_dict()]
        return
    _base = base
    inventory.mark_accepted(_base, result)
    result.judgement_changes = [_f.to_dict() for _f in inventory.compare(_base, result)]
    result.against_baseline = inventory.against(_base, result)


HINT_PREFIX = '提示：'


def _upwards(start: str, levels: int = 6):
    _dir = os.path.abspath(start)
    for _ in range(levels):
        if os.path.isdir(_dir):
            yield _dir
        _parent = os.path.dirname(_dir)
        if _parent == _dir:
            return
        _dir = _parent


def local_import_hint(error: str, rootdir: str, probe: bool = False) -> str:
    """
    "No module named 'apis'" when apis/ is right there in the project: say why.

    The runner imports test modules with --import-mode=importlib, which does
    not put the project root on sys.path, so a layered library (apis/,
    flows/, pages/ beside tests/) cannot be imported without
    `pythonpath = .` in pytest.ini. The bare error sends people looking for a
    missing install.
    """
    if not error or not rootdir:
        return error
    _missing = sorted({_m.split('.')[0] for _m in re.findall(r"No module named '([\w.]+)'", error)})
    if probe and not _missing:
        # no message to read: name the project's packages that cannot be imported
        import importlib.util
        _missing = sorted({_n for _d in _upwards(rootdir) for _n in os.listdir(_d)
                           if os.path.isfile(os.path.join(_d, _n, '__init__.py'))
                           and _n.isidentifier() and importlib.util.find_spec(_n) is None})
    # Without a pytest.ini, pytest's rootdir is the directory that was asked
    # for (tests/api), not the project: look upwards for the package.
    _local, _home = [], ''
    for _dir in _upwards(rootdir):
        _local = [_m for _m in _missing if os.path.isdir(os.path.join(_dir, _m))
                  or os.path.isfile(os.path.join(_dir, _m + '.py'))]
        if _local:
            _home = _dir
            break
    if not _local:
        return error
    return error + ('\n\n' + HINT_PREFIX + '{} 在项目目录 {} 里，但不在导入路径上。在这个目录的 '
                    'pytest.ini 里写上：\n[pytest]\npythonpath = .\n（ipandora init --layout full '
                    '生成的项目已经带上这一行）').format('、'.join(_local), _home)


def looks_like_path(selector: str) -> bool:
    """Whether a selector is meant as a file path rather than a -k expression."""
    _path_part = selector.split('::', 1)[0]
    return (os.sep in _path_part or '/' in _path_part
            or _path_part.endswith('.py') or os.path.exists(_path_part))


def _build_args(selector: Union[str, Sequence[str]], extra_args: Sequence[str]) -> List[str]:
    _args = list(BASE_ARGS)
    # `extra_args=None` is the natural way for a caller to say "none", and it
    # used to raise from inside pytest argument assembly rather than here.
    extra_args = extra_args or ()
    for _selector in [selector] if isinstance(selector, str) else selector:
        # A path (optionally with ::nodeid) is passed through; anything else
        # is a -k expression.
        if _selector:
            _args.append(_selector if looks_like_path(_selector) else '-k' + _selector)   # attached: see BASE_ARGS
    _args.extend(extra_args)
    return _args


def explain(run_id: str) -> Optional[dict]:
    """
    Full context for a past run: every failure with its traceback, plus
    triage.

    Deliberately a separate call. Summaries stay small so they can be read;
    this is where the detail lives when someone actually wants it.

    Triage classification is rule-based and always present. A natural-language
    root cause appears under `triage.analysis` only when LLM triage has been
    enabled -- see ipandora.ai.enable().
    """
    _result = store.load(run_id)
    if _result is None:
        return None

    _report = triage(_result)
    _report.analysis = hooks.analyze(_report, _result)

    # The run store keeps everything as it was; what leaves through here goes
    # to an agent, and from there usually to a model provider. Same masking
    # as the report.
    from ipandora.core.report.redact import redact, redact_text
    return {
        'run_id': _result.run_id,
        'selector': redact_text(_result.selector),
        'env': _result.env,
        'summary': _result.headline(),
        'collect_error': redact_text(_result.collect_error),
        'triage': redact(_report.to_dict()),
        'failures': [
            dict({'case': redact_text(_c.name), 'nodeid': redact_text(_c.nodeid), 'outcome': _c.outcome,
                  'duration': round(_c.duration, 3),
                  'message': redact_text(_c.message), 'detail': redact_text(_c.detail)},
                 **_pages(_c))
            for _c in _result.failures],
    }


PAGE_SHOWN = 6000
"""Characters of a page's accessibility snapshot explain() returns for a failure; the file has the rest."""


def _pages(case) -> dict:
    """
    {'pages': [...]} for a web case that failed: what was on each page it had
    open, as text (core/web.py). Nothing for a case without one, so the
    failures of an API suite are as they were.
    """
    from ipandora.core.report.redact import redact_text
    _out = []
    for _a in getattr(case, 'artifacts', None) or []:
        if _a.get('kind') != 'a11y-snapshot':
            continue
        _text = redact_text(str(_a.get('text') or ''))
        if len(_text) > PAGE_SHOWN:
            _text = _text[:PAGE_SHOWN].rsplit('\n', 1)[0] + '\n… (truncated; all of it is in the file)'
        _out.append({'url': redact_text(str(_a.get('group') or '')), 'snapshot': _text, 'file': _a.get('path', '')})
    return {'pages': _out} if _out else {}
