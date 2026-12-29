# -*- coding: utf-8 -*-
"""
@File  : watch.py
@Time  : 2026-12-29

A command that ends halfway is never a success (docs/design/decisions/37 §A1).

`ipandora run` runs the cases in its own process, so whatever ends the process
ends the run: `os._exit(0)` in a case, or in the code it tests, stopped the
suite where it stood with exit code 0 and no report -- green, in CI. A
segmentation fault or the kernel's out-of-memory killer left no report either.

So the command is run by a child, forked before anything is loaded, and this
process waits. It costs a fork. When the child ends without having said it was
done, its journal (utils/journal.py) says how far it got, and the report is
written here from that.

The child is the same program in the same terminal: a debugger, Ctrl-C and
output work as they did. It does not outlive this process.

Not watched: on Windows, which has no fork; under a debugger or coverage, which
follow this process; with IPANDORA_NO_WATCH=1. os._exit() from the case itself
is caught there too, by the runner (core/runner/plugin.py).
"""
import os
import signal
import sys
from typing import Any, Callable, Dict, List, Optional

from ipandora.utils import journal

WATCHED = ('run', 'eval')
OFF_VAR = 'IPANDORA_NO_WATCH'
FOLLOWERS = ('coverage', 'pydevd', 'debugpy', 'bdb')
"""Modules that, when loaded already, follow this process: they would see nothing of the child, or lose its data."""


def command_of(argv: List[str]) -> str:
    """The subcommand: the first argument that is no option."""
    return next((_a for _a in argv[1:] if not _a.startswith('-')), '')


def watchable(argv: List[str]) -> bool:
    return (hasattr(os, 'fork') and command_of(argv) in WATCHED and not os.environ.get(OFF_VAR)
            and sys.gettrace() is None and not any(_m in sys.modules for _m in FOLLOWERS))


def exit_code(value: Any) -> int:
    """What sys.exit(value) makes the process return."""
    return 0 if value is None else value if isinstance(value, int) else 1


def _end_with(parent: int) -> None:
    """
    This process goes when `parent` does. A caller that kills the command -- subprocess.run(timeout=) --
    kills the process it started, and would wait for ever on the output of the one it does not know.
    """
    try:
        import ctypes
        _pr_set_pdeathsig = 1
        if ctypes.CDLL(None, use_errno=True).prctl(_pr_set_pdeathsig, signal.SIGKILL, 0, 0, 0) != 0:
            raise OSError('prctl')
        if os.getppid() != parent:
            os._exit(1)                      # it went before we asked
    except (ImportError, OSError, AttributeError):
        # no prctl: macOS
        import threading
        import time

        def _look():
            while os.getppid() == parent:
                time.sleep(0.5)
            os.kill(os.getpid(), signal.SIGKILL)
        threading.Thread(target=_look, name='ipandora-watch', daemon=True).start()


def _in_the_foreground() -> bool:
    """Whether Ctrl-C reaches this process group from a terminal: the child has it already then."""
    try:
        _tty = os.open('/dev/tty', os.O_RDONLY | os.O_NOCTTY)
    except OSError:
        return False
    try:
        return os.tcgetpgrp(_tty) == os.getpgrp()
    except OSError:
        return False
    finally:
        os.close(_tty)


def _wait(child: int) -> int:
    """The child's exit code, negative for the signal that ended it. A signal to this process is passed on."""
    def _pass_on(number, frame):
        if number == signal.SIGINT and _in_the_foreground():
            return
        try:
            os.kill(child, number)
        except ProcessLookupError:
            pass
    _before = {_s: signal.signal(_s, _pass_on) for _s in (signal.SIGINT, signal.SIGTERM)}
    try:
        return os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    finally:
        for _s, _handler in _before.items():
            signal.signal(_s, _handler)


def supervised(main: Callable[[], Any]) -> None:
    """Run `main`, watched when the command is one that is: then only the child comes back from here."""
    if not watchable(sys.argv):
        main()
        return
    for _stream in (sys.stdout, sys.stderr):
        _stream.flush()                      # or what is in it is written twice
    _parent = os.getpid()
    try:
        _journal = journal.Journal()
        _child = os.fork()
    except OSError as exc:
        # nowhere to write, no process to be had: the cases can be run all the same
        print('  WARN  运行没有看护，中途结束时看不出来：{}'.format(exc), file=sys.stderr)
        main()
        return
    if _child == 0:
        _end_with(_parent)
        journal.offer(_journal.mine())
        _code = 1
        try:
            main()
            _code = 0
        except SystemExit as exc:
            _code = exit_code(exc.code)
            raise
        finally:
            _journal.write('done', code=_code)
        return
    try:
        _ended = _wait(_child)
        _entries = _journal.read()
    finally:
        _journal.close()
    _done = next((_e for _e in reversed(_entries) if _e.get('what') == 'done'), None)
    if _done is not None:
        # the code it ended with, and at least the one it meant to: os._exit(0) in an atexit hook is no verdict
        sys.exit(128 - _ended if _ended < 0 else _ended or _done.get('code') or 0)
    sys.exit(unfinished(_entries, _ended))


def how(ended: int) -> str:
    """How a process ended, for a person."""
    if ended >= 0:
        return '进程以退出码 {} 提前结束：有代码直接结束了进程（os._exit，或者 C 代码里的 exit）'.format(ended)
    try:
        _name = signal.Signals(-ended).name
    except ValueError:
        _name = 'signal {}'.format(-ended)
    _why = {'SIGKILL': '常见的原因是内存不足，系统日志（dmesg）里会有记录', 'SIGSEGV': '段错误，出在某个 C 扩展里',
            'SIGTERM': '有人或者 CI 要它停下', 'SIGABRT': 'C 代码主动中止', 'SIGBUS': '内存访问错误'}.get(_name, '')
    return '进程被 {} 结束{}'.format(_name, '：' + _why if _why else '')


def unfinished(entries: List[Dict[str, Any]], ended: int, argv: Optional[List[str]] = None) -> int:
    """The child went without finishing: say so, with the report of what it did when it was running cases."""
    _why = how(ended)
    print('\n  ERROR  没有做完就结束了。{}'.format(_why), file=sys.stderr)
    if not any(_e.get('what') == 'run' for _e in entries):
        return 1
    from ipandora.core.runner import progress
    from ipandora.run.commandmanager import CommandManager
    _manager = CommandManager()
    _options = _manager.ap.parse_args((argv or sys.argv)[1:])
    _options.logger = _manager
    _result = progress.rebuild(entries, _why)
    if not _options.no_store:
        from ipandora.core.runner import store
        store.save(_result)
    try:
        _manager.cmd.cmd_map['run'].finish(_result, _options)
    except SystemExit as exc:
        return exit_code(exc.code) or 1
    return 1


__all__ = ['supervised', 'watchable', 'unfinished', 'how', 'WATCHED', 'OFF_VAR']
