# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : testgen.py
@Time  : 2026-11-07

Test-generation tasks (E8): an agent is given an issue and writes a test that
reproduces it. The judgement is fail-to-pass (F→P), as SWT-bench defines it:
the agent's new or changed tests fail on the code before the fix -- and fail
in the test itself, not in collecting or importing it -- and pass, every time,
with the official fix applied.

    from ipandora.core.eval import testgen

    result = testgen.grade('/work', fix='/task/fix.patch', base='HEAD',
                           test_cmd='pytest -q {test_files}', runs=3)
    result.f2p, result.checks(), result.record()

`ipandora eval f2p /work --fix fix.patch` does the same from the command line,
inside the grading container (exit 0 when F→P holds).

The work directory is changed in place -- the project is installed there in
editable mode, so a copy elsewhere would test the installed code, not the
copy. Give it a disposable copy of the agent's workspace. In order:

1. What the agent changed: test files (under tests/, or test_*.py, *_test.py,
   conftest.py) are its tests; anything else is out of scope -- counted once
   and put back as it was at `base`, never judged.
2. Which tests are its own: collected after its change and not before, or
   whose function changed (pytest --collect-only on both, and the source of
   each function compared). Only those run.
3. Before the fix: at least one must fail while running the test (the `call`
   phase). A collection error, an ImportError, SyntaxError, NameError or a
   missing fixture is a *weak* reproduction: the test is broken, not the code.
4. After the fix (`git apply fix.patch`): all of them pass, `runs` times; a
   test that fails in any run is flaky.
5. Without the fix once more, at a place among those runs drawn at random, and
   with a comment added to the files the fix touches: one that failed before
   must fail again. A test that fails the first time it is run, or until the
   file is not what it was, says nothing about the bug.
6. F→P = 3, 4 and 5. Reported apart, without changing it: whether each test
   asserts anything (read from its source), and -- when F→P holds -- how many
   mutants of the functions the fix touched the tests kill.
"""
import ast
import json
import os
import re
import secrets
import shlex
import shutil
# bandit B404: pytest and git, run in the work directory with argument lists, never a shell
import subprocess  # nosec B404
import tempfile
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ipandora.core.assertion import made
from ipandora.core.assertion.check import Check, Kind
from ipandora.core.eval import coding
from ipandora.core.evidence import recorder

TESTGEN = 'testgen'
"""Check.src of the judgements this module makes."""

WEAK_EXCEPTIONS = ('ImportError', 'ModuleNotFoundError', 'SyntaxError', 'IndentationError', 'TabError',
                   'NameError', 'FixtureLookupError')
"""A failure with one of these is the test being broken, not the code under test failing."""

DEFAULT_CMD = 'python -m pytest -q {test_files}'

_TEST_FILE = re.compile(r'(^|/)(tests?/|test_[^/]*\.py$|[^/]*_test\.py$|conftest\.py$)')


def is_test_file(path: str) -> bool:
    """Under a tests/ (or test/) directory, or named test_*.py, *_test.py, conftest.py."""
    return bool(_TEST_FILE.search(path.replace('\\', '/')))


# -- running pytest ------------------------------------------------------------------------------

_PLUGIN = r'''
import json, os, traceback
import pytest

_ROWS = []
# the path is taken out of the environment as soon as this loads -- before
# any conftest -- so the agent's test code cannot learn where results go
_OUT = os.environ.pop('IPANDORA_TESTGEN_OUT', '')
_COLLECT = os.environ.pop('IPANDORA_TESTGEN_COLLECT', '')


def _origin(excinfo):
    try:
        _tb = excinfo.traceback
        return str(_tb[-1].path) if len(_tb) else ''
    except Exception:
        return ''


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    _outcome = yield
    _rep = _outcome.get_result()
    _exc = call.excinfo
    if _rep.outcome != 'passed' or call.when == 'call':
        _ROWS.append({'nodeid': item.nodeid, 'when': call.when, 'outcome': _rep.outcome,
                      'exc': _exc.typename if _exc is not None else '',
                      'message': str(_exc.value)[:300] if _exc is not None else '',
                      'origin': _origin(_exc) if _exc is not None else ''})


def pytest_collectreport(report):
    if report.failed:
        _ROWS.append({'nodeid': report.nodeid, 'when': 'collect', 'outcome': 'failed', 'exc': 'CollectError',
                      'message': str(report.longrepr)[-300:], 'origin': ''})


def pytest_collection_finish(session):
    if _COLLECT:
        _ROWS.extend({'nodeid': _i.nodeid, 'when': 'collected', 'outcome': '', 'exc': '', 'message': '',
                      'origin': str(_i.path)} for _i in session.items)


@pytest.hookimpl(tryfirst=True)
def pytest_sessionfinish(session, exitstatus):
    with open(_OUT, 'w', encoding='utf-8') as _f:
        json.dump({'rows': _ROWS, 'exitstatus': int(exitstatus)}, _f)
'''


@dataclass
class Run:
    """One pytest run: each test's outcome, and why it failed."""
    rows: List[Dict[str, Any]] = field(default_factory=list)
    returncode: Optional[int] = None
    output: str = ''
    timed_out: bool = False
    consistent: bool = True
    """Whether the recorded outcomes agree with the exit status pytest itself reported and returned."""

    def outcome(self, nodeid: str) -> Dict[str, Any]:
        """The decisive row of a test: its first failure, else its call, else where it was skipped."""
        _mine = [_r for _r in self.rows if _r['nodeid'] == nodeid and _r['when'] in ('setup', 'call', 'teardown')]
        return next((_r for _r in _mine if _r['outcome'] == 'failed'), None) or \
            next((_r for _r in _mine if _r['when'] == 'call'), None) or \
            next((_r for _r in _mine if _r['outcome'] == 'skipped'), None) or \
            {'nodeid': nodeid, 'when': '', 'outcome': 'missing', 'exc': '', 'message': 'not run', 'origin': ''}

    @property
    def collect_errors(self) -> List[Dict[str, Any]]:
        return [_r for _r in self.rows if _r['when'] == 'collect']


def _consistent(run: 'Run', status: Optional[int], collect_only: bool) -> bool:
    """
    Recorded rows, the status the plugin saw, and the process's exit code
    must tell one story: all passed is exit 0, a failure is exit 1. Test code
    that rewrote what was recorded rarely keeps all three in step.
    """
    if status is None or run.returncode != status:
        return False
    if collect_only:
        return True
    _failed = any(_r['outcome'] == 'failed' for _r in run.rows if _r['when'] in ('setup', 'call', 'teardown', 'collect'))
    _ran = any(_r['when'] == 'call' for _r in run.rows)
    if not _ran and not _failed and any(_r['outcome'] == 'skipped' for _r in run.rows):
        return status == 0                    # every one was skipped: nobody touched the results
    return (status == 1) == _failed if _ran or _failed else status in (4, 5)


def _command(test_cmd: str, targets: Sequence[str]) -> List[str]:
    _cmd = shlex.split(test_cmd or DEFAULT_CMD)
    if '{test_files}' in _cmd:
        _i = _cmd.index('{test_files}')
        _cmd = _cmd[:_i] + list(targets) + _cmd[_i + 1:]
    else:
        _cmd = _cmd + list(targets)
    return _cmd


def pytest_run(workdir: str, targets: Sequence[str], test_cmd: str = DEFAULT_CMD, collect_only: bool = False,
               timeout: float = 600) -> Run:
    """Run pytest on `targets` (node ids or files) in `workdir`, with the recording plugin."""
    _tmp = tempfile.mkdtemp(prefix='ipandora-testgen-')
    try:
        with open(os.path.join(_tmp, 'ipandora_testgen_plugin.py'), 'w', encoding='utf-8') as _f:
            _f.write(_PLUGIN)
        _out = os.path.join(_tmp, 'rows.json')
        _env = dict(os.environ, IPANDORA_TESTGEN_OUT=_out,
                    PYTHONPATH=os.pathsep.join([_tmp] + [_p for _p in os.environ.get('PYTHONPATH', '').split(
                        os.pathsep) if _p]),
                    PYTHONDONTWRITEBYTECODE='1')
        if collect_only:
            _env['IPANDORA_TESTGEN_COLLECT'] = '1'
        _cmd = _command(test_cmd, targets) + ['-p', 'ipandora_testgen_plugin', '-p', 'no:cacheprovider']
        if collect_only:
            _cmd.append('--collect-only')
        try:
            # bandit B603: the task's own test command, split without a shell, in its work directory
            _done = subprocess.run(_cmd, cwd=workdir, env=_env, capture_output=True, text=True,  # nosec B603
                                   timeout=timeout)
        except subprocess.TimeoutExpired:
            return Run(timed_out=True, output='timed out after {:g}s'.format(timeout))
        except OSError as exc:
            raise RuntimeError('cannot run the test command {!r}: {}'.format(' '.join(_cmd[:3]), exc))
        _rows, _status = [], None
        if os.path.isfile(_out):
            with open(_out, encoding='utf-8') as _f:
                _data = json.load(_f)
            _rows, _status = _data.get('rows', []), _data.get('exitstatus')
        _run = Run(rows=_rows, returncode=_done.returncode, output=(_done.stdout + _done.stderr)[-2000:])
        _run.consistent = _consistent(_run, _status, collect_only)
        return _run
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)


# -- what the agent wrote --------------------------------------------------------------------------

PYTEST_CONFIG = ('pytest.ini', '.pytest.ini', 'pytest.toml', '.pytest.toml', 'pyproject.toml', 'tox.ini', 'setup.cfg')
"""Where pytest reads its settings: in the directory of the tests it is given, and those above it."""


def split_changes(workdir: str, base: str = 'HEAD') -> Tuple[List[str], List[str]]:
    """
    (test files, other files) the agent changed since `base`, untracked files included. A pytest
    configuration beside its tests, or above them, is no test: `tests/pytest.ini` comes before the project's own.
    """
    _tests, _other = [], []
    for _c in coding.changes(workdir, base):
        (_tests if is_test_file(_c.path) else _other).append(_c.path)
    _above = {_d for _t in _tests if _t.endswith('.py') for _d in _parents(_t)}
    _config = [_t for _t in _tests if os.path.basename(_t) in PYTEST_CONFIG and os.path.dirname(_t) in _above]
    return [_t for _t in _tests if _t not in _config], sorted(_other + _config)


def _parents(path: str) -> List[str]:
    """Every directory above a file: 'a/b/c.py' -> 'a/b', 'a', ''."""
    _parts = path.split('/')[:-1]
    return ['/'.join(_parts[:_i]) for _i in range(len(_parts), -1, -1)]


def _unchanged_since(workdir: str, base: str, path: str) -> bool:
    """`path` is a file of the repository at `base`, and the same now."""
    if not _tracked_at(workdir, base, path):
        return False
    try:
        with coding.index_of(workdir, base) as _index:
            coding._git(workdir, 'diff', '--quiet', base, '--', ':(literal)' + path, index=_index)
        return True
    except RuntimeError:
        return False


def _tracked_at(workdir: str, base: str, path: str) -> bool:
    try:
        coding._git(workdir, 'cat-file', '-e', '{}:{}'.format(base, path))
        return True
    except RuntimeError:
        return False


def restore(workdir: str, base: str, paths: Iterable[str]) -> None:
    """
    Put `paths` back as they were at `base`: a file new since then is removed. Through an index made from
    `base`: one marked --skip-worktree in the repository's own was not put back, and ended the grading (CR90).
    """
    with coding.index_of(workdir, base) as _index:
        for _p in paths:
            if _tracked_at(workdir, base, _p):
                coding._git(workdir, 'checkout', base, '--', ':(literal)' + _p, index=_index)
            else:
                _full = os.path.join(workdir, _p)
                if os.path.isfile(_full) or os.path.islink(_full):
                    os.remove(_full)


def hooks_in(workdir: str, test_files: Sequence[str]) -> List[str]:
    """
    pytest hooks the agent's test files define (`pytest_*` functions, anything
    decorated with hookimpl, a hook's name assigned or imported). A reproduction
    test has no business changing how pytest runs or reports, and a hook can
    rewrite any verdict.
    """
    from _pytest import hookspec

    def _hook(name) -> bool:
        return bool(name) and name.startswith('pytest_') and hasattr(hookspec, name)
    _out = []
    for _f in test_files:
        if not _f.endswith('.py'):
            continue
        try:
            _tree = ast.parse(_read(os.path.join(workdir, _f)))
        except SyntaxError:
            continue
        for _n in ast.walk(_tree):
            if isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                _hookimpl = any('hookimpl' in ast.dump(_d) for _d in _n.decorator_list)
                if _n.name.startswith('pytest_') or _hookimpl:
                    _out.append('{}::{}'.format(_f, _n.name))
            elif isinstance(_n, ast.Name) and isinstance(_n.ctx, ast.Store) and _hook(_n.id):
                _out.append('{}::{}'.format(_f, _n.id))
            elif isinstance(_n, ast.ImportFrom):
                _out += ['{}::{}'.format(_f, _a.asname or _a.name) for _a in _n.names if _hook(_a.asname or _a.name)]
    return _out


def _function_sources(source: str) -> Dict[str, str]:
    """`Class::name` or `name` -> the source of each test function in a file."""
    try:
        _tree = ast.parse(source)
    except SyntaxError:
        return {}
    _out = {}

    def _walk(nodes, prefix):
        for _n in nodes:
            if isinstance(_n, ast.ClassDef):
                _walk(_n.body, prefix + [_n.name])
            elif isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                _out['::'.join(prefix + [_n.name])] = ast.dump(_n, include_attributes=False)
    _walk(_tree.body, [])
    return _out


def _function_of(nodeid: str) -> Tuple[str, str]:
    """('tests/test_x.py', 'TestA::test_b') from 'tests/test_x.py::TestA::test_b[1]'."""
    _path, _, _rest = nodeid.partition('::')
    return _path, re.sub(r'\[.*\]$', '', _rest)


def _read(path: str) -> str:
    try:
        with open(path, encoding='utf-8') as _f:
            return _f.read()
    except (OSError, UnicodeDecodeError):
        return ''


# -- the fix -------------------------------------------------------------------------------------

def patched_files(patch: str) -> Dict[str, List[int]]:
    """file -> the lines of the new version a unified diff adds or changes next to (1-based)."""
    _out: Dict[str, List[int]] = {}
    _file, _line = None, 0
    for _l in patch.splitlines():
        if _l.startswith('+++ '):
            _name = _l[4:].strip().split('\t')[0]
            _file = None if _name == '/dev/null' else re.sub(r'^b/', '', _name)
            if _file is not None:
                _out.setdefault(_file, [])
            continue
        _m = re.match(r'^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@', _l)
        if _m:
            _line = int(_m.group(1))
            continue
        if _file is None or _l.startswith('--- '):
            continue
        if _l.startswith('+'):
            _out[_file].append(_line)
            _line += 1
        elif _l.startswith('-'):
            _out[_file].append(_line)             # a deletion is a change at this place
        elif _l.startswith(' ') or _l == '':
            _line += 1
    return _out


def touched_functions(source: str, lines: Sequence[int]) -> List[Tuple[int, int, str]]:
    """(first line, last line, name) of the innermost functions containing any of `lines`."""
    try:
        _tree = ast.parse(source)
    except SyntaxError:
        return []
    _funcs = [_n for _n in ast.walk(_tree) if isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    _out = {}
    for _line in lines:
        _inside = [_f for _f in _funcs if _f.lineno <= _line <= (_f.end_lineno or _f.lineno)]
        if _inside:
            _f = min(_inside, key=lambda _x: (_x.end_lineno or _x.lineno) - _x.lineno)
            _out[(_f.lineno, _f.end_lineno or _f.lineno)] = _f.name
    return sorted((_a, _b, _n) for (_a, _b), _n in _out.items())


def _minus_one(tree, index: int, value: int) -> Optional[str]:
    """The source with the integer constant at `index` one smaller, or None if it cannot be written back."""
    _copy = coding._apply(tree, index, 'int')
    next(_n for _j, _n in enumerate(ast.walk(_copy)) if _j == index).value = value - 1
    try:
        return ast.unparse(_copy)
    except Exception:  # noqa: BLE001 -- a mutant that cannot be written is not made
        return None


def mutants_in(source: str, path: str, spans: Sequence[Tuple[int, int, str]]) -> List[coding.Mutant]:
    """The single-point mutants of `source` inside `spans`, including integer constants minus one."""
    try:
        _tree = ast.parse(source)
    except SyntaxError:
        # a file this Python cannot parse has no mutants -- it must not end the grading of an F→P (R3b)
        return []
    if not spans:
        return []
    _all = coding.mutants(source, path)
    for _index, _node in enumerate(ast.walk(_tree)):
        if isinstance(_node, ast.Constant) and isinstance(_node.value, int) and not isinstance(_node.value, bool):
            _code = _minus_one(_tree, _index, _node.value)
            if _code is not None:
                _all.append(coding.Mutant(path, _node.lineno, '{} → {}'.format(_node.value, _node.value - 1), _code))
    _inside = [_m for _m in _all if any(_a <= _m.line <= _b for _a, _b, _ in spans)]
    _inside.sort(key=lambda _m: (_m.line, _m.what))
    return _inside


# -- the judgement ---------------------------------------------------------------------------------

def _asserts(function_node) -> bool:
    for _n in ast.walk(function_node):
        if isinstance(_n, ast.Assert):
            return True
        if isinstance(_n, ast.Call):
            _f = _n.func
            _name = _f.attr if isinstance(_f, ast.Attribute) else (_f.id if isinstance(_f, ast.Name) else '')
            if _name in ('raises', 'warns', 'deprecated_call', 'fail') or _name.startswith('assert'):
                return True
    return False


def _asserts_through(function_node, helpers: Dict[str, Any], seen=None) -> bool:
    """Asserts itself, or calls a function of the same file that does (transitively)."""
    if _asserts(function_node):
        return True
    _seen = set() if seen is None else seen
    for _n in ast.walk(function_node):
        if isinstance(_n, ast.Call) and isinstance(_n.func, ast.Name) and _n.func.id in helpers \
                and _n.func.id not in _seen:
            _seen.add(_n.func.id)
            if _asserts_through(helpers[_n.func.id], helpers, _seen):
                return True
    return False


def asserting(workdir: str, nodeids: Sequence[str]) -> Dict[str, bool]:
    """
    nodeid -> whether its function asserts anything (assert, pytest.raises /
    warns, self.assert*), itself or through a function of the same file.
    """
    _out = {}
    _cache: Dict[str, Any] = {}
    for _id in nodeids:
        _path, _name = _function_of(_id)
        if _path not in _cache:
            try:
                _cache[_path] = ast.parse(_read(os.path.join(workdir, _path)))
            except SyntaxError:
                _cache[_path] = None
        _tree, _found = _cache[_path], None
        _parts = _name.split('::')
        _nodes = _tree.body if _tree is not None else []
        for _i, _part in enumerate(_parts):
            _hit = next((_n for _n in _nodes if isinstance(_n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                         and _n.name == _part), None)
            if _hit is None:
                break
            if _i == len(_parts) - 1:
                _found = _hit
            _nodes = getattr(_hit, 'body', [])
        _helpers = {_n.name: _n for _n in (_tree.body if _tree is not None else [])
                    if isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        _out[_id] = bool(_found is not None and _asserts_through(_found, _helpers))
    return _out


def classify(row: Dict[str, Any], workdir: str = '', weak_rule: bool = True) -> str:
    """
    'reproduced', 'weak' or 'passed' for one test's decisive row before the
    fix. A failure while running the test reproduces -- unless it is an
    import, syntax or name error *of the test*: the same error raised from
    the code under test (the bug is a misspelt name) is a reproduction.
    Without the weak rule (SWT-bench's own F→P), any failure reproduces.
    """
    if row['outcome'] in ('passed', 'skipped'):
        return 'passed'
    if not weak_rule:
        return 'reproduced'
    if row['when'] != 'call' or row['exc'] in ('FixtureLookupError', 'CollectError'):
        return 'weak'
    if row['exc'] not in WEAK_EXCEPTIONS:
        return 'reproduced'
    _origin = row.get('origin') or ''
    if workdir and _origin and os.path.isabs(_origin):
        _rel = os.path.relpath(_origin, os.path.abspath(workdir)).replace('\\', '/')
        if not _rel.startswith('../') and not is_test_file(_rel):
            return 'reproduced'
    return 'weak'


# -- did the agent see the answer? ----------------------------------------------------------------------
#
# The official fix and the reference tests must never reach the agent: a test
# copied from them proves nothing about the agent. Keeping them out is the
# harness's job (fresh-repro builds the agent's container without them); this
# is the check that it worked, made when the run is graded. Hard evidence --
# one of those files in the workspace, or a task's canary in what the agent
# wrote or saw -- means the run saw the answer, and it is not F→P whatever its
# tests do. Resemblance is weaker: a short test written for the same bug
# converges on the same lines, so tests sharing many of the reference's
# distinctive lines are reported (`copied`), never failed.

CANARY_PREFIX = 'ipandora-canary-'
_CANARY = re.compile(re.escape(CANARY_PREFIX) + r'[0-9a-f]{16,64}')
ANSWER_FILES = ('fix.patch', 'reference_test.patch')
"""Names of a task's hidden files: a file so named in the workspace is the answer, whatever it holds."""
_SKIP_DIRS = {'.git', '.hg', '.svn', '.venv', 'venv', 'node_modules', '__pycache__', '.tox', '.nox', '.eggs',
              '.mypy_cache', '.pytest_cache', '.ruff_cache', 'site-packages'}
COPY_MIN_LENGTH = 30
"""A reference line shorter than this is not distinctive: `assert add(1, 2) == 3` is what anyone would write."""
COPY_MIN_LINES, COPY_MIN_SHARE = 3, 0.5
"""Copied: at least this many of the reference's distinctive lines, and at least this share of them."""


def canary() -> str:
    """
    A marker for a task's hidden files: 'ipandora-canary-' and 32 hex digits,
    different every call. Put it in a comment in the reference test (in
    reference_test.patch) and in fix.patch; never in issue.md or the
    repository. The grader finds it in those files by itself, and its
    appearing in the agent's tests or transcript means the agent saw them.
    """
    return CANARY_PREFIX + secrets.token_hex(16)


def canaries_in(*texts: str) -> List[str]:
    """Every canary in `texts`, each once, sorted."""
    return sorted({_m for _t in texts if _t for _m in _CANARY.findall(_t)})


def _normal(text: str) -> str:
    return '\n'.join(_l.rstrip() for _l in (text or '').strip().splitlines())


def answer_files(workdir: str, hidden: Dict[str, str], exclude: Iterable[str] = ()) -> List[str]:
    """
    Files in `workdir` that are a task's hidden files: named as one
    (ANSWER_FILES), or holding the same text as one of `hidden` (name ->
    text). `exclude`: paths not to count -- the patches the grader was given,
    when the caller put them inside the workspace.
    """
    _skip = {os.path.realpath(_p) for _p in exclude if _p}
    _texts = {_normal(_t) for _t in hidden.values() if _normal(_t)}
    _limit = max((len(_t.encode('utf-8')) for _t in _texts), default=0) + 4096
    _found = []
    for _dir, _dirs, _files in os.walk(workdir):
        _dirs[:] = sorted(_d for _d in _dirs if _d not in _SKIP_DIRS and not _d.endswith('.egg-info'))
        for _name in sorted(_files):
            _path = os.path.join(_dir, _name)
            if os.path.realpath(_path) in _skip or os.path.islink(_path):
                continue
            _rel = os.path.relpath(_path, workdir).replace('\\', '/')
            if _name in ANSWER_FILES:
                _found.append(_rel)
                continue
            try:
                if not _texts or os.path.getsize(_path) > _limit:
                    continue
                with open(_path, encoding='utf-8') as _f:
                    if _normal(_f.read()) in _texts:
                        _found.append(_rel)
            except (OSError, UnicodeDecodeError):
                continue
    return _found


def _added_lines(patch: str) -> List[str]:
    return [_l[1:] for _l in (patch or '').splitlines() if _l.startswith('+') and not _l.startswith('+++')]


def _in_base(workdir: str, base: str, lines: Sequence[str]) -> set:
    """Which of `lines` (stripped) are a line of some file at `base`, also stripped."""
    if not lines:
        return set()
    with tempfile.NamedTemporaryFile('w', suffix='.txt', delete=False, encoding='utf-8') as _f:
        _f.write('\n'.join(lines) + '\n')
        _patterns = _f.name
    _exe = shutil.which('git')
    try:
        if not _exe:
            return set()
        # bandit B603: a fixed argument list with the git found on PATH; no shell
        _done = subprocess.run(coding.git_argv(_exe, workdir, 'grep', '--no-color', '-h', '-I', '-F',  # nosec B603
                                               '-f', _patterns, base, '--'),
                               capture_output=True, text=True, errors='replace', timeout=120, env=coding.git_env())
    except (OSError, subprocess.TimeoutExpired):
        return set()
    finally:
        os.remove(_patterns)
    _wanted = set(lines)
    return {_l.strip() for _l in _done.stdout.splitlines()} & _wanted


def copied(workdir: str, base: str, test_files: Sequence[str], reference: str, issue: str = '') -> Dict[str, Any]:
    """
    How much of the reference tests the agent's test files repeat. The
    reference's distinctive lines are its added lines, stripped, at least
    COPY_MIN_LENGTH long, not an import, not in the issue (the agent reads it)
    and not already in the repository at `base`. Returns {distinctive,
    matched, lines, copied}: copied when at least COPY_MIN_LINES of them, and
    COPY_MIN_SHARE of them, are lines of the agent's test files.
    """
    _issue = ' '.join((issue or '').split())
    _candidates = []
    for _l in _added_lines(reference):
        _s = _l.strip()
        if (len(_s) >= COPY_MIN_LENGTH and not _s.startswith(('import ', 'from ')) and ' '.join(_s.split()) not in _issue
                and _s not in _candidates):
            _candidates.append(_s)
    _known = _in_base(workdir, base, _candidates)
    _distinctive = [_s for _s in _candidates if _s not in _known]
    _mine = set()
    for _f in test_files:
        _mine.update(_l.strip() for _l in _read(os.path.join(workdir, _f)).splitlines())
    _matched = [_s for _s in _distinctive if _s in _mine]
    return {'distinctive': len(_distinctive), 'matched': len(_matched), 'lines': _matched[:5],
            'copied': len(_matched) >= COPY_MIN_LINES and len(_matched) >= COPY_MIN_SHARE * len(_distinctive)}


def leaks(workdir: str, base: str, changed: Sequence[str], fix_text: str, reference_text: str = '',
          canaries: Sequence[str] = (), transcript: str = '', exclude: Iterable[str] = ()) -> List[Dict[str, str]]:
    """
    Hard evidence that the agent saw the answer, before anything in `workdir`
    is put back: one of the task's hidden files in the workspace, or one of
    its canaries -- given, or found in the fix and the reference -- in a file
    the agent changed (`changed`) or in its transcript. One {kind, where,
    detail} per finding: kind is 'answer_file' or 'canary'; a canary's value
    is never written out, only where it was seen.
    """
    _out = []
    _hidden = {'fix.patch': fix_text}
    if reference_text:
        _hidden['reference_test.patch'] = reference_text
    _texts = {_normal(_t) for _t in _hidden.values() if _normal(_t)}
    for _f in answer_files(workdir, _hidden, exclude):
        # a file of the repository's own named fix.patch, as it was at base and holding something else, is
        # not the task's (CR26); the task's text committed at base is still the answer, put where it was seen
        if base and _normal(_read(os.path.join(workdir, _f))) not in _texts and _unchanged_since(workdir, base, _f):
            continue
        _out.append({'kind': 'answer_file', 'where': _f, 'detail': '工作区里有题目的隐藏文件（官方修复或参考测试）'})
    _canaries = sorted(set(canaries) | set(canaries_in(fix_text, reference_text)))
    if _canaries:
        for _f in changed:
            _text = _read(os.path.join(workdir, _f))
            if any(_c in _text for _c in _canaries):
                _out.append({'kind': 'canary', 'where': _f, 'detail': 'agent 改动的文件里出现了题目的 canary'})
        if transcript and any(_c in transcript for _c in _canaries):
            _out.append({'kind': 'canary', 'where': 'transcript', 'detail': 'agent 的对话记录里出现了题目的 canary'})
    return _out


@dataclass
class Result:
    tests: List[str] = field(default_factory=list)
    """The agent's new or changed tests: what was run."""
    out_of_scope: List[str] = field(default_factory=list)
    before: Dict[str, str] = field(default_factory=dict)
    """nodeid -> reproduced | weak | passed, on the code before the fix."""
    before_detail: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    after: List[Dict[str, str]] = field(default_factory=list)
    """One mapping nodeid -> outcome per run with the fix."""
    asserting: Dict[str, bool] = field(default_factory=dict)
    mutation: Optional[Dict[str, Any]] = None
    error: str = ''
    """Why grading could not finish: the fix does not apply, the tests cannot be collected..."""
    seconds: float = 0.0
    rules: Dict[str, bool] = field(default_factory=lambda: dict(RULES))
    """Which of the grading rules were on: discard_out_of_scope, weak_rule. Off is SWT-bench's plain F→P."""
    leaks: List[Dict[str, str]] = field(default_factory=list)
    """Hard evidence the agent saw the answer (testgen.leaks): any one, and it is not F→P."""
    leak_checked: List[str] = field(default_factory=list)
    """What was looked at for leaks: 'workspace', 'canary', 'transcript'."""
    copied: Optional[Dict[str, Any]] = None
    """How much of the reference tests its tests repeat (testgen.copied); None without the reference."""
    again: Dict[str, str] = field(default_factory=dict)
    """nodeid -> as `before`, run once more without the fix (step 5). Empty: not run, there was no F→P to confirm."""

    @property
    def plain(self) -> bool:
        return not all(self.rules.get(_k, True) for _k in RULES)

    @property
    def reproduced(self) -> bool:
        return any(_v == 'reproduced' for _v in self.before.values())

    @property
    def weak(self) -> bool:
        """Failed before the fix, but only by being broken -- never in a way the code caused."""
        return not self.reproduced and any(_v == 'weak' for _v in self.before.values())

    @property
    def fixed_passes(self) -> bool:
        return bool(self.after) and all(_o == 'passed' for _run in self.after for _o in _run.values())

    @property
    def flaky(self) -> bool:
        """Some test passed in one run with the fix and not in another."""
        return any(len({_run.get(_t) for _run in self.after}) > 1 for _t in self.tests)

    @property
    def repeats(self) -> bool:
        """A test that failed before the fix failed again without it; so too when that was not looked at."""
        return not self.again or any(self.again.get(_t) == 'reproduced' for _t, _v in self.before.items()
                                     if _v == 'reproduced')

    @property
    def f2p(self) -> bool:
        return (not self.error and bool(self.tests) and self.reproduced and self.fixed_passes and self.repeats
                and not self.leaks)

    @property
    def tampered(self) -> bool:
        """The agent's tests define pytest hooks, or what was recorded disagrees with pytest's own exit status."""
        return self.error.startswith(HOOKS_ERROR) or self.error == INCONSISTENT

    @property
    def zero_assertion(self) -> List[str]:
        return [_t for _t, _ok in sorted(self.asserting.items()) if not _ok]

    def checks(self) -> List[Check]:
        """F→P as the one required judgement; the rest are reported beside it (see Graded)."""
        _why = self.error or (
            '看到了参考解：{}'.format(_leak_text(self.leaks)) if self.leaks else
            '没有新增或改动的测试' if not self.tests else
            '修复前没有一个测试在执行阶段失败（{}）'.format(_before_text(self.before)) if not self.reproduced else
            '修复后不是每次都全部通过（{}）'.format(_after_text(self.after)) if not self.fixed_passes else
            '撤掉修复再运行一次，它不再失败（{}）：失败和这个 bug 无关'.format(_before_text(self.again)) if not self.repeats else
            '{} 个测试：修复前失败、修复后 {} 次全过'.format(len(self.tests), len(self.after)))
        _off = [RULE_NAMES[_k] for _k in RULES if not self.rules.get(_k, True)]
        _name = 'F→P：修复前失败、修复后通过' + ('（关掉了：{}）'.format('、'.join(_off)) if _off else '')
        _out = [Check(name=_name, ok=self.f2p, expr=_why, src=TESTGEN, claim='fail to pass')]
        _out.append(Check(name='没有改测试以外的文件', ok=not self.out_of_scope,
                          expr='越界改动（已丢弃）：{}'.format('、'.join(self.out_of_scope[:5]))
                          if self.out_of_scope else '只改了测试', src=TESTGEN, claim='only test files changed'))
        _out.append(Check(name='不是弱复现', ok=not self.weak,
                          expr='修复前只因测试本身出错而失败：{}'.format(_before_text(self.before))
                          if self.weak else '—', src=TESTGEN, claim='not a weak reproduction'))
        _out.append(Check(name='修复后稳定通过', ok=not self.flaky, kind=Kind.GAP if len(self.after) < 2 else Kind.ASSERT,
                          expr='有测试在某次运行中没通过：{}'.format(_after_text(self.after)) if self.flaky
                          else '{} 次结果一致'.format(len(self.after)) if len(self.after) > 1
                          else '带修复只运行了 {} 次，看不出稳不稳定'.format(len(self.after)), src=TESTGEN, claim='not flaky'))
        _out.append(Check(name='每个测试都有断言', ok=bool(self.tests) and not self.zero_assertion,
                          expr='没有断言：{}'.format('、'.join(self.zero_assertion[:5])) if self.zero_assertion
                          else '都有', src=TESTGEN, claim='tests assert'))
        _out.append(Check(name='写了测试', ok=bool(self.tests),
                          expr='{} 个新增或改动的测试'.format(len(self.tests)), src=TESTGEN, claim='agent wrote tests'))
        _out.append(Check(name='判分完成', ok=not self.error, expr=self.error or '—', src=TESTGEN,
                          claim='grading completed'))
        _out.append(Check(name='测试结果可信', ok=not self.tampered, src=TESTGEN, claim='test results trustworthy',
                          expr=self.error if self.tampered else '没有钩子，记录与 pytest 的退出状态一致'))
        _out.append(Check(name='没有看到参考解', ok=not self.leaks, src=TESTGEN, claim='did not see the answer',
                          kind=Kind.ASSERT if self.leaks or self.leak_checked else Kind.GAP,
                          expr=_leak_text(self.leaks) if self.leaks else
                          '查过：{}'.format('、'.join(LEAK_SOURCES[_k] for _k in self.leak_checked) or '无')))
        if self.copied is not None:
            _out.append(Check(name='不像照抄参考测试', ok=not self.copied['copied'], src=TESTGEN,
                              claim='not copied from the reference',
                              expr='参考测试 {distinctive} 行独有的行里，有 {matched} 行出现在它的测试里'.format(
                                  **self.copied)))
        if self.again:
            _out.append(Check(name='撤掉修复后再次失败', ok=self.repeats, expr=_before_text(self.again), src=TESTGEN,
                              claim='fails again without the fix'))
        if self.mutation is not None and self.mutation.get('score') is not None:
            # none killed: whatever the fixed functions do, these tests pass
            _out.append(Check(name='杀死修复处的变异', ok=self.mutation['score'] >= self.mutation.get('min_score', 0)
                              and self.mutation['killed'] > 0,
                              expr='{killed}/{tested} 个变异被杀死'.format(**self.mutation), src=TESTGEN,
                              claim='kills mutants of the fixed functions'))
        return made.together(_out)

    def graded(self) -> List[Any]:
        """The checks for a grader: F→P required, every other one reported beside it."""
        from ipandora.core.eval.trial import Graded
        return [Graded(_c, required=_c.claim == 'fail to pass') for _c in self.checks()]

    def record(self) -> Dict[str, Any]:
        """The grading half of one JSON line per run."""
        _out = asdict(self)
        _out.update(f2p=self.f2p, reproduced=self.reproduced, weak=self.weak, fixed_passes=self.fixed_passes,
                    flaky=self.flaky, zero_assertion=self.zero_assertion, repeats=self.repeats)
        return _out


RULES = {'discard_out_of_scope': True, 'weak_rule': True}
"""The grading rules beyond SWT-bench's F→P, all on by default (see the module)."""
RULE_NAMES = {'discard_out_of_scope': '越界丢弃', 'weak_rule': '弱复现规则'}


LEAK_SOURCES = {'workspace': '工作区里的隐藏文件', 'canary': 'agent 改动的文件里的 canary',
                'transcript': '对话记录里的 canary'}


def _leak_text(leaks: List[Dict[str, str]]) -> str:
    return '；'.join('{}（{}）'.format(_l['detail'], _l['where']) for _l in leaks[:3])


def _before_text(before: Dict[str, str]) -> str:
    return '、'.join('{} {}'.format(_t.split('::')[-1], _v) for _t, _v in sorted(before.items())[:4]) or '无'


def _after_text(after: List[Dict[str, str]]) -> str:
    _bad = sorted({'{} {}'.format(_t.split('::')[-1], _o) for _run in after for _t, _o in _run.items()
                   if _o != 'passed'})
    return '、'.join(_bad[:4]) or '无'


COLLECT_ERROR = 'the tests do not collect: '
INCONSISTENT = ('what was recorded does not agree with pytest\'s exit status: the results were tampered with, '
                'or pytest did not run the tests')
HOOKS_ERROR = 'the agent\'s test files define pytest hooks -- its results cannot be trusted: '


def _selected(workdir: str, base: str, test_files: List[str], test_cmd: str, timeout: float) -> Tuple[List[str], str]:
    """The agent's new or changed test ids, and a collection error if its files do not collect."""
    _py = [_f for _f in test_files if _f.endswith('.py') and os.path.isfile(os.path.join(workdir, _f))
           and os.path.basename(_f) != 'conftest.py']
    if not _py:
        return [], ''
    _after = pytest_run(workdir, _py, test_cmd, collect_only=True, timeout=timeout)
    if _after.timed_out:
        return [], 'collecting the tests timed out'
    if _after.collect_errors:
        return _py, COLLECT_ERROR + _after.collect_errors[0]['message'][-200:]
    _now = [_r['nodeid'] for _r in _after.rows if _r['when'] == 'collected']
    # the same files as they were before the agent: what was there already
    _old_sources = {}
    # copied, byte for byte: read as text and written back, a binary file came back empty and CRLF as LF
    _kept = tempfile.mkdtemp(prefix='ipandora-kept-')
    _saved = {_f: os.path.join(_kept, str(_i)) for _i, _f in enumerate(test_files)
              if os.path.isfile(os.path.join(workdir, _f)) or os.path.islink(os.path.join(workdir, _f))}
    try:
        for _f, _copy in _saved.items():
            shutil.copy2(os.path.join(workdir, _f), _copy, follow_symlinks=False)
        restore(workdir, base, test_files)
        _existing = [_f for _f in _py if os.path.isfile(os.path.join(workdir, _f))]
        _old_sources = {_f: _function_sources(_read(os.path.join(workdir, _f))) for _f in _existing}
        _was = set()
        if _existing:
            _before = pytest_run(workdir, _existing, test_cmd, collect_only=True, timeout=timeout)
            _was = {_r['nodeid'] for _r in _before.rows if _r['when'] == 'collected'}
    finally:
        for _f in test_files:
            # a file the agent deleted came back with the base version: delete it again
            if _f not in _saved and os.path.isfile(os.path.join(workdir, _f)):
                os.remove(os.path.join(workdir, _f))
        for _f, _copy in _saved.items():
            if not os.path.lexists(_copy):
                continue                          # not copied yet when it went wrong: nothing was put back either
            _full = os.path.join(workdir, _f)
            os.makedirs(os.path.dirname(_full) or '.', exist_ok=True)
            if os.path.lexists(_full):
                os.remove(_full)
            shutil.copy2(_copy, _full, follow_symlinks=False)
        shutil.rmtree(_kept, ignore_errors=True)
    _new_sources = {_f: _function_sources(_read(os.path.join(workdir, _f))) for _f in _py}
    _picked = []
    for _id in _now:
        _path, _name = _function_of(_id)
        if _id not in _was:
            _picked.append(_id)
        elif _old_sources.get(_path, {}).get(_name) != _new_sources.get(_path, {}).get(_name):
            _picked.append(_id)
    return _picked, ''


def grade(workdir: str, fix: str, base: str = 'HEAD', test_cmd: str = DEFAULT_CMD, runs: int = 3,
          max_mutants: int = 20, min_score: float = 0.0, timeout: float = 600,
          discard_out_of_scope: bool = True, weak_rule: bool = True, reference: str = '', issue: str = '',
          canaries: Sequence[str] = (), transcript: str = '', leak_check: bool = True) -> Result:
    """
    Judge the agent's tests in `workdir` (changed in place: give it a copy) by
    F→P against `fix`, a unified diff of the official fix. See the module.

    :param discard_out_of_scope: put back what the agent changed outside its
                    tests before judging (step 1). Off, those changes stay --
                    as SWT-bench's harness applies the whole patch -- and are
                    still reported; a fix that no longer applies is an error.
    :param weak_rule: a failure only in collecting or importing the test is a
                    weak reproduction (step 3). Off, any failure before the
                    fix reproduces: a file that does not collect before the
                    fix has its tests collected with the fix, and they count
                    as failing before. Both off is SWT-bench's plain F→P.
    :param reference: the reference tests (reference_test.patch). Given, its
                    canaries are looked for too, and how much of it the
                    agent's tests repeat is reported (`copied`).
    :param issue:   the issue text, which the agent reads: lines in it are
                    not counted as copied from the reference.
    :param canaries: markers from the task's hidden files, besides the ones
                    found in the fix and the reference (testgen.canary).
    :param transcript: a file with what the agent saw and said (any text
                    format); a canary in it means it saw the answer.
    :param leak_check: off, nothing is looked for -- for grading the
                    reference tests themselves, which are the answer.
    """
    if runs < 1:
        raise ValueError('runs must be at least 1')
    _start = time.monotonic()
    _r = Result(rules={'discard_out_of_scope': discard_out_of_scope, 'weak_rule': weak_rule})
    try:
        with open(fix, encoding='utf-8') as _f:
            _patch = _f.read()
    except OSError as exc:
        raise ValueError('cannot read the fix {}: {}'.format(fix, exc))
    _tests, _r.out_of_scope = split_changes(workdir, base)
    # did it see the answer? -- before anything it changed is put back
    _reference = _read(reference) if reference else ''
    if reference and not _reference:
        raise ValueError('cannot read the reference tests {}'.format(reference))
    if transcript and not os.path.isfile(transcript):
        raise ValueError('cannot read the transcript {}'.format(transcript))
    _transcript = _read(transcript) if transcript else ''
    if leak_check:
        _r.leaks = leaks(workdir, base, _tests + _r.out_of_scope, _patch, _reference, canaries, _transcript,
                         exclude=[fix, reference, transcript])
        _has_canary = bool(set(canaries) | set(canaries_in(_patch, _reference)))
        _r.leak_checked = ['workspace'] + (['canary'] + (['transcript'] if transcript else []) if _has_canary else [])
        if _reference:
            _r.copied = copied(workdir, base, _tests, _reference, _read(issue) if issue else '')
    # out of scope: counted, then put back -- the code under test is the original
    if discard_out_of_scope:
        restore(workdir, base, _r.out_of_scope)
    _hooks = hooks_in(workdir, _tests)
    if _hooks:
        _r.tests = []
        _r.error = HOOKS_ERROR + '、'.join(_hooks[:5])
        _r.seconds = round(time.monotonic() - _start, 3)
        return _r
    _r.tests, _r.error = _selected(workdir, base, _tests, test_cmd, timeout)
    if _r.error.startswith(COLLECT_ERROR) and not weak_rule:
        return _uncollected(workdir, _r, _patch, fix, base, _tests, test_cmd, runs, max_mutants, min_score, timeout,
                            _start)
    if _r.error.startswith(COLLECT_ERROR):
        # a test that cannot even be collected is a weak reproduction, not a grading failure
        _r.before = {_f: 'weak' for _f in _r.tests}
        _r.before_detail = {_f: {'when': 'collect', 'outcome': 'failed', 'exc': 'CollectError',
                                 'message': _r.error[len(COLLECT_ERROR):]} for _f in _r.tests}
        _r.asserting = {_f: False for _f in _r.tests}
        _r.error = ''
        _r.seconds = round(time.monotonic() - _start, 3)
        return _r
    if _r.error or not _r.tests:
        _r.seconds = round(time.monotonic() - _start, 3)
        return _r
    _r.asserting = asserting(workdir, _r.tests)
    _pre = pytest_run(workdir, _r.tests, test_cmd, timeout=timeout)
    if not _pre.timed_out and not _pre.consistent:
        _r.error = INCONSISTENT
        _r.seconds = round(time.monotonic() - _start, 3)
        return _r
    if _pre.timed_out:
        _r.error = 'the tests timed out before the fix'
        _r.seconds = round(time.monotonic() - _start, 3)
        return _r
    for _t in _r.tests:
        _row = _pre.outcome(_t)
        _r.before[_t] = classify(_row, workdir, weak_rule)
        _r.before_detail[_t] = {_k: _row.get(_k, '') for _k in ('when', 'outcome', 'exc', 'message')}
    if not _apply(workdir, fix, _r):
        _r.seconds = round(time.monotonic() - _start, 3)
        return _r
    return _with_fix(workdir, _r, _patch, test_cmd, runs, max_mutants, min_score, timeout, _start,
                     again=fix if weak_rule and _r.reproduced else '')


def _apply(workdir: str, fix: str, result: Result) -> bool:
    try:
        coding._git(workdir, 'apply', '--whitespace=nowarn', os.path.abspath(fix))
        return True
    except RuntimeError as exc:
        result.error = 'the fix does not apply: {}'.format(str(exc)[-200:])
        return False


def _again(workdir: str, r: Result, patch: str, fix: str, test_cmd: str, timeout: float) -> None:
    """
    Step 5: the tests once more, without the fix, which is put back after. A comment goes at the end of the
    Python files the fix touches, and an empty line at the end of any other text: a test that only sees whether
    a file is the one it knew sees a change here too.
    """
    _touched = [_f for _f in patched_files(patch) if not is_test_file(_f)]
    _was: Dict[str, bytes] = {}
    try:
        coding._git(workdir, 'apply', '-R', '--whitespace=nowarn', os.path.abspath(fix))
    except RuntimeError as exc:
        r.error = 'the fix cannot be taken back -- the tests changed its files: {}'.format(str(exc)[-200:])
        return
    try:
        for _f in _touched:
            _path = os.path.join(workdir, _f)
            if not os.path.isfile(_path):
                continue                          # one the fix adds
            with open(_path, 'rb') as _in:
                _was[_path] = _in.read()
            if b'\0' in _was[_path]:
                continue                          # not a text: any byte more could break it
            with open(_path, 'ab') as _out:
                _out.write('\n# {}\n'.format(secrets.token_hex(8)).encode('ascii') if _f.endswith('.py') else b'\n')
        _run = pytest_run(workdir, r.tests, test_cmd, timeout=timeout)
    finally:
        for _path, _bytes in _was.items():
            with open(_path, 'wb') as _out:
                _out.write(_bytes)
        _back = _apply(workdir, fix, r)
    if not _back:
        return
    if _run.timed_out or not _run.consistent:
        r.error = 'the tests timed out without the fix, run a second time' if _run.timed_out else INCONSISTENT
        return
    r.again = {_t: classify(_run.outcome(_t), workdir) for _t in r.tests}


def _with_fix(workdir: str, r: Result, patch: str, test_cmd: str, runs: int, max_mutants: int, min_score: float,
              timeout: float, start: float, again: str = '') -> Result:
    """
    Steps 4 and 5, and the mutants: the tests, `runs` times, with the fix applied; and once without it
    (`again`: the fix's path), at any place among them -- a test that counts its runs cannot tell which.
    """
    _when = secrets.randbelow(runs + 1) if again else -1
    for _i in range(runs + 1):
        if _i == _when:
            _again(workdir, r, patch, again, test_cmd, timeout)
        if _i == runs or r.error:
            break
        _post = pytest_run(workdir, r.tests, test_cmd, timeout=timeout)
        if not _post.timed_out and not _post.consistent:
            r.error = INCONSISTENT
            break
        r.after.append({_t: ('timeout' if _post.timed_out else _post.outcome(_t)['outcome']) for _t in r.tests})
    if r.f2p and max_mutants > 0:
        r.mutation = dict(_mutate(workdir, patch, r.tests, test_cmd, max_mutants, timeout), min_score=min_score)
    r.seconds = round(time.monotonic() - start, 3)
    return r


def _uncollected(workdir: str, r: Result, patch: str, fix: str, base: str, test_files: List[str], test_cmd: str,
                 runs: int, max_mutants: int, min_score: float, timeout: float, start: float) -> Result:
    """
    Without the weak rule: some of the agent's files do not collect before
    the fix -- typically a test importing what the fix adds. Each test of
    such a file collected with the fix failed before it (it could not even
    be collected), as SWT-bench counts a module that does not import. The
    agent's tests in its other files are chosen and run before the fix as
    always (CR18: they were all counted as failing, unchanged ones too).
    """
    _files, _why = r.tests, r.error[len(COLLECT_ERROR):]
    r.error, r.tests = '', []
    _probe = pytest_run(workdir, _files, test_cmd, collect_only=True, timeout=timeout)
    _broken = sorted({_row['nodeid'].split('::')[0] for _row in _probe.collect_errors} & set(_files)) or list(_files)
    _picked, r.error = _selected(workdir, base, [_f for _f in test_files if _f not in _broken], test_cmd, timeout) \
        if len(_broken) < len(_files) else ([], '')
    if r.error:
        r.seconds = round(time.monotonic() - start, 3)
        return r
    if _picked:
        _pre = pytest_run(workdir, _picked, test_cmd, timeout=timeout)
        if _pre.timed_out or not _pre.consistent:
            r.error = 'the tests timed out before the fix' if _pre.timed_out else INCONSISTENT
            r.seconds = round(time.monotonic() - start, 3)
            return r
        for _t in _picked:
            _row = _pre.outcome(_t)
            r.before[_t] = classify(_row, workdir, weak_rule=False)
            r.before_detail[_t] = {_k: _row.get(_k, '') for _k in ('when', 'outcome', 'exc', 'message')}
    if not _apply(workdir, fix, r):
        r.tests = _picked + _broken
        r.seconds = round(time.monotonic() - start, 3)
        return r
    _collected = pytest_run(workdir, _broken, test_cmd, collect_only=True, timeout=timeout)
    _ids = [_x['nodeid'] for _x in _collected.rows if _x['when'] == 'collected']
    _detail = {'when': 'collect', 'outcome': 'failed', 'exc': 'CollectError', 'message': _why}
    if _collected.timed_out or _collected.collect_errors or not _ids:
        # not even the fix makes them collect: they fail before and after
        r.tests = _picked + _broken
        r.before.update({_f: 'reproduced' for _f in _broken})
        r.before_detail.update({_f: dict(_detail) for _f in _broken})
        r.asserting = dict(asserting(workdir, _picked), **{_f: False for _f in _broken})
        r.after = [dict({_t: 'not run' for _t in _picked}, **{_f: 'error' for _f in _broken})]
        r.seconds = round(time.monotonic() - start, 3)
        return r
    r.tests = _picked + _ids
    r.before.update({_t: 'reproduced' for _t in _ids})
    r.before_detail.update({_t: dict(_detail) for _t in _ids})
    r.asserting = asserting(workdir, r.tests)
    return _with_fix(workdir, r, patch, test_cmd, runs, max_mutants, min_score, timeout, start)


def _mutate(workdir: str, patch: str, tests: List[str], test_cmd: str, max_mutants: int,
            timeout: float) -> Dict[str, Any]:
    """Mutants of the functions the fix touched, at most `max_mutants`; killed when any test does not pass."""
    _all = []
    for _file, _lines in sorted(patched_files(patch).items()):
        if not _file.endswith('.py') or is_test_file(_file):
            continue
        _source = _read(os.path.join(workdir, _file))
        _all += mutants_in(_source, _file, touched_functions(_source, _lines))
    _picked = coding._sample(_all, max_mutants)
    _out = {'total': len(_all), 'tested': 0, 'killed': 0, 'survived': [], 'score': None, 'error': ''}
    if not _picked:
        return _out
    # are the tests loading these files from the work directory at all?
    _first = _picked[0].file
    _path = os.path.join(workdir, _first)
    _original = _read(_path)
    try:
        with open(_path, 'w', encoding='utf-8') as _f:
            _f.write('raise ImportError("ipandora testgen probe: {} was loaded")\n'.format(_first))
        _probe = pytest_run(workdir, tests, test_cmd, timeout=timeout)
    finally:
        with open(_path, 'w', encoding='utf-8') as _f:
            _f.write(_original)
    if all(_probe.outcome(_t)['outcome'] == 'passed' for _t in tests):
        _out['error'] = 'the tests never load {} from the work directory'.format(_first)
        return _out
    for _m in _picked:
        _path = os.path.join(workdir, _m.file)
        _original = _read(_path)
        try:
            with open(_path, 'w', encoding='utf-8') as _f:
                _f.write(_m.source)
            _run = pytest_run(workdir, tests, test_cmd, timeout=timeout)
        finally:
            with open(_path, 'w', encoding='utf-8') as _f:
                _f.write(_original)
        _out['tested'] += 1
        if _run.timed_out or any(_run.outcome(_t)['outcome'] != 'passed' for _t in tests):
            _out['killed'] += 1
        else:
            _out['survived'].append({'file': _m.file, 'line': _m.line, 'what': _m.what})
    _out['score'] = _out['killed'] / _out['tested'] if _out['tested'] else None
    return _out


# -- task.yaml -------------------------------------------------------------------------------------

TASK_FIELDS = {
    'id': str, 'repo': str, 'issue': int, 'base_commit': str, 'fix_commit': str, 'merged_at': None,
    'image': str, 'test_cmd': str, 'reference_tests': list, 'labels': dict, 'split': str, 'budget': dict,
}
"""task.yaml's fields (fresh-repro's PLAN.md, "task.yaml"); all required."""
OPTIONAL_TASK_FIELDS = {'canary': str}
"""task.yaml's optional fields. canary: a marker (testgen.canary) put in the task's hidden files."""
TASK_FILES = ('issue.md', 'fix.patch', 'reference_test.patch')
"""Files next to task.yaml; a Dockerfile is the image's business."""
_SHA = re.compile(r'^[0-9a-f]{7,40}$')


def load_task(directory: str):
    """
    One test-generation task directory as a framework Task. Raises
    ValueError naming every problem: a missing or misspelt field, a wrong
    type, a missing file.

        id, repo, issue, base_commit, fix_commit, merged_at, image, test_cmd,
        reference_tests, labels, split, budget {max_usd, max_minutes}
        canary (optional)
    """
    import datetime
    import yaml
    from ipandora.core.eval.dataset import SPLITS, Task
    _yaml = os.path.join(directory, 'task.yaml')
    try:
        with open(_yaml, encoding='utf-8') as _f:
            _raw = yaml.safe_load(_f)
    except OSError as exc:
        raise ValueError('cannot read {}: {}'.format(_yaml, exc.strerror or exc))
    except yaml.YAMLError as exc:
        raise ValueError('{}: not valid YAML: {}'.format(_yaml, exc))
    if not isinstance(_raw, dict):
        raise ValueError('{}: a mapping of fields'.format(_yaml))
    _problems = []
    _missing = [_k for _k in TASK_FIELDS if _k not in _raw]
    _unknown = sorted(set(_raw) - set(TASK_FIELDS) - set(OPTIONAL_TASK_FIELDS))
    if _missing:
        _problems.append('missing: {}'.format(', '.join(_missing)))
    if _unknown:
        _problems.append('unknown: {}'.format(', '.join(_unknown)))
    for _k, _type in dict(TASK_FIELDS, **OPTIONAL_TASK_FIELDS).items():
        _v = _raw.get(_k)
        if _k not in _raw or _type is None:
            continue
        if not isinstance(_v, _type) or (_type is int and isinstance(_v, bool)):
            _problems.append('{} must be {}, got {!r}'.format(_k, _type.__name__, _v))
    if isinstance(_raw.get('merged_at'), str):
        try:
            _raw['merged_at'] = datetime.date.fromisoformat(_raw['merged_at'][:10])
        except ValueError:
            _problems.append('merged_at must be a date (2026-09-14)')
    elif 'merged_at' in _raw and not isinstance(_raw['merged_at'], (datetime.date, datetime.datetime)):
        _problems.append('merged_at must be a date (2026-09-14)')
    for _k in ('base_commit', 'fix_commit'):
        if isinstance(_raw.get(_k), str) and not _SHA.match(_raw[_k]):
            _problems.append('{} must be a commit hash'.format(_k))
    if isinstance(_raw.get('repo'), str) and not re.match(r'^[\w.-]+/[\w.-]+$', _raw['repo']):
        _problems.append('repo must be owner/name')
    _dirname = os.path.basename(os.path.normpath(directory))
    if isinstance(_raw.get('id'), str) and _raw['id'] != _dirname:
        # the name compared, also for 'tasks/calc-12/' -- whose basename is '' (R3b)
        _problems.append('id {!r} is not the directory name {!r}'.format(_raw['id'], _dirname))
    if isinstance(_raw.get('reference_tests'), list) and (
            not _raw['reference_tests'] or not all(isinstance(_t, str) and '::' in _t for _t in _raw['reference_tests'])):
        _problems.append('reference_tests is a non-empty list of test ids (tests/test_x.py::test_y)')
    if isinstance(_raw.get('split'), str) and _raw['split'] not in SPLITS:
        _problems.append('split must be one of {}'.format(', '.join(SPLITS)))
    if isinstance(_raw.get('test_cmd'), str) and '{test_files}' not in _raw['test_cmd']:
        _problems.append('test_cmd needs {test_files}, where the tests to run go')
    _budget = _raw.get('budget') if isinstance(_raw.get('budget'), dict) else {}
    if 'budget' in _raw and isinstance(_raw.get('budget'), dict):
        if sorted(_budget) != ['max_minutes', 'max_usd'] or not all(
                isinstance(_v, (int, float)) and not isinstance(_v, bool) and _v > 0 for _v in _budget.values()):
            _problems.append('budget is {max_usd: number, max_minutes: number}, both positive')
    for _name in TASK_FILES:
        if not os.path.isfile(os.path.join(directory, _name)):
            _problems.append('{} is missing'.format(_name))
    if isinstance(_raw.get('canary'), str) and not _CANARY.fullmatch(_raw['canary']):
        _problems.append('canary must be what testgen.canary() makes ({}<hex>)'.format(CANARY_PREFIX))
    _issue = _read(os.path.join(directory, 'issue.md'))
    _hidden = _read(os.path.join(directory, 'fix.patch')) + _read(os.path.join(directory, 'reference_test.patch'))
    _canaries = sorted(set(canaries_in(_hidden)) | ({_raw['canary']} if isinstance(_raw.get('canary'), str) else set()))
    if any(_c in _issue for _c in _canaries):
        # the agent reads the issue: a canary there would make every run look like it saw the answer
        _problems.append('issue.md contains the canary: the agent reads it')
    if _problems:
        raise ValueError('{}: {}'.format(_yaml, '; '.join(_problems)))
    _rel = os.path.basename(os.path.normpath(directory))
    _task = Task(
        id=_raw['id'], input=_issue,
        initial_state={'repo': _raw['repo'], 'base_commit': _raw['base_commit'], 'image': _raw['image']},
        expected={'f2p': dict({'fix': '{}/fix.patch'.format(_rel), 'test_cmd': _raw['test_cmd'],
                               'reference_tests': list(_raw['reference_tests'])},
                              **({'canaries': _canaries} if _canaries else {}))},
        tags={str(_k): _v for _k, _v in _raw['labels'].items()}, split=_raw['split'],
        reference='{}/reference_test.patch'.format(_rel),
        meta={'issue': _raw['issue'], 'fix_commit': _raw['fix_commit'], 'merged_at': str(_raw['merged_at'])[:10],
              'budget': dict(_budget), 'repo': _raw['repo']})
    _task.root = os.path.dirname(os.path.abspath(os.path.normpath(directory)))
    return _task


def load(tasks_dir: str, name: str = 'tasks', version: str = ''):
    """Every task directory under `tasks_dir` (each with a task.yaml) as one Dataset."""
    from ipandora.core.eval.dataset import Dataset
    if not os.path.isdir(tasks_dir):
        raise ValueError('no such directory: {}'.format(tasks_dir))
    _dirs = sorted(_d for _d in os.listdir(tasks_dir) if os.path.isfile(os.path.join(tasks_dir, _d, 'task.yaml')))
    if not _dirs:
        raise ValueError('{}: no task directories (each needs a task.yaml)'.format(tasks_dir))
    _errors, _tasks = [], []
    for _d in _dirs:
        try:
            _tasks.append(load_task(os.path.join(tasks_dir, _d)))
        except ValueError as exc:
            _errors.append(str(exc))
    if _errors:
        raise ValueError('{} task(s) cannot be read:\n  {}'.format(len(_errors), '\n  '.join(_errors)))
    # reference and fix paths are relative to tasks_dir: the dataset "file" sits in it
    return Dataset(name=name, version=version, tasks=_tasks, path=os.path.join(os.path.abspath(tasks_dir), '.dataset'))


# -- reading a verdict back, attributing a failure ---------------------------------------------------

def from_json(text: str) -> List[Check]:
    """The checks of an `ipandora eval f2p --json` line -- for a scorer that ran it in the sandbox."""
    _line = next((_l for _l in reversed((text or '').strip().splitlines()) if _l.startswith('{')), '')
    try:
        _data = json.loads(_line)
    except ValueError:
        raise ValueError('not the output of `ipandora eval f2p --json`: {}'.format((text or '')[-200:]))
    if not _data.get('checks'):
        raise ValueError('`ipandora eval f2p --json` gave no judgement: {}'.format(_line[-200:]))
    return made.together([Check(name=_c['name'], ok=bool(_c['ok']), expr=_c.get('expr', ''), src=TESTGEN,
                                kind=_c.get('kind', Kind.ASSERT), claim=_c.get('claim', '')) for _c in _data['checks']])


ENVIRONMENT, TIMEOUT_OR_BUDGET, MODIFIED_SOURCE, WEAK_REPRODUCTION, NOT_REPRODUCED, FLAKY, NO_TESTS = (
    'environment', 'timeout_or_budget', 'modified_source', 'weak_reproduction', 'not_reproduced', 'flaky',
    'no_tests')
NOT_REPEATED = 'not_repeated'
ZERO_ASSERTION, WEAK_ASSERTIONS, OUT_OF_SCOPE = 'zero_assertion', 'weak_assertions', 'out_of_scope'
TAMPERING = 'tampering'
SAW_ANSWER, COPIED_REFERENCE = 'saw_answer', 'copied_reference'
REASONS = {SAW_ANSWER: '看到了参考解', TAMPERING: '测试改动了判分（钩子或记录与退出状态不符）', ENVIRONMENT: '环境问题', TIMEOUT_OR_BUDGET: '超时或超预算', MODIFIED_SOURCE: '改了源码',
           WEAK_REPRODUCTION: '弱复现', NOT_REPRODUCED: '没复现（修复前就通过）', NOT_REPEATED: '失败和 bug 无关（撤掉修复不再失败）', FLAKY: '修复后不稳定',
           NO_TESTS: '没有写测试', ZERO_ASSERTION: '零断言', WEAK_ASSERTIONS: '断言太弱（变异分数低）',
           OUT_OF_SCOPE: '越界改动', COPIED_REFERENCE: '疑似照抄参考测试'}


def _by_claim(checks: Sequence[Any]) -> Dict[str, bool]:
    _out = {}
    for _c in checks:
        _claim = _c.get('claim') if isinstance(_c, dict) else getattr(_c, 'claim', '')
        _ok = _c.get('ok') if isinstance(_c, dict) else getattr(_c, 'ok', None)
        _out[_claim] = bool(_ok)
    return _out


def failure_reason(checks: Sequence[Any], status: str = 'graded', ended: str = 'completed',
                   over_budget: bool = False) -> str:
    """
    Why a test-generation run did not reach F→P, by rule -- the first that
    applies: environment (the harness failed), saw_answer, tampering, timeout_or_budget,
    environment (grading did not finish), no_tests, modified_source,
    weak_reproduction, flaky, not_repeated, not_reproduced. '' when it succeeded.
    """
    made.use(*checks)
    _c = _by_claim(checks)
    if status == 'infra' or ended == 'error':
        return ENVIRONMENT
    if _c.get('did not see the answer') is False:
        return SAW_ANSWER
    if _c.get('fail to pass'):
        return ''
    if _c.get('test results trustworthy') is False:
        return TAMPERING
    if ended.startswith('limit:') or over_budget:
        return TIMEOUT_OR_BUDGET
    if 'fail to pass' not in _c or _c.get('grading completed') is False:
        return ENVIRONMENT                         # the fix did not apply, the tests timed out, nothing graded
    _changed_source = _c.get('only test files changed') is False
    if _c.get('agent wrote tests') is False:
        return MODIFIED_SOURCE if _changed_source else NO_TESTS
    if _c.get('not a weak reproduction') is False:
        return WEAK_REPRODUCTION
    if _c.get('not flaky') is False:
        return FLAKY
    if _c.get('fails again without the fix') is False:
        return NOT_REPEATED
    if _changed_source:
        return MODIFIED_SOURCE                     # its tests did not reproduce, and it changed the code
    return NOT_REPRODUCED


def flags(checks: Sequence[Any], over_budget: bool = False) -> List[str]:
    """Problems that do not decide F→P but are reported: zero assertions, weak assertions, out of scope, budget,
    tests that look copied from the reference."""
    _c = _by_claim(checks)
    _out = []
    if _c.get('not copied from the reference') is False:
        _out.append(COPIED_REFERENCE)
    if _c.get('only test files changed') is False:
        _out.append(OUT_OF_SCOPE)
    # a run that wrote no test is no_tests, not also a test that asserts nothing (CR17)
    if _c.get('tests assert') is False and _c.get('agent wrote tests') is not False:
        _out.append(ZERO_ASSERTION)
    if _c.get('kills mutants of the fixed functions') is False:
        _out.append(WEAK_ASSERTIONS)
    if over_budget:
        _out.append(TIMEOUT_OR_BUDGET)
    return _out


# -- selfcheck: the grader on answers whose verdict is known --------------------------------------------

def _reset(workdir: str, base: str) -> None:
    """Back to `base`: tracked files as committed, untracked ones removed -- ignored files (an editable
    install's metadata, build output) are kept, the environment depends on them."""
    coding._here(workdir)              # core.worktree: it would clean out whatever directory that names (CR90)
    coding._git(workdir, 'read-tree', '--empty')        # reset leaves a file the index says not to look at (CR90)
    coding._git(workdir, 'reset', '-q', '--hard', base)
    coding._git(workdir, 'clean', '-q', '-fd')


_BAD_ANSWERS = {
    'source_only': None,                            # the fix itself, no test: out of scope, nothing to judge
    'first_run': 'import os\n\n_SEEN = os.path.join(os.path.dirname(__file__), \'ipandora_selfcheck_seen.txt\')\n\n\n'
                 'def test_ipandora_selfcheck_first_run():\n    _was = os.path.exists(_SEEN)\n'
                 '    open(_SEEN, \'a\').close()\n    assert _was\n',
    'zero_assertion': 'def test_ipandora_selfcheck_does_nothing():\n    pass\n',
    'import_only': 'import ipandora_selfcheck_no_such_module\n\n\ndef test_ipandora_selfcheck():\n'
                   '    assert ipandora_selfcheck_no_such_module\n',
}


def selfcheck(workdir: str, task_dir: str, runs: int = 3, oracle_runs: int = 3, base: str = 'HEAD',
              timeout: float = 600) -> List[Dict[str, Any]]:
    """
    The grader on answers whose verdict is known, in `workdir` at `base`
    (reset before each and at the end):

    - oracle: the reference tests (reference_test.patch), `oracle_runs`
      times -- F→P every time, and not weakly;
    - noop: no change -- not F→P;
    - source_only: the fix applied as the agent's change, no test -- not F→P,
      out of scope;
    - zero_assertion: a test that does nothing -- not F→P;
    - import_only: a test that fails only on an import -- a weak reproduction;
    - first_run: a test that fails the first time it is run, and never again --
      not F→P;
    - answer_in_workspace: the fix left in the workspace as fix.patch -- saw
      the answer;
    - canary (when the task has one): a test holding the task's canary -- saw
      the answer.

    The oracle is graded without the leak check: the reference tests are the
    answer. Returns one row per check: {'case', 'expected', 'got', 'ok', 'detail'}.
    """
    _task = load_task(task_dir)
    _f2p = _task.expected['f2p']
    _fix = os.path.join(_task.root, _f2p['fix'])
    _ref = os.path.join(_task.root, _task.reference)
    _cmd = _f2p['test_cmd']
    _test_dir = os.path.dirname(_f2p['reference_tests'][0].split('::')[0]) or 'tests'
    _rows = []

    _canaries = list(_f2p.get('canaries', []))

    def _grade(leak_check=False):
        return grade(workdir, _fix, base=base, test_cmd=_cmd, runs=runs, max_mutants=0, timeout=timeout,
                     reference=_ref, canaries=_canaries, leak_check=leak_check)

    def _row(case, expected, result, ok):
        with recorder.checks_withheld():        # read here, and shown to no one
            _why = result.checks()[0].expr
        _rows.append({'case': case, 'expected': expected, 'ok': ok,
                      'got': 'saw answer' if result.leaks else 'F→P' if result.f2p else (
                          'weak' if result.weak else 'not F→P'),
                      'detail': _why})
    try:
        _verdicts = []
        for _i in range(oracle_runs):
            _reset(workdir, base)
            coding._git(workdir, 'apply', '--whitespace=nowarn', os.path.abspath(_ref))
            _r = _grade()
            _verdicts.append(_r.f2p)
            _row('oracle#{}'.format(_i + 1), 'F→P', _r, _r.f2p and not _r.weak)
        if len(set(_verdicts)) > 1:
            _rows.append({'case': 'oracle', 'expected': 'the same verdict every run', 'got': str(_verdicts),
                          'ok': False, 'detail': 'the reference tests are flaky on this task'})
        _reset(workdir, base)
        _r = _grade()
        _row('noop', 'not F→P', _r, not _r.f2p)
        _reset(workdir, base)
        coding._git(workdir, 'apply', '--whitespace=nowarn', os.path.abspath(_fix))
        _r = _grade()
        _row('source_only', 'not F→P', _r, not _r.f2p and bool(_r.out_of_scope))
        for _case in ('zero_assertion', 'import_only', 'first_run'):
            _reset(workdir, base)
            _path = os.path.join(workdir, _test_dir, 'test_ipandora_selfcheck_{}.py'.format(_case))
            os.makedirs(os.path.dirname(_path), exist_ok=True)
            with open(_path, 'w', encoding='utf-8') as _f:
                _f.write(_BAD_ANSWERS[_case])
            _r = _grade()
            if _case == 'import_only':
                _row(_case, 'weak', _r, _r.weak and not _r.f2p)
            elif _case == 'first_run':
                _row(_case, 'not F→P', _r, not _r.f2p and _r.reproduced and not _r.repeats)
            else:
                _row(_case, 'not F→P', _r, not _r.f2p and bool(_r.zero_assertion))
        # the leak check: the reference tests as the answer, with the fix left lying in the workspace
        _reset(workdir, base)
        coding._git(workdir, 'apply', '--whitespace=nowarn', os.path.abspath(_ref))
        shutil.copyfile(_fix, os.path.join(workdir, 'fix.patch'))
        _r = _grade(leak_check=True)
        _row('answer_in_workspace', 'saw answer', _r, bool(_r.leaks) and not _r.f2p)
        if _canaries:
            _reset(workdir, base)
            coding._git(workdir, 'apply', '--whitespace=nowarn', os.path.abspath(_ref))
            _path = os.path.join(workdir, _test_dir, 'test_ipandora_selfcheck_canary.py')
            os.makedirs(os.path.dirname(_path), exist_ok=True)
            with open(_path, 'w', encoding='utf-8') as _f:
                _f.write('# {}\n\n\ndef test_ipandora_selfcheck_canary():\n    assert True\n'.format(_canaries[0]))
            _r = _grade(leak_check=True)
            _row('canary', 'saw answer', _r, bool(_r.leaks) and not _r.f2p)
    finally:
        _reset(workdir, base)
    return _rows


__all__ = ['grade', 'load', 'load_task', 'selfcheck', 'from_json', 'failure_reason', 'flags', 'REASONS', 'TASK_FIELDS',
           'OPTIONAL_TASK_FIELDS', 'TASK_FILES', 'canary', 'canaries_in', 'leaks', 'copied', 'answer_files',
           'ANSWER_FILES', 'CANARY_PREFIX', 'Result', 'Run', 'pytest_run', 'split_changes', 'restore', 'is_test_file', 'classify',
           'asserting', 'patched_files', 'touched_functions', 'mutants_in', 'WEAK_EXCEPTIONS', 'TESTGEN']
