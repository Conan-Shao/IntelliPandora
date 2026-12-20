#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Ways of writing a test that fail only when another run shares the machine.

Each was found the hard way (A4 of decision 33): a test passed alone and
failed beside a second run of the suite, under load. This checks test/ for
two of them (decision 34 §A4):

1. Killing by a fixed name -- `pkill -f`, `killall` -- followed by a
   literal or a module-level string constant. Every run on the machine
   matches it: one run killed the other's processes in their wait. Mark
   what you start with something of this run's own (a uuid) and kill that.

2. A port found free, closed, and used as one nobody listens on. It is free
   only at that moment: another process is given it, or a connection is
   given it as its own port and reaches itself, and a test that expected a
   refusal gets an answer. Use `test/ports.py`'s `closed_port()`, which
   keeps it bound and never listening.

Sometimes the port really is to be handed over -- to a server the test
starts, which binds it itself. Say so on the line, or the line above, as
`# test-pattern ok: <why>`; a mark without a reason does not count, as
`# nosec` without one does not (scripts/security_report.py).

A third way -- sizing the work from one timing taken under load -- cannot
be told from the code; the developer guide says how to avoid it.

AST-based: a comment or a docstring that mentions pkill is not a call.

Usage: check_test_patterns.py [path ...]     (default: test/)
"""
import ast
import pathlib
import re
import sys

KILLERS = ('pkill', 'killall')
SHELL_KILL = re.compile(r'(?:^|[;&|(]\s*|\s)(?:\S*/)?(?:pkill|killall)\s+(?:-\S+\s+)*[^\s\-$`]')
"""A shell command that kills by what follows: quoted or not, unless it is a variable (`$MARK`)."""
MARK = re.compile(r'#\s*test-pattern ok:\s*(?P<why>.*)$')
MIN_REASON = 10
"""Characters a reason needs: `# test-pattern ok: ok` says nothing."""


def _constants(tree: ast.AST) -> dict:
    """Module-level names bound to a string constant: `HOG = 'while :; do :; done'`."""
    _out = {}
    for _node in getattr(tree, 'body', []):
        if isinstance(_node, ast.Assign) and isinstance(_node.value, ast.Constant) and \
                isinstance(_node.value.value, str):
            for _t in _node.targets:
                if isinstance(_t, ast.Name):
                    _out[_t.id] = _node.value.value
    return _out


def _fixed(node: ast.AST, constants: dict) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str) and not node.value.startswith('-')
    return isinstance(node, ast.Name) and node.id in constants and not constants[node.id].startswith('-')


def _program(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.rsplit('/', 1)[-1]
    return ''


def _kills(tree: ast.AST, constants: dict):
    """(line, what) of each kill by a fixed name in a call's arguments."""
    for _call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
        for _arg in list(_call.args) + [k.value for k in _call.keywords]:
            if isinstance(_arg, (ast.List, ast.Tuple)) and _arg.elts:
                if _program(_arg.elts[0]) in KILLERS:
                    _names = [e for e in _arg.elts[1:] if not (isinstance(e, ast.Constant) and
                                                                isinstance(e.value, str) and e.value.startswith('-'))]
                    if _names and all(_fixed(e, constants) for e in _names):
                        yield _arg.lineno, '{} by a fixed name'.format(_program(_arg.elts[0]))
                    continue
                _strings = [e for e in _arg.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
            elif isinstance(_arg, ast.Constant) and isinstance(_arg.value, str):
                _strings = [_arg]
            else:
                continue
            for _s in _strings:
                if SHELL_KILL.search(_s.value):
                    yield _s.lineno, 'a shell command that kills by a fixed name'


def _socket_names(tree: ast.AST) -> set:
    """What `socket.socket` is called in this file: `socket`, or the name `from socket import socket as ...` gives."""
    _names = {'socket'}
    for _node in ast.walk(tree):
        if isinstance(_node, ast.ImportFrom) and _node.module == 'socket':
            _names.update(_a.asname or _a.name for _a in _node.names if _a.name == 'socket')
    return _names


def _is_socket(node: ast.AST, names=frozenset(('socket',))) -> bool:
    """`socket.socket(...)`, or a bare call of a name `socket.socket` was imported as."""
    if not isinstance(node, ast.Call):
        return False
    _f = node.func
    return (isinstance(_f, ast.Attribute) and _f.attr == 'socket') or (isinstance(_f, ast.Name) and _f.id in names)


def _method_calls(body, name: str, method: str):
    for _n in ast.walk(ast.Module(body=list(body), type_ignores=[])):
        if isinstance(_n, ast.Call) and isinstance(_n.func, ast.Attribute) and _n.func.attr == method and \
                isinstance(_n.func.value, ast.Name) and _n.func.value.id == name:
            yield _n


def _binds_port_zero(call: ast.Call) -> bool:
    return bool(call.args) and isinstance(call.args[0], ast.Tuple) and len(call.args[0].elts) == 2 and \
        isinstance(call.args[0].elts[1], ast.Constant) and call.args[0].elts[1].value == 0


def _closed_ports(tree: ast.AST):
    """(line, what) of each socket bound to a free port and closed without listening."""
    _names = _socket_names(tree)
    for _node in ast.walk(tree):
        if isinstance(_node, (ast.With, ast.AsyncWith)):
            for _item in _node.items:
                if _is_socket(_item.context_expr, _names) and isinstance(_item.optional_vars, ast.Name):
                    _name = _item.optional_vars.id
                    _binds = [c for c in _method_calls(_node.body, _name, 'bind') if _binds_port_zero(c)]
                    if _binds and not list(_method_calls(_node.body, _name, 'listen')):
                        yield _binds[0].lineno, 'a free port closed again at the end of the with block'
        elif isinstance(_node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _made = {t.id for a in ast.walk(_node) if isinstance(a, ast.Assign) and _is_socket(a.value, _names)
                     for t in a.targets if isinstance(t, ast.Name)}
            for _name in sorted(_made):
                _binds = [c for c in _method_calls(_node.body, _name, 'bind') if _binds_port_zero(c)]
                if _binds and list(_method_calls(_node.body, _name, 'close')) and \
                        not list(_method_calls(_node.body, _name, 'listen')):
                    yield _binds[0].lineno, 'a free port closed again with close()'


def findings_in(path: pathlib.Path):
    """(line, what, reason or None) of each place, with the reason it is marked with when it is."""
    _source = path.read_text(encoding='utf-8')
    try:
        _tree = ast.parse(_source, filename=str(path))
    except SyntaxError as exc:
        return [(exc.lineno or 0, 'could not parse: {}'.format(exc), None)]
    _lines = _source.splitlines()

    def _reason(line: int):
        for _n in (line, line - 1):
            if 1 <= _n <= len(_lines):
                _m = MARK.search(_lines[_n - 1])
                if _m:
                    return _m.group('why').strip()
        return None
    _out = []
    _seen = set()
    for _line, _what in list(_kills(_tree, _constants(_tree))) + list(_closed_ports(_tree)):
        if (_line, _what) in _seen:
            continue
        _seen.add((_line, _what))
        _out.append((_line, _what, _reason(_line)))
    return sorted(_out)


def main(argv=None) -> int:
    _paths = [pathlib.Path(p) for p in (argv if argv is not None else sys.argv[1:])] or [pathlib.Path('test')]
    _files = sorted(f for p in _paths for f in ([p] if p.is_file() else p.rglob('*.py')))
    _bad, _marked = [], []
    for _file in _files:
        for _line, _what, _why in findings_in(_file):
            if _why is not None and len(_why) >= MIN_REASON:
                _marked.append('{}:{}: {}（{}）'.format(_file, _line, _what, _why))
            else:
                _bad.append('{}:{}: {}{}'.format(_file, _line, _what, '' if _why is None else
                                                 '；`# test-pattern ok:` 后面要写明理由'))
    for _m in _marked:
        print('带理由：' + _m)
    for _b in _bad:
        print(_b, file=sys.stderr)
    if _bad:
        print('\n{} 处测试写法在另一份运行同时进行时会出错：按固定名字杀进程，或把关掉的空闲端口当作没人在听'
              '（用 test/ports.py 的 closed_port()）。确实要这样写的，在那一行或上一行写 '
              '`# test-pattern ok: 理由`。见 scripts/check_test_patterns.py'.format(len(_bad)), file=sys.stderr)
        return 1
    print('OK: {} 个文件，没有按固定名字杀进程、没有关掉再用的空闲端口（{} 处带理由）'.format(len(_files), len(_marked)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
