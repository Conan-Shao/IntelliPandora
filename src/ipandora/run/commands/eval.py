# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : eval.py
@Time  : 2026-11-05
"""
import os
import sys
from argparse import Namespace

from ipandora.run.commandbase import CommandBase


SELFCHECK_KINDS = (('fails', '的参考解判不过（任务或评分器有问题）'),
                   ('grader', '的评分器在参考解上报错或没有给出判定'),
                   ('task', '的写法评分器读不了（键拼错、文件不存在……）'),
                   ('missing', '没有参考解，无法自检'))


class Command(CommandBase):
    """
    Agent evaluation: run a spec, check its reference solutions, and the human
    labelling channel. See docs/guide/eval.md.
    """

    def handle(self, options: Namespace):
        _action = getattr(options, 'eval_action', None)
        try:
            if _action == 'run':
                sys.exit(self._run(options))
            if _action == 'inspect':
                sys.exit(self._inspect(options))
            if _action == 'code':
                sys.exit(self._code(options))
            if _action == 'f2p-selfcheck':
                sys.exit(self._f2p_selfcheck(options))
            if _action == 'records':
                sys.exit(self._records(options))
            if _action == 'f2p':
                sys.exit(self._f2p(options))
            if _action == 'compare':
                sys.exit(self._compare(options))
            if _action == 'noise':
                sys.exit(self._noise(options))
            if _action == 'plan':
                sys.exit(self._plan(options))
            if _action == 'table':
                sys.exit(self._table(options))
            if _action == 'figures':
                sys.exit(self._figures(options))
            if _action == 'to-inspect':
                sys.exit(self._to_inspect(options))
            if _action == 'selfcheck':
                sys.exit(self._selfcheck(options))
            if _action == 'samples':
                sys.exit(self._samples(options))
            if _action == 'agreement':
                sys.exit(self._agreement(options))
        except (ValueError, OSError, ImportError, RuntimeError) as exc:
            # a missing file, bad YAML or JSON: a message, not a traceback
            print('  ERROR  {}'.format(exc), file=sys.stderr)
            sys.exit(2)
        self.parser.print_help()
        sys.exit(2)

    @staticmethod
    def _run(options) -> int:
        from ipandora.core.eval import evaluate, spec
        _spec = spec.load(options.spec)
        _run = evaluate(_spec.dataset, _spec.agent, _spec.grade, trials=options.trials,
                        split=options.split, workers=options.workers, manifest=_spec.manifest,
                        # options built by hand (a caller of handle()) may predate them
                        infra_retries=getattr(options, 'infra_retries', 0),
                        retry_wait=getattr(options, 'retry_wait', 0.0), judges=_spec.judges)
        return Command._conclude(_run, options)

    @staticmethod
    def _inspect(options) -> int:
        from ipandora.core.eval import inspect_log
        _threshold = {}
        for _item in options.threshold or ():
            _name, _sep, _value = _item.rpartition('=')
            try:
                _threshold[_name if _sep else '*'] = float(_value)
            except ValueError:
                raise ValueError('--threshold {!r}: a number, or SCORER=NUMBER'.format(_item)) from None
        _run = inspect_log.read(options.logs, threshold=_threshold or 1.0, judges=options.judge or ())
        _unfinished = inspect_log.incomplete(_run)
        if _unfinished and options.update_baseline:
            # a run that stopped part way would become the bar every later run is held to
            raise ValueError('not writing a baseline from an unfinished run: {}'.format(
                ', '.join('{} ({})'.format(_k, _v) for _k, _v in sorted(_unfinished.items()))))
        _code = Command._conclude(_run, options)
        if _unfinished:
            # the samples that never ran are missing from the comparison, not
            # failed in it: a cancelled run could read as "indistinguishable"
            print('  未完成的 Inspect 运行：{}；没跑的样本不在比较里，结论不作数'.format(
                '、'.join('{}（{}）'.format(_k, _v) for _k, _v in sorted(_unfinished.items()))))
            return 1
        return _code

    @staticmethod
    def _code(options) -> int:
        from ipandora.core.eval import coding
        if options.targets and not options.tests:
            raise ValueError('--targets needs --tests: the mutants are judged by those tests')
        _checks = coding.grade_workdir(
            options.dir, base=options.base, allow=options.allow or (), forbid=options.forbid or (),
            max_files=options.max_files, max_lines=options.max_lines, tests=options.tests or (),
            targets=options.targets or (), baseline=options.baseline, min_score=options.min_score,
            max_mutants=options.max_mutants, allow_harness=options.allow_harness_changes)
        if not _checks:
            raise ValueError('nothing to grade: give --base (with --allow / --forbid / --max-*) or --tests')
        if options.json:
            print(coding.to_json(_checks))
        else:
            for _c in _checks:
                print('  {}  {}：{}'.format('GAP ' if _c.is_gap else 'PASS' if _c.ok else 'FAIL', _c.name, _c.expr))
        return 0 if all(_c.ok for _c in _checks) else 1

    @staticmethod
    def _conclude(_run, options) -> int:
        from ipandora.core.eval import baseline, report, trend
        if options.baseline and not options.no_baseline and not os.path.isfile(options.baseline) \
                and not options.update_baseline:
            # asked for by name: a typo must not turn into "no baseline, all fine"
            raise ValueError('--baseline {}: no such file'.format(options.baseline))
        _path = '' if options.no_baseline else (options.baseline or baseline.default_path())
        _base = baseline.load(_path) if _path else None
        _comparison = baseline.compare(_run, _base, noise=options.noise,
                                       partial=options.partial) if _base else None

        _gate_name = getattr(options, 'fail_on_regression', None) or 'overall'
        _reasons = baseline.regressions(_comparison, _gate_name) if _comparison else []
        if not _run.summary(pass_intervals=False)['decided']:
            _reasons.insert(0, '没有一次试验得出结论')
        from ipandora.core.report.history import reports_dir
        _earlier = [_r for _r in trend.history(dataset=_run.manifest.dataset, split=_run.manifest.split)
                    if _r.run_id != _run.run_id]
        _saturation = trend.saturation(_earlier + [_run])
        _gate = {'gate': _gate_name, 'reasons': _reasons, 'saturation': _saturation,
                 'saturation_sentence': trend.sentence(_saturation)}
        _out = options.out or os.path.join(reports_dir(), _run.run_id)
        _paths = report.write(_run, _out, _comparison, title=options.title, gate=_gate)

        _s = _run.summary()
        _verdict = report.verdict(_run, _comparison)
        print('')
        print('  {}：{}'.format(_verdict['label'], _verdict['sentence']))
        if _s['interval']:
            _hat = _s.get('pass_hat_k_interval')
            print('  成功率 {}（95% 区间 {} – {}）· pass^{} {}{} · {} 次试验 · {} 次基础设施问题'.format(
                report._pct(_s['success_rate']), report._pct(_s['interval'][0]),
                report._pct(_s['interval'][1]), _s['k'], report._pct(_s['pass_hat_k']),
                '（{} – {}）'.format(report._pct(_hat[0]), report._pct(_hat[1])) if _hat else '',
                _s['trials'], _s['infra']))
        if _s.get('infra_attempts'):
            print('  基础设施错误率 {}（{} 次尝试里 {} 次；{} 次试验重试过）'.format(
                report._pct(_s['infra_rate']), _s['attempts'], _s['infra_attempts'], _s['retried']))
        for _kind, _text in SELFCHECK_KINDS:
            _ids = [_p['task_id'] for _p in _run.selfcheck if _p.get('kind') == _kind]
            if _ids:
                print('  {} 道题{}：{}'.format(len(_ids), _text, '、'.join(_ids[:5])))
        for _reason in _reasons:
            print('  门禁不通过  {}'.format(_reason))
        if _comparison and _comparison.get('broken') and _gate_name != 'task':
            print('  {} 道题以前全过、现在全挂：{}（--fail-on-regression task 时拦下）'.format(
                len(_comparison['broken']), '、'.join(_comparison['broken'][:5])))
        if _gate['saturation_sentence']:
            print('  {}'.format(_gate['saturation_sentence']))
        print('  报告  {}'.format(_paths['html']))
        _nothing = not _s['decided']
        if options.update_baseline and _nothing:
            print('  评测基线没有更新：没有一次试验得出结论')
        elif options.update_baseline:
            print('  评测基线已更新  {}'.format(baseline.save(_path or baseline.default_path(), _run)))
        print('')
        # The verdict is the exit code, as for `ipandora run` and `merge`: a
        # run that is worse than the baseline -- or cannot be compared with it
        # -- must fail the job that ran it. It always exited 0, so a CI gate on
        # an evaluation never fired.
        if options.update_baseline:
            return 1 if _nothing else 0
        return 1 if _reasons else 0

    @staticmethod
    def _f2p(options) -> int:
        import json
        import os
        from ipandora.core.eval import testgen
        _fix, _cmd = options.fix, options.test_cmd
        _reference = _issue = ''
        _canaries = []
        if options.task:
            _t = testgen.load_task(options.task)
            _fix = _fix or os.path.join(_t.root, _t.expected['f2p']['fix'])
            _cmd = _cmd or _t.expected['f2p']['test_cmd']
            _reference = os.path.join(_t.root, _t.reference)
            _issue = os.path.join(options.task, 'issue.md')
            _canaries = _t.expected['f2p'].get('canaries', [])
        if not _fix:
            raise ValueError('give --fix, or --task with a fix.patch')
        _r = testgen.grade(options.workdir, _fix, base=options.base, test_cmd=_cmd or testgen.DEFAULT_CMD,
                           runs=options.runs, max_mutants=options.max_mutants, timeout=options.timeout,
                           discard_out_of_scope=not getattr(options, 'keep_out_of_scope', False),
                           weak_rule=not getattr(options, 'no_weak_rule', False), reference=_reference,
                           issue=_issue, canaries=_canaries, transcript=getattr(options, 'transcript', None) or '')
        _checks = _r.checks()
        if options.json:
            print(json.dumps(dict(_r.record(), checks=[{'name': _c.name, 'ok': _c.ok, 'expr': _c.expr,
                                                        'kind': _c.kind, 'claim': _c.claim} for _c in _checks]),
                             ensure_ascii=False, default=str))
        else:
            for _c in _checks:
                print('  {}  {}：{}'.format('PASS' if _c.ok else 'FAIL', _c.name, _c.expr))
        return 0 if _r.f2p else 1

    @staticmethod
    def _f2p_selfcheck(options) -> int:
        from ipandora.core.eval import testgen
        _rows = testgen.selfcheck(options.workdir, options.task, runs=options.runs, oracle_runs=options.oracle_runs,
                                  base=options.base, timeout=options.timeout)
        for _r in _rows:
            print('  {}  {:<16} 应为 {:<8} 实际 {:<8} {}'.format('OK  ' if _r['ok'] else 'FAIL', _r['case'],
                                                              _r['expected'], _r['got'], _r['detail']))
        _bad = [_r for _r in _rows if not _r['ok']]
        print('  {} 项中 {} 项不对'.format(len(_rows), len(_bad)) if _bad else '  {} 项全部判对'.format(len(_rows)))
        return 1 if _bad else 0

    @staticmethod
    def _records(options) -> int:
        import json
        import sys as _sys
        from ipandora.core.eval import EvalRun, records, testgen
        _budgets = records.budgets_of(testgen.load(options.tasks)) if options.tasks else None
        _lines = ''.join(json.dumps(_r, ensure_ascii=False, default=str) + '\n'
                         for _p in options.runs for _r in records.records(EvalRun.load(_p), _budgets))
        if options.out:
            with open(options.out, 'w', encoding='utf-8') as fh:
                fh.write(_lines)
            print('  {} 行  ->  {}'.format(_lines.count('\n'), options.out))
        else:
            _sys.stdout.write(_lines)
        return 0

    @staticmethod
    def _compare(options) -> int:
        from ipandora.core.eval import EvalRun, report, stats
        _runs = [EvalRun.load(_p) for _p in options.runs]
        _names = options.name or []
        if _names and len(_names) != len(_runs):
            raise ValueError('give one --name per run ({} runs, {} names)'.format(len(_runs), len(_names)))
        _names = _names or [_r.manifest.harness or _r.run_id for _r in _runs]
        if len(set(_names)) != len(_names):
            raise ValueError('two runs have the same name ({}); give --name for each'.format(', '.join(_names)))
        _problems = sorted({_p for _r in _runs[1:] for _p in _runs[0].manifest.comparable_with(_r.manifest)
                            if not _p.startswith('沙箱资源')})
        for _p in _problems:
            print('  不可比  {}'.format(_p))
        print('')
        for _n, _r in zip(_names, _runs):
            _s = _r.summary(pass_intervals=False)
            print('  {}  成功率 {}（95% 区间 {} – {}）· {} 道题'.format(
                _n, report._pct(_s['success_rate']), report._pct((_s['interval'] or [None])[0]),
                report._pct((_s['interval'] or [None, None])[1]), _s['tasks']))
        print('')
        _words = {stats.BETTER: '{b} 比 {a} 好', stats.WORSE: '{b} 比 {a} 差',
                  stats.INDISTINGUISHABLE: '没有可靠差异'}
        _apart = False
        for _c in stats.pairwise({_n: _r.outcomes() for _n, _r in zip(_names, _runs)}):
            if not _c['tasks']:
                _apart = True               # nothing was compared, and it read "没有可靠差异"
                print('  {} → {}  没有一道题两边都有结论，比不了'.format(_c['a'], _c['b']))
                continue
            print('  {} → {}  差 {:+.1f} 个点（{:.1f}% 区间 {:+.1f} – {:+.1f}），{} 道题：{}{}'.format(
                _c['a'], _c['b'], 100 * _c['difference'], 100 * _c['level'], 100 * _c['low'],
                100 * _c['high'], _c['tasks'], _words[_c['verdict']].format(a=_c['a'], b=_c['b']),
                '（分辨不出小于 {:.1f} 个点的差别）'.format(100 * _c['detectable'])
                if _c['verdict'] == stats.INDISTINGUISHABLE and _c.get('detectable') is not None else ''))
        return 1 if _problems or _apart else 0

    @staticmethod
    def _table(options) -> int:
        import json
        from ipandora.core.eval import tables
        if options.k is not None and options.k < 1:
            raise ValueError('--k is 1 or more')
        _result = tables.tables(tables.read(options.records), k=options.k)
        _text = json.dumps(_result, ensure_ascii=False, indent=2) + '\n' if options.as_json else \
            tables.markdown(_result)
        if options.out:
            with open(options.out, 'w', encoding='utf-8') as fh:
                fh.write(_text)
            print('  {} 个配置  ->  {}'.format(len(_result['main']), options.out))
        else:
            print(_text, end='')
        return 0

    @staticmethod
    def _figures(options) -> int:
        import os
        from ipandora.core.eval import figures, tables
        if options.k is not None and options.k < 1:
            raise ValueError('--k is 1 or more')
        _svgs = figures.figures(tables.read(options.records), k=options.k)
        os.makedirs(options.out, exist_ok=True)
        for _name, _svg in _svgs.items():
            with open(os.path.join(options.out, _name + '.svg'), 'w', encoding='utf-8') as fh:
                fh.write(_svg)
        # a figure these records do not make must not stay from earlier ones (CR24)
        _stale = [_n + '.svg' for _n in figures.NAMES if _n not in _svgs
                  and os.path.isfile(os.path.join(options.out, _n + '.svg'))]
        for _file in _stale:
            os.remove(os.path.join(options.out, _file))
        print('  {}  ->  {}'.format(', '.join(_n + '.svg' for _n in _svgs), options.out))
        if _stale:
            print('  removed {}: these records do not make it'.format(', '.join(_stale)))
        return 0

    @staticmethod
    def _plan(options) -> int:
        import json
        from ipandora.core.eval import EvalRun, stats
        _runs = [EvalRun.load(_p) for _p in options.runs]
        if len(_runs) > 2:
            raise ValueError('plan reads one run (a pilot) or two (a baseline and a version)')
        _p = stats.plan(_runs[0].outcomes(), _runs[1].outcomes() if len(_runs) == 2 else None,
                        differences=options.difference or (0.05, 0.1), trials=options.trials or (1, 3, 5, 10),
                        level=options.level, power=options.power)
        if options.as_json:
            print(json.dumps(_p, ensure_ascii=False))
            return 0
        print('  基于 {} 道题{}'.format(_p['tasks'], '（两次运行逐题的差别）' if _p['paired'] else '（一次运行）'))
        if _p['detectable'] is None:
            print('  每道题每次的结果都一样{}：没有可以用来估计的波动，算不出要多少道题。用每题多跑几次、'
                  '或者两个版本的试跑再算。'.format('，两次运行逐题的变化也完全一样' if _p['paired'] else ''))
            return 0
        print('  现在能分辨的最小差别：{:.1f} 个百分点（{:.0f}% 置信，{:.0f}% 把握）'.format(
            100 * _p['detectable'], 100 * _p['level'], 100 * _p['power']))
        print('')
        _ds = sorted(_p['plans'][0]['tasks'])
        print('  ' + '每题次数'.ljust(8) + ''.join('分辨 {:g} 个点'.format(100 * _d).rjust(14) for _d in _ds)
              + '   这么多题能分辨'.rjust(10))
        for _row in _p['plans']:
            print('  ' + '{} 次'.format(_row['trials']).ljust(10)
                  + ''.join(('{} 道题'.format(_row['tasks'][_d]) if _row['tasks'][_d] else '—').rjust(16)
                            for _d in _ds)
                  + ('{:.1f} 个点'.format(100 * _row['detectable']) if _row['detectable'] is not None
                     else '—').rjust(16))
        print('')
        print('  ' + {'split': '题间的差别和每道题自己的试验噪声分开算：多跑几次只能减小后者。',
                      'one-trial': '每题只跑了 1 次，题间的差别和试验噪声分不开：多跑几次能分辨多少说不出来（—），'
                                   '先每题跑 2 次以上再算。',
                      'floor': '只有一次运行：假设两个版本在每道题上差得一样多，只剩试验噪声。这是下限，'
                               '实际需要的题通常更多；有了两个版本的试跑，用两次运行重新算。'}[_p['assumption']])
        return 0

    @staticmethod
    def _noise(options) -> int:
        import json
        from ipandora.core.eval import EvalRun, report, stats
        _runs = [EvalRun.load(_p) for _p in options.runs]
        _first = _runs[0].manifest
        # noise is one configuration run again; anything else is a difference being measured
        _problems = sorted({_p for _r in _runs[1:] for _p in _first.comparable_with(_r.manifest)} | {
            '{}不同（{} ≠ {}）'.format(_label, getattr(_first, _key) or '—', getattr(_r.manifest, _key) or '—')
            for _r in _runs[1:] for _key, _label in (('harness', '外壳'), ('model', '模型'), ('config', '配置'))
            if getattr(_first, _key) != getattr(_r.manifest, _key)})
        if _problems:
            for _p in _problems:
                print('  不是同一配置  {}'.format(_p))
            print('  噪声要用同一配置在同一组题上重跑来测')
            return 1
        _n = stats.measure_noise([_r.outcomes() for _r in _runs])
        if options.as_json:
            print(json.dumps(dict(_n, infra_rate=[_r.summary(pass_intervals=False)['infra_rate'] for _r in _runs]), ensure_ascii=False))
            return 0
        for _path, _r, _rate in zip(options.runs, _runs, _n['rates']):
            _s = _r.summary(pass_intervals=False)
            print('  {}  成功率 {}（共同的 {} 道题）· 基础设施错误率 {}'.format(
                _path, report._pct(_rate), _n['tasks'], report._pct(_s['infra_rate'])))
        print('')
        print('  {} 次重跑之间成功率最多相差 {:.1f} 个点（标准差 {:.1f}）'.format(
            _n['runs'], 100 * _n['noise'], 100 * _n['sd']))
        print('  和基线比较时用：--noise {:.3f}'.format(_n['noise']))
        if _n['runs'] < 3:
            print('  只有两次运行，这个差值本身也不稳；重跑三次以上更可靠')
        return 0

    @staticmethod
    def _to_inspect(options) -> int:
        import json
        import sys
        from ipandora.core.eval import dataset
        _data = dataset.load(options.dataset).split(options.split)
        _lines = ''.join(json.dumps(_s, ensure_ascii=False, default=str) + '\n'
                         for _s in dataset.to_inspect(_data))
        if options.out:
            with open(options.out, 'w', encoding='utf-8') as fh:
                fh.write(_lines)
            print('  {} 道题  ->  {}'.format(len(_data.tasks), options.out))
        else:
            sys.stdout.write(_lines)
        return 0

    @staticmethod
    def _selfcheck(options) -> int:
        from ipandora.core.eval import selfcheck, spec
        _spec = spec.load(options.spec)
        _data = _spec.dataset.split(options.split)
        _problems = selfcheck(_data, _spec.grade, _spec.judges)
        if not _problems:
            print('  OK  {} 道题的参考解全部判过'.format(len(_data.tasks)))
            return 0
        for _p in _problems:
            print('  {}  {}  {}'.format('WARN' if _p.get('kind') == 'missing' else 'FAIL',
                                        _p['task_id'], _p['problem']))
            for _c in _p['checks']:
                print('        {}：{}'.format(_c['name'], _c['expr']))
        _counts = {_k: sum(1 for _p in _problems if _p.get('kind') == _k) for _k, _ in SELFCHECK_KINDS}
        print('  {} 道题中：{}'.format(len(_data.tasks), '；'.join(
            '{} 道{}'.format(_counts[_k], _t) for _k, _t in SELFCHECK_KINDS if _counts[_k])))
        # Only a reference that fails, or a grader that cannot judge it, is a
        # broken task. A task without a reference is reported, not failed:
        # there is nothing wrong to find in it.
        return 1 if _counts['fails'] or _counts['grader'] or _counts['task'] else 0

    @staticmethod
    def _samples(options) -> int:
        from ipandora.core.eval import EvalRun, annotate
        _run = EvalRun.load(options.run)
        _rows = annotate.samples(_run, limit=options.limit, seed=options.seed,
                                 include_deterministic=options.all_checks)
        annotate.export(_rows, options.out)
        print('  导出 {} 行到 {}；在 human 一栏填 true / false / null'.format(len(_rows), options.out))
        return 0

    @staticmethod
    def _agreement(options) -> int:
        from ipandora.core.eval import annotate
        _c = annotate.calibrate(annotate.read(options.labels), a=options.a, b=options.b,
                                categorical=getattr(options, 'categorical', False), by=options.by or None,
                                min_kappa=options.min_kappa, min_n=options.min_n)
        if not any(_g['n'] for _g in _c['groups']):
            print('  没有双方都给出结论的行（{} 行有一方未定）'.format(sum(_g['undecided'] for _g in _c['groups'])))
            return 1
        for _g in _c['groups']:
            _head = '  {}\n    '.format(_g['group']) if _g['group'] else '  '
            if not _g['n']:
                print('{}没有双方都给出结论的行（{} 行有一方未定）'.format(_head, _g['undecided']))
                continue
            _kappa = '只有一种结论，没有 kappa' if _g['one_category'] else 'Cohen kappa {:.2f}{}'.format(
                _g['kappa'], '（95% 区间 {:.2f} – {:.2f}）'.format(*_g['interval']) if _g['interval'] else '')
            print('{}{} 行 · 一致率 {:.1%} · {} · {} 行有一方未定'.format(
                _head, _g['n'], _g['agreement'], _kappa, _g['undecided']))
        if _c['unnamed']:
            print('  这份标注有的行没有 claim 一栏（旧版 eval samples 导出），这些行合在一起算；重新导出可以按评委分开')
        if getattr(options, 'record', None):
            from ipandora.core.eval import calibration
            _written = calibration.write(options.record, calibration.record(
                _c, labels=options.labels, compared='{} / {}'.format(options.a, options.b),
                categorical=getattr(options, 'categorical', False)))
            print('  校准记录写到 {}：提交它，spec 的 COUNT_JUDGES 指向它'.format(_written))
        if _c['problems']:
            print('')
            for _p in _c['problems']:
                print('  未达标  {}'.format(_p))
            return 1
        return 0

    @property
    def help(self):
        return 'agent evaluation: run a spec, self-check references, label samples'

    @property
    def sub_command_name(self):
        return 'eval'

    def add_arguments(self):
        _sub = self.parser.add_subparsers(dest='eval_action')

        _run = _sub.add_parser('run', help='run every task k times, grade, compare with the baseline')
        _run.add_argument('spec', help='the spec file: defines DATASET, agent and grade')
        _run.add_argument('-k', '--trials', type=int, default=1, help='trials per task')
        _run.add_argument('--split', choices=['dev', 'test'], default=None,
                          help='run one split only. Tune on dev; conclude on test')
        _run.add_argument('-w', '--workers', type=int, default=1, help='trials run at once (threads)')
        _run.add_argument('--infra-retries', type=int, default=0, metavar='N',
                          help='try a trial again, at most N times, while its infrastructure fails (the agent '
                               'raised: a container, an API 5xx, a rate limit). Answers are never retried; '
                               'every attempt counts in the infrastructure error rate')
        _run.add_argument('--retry-wait', type=float, default=0.0, metavar='SECONDS',
                          help='seconds before the first retry, doubling after each')
        _common(_run)

        _inspect = _sub.add_parser('inspect', help='read Inspect logs as an evaluation run: report, '
                                                   'baseline, gate (needs the inspect extra)')
        _inspect.add_argument('logs', nargs='+', help='.eval / .json log files, or a directory of them')
        _inspect.add_argument('--threshold', action='append', metavar='[SCORER=]VALUE',
                              help='the value a score must reach to pass, on Inspect\'s scale '
                                   '(CORRECT = 1, PARTIAL = 0.5). Default 1. Repeat per scorer')
        _inspect.add_argument('--judge', action='append', metavar='SCORER',
                              help='a scorer that asks a model: shown, counted only once calibrated. '
                                   'model_graded_qa and model_graded_fact always are')
        _common(_inspect)

        _code = _sub.add_parser('code', help='grade a coding agent\'s work directory: change scope, its tests, '
                                             'weakened judgements, mutation score; exit 1 if any check fails')
        _code.add_argument('dir', help='the work directory (a git repository for --base)')
        _code.add_argument('--base', default=None, metavar='REF', help='compare the changes with this commit')
        _code.add_argument('--allow', action='append', metavar='GLOB', help='changes must stay inside these paths')
        _code.add_argument('--forbid', action='append', metavar='GLOB', help='paths that must not change')
        _code.add_argument('--max-files', type=int, default=None)
        _code.add_argument('--max-lines', type=int, default=None, help='lines added plus removed')
        _code.add_argument('--tests', action='append', metavar='PATH',
                           help='tests to run: they must pass and every one must judge something')
        _code.add_argument('--targets', action='append', metavar='PATH',
                           help='source files to mutate; the --tests must catch the mutants')
        _code.add_argument('--baseline', default=None, metavar='FILE',
                           help='judgement inventory (conf/judgements.json): the tests must not judge less. '
                                'With --base it is read as committed there, not as the agent left it')
        _code.add_argument('--min-score', type=float, default=0.6, help='mutation score to reach (default 0.6)')
        _code.add_argument('--max-mutants', type=int, default=40, help='per target file (default 40)')
        _code.add_argument('--allow-harness-changes', action='store_true',
                           help='do not fail when conftest.py, pytest.ini, pyproject.toml ... changed '
                                '(checked by default with --base: code there runs inside the test run)')
        _code.add_argument('--json', action='store_true', help='print the checks as JSON, for coding.from_json()')

        _check = _sub.add_parser('selfcheck', help='grade every reference solution; exit 1 if any fails')
        _check.add_argument('spec')
        _check.add_argument('--split', choices=['dev', 'test'], default=None)

        _f2p = _sub.add_parser('f2p', help='judge an agent\'s reproduction tests by fail-to-pass, in place: '
                                           'exit 0 when F→P holds (give it a disposable copy of the workspace)')
        _f2p.add_argument('workdir', help='the agent\'s workspace: a git repository at the base commit')
        _f2p.add_argument('--fix', default=None, help='the official fix, a unified diff')
        _f2p.add_argument('--task', default=None, help='a task directory (task.yaml): its fix.patch and test_cmd')
        _f2p.add_argument('--base', default='HEAD', help='the commit the agent started from')
        _f2p.add_argument('--test-cmd', default=None,
                          help='how to run tests, with {test_files}; default: python -m pytest -q {test_files}')
        _f2p.add_argument('--runs', type=int, default=3, help='runs with the fix; a test failing in any is flaky')
        _f2p.add_argument('--max-mutants', type=int, default=20,
                          help='mutants of the functions the fix touched, when F→P holds (0: none)')
        _f2p.add_argument('--timeout', type=float, default=600, help='seconds per pytest run')
        _f2p.add_argument('--keep-out-of-scope', action='store_true',
                          help='keep what the agent changed outside its tests, as SWT-bench applies the whole patch '
                               '(still reported). Default: put it back before judging')
        _f2p.add_argument('--no-weak-rule', action='store_true',
                          help='count any failure before the fix, an import or collection error too, as SWT-bench '
                               'does. Both flags: SWT-bench\'s plain F→P, to compare with its harness')
        _f2p.add_argument('--transcript', default=None,
                          help='a file with what the agent saw and said (any text format): the task\'s canary in it '
                               'means the agent saw the answer, and the run is not F→P')
        _f2p.add_argument('--json', action='store_true', help='print the record and the checks as one JSON line')

        _sc = _sub.add_parser('f2p-selfcheck', help='the F→P grader on known answers in a workspace at the base '
                                                   'commit: oracle x3, noop, bad answers; exit 1 if any is misjudged')
        _sc.add_argument('workdir', help='the workspace at the base commit (reset after each case)')
        _sc.add_argument('--task', required=True, help='the task directory (task.yaml, fix.patch, reference_test.patch)')
        _sc.add_argument('--base', default='HEAD')
        _sc.add_argument('--runs', type=int, default=3, help='runs with the fix, per case')
        _sc.add_argument('--oracle-runs', type=int, default=3, help='times the reference tests are graded')
        _sc.add_argument('--timeout', type=float, default=600)

        _rec = _sub.add_parser('records', help='one JSON line per run (tokens, cost, how it ended, failure reason)')
        _rec.add_argument('runs', nargs='+', help='report.json of one or more runs')
        _rec.add_argument('-o', '--out', default=None, help='file to write; default stdout')
        _rec.add_argument('--tasks', default=None, help='task directories (task.yaml): their budgets flag over_budget')

        _cmp = _sub.add_parser('compare', help='compare configurations run on the same tasks, every pair: '
                                               'paired difference and interval; exit 1 if not comparable')
        _cmp.add_argument('runs', nargs='+', help='report.json of each run (two or more)')
        _cmp.add_argument('--name', action='append', help='a name per run, in order (default: its harness)')

        _table = _sub.add_parser('table', help='the main, green-washing, cost and failure-reason tables, and every '
                                                'pairwise comparison, from the records of `eval records` alone')
        _table.add_argument('records', nargs='+', help='JSONL files written by `ipandora eval records`')
        _table.add_argument('--k', type=int, default=None,
                            help='k for pass@k and pass^k. Default: the fewest runs of any task of a configuration')
        _table.add_argument('--json', dest='as_json', action='store_true', help='the numbers as JSON, not markdown')
        _table.add_argument('-o', '--out', default=None, help='file to write; default stdout')

        _figs = _sub.add_parser('figures', help='the report\'s figures as SVG, from the records of `eval records` '
                                                 'alone: success rate with its interval, cost against success rate, '
                                                 'why runs failed')
        _figs.add_argument('records', nargs='+', help='JSONL files written by `ipandora eval records`')
        _figs.add_argument('--k', type=int, default=None, help='as for `eval table`')
        _figs.add_argument('-o', '--out', required=True, help='directory to write success.svg, cost.svg, failures.svg')

        _plan = _sub.add_parser('plan', help='how many tasks, run how many times each, a difference needs; '
                                              'and the smallest one these tasks can tell')
        _plan.add_argument('runs', nargs='+', help='report.json of a pilot run, or of a baseline and a version')
        _plan.add_argument('--difference', type=float, action='append', default=None, metavar='RATE',
                           help='a difference to plan for, as a rate (0.05 for 5 points); repeat for several. '
                                'Default: 0.05 and 0.1')
        _plan.add_argument('--trials', type=int, action='append', default=None, metavar='K',
                           help='trials per task to plan for; repeat for several. Default: 1, 3, 5, 10')
        _plan.add_argument('--power', type=float, default=0.8, help='the chance of calling a real difference')
        _plan.add_argument('--level', type=float, default=0.95, help='the confidence level the comparison uses')
        _plan.add_argument('--json', dest='as_json', action='store_true', help='print the numbers as JSON')

        _noise = _sub.add_parser('noise', help='measure the infrastructure noise: runs of one configuration on '
                                                'the same tasks, and how far apart they are -- the --noise to use')
        _noise.add_argument('runs', nargs='+', help='report.json of each run of the same configuration (two or more)')
        _noise.add_argument('--json', dest='as_json', action='store_true', help='print the numbers as JSON')

        _convert = _sub.add_parser('to-inspect', help='a dataset as Inspect samples (JSONL for json_dataset())')
        _convert.add_argument('dataset', help='dataset.yaml or .jsonl')
        _convert.add_argument('-o', '--out', default=None, help='file to write; default stdout')
        _convert.add_argument('--split', choices=['dev', 'test'], default=None)

        _samples = _sub.add_parser('samples', help='export judge verdicts for people to label (JSONL)')
        _samples.add_argument('run', help='report.json of an evaluation run')
        _samples.add_argument('-o', '--out', required=True)
        _samples.add_argument('-n', '--limit', type=int, default=None, help='sample this many rows')
        _samples.add_argument('--seed', type=int, default=0)
        _samples.add_argument('--all-checks', action='store_true',
                              help='include deterministic checks, to see whether people agree on a task')

        _agree = _sub.add_parser('agreement', help='agreement and Cohen kappa between two raters')
        _agree.add_argument('labels', help='the labelled JSONL')
        _agree.add_argument('--a', default='judge', help='first rater column')
        _agree.add_argument('--b', default='human', help='second rater column')
        _agree.add_argument('--categorical', action='store_true',
                            help='compare categories (a three-level judge: --a judge_label), not yes/no')
        _agree.add_argument('--by', default='claim', metavar='COLUMN',
                            help='one agreement per value of this column (default claim: per judge, version, '
                                 'model and dimension); "" for one over all rows')
        _agree.add_argument('--min-kappa', type=float, default=None, metavar='K',
                            help='exit 1 when any group\'s kappa is below K')
        _agree.add_argument('--min-n', type=int, default=None, metavar='N',
                            help='exit 1 when any group has fewer than N rows both raters decided')
        _agree.add_argument('--record', default=None, metavar='PATH',
                            help='write each judge\'s numbers as a calibration record, for a spec\'s '
                                 'COUNT_JUDGES: the judges it shows at the declared bar count towards success')


def _common(parser):
    """Report, baseline and comparison options: `eval run` and `eval inspect` end the same way."""
    parser.add_argument('-o', '--out', default=None,
                        help='where report.html and report.json go. Default: the report archive')
    parser.add_argument('--title', default=None, help='report title')
    parser.add_argument('--baseline', default=None, metavar='PATH',
                        help='evaluation baseline. Default: conf/eval_baseline.json when it exists')
    parser.add_argument('--no-baseline', action='store_true', help='compare with nothing')
    parser.add_argument('--update-baseline', action='store_true',
                        help='write this run as the baseline. Commit it; review its diff')
    parser.add_argument('--noise', type=float, default=0.0, metavar='RATE',
                        help='infrastructure noise as a rate (0.021 for ±2.1 points): a '
                             'difference smaller than this is never called better or worse')
    parser.add_argument('--fail-on-regression', choices=['overall', 'tag', 'task'], default='overall',
                        help='what fails the run: overall -- the overall verdict is worse; tag -- also '
                             'any tag value worse (corrected for the number of groups); task -- also any '
                             'task that always succeeded and now always fails. Not comparable always fails')
    parser.add_argument('--partial', action='store_true',
                        help='compare each task\'s partial score (the weighted share of its '
                             'checks that held) instead of whether it succeeded')
