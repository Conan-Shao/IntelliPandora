# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : report.py
@Time  : 2026-11-05

The evaluation view of the report: same skeleton as the test report
(docs/design/decisions/16 §4), different contents -- a success rate with its
interval instead of pass/fail, "better / worse / indistinguishable" against
the baseline instead of "can ship", judge verdicts shown apart from the
deterministic ones, and the trajectory as the evidence.
"""
import json
import os
from dataclasses import replace
from datetime import datetime
from typing import Any, Dict, List, Optional

from ipandora.core.eval import aspects, trajectory
from ipandora.core.eval.run import CATEGORY_LABEL, EvalRun
from ipandora.core.eval.stats import BETTER, INDISTINGUISHABLE, WORSE

TEMPLATE = 'conf/static/eval.html'

VERDICT_LABEL = {WORSE: '比基线变差', BETTER: '比基线变好', INDISTINGUISHABLE: '和基线无法区分',
                 'first': '没有基线', 'not_comparable': '和基线不可比'}


def _pct(value) -> str:
    return '—' if value is None else '{:.1f}%'.format(100.0 * value)


def verdict(run: EvalRun, comparison: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The first line. A fixed template over the numbers -- no model writes it."""
    _s = run.summary(pass_intervals=False)
    _rate = _pct(_s['success_rate'])
    if not comparison:
        return {'status': 'first', 'label': VERDICT_LABEL['first'],
                'sentence': '成功率 {}（{} 次试验里 {} 次成功）；没有可对比的基线。'.format(
                    _rate, _s['decided'], _s['successes'])}
    if comparison.get('not_comparable'):
        return {'status': 'not_comparable', 'label': VERDICT_LABEL['not_comparable'],
                'sentence': '成功率 {}；和基线不可比：{}。'.format(
                    _rate, '；'.join(comparison['not_comparable']))}
    _status = comparison['verdict']
    _diff = '{:+.1f} 个百分点'.format(100.0 * comparison['difference'])
    _test = ('McNemar 精确检验 p = {:.3f}'.format(comparison['p'])
             if comparison['test'] == 'mcnemar' else
             '配对 bootstrap 95% 区间 {:+.1f} ~ {:+.1f}'.format(100.0 * comparison['low'],
                                                            100.0 * comparison['high']))
    _what = {WORSE: '判为变差', BETTER: '判为变好', INDISTINGUISHABLE: '无法区分'}[_status]
    return {'status': _status, 'label': VERDICT_LABEL[_status],
            'sentence': '成功率 {}，比基线 {}，{}（{}）{}。'.format(_rate, _diff, _what, _test, _can_tell(comparison))}


def _can_tell(comparison: Dict[str, Any]) -> str:
    """
    For "indistinguishable": what it rules out. Without it, 20 tasks run once
    each read "no difference" -- when a 30-point change would have read the
    same (docs/design/decisions/30 §B2).
    """
    _d = comparison.get('detectable')
    if comparison.get('verdict') != INDISTINGUISHABLE or _d is None:
        return ''
    from ipandora.core.eval.stats import POWER
    return '；这么多题分辨不出小于 {:.1f} 个百分点的差别（有 {:.0f}% 的把握分辨出这么大的差别）'.format(
        100.0 * _d, 100 * POWER)


def _bar(row: Dict[str, Any], span: float) -> Dict[str, float]:
    """x positions on a 0..260 axis centred on zero, for one difference interval."""
    def _x(v):
        return round(130 + 120 * max(-1.0, min(1.0, v / span)), 1)
    return {'zero': 130, 'low': _x(row['low']), 'high': _x(row['high']), 'mid': _x(row['difference'])}


def tool_errors(run: EvalRun) -> Dict[str, Any]:
    """The agent's tool calls written as records over all trials, and how many failed (trajectory.tool_errors)."""
    _calls = _errored = 0
    for _t in run.trials:
        _c = trajectory.tool_errors(_t.trajectory)
        _calls, _errored = _calls + _c['calls'], _errored + _c['errored']
    return {'calls': _calls, 'errored': _errored, 'rate': (_errored / _calls) if _calls else None}


def _faults(run: EvalRun) -> Optional[Dict[str, Any]]:
    """
    Recovery from injected tool faults (tool_faults): for each kind of fault,
    the decided trials that met it and how many of them succeeded all the
    same. Trials of tasks that declared faults the agent never reached are
    counted apart -- they say nothing about recovery. None when no task
    declared any.
    """
    _declared = [_t for _t in run.trials if isinstance((_t.process or {}).get('faults'), list)]
    if not _declared:
        return None
    _kinds: Dict[str, Dict[str, int]] = {}
    for _t in _declared:
        if _t.success is None:
            continue
        for _kind in sorted({_f.get('error') for _f in _t.process['faults']}):
            _row = _kinds.setdefault(_kind, {'trials': 0, 'succeeded': 0})
            _row['trials'] += 1
            _row['succeeded'] += 1 if _t.success else 0
    _met = [_t for _t in _declared if _t.process['faults'] and _t.success is not None]
    return {'trials': len(_met), 'succeeded': sum(1 for _t in _met if _t.success),
            'rate': (sum(1 for _t in _met if _t.success) / len(_met)) if _met else None,
            'by_error': [dict(_v, error=_k, rate=_v['succeeded'] / _v['trials']) for _k, _v in sorted(_kinds.items())],
            'not_reached': sum(1 for _t in _declared if not _t.process['faults'])}


REPLAY_STEPS = 200
"""Steps of a trajectory shown in the report; the rest are counted."""

REPLAY_TEXT = 300
"""Characters of a step's call or result shown; a tool that returned a page is cut."""


def _brief(value: Any) -> str:
    if value is None or value == '':
        return ''
    _text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return _text if len(_text) <= REPLAY_TEXT else _text[:REPLAY_TEXT] + '…（共 {} 字）'.format(len(_text))


def _steps(trial, unplaced: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """
    A trial's trajectory as the report shows it, each step with what it is
    compared by and what is known about it: an injected fault, a tool the
    agent was not given.

    A fault that raises is marked on a step of that tool that carries an
    error, the first such step for the first such fault: the world counts
    every call, the trajectory holds only the calls the agent wrote down,
    and one that retried and wrote down only the call that worked would put
    the mark on that call (CR55). A missing field raises nothing, so it is
    marked on the n-th call of the tool. The faults no step could carry are
    added to `unplaced`.
    """
    _process = trial.process or {}
    _raising: Dict[str, List[str]] = {}
    _fields = {}
    for _f in sorted(_process.get('faults') or [], key=lambda _f: _f.get('call') or 0):
        if _f.get('error') == 'missing_field':
            _fields[(_f.get('tool'), _f.get('call'))] = _f
        else:
            _raising.setdefault(_f.get('tool'), []).append(_f)
    _unknown = set(_process.get('unknown') or [])
    _seen: Dict[str, int] = {}
    _out = []
    for _e in trial.trajectory or []:
        if not isinstance(_e, dict):
            continue
        _kind, _name = str(_e.get('kind') or ''), str(_e.get('name') or '')
        _marks = []
        if _kind == 'tool':
            _n = _seen[_name] = _seen.get(_name, 0) + 1
            if _e.get('error') and _raising.get(_name):
                _marks.append('注入：{}'.format(_raising[_name].pop(0).get('error')))
            elif (_name, _n) in _fields:
                _marks.append('注入：{}'.format(_fields.pop((_name, _n)).get('error')))
            if _name in _unknown:
                _marks.append('不存在的工具')
            _args = _e.get('args')
            _call = _e.get('text') or '{}({})'.format(_name, _brief(_args) if _args else '')
            _key = (_kind, _name, json.dumps(_args, ensure_ascii=False, sort_keys=True, default=str))
        else:
            _call = _e.get('text') or ''
            _key = (_kind, str(_e.get('role') or ''), _name if _kind != 'message' else '')
        _out.append({'t': _e.get('t'), 'kind': _kind, 'name': _name, 'role': _e.get('role') or '',
                     'call': _brief(_call), 'result': _brief(_e.get('result')) if _kind == 'tool' else '',
                     'error': _brief(_e.get('error')), 'marks': _marks, 'key': _key})
    if unplaced is not None:
        unplaced.extend(_f for _left in _raising.values() for _f in _left)
        unplaced.extend(_fields.values())
    return _out


def replay(trial, other=None) -> Dict[str, Any]:
    """
    A trial's trajectory to replay in the report, step by step (docs/design/decisions/29 §3.6):
    each step's time, kind, call and result, error, and marks. With `other`
    -- a trial of the same task that succeeded -- the two side by side,
    step against step, and the first step where they part: a tool call with
    another tool or other arguments, or a message from someone else.
    Messages are compared by who speaks, not by what is said: a model words
    things differently every time.
    """
    _unplaced: List[Dict[str, Any]] = []
    _mine = _steps(trial, _unplaced)
    _out = {'steps': _mine[:REPLAY_STEPS], 'cut': max(0, len(_mine) - REPLAY_STEPS), 'pair': None,
            'unplaced': _unplaced}
    # side by side only when both have steps: against an empty one, every step "differs"
    if other is None or not _mine or not _steps(other):
        return _out
    _theirs = _steps(other)
    _n = min(max(len(_mine), len(_theirs)), REPLAY_STEPS)
    _rows = [{'mine': _mine[_i] if _i < len(_mine) else None, 'theirs': _theirs[_i] if _i < len(_theirs) else None}
             for _i in range(_n)]
    _first = None
    for _i, _r in enumerate(_rows):
        _r['same'] = bool(_r['mine'] and _r['theirs'] and _r['mine']['key'] == _r['theirs']['key'])
        if _first is None and not _r['same']:
            _first = _i
    _out['pair'] = {'index': other.index, 'rows': _rows, 'first_difference': _first,
                    'cut': max(0, max(len(_mine), len(_theirs)) - REPLAY_STEPS)}
    return _out


def _replays(run: EvalRun, trials) -> List[Dict[str, Any]]:
    """replay() for each trial shown, paired with the first trial of its task that succeeded, if any."""
    _won = {}
    for _t in run.trials:
        if _t.success is True:
            _won.setdefault(_t.task_id, _t)
    return [replay(_t, _won.get(_t.task_id)) for _t in trials]


STEPS_TOO_MANY = 2.0
"""A trial that made at least this many times the reference's tool calls took the long way round."""


def process(run: EvalRun) -> Dict[str, Any]:
    """
    The process signals over all trials (Trial.process, trajectory.process):
    shown, never judged (docs/design/decisions/29 §3.4).

    steps: over trials whose task has a reference written as tool calls --
    the median of calls over the reference's, how many trials made at least
    twice as many, and the tasks with the most, by their mean.
    tools: over trials that were told their tools -- calls of a tool that
    does not exist, by name, and calls whose arguments the tool's schema
    refused, with the first few problems. None where nothing could be known.
    """
    from collections import Counter
    _steps = [(_t.task_id, _t.process['steps']) for _t in run.trials if (_t.process or {}).get('steps') is not None]
    _out: Dict[str, Any] = {'steps': None, 'tools': None, 'faults': _faults(run),
                            'tools_problem': next((_t.process['tools_problem'] for _t in run.trials
                                                   if (_t.process or {}).get('tools_problem')), '')}
    if _steps:
        _values = sorted(_v for _, _v in _steps)
        _mid = len(_values) // 2
        _by_task: Dict[str, List[float]] = {}
        for _task, _v in _steps:
            _by_task.setdefault(_task, []).append(_v)
        _worst = sorted(((_task, sum(_v) / len(_v)) for _task, _v in _by_task.items()), key=lambda _x: -_x[1])
        _out['steps'] = {'trials': len(_values),
                         'median': _values[_mid] if len(_values) % 2 else (_values[_mid - 1] + _values[_mid]) / 2,
                         'too_many': sum(1 for _v in _values if _v >= STEPS_TOO_MANY),
                         'worst': [{'task': _task, 'steps': _v} for _task, _v in _worst[:5] if _v >= STEPS_TOO_MANY]}
    _told = [_t.process for _t in run.trials if (_t.process or {}).get('unknown') is not None]
    if _told:
        _calls = sum(_p['calls'] for _p in _told)
        _unknown = Counter(_n for _p in _told for _n in _p['unknown'])
        _bad = [_b for _p in _told for _b in _p.get('bad_args') or []]
        _out['tools'] = {'trials': len(_told), 'calls': _calls, 'unknown': sum(_unknown.values()),
                         'unknown_rate': (sum(_unknown.values()) / _calls) if _calls else None,
                         'unknown_names': [{'name': _n, 'calls': _c} for _n, _c in _unknown.most_common(5)],
                         'bad_args': len(_bad), 'bad_examples': _bad[:5]}
    return _out


def context(run: EvalRun, comparison: Optional[Dict[str, Any]] = None,
            title: str = None, gate: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """`gate`: {'gate', 'reasons', 'saturation'} from the command that wrote the report."""
    _s = run.summary()
    _rows = []
    if comparison:
        _span = max([0.1] + [abs(_r[_k]) for _r in comparison['by_tag'] for _k in ('low', 'high')])
        for _r in comparison['by_tag']:
            _rows.append(dict(_r, bar=_bar(_r, _span)))
    else:
        for _tag, _values in sorted(run.tag_values().items()):
            for _value in _values:
                _sub = run.summary(set(run.task_ids(**{_tag: _value})), pass_intervals=False)
                _rows.append({'tag': _tag, 'value': _value, 'tasks': _sub['tasks'],
                              'now_rate': _sub['success_rate'], 'interval': _sub['interval']})
    _failed = [_t for _t in run.trials if _t.success is False or _t.status != 'graded']
    # One anchor per task, on its first listed trial: every trial of a task
    # carried id="task-<id>", and the links from the worst-tasks table went
    # to whichever one the browser picked.
    _anchors = {}
    for _i, _t in enumerate(_failed[:50]):
        _anchors.setdefault(_t.task_id, _i)
    _by_cat = [{'key': _k, 'label': CATEGORY_LABEL.get(_k, _k), 'count': _n}
               for _k, _n in sorted(_s['by_category'].items(), key=lambda _i: -_i[1])]
    return {
        'title': title or '{} 评测报告'.format(run.manifest.dataset or ''),
        'run': run, 'run_id': run.run_id, 'manifest': run.manifest, 'summary': _s,
        'verdict': verdict(run, comparison), 'comparison': comparison or {},
        'tag_rows': _rows, 'by_category': _by_cat, 'failed_trials': _failed[:50],
        'failed_total': len(_failed), 'selfcheck': run.selfcheck, 'anchors': _anchors,
        'replays': _replays(run, _failed[:50]),
        'generated': datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 'pct': _pct,
        'category_label': CATEGORY_LABEL,
        'aspects': aspects.summary(run.trials), 'aspect_of': aspects.of, 'aspect_label': aspects.LABEL,
        'tool_errors': tool_errors(run), 'process': process(run),
        'gate': (gate or {}).get('gate', ''), 'gate_reasons': (gate or {}).get('reasons') or [],
        'saturation_sentence': (gate or {}).get('saturation_sentence', ''),
    }


def _masked(value: Any) -> Any:
    from ipandora.core.report.redact import redact, redact_text
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, (str, dict, list, tuple)):
        return redact(value)
    return redact_text(repr(value))


def redacted(run: EvalRun) -> EvalRun:
    """
    The run with every text an agent, a grader or a judge produced masked.

    The test report was redacted from the start; the evaluation report was
    not, and it holds more of what an agent saw than any test report: its
    output, every step of its trajectory -- tool results included -- and the
    graders' and judges' messages. A credential an agent read from its
    environment went into report.html as is.

    Numbers are left alone: cost keys such as `tokens_in` name a credential
    to the key-name rule, and masking them would break the totals.
    """
    from ipandora.core.report.redact import redact_text

    def _check(check: Dict[str, Any]) -> Dict[str, Any]:
        return dict(check, **{_k: redact_text(check[_k]) for _k in ('name', 'expr', 'claim')
                              if isinstance(check.get(_k), str)})

    _trials = [replace(_t, output=_masked(_t.output),
                       trajectory=[_masked(_e) for _e in _t.trajectory or []],
                       error=redact_text(_t.error or ''),
                       infra_errors=[redact_text(_e or '') for _e in _t.infra_errors or []],
                       checks=[_check(_c) for _c in _t.checks],
                       # the schema's message quotes the argument it refused (CR53)
                       process=_masked(_t.process or {}))
               for _t in run.trials]
    _selfcheck = [dict(_p, problem=redact_text(str(_p.get('problem') or '')),
                       checks=[_check(_c) for _c in _p.get('checks') or []])
                  for _p in run.selfcheck]
    return replace(run, trials=_trials, selfcheck=_selfcheck)


def to_html(run: EvalRun, comparison: Optional[Dict[str, Any]] = None, title: str = None,
            gate: Optional[Dict[str, Any]] = None) -> str:
    from ipandora.core.report.render import environment
    return environment().get_template(TEMPLATE).render(**context(redacted(run), comparison, title, gate))


def to_dict(run: EvalRun, comparison: Optional[Dict[str, Any]] = None,
            gate: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """report.json for an evaluation: the run, plus the verdict, the comparison and the gate."""
    _redacted = redacted(run)
    _out = _redacted.to_dict()
    _out.update({'view': 'eval', 'verdict': verdict(run, comparison), 'aspects': aspects.summary(run.trials),
                 'tool_errors': tool_errors(run), 'process': process(_redacted),
                 'comparison': comparison or {}, 'gate': gate or {}})
    return _out


def write(run: EvalRun, directory: str, comparison: Optional[Dict[str, Any]] = None,
          title: str = None, gate: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    os.makedirs(directory, exist_ok=True)
    _html = os.path.join(directory, 'report.html')
    with open(_html, 'w', encoding='utf-8') as fh:
        fh.write(to_html(run, comparison, title, gate))
    _json = os.path.join(directory, 'report.json')
    with open(_json, 'w', encoding='utf-8') as fh:
        json.dump(to_dict(run, comparison, gate), fh, ensure_ascii=False, indent=2, default=str)
    return {'html': _html, 'json': _json}
