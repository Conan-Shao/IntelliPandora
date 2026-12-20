#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Ways of writing a test that fail only when another run shares the machine.

Each was found the hard way (A4 of decision 33): a test passed alone and
failed beside a second run of the suite, under load. This checks test/ for
two of them (decision 34 §A4):

1. Killing by a fixed name -- `pkill -f`, `killall` -- followed by a
   literal, an f-string with nothing in its braces, or a name only ever
   bound to one string in its function or module. Every run on the machine
   matches it: one run killed the other's processes in their wait. Mark
   what you start with something of this run's own (a uuid) and kill that.

2. A port found free, closed, and used as one nobody listens on: returned or
   yielded out of the `with` block that closes it, read after that block, or
   closed with close() and no yield between -- a socket held while the test
   uses its port, in the block or in a fixture until its teardown, is what
   `closed_port()` does and passes. It is free only at that moment: another process is given it, or a connection is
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


def _literal(node: ast.AST):
    """The text of a string constant, or of an f-string with nothing in its braces; None for anything else."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr) and all(isinstance(v, ast.Constant) for v in node.values):
        return ''.join(str(v.value) for v in node.values)
    return None


def _scopes(tree: ast.AST):
    """The module and each function in it, each with the nodes that belong to it and not to a function inside."""
    _todo = [tree]
    while _todo:
        _scope = _todo.pop()
        _own, _stack = [], list(ast.iter_child_nodes(_scope))
        while _stack:
            _n = _stack.pop()
            if isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                _todo.append(_n)
                continue
            _own.append(_n)
            _stack.extend(ast.iter_child_nodes(_n))
        yield _scope, _own


def _constants(nodes) -> dict:
    """Names every assignment among `nodes` binds to one and the same string: `HOG = 'while :; do :; done'`."""
    _values, _other = {}, set()
    for _n in nodes:
        if isinstance(_n, (ast.Assign, ast.AnnAssign)):
            _targets = _n.targets if isinstance(_n, ast.Assign) else [_n.target]
            _text = _literal(_n.value) if _n.value is not None else None
            for _t in _targets:
                if not isinstance(_t, ast.Name):
                    continue
                if _text is None or _values.get(_t.id, _text) != _text:
                    _other.add(_t.id)
                else:
                    _values[_t.id] = _text
    for _n in nodes:                                    # bound some other way too: not a constant
        if isinstance(_n, (ast.AugAssign, ast.For, ast.comprehension, ast.NamedExpr, ast.withitem)):
            _t = getattr(_n, 'target', None) or getattr(_n, 'optional_vars', None)
            for _x in ast.walk(_t) if _t is not None else ():
                if isinstance(_x, ast.Name):
                    _other.add(_x.id)
    return {_k: _v for _k, _v in _values.items() if _k not in _other}


def _fixed(node: ast.AST, constants: dict) -> bool:
    _text = _literal(node)
    if _text is None and isinstance(node, ast.Name):
        _text = constants.get(node.id)
    return _text is not None and not _text.startswith('-')


def _program(node: ast.AST) -> str:
    _text = _literal(node)
    return _text.rsplit('/', 1)[-1] if _text else ''


def _kills(tree: ast.AST):
    """(line, what) of each kill by a fixed name in a call's arguments: a literal, or a name bound to one."""
    _module = None
    for _scope, _own in _scopes(tree):
        _known = _constants(_own)
        if _scope is tree:
            _module = _known
        _known = dict(_module or {}, **_known) if _scope is not tree else _known
        for _call in (n for n in _own if isinstance(n, ast.Call)):
            for _arg in list(_call.args) + [k.value for k in _call.keywords]:
                if isinstance(_arg, (ast.List, ast.Tuple)) and _arg.elts:
                    if _program(_arg.elts[0]) in KILLERS:
                        _names = [e for e in _arg.elts[1:] if not (_literal(e) or 'x').startswith('-')]
                        if _names and all(_fixed(e, _known) for e in _names):
                            yield _arg.lineno, '{} by a fixed name'.format(_program(_arg.elts[0]))
                        continue
                    _strings = list(_arg.elts)
                else:
                    _strings = [_arg]
                for _s in _strings:
                    _text = _literal(_s)
                    if _text is not None and SHELL_KILL.search(_text):
                        yield _s.lineno, 'a shell command that kills by a fixed name'


def _socket_names(tree: ast.AST) -> set:
    """What `socket.socket` is called in this file: `socket`, or the name `from socket import socket as ...` gives."""
    _names = {'socket'}
    for _node in ast.walk(tree):
        if isinstance(_node, ast.ImportFrom) and _node.module == 'socket':
            _names.update(_a.asname or _a.name for _a in _node.names if _a.name == 'socket')
    return _names


def _is_socket(node: ast.AST, names=frozenset(('socket',))) -> bool:
    """`socket.socket(...)`, a bare call of a name it was imported as, or either inside `closing(...)`."""
    if not isinstance(node, ast.Call):
        return False
    _f = node.func
    if (isinstance(_f, ast.Attribute) and _f.attr == 'closing') or (isinstance(_f, ast.Name) and _f.id == 'closing'):
        return bool(node.args) and _is_socket(node.args[0], names)
    return (isinstance(_f, ast.Attribute) and _f.attr == 'socket') or (isinstance(_f, ast.Name) and _f.id in names)


def _method_calls(nodes, name: str, method: str):
    for _n in nodes:
        if isinstance(_n, ast.Call) and isinstance(_n.func, ast.Attribute) and _n.func.attr == method and \
                isinstance(_n.func.value, ast.Name) and _n.func.value.id == name:
            yield _n


def _binds_port_zero(call: ast.Call) -> bool:
    """`bind((host, 0))`, an IPv6 `bind((host, 0, flow, scope))` too."""
    return bool(call.args) and isinstance(call.args[0], ast.Tuple) and len(call.args[0].elts) >= 2 and \
        isinstance(call.args[0].elts[1], ast.Constant) and call.args[0].elts[1].value == 0


def _closed_ports(tree: ast.AST):
    """
    (line, what) of each socket bound to a free port, closed without listening, and the port used after:
    returned or yielded from the with block that closes it, or read after the block; or, closed by
    close(), with no yield between -- a fixture that holds it while the test runs is what closed_port() does.
    """
    _names = _socket_names(tree)
    for _scope, _own in _scopes(tree):
        for _node in (n for n in _own if isinstance(n, (ast.With, ast.AsyncWith))):
            _inside = [n for n in _own if _node.lineno < getattr(n, 'lineno', 0) <= _node.end_lineno]
            for _item in _node.items:
                if not (_is_socket(_item.context_expr, _names) and isinstance(_item.optional_vars, ast.Name)):
                    continue
                _name = _item.optional_vars.id
                _binds = [c for c in _method_calls(_inside, _name, 'bind') if _binds_port_zero(c)]
                if not _binds or list(_method_calls(_inside, _name, 'listen')):
                    continue
                _out = {_name} | {n.id for n in _inside if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
                _leaves = any(isinstance(n, (ast.Return, ast.Yield, ast.YieldFrom)) for n in _inside) or any(
                    isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id in _out and
                    n.lineno > _node.end_lineno for n in _own)
                if _leaves:
                    yield _binds[0].lineno, 'a free port closed again at the end of the with block'
        _made = {t.id for a in _own if isinstance(a, ast.Assign) and _is_socket(a.value, _names)
                 for t in a.targets if isinstance(t, ast.Name)}
        for _name in sorted(_made):
            _binds = [c for c in _method_calls(_own, _name, 'bind') if _binds_port_zero(c)]
            _closes = list(_method_calls(_own, _name, 'close'))
            if not _binds or not _closes or list(_method_calls(_own, _name, 'listen')):
                continue
            _held = any(isinstance(n, (ast.Yield, ast.YieldFrom)) and
                        _binds[0].lineno < n.lineno < max(c.lineno for c in _closes) for n in _own)
            if not _held:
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
    for _line, _what in list(_kills(_tree)) + list(_closed_ports(_tree)):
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
