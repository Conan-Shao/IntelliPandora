# -*- coding: utf-8 -*-
"""
What a user upgrading from an earlier release has on disk still reads, to the same conclusions.

old-v1.13.0/ was written by v1.13.0 itself (scripts/old_data.py, decision 33
§A2): a judgement baseline, the run store and the report history after one
run, two shards of a changed suite, two evaluation runs with their baseline
and records -- and expected.json, what v1.13.0 concluded from them. This tree
does the same things with the same files: runs the changed suite against the
old history and baseline, merges the old shards, explains the stored run,
compares the evaluations and tables the records. Where its conclusions differ
the upgrade guide must say so: DOCUMENTED lists each such difference with
the number the guide gives it.

Every release adds its own data (decision 33 §A7) and the older ones stay;
each is read the same way. Made on a checkout of the release with:

    python scripts/old_data.py --root <checkout of vX.Y.Z> --out test/testpackaging/old-vX.Y.Z

The data's own test files are not collected here (conftest.py).
"""
import json
import os
import re
import shutil
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO, 'scripts'))
import old_data  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
RELEASES = sorted(_d[len('old-'):] for _d in os.listdir(HERE) if _d.startswith('old-v'))
"""Every release whose data is kept: a release adds its own (decision 33 §A7), the older ones stay."""
SOURCE = os.path.join(REPO, 'src')


def _load(path):
    with open(path, encoding='utf-8') as _f:
        return json.load(_f)


GUIDE = os.path.join(REPO, 'docs', 'guide', 'upgrade.md')

DOCUMENTED = {
    # release -> {(where, path...): the change in the upgrade guide that makes it differ}
    'v1.13.0': {
        ('eval table', 'main', 'low'): '#232',      # the success-rate interval no longer counts trial noise twice
        ('eval table', 'main', 'high'): '#232',
        # a plain assert with a one-line explanation is a defect, not "unknown" (CR29): so one more
        # failure blames the system under test
        ('run', 'triage', 'tests/test_a.py::test_always_fails'): 'CR29',
        ('run', 'verdict', 'reasons', 'failed', 'blames'): 'CR29',
    },
}


def test_there_is_data_and_every_documented_difference_is_in_the_upgrade_guide():
    assert 'v1.13.0' in RELEASES
    with open(GUIDE, encoding='utf-8') as _f:
        _guide = _f.read()
    for _release, _differences in DOCUMENTED.items():
        assert _release in RELEASES
        for _where, _number in _differences.items():
            assert re.search(r'(?<![\w#]){}(?!\d)'.format(re.escape(_number)), _guide), (_release, _where, _number)


@pytest.fixture(scope='module', params=RELEASES)
def release(request):
    return request.param


@pytest.fixture(scope='module')
def home(release, tmp_path_factory):
    """The old files where a user has them, and this tree's code to read them."""
    _data = os.path.join(HERE, 'old-' + release)
    _work = tmp_path_factory.mktemp('upgraded')
    _project = _work / 'project'
    (_project / 'conf').mkdir(parents=True)
    shutil.copytree(os.path.join(_data, 'tests'), str(_project / 'tests'))
    shutil.copy(os.path.join(_data, 'pytest.ini'), str(_project))
    shutil.copy(os.path.join(_data, 'judgements.json'), str(_project / 'conf'))
    for _name in ('reports', 'runs'):
        shutil.copytree(os.path.join(_data, _name), str(_work / _name))
    _env = old_data.environment(str(_work), SOURCE)
    return str(_work), str(_project), _env, _data, _load(os.path.join(_data, 'expected.json')), \
        DOCUMENTED.get(release, {})


def _run(env, cwd, *args):
    return old_data.cli(env, cwd, *args)


def _python(env, cwd, code):
    return old_data.python(env, cwd, code)


def _plain(value):
    """
    As it reads back from expected.json: tuples are lists there. A number to
    12 significant digits: the data was made on one Python, and 3.11's sum()
    differs from 3.12's in the last digit -- the guide says so, and it is no
    upgrade's doing.
    """
    def _round(v):
        if isinstance(v, float):
            return float('{:.12g}'.format(v))
        if isinstance(v, dict):
            return {_k: _round(_x) for _k, _x in v.items()}
        if isinstance(v, list):
            return [_round(_x) for _x in v]
        return v
    return _round(json.loads(json.dumps(value)))


def _drop(conclusions, documented, where='run'):
    """The conclusions without what the upgrade guide says differs."""
    _out = json.loads(json.dumps(conclusions))
    for _path in documented:
        if _path[0] != where:
            continue
        _node = _out
        for _key in _path[1:-1]:
            _node = _node.get(_key) if isinstance(_node, dict) else None
        if isinstance(_node, dict):
            _node.pop(_path[-1], None)
    return _out


def _same_run(now, was, documented):
    assert _plain(_drop(now, documented)) == _plain(_drop(was, documented))


def test_the_data_is_the_release_s(home, release):
    _work, _project, _env, _data, _expected, _documented = home
    assert _expected['release'] == release[1:]
    # the second round differs from the first: a case broke, one recovered, two judgements weakened
    assert _expected['second']['against_run']['newly_failing'] == ['tests/test_a.py::test_breaks']
    assert _expected['second']['weakened'] == 2 and _expected['second']['exit'] == 1


def test_a_run_against_the_old_history_and_baseline(home):
    _work, _project, _env, _data, _expected, _documented = home
    _code, _ = _run(_env, _project, 'run', 'tests', '--fail-on-weakened', '--no-store', '--no-ai')
    _report = old_data.latest_report(os.path.join(_work, 'reports'))
    _now = dict(old_data.conclusions_of_a_run(_report), exit=_code)
    _same_run(_now, _expected['second'], _documented)


def test_the_old_shards_merged(home, tmp_path):
    _work, _project, _env, _data, _expected, _documented = home
    _code, _ = _run(_env, _project, 'merge', os.path.join(_data, 'shard-a'), os.path.join(_data, 'shard-b'),
                    '-o', str(tmp_path / 'merged'), '--baseline', os.path.join(_data, 'judgements.json'),
                    '--compare-with', os.path.join(_data, _expected['first_report']), '--fail-on-weakened')
    _now = dict(old_data.conclusions_of_a_run(str(tmp_path / 'merged' / 'report.json')), exit=_code)
    _same_run(_now, _expected['merged'], _documented)


def test_the_stored_run_explained(home):
    _work, _project, _env, _data, _expected, _documented = home
    _id = _expected['first']['stored'][0][:-len('.json')]
    assert _python(_env, _project, '''
import json
from ipandora.core.runner import explain
e = explain({!r})
print(json.dumps({{'summary': e['summary'], 'failures': sorted((f['nodeid'], f['outcome']) for f in e['failures'])}}))
'''.format(_id)) == json.loads(json.dumps(_expected['explain']))


def test_the_stored_run_rebuilds_its_report(home):
    _work, _project, _env, _data, _expected, _documented = home
    _id = _expected['first']['stored'][0][:-len('.json')]
    _built = _python(_env, _project, '''
import json
from ipandora.core import report
from ipandora.core.runner import store
r = report.build(store.load({!r}))
print(json.dumps(r.to_dict(), default=str))
'''.format(_id))
    _first = {_k: _v for _k, _v in _expected['first'].items() if _k not in ('exit', 'run_id', 'stored')}
    _same_run(old_data.conclusions(_built), _first, _documented)


def test_the_old_evaluation_runs_read(home):
    _work, _project, _env, _data, _expected, _documented = home
    for _i in (1, 2):
        _now = _python(_env, _project, '''
import json
from ipandora.core.eval import EvalRun
r = EvalRun.load({!r})
s = r.summary()
print(json.dumps({{'success_rate': s['success_rate'], 'tasks': s['tasks'], 'outcomes': r.outcomes()}}))
'''.format(os.path.join(_data, 'eval-{}'.format(_i), 'report.json')))
        _was = {_k: _v for _k, _v in _expected['eval-{}'.format(_i)].items() if _k != 'exit'}
        assert _plain(_now) == _plain(_was)


def test_an_evaluation_against_the_old_baseline(home):
    _work, _project, _env, _data, _expected, _documented = home
    _now = _python(_env, _project, '''
import json
from ipandora.core.eval import EvalRun, baseline
c = baseline.compare(EvalRun.load({run!r}), baseline.load({base!r}))
print(json.dumps({{'verdict': c['verdict'], 'tasks': c['tasks'], 'test': c['test'],
                  'by_tag': sorted((t['tag'], t['value'], t['verdict']) for t in c.get('by_tag', []))}}))
'''.format(run=os.path.join(_data, 'eval-2', 'report.json'), base=os.path.join(_data, 'eval_baseline.json')))
    assert _plain(_now) == _plain(_expected['eval-against-baseline'])


def _compared(text):
    """eval compare's lines without the intervals: each run's rate and tasks, each pair's difference and verdict."""
    _runs = re.findall(r'^\s+(\S+)\s+成功率 ([\d.]+)%.*· (\d+) 道题', text, re.M)
    _pairs = re.findall(r'^\s+(\S+ → \S+)\s+差 ([+-][\d.]+) 个点.*，(\d+) 道题：(\S+?)(?:（|$)', text, re.M)
    return _runs, _pairs


def test_the_old_evaluations_compared(home):
    _work, _project, _env, _data, _expected, _documented = home
    _code, _text = _run(_env, _project, 'eval', 'compare', os.path.join(_data, 'eval-1', 'report.json'),
                        os.path.join(_data, 'eval-2', 'report.json'), '--name', 'one', '--name', 'two')
    _was = _expected['eval-compare']
    assert _code == _was['exit']
    assert _compared(_text) == _compared(_was['text'])
    assert len(_compared(_text)[0]) == 2 and len(_compared(_text)[1]) == 1    # the lines were read


def test_the_old_records_tabled(home):
    _work, _project, _env, _data, _expected, _documented = home
    _code, _text = _run(_env, _project, 'eval', 'table', os.path.join(_data, 'records.jsonl'), '--json')
    _now, _was = json.loads(_text), _expected['eval-table']
    _differ = 0
    for _table, _rows in _was.items():
        assert len(_now[_table]) == len(_rows), _table
        for _old, _new in zip(_rows, _now[_table]):
            _same = [_k for _k in _old if ('eval table', _table, _k) not in _documented]
            assert _plain({_k: _new.get(_k) for _k in _same}) == _plain({_k: _old[_k] for _k in _same}), _table
            if _table == 'main':
                # moved as #232 says, and still around the rate it bounds
                assert _new['low'] <= _new['success_rate'] <= _new['high']
                _differ += (_new['low'], _new['high']) != (_old['low'], _old['high'])
    assert _was['main'] and _differ == len(_was['main'])


def test_an_old_spec_against_the_old_baseline(home, tmp_path):
    # the release's own example: a spec a user wrote against that release, run again after upgrading
    _work, _project, _env, _data, _expected, _documented = home
    _out = str(tmp_path / 'now')
    _code, _ = _run(_env, _project, 'eval', 'run', os.path.join(_data, 'agent', 'spec.py'), '-k', '3',
                    '-o', _out, '--baseline', os.path.join(_data, 'eval_baseline.json'))
    assert _plain(old_data.eval_conclusions(os.path.join(_out, 'report.json'), _code)) == \
        _plain(_expected['eval-run'])
