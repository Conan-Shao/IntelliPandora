#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Every public function that gives a judgement has a test of it with nothing to judge.

    python scripts/check_judgements.py            # what is missing, exit 1 if anything is
    python scripts/check_judgements.py --list     # every judgement found, and the tests that cover it

"No item is wrong" holds over no items, and "the secret never left" over a
harness that recorded nothing. Mutation testing does not find these: it asks
whether what the code does is tested, not whether it guards against what it
does not see (docs/design/decisions/36 §A3). So the question is asked of each
judgement, by name, and a new one cannot be added without an answer.

A judgement is a public function or method under src/ipandora whose return
annotation names Check or Graded, or whose body makes one, itself or through
a private function of its module. A test answers for
it with `@nothing_to_judge('ipandora.core.assertion.http:status_ok')`
(test/nothing.py): it has to use the function by its name, and to assert
something. What the answer is -- it fails, it is a gap, it refuses the call,
it holds and that is right -- is the test's to say.
"""
import argparse
import ast
import glob
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAKES = {'Check', 'Graded', 'passed', 'failed', 'gap'}
"""Calling one of these makes a judgement."""
RETURNS = {'Check', 'Graded'}
MARK = 'nothing_to_judge'

EXEMPT = {
    'ipandora.core.assertion.check:passed': 'builds the judgement the caller has already made',
    'ipandora.core.assertion.check:failed': 'builds the judgement the caller has already made',
    'ipandora.core.assertion.check:gap': 'says that nothing was judged',
    'ipandora.core.consistency:checker': 'a precondition: skips the case when the checker is not there',
    'ipandora.core.stack:docker': 'a precondition: skips the case when Docker is not there',
    'ipandora.core.eval.standard:Setup.mask_check': 'masks a judgement, makes none',
    'ipandora.core.web:install': 'records what an expect() of Playwright judged',
    'ipandora.core.runner.plugin:pytest_assertion_pass': 'records an assert of the case that held',
    'ipandora.core.runner.plugin:pytest_runtest_makereport': 'records an assert of the case that failed',
    'ipandora.core.runner.plugin:pytest_configure': 'records what pytest.raises and pytest.warns judged',
}
"""Found by the rule and not a judgement about a system, with why."""


def _functions(tree: ast.AST, prefix: str = ''):
    for _node in ast.iter_child_nodes(tree):
        if isinstance(_node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield prefix + _node.name, _node
        elif isinstance(_node, ast.ClassDef):
            yield from _functions(_node, prefix + _node.name + '.')
        elif isinstance(_node, (ast.If, ast.Try)):
            yield from _functions(_node, prefix)


def _public(name: str) -> bool:
    return not any(_p.startswith('_') and not (_p.startswith('__') and _p.endswith('__')) for _p in name.split('.'))


def _named(node) -> set:
    """Every name in an expression, those in a string annotation too."""
    _out = set()
    for _n in ast.walk(node):
        if isinstance(_n, ast.Name):
            _out.add(_n.id)
        elif isinstance(_n, ast.Attribute):
            _out.add(_n.attr)
        elif isinstance(_n, ast.Constant) and isinstance(_n.value, str):
            try:
                _out |= _named(ast.parse(_n.value, mode='eval'))
            except SyntaxError:
                pass
    return _out


def _calls(node) -> set:
    """What is called in a function, by its last name."""
    return {_n.func.id if isinstance(_n.func, ast.Name) else _n.func.attr for _n in ast.walk(node)
            if isinstance(_n, ast.Call) and isinstance(_n.func, (ast.Name, ast.Attribute))}


def _makes(node) -> bool:
    """Whether a function makes a judgement itself. `result.failed()` is a method of something else."""
    if node.returns is not None and _named(node.returns) & RETURNS:
        return True
    for _n in ast.walk(node):
        if isinstance(_n, ast.Call):
            _f = _n.func
            if isinstance(_f, ast.Name) and _f.id in MAKES or isinstance(_f, ast.Attribute) and (
                    _f.attr in RETURNS or _f.attr in MAKES and getattr(_f.value, 'id', '') in ('check', 'assertion')):
                return True
    return False


def _private_makers(functions: list) -> set:
    """The private functions and methods of a module that make one, themselves or through another."""
    _private = [(_name.split('.')[-1], _node) for _name, _node in functions if not _public(_name.split('.')[-1])]
    _out = {_name for _name, _node in _private if _makes(_node)}
    while True:
        _more = {_name for _name, _node in _private if _calls(_node) & _out} - _out
        if not _more:
            return _out
        _out |= _more


def judgements(root: str) -> dict:
    """{'ipandora.core.cli:exit_is': 'src/ipandora/core/cli.py:487'} for every judgement under `root`/src."""
    _found = {}
    for _path in sorted(glob.glob(os.path.join(root, 'src', 'ipandora', '**', '*.py'), recursive=True)):
        _rel = os.path.relpath(_path, root).replace(os.sep, '/')
        if '/templates/' in _rel:
            continue
        with open(_path, encoding='utf-8') as _f:
            _tree = ast.parse(_f.read(), _rel)
        _all = list(_functions(_tree))
        _makers = _private_makers(_all)
        _module = _rel[len('src/'):-len('.py')].replace('/', '.')
        _module = _module[:-len('.__init__')] if _module.endswith('.__init__') else _module
        for _name, _node in _all:
            if _public(_name) and (_makes(_node) or _calls(_node) & _makers):
                _found['{}:{}'.format(_module, _name)] = '{}:{}'.format(_rel, _node.lineno)
    return _found


def _asserts(node) -> bool:
    return any(isinstance(_n, ast.Assert) for _n in ast.walk(node)) or bool(_calls(node) & {'raises'})


def answers(root: str):
    """({judgement: [where its tests are]}, [problems with the marks themselves])."""
    _covered, _problems = {}, []
    for _path in sorted(glob.glob(os.path.join(root, 'test', '**', 'test_*.py'), recursive=True)):
        with open(_path, encoding='utf-8') as _f:
            _source = _f.read()
        if MARK not in _source:
            continue
        _rel = os.path.relpath(_path, root).replace(os.sep, '/')
        for _name, _node in _functions(ast.parse(_source, _rel)):
            for _mark in _node.decorator_list:
                if not (isinstance(_mark, ast.Call) and getattr(_mark.func, 'id', '') == MARK):
                    continue
                _where = '{}:{}'.format(_rel, _node.lineno)
                if not _name.split('.')[-1].startswith('test'):
                    _problems.append('{}: {} is not a test'.format(_where, _name))
                if not _asserts(_node):
                    _problems.append('{}: {} asserts nothing'.format(_where, _name))
                _uses = set()
                # in its body, or in what it is parametrized with
                for _part in _node.body + [_d for _d in _node.decorator_list if _d is not _mark]:
                    _uses |= _named(_part)
                for _arg in _mark.args:
                    if not (isinstance(_arg, ast.Constant) and isinstance(_arg.value, str)):
                        _problems.append('{}: the judgements are named by string literals'.format(_where))
                        continue
                    _called = _arg.value.split(':')[-1].split('.')[-1]
                    if not _called.startswith('__') and _called not in _uses:
                        _problems.append('{}: {} never uses {}'.format(_where, _name, _called))
                    _covered.setdefault(_arg.value, []).append(_where)
    return _covered, _problems


def problems(found: dict, covered: dict, exempt: dict = EXEMPT, ai: bool = True) -> list:
    """`ai`: whether src/ipandora/ai is there; the framework is tested without it too."""
    _out = ['{}: {} gives a judgement, and no test says what it is when there is nothing to judge'.format(_at, _name)
            for _name, _at in sorted(found.items()) if _name not in covered and _name not in exempt]
    _out += ['{}: {} is no judgement of the framework'.format(', '.join(_at), _name)
             for _name, _at in sorted(covered.items())
             if _name not in found and (ai or not _name.startswith('ipandora.ai.'))]
    _out += ['EXEMPT names {}, which is not there any more'.format(_name) for _name in sorted(exempt) if _name not in found]
    return _out


def main(argv: list) -> int:
    _parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    _parser.add_argument('--root', default=REPO)
    _parser.add_argument('--list', action='store_true')
    _options = _parser.parse_args(argv)
    _found = judgements(_options.root)
    _covered, _marks = answers(_options.root)
    if _options.list:
        for _name in sorted(_found):
            print('{}  {}'.format(_name, ', '.join(_covered.get(_name, ())) or EXEMPT.get(_name, 'MISSING')))
    _problems = _marks + problems(_found, _covered, ai=os.path.isdir(os.path.join(_options.root, 'src', 'ipandora', 'ai')))
    for _problem in _problems:
        print(_problem, file=sys.stderr)
    if _problems:
        print('\nWrite the test: call it with nothing -- an empty list, a result that recorded nothing, no baseline --\n'
              'and mark it @{}(...) (test/nothing.py). If it holds, ask whether that is right.'.format(MARK), file=sys.stderr)
        return 1
    print('OK: {} judgements, each tested with nothing to judge'.format(len(_found) - len(EXEMPT)))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
