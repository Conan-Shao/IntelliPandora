# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : spec.py
@Time  : 2026-11-05

An evaluation spec: one Python file that says what to run.

    # evals/coding.py
    DATASET = 'coding.yaml'            # relative to this file; or a Dataset
    MANIFEST = {'harness': 'my-agent@abc123', 'model': 'claude-sonnet-5'}

    def agent(task):
        ...                            # run the agent, return AgentResult or the output

    def grade(task, result):
        return [that(result.output, 'answer') == task.expected]

`ipandora eval run evals/coding.py` loads it. Agents and graders are code,
the tasks are data (docs/design/decisions/13 §4).

A spec without grade() is judged by the standard grader: the `expected`
vocabulary of docs/guide/eval-dataset.md §5, with the spec's `world(task)`
-- a fresh business system -- for end states and reference replays, and
`SKIP`, the `expected` keys a spec judges some other way, and `JUDGE`, a
model judge for `rubric` (shown, not counted).

Any spec may declare `COUNT_JUDGES = {'record': ..., 'min_kappa': ...,
'min_n': ...}`: the model judges a calibration record shows at that bar
count towards success (core/eval/calibration.py). Without it none does.
"""
import importlib.util
import os
import sys
from dataclasses import dataclass, field
from typing import Any, Callable, Dict

from ipandora.core.eval import dataset as datasets
from ipandora.core.eval.dataset import Dataset


@dataclass
class Spec:
    path: str
    dataset: Dataset
    agent: Callable
    grade: Callable
    manifest: Dict[str, Any] = field(default_factory=dict)
    judges: Any = None
    """calibration.Counted from COUNT_JUDGES, or None: no model judge counts."""


def load(path: str) -> Spec:
    """Import a spec file. Raises ValueError naming what is missing."""
    _path = os.path.abspath(path)
    if not os.path.isfile(_path):
        raise ValueError('no such spec file: {}'.format(path))
    if not _path.endswith('.py'):
        # importlib finds no loader for any other extension and the next line
        # failed with an AttributeError on None
        raise ValueError('a spec is a Python file (.py): {}'.format(path))
    _dir = os.path.dirname(_path)
    _name = 'ipandora_eval_spec_{}'.format(abs(hash(_path)))
    _module_spec = importlib.util.spec_from_file_location(_name, _path)
    _module = importlib.util.module_from_spec(_module_spec)
    # Registered before it runs, as an import would: a @dataclass in the spec
    # looks its own module up in sys.modules, and failed with an
    # AttributeError on None when it was not there.
    sys.modules[_name] = _module
    # the spec's own imports (its graders, its agent wrapper) sit beside it
    sys.path.insert(0, _dir)
    try:
        _module_spec.loader.exec_module(_module)
    except Exception:
        sys.modules.pop(_name, None)
        raise
    finally:
        if sys.path and sys.path[0] == _dir:
            sys.path.pop(0)

    _missing = [_n for _n in ('DATASET', 'agent') if not hasattr(_module, _n)]
    if _missing:
        raise ValueError('{} must define {}'.format(path, ', '.join(_missing)))
    if not hasattr(_module, 'grade'):
        from ipandora.core.eval import standard
        _world = getattr(_module, 'world', None)
        if _world is not None and not callable(_world):
            raise ValueError('{}: world must be callable: task -> a fresh world'.format(path))
        _skip = getattr(_module, 'SKIP', ())
        if isinstance(_skip, str) or not all(isinstance(_k, str) for _k in _skip):
            raise ValueError("{}: SKIP is a list of expected keys, e.g. ['rubric']".format(path))
        _judge = getattr(_module, 'JUDGE', None)
        if _judge is not None and not callable(getattr(_judge, 'rubric', None)):
            raise ValueError('{}: JUDGE must be a model judge (ipandora.ai.judge.Judge)'.format(path))
        _module.grade = standard.grader(_world, skip=_skip, judge=_judge)
    _data = _module.DATASET
    if isinstance(_data, str):
        _data = datasets.load(_data if os.path.isabs(_data) else os.path.join(_dir, _data))
    if not isinstance(_data, Dataset):
        raise ValueError('{}: DATASET must be a path or a Dataset'.format(path))
    for _n in ('agent', 'grade'):
        if not callable(getattr(_module, _n)):
            raise ValueError('{}: {} must be callable'.format(path, _n))
    from ipandora.core.eval import calibration
    try:
        _judges = calibration.from_spec(getattr(_module, 'COUNT_JUDGES', None), _dir)
    except (OSError, ValueError) as exc:
        raise ValueError('{}: COUNT_JUDGES: {}'.format(path, exc)) from None
    return Spec(path=_path, dataset=_data, agent=_module.agent, grade=_module.grade,
                manifest=dict(getattr(_module, 'MANIFEST', {}) or {}), judges=_judges)
