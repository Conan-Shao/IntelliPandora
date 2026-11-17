# -*- coding: utf-8 -*-
"""
@File  : test_tool_errors.py
@Time  : 2026-11-17

How many of the agent's tool calls failed: per run in the records, per
configuration in the eval table, over the run in the report. A process
signal, never a judgement; unknown -- not zero -- when the harness only
counted the calls.
"""
import json

from ipandora.core.assertion import Check
from ipandora.core.eval import AgentResult, Dataset, evaluate, records, report, tables, trajectory
from ipandora.core.eval.dataset import Task


def _calls(*errors):
    return [trajectory.tool('bash', {'cmd': 'x'}, 'ok' if not _e else '', error=_e) for _e in errors]


class TestCounting:

    def test_calls_and_the_ones_that_failed(self):
        _r = AgentResult(trajectory=_calls('', 'exit 1', '', 'not found') + [trajectory.message('done'),
                                                                           trajectory.sandbox('pytest')])
        assert trajectory.tool_errors(_r) == {'calls': 4, 'errored': 2, 'rate': 0.5}

    def test_none_written_is_not_known(self):
        assert trajectory.tool_errors(AgentResult(trajectory=[trajectory.message('done')])) == {
            'calls': 0, 'errored': 0, 'rate': None}
        assert trajectory.tool_errors([]) == {'calls': 0, 'errored': 0, 'rate': None}
        assert trajectory.tool_errors(None) == {'calls': 0, 'errored': 0, 'rate': None}

    def test_not_a_judgement(self):
        _data = Dataset('d', tasks=[Task(id='t', input='q')])
        _run = evaluate(_data, lambda t: AgentResult(output='right', trajectory=_calls('boom', 'boom')),
                        lambda t, r: [Check(name='答对', ok=r.output == 'right', src='output')],
                        check_references=False)
        assert _run.trials[0].success is True


def _run(agent, name='cfg', tasks=2):
    _data = Dataset('d', tasks=[Task(id='t{}'.format(_i), input='q') for _i in range(tasks)])
    return evaluate(_data, agent, lambda t, r: [Check(name='答对', ok=True, src='output')], check_references=False,
                    manifest={'harness': name})


class TestRecordsAndTable:

    def test_a_record_per_run(self):
        _rows = records.records(_run(lambda t: AgentResult(output='x', trajectory=_calls('', 'exit 1', ''))))
        assert [(_r['tool_records'], _r['tool_errors']) for _r in _rows] == [(3, 1), (3, 1)]
        _counted = records.records(_run(lambda t: AgentResult(output='x', cost={'tool_calls': 9})))
        assert [(_r['tool_calls'], _r['tool_records'], _r['tool_errors']) for _r in _counted] == [(9, 0, None)] * 2

    def test_pooled_over_the_runs_that_wrote_calls(self):
        _good = records.records(_run(lambda t: AgentResult(output='x', trajectory=_calls('', '', '', 'e')), 'good'))
        # a configuration whose second run wrote no calls: not in the denominator
        _bad = records.records(_run(lambda t: AgentResult(output='x', trajectory=_calls('e') if t.id == 't0' else []),
                                    'bad'))
        _blind = records.records(_run(lambda t: AgentResult(output='x', cost={'tool_calls': 5}), 'blind'))
        _cost = {_r['config']: _r for _r in tables.cost(_good + _bad + _blind)}
        assert (_cost['good']['tool_error_rate'], _cost['bad']['tool_error_rate'],
                _cost['blind']['tool_error_rate']) == (0.25, 1.0, None)
        _md = tables.markdown(tables.tables(_good + _bad + _blind))
        assert '| 工具调用 | 报错调用 |' in _md and '25.0%' in _md and '100.0%' in _md
        assert '只数了次数、没写记录的运行不在分母里' in _md

    def test_no_note_when_nothing_was_written(self):
        _md = tables.markdown(tables.tables(records.records(_run(lambda t: AgentResult(output='x')))))
        assert '报错调用：' not in _md


class TestReport:

    def test_html_and_json(self):
        _r = _run(lambda t: AgentResult(output='x', trajectory=_calls('', 'exit 1', '', '')))
        assert report.tool_errors(_r) == {'calls': 8, 'errored': 2, 'rate': 0.25}
        assert 'agent 的工具调用 8 次里 2 次报错（25.0%）' in report.to_html(_r)
        assert json.loads(json.dumps(report.to_dict(_r), default=str))['tool_errors']['errored'] == 2

    def test_nothing_said_when_no_call_was_written(self):
        _r = _run(lambda t: AgentResult(output='x', cost={'tool_calls': 3}))
        assert report.tool_errors(_r)['rate'] is None and '次报错' not in report.to_html(_r)
