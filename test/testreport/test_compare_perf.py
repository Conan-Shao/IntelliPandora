# -*- coding: utf-8 -*-
"""
@File  : test_compare_perf.py
@Time  : 2026-12-03

The performance table's "上次" column (docs/design/decisions/20 §7): compared
with an earlier run, each series shows the median that run measured for the
same case, metric and device -- and none when the device differs.
"""
import json

from ipandora.core.report import ReportCase, ReportData, to_html
from ipandora.core.report import compare

PIXEL = 'Google Pixel 7 / Android 14'


def _series(key='cold_start', median=640.0, device=PIXEL, stable=True, name='冷启动', unit='ms'):
    return {'key': key, 'name': name, 'unit': unit, 'values': [median] * 3, 'median': median,
            'low': median, 'high': median, 'spread': 0.0, 'stable': stable, 'device': device,
            'emulator': False, 'baseline': None, 'limit': None}


def _report(*series):
    return ReportData(run_id='run-now', cases=[ReportCase(name='a', nodeid='t.py::test_start', status='PASS',
                                                          perf=[dict(_s) for _s in series])])


def _previous(*series, nodeid='t.py::test_start'):
    return {'run_id': 'run-before', 'cases': [{'nodeid': nodeid, 'status': 'PASS', 'perf': list(series)}]}


def test_each_series_gets_what_the_previous_run_measured():
    _r = _report(_series(median=640.0), _series(key='warm_start', median=300.0, name='温启动'))
    _against = compare.against(_r, _previous(_series(median=600.0), _series(key='warm_start', median=310.0,
                                                                              stable=False)), compare.ARGUMENT)
    assert _against['perf_compared'] == 2
    _cold, _warm = _r.cases[0].perf
    assert (_cold['previous'], _cold['previous_stable']) == (600.0, True)
    assert (_warm['previous'], _warm['previous_stable']) == (310.0, False)


def test_another_device_or_case_or_metric_is_not_compared():
    _r = _report(_series())
    compare.against(_r, _previous(_series(device='Samsung SM-A515F / Android 13')), compare.ARGUMENT)
    assert 'previous' not in _r.cases[0].perf[0]
    compare.against(_r, _previous(_series(), nodeid='t.py::test_other'), compare.ARGUMENT)
    assert 'previous' not in _r.cases[0].perf[0]
    compare.against(_r, _previous(_series(key='warm_start')), compare.ARGUMENT)
    assert 'previous' not in _r.cases[0].perf[0]
    # a series the previous run could not measure has no median to show
    _unmeasured = dict(_series(), median=None, values=[])
    assert compare.against(_r, _previous(_unmeasured), compare.ARGUMENT)['perf_compared'] == 0


def test_the_column_shows_the_previous_median_and_the_change():
    _r = _report(_series(median=660.0), _series(key='warm_start', median=300.0, name='温启动'))
    compare.attach(_r, compare_with=None, cache=False)
    assert '<th scope="col">上次</th>' not in to_html(_r)          # no comparison, no column
    _r.against_run = compare.against(_r, _previous(_series(median=600.0)), compare.ARGUMENT)
    _html = to_html(_r)
    assert '<th scope="col">上次</th>' in _html
    assert '600 ms（+10%）' in _html
    # the warm start was not in the previous run
    assert _html.count('<td class="e">—</td>') >= 1


def test_from_a_report_json_on_disk(tmp_path):
    _file = tmp_path / 'report.json'
    _file.write_text(json.dumps(_previous(_series(median=500.0, stable=False))), encoding='utf-8')
    _r = _report(_series(median=640.0))
    compare.attach(_r, compare_with=str(_file))
    assert _r.against_run['perf_compared'] == 1 and _r.cases[0].perf[0]['previous'] == 500.0
    assert '500 ms（+28%） · 上次不稳定' in to_html(_r)
