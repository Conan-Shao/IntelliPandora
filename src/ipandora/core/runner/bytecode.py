# -*- coding: utf-8 -*-
"""
@File  : bytecode.py
@Time  : 2027-01-02

Whose bytecode a run may trust.

The suite's own code is compiled afresh at every run, and nothing of it is written back: see `redirect`. That was done
for every import there was, so a run with one case compiled 445 modules of Playwright, Selenium and the standard library
-- 0.8 s -- and threw them away. What is installed changes when it is installed: it keeps the bytecode it has.
"""
import importlib.machinery
import importlib.util
import marshal
import os
import sys
import sysconfig
from typing import Any, Dict, Optional

_INSTALLED_IN = ('site-packages', 'dist-packages')
_STDLIB = tuple({os.path.realpath(sysconfig.get_path(_k)) + os.sep for _k in ('stdlib', 'platstdlib')})


def installed(path: str) -> bool:
    """Of a package someone installed, or of Python itself: not of the suite, nor of anything checked out beside it."""
    return bool(set(_INSTALLED_IN) & set(path.split(os.sep))) or os.path.realpath(path).startswith(_STDLIB)


class _Loader(importlib.machinery.SourceFileLoader):
    """
    The loader Python uses, with the .pyc where it was before the run began. By the two methods it reads and compiles
    with, not by changing sys.pycache_prefix for a moment: another thread may be importing a test module.
    """

    def __init__(self, name: str, path: str, prefix: Optional[str], writes: bool):
        super().__init__(name, path)
        self._prefix, self._writes = prefix, writes

    def _kept(self, pyc: str) -> str:
        _dir, _name = os.path.dirname(os.path.abspath(self.path)), os.path.basename(pyc)
        if self._prefix is None:
            return os.path.join(_dir, '__pycache__', _name)
        return os.path.join(self._prefix, os.path.splitdrive(_dir)[1].lstrip(os.sep), _name)

    def get_data(self, path):
        # and the source, and any data file of the package somebody asks for
        return super().get_data(self._kept(path) if path == importlib.util.cache_from_source(self.path) else path)

    def source_to_code(self, data, path, **kwargs):
        # asked for when there is no .pyc that fits: kept for the next run, as an import outside one does
        _code = super().source_to_code(data, path, **kwargs)
        if self._writes:
            _stat = self.path_stats(self.path)
            _head = importlib.util.MAGIC_NUMBER + b''.join(
                (int(_n) & 0xFFFFFFFF).to_bytes(4, 'little') for _n in (0, _stat['mtime'], _stat['size']))
            # what cannot be written is not: set_data() says nothing of a directory it may not write to
            self.set_data(self._kept(importlib.util.cache_from_source(self.path)), _head + marshal.dumps(_code))
        return _code


class _InstalledFinder:
    """On sys.meta_path just before the one that looks along sys.path, whose answers it passes on."""

    def __init__(self, prefix: Optional[str], writes: bool):
        self.prefix, self.writes = prefix, writes

    def find_spec(self, name, path=None, target=None):
        _spec = importlib.machinery.PathFinder.find_spec(name, path, target)
        if _spec is None or type(_spec.loader) is not importlib.machinery.SourceFileLoader \
                or not installed(_spec.origin or ''):
            return None
        _spec.loader = _Loader(_spec.loader.name, _spec.loader.path, self.prefix, self.writes)
        _spec.cached = _spec.loader._kept(_spec.cached) if _spec.cached else None
        return _spec


def redirect(directory: str) -> Dict[str, Any]:
    """
    From here on the suite's modules are compiled from source, with their bytecode looked for in `directory` and none
    written. Hand what this returns to restore().

    In a directory of its own, for the assertion-pass hook is compiled into a test module: pytest reuses the one in
    __pycache__ without asking which options made it, and asserts of a module first run by plain `pytest` went
    unrecorded. And none written, for a .pyc is trusted when the source's mtime (whole seconds) and size match: a test
    edited within a second from `== 1` to `== 2` -- an agent at work through the MCP server -- kept its old verdict.
    """
    _before = {'prefix': sys.pycache_prefix, 'nowrite': sys.dont_write_bytecode, 'finder': None}
    if not any(isinstance(_f, _InstalledFinder) for _f in sys.meta_path):        # a run inside a run has the outer one's
        _before['finder'] = _InstalledFinder(sys.pycache_prefix, not sys.dont_write_bytecode)
        _at = next((_i for _i, _f in enumerate(sys.meta_path) if _f is importlib.machinery.PathFinder), len(sys.meta_path))
        sys.meta_path.insert(_at, _before['finder'])
    sys.pycache_prefix, sys.dont_write_bytecode = directory, True
    return _before


def restore(before: Dict[str, Any]) -> None:
    sys.pycache_prefix, sys.dont_write_bytecode = before['prefix'], before['nowrite']
    if before['finder'] in sys.meta_path:
        sys.meta_path.remove(before['finder'])


__all__ = ['redirect', 'restore', 'installed']
