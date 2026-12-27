#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Files a release writes, and the conclusions it draws from them, for the next
version to read (decision 33 §A2).

    python scripts/old_data.py --root <checkout of vX.Y.Z> --out test/testpackaging/old-vX.Y.Z

Everything is made by the checkout's own code, in a fresh interpreter on its
src/, from a small project and the agent example; nothing here comes from a
user. Two rounds on the test-run side:

1. the suite as first written: the run is stored (the raw run explain()
   reads) and archived (the report history --compare-with reads), and its
   judgements are accepted as the baseline;
2. the suite changed -- a case broken, one fixed, one judgement loosened and
   one dropped: run against the archive and the baseline with
   --fail-on-weakened, and again as two shards merged.

On the evaluation side: two runs of the agent example at 3 trials, the first
accepted as the evaluation baseline, then compared, recorded and tabled.

What the release concluded each time -- exit codes, the comparison, what got
weaker, the merged verdict, explain()'s failures, the evaluation verdicts and
tables -- is written to expected.json beside the files. test_old_data.py has
this tree do the same with the same files and compares.

    python scripts/old_data.py --root <checkout of vX.Y.Z> --project test/testpackaging/project-vX.Y.Z

A project as a user of that release has it (decision 35 §A6): `ipandora init
--layout full` by the release, its suite run with the core dependencies, its
judgements accepted, its report kept. test/testinstall/test_upgrade.py runs it with
the wheel of this tree.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap

WORK = 'old-data'
"""The directory everything is made in, under the system's temp directory: it appears in the files."""

SUITE_A = '''
    from ipandora.core.assertion import assert_all, that


    def test_stable():
        assert_all(that(1, 'one') == 1)


    def test_breaks():
        v = {breaks}
        assert_all(that(v, 'v') == 2)


    def test_recovers():
        v = {recovers}
        assert_all(that(v, 'v') == 1)


    def test_loosened():
        assert_all(that(5, 'limit') <= {limit})


    def test_always_fails():
        total = 1
        assert total == 2


    def test_signed_in():
        # the expected value carries a password: v1.13.0 kept it in the baseline as written,
        # later versions mask it, and must read the old baseline masked too (CR31)
        url = 'https://tester:not-a-real-password@shop.example/api'
        assert_all(that(url, 'url') == 'https://tester:not-a-real-password@shop.example/api')
'''

SUITE_B = '''
    import pytest

    from ipandora.core.assertion import assert_all, that


    def test_skips():
        pytest.skip('no data in this environment')


    @pytest.mark.parametrize('n', [1, 2])
    def test_param(n):
        assert_all(that(n, 'n') > 0)


    def test_dropped():
        {dropped}
'''

FIRST = {'breaks': 2, 'recovers': 0, 'limit': 5, 'dropped': "assert_all(that(1, 'x') == 1)"}
SECOND = {'breaks': 3, 'recovers': 1, 'limit': 10, 'dropped': 'x = 1'}


def write_suite(project: str, values) -> None:
    os.makedirs(os.path.join(project, 'tests'), exist_ok=True)
    for _name, _text in (('test_a.py', SUITE_A), ('test_b.py', SUITE_B)):
        with open(os.path.join(project, 'tests', _name), 'w', encoding='utf-8') as _f:
            _f.write(textwrap.dedent(_text).lstrip().format(**values))


def environment(work: str, src: str):
    """The code under test, and every place it writes, inside `work`: no user's home or config."""
    return dict(os.environ, PYTHONPATH=src, PYTHONHASHSEED='0', HOME=os.path.join(work, 'home'),
                IPANDORA_CONFIG_DIR=os.path.join(work, 'project', 'conf'),
                IPANDORA_RUNS_DIR=os.path.join(work, 'runs'), IPANDORA_REPORTS_DIR=os.path.join(work, 'reports'),
                PYTHONWARNINGS='ignore')


def cli(env, cwd, *args):
    """ipandora <args>: (exit code, stdout). An uncaught error is not a verdict."""
    _done = subprocess.run([sys.executable, '-c', 'import sys; from ipandora.run import command_line; '
                            'sys.argv[0] = "ipandora"; sys.exit(command_line())'] + list(args),
                           capture_output=True, text=True, env=env, cwd=cwd, timeout=600)
    if _done.returncode not in (0, 1) or 'Traceback (most recent call last)' in _done.stderr:
        raise RuntimeError('ipandora {} -> {}\n{}'.format(' '.join(args), _done.returncode, _done.stderr[-3000:]))
    return _done.returncode, _done.stdout


def python(env, cwd, code: str):
    """The JSON a snippet prints, run on the code under test."""
    _done = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, env=env, cwd=cwd,
                           timeout=600)
    if _done.returncode:
        raise RuntimeError(_done.stderr[-3000:])
    return json.loads(_done.stdout)


def _load(path):
    with open(path, encoding='utf-8') as _f:
        return json.load(_f)


def latest_report(reports: str) -> str:
    """The report.json the archive wrote last."""
    _found = sorted((os.path.getmtime(_p), _p) for _p in
                    (os.path.join(_d, 'report.json') for _d in
                     (os.path.join(reports, _n) for _n in os.listdir(reports)))
                    if os.path.isfile(_p))
    return _found[-1][1]


def conclusions(report) -> dict:
    """
    What a test run's report concluded: the verdict and why, the cases, the
    comparison with the earlier run and with the baseline, what got weaker.
    Not the wording: a later version may say the same thing in other words.
    """
    _verdict = report.get('verdict') or {}
    _run = report.get('against_run') or {}
    return {
        'verdict': {'status': _verdict.get('status'), 'releasable': _verdict.get('releasable'),
                    'reasons': {_r['kind']: {'count': _r.get('count'), 'blames': _r.get('blames_system_under_test')}
                                for _r in _verdict.get('reasons', [])}},
        # what triage blamed each case that did not pass on: a later version may blame better (CR29),
        # and then the upgrade guide says so
        'triage': {_c['nodeid']: _c.get('category') for _c in report.get('cases', []) if _c['status'] != 'PASS'},
        'ok': report.get('ok'),
        'totals': report.get('totals'),
        'cases': sorted((_c['nodeid'], _c['status']) for _c in report.get('cases', [])),
        'against_run': {_k: sorted(_run.get(_k) or []) for _k in ('newly_failing', 'still_failing', 'recovered')}
        if _run else {},
        'against_run_id': _run.get('run_id'),
        'against_baseline': {_k: sorted(_v) for _k, _v in (report.get('against_baseline') or {}).items()},
        'judgement_changes': sorted((_c['kind'], _c['nodeid'], _c.get('before', ''), _c.get('after', ''),
                                     bool(_c.get('weakening'))) for _c in report.get('judgement_changes', [])),
        'weakened': report.get('weakened'),
        'gate_weakened': report.get('gate_weakened'),
    }


def conclusions_of_a_run(report_path: str) -> dict:
    return conclusions(_load(report_path))


def eval_conclusions(report_path: str, code: int) -> dict:
    """What `eval run --baseline` concluded: the verdict against the baseline, the gate, the exit code."""
    _r = _load(report_path)
    return {'exit': code, 'verdict': (_r.get('verdict') or {}).get('status'),
            'comparison': {_k: (_r.get('comparison') or {}).get(_k) for _k in ('verdict', 'tasks', 'test')},
            'gate_reasons': (_r.get('gate') or {}).get('reasons')}


def make(root: str, out: str) -> dict:
    _work = os.path.join(tempfile.gettempdir(), WORK)
    shutil.rmtree(_work, ignore_errors=True)
    # the release's code and example copied in: a traceback in a stored run names this path, not the checkout's
    _src = os.path.join(_work, 'src')
    shutil.copytree(os.path.join(os.path.abspath(root), 'src'), _src,
                    ignore=shutil.ignore_patterns('__pycache__', '*.egg-info'))
    shutil.copytree(os.path.join(os.path.abspath(root), 'examples', 'agent'), os.path.join(_work, 'agent'),
                    ignore=shutil.ignore_patterns('__pycache__'))
    _project = os.path.join(_work, 'project')
    os.makedirs(os.path.join(_project, 'conf'))
    with open(os.path.join(_project, 'pytest.ini'), 'w', encoding='utf-8') as _f:
        _f.write('[pytest]\n')
    _env = environment(_work, _src)
    _baseline = os.path.join(_project, 'conf', 'judgements.json')
    _expected = {'release': python(_env, _project, 'import json; from ipandora.version import get_latest_version; print(json.dumps(get_latest_version()))')}

    # -- the test-run side --
    write_suite(_project, FIRST)
    _code, _ = cli(_env, _project, 'run', 'tests', '--update-baseline', '--junit-xml',
                   os.path.join(_work, 'junit.xml'), '--no-ai')
    _first = latest_report(os.path.join(_work, 'reports'))
    _stored = sorted(os.listdir(os.path.join(_work, 'runs')))
    _expected['first'] = dict(conclusions_of_a_run(_first), exit=_code,
                              run_id=_load(_first)['run_id'], stored=_stored)
    _expected['explain'] = python(_env, _project, textwrap.dedent('''
        import json
        from ipandora.core.runner import explain
        e = explain({run!r})
        print(json.dumps({{'summary': e['summary'], 'failures': sorted((f['nodeid'], f['outcome'])
                                                                        for f in e['failures'])}}))
        ''').format(run=_stored[0][:-len('.json')]))
    # keep what the second round must not touch: the archive and the store as the first run left them
    for _name in ('reports', 'runs'):
        shutil.copytree(os.path.join(_work, _name), os.path.join(_work, 'kept', _name))
    shutil.copy(_baseline, os.path.join(_work, 'kept', 'judgements.json'))

    write_suite(_project, SECOND)
    _code, _ = cli(_env, _project, 'run', 'tests', '--fail-on-weakened', '--no-store', '--no-ai')
    _expected['second'] = dict(conclusions_of_a_run(latest_report(os.path.join(_work, 'reports'))), exit=_code)
    for _shard in ('a', 'b'):
        cli(_env, _project, 'run', 'tests/test_{}.py'.format(_shard), '-d', os.path.join(_work, 'shard-' + _shard),
            '--no-archive', '--no-store', '--no-ai', '--no-baseline')
    _merged = os.path.join(_work, 'merged')
    _code, _ = cli(_env, _project, 'merge', os.path.join(_work, 'shard-a'), os.path.join(_work, 'shard-b'),
                   '-o', _merged, '--baseline', os.path.join(_work, 'kept', 'judgements.json'),
                   '--compare-with', _first, '--fail-on-weakened')
    _expected['merged'] = dict(conclusions_of_a_run(os.path.join(_merged, 'report.json')), exit=_code)

    # -- the evaluation side --
    _spec = os.path.join(_work, 'agent', 'spec.py')
    _eval_base = os.path.join(_work, 'eval_baseline.json')
    _runs = []
    for _i, _extra in enumerate((['--update-baseline'], [])):
        _dir = os.path.join(_work, 'eval-{}'.format(_i + 1))
        _code, _ = cli(_env, _project, 'eval', 'run', _spec, '-k', '3', '-o', _dir, '--baseline', _eval_base,
                       *_extra)
        _runs.append(os.path.join(_dir, 'report.json'))
        _expected['eval-{}'.format(_i + 1)] = dict(exit=_code, **python(_env, _project, textwrap.dedent('''
            import json
            from ipandora.core.eval import EvalRun
            r = EvalRun.load({path!r})
            s = r.summary()
            print(json.dumps({{'success_rate': s['success_rate'], 'tasks': s['tasks'],
                              'outcomes': r.outcomes()}}))
            ''').format(path=_runs[-1])))
    _expected['eval-run'] = eval_conclusions(_runs[1], _expected['eval-2']['exit'])
    _expected['eval-against-baseline'] = python(_env, _project, textwrap.dedent('''
        import json
        from ipandora.core.eval import EvalRun, baseline
        c = baseline.compare(EvalRun.load({run!r}), baseline.load({base!r}))
        print(json.dumps({{'verdict': c['verdict'], 'tasks': c['tasks'], 'test': c['test'],
                          'by_tag': sorted((t['tag'], t['value'], t['verdict']) for t in c.get('by_tag', []))}}))
        ''').format(run=_runs[1], base=_eval_base))
    _code, _text = cli(_env, _project, 'eval', 'compare', *_runs, '--name', 'one', '--name', 'two')
    _expected['eval-compare'] = {'exit': _code, 'text': _text}
    _records = os.path.join(_work, 'records.jsonl')
    cli(_env, _project, 'eval', 'records', *_runs, '-o', _records)
    _code, _text = cli(_env, _project, 'eval', 'table', _records, '--json')
    _expected['eval-table'] = json.loads(_text)

    # -- what is kept --
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    shutil.copytree(os.path.join(_project, 'tests'), os.path.join(out, 'tests'))
    shutil.copy(os.path.join(_project, 'pytest.ini'), out)
    for _name in ('reports', 'runs'):
        shutil.copytree(os.path.join(_work, 'kept', _name), os.path.join(out, _name))
    shutil.copy(os.path.join(_work, 'kept', 'judgements.json'), out)
    for _name in ('shard-a', 'shard-b'):
        os.makedirs(os.path.join(out, _name))
        shutil.copy(os.path.join(_work, _name, 'report.json'), os.path.join(out, _name))
    shutil.copy(os.path.join(_work, 'junit.xml'), out)
    for _i in (1, 2):
        os.makedirs(os.path.join(out, 'eval-{}'.format(_i)))
        shutil.copy(_runs[_i - 1], os.path.join(out, 'eval-{}'.format(_i)))
    shutil.copy(_eval_base, out)
    # the example as the release had it: a spec a user wrote against that release, run again after upgrading
    shutil.copytree(os.path.join(_work, 'agent'), os.path.join(out, 'agent'),
                    ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copy(_records, out)
    _expected['work'] = _work
    _expected['first_report'] = os.path.relpath(_first, _work)
    with open(os.path.join(out, 'expected.json'), 'w', encoding='utf-8') as _f:
        json.dump(_expected, _f, ensure_ascii=False, indent=1, sort_keys=True)
        _f.write('\n')
    return _expected


def make_project(root: str, out: str) -> dict:
    """The release's own layered project, run once and accepted; expected.json: what the run concluded."""
    _work = os.path.join(tempfile.gettempdir(), WORK)
    shutil.rmtree(_work, ignore_errors=True)
    os.makedirs(_work)
    _src = os.path.join(_work, 'src')
    shutil.copytree(os.path.join(os.path.abspath(root), 'src'), _src,
                    ignore=shutil.ignore_patterns('__pycache__', '*.egg-info'))
    _project, _env = os.path.join(_work, 'project'), environment(_work, _src)
    cli(_env, _work, 'init', 'project', '--layout', 'full')
    # tests/api alone: a page test needs a browser, and is skipped without the web extra
    _code, _ = cli(_env, _project, 'run', 'tests/api', '--update-baseline')
    _report = latest_report(_env['IPANDORA_REPORTS_DIR'])
    shutil.copy(_report, os.path.join(_project, 'report.json'))
    _expected = dict(conclusions_of_a_run(_report), exit=_code)
    with open(os.path.join(_project, 'expected.json'), 'w', encoding='utf-8') as _f:
        json.dump(_expected, _f, ensure_ascii=False, indent=1, sort_keys=True)
        _f.write('\n')
    shutil.rmtree(out, ignore_errors=True)
    # AGENTS.md is for who writes cases in such a project, not for who works on this repository
    shutil.copytree(_project, out, ignore=shutil.ignore_patterns('__pycache__', '.pytest_cache', 'AGENTS.md', '.github'))
    return _expected


def main(argv) -> int:
    _args = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    _args.add_argument('--root', required=True, help='a checkout of the release')
    _what = _args.add_mutually_exclusive_group(required=True)
    _what.add_argument('--out', help='the directory to write the files and conclusions to, replaced whole')
    _what.add_argument('--project', help='the directory to write a project to, replaced whole')
    _opts = _args.parse_args(argv)
    if _opts.project:
        make_project(_opts.root, _opts.project)
    else:
        make(_opts.root, _opts.out)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
