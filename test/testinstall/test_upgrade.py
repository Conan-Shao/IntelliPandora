# -*- coding: utf-8 -*-
"""
@File  : test_upgrade.py
@Time  : 2026-12-27

`pip install -U intellipandora` in a project a release made (decision 35 §A6).
project-vX.Y.Z/ in test/testpackaging is what `ipandora init --layout full`
of that release writes, with the judgements it accepted and the report of its
run; each release adds its own:

    python scripts/old_data.py --root <checkout of vX.Y.Z> --project test/testpackaging/project-vX.Y.Z

The wheel of this tree runs it as it is, on the core dependencies, and must
reach the same conclusions: nothing newly failing, no judgement weaker than
the baseline that release wrote. test_old_data.py reads that release's other files.
"""
import json
import os
import shutil
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO, 'scripts'))
import old_data  # noqa: E402

DATA = os.path.join(REPO, 'test', 'testpackaging')
PROJECTS = sorted(_d for _d in os.listdir(DATA) if _d.startswith('project-v'))
NOT_COMPARED = ('against_run', 'against_run_id', 'against_baseline', 'gate_weakened')
"""What the release's first run had nothing to compare with, and whether --fail-on-weakened was given."""


def said(result):
    return 'exit {}\n{}\n{}'.format(result.returncode, result.stdout[-2000:], result.stderr[-2000:])


def test_every_release_with_data_has_its_project():
    assert PROJECTS and [_p[len('project-'):] for _p in PROJECTS] == sorted(
        _d[len('old-'):] for _d in os.listdir(DATA) if _d.startswith('old-v'))


@pytest.fixture(params=PROJECTS)
def project(request, tmp_path):
    _to = tmp_path / 'project'
    shutil.copytree(os.path.join(DATA, request.param), str(_to))
    return _to


def test_it_reaches_the_same_conclusions(core, project):
    _expected = json.loads((project / 'expected.json').read_text(encoding='utf-8'))
    _r = core.ipandora('run', 'tests/api', '--fail-on-weakened', '--compare-with', 'report.json', '--report-dir', 'out',
                       cwd=project)
    assert _r.returncode == _expected.pop('exit'), said(_r)
    _got = old_data.conclusions_of_a_run(old_data.latest_report(str(project / 'out')))
    assert _got['against_run'] == {'newly_failing': [], 'still_failing': [], 'recovered': []}
    assert _got['against_run_id'] == json.loads((project / 'report.json').read_text(encoding='utf-8'))['run_id']
    assert not any(_got['against_baseline'].values()), _got['against_baseline']
    for _k in NOT_COMPARED:
        _got.pop(_k), _expected.pop(_k)
    assert json.loads(json.dumps(_got)) == _expected


def test_its_baseline_still_guards_it(core, project):
    """The baseline that release wrote is compared with, not passed over: a case that judges less fails."""
    for _test in (project / 'tests' / 'api').glob('test_*.py'):
        _test.write_text('def test_nothing():\n    pass\n', encoding='utf-8')
    _r = core.ipandora('run', 'tests/api', '--fail-on-weakened', cwd=project)
    assert _r.returncode == 1, said(_r)


def test_its_layout_is_still_accepted(core, project):
    _r = core.ipandora('check', 'layout', cwd=project)
    assert _r.returncode == 0, said(_r)
