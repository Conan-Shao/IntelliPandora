# -*- coding: utf-8 -*-
"""
What breaks a user's code since the last release is in the CHANGELOG.

surface-v1.13.0.json is v1.13.0's public surface (scripts/api_surface.py,
decision 33 §A1): the names the guide imports and every `__all__`, with their
signatures; every subcommand and option; every key of config.yaml. This tree
is compared with it. Each breaking change -- a name, parameter, option or key
removed or renamed, a parameter made required or moved -- must be in an
entry newer than v1.13.0 that removes or changes something, and the entry
must name what broke in a code span (`Mark.DEPRECATED`, `api.mark(encrypt=...)`); through test_upgrade_guide.py that entry is in the
upgrade guide. Additions are free.

Recorded with, on a checkout of the release:

    python scripts/api_surface.py --root <checkout of v1.13.0> --out test/testpackaging/surface-v1.13.0.json

A release records its own (decision 33 §A7).
"""
import json
import os
import subprocess
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO, 'scripts'))
sys.path.insert(0, os.path.join(REPO, 'test', 'testdocs'))
import api_surface as api  # noqa: E402
from test_upgrade_guide import entries, since  # noqa: E402

RELEASE = 'v1.13.0'
BASELINE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'surface-{}.json'.format(RELEASE))
CHANGELOG = os.path.join(REPO, 'src', 'ipandora', 'CHANGELOG')
KINDS = ('remove', 'change')


def acknowledged(change, changelog: str, release: str = RELEASE) -> bool:
    """An entry newer than `release` removes or changes something, has a number, and names every token in code."""
    return any(_kind in KINDS and _numbers and api.acknowledges(_entry, change['tokens'])
               for _kind, _numbers, _entry in entries(since(changelog, release)))


def unacknowledged(found, changelog: str, release: str = RELEASE):
    return ['{}: {} (CHANGELOG needs a `remove` or `change` entry with a number naming {})'.format(
        _c['where'], _c['what'], ', '.join('`{}`'.format(_t) for _, _t in _c['tokens']))
        for _c in found if not acknowledged(_c, changelog, release)]


@pytest.fixture(scope='module')
def baseline():
    with open(BASELINE, encoding='utf-8') as _f:
        return json.load(_f)


@pytest.fixture(scope='module')
def found(baseline):
    # a fresh interpreter on this tree's src/, as the baseline was recorded on its own
    _done = subprocess.run([sys.executable, os.path.join(REPO, 'scripts', 'api_surface.py'),
                            '--against', BASELINE], cwd=REPO, capture_output=True, text=True,
                           env={**os.environ, 'PYTHONPATH': os.path.join(REPO, 'src'), 'PYTHONWARNINGS': 'ignore'})
    assert _done.returncode == 0, _done.stderr[-2000:]
    return json.loads(_done.stdout)


def test_every_breaking_change_since_the_release_is_in_the_changelog(found):
    with open(CHANGELOG, encoding='utf-8') as _f:
        assert unacknowledged(found, _f.read()) == []


def test_the_baseline_is_the_whole_surface(baseline):
    # a recording that found nothing would let everything through
    _p = baseline['python']
    assert sum(len(_v.get('names', {})) for _v in _p.values()) > 300
    assert all('names' in _v for _v in _p.values()), 'a module could not be read when the baseline was recorded'
    assert {'assert_all', 'that', 'field', 'eventually'} <= set(_p['ipandora.core.assertion']['names'])
    assert 'mark' in _p['ipandora.core']['names']['api']['members']
    assert {'ipandora run', 'ipandora eval run', 'ipandora merge'} <= set(baseline['cli'])
    assert '--fail-on-weakened' in baseline['cli']['ipandora run']['options']
    assert len(baseline['config']) > 30


def test_what_the_comparison_finds_today(found):
    # the two v1.13.0 names CR68 removed; the dataclass fields added since are last, so nothing moved
    assert sorted((_c['where'], _c['what']) for _c in found) == [
        ('ipandora.core.api.mark.DEPRECATED', 'removed'),
        ('ipandora.core.base.data.markdata.MarkData.proto_handle', 'removed'),
        ('ipandora.core.protocol.http.provider.Mark.DEPRECATED', 'removed')]


# -- the comparison itself ------------------------------------------------------------------------

def _p(name, kind='POSITIONAL_OR_KEYWORD', default=False):
    return [name, kind, default]


def _surface(names=None, cli=None, config=()):
    return {'python': {'ipandora.x': {'names': names or {}}}, 'cli': cli or {}, 'config': list(config)}


def _fn(*params):
    return {'kind': 'function', 'params': list(params)}


def _whats(old, new):
    return [_c['what'] for _c in api.changes(old, new)]


def test_adding_breaks_nothing():
    _old = _surface({'f': _fn(_p('a'))}, {'ipandora run': {'options': {'-x': {'value': True, 'required': False}},
                                                           'positionals': {}}}, ['a.b'])
    _new = _surface({'f': _fn(_p('a'), _p('b', default=True), _p('kw', 'KEYWORD_ONLY', True),
                              _p('rest', 'VAR_KEYWORD')), 'g': _fn()},
                    {'ipandora run': {'options': {'-x': {'value': True, 'required': False},
                                                  '-y': {'value': False, 'required': False}},
                                      'positionals': {'more': {'required': False}}},
                     'ipandora new': {'options': {}, 'positionals': {}}}, ['a.b', 'a.c'])
    assert api.changes(_old, _new) == []


@pytest.mark.parametrize('new, what', [
    (_fn(), 'parameter `a` removed or renamed'),
    (_fn(_p('b', default=True)), 'parameter `a` removed or renamed'),
    (_fn(_p('a')), 'parameter `a` is now required'),
    (_fn(_p('a', 'KEYWORD_ONLY', True)), 'parameter `a` can no longer be passed by position'),
    (_fn(_p('a', 'POSITIONAL_ONLY', True)), 'parameter `a` can no longer be passed by name'),
    (_fn(_p('z', default=True), _p('a', default=True)), 'parameter `a` moved'),
    (_fn(_p('a', default=True), _p('need')), 'new required parameter `need`'),
    ({'kind': 'value'}, 'no longer callable'),
])
def test_a_call_that_would_fail_is_breaking(new, what):
    _old = _surface({'f': _fn(_p('a', default=True))})
    assert _whats(_old, _surface({'f': new})) == [what]


def test_star_arguments_and_removed_names():
    _old = _surface({'f': _fn(_p('args', 'VAR_POSITIONAL'), _p('kw', 'VAR_KEYWORD')), 'g': _fn()})
    assert _whats(_old, _surface({'f': _fn()})) == ['no longer takes *args', 'no longer takes **kw', 'removed']


def test_members_of_classes_and_objects():
    _cls = {'kind': 'class', 'params': [], 'members': {
        'run': _fn(_p('fast', default=True)), 'size': {'kind': 'property'}, 'LIMIT': {'kind': 'value'}}}
    _now = {'kind': 'class', 'params': [], 'members': {'run': _fn()}}
    _found = api.changes(_surface({'C': _cls}), _surface({'C': _now}))
    assert [(_c['where'], _c['what'], _c['tokens']) for _c in _found] == [
        ('ipandora.x.C.LIMIT', 'removed', [['py', 'C.LIMIT']]),
        ('ipandora.x.C.run', 'parameter `fast` removed or renamed', [['py', 'run'], ['param', 'fast']]),
        ('ipandora.x.C.size', 'removed', [['py', 'C.size']])]
    # an object's members too, and a class member that is itself a class
    _obj = {'kind': 'object', 'params': None, 'members': {'mark': {
        'kind': 'class', 'name': 'Mark', 'params': [_p('module')], 'members': {'KEYS': {'kind': 'value'}}}}}
    _gone = {'kind': 'object', 'params': None, 'members': {'mark': {'kind': 'class', 'name': 'Mark', 'params': [],
                                                                     'members': {}}}}
    # a member of a class is written with the class's own name, whatever attribute leads to it
    assert [(_c['what'], _c['tokens']) for _c in api.changes(_surface({'api': _obj}), _surface({'api': _gone}))] == [
        ('parameter `module` removed or renamed', [['py', 'mark'], ['param', 'module']]),
        ('removed', [['py', 'Mark.KEYS']])]


def test_a_module_gone_or_missing_an_extra():
    _old = {'python': {'ipandora.x': {'names': {'f': _fn()}}, 'ipandora.y': {'names': {}}}, 'cli': {}, 'config': []}
    _new = {'python': {'ipandora.x': {'unavailable': 'numpy'}, 'ipandora.y': {'missing': True}},
            'cli': {}, 'config': []}
    assert [(_c['where'], _c['what']) for _c in api.changes(_old, _new)] == [('ipandora.y', 'module removed')]


def test_the_command_line_and_the_config():
    _old = _surface(cli={'ipandora run': {'options': {'-w': {'value': True, 'required': False},
                                                      '--fast': {'value': False, 'required': False},
                                                      '--gone': {'value': False, 'required': False},
                                                      '-e': {'value': True, 'required': False}},
                                          'positionals': {'selector': {'required': False}, 'what': {'required': True}}},
                         'ipandora old': {'options': {}, 'positionals': {}}}, config=['http.timeout', 'log_level'])
    _new = _surface(cli={'ipandora run': {'options': {'-w': {'value': False, 'required': False},
                                                      '--fast': {'value': True, 'required': False},
                                                      '-e': {'value': True, 'required': True}},
                                          'positionals': {'selector': {'required': True}, 'extra': {'required': True}}}},
                    config=['log_level'])
    assert sorted(_whats(_old, _new)) == sorted([
        'option `--fast` now takes a value', 'option `--gone` removed', 'option `-e` is now required',
        'option `-w` no longer takes a value', 'argument `selector` is now required', 'argument `what` removed',
        'new required argument `extra`', 'subcommand removed', 'key `http.timeout` removed'])


LOG = """Unreleased
==============
* remove (CR90, http): `Mark.DEPRECATED` is gone.
* fix (#301): `run` no longer takes `fast`.
* change: `size` is computed.
* remove (#302): the option `--gone` of `eval run`.
* change (#303): the output of a run is shorter; read no longer ends early.
* remove (#304): `ipandora run` lost a flag; `report.timeout` is gone, and `api.mark(encrypt=...)`.

v1.13.0
==============
* remove (#100): `LIMIT`, older than the release.
"""


@pytest.mark.parametrize('tokens, ok', [
    ([['py', 'Mark.DEPRECATED']], True),
    ([['py', 'run'], ['param', 'fast']], False),     # a fix, not a removal or change
    ([['py', 'size']], False),                        # no number
    ([['py', 'LIMIT']], False),                       # before the release
    ([['cmd', 'eval run'], ['opt', '--gone']], True),
    ([['opt', '--gon']], False),                      # whole tokens only
    ([['py', 'Mark.DEPRECATED'], ['param', 'fast']], False),   # every token in one entry
    ([['py', 'output']], False),                      # a word of prose is not a name (CR74)
    ([['py', 'read']], False),
    ([['py', 'run']], False),                         # the `run` of `ipandora run` is a command
    ([['cmd', 'run']], True),
    ([['key', 'report.timeout']], True),
    ([['key', 'timeout']], False),
    ([['py', 'mark'], ['param', 'encrypt']], True),
    ([['py', 'api']], False),                         # `api.mark(...)` names a member of api, not api
    ([['py', 'Mark']], False),
])
def test_what_acknowledges_a_change(tokens, ok):
    assert acknowledged({'where': 'w', 'what': 'x', 'tokens': tokens}, LOG) is ok


def test_the_docs_decide_what_is_public(tmp_path):
    (tmp_path / 'docs' / 'guide').mkdir(parents=True)
    (tmp_path / 'src' / 'ipandora' / 'core').mkdir(parents=True)
    (tmp_path / 'src' / 'ipandora' / 'core' / 'auth.py').write_text("__all__ = ['identity']\n")
    (tmp_path / 'src' / 'ipandora' / 'core' / 'hidden.py').write_text('def f():\n    pass\n')
    (tmp_path / 'docs' / 'guide' / 'a.md').write_text(
        '```python\nfrom ipandora.core import auth, api\nfrom ipandora.core.assertion import that as t\n```\n\n'
        'text\n\n```python\nauth.provider(x)\napi.mark(module="m")\nt(1)._private\n```\n', encoding='utf-8')
    assert api.public_names(str(tmp_path)) == {
        'ipandora.core': ['api', 'auth'],
        'ipandora.core.assertion': ['that'],
        'ipandora.core.auth': ['identity', 'provider']}
