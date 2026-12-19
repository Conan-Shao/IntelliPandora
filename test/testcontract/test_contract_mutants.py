# -*- coding: utf-8 -*-
"""
core/contract.py, read exactly: every change a comparison reports -- its
kind, where and what it says -- the judgement made of them, and the baseline
kept and taken back. Written against the mutants that survived the protocols
suite (docs/design/decisions/34 §A3). In process, no server started.
"""
import hashlib
import json
import os
import re
import time
from datetime import date
from types import SimpleNamespace as NS

import pytest

from ipandora.core import contract
from ipandora.core.assertion.check import Check, Kind, Source
from ipandora.core.evidence import recorder

B, C, D, U = contract.BREAKING, contract.COMPATIBLE, contract.DESCRIPTION, contract.UNKNOWN
LONG = '长' * 70
"""Longer than any detail keeps of a value, and not ASCII: what is cut, and how it is written, shows."""


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    from ipandora.core.assertion import visual
    monkeypatch.setenv(visual.ARTIFACTS_VAR, str(tmp_path / 'artifacts'))
    monkeypatch.delenv(visual.UPDATE_VAR, raising=False)
    monkeypatch.setenv('IPANDORA_CONFIG_DIR', str(tmp_path / 'conf'))
    monkeypatch.setenv('IPANDORA_RUNS_DIR', str(tmp_path / 'home' / 'runs'))


@pytest.fixture
def case():
    recorder.begin('test/contract.py::TestX::the case')
    yield recorder.current()
    recorder.end('test/contract.py::TestX::the case')


def ch(kind, what, detail):
    return {'kind': kind, 'what': what, 'detail': detail}


def changes(old, new, side='input', path=''):
    return contract.schema_changes(old, new, 'tool t 的参数', side, path)


class TestSurface:

    def test_to_and_from_a_dict(self):
        _s = contract.Surface(kind='mcp', name='shop', items={'tool a': {'input': {}}}, notes=['n'])
        assert _s.to_dict() == {'kind': 'mcp', 'name': 'shop', 'items': {'tool a': {'input': {}}}, 'notes': ['n']}
        assert contract.Surface.from_dict(_s.to_dict()) == _s
        assert contract.Surface.from_dict({}) == contract.Surface(kind='', name='', items={}, notes=[])
        assert contract.Surface.from_dict({'items': None, 'notes': None}).to_dict() == {
            'kind': '', 'name': '', 'items': {}, 'notes': []}

    def test_key_and_label(self):
        assert contract.Surface(kind='cli', name='git').key == 'cli git'
        assert contract.Surface(kind='cli', name='git').label == '命令行工具 git'
        assert contract.Surface(kind='grpc', name='shop').label == 'grpc shop'

    def test_digest(self):
        # the claim names the baseline by it: a value written down stays the value
        _canonical = '{"tool b":{},"tool 加":{"input":{}}}'          # keys sorted, no spaces, not escaped
        assert contract.digest({'tool 加': {'input': {}}, 'tool b': {}}) == \
            hashlib.sha256(_canonical.encode('utf-8')).hexdigest()[:12]
        assert len(contract.digest({})) == 12


class TestNotASchema:

    def test_what_is_not_an_object_cannot_be_told(self):
        _old = LONG + LONG
        assert changes(_old, {'type': 'string'}, path='a') == [ch(U, 'tool t 的参数 a', 'schema 从 {} 变成 {}，无法判断是否兼容'.format(
            json.dumps(_old, ensure_ascii=False)[:80], '{"type": "string"}'))]
        assert changes({'type': 'string'}, True) == [ch(U, 'tool t 的参数', 'schema 从 {"type": "string"} 变成 true，无法判断是否兼容')]
        assert changes({}, LONG + LONG) == [ch(U, 'tool t 的参数', 'schema 从 {{}} 变成 {}，无法判断是否兼容'.format(
            json.dumps(LONG + LONG, ensure_ascii=False)[:80]))]


class TestKeywords:

    def test_a_word_for_people_and_one_not_understood(self):
        # 'default' sorts before both and is the same: looked at, passed over, and the rest still compared
        _old = {'default': 1, 'description': 'a', 'format': LONG}
        _new = {'default': 1, 'description': 'b', 'format': LONG + '!'}
        assert changes(_old, _new, path='p') == [
            ch(D, 'tool t 的参数 p', 'description 变了'),
            ch(U, 'tool t 的参数 p', 'schema 的 format 变了（{} → {}），无法判断是否兼容'.format(
                json.dumps(LONG, ensure_ascii=False)[:60], json.dumps(LONG + '!', ensure_ascii=False)[:60]))]


class TestTypes:

    @pytest.mark.parametrize('side, old, new, kind, detail', [
        ('input', {'type': 'string'}, {}, C, '类型从 string 变成 任意'),
        ('output', {'type': 'string'}, {}, B, '类型从 string 变成 任意'),
        ('input', {}, {'type': 'string'}, B, '类型从 任意 变成 string'),
        ('output', {}, {'type': 'string'}, C, '类型从 任意 变成 string'),
        ('input', {'type': 'string'}, {'type': ['string', 'null']}, C, '类型从 string 变成 null/string'),
        ('output', {'type': ['string', 'null']}, {'type': 'string'}, C, '类型从 null/string 变成 string'),
        ('output', {'type': 'string'}, {'type': 'integer'}, B, '类型从 string 变成 integer'),
    ])
    def test_wider_and_narrower(self, side, old, new, kind, detail):
        assert changes(old, new, side) == [ch(kind, 'tool t 的参数', detail)]


class TestEnums:

    @pytest.mark.parametrize('side, old, new, kind, detail', [
        ('input', ['a', 'b'], ['a', 'b', 'c'], C, '可选值增加了 "c"'),
        ('output', ['a', 'b'], ['a', 'b', 'c'], B, '可选值增加了 "c"'),
        ('output', ['a', 'b'], ['a'], C, '可选值去掉了 "b"'),
        ('input', ['a', 'b'], ['a'], B, '可选值去掉了 "b"'),
        ('input', ['a', 'b'], ['a', 'c'], B, '可选值去掉了 "b"，增加了 "c"'),
        ('input', ['a', 'b', 'c'], ['a', 'd', 'e'], B, '可选值去掉了 "b"、"c"，增加了 "d"、"e"'),
        ('input', None, ['a'], B, '可选值的限制加上了'),
        ('output', None, ['a'], C, '可选值的限制加上了'),
        ('input', ['a'], None, C, '可选值的限制去掉了'),
        ('output', ['a'], None, B, '可选值的限制去掉了'),
    ])
    def test_values_added_and_taken_away(self, side, old, new, kind, detail):
        _old = {'type': 'string', **({'enum': old} if old is not None else {})}
        _new = {'type': 'string', **({'enum': new} if new is not None else {})}
        assert changes(_old, _new, side) == [ch(kind, 'tool t 的参数', detail)]


class TestRequired:

    @pytest.mark.parametrize('side, before, after, kind, detail', [
        ('input', [], ['q'], B, '变成必填'),
        ('input', ['q'], [], C, '不再必填'),
        ('output', [], ['q'], C, '变成一定会有'),
        ('output', ['q'], [], B, '不再一定会有'),
    ])
    def test_a_property_made_required_or_not(self, side, before, after, kind, detail):
        _props = {'q': {'type': 'integer'}}
        assert changes({'properties': _props, 'required': before}, {'properties': _props, 'required': after},
                       side, path='o') == [ch(kind, 'tool t 的参数 o.q', detail)]


class TestItems:

    def test_items_declared_or_dropped(self):
        assert changes({'type': 'array'}, {'type': 'array', 'items': {'type': 'string'}}) == [
            ch(U, 'tool t 的参数 []', 'schema 从 null 变成 {"type": "string"}，无法判断是否兼容')]
        assert changes({'type': 'array', 'items': {'type': 'string'}}, {'type': 'array'}, path='xs') == [
            ch(U, 'tool t 的参数 xs[]', 'schema 从 {"type": "string"} 变成 null，无法判断是否兼容')]

    def test_items_are_compared_for_their_side_after_the_rest(self):
        _old = {'type': 'array', 'description': 'a', 'items': {'type': 'string'}}
        _new = {'type': 'array', 'description': 'b', 'items': {'type': ['string', 'integer']}}
        assert changes(_old, _new) == [ch(D, 'tool t 的参数', 'description 变了'),
                                       ch(C, 'tool t 的参数 []', '类型从 string 变成 integer/string')]
        assert changes(_old, _new, 'output')[-1]['kind'] == B


class TestRefsAndAnyOf:

    def test_refs_inside_a_list_resolve_against_the_whole_schema(self):
        _schema = {'$defs': {'A': {'type': 'string'}}, 'anyOf': [{'$ref': '#/$defs/A'}, {'type': 'null'}]}
        assert contract.inline_refs(_schema) == {'anyOf': [{'type': 'string'}, {'type': 'null'}]}

    def test_a_ref_within_what_a_ref_points_at(self):
        _schema = {'$defs': {'A': {'properties': {'b': {'$ref': '#/$defs/B'}}}, 'B': {'type': 'integer'}},
                   'properties': {'a': {'$ref': '#/$defs/A'}}}
        assert contract.inline_refs(_schema) == {'properties': {'a': {'properties': {'b': {'type': 'integer'}}}}}

    def test_draft_7_definitions_are_dropped_too(self):
        _schema = {'definitions': {'A': {'type': 'string'}}, 'properties': {'a': {'$ref': '#/definitions/A'}}}
        assert contract.inline_refs(_schema) == {'properties': {'a': {'type': 'string'}}}

    def test_a_model_that_contains_itself_through_a_list(self):
        _node = {'anyOf': [{'$ref': '#/$defs/Node'}, {'type': 'null'}]}
        assert contract.inline_refs({'$defs': {'Node': _node}, '$ref': '#/$defs/Node'}) == _node

    def test_a_root_that_is_a_reference_keeps_its_own_words(self):
        _schema = {'definitions': {'N': {'type': 'object'}}, '$ref': '#/definitions/N', 'description': 'd'}
        assert contract.inline_refs(_schema) == {'type': 'object', 'description': 'd'}

    def test_a_recursive_model_with_a_field_added(self):
        # pydantic writes a model that contains itself as a reference at the root, beside its definitions:
        # those were kept, and an optional field added read "$defs changed, cannot tell" -- a failure (decision 34 §A3)
        def _model(*extra):
            _props = {'name': {'type': 'string'}, 'child': {'anyOf': [{'$ref': '#/$defs/Node'}, {'type': 'null'}]}}
            _props.update({_e: {'type': 'string'} for _e in extra})
            return {'$defs': {'Node': {'type': 'object', 'properties': _props, 'required': ['name']}},
                    '$ref': '#/$defs/Node'}
        assert contract.compare({'tool t': {'input': _model()}}, {'tool t': {'input': _model('note')}}) == [
            ch(C, 'tool t 的参数 note', '新增了可选参数')]

    def test_a_ref_to_nothing_stays(self):
        _schema = {'$defs': {'A': [1]}, 'properties': {'a': {'$ref': '#/$defs/A/x'}, 'b': {'$ref': '#/nope'}}}
        assert contract.inline_refs(_schema) == {'properties': {'a': {'$ref': '#/$defs/A/x'},
                                                                'b': {'$ref': '#/nope'}}}

    @pytest.mark.parametrize('any_of, plain', [
        ([{'type': 'string', 'title': 'S', 'description': 'd'}, {'type': 'null'}], ['null', 'string']),
        ([{'type': ['string', 'null']}, {'type': 'integer'}], ['integer', 'null', 'string']),
        ([{'type': 'string'}, {'type': 'string'}], 'string'),
    ])
    def test_an_any_of_of_plain_types(self, any_of, plain):
        assert contract._plain_types({'anyOf': any_of, 'title': 'T'}) == {'type': plain, 'title': 'T'}

    def test_an_any_of_that_is_more_than_types(self):
        _schema = {'anyOf': [{'type': 'string', 'minLength': 1}, {'type': 'null'}]}
        assert contract._plain_types(_schema) is _schema
        assert contract._plain_types({'anyOf': []}) == {'anyOf': []}


class TestItemsOfASurface:

    def test_a_kind_is_the_first_word_of_the_key(self):
        _old = {'tool add to cart': {'input': {'type': 'object'}}}
        _new = {'tool add to cart': {'input': {'type': 'array'}}}
        assert contract.compare(_old, _new) == [ch(B, 'tool add to cart 的参数', '类型从 object 变成 array')]

    def test_a_result_schema_declared_or_dropped(self):
        assert contract.compare({'tool a': {}}, {'tool a': {'output': {'type': 'object'}}}) == [
            ch(C, 'tool a', '新声明了结果的 schema')]
        assert contract.compare({'tool a': {'output': {'type': 'object'}}}, {'tool a': {}}) == [
            ch(B, 'tool a', '不再声明结果的 schema（结构化结果没有了）')]

    def test_a_result_schema_that_changed(self):
        _old = {'tool a': {'description': 'a', 'output': {'type': 'object', 'properties': {'x': {'type': 'string'}},
                                                          'required': ['x']}}}
        _new = {'tool a': {'description': 'b', 'output': {'type': 'object', 'properties': {
            'x': {'type': ['string', 'null']}, 'y': {'type': 'integer'}}}}}
        assert contract.compare(_old, _new) == [
            ch(B, 'tool a 的结果 x', '类型从 string 变成 null/string'),
            ch(B, 'tool a 的结果 x', '不再一定会有'),
            ch(C, 'tool a 的结果 y', '结果里新增了字段'),
            ch(D, 'tool a', '描述变了')]                     # what came before the result's changes is kept

    def test_a_prompts_arguments(self):
        _old = {'prompt p': {'arguments': {'a': {'required': True, 'description': 'x'}, 'b': {'description': 's'}}}}
        _new = {'prompt p': {'arguments': {'a': {'required': False, 'description': 'y'}, 'b': {'description': 's'},
                                           'c': {},
                                           'd': {'required': True}}}}
        assert contract.compare(_old, _new) == [
            ch(B, 'prompt p 的参数 d', '新增了必填参数'),
            ch(C, 'prompt p 的参数 c', '新增了可选参数'),
            ch(C, 'prompt p 的参数 a', '不再必填'),
            ch(D, 'prompt p 的参数 a', '描述变了')]

    def test_a_key_on_one_side_only(self):
        _old = {'tool a': {'annotations': {'readOnlyHint': True}}}
        assert contract.compare(_old, {'tool a': {}}) == [
            ch(U, 'tool a', 'annotations 从 {"readOnlyHint": true} 变成 null，无法判断是否兼容')]
        assert contract.compare({'tool a': {}}, {'tool a': {'mime': LONG}}) == [
            ch(U, 'tool a', 'mime 从 null 变成 {}，无法判断是否兼容'.format(json.dumps(LONG, ensure_ascii=False)[:60]))]
        assert contract.compare({'tool a': {'mime': LONG}}, {'tool a': {}}) == [
            ch(U, 'tool a', 'mime 从 {} 变成 null，无法判断是否兼容'.format(json.dumps(LONG, ensure_ascii=False)[:60]))]

    def test_breaking_first_then_unknown_compatible_description(self):
        _old = {'tool a': {'description': 'x', 'input': {'type': 'object'}, 'k': 1}, 'tool gone': {}}
        _new = {'tool a': {'description': 'y', 'input': {'type': ['object', 'null']}, 'k': 2}, 'tool new': {}}
        assert [(_c['kind'], _c['what']) for _c in contract.compare(_old, _new)] == [
            (B, 'tool gone'), (U, 'tool a'), (C, 'tool new'), (C, 'tool a 的参数'), (D, 'tool a')]


class TestShown:

    def test_twenty_and_how_many_more(self):
        _twenty = [ch(C, 'tool t{}'.format(_i), '新增') for _i in range(20)]
        assert contract.shown(_twenty).count('；') == 19 and '另有' not in contract.shown(_twenty)
        _more = _twenty + [ch(C, 'tool u', '新增'), ch(C, 'tool v', '新增')]
        assert contract.shown(_more).endswith('兼容：工具 t19 新增；另有 2 处')

    def test_what_is_not_an_item_kind_is_shown_as_it_is(self):
        assert contract.shown([ch(B, 'surface x', '没有了'), ch(D, 'template t', '描述变了')]) == \
            '破坏性：surface x 没有了；描述：资源模板 t 描述变了'


class TestTheBaselineFile:

    def test_saved_as_people_read_it_and_read_back(self, tmp_path):
        _path = str(tmp_path / 'deep' / 'b.json')
        _data = {'surfaces': {'mcp 商店': {'items': {'tool 加': {}}}, 'cli a': {'items': {}}}}
        assert contract.save_baseline(_path, _data) == os.path.abspath(_path)
        _text = open(_path, encoding='utf-8').read()
        assert _text == json.dumps(_data, ensure_ascii=False, indent=2, sort_keys=True) + '\n'
        assert _text.index('"cli a"') < _text.index('"mcp 商店"')
        assert contract.load_baseline(_path) == _data

    def test_none_and_the_project_one(self, tmp_path):
        assert contract.load_baseline(str(tmp_path / 'none.json')) == {'surfaces': {}}
        assert contract.baseline_path() == os.path.join(str(tmp_path / 'conf'), contract.BASELINE_NAME)
        contract.save_baseline(contract.baseline_path(), {'surfaces': {'cli a': {'items': {}}}})
        assert contract.load_baseline() == {'surfaces': {'cli a': {'items': {}}}}

    @pytest.mark.parametrize('text, says', [
        ('{', r'is not a contract baseline: Expecting'),
        ('[]', r'is not a contract baseline$'),
        ('{"surfaces": []}', r'is not a contract baseline$'),
    ])
    def test_what_is_not_one(self, tmp_path, text, says):
        _path = tmp_path / 'b.json'
        _path.write_text(text, encoding='utf-8')
        with pytest.raises(ValueError) as _raised:
            contract.load_baseline(str(_path))
        assert str(_raised.value).startswith(str(_path) + ' ') and re.search(says, str(_raised.value))


class TestKept:

    def test_beside_the_cases_other_artifacts(self, case, tmp_path):
        _before = int(time.time() * 1000)
        contract._keep(contract.Surface(kind='mcp', name='商店', items={'tool 加': {}}))
        _after = int(time.time() * 1000)
        assert len(case.artifacts) == 1 and case.artifacts[0]['kind'] == contract.ARTIFACT
        assert case.artifacts[0]['group'] == 'mcp 商店'
        _path = case.artifacts[0]['path']
        assert os.path.dirname(_path) == str(tmp_path / 'artifacts')
        _m = re.fullmatch(r'test_contract.py_TestX_the_case-mcp_-(\d+)\.json', os.path.basename(_path))
        assert _m and _before <= int(_m.group(1)) <= _after, os.path.basename(_path)
        _text = open(_path, encoding='utf-8').read()
        assert _text == json.dumps({'kind': 'mcp', 'name': '商店', 'items': {'tool 加': {}}, 'notes': []},
                                   ensure_ascii=False, indent=1, sort_keys=True)
        assert _text.index('"items"') < _text.index('"kind"')

    def test_outside_a_case(self, tmp_path):
        contract._keep(contract.Surface(kind='cli', name='git'))
        assert [re.sub(r'\d+', 'N', _f) for _f in os.listdir(tmp_path / 'artifacts')] == ['case-cli_git-N.json']


class TestTheJudgement:

    def test_no_baseline(self, case):
        _s = contract.Surface(kind='cli', name='git', items={'option --a': {}, 'option --b': {}})
        assert contract.no_breaking_change(_s) == Check(
            name='命令行工具 git：没有基准', ok=True, src=Source.SCHEMA, kind=Kind.GAP,
            expr='2 项；用 ipandora run --update-baseline 录入', claim='命令行工具 git 的命令面没有破坏性变化')

    def test_a_kind_it_has_no_name_for(self, case, tmp_path):
        _path = str(tmp_path / 'b.json')
        contract.save_baseline(_path, {'surfaces': {'grpc shop': {'items': {'method a': {}}}}})
        _c = contract.no_breaking_change(contract.Surface(kind='grpc', name='shop', items={'method a': {}}), _path)
        assert _c == Check(name='grpc shop 的契约', ok=True, src=Source.SCHEMA, expr='1 项，基准 1 项，没有变化',
                           claim='grpc shop 的契约没有破坏性变化（基准 {}）'.format(contract.digest({'method a': {}})))

    def test_against_a_baseline_given_by_path(self, case, tmp_path):
        _path = str(tmp_path / 'elsewhere.json')
        contract.save_baseline(_path, {'surfaces': {'mcp shop': {'items': {'tool a': {}, 'tool b': {}}}}})
        _s = contract.Surface(kind='mcp', name='shop', items={'tool a': {}}, notes=['x', 'y'])
        _c = contract.no_breaking_change(_s, _path)
        assert not _c.ok and _c.expr == '1 项，基准 2 项；破坏性：工具 b 没有了；没读到：x；y'

    def test_an_unknown_change_fails_it(self, case, tmp_path):
        _path = str(tmp_path / 'b.json')
        contract.save_baseline(_path, {'surfaces': {'mcp shop': {'items': {'tool a': {'k': 1}}}}})
        assert not contract.no_breaking_change(contract.Surface(kind='mcp', name='shop',
                                                                items={'tool a': {'k': 2}}), _path).ok


class TestUpdatingTheBaseline:

    def _artifact(self, tmp_path, name, kind=contract.ARTIFACT):
        _file = tmp_path / '{}.json'.format(name)
        _file.write_text(json.dumps({'kind': 'mcp', 'name': name, 'items': {'tool a': {}}}), encoding='utf-8')
        return {'kind': kind, 'path': str(_file)}

    def test_which_cases_are_taken(self):
        _schema = {'ok': False, 'src': Source.SCHEMA, 'kind': 'assert'}
        assert contract._accepted(NS(outcome='passed'))
        assert not contract._accepted(NS(outcome='skipped', checks=[_schema]))
        assert contract._accepted(NS(outcome='failed', checks=[_schema, {'ok': True, 'src': 'api'}]))
        assert not contract._accepted(NS(outcome='failed', checks=[{'ok': False, 'src': Source.SCHEMA,
                                                                    'kind': Kind.GAP}]))
        assert not contract._accepted(NS(outcome='failed'))

    def test_what_is_kept_and_what_is_replaced(self, tmp_path):
        _old = {'surfaces': {'mcp kept': {'items': {}}, 'mcp shop': {'items': {'tool old': {}}}}}
        _result = NS(cases=[
            NS(nodeid='t::skipped', outcome='skipped', artifacts=[self._artifact(tmp_path, 'skip')]),
            NS(nodeid='t::passed', outcome='passed', artifacts=[
                self._artifact(tmp_path, 'other', kind='screenshot'),
                {'kind': contract.ARTIFACT, 'path': str(tmp_path / 'gone.json')}, {'kind': contract.ARTIFACT},
                self._artifact(tmp_path, 'shop')])])
        _new = contract.updated_baseline(_old, _result)
        assert _new == {'surfaces': {
            'mcp kept': {'items': {}},
            'mcp shop': {'kind': 'mcp', 'name': 'shop', 'items': {'tool a': {}}, 'recorded': date.today().isoformat(),
                         'from': 't::passed'}}}
        assert _old['surfaces']['mcp shop'] == {'items': {'tool old': {}}}          # the old one is not changed

    def test_from_nothing(self):
        assert contract.updated_baseline(None, NS()) == {'surfaces': {}}
        assert contract.updated_baseline({'surfaces': None}, NS(cases=None)) == {'surfaces': {}}
