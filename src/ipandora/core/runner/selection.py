# -*- coding: utf-8 -*-
"""
@File  : selection.py
@Time  : 2026-12-31

The cases a run did not run although they are there, and who left them out (docs/design/decisions/37 §A2).

One line -- `addopts = -k smoke` in pytest.ini, a conftest.py that drops items -- and a suite that failed passes,
with nothing in the report to show for it. `Watcher` notes what was left out, in every process that collects;
`resolve()`, in the main one, says where that was asked for: on the command line, in PYTEST_ADDOPTS, in pytest's
configuration, or in code. Only the first is the ordinary way of running a part of a suite.
"""
import ast
import fnmatch
import inspect
import os
import re
import shlex
import sys
from typing import Any, Dict, Iterable, List, Sequence

import pytest

from ipandora.core.runner.left_out import CASE, CODE, COMMAND, CONFIG, ENVIRONMENT, FILE, SKIP, entry, narrows, unasked

FILES_LOOKED_AT = 5000
"""How far a directory that was left out is searched for test files."""

DEFAULT_FILES = ('test_*.py', '*_test.py')
DEFAULT_FUNCTION, DEFAULT_CLASS = 'test', 'Test'
DEFAULT_NORECURSE = ('*.egg', '.*', '_darcs', 'build', 'CVS', 'dist', 'node_modules', 'venv', '{arch}', '__pycache__')
"""What pytest takes for a test, and does not look into, when nothing is configured."""

SAME_NAME = '后面有同名的用例，这条被盖掉了'

_KEY = pytest.StashKey[Any]()
_OPTIONS = {'-k': 'keyword', '-m': 'markexpr', '--deselect': 'deselect', '--ignore': 'ignore',
            '--ignore-glob': 'ignore_glob'}
_BY_FUNCTION = {'deselect_by_keyword': '-k', 'deselect_by_mark': '-m'}
_PLUGGY = os.path.dirname(os.path.abspath(sys.modules['pluggy'].__file__)) + os.sep
_PYTEST = os.path.dirname(os.path.abspath(sys.modules['_pytest'].__file__)) + os.sep
_OURS = os.path.dirname(os.path.abspath(sys.modules['ipandora'].__file__)) + os.sep


def _matches(name: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatch(name, _p) for _p in patterns)


def _matches_path(path, patterns: Iterable[str]) -> bool:
    """As pytest does it: a pattern with a `/` is of the end of the path, one without of the name."""
    return any(fnmatch.fnmatch(str(path), '*{}{}'.format(os.sep, _p)) if '/' in _p else fnmatch.fnmatch(path.name, _p)
               for _p in patterns)


def _is_function(obj: Any) -> bool:
    return inspect.isfunction(obj.__func__ if isinstance(obj, (staticmethod, classmethod)) else obj)


def _installed(path: str) -> bool:
    return bool({'site-packages', 'dist-packages'} & set(path.split(os.sep)))


def relative(root: str, path) -> str:
    try:
        return os.path.relpath(str(path), root).replace(os.sep, '/')
    except ValueError:              # another drive
        return str(path)


def place(root: str, path: str, line: int) -> str:
    """`tests/conftest.py:3`, and an installed plugin by its package: `pytest_split/plugin.py:81`."""
    return '{}:{}'.format('/'.join(path.split(os.sep)[-2:]) if _installed(path) else relative(root, path), line)


def whose(config, *hooks: str) -> str:
    """The implementations of these hooks in the project, or else in installed plugins: one of them did it."""
    _own, _plugins = [], []
    for _hook in hooks:
        for _impl in getattr(config.pluginmanager.hook, _hook).get_hookimpls():
            _code = inspect.unwrap(_impl.function).__code__
            if not _code.co_filename.startswith((_PLUGGY, _PYTEST, _OURS)):
                (_plugins if _installed(_code.co_filename) else _own).append(
                    place(str(config.rootpath), _code.co_filename, _code.co_firstlineno))
    return '、'.join(sorted(_own or _plugins))


class Watcher:
    """A pytest plugin: what this process collected, or could have, and will not run."""

    def __init__(self, config):
        self._config = config
        self._left = {}                 # type: Dict[tuple, Dict[str, None]]
        self._told = set()              # ids of the items the hook named
        self._root = str(config.rootpath)

    # -- noting -------------------------------------------------------------

    def _note(self, how: str, what: str, place: str, kind: str, names: Iterable[str]) -> None:
        _names = dict.fromkeys(names)
        if _names:
            self._left.setdefault((how, what, place, kind), {}).update(_names)

    @property
    def raw(self) -> List[list]:
        """What was noted, as xdist can carry it."""
        return [list(_key) + [list(_names)] for _key, _names in self._left.items()]

    def _relative(self, path) -> str:
        return relative(self._root, path)

    def _place(self, path: str, line: int) -> str:
        return place(self._root, path, line)

    def _in_scope(self, path, *names: str) -> bool:
        """Whether what was asked for has this in it. Beside a file named on the command line, its siblings do not."""
        for _arg in self._config.args:
            _file, *_nodes = str(_arg).split('::')
            _base = os.path.normpath(os.path.join(str(self._config.invocation_params.dir), _file))
            if not os.path.exists(_base):
                return True             # a package name (--pyargs): no telling
            if os.path.normpath(str(path)) == _base:
                return not _nodes or list(names[:len(_nodes)]) == _nodes
            if str(path).startswith(_base.rstrip(os.sep) + os.sep):
                return True
        return False

    # -- cases that were collected ---------------------------------------------

    @pytest.hookimpl(tryfirst=True)
    def pytest_deselected(self, items):
        from ipandora.core.runner import plugin
        self._told.update(id(_i) for _i in items)
        _items = [_i for _i in items if not plugin.excluded(_i)]
        if not _items:
            return
        _frame = sys._getframe(1)
        while _frame is not None and _frame.f_code.co_filename.startswith((_PLUGGY, _OURS)):
            _frame = _frame.f_back
        _path, _name = (_frame.f_code.co_filename, _frame.f_code.co_name) if _frame else ('?', '?')
        if _name in _BY_FUNCTION and _path.startswith(_PYTEST):
            self._note('option', _BY_FUNCTION[_name], '', CASE, [_i.nodeid for _i in _items])
        elif _path.startswith(_PYTEST) and os.path.basename(_path) == 'main.py':
            for _item in _items:
                _prefix = next((_p for _p in self._config.getoption('deselect') or ()
                                if _item.nodeid.startswith(_p)), '')
                self._note('option', '--deselect ' + _prefix, '', CASE, [_item.nodeid])
        else:
            self._note('code', _name, self._place(_path, _frame.f_lineno if _frame else 0), CASE,
                       [_i.nodeid for _i in _items])

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_collection_modifyitems(self, items):
        """What a hook dropped from the list and told nobody: pytest itself then says nothing at all."""
        _before = list(items)
        yield
        self._dropped('pytest_collection_modifyitems', _before, items)

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_collection_finish(self, session):
        _before = list(session.items)
        yield
        self._dropped('pytest_collection_finish', _before, session.items)

    def _dropped(self, hook: str, before: Sequence, after: Sequence) -> None:
        _after = {id(_i) for _i in after}
        _gone = [_i.nodeid for _i in before if id(_i) not in _after and id(_i) not in self._told]
        if _gone:
            self._note('code', hook, self._who(hook), CASE, _gone)

    def _who(self, hook: str) -> str:
        return whose(self._config, hook)

    # -- cases and files that were not --------------------------------------------

    @pytest.hookimpl(hookwrapper=True)
    def pytest_pycollect_makeitem(self, collector, name, obj):
        """What the configured python_functions and python_classes, or a hook, do not take for a test."""
        _outcome = yield
        if not name.startswith((DEFAULT_FUNCTION, DEFAULT_CLASS)) or _outcome.excinfo is not None \
                or _outcome.get_result() or getattr(obj, '__test__', True) is False:
            return
        if _is_function(obj) and name.startswith(DEFAULT_FUNCTION):
            if hasattr(obj, '_pytestfixturefunction'):          # a fixture, before pytest 8.4
                return
            _key, _taken, _names = 'python_functions', collector.funcnamefilter(name), [name]
        elif inspect.isclass(obj) and name.startswith(DEFAULT_CLASS):
            _key, _taken = 'python_classes', collector.classnamefilter(name)
            _names = ['{}::{}'.format(name, _n) for _n, _f in vars(obj).items()
                      if _n.startswith(DEFAULT_FUNCTION) and _is_function(_f)]
        else:
            return
        _own = collector.nodeid.split('::')[1:]
        _names = [_n for _n in _names if self._in_scope(collector.path, *_own, *_n.split('::'))]
        _nodes = ['{}::{}'.format(collector.nodeid, _n) for _n in _names]
        if _taken:
            self._note('code', 'pytest_pycollect_makeitem', self._who('pytest_pycollect_makeitem'), CASE, _nodes)
        else:
            self._note('ini', _key, '', CASE, _nodes)

    def pytest_collectstart(self, collector):
        """A second case of the same name takes the first one's place: Python keeps the last, and nobody says so."""
        if isinstance(collector, pytest.Module):
            for _line, _names in overwritten(_read(str(collector.path))):
                if self._in_scope(collector.path, *_names):
                    self._note('code', SAME_NAME, '{}:{}'.format(self._relative(collector.path), _line), CASE,
                               ['{}（第 {} 行）'.format('::'.join([collector.nodeid] + _names), _line)])

    @pytest.hookimpl(hookwrapper=True)
    def pytest_collect_file(self, file_path):
        _outcome = yield
        if _outcome.excinfo is None and not _outcome.get_result() and _matches(file_path.name, DEFAULT_FILES) \
                and not _matches(file_path.name, self._config.getini('python_files')) and self._in_scope(file_path):
            self._note('ini', 'python_files', '', FILE, [self._relative(file_path)])

    @pytest.hookimpl(hookwrapper=True)
    def pytest_ignore_collect(self, collection_path):
        _outcome = yield
        if _outcome.excinfo is not None or not _outcome.get_result():
            return
        _path, _dir = collection_path, collection_path.is_dir()
        if _dir and (_matches(_path.name, DEFAULT_NORECURSE) or (_path / 'pyvenv.cfg').is_file()
                     or (_path / 'conda-meta').is_dir()):
            return
        if not self._in_scope(_path):
            return
        _files = [self._relative(_f) for _f in (self._tests_in(str(_path)) if _dir else [str(_path)])
                  if self._is_test(os.path.basename(_f))]
        if _files:
            self._note(*self._ignored_by(_path, _dir), FILE, _files)

    def _is_test(self, name: str) -> bool:
        return _matches(name, DEFAULT_FILES) or _matches(name, self._config.getini('python_files'))

    @staticmethod
    def _tests_in(directory: str) -> List[str]:
        _found = []
        for _at, _dirs, _files in os.walk(directory):
            _dirs[:] = sorted(_d for _d in _dirs if not _matches(_d, DEFAULT_NORECURSE))
            _found.extend(os.path.join(_at, _f) for _f in sorted(_files) if _f.endswith('.py'))
            if len(_found) > FILES_LOOKED_AT:
                break
        return _found

    def _ignored_by(self, path, is_dir: bool) -> tuple:
        for _option in ('--ignore', '--ignore-glob'):
            for _given in self._config.getoption(_OPTIONS[_option]) or ():
                _full = os.path.normpath(os.path.join(str(self._config.invocation_params.dir), _given))
                if str(path) == _full or (_option == '--ignore-glob' and fnmatch.fnmatch(str(path), _full)):
                    return 'option', '{} {}'.format(_option, _given), ''
        if is_dir and _matches_path(path, self._config.getini('norecursedirs')):
            return 'ini', 'norecursedirs', ''
        for _parent in path.parents:
            _conftest = _parent / 'conftest.py'
            _found = re.search(r'collect_ignore(?:_glob)?|pytest_ignore_collect', _read(str(_conftest)))
            if _found:
                return 'code', _found.group(), self._relative(_conftest)
            if str(_parent) == self._root:
                break
        return 'code', 'pytest_ignore_collect', self._who('pytest_ignore_collect')

    # -- in a worker ------------------------------------------------------------

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(self):
        from ipandora.core.runner import plugin
        if plugin.is_worker(self._config):
            self._config.workeroutput[plugin.LEFT_OUT_KEY] = self.raw


def overwritten(source: str) -> List[tuple]:
    """
    (line, [class, ..., name]) of each test function another of its name follows, in the same class or module.

    One in an `if` and one in its `else` are not: only one of them is ever made.
    """
    _heads = re.findall(r'^([ \t]*)(?:async[ \t]+)?def[ \t]+(test\w*)', source, re.M)
    if len(set(_heads)) == len(_heads):
        return []                       # nearly every file, and it need not be parsed again for this
    try:
        _tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []                       # pytest says that better
    _out = []

    def _look(body, inside):
        _last = {}
        for _node in body:
            if isinstance(_node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _node.name.startswith(DEFAULT_FUNCTION):
                if _node.name in _last:
                    _out.append((_last[_node.name], inside + [_node.name]))
                _last[_node.name] = _node.lineno
            elif isinstance(_node, ast.ClassDef):
                _look(_node.body, inside + [_node.name])
    _look(_tree.body, [])
    return _out


def watch(config) -> None:
    """Have `config`'s run watched. For plugin.py, in each process."""
    if config.stash.get(_KEY, None) is None:
        config.stash[_KEY] = Watcher(config)
        config.pluginmanager.register(config.stash[_KEY])       # without a name: `-p no:NAME` in addopts turned it off


def noted(config) -> List[list]:
    """What this process itself left out, for resolve()."""
    _watcher = config.stash.get(_KEY, None)
    return _watcher.raw if _watcher is not None else []


# -- who asked for it ----------------------------------------------------------

def _read(path: str) -> str:
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            return fh.read()
    except OSError:
        return ''


def _parsed(config, args: Sequence[str]) -> Any:
    """`args` as pytest reads them. None when they cannot be read by themselves."""
    try:
        return config._parser.parse_known_args([str(_a) for _a in args])
    except (Exception, SystemExit):     # argparse leaves with SystemExit; what it says is not ours to repeat
        return None


def _where_in_ini(config, key: str) -> str:
    """`pytest.ini:3`: the line of the configuration file that sets `key`."""
    if config.inipath is None:
        return ''
    _ours = False
    _name = os.path.relpath(str(config.inipath), str(config.rootpath)).replace(os.sep, '/')
    for _number, _line in enumerate(_read(str(config.inipath)).splitlines(), 1):
        if _line.lstrip().startswith('['):
            _ours = 'pytest' in _line
        elif _ours and re.match(r'\s*{}\s*='.format(re.escape(key)), _line):
            return '{}:{}'.format(_name, _number)
    return _name


class _Sources:
    """What was given on the command line, in the environment and in the configuration, each by itself."""

    def __init__(self, config, given: Sequence[str], environment: Sequence[str]):
        self._config = config
        self._args = {COMMAND: [str(_g) for _g in given], ENVIRONMENT: list(environment)}
        self._read = {_k: _parsed(config, _v) for _k, _v in self._args.items()}
        self._read[CONFIG] = _parsed(config, config.getini('addopts') or [])

    def option(self, what: str) -> tuple:
        """(origin, by, where) of an option that left something out."""
        _flag, _, _value = what.partition(' ')
        _dest = _OPTIONS[_flag]
        if not _value:
            _value = getattr(self._config.option, _dest)
        _by = '{} {}'.format(_flag, _value)
        for _origin in (COMMAND, ENVIRONMENT, CONFIG):
            _had = getattr(self._read[_origin], _dest, None)
            if _had == _value or (isinstance(_had, (list, tuple)) and _value in _had):
                if _origin == CONFIG:
                    return self._ini('addopts', _by)
                return _origin, _by, 'PYTEST_ADDOPTS' if _origin == ENVIRONMENT else ''
        return CODE, _by, 'conftest.py'             # no one gave it: a hook set it

    def _ini(self, key: str, value: str) -> tuple:
        _by = '{} = {}'.format(key, value)
        for _origin in (COMMAND, ENVIRONMENT):
            if any(str(_o).startswith(key + '=') for _o in getattr(self._read[_origin], 'override_ini', None) or ()):
                return _origin, '-o ' + _by, 'PYTEST_ADDOPTS' if _origin == ENVIRONMENT else ''
        return CONFIG, _by, _where_in_ini(self._config, key)

    def ini(self, key: str) -> tuple:
        return self._ini(key, ' '.join(self._config.getini(key)))

    def code(self, what: str, place: str) -> tuple:
        """
        A hook. One that goes by an option of its own -- a plugin's `--splits 4 --group 1`, a conftest.py's
        `--shard` -- does what whoever gave the option asked for.
        """
        _text = '\n'.join(_read(os.path.join(str(self._config.rootpath), re.sub(r':\d+$', '', _p)))
                          for _p in place.split('、'))
        for _origin in (COMMAND, ENVIRONMENT):
            for _arg in self._args[_origin]:
                _name = _arg.partition('=')[0]
                if not _name.startswith('--'):
                    continue
                _word = re.escape(_name[2:]).replace(r'\-', '[-_]')
                if not _text or re.search(r'(?<![\w-])(?:--)?{}(?![\w-])'.format(_word), _text):
                    return _origin, '{}（{}）'.format(what, _name), place
        return CODE, what, place


def environment() -> List[str]:
    """PYTEST_ADDOPTS, to be asked for before the run: a conftest.py may write to the environment as well."""
    try:
        return shlex.split(os.environ.get('PYTEST_ADDOPTS') or '')
    except ValueError:
        return []


def resolve(config, noted_: Iterable[Sequence], given: Sequence[str] = (), given_env: Sequence[str] = ()) -> List[Dict[str, Any]]:
    """
    What was left out, for RunResult.left_out: one entry for each who did it.

    :param noted_: Watcher.raw, of this process or of the workers. Every worker collects the same: what several
                   of them tell is one thing.
    :param given:  the arguments of the command line, without those the framework adds itself.
    :param given_env: those of the environment(), before the run.
    """
    _raw = {}
    for _how, _what, _place, _kind, _names in noted_:
        _raw.setdefault((_how, _what, _place, _kind), {}).update(dict.fromkeys(_names))
    if not _raw:
        return []
    _sources, _out = _Sources(config, given, given_env), []
    for (_how, _what, _place, _kind), _names in _raw.items():
        _origin, _by, _where = (_sources.option(_what) if _how == 'option' else _sources.ini(_what) if _how == 'ini'
                                else (SKIP, _what, '') if _how == 'skip' else _sources.code(_what, _place))
        _out.append(entry(_by, _where, _origin, _kind, list(_names)))
    return _out


def chosen(config, entries: Sequence[Dict[str, Any]], given: Sequence[str] = (), given_env: Sequence[str] = ()) -> bool:
    """
    Whether whoever started the run chose a part of it: RunResult.narrowed.

    Also when the configuration was first, and left `-k` nothing to leave out: what is missing then may be what
    they did not want either.
    """
    if narrows(entries) or not unasked(entries):
        return narrows(entries)
    _sources = [_parsed(config, _args) for _args in (given, given_env)]
    return any(getattr(_s, _dest, None) for _s in _sources for _dest in _OPTIONS.values())


def scope(config, given: Sequence[str] = ()) -> List[str]:
    """
    What the run was asked to run, as paths and nodes from the root the case names start at. Empty: not known.

    `testpaths` is not the scope but a choice within it: changed to a smaller directory, it leaves cases out.
    Without a configuration file pytest takes its root from the arguments, and names are not comparable.
    """
    if config.inipath is None or any(str(_g).startswith('--rootdir') for _g in given):
        return []
    _out, _dir = [], str(config.invocation_params.dir)
    _asked = config.args if config.args_source is config.ArgsSource.ARGS else [_dir]
    for _arg in _asked:
        _file, *_nodes = str(_arg).split('::')
        _path = os.path.normpath(os.path.join(_dir, _file))
        _relative = os.path.relpath(_path, str(config.rootpath)).replace(os.sep, '/')
        if not os.path.exists(_path) or _relative.startswith('..'):
            return []
        _out.append('::'.join([_relative] + _nodes))
    return _out


__all__ = ['Watcher', 'watch', 'whose', 'noted', 'environment', 'overwritten', 'resolve', 'chosen', 'scope']
