# -*- coding: utf-8 -*-
"""
@File  : test_calibration_mutants.py
@Time  : 2026-12-15

What systematic mutation testing of core/eval/calibration.py found unguarded
(docs/design/decisions/31 §A2): the record's exact fields and file format,
the bar's edges (a judge exactly at it counts) and what each refusal says.
"""
import hashlib
import json
import os
from datetime import date

import pytest

from ipandora.core.eval import calibration
from ipandora.core.eval.annotate import DETERMINISTIC
from ipandora.core.eval.trial import LLM_JUDGE

GROUP = {'n': 50, 'agreement': 0.9, 'kappa': 0.72, 'interval': [0.6, 0.84], 'one_category': False}


def _calibrated(*groups):
    return {'groups': [dict(GROUP, group=_g) for _g in groups]}


def _counted(tmp_path, judges, min_kappa=0.6, min_n=50):
    _path = tmp_path / 'rec.json'
    calibration.write(str(_path), {'kind': calibration.KIND, 'judges': judges})
    return calibration.Counted.declared(str(_path), min_kappa, min_n)


class TestRecord:

    def test_a_record_names_each_judge_and_nothing_else(self):
        assert calibration.record(_calibrated('judge-a', '', DETERMINISTIC)) == {
            'kind': calibration.KIND, 'version': 1, 'made': date.today().isoformat(), 'compared': 'judge / human',
            'categorical': False, 'judges': [dict(GROUP, claim='judge-a')]}

    def test_the_labels_it_stands_for(self, tmp_path):
        _labels = tmp_path / 'labels.jsonl'
        _labels.write_bytes('{"a": "是"}\n'.encode('utf-8'))
        _out = calibration.record(_calibrated('j'), labels=str(_labels), compared='a / b', categorical=True)
        assert (_out['labels'], _out['labels_sha256'], _out['compared'], _out['categorical']) == (
            'labels.jsonl', hashlib.sha256(_labels.read_bytes()).hexdigest(), 'a / b', True)

    def test_written_as_sorted_indented_utf8_json(self, tmp_path):
        _data = {'b': '评委', 'a': [1]}
        _path = calibration.write(str(tmp_path / 'deep' / 'rec.json'), _data)
        assert _path == str(tmp_path / 'deep' / 'rec.json')
        assert open(_path, 'rb').read() == (json.dumps(_data, ensure_ascii=False, indent=2, sort_keys=True)
                                            + '\n').encode('utf-8')

    @pytest.mark.parametrize('content', [
        '[]', '{"kind": "other", "judges": []}', '{"judges": []}',
        '{"kind": "ipandora.judge-calibration", "judges": {}}',
    ])
    def test_what_is_not_a_record(self, tmp_path, content):
        _path = tmp_path / 'x.json'
        _path.write_text(content, encoding='utf-8')
        with pytest.raises(ValueError) as _info:
            calibration.load(str(_path))
        assert str(_info.value) == '{} is not a judge calibration record (ipandora eval agreement --record)'.format(
            _path)

    def test_a_record_is_read_as_utf8(self, tmp_path):
        _path = tmp_path / 'rec.json'
        _path.write_bytes(json.dumps({'kind': calibration.KIND, 'judges': [{'claim': '评委'}]},
                                     ensure_ascii=False).encode('utf-8'))
        assert calibration.load(str(_path))['judges'] == [{'claim': '评委'}]


class TestTheBar:

    @pytest.mark.parametrize('min_kappa', [-1, 1, 0.6])
    def test_any_kappa_from_minus_one_to_one(self, tmp_path, min_kappa):
        assert _counted(tmp_path, [], min_kappa=min_kappa).min_kappa == min_kappa

    @pytest.mark.parametrize('min_kappa', [-1.01, 1.01, True, '0.6'])
    def test_not_a_kappa(self, tmp_path, min_kappa):
        with pytest.raises(ValueError) as _info:
            _counted(tmp_path, [], min_kappa=min_kappa)
        assert str(_info.value) == 'min_kappa is a kappa, between -1 and 1: {!r}'.format(min_kappa)

    def test_one_row_is_a_bar(self, tmp_path):
        assert _counted(tmp_path, [], min_n=1).min_n == 1

    @pytest.mark.parametrize('min_n', [0, True, 1.5])
    def test_not_a_number_of_rows(self, tmp_path, min_n):
        with pytest.raises(ValueError) as _info:
            _counted(tmp_path, [], min_n=min_n)
        assert str(_info.value) == 'min_n is a number of labelled rows, 1 or more: {!r}'.format(min_n)


class TestWhyNot:

    def test_a_judge_exactly_at_the_bar_counts(self, tmp_path):
        _c = _counted(tmp_path, [dict(GROUP, claim='j', n=50, kappa=0.6)])
        assert _c.why_not('j') == '' and _c.claims == ['j']

    def test_one_row_short(self, tmp_path):
        assert _counted(tmp_path, [dict(GROUP, claim='j', n=49)]).why_not('j') == '校准只有 49 行，少于声明的 50'

    def test_no_rows_at_all(self, tmp_path):
        assert _counted(tmp_path, [dict(GROUP, claim='j', n=None)], min_n=1).why_not('j') == \
            '校准只有 0 行，少于声明的 1'

    def test_one_answer_only(self, tmp_path):
        assert _counted(tmp_path, [dict(GROUP, claim='j', one_category=True)]).why_not('j') == \
            '校准样本只有一种结论，看不出评委能不能区分'

    def test_below_the_kappa(self, tmp_path):
        assert _counted(tmp_path, [dict(GROUP, claim='j', kappa=0.555)]).why_not('j') == \
            '校准 kappa 0.56 低于声明的 0.6'
        assert _counted(tmp_path, [dict(GROUP, claim='j', kappa=None)]).why_not('j') == '校准 kappa 没有 低于声明的 0.6'

    def test_a_judge_the_record_does_not_name(self, tmp_path):
        _c = _counted(tmp_path, [dict(GROUP, claim='j')])
        assert _c.why_not('other') == _c.why_not(None) == (
            '校准记录 rec.json 里没有这个评委：评委、模型、提示或评分标准变了，claim 跟着变，要重新标注、重新写记录')


class TestMark:

    def test_marks_model_judges_only(self, tmp_path):
        _c = _counted(tmp_path, [dict(GROUP, claim='j')])
        _checks = [{'src': LLM_JUDGE, 'claim': 'j'}, {'src': LLM_JUDGE, 'claim': 'x'}, {'src': LLM_JUDGE},
                   {'src': 'output', 'claim': 'j'}]
        _c.mark(_checks)
        assert _checks[0] == {'src': LLM_JUDGE, 'claim': 'j', 'counted': True,
                              'calibration': '已校准：kappa 0.72，50 行（rec.json）'}
        assert _checks[1]['counted'] is False and _checks[1]['calibration'] == _c.why_not('x')
        assert _checks[2]['counted'] is False
        assert _checks[3] == {'src': 'output', 'claim': 'j'}


class TestFromSpec:

    def test_nothing_declared(self):
        assert calibration.from_spec(None, '.') is None

    @pytest.mark.parametrize('value', ['x', {'record': 'r.json', 'min_kappa': 0.6},
                                       {'record': 'r.json', 'min_kappa': 0.6, 'min_n': 5, 'extra': 1}])
    def test_all_three_and_nothing_else(self, value):
        with pytest.raises(ValueError) as _info:
            calibration.from_spec(value, '.')
        assert str(_info.value) == ("COUNT_JUDGES is {'record': 'judge_calibration.json', 'min_kappa': 0.6, "
                                    "'min_n': 50}; all three are required")

    @pytest.mark.parametrize('record', ['', 3, None])
    def test_the_record_is_a_path(self, record):
        with pytest.raises(ValueError) as _info:
            calibration.from_spec({'record': record, 'min_kappa': 0.6, 'min_n': 5}, '.')
        assert str(_info.value) == 'COUNT_JUDGES record is the path of a calibration record'

    def test_relative_to_the_spec_unless_absolute(self, tmp_path):
        _c = _counted(tmp_path, [])
        _spec = {'record': 'rec.json', 'min_kappa': 0.6, 'min_n': 5}
        assert calibration.from_spec(_spec, str(tmp_path)).record == os.path.join(str(tmp_path), 'rec.json')
        assert calibration.from_spec(dict(_spec, record=_c.record), '/elsewhere').record == _c.record
