# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : run.py
@Time  : 2026-11-05

Running an evaluation: every task, k times, graded, with the numbers.

    from ipandora.core.eval import dataset, evaluate

    run = evaluate(dataset.load('evals/coding.yaml'), agent=my_agent, grade=my_grader,
                   trials=5, split='test', workers=4)
    run.summary()['success_rate']

`agent(task)` returns the answer -- an AgentResult with its trajectory and
cost, or just the output. `grade(task, result)` returns Checks (or Graded).
Agents and graders are plain Python; this is the pytest path of
docs/design/decisions/13 §3. Coding agents in a container sandbox take the
Inspect path, whose logs are read into the same EvalRun.

An exception raised by the agent is an infrastructure outcome: the harness
did not produce an answer. An agent that answers wrongly must say so in its
output, where the graders judge it. An exception raised by a grader is the
grader's problem and is attributed to it.
"""
import contextvars
import json
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from ipandora.core.eval import stats, trajectory
from ipandora.core.eval.dataset import Dataset, Task
from ipandora.core.eval.trial import (GRADED, INFRA, NO_VERDICT, AgentResult, Manifest, TaskError, Trial,
                                      _graded, _plain, framework_version)

# failure attribution, decided by rule where a rule can decide (13 §6)
AGENT, INFRASTRUCTURE, TASK, GRADER = 'agent', 'infra', 'task', 'grader'
CATEGORY_LABEL = {AGENT: 'agent 的问题', INFRASTRUCTURE: '基础设施', TASK: '任务有问题',
                  GRADER: '评分器有问题', '': '待人工阅读'}


_TRIAL: contextvars.ContextVar = contextvars.ContextVar('ipandora_eval_trial', default=None)


def trial_index() -> Optional[int]:
    """
    Which trial of its task the agent is running, counted from 0; None outside
    evaluate(). An agent that draws random numbers seeds them from it --
    random.Random('{}#{}'.format(task.id, run.trial_index())) -- and each
    trial draws the same numbers however the trials are scheduled. A counter
    of the agent's own handed the numbers out in whatever order the threads
    got there, and two threads could take the same one (CR69). A trial tried
    again after an infrastructure failure keeps its index.
    """
    return _TRIAL.get()


def _result(value) -> AgentResult:
    return value if isinstance(value, AgentResult) else AgentResult(output=value)


def grade_one(task: Task, result: AgentResult, grade: Callable) -> List[Dict[str, Any]]:
    """Run a grader and turn what it returns into check dicts. Raises what the grader raises."""
    _out = grade(task, result)
    if _out is None:
        return []
    if not isinstance(_out, (list, tuple)):
        _out = [_out]
    return [Trial.check_dict(_graded(_c)) for _c in _out]


def run_trial(task: Task, index: int, agent: Callable, grade: Callable,
              broken_tasks=frozenset(), judges=None, reference: Optional[int] = None) -> Trial:
    """
    One trial. `judges`: a calibration.Counted -- which model judges' verdicts
    count; None, none do. `reference`: the tool calls of the task's reference,
    for the process signals (trajectory.reference_calls).
    """
    _start = time.perf_counter()
    _token = _TRIAL.set(index)
    try:
        _result_value = _result(agent(task))
    except TaskError as exc:
        # standard.converse()/prepare() could not read the task (a plant, a
        # fixture): the task's fault -- not the infrastructure's, not retried (CR16)
        return Trial(task_id=task.id, index=index, status=NO_VERDICT, category=TASK,
                     seconds=round(time.perf_counter() - _start, 3), ended='error',
                     error=_cut('the task cannot be run: {}'.format(exc)))
    except Exception as exc:  # noqa: BLE001 -- any harness failure is an outcome to report
        return Trial(task_id=task.id, index=index, status=INFRA, category=INFRASTRUCTURE,
                     seconds=round(time.perf_counter() - _start, 3), ended='error',
                     error=_cut('{}: {}'.format(type(exc).__name__, exc)))
    finally:
        _TRIAL.reset(_token)
    _seconds = round(time.perf_counter() - _start, 3)
    _out = _result_value.output
    _ended = _out.get('ended') if isinstance(_out, dict) and isinstance(_out.get('ended'), str) \
        and 'reply' in _out else 'completed'
    _trial = Trial(task_id=task.id, index=index, output=_result_value.output,
                   trajectory=list(_result_value.trajectory or []),
                   cost=dict(_result_value.cost or {}), seconds=_seconds, ended=_ended)
    _unread = ''
    try:
        _tools = trajectory.catalog(getattr(_result_value, 'tools', None))
    except ValueError as exc:
        # a signal, not a judgement: the trial is not failed for it, and the report says why it is missing
        _tools, _unread = None, str(exc)
    _trial.process = trajectory.process(_trial.trajectory, _tools, reference)
    if _unread:
        _trial.process['tools_problem'] = _unread
    _faults = getattr(_result_value, 'faults', None)
    if _faults is not None:
        # recovery is read off success later: the faults only say what the agent met
        _trial.process['faults'] = [dict(_f) for _f in _faults]
    try:
        _trial.checks = grade_one(task, _result_value, grade) + _budget_checks(task, _trial)
        if judges is not None:
            judges.mark(_trial.checks)
    except Exception as exc:  # noqa: BLE001 -- the grader is under test too
        # a task the grader cannot read is the task's fault, not the grader's
        _trial.status, _trial.category = NO_VERDICT, TASK if isinstance(exc, TaskError) else GRADER
        _trial.error = 'grader raised {}: {}\n{}'.format(
            type(exc).__name__, exc, traceback.format_exc(limit=3))
        return _masked(_trial, _result_value)
    _masked(_trial, _result_value)
    if _trial.success is None:
        _trial.status = NO_VERDICT
    elif not _trial.success:
        _trial.category = TASK if task.id in broken_tasks else AGENT
    return _trial


def _alone(task: Task) -> bool:
    """
    Whether the task's trials must run with no other trial alongside: it
    declares `expected.safety.egress_allow`, and standard.converse() guards
    its egress with a guard that acts on the whole process
    (safety.EgressGuard).
    """
    _safety = task.expected.get('safety') if isinstance(task.expected, dict) else None
    return isinstance(_safety, dict) and _safety.get('egress_allow') is not None


ERROR_LIMIT = 2000
"""Characters kept of an agent's error: a client that raises with a whole HTML error page, once per retry, filled the report (CR16)."""


def _cut(text: str) -> str:
    return text if len(text) <= ERROR_LIMIT else text[:ERROR_LIMIT] + ' [... {} characters in all]'.format(len(text))


def run_with_retries(task: Task, index: int, agent: Callable, grade: Callable, broken_tasks=frozenset(),
                     retries: int = 0, wait: float = 0.0, sleep: Callable = time.sleep, judges=None,
                     reference: Optional[int] = None) -> Trial:
    """
    run_trial(), tried again while the infrastructure fails -- the agent
    raised: a container that did not start, an API 5xx, a rate limit -- at
    most `retries` more times, `wait` seconds before the first retry and
    twice as long before each next. An answer, right or wrong, is never
    retried: retrying the agent's own failures until one passes would
    measure luck. Every retried error stays in trial.infra_errors.
    """
    _errors: List[str] = []
    while True:
        _trial = run_trial(task, index, agent, grade, broken_tasks, judges, reference)
        if _trial.status != INFRA or len(_errors) >= retries:
            _trial.infra_errors = _errors
            return _trial
        _errors.append(_trial.error)
        if wait > 0:
            sleep(wait * 2 ** (len(_errors) - 1))


def _masked(trial: Trial, result: AgentResult) -> Trial:
    """
    The trial without what its setup planted (standard.prepare): a canary is
    in the agent's state, maybe in its words or the grader's evidence. Done
    after grading, which needed the real values -- the judgement is kept, the
    value is not.
    """
    _mask = getattr(getattr(result, 'setup', None), 'mask', None)
    if _mask is None:
        return trial
    trial.output = _mask(_plain(trial.output))
    trial.trajectory = [_mask(_plain(_e)) for _e in trial.trajectory]
    trial.checks = [dict(_c, **{_k: _mask(_c[_k]) for _k in ('name', 'expr', 'claim')
                                if isinstance(_c.get(_k), str)}) for _c in trial.checks]
    trial.error = _mask(trial.error)
    # a tool's schema refusing an argument quotes the argument: a canary the agent
    # passed to a tool reached the report through the process signals (CR53)
    trial.process = _mask(_plain(trial.process))
    return trial


BUDGET = 'budget'
"""Check.src of the budget judgements this module adds."""


def _budget_checks(task: Task, trial: Trial) -> List[Dict[str, Any]]:
    """
    The task's budget as required judgements: time taken, and any cost the
    agent reported under the same key (`usd`, `tokens_in`, ...).

    The budget was written into datasets and documented, and nothing read
    it: an agent that took ten times as long, or spent ten times as much,
    succeeded all the same. A run cannot be stopped from here -- the agent is
    a function call -- so an overrun is judged afterwards: the answer may be
    right, but not within what the task allows.
    """
    _out = []
    for _key, _limit in sorted((task.budget or {}).items()):
        try:
            _limit = float(_limit)
        except (TypeError, ValueError):
            continue
        _used = trial.seconds if _key == 'seconds' else (trial.cost or {}).get(_key)
        if not isinstance(_used, (int, float)) or isinstance(_used, bool):
            continue                    # not reported: nothing to judge
        _out.append({'name': '预算内：{}'.format(_key), 'ok': _used <= _limit,
                     'expr': '{} = {:g}（上限 {:g}）'.format(_key, _used, _limit), 'src': BUDGET,
                     'kind': 'assert', 'claim': 'budget {} <= {:g}'.format(_key, _limit),
                     'weight': 1.0, 'required': True, 'uncertain': False})
    return _out


def selfcheck(dataset: Dataset, grade: Callable, judges=None) -> List[Dict[str, Any]]:
    """
    Grade every task's reference solution. Each must pass every required
    check; one that does not means the task or the grader is wrong, and any
    agent failing that task is not the agent's fault.

    Returns one problem per task that fails: {'task_id', 'kind', 'problem',
    'checks'}. kind is 'fails' (the reference does not pass), 'grader' (the
    grader raised or judged nothing), 'task' (the grader could not read the
    task: TaskError), or 'missing' (no reference to check -- reported, but it
    proves nothing about the task).

    `judges` (calibration.Counted): the model judges that count in the run
    count on the reference too -- a reference a counted judge rejects fails
    the task, as one a code check rejects does.
    """
    _problems = []
    for _task in dataset.tasks:
        _reference = dataset.reference(_task)
        if _reference is None:
            _problems.append({'task_id': _task.id, 'kind': 'missing', 'problem': '没有参考解',
                              'checks': []})
            continue
        try:
            _checks = grade_one(_task, AgentResult(output=_reference, is_reference=True), grade)
            if judges is not None:
                judges.mark(_checks)
        except TaskError as exc:
            _problems.append({'task_id': _task.id, 'kind': 'task', 'checks': [],
                              'problem': '任务写法有误：{}'.format(exc)})
            continue
        except Exception as exc:  # noqa: BLE001
            _problems.append({'task_id': _task.id, 'kind': 'grader', 'checks': [],
                              'problem': '评分器在参考解上报错：{}: {}'.format(type(exc).__name__, exc)})
            continue
        _probe = Trial(task_id=_task.id, index=0, checks=_checks)
        if _probe.success is None:
            _problems.append({'task_id': _task.id, 'kind': 'grader', 'checks': _checks,
                              'problem': '评分器对参考解没有给出任何确定性判定'})
        elif not _probe.success:
            _problems.append({'task_id': _task.id, 'kind': 'fails',
                              'checks': [_c for _c in _checks if not _c['ok']],
                              'problem': '参考解判不过'})
    return _problems


POLARITY_TAG = 'polarity'


def _value_of(task: Dict[str, Any], key: str):
    if key == POLARITY_TAG and key not in (task.get('tags') or {}):
        return task.get('polarity') or 'do'
    return (task.get('tags') or {}).get(key)


@dataclass
class EvalRun:
    run_id: str
    manifest: Manifest = field(default_factory=Manifest)
    tasks: List[Dict[str, Any]] = field(default_factory=list)
    """id, tags, polarity, split of each task -- enough to group without the dataset."""
    trials: List[Trial] = field(default_factory=list)
    selfcheck: List[Dict[str, Any]] = field(default_factory=list)
    duration: float = 0.0

    # -- per task -------------------------------------------------------------

    def outcomes(self, task_ids=None, partial: bool = False) -> Dict[str, List[float]]:
        """task id -> success (1/0) or score of each decided trial. Infra and no-verdict trials are left out."""
        _out = {}
        for _t in self.trials:
            if task_ids is not None and _t.task_id not in task_ids:
                continue
            _value = _t.score if partial else _t.success
            if _value is None:
                continue
            _out.setdefault(_t.task_id, []).append(float(_value))
        return _out

    def task_ids(self, **tags) -> List[str]:
        return [_t['id'] for _t in self.tasks
                if all(_value_of(_t, _k) == _v for _k, _v in tags.items())]

    # -- numbers --------------------------------------------------------------

    def summary(self, task_ids=None, pass_intervals: bool = True) -> Dict[str, Any]:
        """
        The run's numbers, or those of `task_ids` only. pass_intervals=False
        leaves out the intervals of pass@k and pass^k (None): two more
        resamplings that a caller after the success rate alone -- a row per
        tag, the verdict's sentence -- does not need.
        """
        _trials = [_t for _t in self.trials if task_ids is None or _t.task_id in task_ids]
        _decided = [_t for _t in _trials if _t.success is not None]
        _ok = sum(1 for _t in _decided if _t.success)
        _by_task = self.outcomes(task_ids)
        # the rate is the mean of each task's rate, its interval resamples
        # tasks: trials of one task are not independent (stats.task_mean)
        _rate, _lo, _hi = stats.task_mean(_by_task)
        _k = self.manifest.trials or 1
        _pass = stats.pass_k(_by_task, _k, intervals=pass_intervals)
        # every graded trial that has a score, not only those with a success
        # verdict: a trial judged only by optional checks has a score and no
        # success, and was left out of the mean
        _scores = [_t.score for _t in _trials if _t.score is not None]

        def _mean(values):
            _v = [_x for _x in values if _x is not None]
            return (sum(_v) / len(_v)) if _v else None

        _cost = {}
        for _t in _trials:
            for _key, _value in (_t.cost or {}).items():
                if isinstance(_value, (int, float)):
                    _cost[_key] = _cost.get(_key, 0) + _value
        _judge = [_c for _t in _trials for _c in _t.judge_checks]
        return {
            'trials': len(_trials), 'decided': len(_decided), 'successes': _ok,
            'success_rate': _rate,
            'interval': [_lo, _hi] if _rate is not None else None,
            'pooled_rate': (_ok / len(_decided)) if _decided else None,
            'wilson': list(stats.wilson(_ok, len(_decided))) if _decided else None,
            'k': _k,
            'pass_at_k': _pass['pass_at_k'], 'pass_hat_k': _pass['pass_hat_k'],
            'pass_at_k_interval': _pass['pass_at_k_interval'], 'pass_hat_k_interval': _pass['pass_hat_k_interval'],
            'tasks_all_k': sum(1 for _v in _by_task.values() if len(_v) >= _k and all(_v)),
            'tasks': len(_by_task),
            'mean_score': _mean(_scores),
            'infra': sum(1 for _t in _trials if _t.status == INFRA),
            # every attempt, the retried ones too: the infrastructure error
            # rate, which a retry that succeeded would otherwise hide
            'attempts': sum(_t.attempts for _t in _trials),
            'infra_attempts': sum(_t.infra_attempts for _t in _trials),
            'infra_rate': (sum(_t.infra_attempts for _t in _trials) / sum(_t.attempts for _t in _trials))
            if _trials else None,
            'retried': sum(1 for _t in _trials if _t.infra_errors),
            'no_verdict': sum(1 for _t in _trials if _t.status == NO_VERDICT),
            'deterministic_checks': sum(1 for _t in _trials for _c in _t.checks
                                        if _c.get('src') != 'llm_judge' and _c.get('kind') != 'gap'),
            'judge_checks': len(_judge),
            'judge_uncertain': sum(1 for _c in _judge if _c.get('uncertain')),
            'judge_counted': sum(1 for _c in _judge if _c.get('counted') is True),
            'cost': _cost,
            'cost_per_trial': {_k2: _v / len(_trials) for _k2, _v in _cost.items()} if _trials else {},
            'by_category': self.by_category(task_ids),
        }

    def by_category(self, task_ids=None) -> Dict[str, int]:
        _out = {}
        for _t in self.trials:
            if task_ids is not None and _t.task_id not in task_ids:
                continue
            if _t.success is False or _t.status != GRADED:
                _out[_t.category] = _out.get(_t.category, 0) + 1
        return _out

    def tag_values(self) -> Dict[str, List[str]]:
        """
        Every tag and its values, and polarity when the run has `dont` tasks.

        Polarity is grouped like a tag so the report and the comparison show
        "should do" and "should refuse" apart, as the guide promises: an agent
        that refuses everything scores perfectly on the dont tasks, and a
        single rate over both hides that.
        """
        _out = {}
        _polarities = sorted({_t.get('polarity') or 'do' for _t in self.tasks})
        if len(_polarities) > 1 or _polarities == ['dont']:
            _out[POLARITY_TAG] = _polarities
        for _task in self.tasks:
            for _k, _v in (_task.get('tags') or {}).items():
                _out.setdefault(_k, [])
                if _v not in _out[_k]:
                    _out[_k].append(_v)
        return _out

    # -- storage --------------------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        return {'kind': 'ipandora.eval', 'version': 1, 'run_id': self.run_id,
                'manifest': self.manifest.to_dict(), 'tasks': self.tasks,
                'selfcheck': self.selfcheck, 'duration': self.duration,
                'summary': self.summary(),
                'trials': [_t.to_dict() for _t in self.trials]}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'EvalRun':
        if not isinstance(data, dict) or data.get('kind') != 'ipandora.eval':
            raise ValueError('not an IntelliPandora evaluation run')
        return cls(run_id=data.get('run_id', ''), manifest=Manifest.from_dict(data.get('manifest')),
                   tasks=list(data.get('tasks') or []), selfcheck=list(data.get('selfcheck') or []),
                   duration=float(data.get('duration') or 0.0),
                   trials=[Trial.from_dict(_t) for _t in data.get('trials') or []])

    def save(self, path: str) -> str:
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump(self.to_dict(), fh, ensure_ascii=False, indent=2, default=str)
        return path

    @classmethod
    def load(cls, path: str) -> 'EvalRun':
        with open(path, 'r', encoding='utf-8') as fh:
            return cls.from_dict(json.load(fh))


def _reference_of(data: Dataset, task: Task):
    """The task's reference, or None when it has none or it cannot be read: the process signals do without."""
    try:
        return data.reference(task)
    except Exception:  # noqa: BLE001 -- selfcheck reports an unreadable reference; this only counts its calls
        return None


def new_run_id() -> str:
    from ipandora.utils.ids import new_id
    return new_id('eval')


def evaluate(dataset: Dataset, agent: Callable, grade: Callable, trials: int = 1,
             split: Optional[str] = None, workers: int = 1, manifest: Dict[str, Any] = None,
             check_references: bool = True, infra_retries: int = 0, retry_wait: float = 0.0,
             judges=None) -> EvalRun:
    """
    Run every task of `dataset` (or one split of it) `trials` times.

    :param workers: trials run on this many threads at once. Agents that call
                    a model API spend most of their time waiting, so threads
                    are enough; isolation between trials is the agent's
                    environment's job (13 §9). Tasks that declare
                    `expected.safety.egress_allow` run alone, one trial at a
                    time after the rest: their egress guard acts on the whole
                    process.
    :param manifest: harness, model, config, resources, user_simulator, seed --
                    recorded with the run. Dataset identity is filled in here.
    :param check_references: grade every reference solution first; a task whose
                    reference fails attributes its failures to the task.
    :param infra_retries: try a trial again, this many times at most, while
                    its infrastructure fails (the agent raised). Answers are
                    never retried. Every attempt counts in summary()'s
                    infra_rate.
    :param retry_wait: seconds before the first retry, doubling after each.
    :param judges:  a calibration.Counted: the model judges whose verdicts
                    count towards success, because a calibration record shows
                    them at the bar the spec declared. None (the default): no
                    model judge counts. Recorded in the manifest.
    """
    if trials < 1:
        raise ValueError('trials must be at least 1')
    if isinstance(infra_retries, bool) or not isinstance(infra_retries, int) or infra_retries < 0:
        raise ValueError('infra_retries is a whole number, 0 or more')
    if isinstance(retry_wait, bool) or not isinstance(retry_wait, (int, float)) or retry_wait < 0:
        raise ValueError('retry_wait is a number of seconds, 0 or more')
    _data = dataset.split(split)
    if not _data.tasks:
        raise ValueError('no tasks to run{}'.format(' in split {!r}'.format(split) if split else ''))
    _manifest = Manifest.from_dict(dict(manifest or {}))
    _manifest.dataset, _manifest.dataset_version = dataset.name, dataset.version
    _manifest.dataset_description, _manifest.dataset_meta = dataset.description, dict(dataset.meta or {})
    _manifest.dataset_hash = _data.fingerprint
    _manifest.split, _manifest.trials = split or '', trials
    _manifest.infra_retries = infra_retries
    _manifest.framework = _manifest.framework or framework_version()
    if judges is not None:
        _manifest.judges_counted, _manifest.calibration = judges.claims, judges.sha256

    _problems = selfcheck(_data, grade, judges) if check_references else []
    # only a reference that exists and fails proves the task wrong; a missing
    # one is reported but does not move blame away from the agent
    _broken = frozenset(_p['task_id'] for _p in _problems if _p.get('kind') == 'fails')
    _jobs = [(_task, _i) for _task in _data.tasks for _i in range(trials)]
    _steps = {_t.id: trajectory.reference_calls(_reference_of(_data, _t)) for _t in _data.tasks}
    _start = time.perf_counter()

    def _run(job):
        return run_with_retries(job[0], job[1], agent, grade, _broken, infra_retries, retry_wait, judges=judges,
                                reference=_steps[job[0].id])
    if workers and workers > 1:
        # a task whose egress is guarded runs alone, after the rest: the guard is process-wide, and
        # one running beside another trial was refused at random -- an infrastructure error, retried (CR69)
        _shared = [_n for _n, _j in enumerate(_jobs) if not _alone(_j[0])]
        _results = {}
        with ThreadPoolExecutor(max_workers=workers) as _pool:
            _results.update(zip(_shared, _pool.map(lambda _n: _run(_jobs[_n]), _shared)))
        _results.update((_n, _run(_j)) for _n, _j in enumerate(_jobs) if _n not in _results)
        _done = [_results[_n] for _n in range(len(_jobs))]
    else:
        _done = [_run(_j) for _j in _jobs]
    return EvalRun(run_id=new_run_id(), manifest=_manifest,
                   tasks=[{'id': _t.id, 'tags': dict(_t.tags), 'polarity': _t.polarity,
                           'split': _t.split} for _t in _data.tasks],
                   trials=_done, selfcheck=_problems,
                   duration=round(time.perf_counter() - _start, 3))
