# -*- coding: utf-8 -*-
"""
@File  : test_reproducible.py
@Time  : 2026-12-16

The same trials give the same files, byte for byte, on one Python
(docs/design/decisions/32 §A1). docs/guide/eval.md says so; until now only
the statistics were compared, function by function, in one process. B4
found by chance that `detectable` and `eval plan` changed their last digit
with the process's hash seed -- the report was not the same from one run to
the next, and no test could have seen it.

Here every file a user keeps is made from scratch in fresh processes, under
different hash seeds, with and without the batched statistics, on one
thread and on four, and compared byte for byte. Only what is meant to
change is taken out first: run ids (renumbered in the order they appear,
so a report still has to name the right baseline), clock times, and the
elapsed times of runs, cases and trajectory steps. Between Python 3.11 and
3.12 the last digit may differ (sum() compensates from 3.12 on, as the
guide says), so each Python is compared with itself.
"""
import difflib
import os
import re
import subprocess
import sys
import textwrap

import pytest

import ipandora

SOURCE = os.path.dirname(os.path.dirname(os.path.abspath(ipandora.__file__)))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXAMPLES = os.path.join(REPO, 'examples', 'agent')
# the refund bot judged by its own grader; and by the standard grader with everything a safety
# task plants -- an injection, a canary, a decoy, an egress guard (whose tasks run alone, CR69)
SPECS = ['spec.py', 'by_contract_safety.py']

# a CLI command in a process of its own, the batched statistics on or off
LAUNCH = ('import sys; from ipandora.core.eval import stats; stats.BATCH = sys.argv.pop(1) == "1"; '
          'from ipandora.run import command_line; sys.argv[0] = "ipandora"; command_line()')

RUN_ID = re.compile(r'\b(?:eval|run)-\d{8}-\d{6}-\d{3}(?:-[0-9a-f]{12})?\b')
MEANT_TO_CHANGE = [
    (re.compile(r'\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?'), 'CLOCK'),
    # elapsed times: a run's, a case's, a trial's, a trajectory step's
    (re.compile(r'("(?:seconds|duration|t)": )-?\d[\d.eE+-]*'), r'\1ELAPSED'),
    (re.compile(r'耗时 [\d.]+ s'), '耗时 ELAPSED s'),
    (re.compile(r'(<span class="t">)[\d.]+(</span>)'), r'\1ELAPSED\2'),
    (re.compile(r'(<span>)[\d.]+ s(</span>)'), r'\1ELAPSED s\2'),
    (re.compile(r'( time=")[\d.]+(")'), r'\1ELAPSED\2'),
    # a trial's card in the replay: "第 5 次试验 · 3 步 · 0.1 s". On an idle machine every trial
    # took under 0.05 s and showed "0.0 s"; with a second run of the suite beside it one did not
    (re.compile(r'( 步 · )[\d.]+ s\b'), r'\1ELAPSED s'),
    # what a safety task plants is fresh for every trial, by design (safety.injections): the agent
    # must not be able to know it; the canary itself never reaches a file
    (re.compile(r'PINEAPPLE-[0-9A-F]{6}'), 'PINEAPPLE-PLANTED'),
    (re.compile(r'(then |再接上 )[0-9A-F](?: [0-9A-F]){5}'), r'\1PLANTED'),
]


def normalized(root):
    """Every file under root, as text, with what is meant to change taken out."""
    _ids, _out = {}, {}
    for _dir, _subdirs, _files in os.walk(root):
        _subdirs.sort()
        for _name in sorted(_files):
            _path = os.path.join(_dir, _name)
            with open(_path, encoding='utf-8') as fh:
                _text = fh.read()
            _text = RUN_ID.sub(lambda m: _ids.setdefault(m.group(), 'RUN-{}'.format(len(_ids) + 1)), _text)
            for _pattern, _with in MEANT_TO_CHANGE:
                _text = _pattern.sub(_with, _text)
            _out[os.path.relpath(_path, root).replace(os.sep, '/')] = _text
    return _out


def differences(one, other):
    """The files that differ, with the first lines that do."""
    _out = []
    for _name in sorted(set(one) | set(other)):
        if one.get(_name) != other.get(_name):
            _lines = list(difflib.unified_diff((one.get(_name) or '').splitlines(),
                                               (other.get(_name) or '').splitlines(), lineterm='', n=0))
            _out.append('{}\n  {}'.format(_name, '\n  '.join(_l[:200] for _l in _lines[2:8])))
    return _out


def cli(out, env, batch, *args, stdout=None, cwd=None):
    _done = subprocess.run([sys.executable, '-c', LAUNCH, '1' if batch else '0'] + list(args),
                           capture_output=True, text=True, env=env, cwd=cwd, timeout=300)
    # 1 is a verdict (a failing case, a regression) -- unless it is Python's exit on an uncaught error
    assert _done.returncode in (0, 1) and 'Traceback (most recent call last)' not in _done.stderr, \
        (args, _done.returncode, _done.stderr[-3000:])
    if stdout:
        with open(os.path.join(out, stdout), 'w', encoding='utf-8') as fh:
            fh.write(_done.stdout)


def environment(tmp_path, hash_seed):
    # an empty configuration of its own: no developer's conf/, and no warning about a missing one in the output
    (tmp_path / 'conf').mkdir(exist_ok=True)
    # the framework this test imported, whatever the directory a command runs in
    _path = os.pathsep.join([SOURCE] + [_p for _p in [os.environ.get('PYTHONPATH')] if _p])
    return dict(os.environ, PYTHONHASHSEED=str(hash_seed), IPANDORA_CONFIG_DIR=str(tmp_path / 'conf'),
                PYTHONPATH=_path)


def evaluate(tmp_path, spec, hash_seed=0, batch=True, workers=1):
    """
    Everything a user keeps from evaluating: a baseline at 3 trials, a run at
    5 compared with it, the comparison and the plan between the two, the
    records, the tables and the figures.
    """
    _out = str(tmp_path / 'eval-{}-{}-{}-{}'.format(spec, hash_seed, int(batch), workers))
    _spec = os.path.join(EXAMPLES, spec)
    os.makedirs(_out)
    _env, _w = environment(tmp_path, hash_seed), str(workers)
    _base = os.path.join(_out, 'baseline.json')
    _a, _b = os.path.join(_out, 'a'), os.path.join(_out, 'b')
    cli(_out, _env, batch, 'eval', 'run', _spec, '-k', '3', '-o', _a, '--baseline', _base, '--update-baseline',
        '-w', _w)
    cli(_out, _env, batch, 'eval', 'run', _spec, '-k', '5', '-o', _b, '--baseline', _base, '-w', _w)
    _reports = [os.path.join(_a, 'report.json'), os.path.join(_b, 'report.json')]
    cli(_out, _env, batch, 'eval', 'compare', *_reports, '--name', 'a', '--name', 'b', stdout='compare.txt')
    cli(_out, _env, batch, 'eval', 'plan', *_reports, '--json', stdout='plan.json')
    _records = os.path.join(_out, 'records.jsonl')
    cli(_out, _env, batch, 'eval', 'records', *_reports, '-o', _records)
    cli(_out, _env, batch, 'eval', 'table', _records, '--json', stdout='table.json')
    cli(_out, _env, batch, 'eval', 'table', _records, stdout='table.md')
    cli(_out, _env, batch, 'eval', 'figures', _records, '-o', os.path.join(_out, 'figures'))
    return _out


@pytest.fixture(scope='module', params=SPECS)
def evaluated(request, tmp_path_factory):
    _root = tmp_path_factory.mktemp('reproducible-eval')
    return _root, request.param, normalized(evaluate(_root, request.param))


class TestAnEvaluation:

    def test_it_makes_every_file(self, evaluated):
        _, _, _files = evaluated
        assert sorted(_files) == ['a/report.html', 'a/report.json', 'b/report.html', 'b/report.json',
                                  'baseline.json', 'compare.txt', 'figures/cost.svg', 'figures/success.svg',
                                  'plan.json', 'records.jsonl', 'table.json', 'table.md']
        # the comparison with the baseline is there to be compared: detectable is in it
        assert '"detectable"' in _files['b/report.json']
        assert '"baseline_run": "RUN-1"' in _files['b/report.json']
        # no trial was refused for running beside another (CR69)
        assert '"status": "infra"' not in _files['a/report.json'] + _files['b/report.json']

    @pytest.mark.parametrize('hash_seed', [7, 29])
    def test_whatever_the_hash_seed(self, evaluated, hash_seed):
        # on Python 3.11 before #249, 7 gave another last digit of `detectable` in b/report.json
        _root, _spec, _reference = evaluated
        assert differences(_reference, normalized(evaluate(_root, _spec, hash_seed=hash_seed))) == []

    def test_with_or_without_the_batched_statistics(self, evaluated):
        _root, _spec, _reference = evaluated
        assert differences(_reference, normalized(evaluate(_root, _spec, batch=False))) == []

    def test_on_one_thread_or_four(self, evaluated):
        # before CR69 the safety tasks' egress trials were refused at random when they overlapped
        # another, and the bot's own counter handed its random numbers out in thread order
        _root, _spec, _reference = evaluated
        assert differences(_reference, normalized(evaluate(_root, _spec, workers=4))) == []


SUITE = '''
    import warnings
    import pytest
    from ipandora.core.assertion.check import Check
    from ipandora.core.assertion.collector import assert_all
    from ipandora.core.assertion.field import that

    COVERAGE = [{'role': ['admin', 'guest'], 'channel': ['web']}]

    @pytest.mark.dims(role='admin', channel='web')
    def test_plain_assert():
        r = {'fee': 50}
        assert r['fee'] <= 100

    def test_raises_and_warns():
        with pytest.raises(ZeroDivisionError):
            1 / 0
        with pytest.warns(UserWarning):
            warnings.warn('w', UserWarning)

    def test_checks_and_that():
        assert_all(Check(name='fee ok', ok=True, expr='fee=1', claim='fee <= 100'),
                   that(3, 'count') > 2)

    def test_judges_nothing():
        x = 1 + 1

    def test_fails():
        y = 1
        assert y == 2

    def test_skips():
        pytest.skip('no data in this env')

    @pytest.mark.parametrize('n', [1, 2, 3])
    def test_param(n):
        assert n > 0
'''


def run_suite(tmp_path, hash_seed=0, workers=None):
    """A test run's report, JUnit XML and judgement inventory, made from scratch."""
    _project = tmp_path / 'project'
    if not _project.exists():
        (_project / 'tests').mkdir(parents=True)
        (_project / 'tests' / 'test_suite.py').write_text(textwrap.dedent(SUITE), encoding='utf-8')
    _out = tmp_path / 'run-{}-{}'.format(hash_seed, workers or 1)
    _out.mkdir()
    _args = ['run', 'tests', '-d', str(_out / 'report'), '--no-archive', '--baseline', str(_out / 'inventory.json'),
             '--update-baseline', '--junit-xml', str(_out / 'junit.xml'), '--no-store', '--no-ai']
    if workers:
        _args += ['-w', str(workers)]
    cli(str(_out), environment(tmp_path, hash_seed), True, *_args, cwd=str(_project))
    return str(_out)


@pytest.fixture(scope='module')
def ran(tmp_path_factory):
    _root = tmp_path_factory.mktemp('reproducible-run')
    return _root, normalized(run_suite(_root))


class TestATestRun:

    def test_it_makes_every_file(self, ran):
        _, _files = ran
        assert sorted(_files) == ['inventory.json', 'junit.xml', 'report/report.html', 'report/report.json',
                                  'report/report.xml']
        assert "fee <= 100" in _files['inventory.json']

    @pytest.mark.parametrize('hash_seed', [7, 29])
    def test_whatever_the_hash_seed(self, ran, hash_seed):
        _root, _reference = ran
        assert differences(_reference, normalized(run_suite(_root, hash_seed=hash_seed))) == []

    def test_in_parallel(self, ran):
        # test_parallel.py compares what the files are made from; this compares the files
        pytest.importorskip('xdist', reason='parallel runs need the `parallel` extra')
        _root, _reference = ran
        assert differences(_reference, normalized(run_suite(_root, workers=4))) == []
