#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Look for tests that pass or fail depending on what ran before them, or on
what ran beside them.

A suite that is green once proves nothing about the second run. Two kinds of
test pass by luck: one that leans on state an earlier test left (a module
cache, an environment variable, a file), and one that races -- a consumer
that subscribes before its topic exists, a pool that reads the outer run's
worker count. CR26 found three of them this way after one failed in CI.

    python scripts/flakes.py                       # 2 shuffled rounds + 1 round on 4 workers
    python scripts/flakes.py --shuffled 3 --parallel 2 --workers 8
    python scripts/flakes.py test/testkafka --shuffled 5 --parallel 0
    python scripts/flakes.py --seed 11             # one shuffled round, the order of an earlier run

A shuffled round runs the files in a random order and the tests within each
file in a random order, with a seed printed so it can be run again. A
parallel round runs on pytest-xdist workers (the `parallel` extra). The run
is the full suite by default and takes as long as one full run per round;
it changes nothing in the repository.

Prints each round's result and what pytest printed of each failure (a
failure that only shows under load cannot be brought back by a seed) and, at
the end, every test that failed in some round, with the rounds it failed in. Exit status 1 when any test failed.
Not a CI gate: run it before merging a change to fixtures, shared state,
concurrency or anything that talks to a service.
"""
import argparse
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PLUGIN = '''\
"""Written by scripts/flakes.py: shuffle files, then the tests in each, by IPANDORA_FLAKES_SEED."""
import os
import random


def pytest_collection_modifyitems(session, config, items):
    _seed = os.environ.get('IPANDORA_FLAKES_SEED')
    if not _seed:
        return
    _rng = random.Random(int(_seed))
    _by_file = {}
    for _item in items:
        _by_file.setdefault(_item.nodeid.split('::')[0], []).append(_item)
    _files = list(_by_file)
    _rng.shuffle(_files)
    _out = []
    for _f in _files:
        _rng.shuffle(_by_file[_f])
        _out.extend(_by_file[_f])
    items[:] = _out
'''

# the whole node id, up to pytest's " - <message>": a parametrised id may hold spaces ("[5 passed, 1 failed]")
_FAILED = re.compile(r'^(?:FAILED|ERROR) (.+?)(?: - .*)?$', re.MULTILINE)
# any count first: a round that only skipped says "3 skipped in 0.1s"
_SUMMARY = re.compile(r'^=*\s*(\d+ \w+.*?) in [\d.]+s', re.MULTILINE)
# what pytest printed of each failure: a failure under load cannot be brought back by a seed, so it is kept here
_DETAILS = re.compile(r'^=+ (?:FAILURES|ERRORS) =+$.*?(?=^=+ short test summary info =+$)', re.MULTILINE | re.DOTALL)
# one test's part of it starts "____ test_x[1] ____"; a round where everything failed is not printed whole
_ONE = re.compile(r'^_{3,} .+ _{3,}$', re.MULTILINE)
DETAILED = 10


def _split(details):
    """pytest's FAILURES or ERRORS section, one part per test."""
    _starts = [_m.start() for _m in _ONE.finditer(details)]
    return [details[_a:_b] for _a, _b in zip(_starts, _starts[1:] + [len(details)])]


def _round(paths, label, env_extra, extra_args, plugin_dir):
    _env = dict(os.environ, **env_extra)
    _env['PYTHONPATH'] = os.pathsep.join([plugin_dir] + [_p for _p in os.environ.get('PYTHONPATH', '').split(
        os.pathsep) if _p])
    _cmd = [sys.executable, '-m', 'pytest', *paths, '-q', '-p', 'no:cacheprovider', '-p', 'ipandora_flakes',
            '-rfE', *extra_args]
    print('-- {}: {}'.format(label, ' '.join(_cmd[2:])), flush=True)
    # bandit B603: this interpreter running pytest with fixed arguments and the paths given; no shell
    _done = subprocess.run(_cmd, cwd=REPO, env=_env, capture_output=True, text=True)  # nosec B603
    _out = _done.stdout + _done.stderr
    _failed = sorted(set(_FAILED.findall(_out)))
    _summary = _SUMMARY.findall(_out)
    print('   {}'.format(_summary[-1] if _summary else 'pytest exited {} with no summary'.format(_done.returncode)))
    for _nodeid in _failed:
        print('   失败：{}'.format(_nodeid))
    _parts = [_p for _d in (_DETAILS.findall(_out) if _failed else ()) for _p in _split(_d)]
    for _part in _parts[:DETAILED]:
        print(_part.rstrip())
    if len(_parts) > DETAILED:
        print('   （另有 {} 个失败的详细输出没有打印）'.format(len(_parts) - DETAILED))
    if _done.returncode not in (0, 1) and not _failed:
        print(_out[-2000:])
        _failed = ['<pytest exited {}: {}>'.format(_done.returncode, label)]
    return _failed


def main(argv=None) -> int:
    _p = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    _p.add_argument('paths', nargs='*', default=['test/'], help='what to run (default: test/)')
    _p.add_argument('--shuffled', type=int, default=2, help='shuffled rounds (default 2)')
    _p.add_argument('--parallel', type=int, default=1, help='rounds on xdist workers (default 1)')
    _p.add_argument('--workers', type=int, default=4, help='workers in a parallel round (default 4)')
    _p.add_argument('--seed', type=int, help='run one shuffled round with this seed, and nothing else')
    _args = _p.parse_args(argv)
    if _args.shuffled < 0 or _args.parallel < 0 or _args.workers < 1:
        _p.error('rounds must be >= 0 and workers >= 1')
    _seeds = [_args.seed] if _args.seed is not None else [random.randrange(1, 10 ** 6)
                                                          for _ in range(_args.shuffled)]
    _parallel = 0 if _args.seed is not None else _args.parallel
    if _parallel:
        try:
            import xdist  # noqa: F401
        except ImportError:
            _p.error('a parallel round needs pytest-xdist: pip install -e ".[parallel]", or --parallel 0')
    _plugin_dir = tempfile.mkdtemp(prefix='ipandora-flakes-')
    _failures = {}
    try:
        with open(os.path.join(_plugin_dir, 'ipandora_flakes.py'), 'w', encoding='utf-8') as _f:
            _f.write(PLUGIN)
        for _seed in _seeds:
            _label = 'shuffled, seed {}'.format(_seed)
            for _nodeid in _round(_args.paths, _label, {'IPANDORA_FLAKES_SEED': str(_seed)}, [], _plugin_dir):
                _failures.setdefault(_nodeid, []).append(_label)
        for _i in range(_parallel):
            _label = 'parallel #{}, {} workers'.format(_i + 1, _args.workers)
            for _nodeid in _round(_args.paths, _label, {}, ['-n', str(_args.workers)], _plugin_dir):
                _failures.setdefault(_nodeid, []).append(_label)
    finally:
        shutil.rmtree(_plugin_dir, ignore_errors=True)
    _rounds = len(_seeds) + _parallel
    if not _failures:
        print('{} 轮都通过'.format(_rounds))
        return 0
    print('\n{} 个用例在 {} 轮里失败过：'.format(len(_failures), _rounds))
    for _nodeid, _where in sorted(_failures.items()):
        print('  {}  （{}）'.format(_nodeid, '；'.join(_where)))
    print('重现某一轮的顺序：python scripts/flakes.py <同样的路径> --seed <种子>')
    return 1


if __name__ == '__main__':
    sys.exit(main())
