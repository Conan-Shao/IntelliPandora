# -*- coding: utf-8 -*-
"""
@File  : test_compare_mutants.py
@Time  : 2026-12-17

What mutation testing found unguarded in core/report/compare.py
(docs/design/decisions/32 §A2): the exact messages when a file is not a
report, the fields that record which run was compared with, reports whose
cases carry a name and no nodeid, and an archive lookup that must look past
an entry it skips rather than stop at it.
"""
import json
import logging

import pytest

from ipandora.core.report import ReportCase, ReportData, Status, compare


def _case(name, status=Status.PASS, perf=None):
    return ReportCase(name=name, nodeid='t.py::' + name, status=status, perf=perf or [])


def _previous(**fields):
    _data = {'run_id': 'run-old', 'generated': '2026-12-01 09:00:00', 'selector': 'tests/api', 'env': 'staging',
             'cases': [{'nodeid': 't.py::a', 'status': 'FAIL'}]}
    _data.update(fields)
    return _data


class TestLoad:

    def test_a_file_that_cannot_be_read(self, tmp_path):
        _path = tmp_path / 'missing.json'
        with pytest.raises(ValueError) as _raised:
            compare.load(str(_path))
        assert str(_raised.value).startswith('cannot read {}: '.format(_path))
        assert 'No such file' in str(_raised.value)

    def test_a_file_that_is_not_json(self, tmp_path):
        _path = tmp_path / 'report.json'
        _path.write_text('{not json', encoding='utf-8')
        with pytest.raises(ValueError) as _raised:
            compare.load(str(_path))
        assert str(_raised.value).startswith('{} is not JSON: Expecting property name'.format(_path))

    @pytest.mark.parametrize('content', [[1, 2], {'cases': {}}, {'run_id': 'x'}])
    def test_json_that_is_not_a_report(self, tmp_path, content):
        _path = tmp_path / 'report.json'
        _path.write_text(json.dumps(content), encoding='utf-8')
        with pytest.raises(ValueError) as _raised:
            compare.load(str(_path))
        assert str(_raised.value) == '{} is not an IntelliPandora report.json'.format(_path)

class TestAgainst:

    def test_it_records_the_run_it_compared_with(self):
        _out = compare.against(ReportData(cases=[_case('a', Status.FAIL)]), _previous(), compare.ARGUMENT)
        assert _out == {'source': 'argument', 'run_id': 'run-old', 'perf_compared': 0,
                        'generated': '2026-12-01 09:00:00', 'selector': 'tests/api', 'env': 'staging',
                        'newly_failing': [], 'still_failing': ['t.py::a'], 'recovered': []}

    def test_a_report_that_left_them_out(self):
        _out = compare.against(ReportData(cases=[]), {'cases': []}, compare.LOCAL_CACHE)
        assert (_out['run_id'], _out['generated'], _out['selector'], _out['env']) == ('', '', '', '')

    def test_a_report_without_cases(self):
        _out = compare.against(ReportData(cases=[_case('a', Status.FAIL)]), {'run_id': 'r'}, compare.ARGUMENT)
        assert (_out['newly_failing'], _out['still_failing']) == (['t.py::a'], [])

    def test_cases_named_and_not_numbered(self):
        # an earlier report format, and merged ones from other tools, give `name` and no `nodeid`
        _previous_run = {'cases': [{'name': 't.py::a', 'status': 'FAIL'}, {'name': 't.py::b', 'status': 'ERROR'}]}
        _out = compare.against(ReportData(cases=[_case('a', Status.FAIL), _case('b')]), _previous_run,
                               compare.ARGUMENT)
        assert (_out['still_failing'], _out['recovered']) == (['t.py::a'], ['t.py::b'])


def _series(median, device='Pixel 7', key='cold_start'):
    return {'key': key, 'median': median, 'stable': True, 'device': device}


class TestPreviousPerf:

    def test_an_entry_that_is_not_a_case_is_passed_over(self):
        _now = ReportData(cases=[_case('a', perf=[_series(600.0)])])
        _previous_run = {'cases': ['not a case', {'nodeid': 't.py::a', 'perf': [_series(640.0)]}]}
        assert compare.previous_perf(_now, _previous_run) == 1
        assert _now.cases[0].perf[0]['previous'] == 640.0

    def test_a_series_not_measured_before_is_passed_over(self):
        _now = ReportData(cases=[_case('a', perf=[_series(600.0, key='new_metric'), _series(600.0)])])
        assert compare.previous_perf(_now, {'cases': [{'nodeid': 't.py::a', 'perf': [_series(640.0)]}]}) == 1
        assert 'previous' not in _now.cases[0].perf[0] and _now.cases[0].perf[1]['previous'] == 640.0

    def test_cases_named_and_not_numbered(self):
        _now = ReportData(cases=[_case('a', perf=[_series(600.0)])])
        assert compare.previous_perf(_now, {'cases': [{'name': 't.py::a', 'perf': [_series(640.0)]}]}) == 1

    def test_a_report_without_cases(self):
        assert compare.previous_perf(ReportData(cases=[_case('a', perf=[_series(1.0)])]), {}) == 0

    def test_a_case_without_series(self):
        _bare = ReportCase(name='a', nodeid='t.py::a', status=Status.PASS)
        _bare.perf = None
        assert compare.previous_perf(ReportData(cases=[_bare]), {'cases': []}) == 0


def _archive(root, entries):
    """entries: (run_id, selector, env, report fields or None for no report.json)"""
    root.mkdir(parents=True, exist_ok=True)
    _index = []
    for _run_id, _selector, _env, _report in entries:
        if _report is not None:
            (root / _run_id).mkdir(parents=True, exist_ok=True)
            (root / _run_id / 'report.json').write_text(json.dumps(dict(_previous(**_report), run_id=_run_id)),
                                                        encoding='utf-8')
        _entry = {'run_id': _run_id, 'selector': _selector, 'env': _env}
        _index.append({_k: _v for _k, _v in _entry.items() if _v is not None})
    (root / 'index.json').write_text(json.dumps(_index), encoding='utf-8')


class TestCached:

    def test_this_run_already_archived_is_passed_over_not_the_end(self, tmp_path):
        # archiving puts the run itself first in the index: the one before it is the comparison
        _root = tmp_path / 'reports'
        _archive(_root, [('run-4', 's', '', {}), ('run-3', 's', '', {})])
        assert compare.cached(ReportData(run_id='run-4', selector='s'), str(_root))['run_id'] == 'run-3'

    def test_an_entry_outside_the_archive_is_passed_over_not_the_end(self, tmp_path):
        _root = tmp_path / 'reports'
        (tmp_path / 'report.json').write_text(json.dumps(_previous()), encoding='utf-8')
        _archive(_root, [('..', 's', '', None), ('run-3', 's', '', {})])
        assert compare.cached(ReportData(run_id='run-4', selector='s'), str(_root))['run_id'] == 'run-3'

    def test_an_unreadable_one_is_passed_over_and_said(self, tmp_path, caplog):
        _root = tmp_path / 'reports'
        _archive(_root, [('run-3', 's', '', None), ('run-2', 's', '', {})])
        with caplog.at_level(logging.WARNING, logger='default'):
            assert compare.cached(ReportData(run_id='run-4', selector='s'), str(_root))['run_id'] == 'run-2'
        _record = [_r for _r in caplog.records if 'skipping cached report' in _r.getMessage()]
        assert len(_record) == 1
        assert _record[0].getMessage() == 'skipping cached report {}: cannot read {}: [Errno 2] No such file or ' \
            "directory: '{}'".format(_root / 'run-3', _root / 'run-3', _root / 'run-3')

    @pytest.mark.parametrize('field', ['selector', 'env'])
    def test_no_selector_or_env_matches_an_empty_one(self, tmp_path, field):
        _root = tmp_path / 'reports'
        _archive(_root, [('run-3', None if field == 'selector' else 's', None if field == 'env' else '', {})])
        _now = ReportData(run_id='run-4', selector='' if field == 'selector' else 's', env='')
        assert compare.cached(_now, str(_root))['run_id'] == 'run-3'

    def test_another_env_does_not_match(self, tmp_path):
        _root = tmp_path / 'reports'
        _archive(_root, [('run-3', 's', 'staging', {})])
        assert compare.cached(ReportData(run_id='run-4', selector='s', env='prod'), str(_root)) is None
        assert compare.cached(ReportData(run_id='run-4', selector='s', env='staging'), str(_root))['run_id'] == 'run-3'

    def test_an_entry_without_a_run_id_is_not_the_archive_itself(self, tmp_path):
        _root = tmp_path / 'reports'
        _root.mkdir()
        (_root / 'report.json').write_text(json.dumps(_previous()), encoding='utf-8')
        (_root / 'index.json').write_text(json.dumps([{'selector': 's', 'env': ''}]), encoding='utf-8')
        assert compare.cached(ReportData(run_id='run-4', selector='s'), str(_root)) is None

    def test_the_archive_named_by_the_environment(self, tmp_path, monkeypatch):
        _root = tmp_path / 'elsewhere'
        _archive(_root, [('run-3', 's', '', {})])
        monkeypatch.setenv('IPANDORA_REPORTS_DIR', str(_root))
        assert compare.cached(ReportData(run_id='run-4', selector='s'))['run_id'] == 'run-3'
