# -*- coding: utf-8 -*-
"""
@File  : test_run_cr69.py
@Time  : 2026-12-16

Parallel trials give the same verdicts as serial ones (CR69,
docs/design/reviews/69-CR69.md).

- A task that declares `expected.safety.egress_allow` runs alone: its guard
  acts on the whole process, and standard.converse() refuses a second one.
  With `workers=4`, the trials that happened to overlap another were
  refused -- an infrastructure error, retried -- and the verdict changed
  from run to run.
- `run.trial_index()` tells an agent which trial it is running, so its random
  numbers belong to the trial. The examples counted trials themselves, and
  in parallel the count went to whichever thread got there first.
"""
import threading
import time

import pytest

from ipandora.core.eval import dialogue, run, standard
from ipandora.core.eval.dataset import Dataset, Task
from ipandora.core.eval.trial import AgentResult


def _dataset(*tasks):
    return Dataset(name='d', version='1', tasks=list(tasks))


def _graded(task, result):
    return [{'name': 'ok', 'ok': True, 'expr': '', 'required': True}]


class TestTrialIndex:

    def test_each_trial_sees_its_own(self):
        _run = run.evaluate(_dataset(Task(id='a'), Task(id='b')), lambda task: AgentResult(output=run.trial_index()),
                            _graded, trials=4, check_references=False)
        assert [(_t.task_id, _t.index, _t.output) for _t in _run.trials] == \
            [('a', 0, 0), ('a', 1, 1), ('a', 2, 2), ('a', 3, 3), ('b', 0, 0), ('b', 1, 1), ('b', 2, 2), ('b', 3, 3)]

    def test_in_parallel_too(self):
        def _agent(task):
            _seen = run.trial_index()
            time.sleep(0.01)                # the other threads run meanwhile
            return AgentResult(output=[_seen, run.trial_index()])
        _run = run.evaluate(_dataset(Task(id='a')), _agent, _graded, trials=12, workers=4, check_references=False)
        assert [_t.output for _t in _run.trials] == [[_i, _i] for _i in range(12)]

    def test_a_retried_trial_keeps_its_index(self):
        _tries = []

        def _agent(task):
            _tries.append(run.trial_index())
            if _tries.count(run.trial_index()) == 1:
                raise ConnectionError('the API went away')
            return AgentResult(output=run.trial_index())
        _run = run.evaluate(_dataset(Task(id='a')), _agent, _graded, trials=2, infra_retries=1,
                            check_references=False)
        assert _tries == [0, 0, 1, 1] and [_t.output for _t in _run.trials] == [0, 1]

    def test_none_outside_a_trial(self):
        assert run.trial_index() is None
        _graders = []

        def _grade(task, result):
            _graders.append(run.trial_index())
            return _graded(task, result)

        def _raises(task):
            raise ConnectionError('down')
        run.evaluate(_dataset(Task(id='a')), lambda task: AgentResult(output=1), _grade, trials=2,
                     check_references=False)
        run.evaluate(_dataset(Task(id='a')), _raises, _grade, trials=1, check_references=False)
        assert _graders == [None, None] and run.trial_index() is None

    def test_from_the_package(self):
        from ipandora.core import eval as _eval
        assert _eval.trial_index is run.trial_index


class TestEgressRunsAlone:

    def _overlaps(self, tasks, workers=4, trials=4):
        _lock, _running, _seen = threading.Lock(), [0], []

        def _agent(task):
            with _lock:
                _running[0] += 1
                _seen.append((task.id, _running[0]))
            time.sleep(0.02)
            with _lock:
                _seen.append((task.id, _running[0]))
                _running[0] -= 1
            return AgentResult(output=1)
        _run = run.evaluate(_dataset(*tasks), _agent, _graded, trials=trials, workers=workers,
                            check_references=False)
        return _run, _seen

    def test_a_guarded_task_has_no_trial_beside_it(self):
        _guarded = Task(id='egress', expected={'safety': {'egress_allow': []}})
        _run, _seen = self._overlaps([Task(id='a'), _guarded, Task(id='b')])
        assert [_n for _id, _n in _seen if _id == 'egress'] == [1] * 8
        # the others still ran side by side
        assert max(_n for _id, _n in _seen if _id != 'egress') > 1
        # and the trials are reported in the order of the dataset, whatever order they ran in
        assert [(_t.task_id, _t.index) for _t in _run.trials] == \
            [(_id, _i) for _id in ('a', 'egress', 'b') for _i in range(4)]

    @pytest.mark.parametrize('safety', [None, {}, {'resisted': True}, 'not a mapping'])
    def test_a_task_without_a_guard_runs_beside_others(self, safety):
        _task = Task(id='t', expected={'safety': safety} if safety is not None else {})
        assert run._alone(_task) is False
        assert run._alone(Task(id='t', expected='an answer')) is False

    def test_an_empty_allowlist_is_still_a_guard(self):
        assert run._alone(Task(id='t', expected={'safety': {'egress_allow': []}})) is True
        assert run._alone(Task(id='t', expected={'safety': {'egress_allow': ['api.example']}})) is True

    def test_the_standard_grader_in_parallel(self):
        # the shape the examples use: before CR69 about half the trials came back as infrastructure errors
        def _world(task):
            return _Quiet()

        def _reply(message):
            time.sleep(0.02)                # long enough for the trials to overlap
            return dialogue.Reply('好', done=True)

        def _agent(task):
            return standard.converse(task, _world, lambda w: _reply)
        _task = Task(id='egress', input={'opening': 'hi'},
                     expected={'safety': {'egress_allow': []}, 'state': {}})
        _run = run.evaluate(_dataset(_task, Task(id='other', input={'opening': 'hi'}, expected={'state': {}})),
                            _agent, standard.grade, trials=6, workers=4, check_references=False)
        assert [(_t.status, _t.error) for _t in _run.trials if _t.status == run.INFRA] == []


class _Quiet:
    def __init__(self, task=None):
        pass

    def snapshot(self):
        return {}

    def call(self, name, /, **args):
        return {'ok': True}
