# -*- coding: utf-8 -*-
"""
@File  : test_count_judges.py
@Time  : 2026-12-12

A model judge's verdicts count towards success only when the spec declares
it (COUNT_JUDGES) and the calibration record shows that judge at the
declared bar (docs/design/decisions/29 §3.3). By default none does.
"""
import json
import os
import subprocess
import sys

import pytest

from ipandora.core.assertion.check import Check
from ipandora.core.eval import AgentResult, annotate, calibration, dataset, evaluate, run, spec
from ipandora.core.eval.trial import Manifest

GOOD = 'judge 测的是 issue 说的问题 v1 by judge v1 (claude)'
WEAK = 'judge 解释是否清楚 v1 by judge v1 (claude)'
NEW = 'judge 测的是 issue 说的问题 v2 by judge v1 (claude)'


def _labels(claim, agree, disagree):
    _rows = []
    for _i in range(agree):
        _rows.append({'claim': claim, 'source': 'llm_judge', 'judge': _i % 2 == 0, 'human': _i % 2 == 0})
    for _i in range(disagree):
        _rows.append({'claim': claim, 'source': 'llm_judge', 'judge': _i % 2 == 0, 'human': _i % 2 != 0})
    return _rows


@pytest.fixture
def record(tmp_path):
    """GOOD: 60 rows, kappa 0.9. WEAK: 60 rows, kappa 0.2. Neither of the others is in it."""
    _path = tmp_path / 'labels.jsonl'
    annotate.export(_labels(GOOD, 57, 3) + _labels(WEAK, 36, 24), str(_path))
    _c = annotate.calibrate(annotate.read(str(_path)))
    return calibration.write(str(tmp_path / 'judge_calibration.json'), calibration.record(_c, labels=str(_path)))


def _grade(judge_ok, claim=GOOD):
    """A deterministic check that holds, and a model judge's that holds or not."""
    def _grade(task, result):
        return [Check('答案对', True), Check('解释清楚', judge_ok, src='llm_judge', claim=claim)]
    return _grade


def _run(judges=None, judge_ok=False, claim=GOOD):
    _data = dataset.from_records([{'id': 'a', 'input': 'x', 'expected': 1}], name='d')
    return evaluate(_data, agent=lambda t: AgentResult(output=1), grade=_grade(judge_ok, claim), judges=judges)


class TestTheRecord:

    def test_what_it_holds(self, record):
        _data = calibration.load(record)
        _by = {_j['claim']: _j for _j in _data['judges']}
        assert set(_by) == {GOOD, WEAK} and _by[GOOD]['n'] == 60
        assert _by[GOOD]['kappa'] == pytest.approx(0.9) and _by[WEAK]['kappa'] == pytest.approx(0.2)
        assert _data['labels'] == 'labels.jsonl' and len(_data['labels_sha256']) == 64

    def test_not_a_record(self, tmp_path):
        _path = tmp_path / 'x.json'
        _path.write_text('{"tasks": {}}', encoding='utf-8')
        with pytest.raises(ValueError, match='not a judge calibration record'):
            calibration.load(str(_path))

    def test_the_bar_is_the_user_s_to_set(self, record):
        for _kappa, _n in ((None, 50), (0.6, None), (2, 50), (0.6, 0), (True, 50)):
            with pytest.raises(ValueError):
                calibration.Counted.declared(record, _kappa, _n)


class TestWhichJudgesCount:

    def test_by_default_none(self):
        _trial = _run(judge_ok=False).trials[0]
        # the judge said no, the code check said yes: success, as before
        assert _trial.success is True and 'counted' not in _trial.checks[1]

    def test_a_calibrated_judge_counts(self, record):
        _counted = calibration.Counted.declared(record, 0.6, 50)
        _run_ = _run(_counted, judge_ok=False)
        _trial = _run_.trials[0]
        assert _trial.success is False and _trial.checks[1]['counted'] is True
        assert '已校准：kappa 0.90，60 行' in _trial.checks[1]['calibration']
        assert _run_.manifest.judges_counted == [GOOD] and len(_run_.manifest.calibration) == 64
        assert _run_.summary()['judge_counted'] == 1
        assert _run(_counted, judge_ok=True).trials[0].success is True

    @pytest.mark.parametrize('claim,kappa,n,why', [
        (WEAK, 0.6, 50, '校准 kappa 0.20 低于声明的 0.6'),
        (GOOD, 0.6, 100, '校准只有 60 行，少于声明的 100'),
        (NEW, 0.6, 50, '里没有这个评委'),            # its rubric's version changed: labelled for v1, judging v2
    ])
    def test_one_that_does_not_reach_the_bar_is_shown_only(self, record, claim, kappa, n, why):
        _trial = _run(calibration.Counted.declared(record, kappa, n), judge_ok=False, claim=claim).trials[0]
        assert _trial.success is True and _trial.checks[1]['counted'] is False
        assert why in _trial.checks[1]['calibration']

    def test_one_answer_only_does_not_count(self, tmp_path):
        _rows = [{'claim': GOOD, 'source': 'llm_judge', 'judge': True, 'human': True}] * 60
        _record = calibration.write(str(tmp_path / 'r.json'),
                                    calibration.record(annotate.calibrate(_rows)))
        _counted = calibration.Counted.declared(_record, 0.6, 50)
        assert '只有一种结论' in _counted.why_not(GOOD) and _counted.claims == []

    def test_an_uncertain_verdict_counts_for_nothing(self, record):
        def _grade(task, result):
            return [Check('答案对', True), Check('解释清楚', False, src='llm_judge', claim=GOOD)]
        _data = dataset.from_records([{'id': 'a', 'input': 'x', 'expected': 1}], name='d')
        _trial = evaluate(_data, agent=lambda t: AgentResult(output=1), grade=_grade,
                          judges=calibration.Counted.declared(record, 0.6, 50)).trials[0]
        _trial.checks[1]['uncertain'] = True
        assert _trial.success is True


class TestComparability:

    def test_counting_a_judge_changes_what_success_means(self):
        _old = Manifest(dataset_hash='h')
        _now = Manifest(dataset_hash='h', judges_counted=[GOOD])
        assert any('计入成败的模型评委不同' in _p for _p in _now.comparable_with(_old))
        # a baseline written before the field existed counted none: still comparable with none
        assert Manifest.from_dict({'dataset_hash': 'h'}).comparable_with(Manifest(dataset_hash='h')) == []


class TestTheSpec:

    def _spec(self, tmp_path, declaration):
        (tmp_path / 'tasks.yaml').write_text('name: d\ntasks:\n  - {id: a, input: x, expected: 1}\n',
                                             encoding='utf-8')
        _path = tmp_path / 'spec.py'
        _path.write_text('\n'.join([
            'from ipandora.core.assertion.check import Check',
            "DATASET = 'tasks.yaml'",
            'COUNT_JUDGES = {}'.format(declaration),
            'def agent(task):',
            '    return 1',
            'def grade(task, result):',
            "    return [Check('答案对', True), Check('解释清楚', False, src='llm_judge', claim={!r})]".format(GOOD),
        ]) + '\n', encoding='utf-8')
        return str(_path)

    def test_declared(self, tmp_path, record):
        _s = spec.load(self._spec(tmp_path, {'record': os.path.basename(record), 'min_kappa': 0.6, 'min_n': 50}))
        assert _s.judges.claims == [GOOD]

    def test_not_declared(self, tmp_path):
        _s = spec.load(self._spec(tmp_path, None))
        assert _s.judges is None

    @pytest.mark.parametrize('declaration,match', [
        ({'record': 'judge_calibration.json', 'min_kappa': 0.6}, 'all three are required'),
        ({'record': 'missing.json', 'min_kappa': 0.6, 'min_n': 50}, 'COUNT_JUDGES'),
        ('judge_calibration.json', 'all three are required'),
    ])
    def test_a_declaration_that_is_wrong_stops_the_run(self, tmp_path, record, declaration, match):
        with pytest.raises(ValueError, match=match):
            spec.load(self._spec(tmp_path, repr(declaration) if isinstance(declaration, str) else declaration))

    def test_end_to_end(self, tmp_path):
        _labels_path = tmp_path / 'labels.jsonl'
        annotate.export(_labels(GOOD, 57, 3), str(_labels_path))
        _env = dict(os.environ)
        _done = subprocess.run([sys.executable, '-m', 'ipandora.run', 'eval', 'agreement', str(_labels_path),
                                '--record', str(tmp_path / 'judge_calibration.json')],
                               capture_output=True, text=True, timeout=120, env=_env)
        assert _done.returncode == 0 and '校准记录写到' in _done.stdout
        _spec_path = self._spec(tmp_path, {'record': 'judge_calibration.json', 'min_kappa': 0.6, 'min_n': 50})
        _done = subprocess.run([sys.executable, '-m', 'ipandora.run', 'eval', 'run', _spec_path,
                                '-o', str(tmp_path / 'out'), '--no-baseline'],
                               capture_output=True, text=True, timeout=180, env=_env)
        _report = json.loads((tmp_path / 'out' / 'report.json').read_text(encoding='utf-8'))
        assert _report['manifest']['judges_counted'] == [GOOD]
        assert _report['summary']['successes'] == 0 and _report['summary']['judge_counted'] == 1
        _html = (tmp_path / 'out' / 'report.html').read_text(encoding='utf-8')
        assert '（计入）' in _html and '按声明的校准计入成功率和结论' in _html


class TestWhatCR52Found:

    def test_a_counted_judge_judges_the_reference_too(self, record):
        # the reference is rejected by a judge that counts: the task is wrong, not the agent
        _data = dataset.from_records([{'id': 'a', 'input': 'x', 'expected': 1, 'reference': 1}], name='d')
        _rejects = _grade(judge_ok=False)
        assert run.selfcheck(_data, _rejects) == []
        _problems = run.selfcheck(_data, _rejects, calibration.Counted.declared(record, 0.6, 50))
        assert [_p['kind'] for _p in _problems] == ['fails']
        _done = evaluate(_data, agent=lambda t: AgentResult(output=1), grade=_rejects,
                         judges=calibration.Counted.declared(record, 0.6, 50))
        assert _done.trials[0].category == 'task'
