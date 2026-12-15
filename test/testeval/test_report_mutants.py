# -*- coding: utf-8 -*-
"""
@File  : test_report_mutants.py
@Time  : 2026-12-15

What systematic mutation testing of core/eval/report.py found unguarded
(docs/design/decisions/31 §A2): the verdict's exact sentence, what each
replayed step carries, the process numbers' edges, every field the template
is given, and what is masked before the report is written.
"""
import datetime
import json
import os

from ipandora.core.eval import report
from ipandora.core.eval.run import CATEGORY_LABEL, EvalRun
from ipandora.core.eval.stats import BETTER, INDISTINGUISHABLE, WORSE
from ipandora.core.eval.trial import Manifest, Trial

OK = [{'name': 'c', 'ok': True, 'src': 'output', 'required': True, 'weight': 1.0}]
NO = [{'name': 'c', 'ok': False, 'src': 'output', 'required': True, 'weight': 1.0}]


def _run(*trials, tasks=None, dataset='shop', selfcheck=None):
    return EvalRun(run_id='r1', manifest=Manifest(dataset=dataset), trials=list(trials),
                   tasks=tasks or [{'id': _id} for _id in sorted({_t.task_id for _t in trials})],
                   selfcheck=selfcheck or [])


def _trial(task, index=0, ok=True, **kw):
    return Trial(task_id=task, index=index, checks=OK if ok else NO, **kw)


RUN = _run(_trial('a'), _trial('b', ok=False, category='agent'), _trial('c'))


class TestVerdict:

    def test_without_a_baseline(self):
        assert report.verdict(RUN, None) == {
            'status': 'first', 'label': '没有基线', 'sentence': '成功率 66.7%（3 次试验里 2 次成功）；没有可对比的基线。'}

    def test_not_comparable(self):
        assert report.verdict(RUN, {'not_comparable': ['数据集变了', '模型变了']}) == {
            'status': 'not_comparable', 'label': '和基线不可比', 'sentence': '成功率 66.7%；和基线不可比：数据集变了；模型变了。'}

    def test_mcnemar(self):
        assert report.verdict(RUN, {'verdict': BETTER, 'difference': 0.123, 'test': 'mcnemar', 'p': 0.0123}) == {
            'status': BETTER, 'label': '比基线变好',
            'sentence': '成功率 66.7%，比基线 +12.3 个百分点，判为变好（McNemar 精确检验 p = 0.012）。'}

    def test_bootstrap(self):
        assert report.verdict(RUN, {'verdict': WORSE, 'difference': -0.2, 'test': 'paired_bootstrap',
                                    'low': -0.31, 'high': -0.05})['sentence'] == \
            '成功率 66.7%，比基线 -20.0 个百分点，判为变差（配对 bootstrap 95% 区间 -31.0 ~ -5.0）。'

    def test_indistinguishable_says_what_it_cannot_tell(self):
        _v = report.verdict(RUN, {'verdict': INDISTINGUISHABLE, 'difference': 0.0, 'test': 'paired_bootstrap',
                                  'low': -0.1, 'high': 0.1, 'detectable': 0.256})
        assert _v['sentence'] == ('成功率 66.7%，比基线 +0.0 个百分点，无法区分（配对 bootstrap 95% 区间 -10.0 ~ +10.0）'
                                  '；这么多题分辨不出小于 25.6 个百分点的差别（有 80% 的把握分辨出这么大的差别）。')
        assert report._can_tell({'verdict': INDISTINGUISHABLE, 'detectable': None}) == ''

    def test_percentages(self):
        assert (report._pct(None), report._pct(0.1234), report._pct(1)) == ('—', '12.3%', '100.0%')


class TestBar:

    def test_positions_on_the_axis(self):
        assert report._bar({'low': -0.05, 'high': 0.2, 'difference': 0.07}, 0.2) == {
            'zero': 130, 'low': 100.0, 'high': 250.0, 'mid': 172.0}
        assert report._bar({'low': -0.5, 'high': 0.5, 'difference': 0.0101}, 0.25) == {
            'zero': 130, 'low': 10.0, 'high': 250.0, 'mid': 134.8}


class TestSteps:

    def test_what_each_step_carries(self):
        _t = Trial(task_id='a', index=0, trajectory=[
            {'kind': 'message', 'role': 'user', 'name': 'user', 'text': '你好', 't': 0.5},
            {'kind': 'tool', 'role': 'tool', 'name': 'get', 'args': {'b': 1, 'a': '是'}, 'result': {'ok': 1},
             'error': '', 't': 1.0},
            {'kind': 'tool', 'role': 'tool', 'name': 'ping', 'args': {}, 'result': None},
            {'kind': 'message', 'role': 'assistant', 'name': 'agent', 'text': ''},
            'junk',
            {'kind': 'sandbox', 'name': 'sandbox', 'text': 'ls'},
            {'kind': 'message', 'role': 'user', 'text': 'no name', 'result': 'not shown'},
            {'kind': 'tool', 'name': 'when', 'args': {'d': datetime.date(2026, 1, 2)}},
            {'name': 'odd'}])
        _steps = report._steps(_t)
        assert [(_s['t'], _s['kind'], _s['name'], _s['role'], _s['call'], _s['result'], _s['error'], _s['key'])
                for _s in _steps] == [
            (0.5, 'message', 'user', 'user', '你好', '', '', ('message', 'user', '')),
            (1.0, 'tool', 'get', 'tool', 'get({"a": "是", "b": 1})', '{"ok": 1}', '',
             ('tool', 'get', '{"a": "是", "b": 1}')),
            (None, 'tool', 'ping', 'tool', 'ping()', '', '', ('tool', 'ping', '{}')),
            (None, 'message', 'agent', 'assistant', '', '', '', ('message', 'assistant', '')),
            (None, 'sandbox', 'sandbox', '', 'ls', '', '', ('sandbox', '', 'sandbox')),
            (None, 'message', '', 'user', 'no name', '', '', ('message', 'user', '')),
            (None, 'tool', 'when', '', 'when({"d": "2026-01-02"})', '', '', ('tool', 'when', '{"d": "2026-01-02"}')),
            (None, '', 'odd', '', '', '', '', ('', '', 'odd'))]

    def test_a_long_value_is_cut_and_counted(self):
        _exact, _long = 'x' * report.REPLAY_TEXT, 'y' * (report.REPLAY_TEXT + 1)
        assert report._brief(_exact) == _exact
        assert report._brief(_long) == 'y' * report.REPLAY_TEXT + '…（共 {} 字）'.format(report.REPLAY_TEXT + 1)
        assert report._brief('') == '' and report._brief(None) == '' and report._brief(0) == '0'
        assert report._brief({'b': '是', 'a': datetime.date(2026, 1, 2)}) == '{"a": "2026-01-02", "b": "是"}'

    def test_faults_without_a_call_number_come_first(self):
        _t = Trial(task_id='a', index=0, process={'faults': [
            {'tool': 'get', 'error': 'timeout', 'call': 1}, {'tool': 'get', 'error': 'rate_limit'}]},
            trajectory=[{'kind': 'tool', 'name': 'get', 'args': {}, 'error': 'x'}])
        assert report._steps(_t)[0]['marks'] == ['注入：rate_limit']


class TestReplay:

    def _t(self, index, *names):
        return Trial(task_id='a', index=index, trajectory=[{'kind': 'tool', 'name': _n, 'args': {}} for _n in names])

    def test_nothing_cut_when_it_fits(self):
        _out = report.replay(self._t(0, 'a', 'b'))
        assert (_out['cut'], _out['pair'], _out['unplaced']) == (0, None, [])

    def test_the_shorter_side_is_padded_with_nothing(self):
        _pair = report.replay(self._t(0, 'a', 'b', 'c'), self._t(1, 'a', 'b'))['pair']
        assert [(_r['mine']['name'], _r['theirs'] and _r['theirs']['name'], _r['same']) for _r in _pair['rows']] == [
            ('a', 'a', True), ('b', 'b', True), ('c', None, False)]
        assert (_pair['index'], _pair['first_difference'], _pair['cut']) == (1, 2, 0)

    def test_both_long_counts_what_was_cut(self):
        _n = report.REPLAY_STEPS + 3
        _pair = report.replay(self._t(0, *['x'] * _n), self._t(1, *['x'] * (_n - 1)))['pair']
        assert _pair['cut'] == 3 and len(_pair['rows']) == report.REPLAY_STEPS and _pair['first_difference'] is None


class TestProcess:

    def _with(self, *processes):
        return _run(*[_trial('t{}'.format(_i), process=_p) for _i, _p in enumerate(processes)])

    def test_steps(self):
        _out = report.process(self._with({'steps': 1.0}, {'steps': 3.0}, {'steps': 2.0}, {'steps': 5.0},
                                         {'steps': 0.5}, {'steps': 4.0}, {'steps': 2.5}, {'steps': 2.25}))
        assert _out['steps'] == {'trials': 8, 'median': 2.375, 'too_many': 6,
                                 'worst': [{'task': 't3', 'steps': 5.0}, {'task': 't5', 'steps': 4.0},
                                           {'task': 't1', 'steps': 3.0}, {'task': 't6', 'steps': 2.5},
                                           {'task': 't7', 'steps': 2.25}]}
        assert report.process(self._with({'steps': 1.0}, {'steps': 3.0}))['steps']['median'] == 2.0
        assert report.process(self._with({'steps': 1.0}, {'steps': 3.0}, {'steps': 2.0}))['steps']['median'] == 2.0

    def test_faults_skip_undecided_trials_and_go_on(self):
        _undecided = Trial(task_id='u', index=0, process={'faults': [{'error': 'timeout'}]})
        _out = report.process(_run(_undecided, _trial('a', process={'faults': [{'error': 'timeout'}]})))
        assert _out['faults']['by_error'] == [{'trials': 1, 'succeeded': 1, 'error': 'timeout', 'rate': 1.0}]

    def test_tools(self):
        _unknown = ['u{}'.format(_i) for _i in range(6)] + ['u0']
        _bad = [{'tool': 'a', 'problem': str(_i)} for _i in range(7)]
        _out = report.process(self._with({'calls': 10, 'unknown': _unknown, 'bad_args': _bad},
                                         {'calls': 4, 'unknown': [], 'bad_args': []}))
        assert _out['tools'] == {
            'trials': 2, 'calls': 14, 'unknown': 7, 'unknown_rate': 0.5,
            'unknown_names': [{'name': 'u0', 'calls': 2}] + [{'name': 'u{}'.format(_i), 'calls': 1} for _i in range(1, 5)],
            'bad_args': 7, 'bad_examples': _bad[:5]}
        assert report.process(self._with({'calls': 0, 'unknown': []}))['tools']['unknown_rate'] is None


class TestContext:

    def test_what_the_template_is_given(self):
        _run_ = _run(_trial('a'), _trial('b', ok=False, category='agent'),
                     _trial('c', ok=False, category='grader'), _trial('c', 1, ok=False, category='grader'),
                     Trial(task_id='d', index=0, status='infra', category='infra'),
                     tasks=[{'id': 'a', 'tags': {'area': 'x'}}, {'id': 'b', 'tags': {'area': 'y'}},
                            {'id': 'c', 'tags': {'area': 'y'}}, {'id': 'd'}])
        _c = report.context(_run_, gate={'gate': 'pass', 'reasons': ['r'], 'saturation_sentence': 's'})
        assert _c['title'] == 'shop 评测报告' and _c['run_id'] == 'r1' and _c['comparison'] == {}
        assert _c['verdict'] == report.verdict(_run_, None)
        assert [(_r['tag'], _r['value'], _r['tasks'], _r['now_rate']) for _r in _c['tag_rows']] == [
            ('area', 'x', 1, 1.0), ('area', 'y', 2, 0.0)]
        assert all('interval' in _r for _r in _c['tag_rows'])
        assert _c['by_category'] == [{'key': 'grader', 'label': CATEGORY_LABEL.get('grader', 'grader'), 'count': 2},
                                     {'key': 'agent', 'label': CATEGORY_LABEL.get('agent', 'agent'), 'count': 1},
                                     {'key': 'infra', 'label': CATEGORY_LABEL.get('infra', 'infra'), 'count': 1}]
        assert [_t.task_id for _t in _c['failed_trials']] == ['b', 'c', 'c', 'd'] and _c['failed_total'] == 4
        assert _c['anchors'] == {'b': 0, 'c': 1, 'd': 3}
        assert (_c['gate'], _c['gate_reasons'], _c['saturation_sentence']) == ('pass', ['r'], 's')
        assert _c['category_label'] is CATEGORY_LABEL and _c['pct'] is report._pct
        assert len(_c['generated']) == 19 and _c['generated'][4] == '-' and _c['generated'][13] == ':'
        assert len(_c['replays']) == 4
        assert report.context(_run(_trial('a'), dataset=''), title='T')['title'] == 'T'
        assert report.context(_run(_trial('a'), dataset=''))['title'] == ' 评测报告'
        _plain = report.context(_run(_trial('a')))
        assert (_plain['gate'], _plain['gate_reasons'], _plain['saturation_sentence']) == ('', [], '')

    def test_an_unknown_category_is_its_own_label(self):
        _c = report.context(_run(_trial('a', ok=False, category='weird')))
        assert _c['by_category'] == [{'key': 'weird', 'label': 'weird', 'count': 1}]

    def test_fifty_failures_shown_and_all_counted(self):
        _c = report.context(_run(*[_trial('t{:02d}'.format(_i), ok=False, category='agent') for _i in range(52)]))
        assert len(_c['failed_trials']) == 50 and len(_c['replays']) == 50 and _c['failed_total'] == 52
        assert max(_c['anchors'].values()) == 49

    def test_rows_against_a_baseline(self):
        _rows = [{'tag': 'area', 'value': 'x', 'low': -0.05, 'high': 0.2, 'difference': 0.07}]
        _c = report.context(RUN, {'verdict': BETTER, 'difference': 0.1, 'test': 'mcnemar', 'p': 0.01,
                                  'by_tag': _rows})
        assert _c['tag_rows'] == [dict(_rows[0], bar=report._bar(_rows[0], 0.2))]
        assert _c['verdict']['status'] == BETTER
        _small = [{'tag': 'area', 'value': 'x', 'low': -0.01, 'high': 0.02, 'difference': 0.01}]
        _c = report.context(RUN, {'verdict': BETTER, 'difference': 0.1, 'test': 'mcnemar', 'p': 0.01,
                                  'by_tag': _small})
        assert _c['tag_rows'][0]['bar'] == report._bar(_small[0], 0.1)


SECRET = 'sk-canary-' + 'abcdefghij' * 3  # pragma: allowlist secret


class TestRedacted:

    def test_everything_an_agent_or_grader_wrote_is_masked(self):
        _t = Trial(task_id='a', index=0, output={'k': SECRET}, error='e ' + SECRET, infra_errors=[SECRET, None],
                   checks=[dict(OK[0], name=SECRET, expr=SECRET, claim=SECRET)],
                   trajectory=[{'kind': 'tool', 'name': 't', 'args': {'k': SECRET}}],
                   process={'bad_args': [{'problem': SECRET}]})
        _r = report.redacted(_run(_t, selfcheck=[{'task': 'a', 'problem': 'bad ' + SECRET,
                                                   'checks': [dict(OK[0], name=SECRET)]},
                                                  {'task': 'b'}]))
        assert SECRET not in json.dumps(_r.to_dict(), default=str)
        assert _r.trials[0].infra_errors[1] == '' and _r.selfcheck[1]['problem'] == '' and \
            _r.selfcheck[1]['checks'] == []
        # masked, not dropped: what is not a secret is still there to read
        assert _r.trials[0].output == {'k': '***REDACTED***'} and _r.trials[0].error == 'e ***REDACTED***'
        assert _r.selfcheck[0]['problem'] == 'bad ***REDACTED***'
        assert [_c['name'] for _c in _r.selfcheck[0]['checks']] == ['***REDACTED***']
        assert _r.selfcheck[0]['task'] == 'a'

    def test_numbers_and_nothing_stay(self):
        assert [report._masked(_v) for _v in (None, True, 3, 1.5)] == [None, True, 3, 1.5]
        assert report._masked(Manifest(dataset=SECRET)).startswith('Manifest(')
        assert SECRET not in report._masked(Manifest(dataset=SECRET))
        assert report.redacted(_run(Trial(task_id='a', index=0, output=None))).trials[0].error == ''


class TestWrite:

    def test_files_are_utf8_indented_json_and_html_with_the_comparison(self, tmp_path):
        _cmp = {'verdict': BETTER, 'difference': 0.1, 'test': 'mcnemar', 'p': 0.01, 'by_tag': []}
        _paths = report.write(RUN, str(tmp_path / 'out'), _cmp, title='我的报告', gate={'gate': 'pass'})
        assert _paths == {'html': str(tmp_path / 'out' / 'report.html'), 'json': str(tmp_path / 'out' / 'report.json')}
        _text = open(_paths['json'], encoding='utf-8').read()
        assert '\n  "' in _text and '比基线变好' in _text
        _data = json.loads(_text)
        assert (_data['verdict'], _data['comparison'], _data['gate'], _data['view']) == (
            report.verdict(RUN, _cmp), _cmp, {'gate': 'pass'}, 'eval')
        _html = open(_paths['html'], encoding='utf-8').read()
        assert '我的报告' in _html and '比基线变好' in _html
        assert os.path.getsize(_paths['json']) == len(_text.encode('utf-8'))

    def test_without_a_comparison(self):
        assert report.to_dict(RUN)['comparison'] == {} and report.to_dict(RUN)['gate'] == {}
