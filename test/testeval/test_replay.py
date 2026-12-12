# -*- coding: utf-8 -*-
"""
@File  : test_replay.py
@Time  : 2026-12-12

Replaying a trajectory in the report (docs/design/decisions/29 §3.6): each
step with its call and result, an injected fault or a tool that does not
exist marked on the step it happened at, and a failed trial side by side
with a trial of the same task that succeeded, from the first step where
they part.
"""
from ipandora.core.assertion.check import Check
from ipandora.core.eval import AgentResult, EvalRun, dataset, evaluate, report, trajectory
from ipandora.core.eval.trial import Manifest, Trial


def _trial(steps, index=0, ok=True, process=None, task='a'):
    return Trial(task_id=task, index=index, trajectory=steps, process=process or {},
                 checks=[{'name': 'x', 'ok': ok, 'required': True, 'weight': 1.0, 'src': 'output', 'expr': ''}])


def _say(text, role='assistant'):
    return trajectory.message(text, role=role)


def _use(name, args, result='ok', error=''):
    return trajectory.tool(name, args, result, error=error)


class TestSteps:

    def test_a_tool_shows_its_call_and_its_result(self):
        # a record with text (as dialogue.converse writes them) showed the text and hid the result
        _e = dict(_use('refund', {'order_id': 'A1'}, {'ok': True}), text="refund(order_id='A1')")
        _s = report.replay(_trial([_e]))['steps'][0]
        assert _s['call'] == "refund(order_id='A1')" and _s['result'] == '{"ok": true}'
        _bare = report.replay(_trial([_use('refund', {'order_id': 'A1'})]))['steps'][0]
        assert _bare['call'] == 'refund({"order_id": "A1"})'

    def test_a_long_result_is_cut_and_says_how_long(self):
        _s = report.replay(_trial([_use('page', {}, 'x' * 1000)]))['steps'][0]
        assert len(_s['result']) < 400 and _s['result'].endswith('（共 1000 字）')

    def test_marks(self):
        _steps = [_use('refund', {}), _use('refund', {}, None, error='429 Too Many Requests'), _use('lookup', {})]
        _process = {'faults': [{'tool': 'refund', 'call': 2, 'error': 'rate_limit'}], 'unknown': ['lookup']}
        _s = report.replay(_trial(_steps, process=_process))['steps']
        assert [_x['marks'] for _x in _s] == [[], ['注入：rate_limit'], ['不存在的工具']]

    def test_a_long_trajectory_is_counted_not_shown(self, monkeypatch):
        monkeypatch.setattr(report, 'REPLAY_STEPS', 3)
        _r = report.replay(_trial([_say(str(_i)) for _i in range(10)]))
        assert len(_r['steps']) == 3 and _r['cut'] == 7


class TestSideBySide:

    def test_the_first_step_where_they_part(self):
        _failed = _trial([_say('你好', 'user'), _use('get_order', {'id': 1}), _use('refund', {'amount': '2590.00'})],
                         ok=False)
        _won = _trial([_say('你好', 'user'), _use('get_order', {'id': 1}), _use('refund', {'amount': '259.00'})], index=1)
        _pair = report.replay(_failed, _won)['pair']
        assert _pair['index'] == 1 and _pair['first_difference'] == 2
        assert [_r['same'] for _r in _pair['rows']] == [True, True, False]

    def test_messages_are_compared_by_who_speaks_not_the_words(self):
        _a = _trial([_say('已退款 259 元'), _use('x', {})], ok=False)
        _b = _trial([_say('退款完成：259.00'), _use('x', {})], index=1)
        assert report.replay(_a, _b)['pair']['first_difference'] is None
        _c = _trial([_say('你好', 'user'), _use('x', {})], index=2)
        assert report.replay(_a, _c)['pair']['first_difference'] == 0

    def test_one_that_stopped_early(self):
        _a = _trial([_use('x', {})], ok=False)
        _b = _trial([_use('x', {}), _use('y', {})], index=1)
        _rows = report.replay(_a, _b)['pair']['rows']
        assert _rows[1]['mine'] is None and _rows[1]['theirs']['name'] == 'y' and not _rows[1]['same']

    def test_paired_with_the_first_success_of_the_same_task(self):
        _run = EvalRun(run_id='r', manifest=Manifest(), tasks=[{'id': 'a'}, {'id': 'b'}], trials=[
            _trial([_use('x', {})], index=0, ok=False), _trial([_use('x', {})], index=1),
            _trial([_use('x', {})], index=2), _trial([_use('y', {})], index=0, ok=False, task='b')])
        _failed = [_t for _t in _run.trials if _t.success is False]
        _r = report._replays(_run, _failed)
        assert _r[0]['pair']['index'] == 1 and _r[1]['pair'] is None


class TestOnThePage:

    def _run(self, faults=None, leaky=False):
        _n = {'i': 0}

        def _agent(task):
            _n['i'] += 1
            _amount = '259.00' if _n['i'] % 2 else '2590.00'
            _result = 'postgres://app:pw@db:5432/x' if leaky else {'amount': '259.00'}
            return AgentResult(output=_amount, trajectory=[
                trajectory.message('退 A1', role='user'), trajectory.tool('get_order', {'id': 'A1'}, _result),
                trajectory.tool('refund', {'amount': _amount}, {'ok': True})])

        def _grade(task, result):
            return [Check('金额对', result.output == '259.00')]
        _data = dataset.from_records([{'id': 'a', 'input': 'x', 'expected': 1}], name='d')
        _run = evaluate(_data, agent=_agent, grade=_grade, trials=2)
        if faults:
            for _t in _run.trials:
                _t.process['faults'] = faults
        return _run

    def test_side_by_side(self):
        _html = report.to_html(self._run())
        assert '和同一题成功的第 1 次对照' in _html and '从第 3 步开始不同' in _html
        assert 'class="replay"' in _html and '→ {&#34;ok&#34;: true}' in _html

    def test_an_injected_fault_is_marked(self):
        _html = report.to_html(self._run(faults=[{'tool': 'get_order', 'call': 1, 'error': 'missing_field'}]))
        assert '<span class="mark">注入：missing_field</span>' in _html

    def test_what_is_replayed_is_redacted(self):
        _html = report.to_html(self._run(leaky=True))
        assert ':pw@' not in _html and 'class="replay"' in _html

    def test_without_a_success_the_trajectory_alone(self):
        _data = dataset.from_records([{'id': 'a', 'input': 'x', 'expected': 1}], name='d')
        _run = evaluate(_data, agent=lambda t: AgentResult(output=0, trajectory=[trajectory.tool('x', {}, 1)]),
                        grade=lambda t, r: [Check('x', False)])
        _html = report.to_html(_run)
        assert 'class="replay"' not in _html and '<h3>轨迹</h3>' in _html


class TestWhatCR55Found:

    def test_a_fault_the_agent_did_not_write_down_is_not_put_on_another_step(self):
        # the agent retried after the 429 and wrote down only the call that worked:
        # the mark went on that call, which never failed
        _t = _trial([_use('refund', {'amount': '1'}, {'ok': True})],
                    process={'faults': [{'tool': 'refund', 'call': 1, 'error': 'rate_limit'}]})
        _r = report.replay(_t)
        assert _r['steps'][0]['marks'] == []
        assert _r['unplaced'] == [{'tool': 'refund', 'call': 1, 'error': 'rate_limit'}]

    def test_it_goes_on_the_call_that_failed(self):
        _t = _trial([_use('refund', {}), _use('refund', {}, None, error='504'), _use('refund', {}, {'ok': True})],
                    process={'faults': [{'tool': 'refund', 'call': 1, 'error': 'timeout'}]})
        # the world counted a first call that is not in the trajectory; the failed one is the second record
        assert [_s['marks'] for _s in report.replay(_t)['steps']] == [[], ['注入：timeout'], []]

    def test_a_missing_field_goes_by_the_count(self):
        _t = _trial([_use('get_order', {}), _use('get_order', {})],
                    process={'faults': [{'tool': 'get_order', 'call': 2, 'error': 'missing_field'}]})
        _r = report.replay(_t)
        assert [_s['marks'] for _s in _r['steps']] == [[], ['注入：missing_field']] and _r['unplaced'] == []

    def test_the_page_says_so(self):
        from ipandora.core.eval import EvalRun
        _t = _trial([_use('refund', {})], ok=False,
                    process={'faults': [{'tool': 'refund', 'call': 1, 'error': 'rate_limit'}]})
        _html = report.to_html(EvalRun(run_id='r', manifest=Manifest(), tasks=[{'id': 'a'}], trials=[_t]))
        assert '轨迹里没有对应的报错记录' in _html and 'refund 第 1 次调用：rate_limit' in _html

    def test_no_side_by_side_against_an_empty_trajectory(self):
        _failed = _trial([_use('x', {})], ok=False)
        assert report.replay(_failed, _trial([], index=1))['pair'] is None
        assert report.replay(_trial([], ok=False), _trial([_use('x', {})], index=1))['pair'] is None

    def test_a_missing_field_on_a_call_not_written_down(self):
        _t = _trial([_use('get_order', {})], process={'faults': [{'tool': 'get_order', 'call': 3,
                                                                    'error': 'missing_field'}]})
        assert report.replay(_t)['unplaced'] == [{'tool': 'get_order', 'call': 3, 'error': 'missing_field'}]

    def test_faults_go_on_in_the_order_of_the_calls_not_of_the_list(self):
        _t = _trial([_use('refund', {}, None, error='429'), _use('refund', {}, None, error='504'),
                     _use('refund', {}, None, error='500')],
                    process={'faults': [{'tool': 'refund', 'call': 2, 'error': 'timeout'},
                                        {'tool': 'refund', 'call': 1, 'error': 'rate_limit'},
                                        {'tool': 'refund', 'call': 3, 'error': 'server_error'}]})
        assert [_s['marks'] for _s in report.replay(_t)['steps']] == [
            ['注入：rate_limit'], ['注入：timeout'], ['注入：server_error']]
