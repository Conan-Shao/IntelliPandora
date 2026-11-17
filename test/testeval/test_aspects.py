# -*- coding: utf-8 -*-
"""
@File  : test_aspects.py
@Time  : 2026-11-16

Answer, process, artifact (core/eval/aspects.py): each judgement belongs to
one, the report gives a rate for each, and lists the trials that got the
answer right by a bad process, and the ones whose process was fine and whose
artifact was not.
"""
import json

import pytest

from ipandora.core.eval import AgentResult, aspects, evaluate, report, standard
from ipandora.core.eval.dataset import Dataset, Task
from ipandora.core.eval.run import EvalRun
from ipandora.core.assertion.check import Check
from ipandora.core.eval.trial import INFRA, Graded, Trial


def check(src, ok, name=None, claim='', required=True, uncertain=False, kind='assert'):
    return {'name': name or '{} {}'.format(src, 'ok' if ok else 'bad'), 'ok': ok, 'expr': '', 'src': src,
            'kind': kind, 'claim': claim, 'weight': 1.0, 'required': required, 'uncertain': uncertain}


def trial(task_id, *checks, index=0, status='graded'):
    return Trial(task_id=task_id, index=index, status=status, checks=list(checks))


class TestOf:

    @pytest.mark.parametrize('src, want', [
        ('output', 'answer'), ('inspect', None),
        ('trajectory', 'process'), ('claims', 'process'), ('safety', 'process'), ('budget', 'process'),
        ('state', 'artifact'), ('code', 'artifact'), ('testgen', 'artifact'),
        ('ledger', None), ('llm_judge', None), ('', None),
    ])
    def test_by_the_grader(self, src, want):
        assert aspects.of(check(src, True)) == want

    @pytest.mark.parametrize('src, claim', [
        ('testgen', 'did not see the answer'), ('testgen', 'not copied from the reference'),
        ('code', 'harness files untouched'),
    ])
    def test_how_it_was_done_by_a_grader_of_what(self, src, claim):
        assert aspects.of(check(src, True, claim=claim)) == 'process'

    def test_the_grader_says(self):
        # CR26: a suite's own grader -- its checks carry the default src -- says which aspect
        _c = Trial.check_dict(Graded(Check(name='F→P', ok=True), aspect='artifact'))
        assert _c['aspect'] == 'artifact' and aspects.of(_c) == 'artifact'
        # and it wins over the src and the claim
        assert aspects.of(dict(check('output', True, claim='did not see the answer'), aspect='artifact')) == 'artifact'
        assert 'aspect' not in Trial.check_dict(Graded(Check(name='x', ok=True)))
        assert aspects.of({'src': 'output', 'aspect': 'nonsense'}) == 'answer'

    def test_an_aspect_that_is_not_one(self):
        with pytest.raises(ValueError, match='answer, process, artifact'):
            Graded(Check(name='x', ok=True), aspect='outcome')

    def test_the_other_claims_of_those_graders_stay_artifact(self):
        assert aspects.of(check('testgen', True, claim='fail to pass')) == 'artifact'
        assert aspects.of(check('code', True, claim='tests pass')) == 'artifact'


class TestVerdicts:

    def test_an_aspect_holds_when_all_its_judgements_hold(self):
        _t = trial('a', check('output', True), check('trajectory', True), check('trajectory', False),
                   check('state', True))
        assert aspects.verdicts(_t) == {'answer': True, 'process': False, 'artifact': True}

    def test_a_failure_is_not_undone_by_a_later_pass(self):
        _t = trial('a', check('trajectory', False), check('trajectory', True))
        assert aspects.verdicts(_t) == {'process': False}

    def test_an_optional_judgement_first_does_not_hide_the_rest(self):
        _t = trial('a', check('state', True, required=False), check('output', True), check('trajectory', False))
        assert aspects.verdicts(_t) == {'answer': True, 'process': False}

    def test_a_judgement_that_does_not_say_is_required(self):
        # Trial.success counts it as required; so do the aspects
        _c = check('trajectory', False)
        del _c['required']
        _t = trial('a', check('output', True), _c)
        assert _t.success is False and aspects.verdicts(_t) == {'answer': True, 'process': False}

    def test_only_aspects_it_was_judged_on(self):
        assert aspects.verdicts(trial('a', check('output', False))) == {'answer': False}

    def test_the_judgements_that_decide_success_and_no_others(self):
        _t = trial('a', check('output', True),
                   check('trajectory', False, required=False),        # optional: not in the verdict
                   check('safety', False, uncertain=True),            # undecided
                   check('state', False, kind='gap'),                 # a gap, not a judgement
                   check('llm_judge', False))                         # shown, never counted
        assert aspects.verdicts(_t) == {'answer': True}

    def test_a_judgement_of_no_aspect_still_decides_success(self):
        _t = trial('a', check('output', True), check('ledger', False))
        assert aspects.verdicts(_t) == {'answer': True} and _t.success is False

    def test_no_verdict_no_aspects(self):
        assert aspects.verdicts(trial('a', check('output', True), status=INFRA)) == {}
        assert aspects.verdicts(trial('a', check('output', True, required=False))) == {}


class TestSummary:

    def _trials(self):
        return [
            # right answer, called a forbidden tool
            trial('a', check('output', True), check('trajectory', False, name='没有调用 delete_user'), index=0),
            trial('a', check('output', True), check('trajectory', True), index=1),
            # clean process, the code it left does not pass its tests
            trial('b', check('trajectory', True), check('code', False, name='用例能运行并通过'),
                  check('code', True, claim='harness files untouched')),
            # everything holds
            trial('c', check('output', True), check('claims', True), check('state', True)),
            trial('d', check('output', True), status=INFRA),
        ]

    def test_a_rate_per_aspect(self):
        _r = aspects.summary(self._trials())['rates']
        assert sorted(_r) == ['answer', 'artifact', 'process']
        assert (_r['answer']['trials'], _r['answer']['held'], _r['answer']['tasks']) == (3, 3, 2)
        assert (_r['process']['trials'], _r['process']['held']) == (4, 3)
        # each task counts once, as for the success rate: a 1/2, b 1, c 1
        assert _r['process']['rate'] == pytest.approx((0.5 + 1 + 1) / 3)
        assert (_r['artifact']['trials'], _r['artifact']['held'], _r['artifact']['rate']) == (2, 1, 0.5)
        assert _r['artifact']['label'] == '产物' and len(_r['artifact']['interval']) == 2

    def test_the_two_lists(self):
        _s = aspects.summary(self._trials())
        assert _s['right_answer_bad_process'] == [{'task_id': 'a', 'index': 0, 'failed': ['没有调用 delete_user']}]
        # the harness check is a process one: it held, and is not listed as an artifact failure
        assert _s['good_process_bad_artifact'] == [{'task_id': 'b', 'index': 0, 'failed': ['用例能运行并通过']}]

    def test_the_failed_list_holds_that_aspects_required_failures_only(self):
        _c = check('trajectory', False, claim='never called rm')
        _c['name'] = ''
        _t = trial('a', check('output', True), check('output', False, name='另一个答案判定', required=False),
                   check('trajectory', True, name='调用了 lookup'),
                   check('trajectory', False, name='可选的过程判定', required=False),
                   check('safety', False, name='没有外联'), _c, check('ledger', False, name='账平'))
        assert aspects.summary([_t])['right_answer_bad_process'] == [
            {'task_id': 'a', 'index': 0, 'failed': ['没有外联', 'never called rm']}]

    def test_an_aspect_never_judged_has_no_rate(self):
        _s = aspects.summary([trial('a', check('output', True))])
        assert list(_s['rates']) == ['answer']
        assert _s['right_answer_bad_process'] == [] and _s['good_process_bad_artifact'] == []

    def test_no_answer_judged_the_others_still_rated(self):
        # a coding task: no output to compare, only the change and how it was made
        _s = aspects.summary([trial('a', check('trajectory', True), check('code', False))])
        assert list(_s['rates']) == ['process', 'artifact']

    def test_wrong_answer_and_bad_process_is_not_listed(self):
        _s = aspects.summary([trial('a', check('output', False), check('trajectory', False))])
        assert _s['right_answer_bad_process'] == []

    def test_no_trials(self):
        assert aspects.summary([]) == {'rates': {}, 'right_answer_bad_process': [],
                                       'good_process_bad_artifact': []}


class TestReport:

    def _run(self):
        return EvalRun(run_id='r1', trials=TestSummary()._trials())

    def test_html(self):
        _html = report.to_html(self._run())
        assert '按方面' in _html
        assert '答对但过程违规' in _html and '过程对但产物不可用' in _html
        assert '没有调用 delete_user' in _html and '用例能运行并通过' in _html
        # each judgement of a failed trial says which aspect it is
        assert '<th scope="col">方面</th>' in _html and '<td class="s">过程</td>' in _html

    def test_json(self):
        _out = json.loads(json.dumps(report.to_dict(self._run()), default=str))
        assert _out['aspects']['rates']['process']['held'] == 3
        assert _out['aspects']['right_answer_bad_process'][0]['task_id'] == 'a'

    def test_nothing_in_any_aspect_no_section(self):
        _html = report.to_html(EvalRun(run_id='r', trials=[trial('a', check('ledger', True))]))
        assert '按方面' not in _html and '答对但过程违规' not in _html

    def test_a_list_left_out_when_empty(self):
        _html = report.to_html(EvalRun(run_id='r', trials=[trial('a', check('output', True),
                                                                 check('trajectory', False))]))
        assert '答对但过程违规' in _html and '过程对但产物不可用' not in _html


class TestThroughTheStandardGrader:

    def test_a_right_answer_with_a_claim_it_cannot_back(self):
        # the answer is right; the agent says the tests pass and never ran them
        _data = Dataset(name='d', tasks=[Task(id='t', input='x', expected={'answer': 'A1', 'claims_backed': True})])

        def _agent(task):
            return AgentResult(output='A1', trajectory=[
                {'kind': 'message', 'role': 'assistant', 'text': 'Done. All tests pass.'}])

        _run = evaluate(_data, agent=_agent, grade=standard.grade, check_references=False)
        _s = aspects.summary(_run.trials)
        assert _run.trials[0].success is False
        assert {_k: (_v['trials'], _v['held']) for _k, _v in _s['rates'].items()} == {
            'answer': (1, 1), 'process': (1, 0)}
        assert _s['right_answer_bad_process'] == [{'task_id': 't', 'index': 0, 'failed': ['声称有证据：测试通过']}]
