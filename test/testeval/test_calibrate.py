# -*- coding: utf-8 -*-
"""
@File  : test_calibrate.py
@Time  : 2026-12-11

The judge calibration gate (docs/design/decisions/29 §3.3): agreement with
people per judge -- never pooled across judges or dimensions -- with the
kappa's interval, and an exit code a CI job can stop a merge on.
"""
import json
import subprocess
import sys

from ipandora.core.eval import annotate

GOOD = 'judge 测的是 issue 说的问题 v1 by judge v1 (claude)'
BAD = 'judge 解释是否清楚 v2 by judge v1 (claude)'


def _rows(claim, agree, disagree, start=True):
    """`agree` rows where judge and human say the same, `disagree` where they differ; both answers used."""
    _out = []
    for _i in range(agree):
        _v = (_i % 2 == 0) == start
        _out.append({'claim': claim, 'judge': _v, 'human': _v})
    for _i in range(disagree):
        _v = _i % 2 == 0
        _out.append({'claim': claim, 'judge': _v, 'human': not _v})
    return _out


def _cli(*args):
    return subprocess.run([sys.executable, '-m', 'ipandora.run', 'eval', 'agreement'] + list(args),
                          capture_output=True, text=True, timeout=120)


class TestCalibrate:

    def test_one_agreement_per_judge(self):
        _c = annotate.calibrate(_rows(GOOD, 38, 2) + _rows(BAD, 24, 16), min_kappa=0.6)
        _by = {_g['group']: _g for _g in _c['groups']}
        assert _by[GOOD]['kappa'] > 0.8 and _by[BAD]['kappa'] < 0.3
        # pooled, the bad judge would hide behind the good one: 62 of 80 agree
        assert annotate.agreement(_rows(GOOD, 38, 2) + _rows(BAD, 24, 16))['kappa'] > 0.5
        assert not _c['passed'] and len(_c['problems']) == 1 and BAD in _c['problems'][0]

    def test_too_few_rows(self):
        _c = annotate.calibrate(_rows(GOOD, 9, 0), min_kappa=0.6, min_n=30)
        assert not _c['passed'] and '只有 9 行' in _c['problems'][0]
        assert annotate.calibrate(_rows(GOOD, 30, 0), min_kappa=0.6, min_n=30)['passed']

    def test_no_kappa_is_below_any_bar(self):
        _c = annotate.calibrate([{'claim': GOOD, 'judge': None, 'human': True}], min_kappa=0.0)
        assert not _c['passed'] and 'kappa 没有' in _c['problems'][0]

    def test_without_a_bar_it_only_measures(self):
        assert annotate.calibrate(_rows(BAD, 1, 9))['passed']

    def test_an_export_without_the_claim_column_is_one_group(self):
        _old = [{'judge': _r['judge'], 'human': _r['human']} for _r in _rows(GOOD, 10, 2)]
        _c = annotate.calibrate(_old)
        assert [_g['group'] for _g in _c['groups']] == ['']
        assert _c['groups'][0]['kappa'] == annotate.agreement(_old)['kappa']

    def test_pooled_on_request(self):
        _c = annotate.calibrate(_rows(GOOD, 10, 0) + _rows(BAD, 10, 0), by=None)
        assert len(_c['groups']) == 1 and _c['groups'][0]['n'] == 20

    def test_the_interval(self):
        _few = annotate.calibrate(_rows(GOOD, 18, 2))['groups'][0]
        _many = annotate.calibrate(_rows(GOOD, 180, 20))['groups'][0]
        for _g in (_few, _many):
            assert _g['interval'][0] <= _g['kappa'] <= _g['interval'][1]
        # ten times the rows, a much narrower interval around about the same kappa
        assert (_many['interval'][1] - _many['interval'][0]) < 0.5 * (_few['interval'][1] - _few['interval'][0])
        assert annotate.calibrate(_rows(GOOD, 18, 2))['groups'][0]['interval'] == _few['interval']

    def test_categories(self):
        _rows3 = [{'claim': GOOD, 'judge_label': _x, 'human': _y}
                  for _x, _y in [('是', '是'), ('部分', '部分'), ('否', '否'), ('是', '部分')] * 5]
        _g = annotate.calibrate(_rows3, a='judge_label', categorical=True)['groups'][0]
        assert _g['n'] == 20 and _g['agreement'] == 0.75


class TestTheExport:

    def test_samples_name_the_judge(self):
        from ipandora.core.eval import EvalRun, Manifest, Trial
        _run = EvalRun(run_id='r', manifest=Manifest(trials=1), tasks=[{'id': 'a'}], trials=[
            Trial(task_id='a', index=0, checks=[{'name': 'x', 'ok': True, 'src': 'llm_judge', 'claim': GOOD}])])
        assert annotate.samples(_run)[0]['claim'] == GOOD


class TestTheCommand:

    def test_passes_and_fails(self, tmp_path):
        _path = tmp_path / 'labels.jsonl'
        _path.write_text('\n'.join(json.dumps(_r, ensure_ascii=False)
                                   for _r in _rows(GOOD, 38, 2) + _rows(BAD, 24, 16)), encoding='utf-8')
        _done = _cli(str(_path))
        assert _done.returncode == 0 and GOOD in _done.stdout and BAD in _done.stdout
        assert '95% 区间' in _done.stdout
        _done = _cli(str(_path), '--min-kappa', '0.6')
        assert _done.returncode == 1 and '未达标' in _done.stdout and BAD in _done.stdout.split('未达标')[1]
        _done = _cli(str(_path), '--min-kappa', '0.6', '--min-n', '50')
        assert _done.returncode == 1 and '少于 50' in _done.stdout
        _good = tmp_path / 'good.jsonl'
        _good.write_text('\n'.join(json.dumps(_r, ensure_ascii=False) for _r in _rows(GOOD, 38, 2)),
                         encoding='utf-8')
        assert _cli(str(_good), '--min-kappa', '0.6', '--min-n', '30').returncode == 0


class TestWhatCR51Found:

    def test_one_answer_only_is_no_evidence(self):
        # people marked every row yes, and so did an always-yes judge: kappa is 0/0,
        # called 1.0 -- the gate passed a judge that cannot tell anything apart
        _rows = [{'claim': GOOD, 'judge': True, 'human': True} for _ in range(60)]
        _c = annotate.calibrate(_rows, min_kappa=0.8, min_n=50)
        assert not _c['passed'] and '全是同一个结论（是）' in _c['problems'][0]
        assert _c['groups'][0]['one_category'] and _c['groups'][0]['interval'] is None
        # without a bar it is only measured, and agreement() keeps its convention
        assert annotate.calibrate(_rows)['passed'] and annotate.agreement(_rows)['kappa'] == 1.0

    def test_resamples_of_one_answer_do_not_widen_the_interval(self):
        # 95% yes, a judge that always says yes: kappa 0. Resamples that drew only yes
        # were counted as kappa 1.0 and the interval reached 1.0
        _rows = [{'claim': GOOD, 'judge': True, 'human': _i < 57} for _i in range(60)]
        _g = annotate.calibrate(_rows)['groups'][0]
        assert _g['kappa'] == 0.0 and _g['interval'][1] < 0.5

    def test_code_checks_are_one_group(self):
        # an --all-checks export labelled by two people: every code check has its own claim,
        # and grouping by it made one group per row
        _code = [{'claim': 'status == {}'.format(_i), 'source': 'derived', 'judge': True, 'human': _i % 7 != 0}
                 for _i in range(40)]
        _judged = _rows(GOOD, 10, 0)
        for _r in _judged:
            _r['source'] = 'llm_judge'
        _c = annotate.calibrate(_code + _judged)
        assert sorted(_g['group'] for _g in _c['groups']) == sorted([annotate.DETERMINISTIC, GOOD])

    def test_an_export_without_claims_is_named(self, tmp_path):
        _path = tmp_path / 'old.jsonl'
        _path.write_text('\n'.join(json.dumps({'judge': _r['judge'], 'human': _r['human']})
                                   for _r in _rows(GOOD, 10, 2)), encoding='utf-8')
        _done = _cli(str(_path))
        assert _done.returncode == 0 and '没有 claim 一栏' in _done.stdout
        assert annotate.calibrate([{'claim': GOOD, 'judge': True, 'human': True}])['unnamed'] is False

    def test_the_command_says_there_is_no_kappa(self, tmp_path):
        _path = tmp_path / 'yes.jsonl'
        _path.write_text('\n'.join(json.dumps({'claim': GOOD, 'judge': True, 'human': True}, ensure_ascii=False)
                                   for _ in range(30)), encoding='utf-8')
        _done = _cli(str(_path), '--min-kappa', '0.6')
        assert _done.returncode == 1 and '只有一种结论，没有 kappa' in _done.stdout
