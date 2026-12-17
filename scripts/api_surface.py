#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
The framework's public surface, and what a change to it breaks.

    python scripts/api_surface.py --root <a checkout> --out surface.json   # record a release's surface
    python scripts/api_surface.py --against test/testpackaging/surface-v1.13.0.json   # this tree against it

Public is what a user is told to use (decision 33 §A1):

- every name the guide, the README, both AGENTS.md and the agent skill import
  from ipandora, and every attribute they read off an imported module or
  class (`from ipandora.core import api` then `api.mark`);
- every name in a module's `__all__`;
- every subcommand and option of the command line, read from argparse;
- every key of src/ipandora/conf/config.yaml.

A module with neither `__all__` nor a mention in the docs is internal.

For a function the signature is kept: each parameter's name, kind and whether
it has a default. For a class, its constructor and the public methods,
properties and values it defines. Breaking is what makes a call, an option or
a key that worked stop working: a name, parameter, subcommand, option or key
removed or renamed; a parameter made required, moved, or made keyword-only;
an option that took a value no longer taking one, or the other way round.
Anything added is not breaking.

Recorded against a checkout with `--root`, the surface is computed in a fresh
interpreter on that checkout's src/; compared with `--against`, the names the
record lists are looked up in this tree.
"""
import argparse
import ast
import glob
import importlib
import inspect
import json
import os
import re
import sys
import typing

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = ('docs/guide/*.md', 'README.md', 'AGENTS.md', 'src/ipandora/templates/project/AGENTS.md',
        'src/ipandora/templates/skill/**/*.md')
BLOCK = re.compile(r'^```python\n(?P<code>.*?)^```', re.S | re.M)
NONE = inspect.Parameter.empty


# -- what the docs use ----------------------------------------------------------------------------

def doc_files(root: str):
    for _pattern in DOCS:
        yield from sorted(glob.glob(os.path.join(root, _pattern), recursive=True))


def doc_uses(root: str):
    """
    {module: {name: set of attributes read off it}} for each name a doc imports
    from ipandora, and {module: set of attributes read off it} for each module a
    doc imports whole. Aliases hold across the blocks of one file.
    """
    _names, _modules = {}, {}
    for _path in doc_files(root):
        with open(_path, encoding='utf-8') as _f:
            _text = _f.read()
        _bound = {}        # alias -> ('name', module, name) or ('module', module)
        _reads = []        # (alias, attribute)
        for _m in BLOCK.finditer(_text):
            try:
                _tree = ast.parse(_m.group('code'))
            except SyntaxError:
                continue
            for _node in ast.walk(_tree):
                if isinstance(_node, ast.ImportFrom) and (_node.module or '').split('.')[0] == 'ipandora' \
                        and not _node.level:
                    for _a in _node.names:
                        _bound[_a.asname or _a.name] = ('name', _node.module, _a.name)
                elif isinstance(_node, ast.Import):
                    for _a in _node.names:
                        if _a.name.split('.')[0] == 'ipandora':
                            _bound[_a.asname or _a.name] = ('module', _a.name)
                elif isinstance(_node, ast.Attribute) and isinstance(_node.value, ast.Name):
                    _reads.append((_node.value.id, _node.attr))
        for _alias, _target in _bound.items():
            _attrs = {_attr for _a, _attr in _reads if _a == _alias and not _attr.startswith('_')}
            if _target[0] == 'name':
                _names.setdefault(_target[1], {}).setdefault(_target[2], set()).update(_attrs)
            else:
                _modules.setdefault(_target[1], set()).update(_attrs)
    return _names, _modules


def module_alls(root: str):
    """{module: __all__} for every module of src/ipandora that declares one."""
    _out = {}
    _src = os.path.join(root, 'src')
    for _path in sorted(glob.glob(os.path.join(_src, 'ipandora', '**', '*.py'), recursive=True)):
        try:
            with open(_path, encoding='utf-8') as _f:
                _tree = ast.parse(_f.read())
        except (SyntaxError, UnicodeDecodeError):
            continue
        for _node in _tree.body:
            if isinstance(_node, ast.Assign) and any(getattr(_t, 'id', '') == '__all__' for _t in _node.targets):
                try:
                    _all = ast.literal_eval(_node.value)
                except ValueError:
                    continue
                _mod = os.path.relpath(_path, _src)[:-3].replace(os.sep, '.')
                _out[_mod[:-len('.__init__')] if _mod.endswith('.__init__') else _mod] = sorted(_all)
    return _out


def _is_module(root: str, module: str) -> bool:
    _path = os.path.join(root, 'src', *module.split('.'))
    return os.path.isfile(_path + '.py') or os.path.isfile(os.path.join(_path, '__init__.py'))


def public_names(root: str):
    """{module: sorted public names}: what the surface is made of."""
    _out = {}
    for _mod, _all in module_alls(root).items():
        _out.setdefault(_mod, set()).update(_all)
    _names, _modules = doc_uses(root)
    for _mod, _named in _names.items():
        for _name, _attrs in _named.items():
            _out.setdefault(_mod, set()).add(_name)
            _sub = '{}.{}'.format(_mod, _name)
            if _is_module(root, _sub):
                # `from ipandora.core import api` then `api.mark`: mark is a name of ipandora.core.api.
                # Read off a class instead, it needs no listing: a class's public members are all described
                _modules.setdefault(_sub, set()).update(_attrs)
    for _mod, _attrs in _modules.items():
        _out.setdefault(_mod, set()).update(_attrs)
    return {_m: sorted(_ns) for _m, _ns in _out.items()}


# -- describing what is there ---------------------------------------------------------------------

def signature(obj):
    """[[name, kind, has a default], ...], or None when Python cannot tell."""
    try:
        _sig = inspect.signature(obj)
    except (TypeError, ValueError):
        return None
    return [[_p.name, _p.kind.name, _p.default is not NONE] for _p in _sig.parameters.values()]


def _own_members(cls):
    """Public members the framework's own classes in the MRO define, by name."""
    _out = {}
    for _base in reversed(cls.__mro__):
        if not getattr(_base, '__module__', '').startswith('ipandora'):
            continue
        for _name, _value in vars(_base).items():
            if not _name.startswith('_'):
                _out[_name] = _value
    return _out


def _members(cls, obj=None, depth: int = 0):
    _out = {}
    for _name, _value in sorted(_own_members(cls).items()):
        if isinstance(_value, (staticmethod, classmethod)):
            _out[_name] = {'kind': 'function', 'params': signature(getattr(cls, _name))}
        elif inspect.isfunction(_value):
            # on an object, as it is called: bound, without self
            _out[_name] = {'kind': 'function', 'params': signature(getattr(obj, _name) if obj is not None else _value)}
        elif isinstance(_value, property):
            _out[_name] = {'kind': 'property'}
        elif depth < 1 and (inspect.isclass(_value) or type(_value).__module__.startswith('ipandora')):
            # `api.mark` is the class Mark, `api.http` an object: what they take and offer is used too
            _out[_name] = describe(_value, depth + 1)
        else:
            _out[_name] = {'kind': 'value'}
    return _out


def describe(obj, depth: int = 0):
    if inspect.ismodule(obj):
        return {'kind': 'module'}
    if inspect.isclass(obj):
        return {'kind': 'class', 'name': obj.__name__, 'params': signature(obj), 'members': _members(obj, depth=depth)}
    if inspect.isfunction(obj) or inspect.isbuiltin(obj) or inspect.ismethod(obj):
        return {'kind': 'function', 'params': signature(obj)}
    if type(obj).__module__.startswith('ipandora'):
        # an object the framework hands out, `api` say: what it offers is its class's members
        return {'kind': 'object', 'params': signature(obj) if callable(obj) else None,
                'members': _members(type(obj), obj, depth)}
    if callable(obj):
        return {'kind': 'function', 'params': signature(obj)}
    return {'kind': 'value'}


def _unavailable(module: str, exc: ImportError) -> str:
    """
    The optional piece a module needs and this environment lacks, or ''. A
    third-party package an extra installs, or ipandora.ai when the checkout has
    none (the job that runs without it): not a removal.
    """
    _missing = getattr(exc, 'name', '') or ''
    if not _missing:
        return ''
    if _missing.split('.')[0] != 'ipandora':
        return _missing
    if _missing.startswith('ipandora.ai') and not os.path.isdir(
            os.path.join(os.path.dirname(importlib.import_module('ipandora').__file__), 'ai')):
        return _missing
    return ''


def returned(obj):
    """
    The framework's classes a function or a class's methods say they return:
    what `concurrently()` or `stack.compose()` hands back is used as much as
    they are, whether or not it has a public name of its own.
    """
    _callables = [obj] if inspect.isfunction(obj) else \
        [_v for _v in _own_members(obj).values() if inspect.isfunction(_v)] if inspect.isclass(obj) else []
    _out = []
    for _f in _callables:
        try:
            _hint = typing.get_type_hints(_f).get('return')
        except (NameError, TypeError, AttributeError):   # an annotation that does not resolve says nothing
            _hint = None
        for _t in [_hint] + list(getattr(_hint, '__args__', None) or ()):
            if inspect.isclass(_t) and getattr(_t, '__module__', '').startswith('ipandora'):
                _out.append(_t)
    return _out


def python_surface(names):
    """
    {module: {'names': {name: description}}} for the names given, as this
    interpreter finds them, and for the classes they say they return.
    """
    _todo = {_m: list(_ns) for _m, _ns in names.items()}
    _out = {}
    while _todo:
        _mod = sorted(_todo)[0]
        _wanted = _todo.pop(_mod)
        if _mod in _out and 'names' not in _out[_mod]:
            continue
        try:
            _module = importlib.import_module(_mod)
        except ImportError as exc:
            _why = _unavailable(_mod, exc)
            _out[_mod] = {'unavailable': _why} if _why else {'missing': True}
            continue
        _found = _out.setdefault(_mod, {'names': {}})['names']
        for _name in sorted(set(_wanted) - set(_found)):
            if not hasattr(_module, _name):
                try:     # a submodule named in __all__ or imported whole
                    _found[_name] = describe(importlib.import_module('{}.{}'.format(_mod, _name)))
                except ImportError:
                    pass
                continue
            _obj = getattr(_module, _name)
            _found[_name] = describe(_obj)
            for _cls in returned(_obj):
                _known = _out.get(_cls.__module__, {}).get('names', {})
                if _cls.__name__ not in _known and _cls.__name__ not in _todo.get(_cls.__module__, ()):
                    _todo.setdefault(_cls.__module__, []).append(_cls.__name__)
    return dict(sorted(_out.items()))


def _subparsers(parser):
    return next((_a for _a in parser._actions if isinstance(_a, argparse._SubParsersAction)), None)


def cli_surface():
    """{'ipandora eval run': {'options': {...}, 'positionals': {...}}, ...} from argparse."""
    from ipandora.run.commandmanager import CommandManager
    _out = {}

    def _walk(prefix, parser):
        _options, _positionals = {}, {}
        for _action in parser._actions:
            if isinstance(_action, (argparse._HelpAction, argparse._SubParsersAction)):
                continue
            if _action.option_strings:
                for _o in _action.option_strings:
                    _options[_o] = {'value': _action.nargs != 0, 'required': bool(_action.required)}
            else:
                _positionals[_action.dest] = {'required': _action.nargs not in ('?', '*')}
        _out[prefix] = {'options': _options, 'positionals': _positionals}
        _sub = _subparsers(parser)
        if _sub is not None:
            for _name in sorted(_sub.choices):
                _walk('{} {}'.format(prefix, _name), _sub.choices[_name])

    _walk('ipandora', CommandManager().ap)
    return _out


def config_surface(root: str):
    import yaml
    with open(os.path.join(root, 'src', 'ipandora', 'conf', 'config.yaml'), encoding='utf-8') as _f:
        _data = yaml.safe_load(_f) or {}
    _keys = []

    def _walk(prefix, node):
        for _k, _v in node.items():
            _path = '{}.{}'.format(prefix, _k) if prefix else str(_k)
            if isinstance(_v, dict) and _v:
                _walk(_path, _v)
            else:
                _keys.append(_path)

    _walk('', _data)
    return sorted(_keys)


def surface(root: str, names=None):
    """The whole surface of the checkout whose src/ is first on sys.path."""
    _names = names if names is not None else public_names(root)
    return {'python': python_surface(_names), 'cli': cli_surface(), 'config': config_surface(root)}


def names_of(record):
    """The names a recorded surface lists, to look up again in another tree."""
    return {_m: sorted(_v.get('names', {})) for _m, _v in record['python'].items()}


# -- what breaks ----------------------------------------------------------------------------------

POSITIONAL = ('POSITIONAL_ONLY', 'POSITIONAL_OR_KEYWORD')


def _change(where: str, what: str, *tokens):
    """tokens: [kind, text] that an entry acknowledging the change names, each in a code span."""
    return {'where': where, 'what': what, 'tokens': [list(_t) for _t in tokens]}


def _py(text):
    return ('py', text)


def _param(text):
    return ('param', text)


# Each kind as it is written in a code span. Only spans count: `run`, `read`, `output` are
# words of prose too, and 38 of 2109 removals were taken for acknowledged by prose (CR74).
SHAPES = {
    # a Python reference: `run`, `runner.run(...)`, `Mark.DEPRECATED` -- not the `run` of `ipandora run`,
    # and not `Mark` in `Mark.DEPRECATED`: that names a member of it
    'py': r'(?:^|(?<=\.)){}(?=$|[(\[\s,=:])',
    # a parameter: `api.mark(encrypt=...)`, `every`
    'param': r'(?<![\w.-]){}(?![\w-])',
    'cmd': r'(?<![\w-]){}(?![\w-])',
    'opt': r'(?<![\w-]){}(?![\w-])',
    'key': r'(?<![\w.-]){}(?![\w-]|\.\w)',
}


def acknowledges(entry: str, tokens) -> bool:
    """Every token is in one of the entry's code spans, in the shape of its kind."""
    _spans = re.findall(r'`([^`\n]+)`', entry)
    return all(any(re.search(SHAPES[_kind].format(re.escape(_text)), _s) for _s in _spans)
               for _kind, _text in tokens)


def params_changes(where: str, name: str, old, new):
    """What a call that worked against `old` and fails against `new` would trip on."""
    if old is None or new is None:
        return []
    _out = []
    _new = {_p[0]: _p for _p in new}
    _kinds_new = {_p[1] for _p in new}
    _old_positional = [_p[0] for _p in old if _p[1] in POSITIONAL]
    _new_positional = [_p[0] for _p in new if _p[1] in POSITIONAL]
    for _name, _kind, _default in old:
        if _kind == 'VAR_POSITIONAL':
            if 'VAR_POSITIONAL' not in _kinds_new:
                _out.append(_change(where, 'no longer takes *{}'.format(_name), _py(name), _param(_name)))
            continue
        if _kind == 'VAR_KEYWORD':
            if 'VAR_KEYWORD' not in _kinds_new:
                _out.append(_change(where, 'no longer takes **{}'.format(_name), _py(name), _param(_name)))
            continue
        if _name not in _new:
            _out.append(_change(where, 'parameter `{}` removed or renamed'.format(_name), _py(name), _param(_name)))
            continue
        _, _kind_now, _default_now = _new[_name]
        if _default and not _default_now:
            _out.append(_change(where, 'parameter `{}` is now required'.format(_name), _py(name), _param(_name)))
        if _kind in POSITIONAL and _kind_now not in POSITIONAL:
            _out.append(_change(where, 'parameter `{}` can no longer be passed by position'.format(_name),
                                _py(name), _param(_name)))
        elif _kind != 'POSITIONAL_ONLY' and _kind_now == 'POSITIONAL_ONLY':
            _out.append(_change(where, 'parameter `{}` can no longer be passed by name'.format(_name),
                                _py(name), _param(_name)))
        elif _kind in POSITIONAL and _kind_now in POSITIONAL and \
                _old_positional.index(_name) != _new_positional.index(_name):
            _out.append(_change(where, 'parameter `{}` moved'.format(_name), _py(name), _param(_name)))
    _old_names = {_p[0] for _p in old}
    for _name, _kind, _default in new:
        if _name not in _old_names and not _default and _kind not in ('VAR_POSITIONAL', 'VAR_KEYWORD'):
            _out.append(_change(where, 'new required parameter `{}`'.format(_name), _py(name), _param(_name)))
    return _out


def _described_changes(where: str, ref: str, old, new):
    """`ref`: how the thing is written in code -- `assert_all`, `Mark.DEPRECATED`, `api.mark`."""
    _bare = ref.rsplit('.', 1)[-1]
    if new is None:
        return [_change(where, 'removed', _py(ref))]
    if old.get('params') is not None and new.get('params') is None and new['kind'] not in ('function', 'class'):
        return [_change(where, 'no longer callable', _py(ref))]
    if old['kind'] == 'module' and new['kind'] != 'module':
        return [_change(where, 'no longer a module', _py(ref))]
    _out = params_changes(where, _bare, old.get('params'), new.get('params'))
    if old['kind'] in ('class', 'object'):
        _members = new.get('members', {}) if new['kind'] in ('class', 'object') else {}
        _owner = old.get('name') or _bare        # a class by its name, an object by what it is called
        for _m, _d in sorted(old.get('members', {}).items()):
            _out += _described_changes('{}.{}'.format(where, _m), '{}.{}'.format(_owner, _m), _d,
                                       _members.get(_m))
    return _out


def changes(old, new):
    """Every breaking change from the surface `old` to the surface `new`."""
    _out = []
    for _mod, _was in sorted(old['python'].items()):
        if 'names' not in _was:
            continue
        _now = new['python'].get(_mod, {'missing': True})
        if 'unavailable' in _now:
            continue
        if 'missing' in _now:
            _out.append(_change(_mod, 'module removed', _py(_mod.rsplit('.', 1)[-1])))
            continue
        for _name, _d in sorted(_was['names'].items()):
            _out += _described_changes('{}.{}'.format(_mod, _name), _name, _d, _now['names'].get(_name))
    for _cmd, _was in sorted(old['cli'].items()):
        _now = new['cli'].get(_cmd)
        _c = ('cmd', _cmd[len('ipandora '):] if _cmd != 'ipandora' else 'ipandora')
        if _now is None:
            _out.append(_change(_cmd, 'subcommand removed', _c))
            continue
        for _o, _d in sorted(_was['options'].items()):
            _n = _now['options'].get(_o)
            if _n is None:
                _out.append(_change(_cmd, 'option `{}` removed'.format(_o), _c, ('opt', _o)))
            elif _d['value'] != _n['value']:
                _out.append(_change(_cmd, 'option `{}` {} a value'.format(
                    _o, 'no longer takes' if _d['value'] else 'now takes'), _c, ('opt', _o)))
            elif _n['required'] and not _d['required']:
                _out.append(_change(_cmd, 'option `{}` is now required'.format(_o), _c, ('opt', _o)))
        for _p, _d in sorted(_was['positionals'].items()):
            _n = _now['positionals'].get(_p)
            if _n is None:
                _out.append(_change(_cmd, 'argument `{}` removed'.format(_p), _c, _param(_p)))
            elif _n['required'] and not _d['required']:
                _out.append(_change(_cmd, 'argument `{}` is now required'.format(_p), _c, _param(_p)))
        for _p, _n in sorted(_now['positionals'].items()):
            if _p not in _was['positionals'] and _n['required']:
                _out.append(_change(_cmd, 'new required argument `{}`'.format(_p), _c, _param(_p)))
    for _key in old['config']:
        if _key not in new['config']:
            _out.append(_change('config.yaml', 'key `{}` removed'.format(_key), ('key', _key)))
    return _out


# -- run ------------------------------------------------------------------------------------------

def main(argv) -> int:
    _args = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    _args.add_argument('--root', default=REPO, help='the checkout whose surface to record (default: this one)')
    _args.add_argument('--out', help='write the recorded surface here')
    _args.add_argument('--against', help='a recorded surface: print what this tree breaks of it')
    _opts = _args.parse_args(argv)
    _root = os.path.abspath(_opts.root)
    sys.path.insert(0, os.path.join(_root, 'src'))
    if _opts.against:
        with open(_opts.against, encoding='utf-8') as _f:
            _old = json.load(_f)
        _new = surface(_root, names_of(_old))
        _found = changes(_old, _new)
        print(json.dumps(_found, ensure_ascii=False, indent=1))
        return 0
    _record = surface(_root)
    _text = json.dumps(_record, ensure_ascii=False, indent=1, sort_keys=True) + '\n'
    if _opts.out:
        with open(_opts.out, 'w', encoding='utf-8') as _f:
            _f.write(_text)
    else:
        sys.stdout.write(_text)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
