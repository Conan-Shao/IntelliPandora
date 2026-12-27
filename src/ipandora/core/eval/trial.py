# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : trial.py
@Time  : 2026-11-05

One attempt at one task, and how it is scored.

Graders return Checks -- the same values every other judgement in the
framework is made of. A trial is *successful* when every required check
holds; its *score* is the weighted share of checks that hold. Both are
reported, because "all or nothing" and "how close" answer different
questions (docs/design/decisions/13 §5).

A model-judge check (src='llm_judge') is shown but takes no part in success
or score -- unless the spec declared it calibrated against people
(COUNT_JUDGES, core/eval/calibration.py) and the record bears that out,
which marks the check `counted`. A judge that answers
"uncertain" leaves the trial without a verdict on that point, like a case that
judged nothing -- it is not counted as a pass or a fail.

A trial that never got to the agent's answer -- the sandbox did not start, the
harness timed out -- is an infrastructure outcome. It is counted separately
and never as the agent failing.
"""
import platform
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

from ipandora.core.assertion import made
from ipandora.core.assertion.check import Check

LLM_JUDGE = 'llm_judge'

GRADED = 'graded'
"""The agent answered and graders judged the answer."""
INFRA = 'infra'
"""The trial did not produce an answer for reasons outside the agent: sandbox, timeout, network."""
NO_VERDICT = 'no_verdict'
"""The agent answered, but no grader made a deterministic judgement about it."""


ASPECT_NAMES = ('answer', 'process', 'artifact')
"""What a judgement is about (core/eval/aspects.py)."""


@dataclass(frozen=True)
class Graded:
    """
    A Check with how much it counts.

    required: the trial fails when it does not hold.
    weight:   its share of the partial score.
    uncertain: a judge that would not decide. Counts for nothing either way.
    """
    check: Check
    weight: float = 1.0
    required: bool = True
    uncertain: bool = False
    label: str = ''
    """A judge's category for this judgement ('是' / '部分' / '否', pass / fail): what people label too."""
    aspect: str = ''
    """
    answer, process or artifact (core/eval/aspects.py), when the grader
    knows better than its Check.src says -- a suite's own grader, whose
    checks carry the default src. '' leaves it to the src.
    """

    def __post_init__(self):
        made.use(self.check)            # the trial's now: its success says whether it held
        if self.aspect not in ('',) + ASPECT_NAMES:
            raise ValueError('Graded.aspect is one of {} or empty, not {!r}'.format(', '.join(ASPECT_NAMES),
                                                                                  self.aspect))


def _graded(item) -> Graded:
    if isinstance(item, Graded):
        return item
    if isinstance(item, Check):
        return Graded(item)
    raise TypeError('a grader returns Check or Graded objects, got {!r}'.format(type(item).__name__))


@dataclass
class AgentResult:
    """What an agent run hands back. Agents may also just return the output."""
    output: Any = None
    trajectory: List[Dict[str, Any]] = field(default_factory=list)
    """
    What the agent did, in order: records of kind message, tool, sandbox or
    result -- the format and what each grader reads are in
    core/eval/trajectory.py; trajectory.validate() checks an adapter's.
    """
    cost: Dict[str, float] = field(default_factory=dict)
    """usd, tokens_in, tokens_out, turns, tool_calls -- whatever the harness knows."""
    is_reference: bool = False
    """
    A task's reference solution, handed to the grader by selfcheck. A grader
    may replay one written as tool calls; an agent's output is never replayed.
    """
    setup: Any = None
    """
    What the harness planted for this trial (standard.prepare): handed to the
    grader, never recorded. Its mask() is applied to everything recorded of
    the trial, so a canary it planted reaches no report.
    """
    # fields added after v1.13.0 go last: a call that passed the earlier ones by position still works
    tools: Optional[Dict[str, Any]] = None
    """
    The tools the agent was given: name -> the JSON Schema of its arguments
    (None: not described), or a list of names. standard.converse() takes it from the world's
    tools(). With it, the trial's process signals say which calls named a
    tool that does not exist, and which arguments the schema refuses.
    """
    faults: Optional[List[Dict[str, Any]]] = None
    """
    The faults injected into the agent's tools on this trial (tool_faults):
    {'tool', 'call', 'error'} each. None when the task declared none; empty
    when it declared some and the agent never made the calls they were on.
    """


class TaskError(ValueError):
    """
    The task, not the agent or the grader: an `expected` or `initial_state`
    that cannot be read. A trial that raises it is attributed to the task.
    """


def _plain(value: Any, _depth: int = 0) -> Any:
    """JSON-shaped data as is; anything else as its repr."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if _depth > 50:
        return repr(value)
    if isinstance(value, dict):
        return {str(_k): _plain(_v, _depth + 1) for _k, _v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(_v, _depth + 1) for _v in value]
    try:
        return repr(value)
    except Exception:  # noqa: BLE001 -- a repr that raises is still an output to record
        return '<{} object>'.format(type(value).__name__)


@dataclass
class Trial:
    task_id: str
    index: int
    status: str = GRADED
    checks: List[Dict[str, Any]] = field(default_factory=list)
    """Every judgement: Check fields plus weight, required, uncertain."""
    output: Any = None
    trajectory: List[Dict[str, Any]] = field(default_factory=list)
    cost: Dict[str, float] = field(default_factory=dict)
    seconds: float = 0.0
    error: str = ''
    """Why an infrastructure trial ended, or why grading itself failed."""
    category: str = ''
    """Failure attribution: agent, infra, task, grader -- or '' when not decided by rule."""
    ended: str = ''
    """
    How the run stopped: completed, error, or limit:<type> (Inspect's time,
    token, message... limits); a conversation's own ending (user, agent,
    max_turns) when the agent was talked to.
    """
    infra_errors: List[str] = field(default_factory=list)
    """
    The error of each earlier attempt that was retried because the
    infrastructure failed (evaluate(infra_retries=...), or Inspect's
    --retry-on-error). The trial is the last attempt; these are what the
    infrastructure error rate counts.
    """
    # added after v1.13.0, so last (see AgentResult)
    process: Dict[str, Any] = field(default_factory=dict)
    """
    Process signals (trajectory.process): tool calls, against the reference's,
    calls of tools that do not exist, arguments a tool's schema refuses.
    Shown, never judged.
    """

    @property
    def attempts(self) -> int:
        return 1 + len(self.infra_errors)

    @property
    def infra_attempts(self) -> int:
        """Attempts that ended in an infrastructure failure, the retried ones included."""
        return len(self.infra_errors) + (1 if self.status == INFRA else 0)

    @staticmethod
    def check_dict(graded: Graded) -> Dict[str, Any]:
        _c = graded.check
        _out = {'name': _c.name, 'ok': _c.ok, 'expr': _c.expr, 'src': _c.src, 'kind': _c.kind,
                'claim': _c.claim, 'weight': graded.weight, 'required': graded.required,
                'uncertain': graded.uncertain}
        if graded.label:
            _out['label'] = graded.label
        if graded.aspect:
            _out['aspect'] = graded.aspect
        return _out

    def counted(self) -> List[Dict[str, Any]]:
        """
        The checks that decide success and score: deterministic, or a model
        judge's marked `counted` by a calibration (never by default); decided;
        not gaps.
        """
        return [_c for _c in self.checks
                if (_c.get('src') != LLM_JUDGE or _c.get('counted') is True) and not _c.get('uncertain')
                and _c.get('kind') != 'gap']

    @property
    def success(self) -> Optional[bool]:
        """None when there is nothing to decide on: an infra trial, or no verdict."""
        if self.status != GRADED:
            return None
        _required = [_c for _c in self.counted() if _c.get('required', True)]
        if not _required:
            return None
        return all(_c.get('ok') for _c in _required)

    @property
    def score(self) -> Optional[float]:
        # A trial judged only by optional checks has no success verdict but
        # does have a score; it was dropped from mean_score. No score only
        # when nothing was judged: the harness failed, or the grader raised.
        if self.status == INFRA or self.category == 'grader':
            return None
        _counted = self.counted()
        _total = sum(float(_c.get('weight', 1.0)) for _c in _counted)
        if not _total:
            return None
        return sum(float(_c.get('weight', 1.0)) for _c in _counted if _c.get('ok')) / _total

    @property
    def judge_checks(self) -> List[Dict[str, Any]]:
        return [_c for _c in self.checks if _c.get('src') == LLM_JUDGE]

    def to_dict(self) -> Dict[str, Any]:
        """
        Plain data. Not asdict(): it deep-copies every field, and an agent's
        output is whatever the agent returned -- a client object, a generator,
        something holding a lock -- which raised on copy and lost the run.
        Anything that is not JSON data is kept as its repr.
        """
        return {'task_id': self.task_id, 'index': self.index, 'status': self.status,
                'checks': [dict(_c) for _c in self.checks], 'output': _plain(self.output),
                'trajectory': [_plain(_e) for _e in self.trajectory],
                'cost': _plain(self.cost), 'seconds': self.seconds, 'error': self.error,
                'category': self.category, 'ended': self.ended, 'infra_errors': list(self.infra_errors),
                'process': _plain(self.process), 'success': self.success, 'score': self.score}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'Trial':
        _fields = set(cls.__dataclass_fields__)
        _trial = cls(**{_k: _v for _k, _v in data.items() if _k in _fields})
        # a run written elsewhere, or by hand, may carry null: attempts counts it (CR16)
        if not isinstance(_trial.infra_errors, list):
            _trial.infra_errors = []
        if not isinstance(_trial.checks, list):
            _trial.checks = []
        if not isinstance(_trial.process, dict):
            _trial.process = {}
        return _trial


@dataclass
class Manifest:
    """
    Everything a score depends on, recorded with it.

    Without this a score cannot be reproduced or compared: on the same model
    and tasks, changing only the sandbox's resources moved Terminal-Bench 2.0
    success by 6 points (docs/design/decisions/13 §3).
    """
    dataset: str = ''
    dataset_version: str = ''
    dataset_hash: str = ''
    dataset_description: str = ''
    dataset_meta: Dict[str, Any] = field(default_factory=dict)
    """The dataset's own description and meta (source, licence...): what was measured, in its words."""
    split: str = ''
    """'dev', 'test', or '' for both."""
    harness: str = ''
    """What the agent runs in: 'claude-code 2.3', 'my-agent@abc123'."""
    model: str = ''
    config: Dict[str, Any] = field(default_factory=dict)
    resources: Dict[str, Any] = field(default_factory=dict)
    """cpu, memory, per-trial timeout -- fixed and written down."""
    user_simulator: str = ''
    seed: Optional[int] = None
    trials: int = 1
    infra_retries: int = 0
    """How many times a trial whose infrastructure failed was tried again. Agent failures are never retried."""
    framework: str = ''
    python: str = field(default_factory=platform.python_version)
    started: str = field(default_factory=lambda: datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    # added after v1.13.0, so last (see AgentResult)
    judges_counted: List[str] = field(default_factory=list)
    """The model judges whose verdicts counted (their claims), by a declared calibration. Empty by default."""
    calibration: str = ''
    """SHA-256 of the calibration record they counted by."""

    def comparable_with(self, other: 'Manifest') -> List[str]:
        """What differs in a way that makes two runs' scores not comparable."""
        _out = []
        if self.dataset_hash and other.dataset_hash and self.dataset_hash != other.dataset_hash:
            _out.append('数据集内容不同（哈希 {} ≠ {}）'.format(self.dataset_hash[:12],
                                                          other.dataset_hash[:12]))
        if self.split != other.split:
            _out.append('数据集划分不同（{} ≠ {}）'.format(self.split or '全部', other.split or '全部'))
        if self.resources != other.resources:
            _out.append('沙箱资源不同')
        # the user is part of what is measured: an agent that does well with a
        # scripted user and badly with a model playing one has not regressed
        if self.user_simulator and other.user_simulator and self.user_simulator != other.user_simulator:
            _out.append('模拟用户不同（{} ≠ {}）'.format(self.user_simulator, other.user_simulator))
        # a judge that counts changes what success means
        if sorted(self.judges_counted or []) != sorted(other.judges_counted or []):
            _out.append('计入成败的模型评委不同（{} ≠ {}）'.format(
                '、'.join(self.judges_counted) or '无', '、'.join(other.judges_counted) or '无'))
        return _out

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'Manifest':
        _fields = set(cls.__dataclass_fields__)
        return cls(**{_k: _v for _k, _v in (data or {}).items() if _k in _fields})


def framework_version() -> str:
    try:
        from ipandora.version import get_latest_version
        import os
        return get_latest_version(os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))))
    except Exception:  # noqa: BLE001 -- the manifest is still useful without it
        return ''
