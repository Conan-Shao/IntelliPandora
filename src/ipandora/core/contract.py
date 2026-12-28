# -*- coding: utf-8 -*-
"""
@File  : contract.py
@Time  : 2026-12-05

Contract baselines (docs/design/decisions/27): the whole surface a system
offers its callers -- an MCP server's tools, their input and output schemas,
its prompts and resources; a command-line tool's options and subcommands --
kept in a file committed with the cases, and compared with what the system
offers now.

    from ipandora.core import contract, mcptest

    def test_the_shop_server_keeps_its_contract(shop):
        assert_all(contract.no_breaking_change(mcptest.surface(shop)))

`offers()` and `accepts()` (decisions 22, 23) judge what a case writes down;
this judges everything, including what nobody thought to write down.

What a change is:

- **breaking** -- a tool, prompt, resource, option or subcommand taken away;
  an input parameter removed, made required, narrowed in type or enum; an
  output field removed, no longer required, widened in type or enum.
- **compatible** -- something added that callers need not use: a tool, an
  optional parameter, an output field, a wider input type.
- **description** -- the words changed (a tool's description steers an agent,
  but is not a contract): listed, never failing.
- **unknown** -- a schema keyword this does not reason about changed
  (`pattern`, `minimum`, `oneOf`, `$ref` ...): whether it is compatible cannot
  be told in general, so it fails and a person looks -- a false alarm rather
  than a missed break (decision 23 §7).

No baseline is a gap, not a pass. `ipandora run --update-baseline` accepts
the surfaces of the run's accepted cases, as it does performance baselines;
the judgement names the baseline's digest, so a baseline edited by hand is a
changed judgement (--fail-on-weakened).
"""
import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, List, Optional

from ipandora.core.assertion.check import Check, Kind, Source

BASELINE_NAME = 'contract_baseline.json'
ARTIFACT = 'contract-surface'
"""The kind of the artifact a surface is kept in: how --update-baseline finds it in a run (parallel too)."""

BREAKING, COMPATIBLE, DESCRIPTION, UNKNOWN = 'breaking', 'compatible', 'description', 'unknown'
FAILING = (BREAKING, UNKNOWN)

KIND_NAMES = {'mcp': ('MCP 服务', '能力面'), 'cli': ('命令行工具', '命令面')}
ITEM_NAMES = {'tool': '工具', 'prompt': '提示词', 'resource': '资源', 'template': '资源模板',
              'option': '选项', 'command': '子命令'}

UNDERSTOOD = {'type', 'properties', 'required', 'enum', 'items'}
"""The schema keywords whose changes are classified; any other that changes is UNKNOWN."""
WORDS = {'description', 'title'}
"""Schema keywords that are words for people: a change is DESCRIPTION."""

SHOWN = 20
"""Changes written into a judgement; the rest are counted."""


@dataclass
class Surface:
    """What one system offers its callers, item by item: {'tool add': {...}, 'option --json': {}}."""
    kind: str
    """mcp or cli."""
    name: str
    items: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)
    """What could not be read, said: a list the server does not offer, a page not fetched."""

    @property
    def key(self) -> str:
        """What the baseline keeps it under."""
        return '{} {}'.format(self.kind, self.name)

    @property
    def label(self) -> str:
        return '{} {}'.format(KIND_NAMES.get(self.kind, (self.kind, ''))[0], self.name)

    def to_dict(self) -> Dict[str, Any]:
        return {'kind': self.kind, 'name': self.name, 'items': self.items, 'notes': list(self.notes)}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'Surface':
        return cls(kind=str(data.get('kind', '')), name=str(data.get('name', '')),
                   items=dict(data.get('items') or {}), notes=list(data.get('notes') or []))


def digest(items: Dict[str, Any]) -> str:
    """A short, stable digest of a surface's items: the claim names the baseline by it."""
    _canonical = json.dumps(items, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(_canonical.encode('utf-8')).hexdigest()[:12]


# -- comparing ------------------------------------------------------------------------------------------

def _change(kind: str, what: str, detail: str) -> Dict[str, str]:
    return {'kind': kind, 'what': what, 'detail': detail}


def _types(schema: Dict[str, Any]) -> Optional[set]:
    _t = schema.get('type')
    if _t is None:
        return None
    return set(_t) if isinstance(_t, list) else {_t}


def inline_refs(schema: Any, root: Any = None, seen: tuple = ()) -> Any:
    """
    The schema with its local references (`{"$ref": "#/$defs/Address"}`) replaced by what they
    point at, and the definitions themselves dropped: a model used as a parameter is written that
    way, and without this any change inside it -- an optional field added -- read as "$defs changed,
    cannot tell" (CR41). A reference that points back into itself keeps its `$ref`.
    """
    if root is None:
        root = schema
    if isinstance(schema, list):
        return [inline_refs(_s, root, seen) for _s in schema]
    if not isinstance(schema, dict):
        return schema
    _ref = schema.get('$ref')
    if isinstance(_ref, str) and _ref.startswith('#/') and _ref not in seen:
        _target: Any = root
        for _part in _ref[2:].split('/'):
            _target = _target.get(_part) if isinstance(_target, dict) else None
        if isinstance(_target, dict):
            # a root that is itself a reference -- how pydantic writes a model that contains itself --
            # drops its definitions too: kept, any change inside them read "$defs changed" (decision 34 §A3)
            _merged = dict(_target)
            _merged.update({_k: _v for _k, _v in schema.items()
                            if _k != '$ref' and not (schema is root and _k in ('$defs', 'definitions'))})
            return inline_refs(_merged, root, seen + (_ref,))
    return {_k: inline_refs(_v, root, seen) for _k, _v in schema.items()
            if not (schema is root and _k in ('$defs', 'definitions'))}


def _plain_types(schema: Any) -> Any:
    """
    `anyOf` whose every branch is only a type -- how pydantic writes `str | None` -- as the list of
    types it means. Without this, `str` widened to `str | None` read "anyOf changed, cannot tell" (CR41).
    """
    if not isinstance(schema, dict) or not isinstance(schema.get('anyOf'), list):
        return schema
    _branches = schema['anyOf']
    if not _branches or not all(isinstance(_b, dict) and 'type' in _b and set(_b) <= {'type', 'title', 'description'}
                                for _b in _branches):
        return schema
    _types = []
    for _b in _branches:
        for _t in (_b['type'] if isinstance(_b['type'], list) else [_b['type']]):
            if _t not in _types:
                _types.append(_t)
    _out = {_k: _v for _k, _v in schema.items() if _k != 'anyOf'}
    _out['type'] = sorted(_types) if len(_types) > 1 else _types[0]
    return _out


def schema_changes(old: Any, new: Any, where: str, side: str, path: str = '') -> List[Dict[str, str]]:
    """
    How a JSON Schema changed, for the `side` it describes: 'input' (what callers send) or
    'output' (what they get back). A wider input and a narrower output are compatible; the other
    way round breaks callers.
    """
    old, new = _plain_types(old), _plain_types(new)
    if old == new:
        return []
    _here = '{} {}'.format(where, path) if path else where

    def _at(name):
        return '{}.{}'.format(path, name) if path else name
    if not isinstance(old, dict) or not isinstance(new, dict):
        return [_change(UNKNOWN, _here, 'schema 从 {} 变成 {}，无法判断是否兼容'.format(
            json.dumps(old, ensure_ascii=False)[:80], json.dumps(new, ensure_ascii=False)[:80]))]
    _out = []
    _in = side == 'input'
    for _key in sorted(set(old) | set(new)):
        if old.get(_key) == new.get(_key):
            continue
        if _key in WORDS:
            _out.append(_change(DESCRIPTION, _here, '{} 变了'.format(_key)))
        elif _key not in UNDERSTOOD:
            _out.append(_change(UNKNOWN, _here, 'schema 的 {} 变了（{} → {}），无法判断是否兼容'.format(
                _key, json.dumps(old.get(_key), ensure_ascii=False)[:60],
                json.dumps(new.get(_key), ensure_ascii=False)[:60])))
    # type: a set of allowed types
    _ot, _nt = _types(old), _types(new)
    if _ot != _nt:
        if _ot is None or _nt is None:
            _wider = _nt is None
        else:
            _wider = _nt >= _ot
        _narrower = not _wider and (_nt is not None and (_ot is None or _nt <= _ot))
        _ok = _wider if _in else _narrower
        _out.append(_change(COMPATIBLE if _ok else BREAKING, _here, '类型从 {} 变成 {}'.format(
            '/'.join(sorted(_ot)) if _ot else '任意', '/'.join(sorted(_nt)) if _nt else '任意')))
    # enum: the values allowed
    _oe, _ne = old.get('enum'), new.get('enum')
    _oset = set(map(json.dumps, _oe)) if isinstance(_oe, list) else None
    _nset = set(map(json.dumps, _ne)) if isinstance(_ne, list) else None
    if _oset != _nset:                # the same values in another order is no change (CR41)
        _wider = _nset is None or (_oset is not None and _nset >= _oset)
        _narrower = _nset is not None and (_oset is None or _nset <= _oset)
        _ok = _wider if _in else _narrower
        _gone = sorted(_oset - _nset) if _oset and _nset is not None else []
        _new = sorted(_nset - _oset) if _nset and _oset is not None else []
        _out.append(_change(COMPATIBLE if _ok else BREAKING, _here, '可选值{}{}'.format(
            '去掉了 {}'.format('、'.join(_gone)) if _gone else '', '，' if _gone and _new else '') +
            ('增加了 {}'.format('、'.join(_new)) if _new else ('' if _gone else '的限制{}'.format(
                '去掉了' if _nset is None else '加上了')))))
    # properties and required
    _op, _np = old.get('properties') or {}, new.get('properties') or {}
    _orq, _nrq = set(old.get('required') or ()), set(new.get('required') or ())
    for _name in sorted(set(_op) - set(_np)):
        _out.append(_change(BREAKING, '{} {}'.format(where, _at(_name)),
                            '参数没有了' if _in else '结果里的字段没有了'))
    for _name in sorted(set(_np) - set(_op)):
        if _in:
            _required = _name in _nrq
            _out.append(_change(BREAKING if _required else COMPATIBLE, '{} {}'.format(where, _at(_name)),
                                '新增了必填参数' if _required else '新增了可选参数'))
        else:
            _out.append(_change(COMPATIBLE, '{} {}'.format(where, _at(_name)), '结果里新增了字段'))
    for _name in sorted(set(_op) & set(_np)):
        _out += schema_changes(_op[_name], _np[_name], where, side, _at(_name))
        if (_name in _orq) != (_name in _nrq):
            _now = _name in _nrq
            _ok = (not _now) if _in else _now
            _out.append(_change(COMPATIBLE if _ok else BREAKING, '{} {}'.format(where, _at(_name)),
                                ('变成必填' if _now else '不再必填') if _in else
                                ('变成一定会有' if _now else '不再一定会有')))
    if 'items' in old or 'items' in new:
        _out += schema_changes(old.get('items'), new.get('items'), where, side, (path or '') + '[]')
    return _out


def _item_changes(key: str, old: Dict[str, Any], new: Dict[str, Any]) -> List[Dict[str, str]]:
    _kind = key.split(' ', 1)[0]
    _out = []
    if old.get('description') != new.get('description'):
        _out.append(_change(DESCRIPTION, key, '描述变了'))
    if _kind == 'tool':
        _out += schema_changes(inline_refs(old.get('input') or {}), inline_refs(new.get('input') or {}),
                               key + ' 的参数', 'input')
        _oo, _no = inline_refs(old.get('output')), inline_refs(new.get('output'))
        if _oo and not _no:
            _out.append(_change(BREAKING, key, '不再声明结果的 schema（结构化结果没有了）'))
        elif _no and not _oo:
            _out.append(_change(COMPATIBLE, key, '新声明了结果的 schema'))
        elif _oo and _no:
            _out += schema_changes(_oo, _no, key + ' 的结果', 'output')
    elif _kind == 'prompt':
        _oa, _na = old.get('arguments') or {}, new.get('arguments') or {}
        for _name in sorted(set(_oa) - set(_na)):
            _out.append(_change(BREAKING, '{} 的参数 {}'.format(key, _name), '参数没有了'))
        for _name in sorted(set(_na) - set(_oa)):
            _required = bool(_na[_name].get('required'))
            _out.append(_change(BREAKING if _required else COMPATIBLE, '{} 的参数 {}'.format(key, _name),
                                '新增了必填参数' if _required else '新增了可选参数'))
        for _name in sorted(set(_oa) & set(_na)):
            if bool(_oa[_name].get('required')) != bool(_na[_name].get('required')):
                _now = bool(_na[_name].get('required'))
                _out.append(_change(BREAKING if _now else COMPATIBLE, '{} 的参数 {}'.format(key, _name),
                                    '变成必填' if _now else '不再必填'))
            if _oa[_name].get('description') != _na[_name].get('description'):
                _out.append(_change(DESCRIPTION, '{} 的参数 {}'.format(key, _name), '描述变了'))
    for _extra in sorted((set(old) | set(new)) - {'description', 'input', 'output', 'arguments'}):
        if old.get(_extra) != new.get(_extra):
            _out.append(_change(UNKNOWN, key, '{} 从 {} 变成 {}，无法判断是否兼容'.format(
                _extra, json.dumps(old.get(_extra), ensure_ascii=False)[:60],
                json.dumps(new.get(_extra), ensure_ascii=False)[:60])))
    return _out


def compare(old: Dict[str, Any], new: Dict[str, Any]) -> List[Dict[str, str]]:
    """Every change from the items `old` to the items `new`, each classified; breaking first."""
    _out = []
    for _key in sorted(set(old) - set(new)):
        _out.append(_change(BREAKING, _key, '没有了'))
    for _key in sorted(set(new) - set(old)):
        _out.append(_change(COMPATIBLE, _key, '新增'))
    for _key in sorted(set(old) & set(new)):
        _out += _item_changes(_key, old[_key] or {}, new[_key] or {})
    _order = {BREAKING: 0, UNKNOWN: 1, COMPATIBLE: 2, DESCRIPTION: 3}
    return sorted(_out, key=lambda _c: _order[_c['kind']])


def shown(changes: List[Dict[str, str]]) -> str:
    """Changes as a judgement writes them: `破坏性：工具 order 没有了；兼容：……`."""
    _names = {BREAKING: '破坏性', UNKNOWN: '无法判断', COMPATIBLE: '兼容', DESCRIPTION: '描述'}
    _lines = ['{}：{} {}'.format(_names[_c['kind']], _readable(_c['what']), _c['detail']) for _c in changes[:SHOWN]]
    if len(changes) > SHOWN:
        _lines.append('另有 {} 处'.format(len(changes) - SHOWN))
    return '；'.join(_lines)


def _readable(what: str) -> str:
    _kind, _, _rest = what.partition(' ')
    return '{} {}'.format(ITEM_NAMES[_kind], _rest) if _kind in ITEM_NAMES else what


# -- the baseline ---------------------------------------------------------------------------------------

def baseline_path() -> str:
    from ipandora.core.schedule import config
    return os.path.join(config.project_conf_dir(), BASELINE_NAME)


def load_baseline(path: str = '') -> Dict[str, Any]:
    _path = path or baseline_path()
    if not os.path.isfile(_path):
        return {'surfaces': {}}
    with open(_path, 'r', encoding='utf-8') as _f:
        try:
            _data = json.load(_f)
        except ValueError as exc:
            raise ValueError('{} is not a contract baseline: {}'.format(_path, exc)) from exc
    if not isinstance(_data, dict) or not isinstance(_data.get('surfaces'), dict):
        raise ValueError('{} is not a contract baseline'.format(_path))
    return _data


def save_baseline(path: str, data: Dict[str, Any]) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as _f:
        json.dump(data, _f, ensure_ascii=False, indent=2, sort_keys=True)
        _f.write('\n')
    return os.path.abspath(path)


def updating() -> bool:
    """`ipandora run --update-baseline`: this run's surfaces become the baselines."""
    from ipandora.core.assertion import visual
    return bool(os.environ.get(visual.UPDATE_VAR))


def _keep(surface: Surface) -> None:
    """The surface into a file beside the case's other artifacts: what --update-baseline reads back."""
    from ipandora.core import android
    from ipandora.core.evidence import recorder
    _evidence = recorder.current()
    _nodeid = getattr(_evidence, 'nodeid', '') or 'case'
    _path = os.path.join(android._artifacts_dir(), '{}-{}-{}.json'.format(
        android._slug(_nodeid), android._slug(surface.key), int(time.time() * 1000)))
    try:
        with open(_path, 'w', encoding='utf-8') as _f:
            json.dump(surface.to_dict(), _f, ensure_ascii=False, indent=1, sort_keys=True)
    except OSError:
        return
    recorder.add_artifact({'kind': ARTIFACT, 'path': os.path.abspath(_path), 'group': surface.key})


def no_breaking_change(surface: Surface, path: str = '') -> Check:
    """
    Nothing in `surface` breaks what its baseline promised (conf/contract_baseline.json): a
    contract judgement (src=schema). Additions and new descriptions are listed and hold; a change
    this cannot classify fails. No baseline is a gap. The claim names the baseline's digest.
    """
    _keep(surface)
    _what = KIND_NAMES.get(surface.kind, ('', '契约'))[1]
    if updating():
        _base: Optional[Dict[str, Any]] = {'items': surface.items}
    else:
        _base = (load_baseline(path).get('surfaces') or {}).get(surface.key)
    if not isinstance(_base, dict) or not isinstance(_base.get('items'), dict):
        return Check(name='{}：没有基准'.format(surface.label), ok=True, src=Source.SCHEMA, kind=Kind.GAP,
                     expr='{} 项；用 ipandora run --update-baseline 录入'.format(len(surface.items)),
                     claim='{} 的{}没有破坏性变化'.format(surface.label, _what))
    if not surface.items and not _base['items']:
        return Check(name='{}：一项也没有'.format(surface.label), ok=True, src=Source.SCHEMA, kind=Kind.GAP,
                     expr='这次没有读到任何一项，基准里也是空的：没有东西可比'
                          + ('；没读到：' + '；'.join(surface.notes) if surface.notes else ''),
                     claim='{} 的{}没有破坏性变化'.format(surface.label, _what))
    _digest = digest(_base['items'])
    _claim = '{} 的{}没有破坏性变化（基准 {}）'.format(surface.label, _what, _digest)
    _changes = compare(_base['items'], surface.items)
    _failing = [_c for _c in _changes if _c['kind'] in FAILING]
    _expr = '{} 项，基准 {} 项{}'.format(len(surface.items), len(_base['items']),
                                      '；' + shown(_changes) if _changes else '，没有变化')
    if surface.notes:
        _expr += '；没读到：' + '；'.join(surface.notes)
    return Check(name='{} 的{}'.format(surface.label, _what), ok=not _failing, expr=_expr, src=Source.SCHEMA,
                 claim=_claim)


def _accepted(case) -> bool:
    """A case whose surfaces --update-baseline takes: it passed, or failed on contract judgements alone."""
    if case.outcome == 'passed':
        return True
    if case.outcome != 'failed':
        return False
    _failed = [_c for _c in getattr(case, 'checks', []) or [] if not _c.get('ok') and _c.get('kind') != Kind.GAP]
    return bool(_failed) and all(_c.get('src') == Source.SCHEMA for _c in _failed)


def updated_baseline(old: Dict[str, Any], result) -> Dict[str, Any]:
    """The baseline after accepting `result`: the surface of every accepted case replaces its entry."""
    _data = {'surfaces': {_k: dict(_v) for _k, _v in ((old or {}).get('surfaces') or {}).items()}}
    _today = date.today().isoformat()
    for _case in getattr(result, 'cases', []) or []:
        if not _accepted(_case):
            continue
        for _artifact in getattr(_case, 'artifacts', []) or []:
            if _artifact.get('kind') != ARTIFACT or not os.path.isfile(_artifact.get('path', '')):
                continue
            with open(_artifact['path'], encoding='utf-8') as _f:
                _surface = Surface.from_dict(json.load(_f))
            _data['surfaces'][_surface.key] = {'kind': _surface.kind, 'name': _surface.name,
                                               'items': _surface.items, 'recorded': _today,
                                               'from': _case.nodeid}
    return _data


__all__ = ['Surface', 'compare', 'schema_changes', 'no_breaking_change', 'digest', 'shown',
           'load_baseline', 'save_baseline', 'updated_baseline', 'baseline_path', 'updating',
           'BREAKING', 'COMPATIBLE', 'DESCRIPTION', 'UNKNOWN', 'BASELINE_NAME', 'ARTIFACT']
