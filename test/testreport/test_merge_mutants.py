# -*- coding: utf-8 -*-
"""
@File  : test_merge_mutants.py
@Time  : 2026-12-17

What mutation testing found unguarded in core/report/merge.py
(docs/design/decisions/32 §A2): merge_files() -- what `ipandora report merge`
calls -- passing on what it was given (the sources, the title, the consent to
mixed environments), the messages when merging is refused, and what a
merged report says about a shard that did not collect.
"""
import json

import pytest

from ipandora.core.report import ReportCase, ReportData, Status, merge, to_json
from ipandora.core.report.merge import _triage, merge_files


def case(name, status=Status.PASS, **kw):
    return ReportCase(name=name, nodeid='t.py::' + name, status=status, **kw)


def shard(run_id, *cases, **kw):
    return json.loads(to_json(ReportData(run_id=run_id, cases=list(cases), **kw)))


def write(tmp_path, name, data):
    _path = tmp_path / name
    _path.write_text(json.dumps(data), encoding='utf-8')
    return str(_path)


class TestRefused:

    def test_nothing(self):
        with pytest.raises(ValueError) as _raised:
            merge([])
        assert str(_raised.value) == 'nothing to merge'

    def test_the_same_run_twice(self):
        with pytest.raises(ValueError) as _raised:
            merge([shard('r1'), shard('r2'), shard('r1'), shard('r2')])
        assert str(_raised.value) == 'the same run was given more than once: r1, r2'

    def test_mixed_environments(self):
        with pytest.raises(ValueError) as _raised:
            merge([shard('r1', env='staging'), shard('r2')])
        assert str(_raised.value) == ('shards ran against different environments (default, staging); one verdict '
                                      'over them is probably a mistake. Pass allow_mixed_env / --allow-mixed-env '
                                      'if it is not')


class TestMergeFiles:

    def test_it_passes_on_what_it_was_given(self, tmp_path):
        _a = write(tmp_path, 'a.json', shard('r1', case('a'), env='staging'))
        _b = write(tmp_path, 'b.json', shard('r2', case('b')))
        _report, _read = merge_files([_a, _b], title='夜间回归', allow_mixed_env=True)
        assert _read == [_a, _b]
        assert _report.title == '夜间回归'
        assert _report.env == 'default + staging'
        assert [_s['source'] for _s in _report.shards] == [_a, _b]

    def test_a_baseline_it_was_given(self, tmp_path):
        _a = write(tmp_path, 'a.json', shard('r1', case('a')))
        _base = write(tmp_path, 'judgements.json', {'cases': {'t.py::a': {'state': 'passed', 'claims': []}}})
        _report, _ = merge_files([_a], baseline=_base)
        assert _report.baseline == _base
        _report, _ = merge_files([_a])
        assert _report.baseline == ''

    def test_a_baseline_that_is_not_one(self, tmp_path):
        _a = write(tmp_path, 'a.json', shard('r1', case('a')))
        _bad = write(tmp_path, 'judgements.json', {'cases': []})
        with pytest.raises(ValueError) as _raised:
            merge_files([_a], baseline=_bad)
        assert str(_raised.value) == 'cannot read baseline {}: {} is not a judgement inventory'.format(_bad, _bad)
        _gone = str(tmp_path / 'none.json')
        with pytest.raises(ValueError) as _raised:
            merge_files([_a], baseline=_gone)
        assert str(_raised.value) == 'baseline {} does not exist'.format(_gone)


class TestWhatTheMergeSays:

    def test_shards_given_without_their_sources(self):
        assert [_s['source'] for _s in merge([shard('r1'), shard('r2')]).shards] == ['', '']

    def test_one_environment_named_as_it_was(self):
        assert merge([shard('r1'), shard('r2')]).env == ''
        assert merge([shard('r1', env='staging'), shard('r2', env='staging')]).env == 'staging'

    def test_a_shard_that_did_not_collect_is_named(self):
        _merged = merge([shard('', collect_error='boom'), shard('r2', collect_error='bang'), shard('', collect_error='x')],
                        sources=['shard-a.json', 'shard-b.json', ''])
        assert _merged.collect_error == '[shard-a.json] boom\n[r2] bang\n[?] x'

    def test_the_triage_headline(self):
        _cases = [case('a', Status.FAIL, category='defect'), case('b', Status.FAIL, category='environment'),
                  case('c', Status.FAIL, category='defect')]
        assert _triage(_cases)['headline'] == '2 defect, 1 environment'
        assert _triage([case('a')])['headline'] == 'nothing to triage'

    def test_a_case_no_shard_reported(self):
        _merged = merge([shard('r1', case('a'))], baseline={'cases': {
            't.py::a': {'state': 'passed', 'claims': ['a']},
            't.py::gone': {'state': 'passed', 'claims': ['x == 1', 'y == 2']}}})
        [_deleted] = [_c for _c in _merged.judgement_changes if _c['nodeid'] == 't.py::gone']
        assert (_deleted['kind'], _deleted['before'], _deleted['note']) == (
            'deleted', '用例不见了', '基线里有 2 条判定；合并的分片里都没有它')
