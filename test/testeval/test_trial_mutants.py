# -*- coding: utf-8 -*-
"""
@File  : test_trial_mutants.py
@Time  : 2026-12-27

core/eval/trial.py, read exactly: when a trial succeeded, what it scored, what
its record keeps and what makes two runs' scores not comparable.
Written with the eval mutation suite (docs/design/decisions/35 §A5).
"""
import platform
import re
from datetime import datetime

import pytest

from ipandora.core.assertion.check import Check, Kind
from ipandora.core.eval import trial as tr
from ipandora.core.eval.trial import AgentResult, Graded, Manifest, Trial

OK, BAD = {'ok': True}, {'ok': False}


def trial(*checks, **more):
    return Trial(**dict({'task_id': 't', 'index': 0, 'checks': [dict(_c) for _c in checks]}, **more))


class TestWhatDecides:

    @pytest.mark.parametrize('check, counts', [
        (OK, True), (dict(OK, src='llm_judge'), False), (dict(OK, src='llm_judge', counted=True), True),
        (dict(OK, src='llm_judge', counted=1), False), (dict(OK, uncertain=True), False), (dict(OK, kind='gap'), False),
        (dict(OK, src='llm_judge', counted=True, uncertain=True), False), (dict(OK, src='code', kind='assert'), True)])
    def test_which_checks_count(self, check, counts):
        assert trial(check).counted() == ([check] if counts else [])

    @pytest.mark.parametrize('checks, success, score', [
        ([], None, None), ([OK], True, 1), ([BAD], False, 0), ([OK, BAD], False, .5), ([OK, dict(BAD, required=False)], True, .5),
        ([dict(OK, required=False)], None, 1), ([dict(OK, weight=3), BAD], False, .75), ([dict(OK, weight=0)], True, None),
        ([OK, dict(BAD, src='llm_judge')], True, 1), ([dict(OK, kind='gap')], None, None)])
    def test_success_and_score(self, checks, success, score):
        _t = trial(*checks)
        assert _t.success is success and _t.score == score and (score is None) is (_t.score is None)

    def test_a_trial_that_never_got_to_an_answer(self):
        assert trial(OK, status='infra').success is None is trial(OK, status='infra').score
        assert trial(OK, status='no_verdict').success is None and trial(OK, status='no_verdict').score == 1
        assert trial(OK, category='grader').score is None and trial(OK, category='grader').success is True

    def test_attempts(self):
        assert (trial().attempts, trial().infra_attempts) == (1, 0)
        _t = trial(infra_errors=['a', 'b'], status='infra')
        assert (_t.attempts, _t.infra_attempts) == (3, 3) and trial(infra_errors=['a']).infra_attempts == 1

    def test_the_judges(self):
        assert trial(OK, dict(BAD, src='llm_judge')).judge_checks == [dict(BAD, src='llm_judge')]


class TestWhatAGraderReturns:

    def test_a_check_or_a_graded_one(self):
        _g = Graded(Check('n', True), weight=2)
        assert tr._graded(_g) is _g and tr._graded(_g.check) == Graded(_g.check) == Graded(_g.check, 1.0, True, False, '', '')
        with pytest.raises(TypeError, match="^a grader returns Check or Graded objects, got 'bool'$"):
            tr._graded(True)
        for _a in ('', 'answer', 'process', 'artifact'):
            assert Graded(_g.check, aspect=_a).aspect == _a
        with pytest.raises(ValueError) as _e:
            Graded(_g.check, aspect='x')
        assert str(_e.value) == "Graded.aspect is one of answer, process, artifact or empty, not 'x'"

    def test_its_record(self):
        _c = Check(name='n', ok=False, expr='e', src='s', kind=Kind.GAP, claim='c')
        _d = {'name': 'n', 'ok': False, 'expr': 'e', 'src': 's', 'kind': 'gap', 'claim': 'c', 'weight': 2, 'required': False, 'uncertain': True}
        assert Trial.check_dict(Graded(_c, 2, False, True)) == _d
        assert Trial.check_dict(Graded(_c, 2, False, True, '是', 'answer')) == dict(_d, label='是', aspect='answer')


class TestTheRecord:

    def test_whatever_the_agent_returned(self):
        class Bad:
            def __repr__(self):
                raise RuntimeError
        _p = tr._plain
        assert _p({1: (1, 'a', None, True, 1.5), 'x': [{2}]}) == {'1': [1, 'a', None, True, 1.5], 'x': ['{2}']}
        assert _p(Bad()) == '<Bad object>'
        _deep = _v = []
        for _ in range(60):
            _v.append([])
            _v = _v[0]
        _got, _n = _p(_deep), 0
        while isinstance(_got, list):
            _got, _n = _got[0], _n + 1
        assert _n == 51 and _got == "[" * 10 + "]" * 10

    def test_written_and_read_back(self):
        _t = Trial('t', 1, checks=[OK], output={1}, trajectory=[{'a': {2}}], cost={'usd': 1}, seconds=2.5, error='e', category='agent',
                   ended='completed', infra_errors=['i'], process={'calls': 1})
        _d = {'task_id': 't', 'index': 1, 'status': 'graded', 'checks': [OK], 'output': '{1}', 'trajectory': [{'a': '{2}'}],
              'cost': {'usd': 1}, 'seconds': 2.5, 'error': 'e', 'category': 'agent', 'ended': 'completed', 'infra_errors': ['i'],
              'process': {'calls': 1}, 'success': True, 'score': 1.0}
        assert _t.to_dict() == _d and _t.to_dict()['checks'][0] is not _t.checks[0]
        assert Trial.from_dict(dict(_d, later='x')).to_dict() == _d

    @pytest.mark.parametrize('name, empty', [('infra_errors', []), ('process', {}), ('checks', [])])
    def test_a_null_in_a_run_written_elsewhere(self, name, empty):
        _t = Trial.from_dict({'task_id': 't', 'index': 0, name: None})
        assert getattr(_t, name) == empty and (_t.attempts, _t.success, _t.score) == (1, None, None) and _t.to_dict()[name] == empty

    def test_defaults(self):
        _t, _r = Trial('t', 0), AgentResult()
        assert _t.to_dict() == {'task_id': 't', 'index': 0, 'status': 'graded', 'checks': [], 'output': None, 'trajectory': [], 'cost': {},
                                'seconds': 0.0, 'error': '', 'category': '', 'ended': '', 'infra_errors': [], 'process': {},
                                'success': None, 'score': None}
        assert (_r.output, _r.trajectory, _r.cost, _r.is_reference, _r.setup, _r.tools, _r.faults) == (None, [], {}, False, None, None, None)


class TestTheManifest:

    def test_defaults(self):
        _m = Manifest()
        _d = _m.to_dict()
        assert abs((datetime.now() - datetime.strptime(_d.pop('started'), '%Y-%m-%d %H:%M:%S')).total_seconds()) < 60
        assert _d == {'dataset': '', 'dataset_version': '', 'dataset_hash': '', 'dataset_description': '', 'dataset_meta': {}, 'split': '',
                      'harness': '', 'model': '', 'config': {}, 'resources': {}, 'user_simulator': '', 'seed': None, 'trials': 1,
                      'infra_retries': 0, 'framework': '', 'python': platform.python_version(), 'judges_counted': [], 'calibration': ''}
        assert Manifest.from_dict(dict(_m.to_dict(), later=1)) == _m and Manifest.from_dict(None).trials == 1

    @pytest.mark.parametrize('one, two, said', [
        ({}, {}, []), ({'dataset_hash': 'a' * 20}, {}, []), ({}, {'dataset_hash': 'a'}, []), ({'dataset_hash': 'a'}, {'dataset_hash': 'a'}, []),
        ({'dataset_hash': 'a' * 20}, {'dataset_hash': 'b' * 20}, ['数据集内容不同（哈希 {} ≠ {}）'.format('a' * 12, 'b' * 12)]),
        ({'split': 'dev'}, {}, ['数据集划分不同（dev ≠ 全部）']), ({}, {'split': 'test'}, ['数据集划分不同（全部 ≠ test）']),
        ({'resources': {'cpu': 1}}, {}, ['沙箱资源不同']),
        ({'user_simulator': 'a'}, {'user_simulator': 'b'}, ['模拟用户不同（a ≠ b）']), ({'user_simulator': 'a'}, {}, []),
        ({}, {'user_simulator': 'b'}, []), ({'user_simulator': 'a'}, {'user_simulator': 'a'}, []),
        ({'judges_counted': ['a', 'b']}, {'judges_counted': ['b', 'a']}, []), ({'judges_counted': None}, {}, []),
        ({'judges_counted': ['a', 'b']}, {}, ['计入成败的模型评委不同（a、b ≠ 无）']),
        ({}, {'judges_counted': ['a', 'b']}, ['计入成败的模型评委不同（无 ≠ a、b）']), ({'model': 'a'}, {'model': 'b'}, [])])
    def test_what_is_not_comparable(self, one, two, said):
        assert Manifest(**one).comparable_with(Manifest(**two)) == said

    def test_the_frameworks_version(self, monkeypatch):
        import ipandora.version as _v
        assert re.match(r'\d+\.\d+', tr.framework_version())
        monkeypatch.setattr(_v, 'get_latest_version', lambda path: 1 / 0)
        assert tr.framework_version() == ''
