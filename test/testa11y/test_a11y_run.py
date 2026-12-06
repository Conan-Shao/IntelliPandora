# -*- coding: utf-8 -*-
"""
@File  : test_a11y_run.py
@Time  : 2026-12-06

Accessibility through run(): the baseline accepted from a run's artifacts, a new fault failing the
next run, triage and the report. Its own module: run() starts pytest-playwright in this process,
which cannot share it with the Playwright that test_a11y.py keeps open for its module.
"""
import os
import textwrap

import pytest

from ipandora.core import a11y
from ipandora.core.report import build
from ipandora.core.report.render import to_html
from ipandora.core.runner import run
from ipandora.core.triage import triage
from test.testa11y.test_a11y import isolated, site  # noqa: F401 -- fixtures

pytest.importorskip('playwright', reason='web tests need the `web` extra')
pytest.importorskip('pytest_playwright', reason='web tests need the `web` extra')


CASE = '''
    from ipandora.core import a11y
    from ipandora.core.assertion import assert_all

    def test_checkout(page):
        page.goto({url!r})
        page.evaluate({change!r})
        assert_all(a11y.no_new_violations(a11y.scan(page)))
'''


def test_accepted_then_a_new_fault_fails(site, tmp_path):
    _dir = tmp_path / 'suite'
    _dir.mkdir()
    _case_file = _dir / 'test_checkout.py'
    _case_file.write_text(textwrap.dedent(CASE).format(url=site + '/checkout.html', change='0'), encoding='utf-8')

    _first = run(str(_dir), quiet=True, baseline='', persist=False)
    [_case] = _first.cases
    assert _case.outcome == 'passed', _case.message                # no baseline yet: a gap, not a failure
    _path = a11y.save_baseline(a11y.baseline_path(), a11y.updated_baseline({}, _first))
    assert os.path.dirname(_path) == os.environ['IPANDORA_CONFIG_DIR']
    _pairs = a11y.load_baseline()['pages']['/checkout.html']['pairs']
    assert ['image-alt', '#hero'] in _pairs and ['button-name', '#go'] in _pairs

    assert run(str(_dir), quiet=True, baseline='', persist=False).cases[0].outcome == 'passed'

    # the same page with one more fault: an image without alt text that was not there when it was accepted
    _case_file.write_text(textwrap.dedent(CASE).format(
        url=site + '/checkout.html',
        change="document.querySelector('main').insertAdjacentHTML('beforeend', '<img src=logo.png id=logo>')"),
        encoding='utf-8')
    _second = run(str(_dir), quiet=True, baseline='', persist=False)
    [_case] = _second.cases
    assert _case.outcome == 'failed'
    [_check] = [_c for _c in _case.checks if not _c['ok']]
    assert _check['src'] == 'a11y' and '新增 1 处：image-alt #logo' in _check['expr']
    [_finding] = triage(_second).findings
    assert _finding.category == 'defect' and '无障碍' in _finding.reason
    _html = to_html(build(_second))
    assert 'image-alt #logo' in _html
    # the scan quoted in the report, with where to read how to fix each rule (CR46)
    assert '无障碍检查查到的违反' in _html and '修法：https://dequeuniversity.com/rules/axe/' in _html


def test_the_command_accepts_it(site, tmp_path):
    # `ipandora run --update-baseline` writes conf/a11y_baseline.json beside the other baselines
    import subprocess
    import sys
    (tmp_path / 'tests').mkdir()
    (tmp_path / 'conf').mkdir()
    (tmp_path / 'tests' / 'test_checkout.py').write_text(
        textwrap.dedent(CASE).format(url=site + '/checkout.html', change='0'), encoding='utf-8')
    _env = dict(os.environ, IPANDORA_REPORTS_DIR=str(tmp_path / 'reports'), IPANDORA_RUNS_DIR=str(tmp_path / 'runs'))
    _env.pop('IPANDORA_CONFIG_DIR', None)
    _done = subprocess.run([sys.executable, '-m', 'ipandora.run', 'run', 'tests', '--update-baseline', '--no-report'],
                           capture_output=True, text=True, env=_env, cwd=str(tmp_path), timeout=300)
    assert _done.returncode == 0, _done.stdout + _done.stderr
    assert '无障碍基准已更新' in _done.stdout
    _pages = a11y.load_baseline(str(tmp_path / 'conf' / a11y.BASELINE_NAME))['pages']
    assert ['image-alt', '#hero'] in _pages['/checkout.html']['pairs']


def test_a_parallel_run_accepts_the_same_baseline(site, tmp_path):
    # scans travel back with the report's artifacts: no new channel for parallel runs
    pytest.importorskip('xdist')
    _dir = tmp_path / 'suite'
    _dir.mkdir()
    for _name, _page in (('checkout', 'checkout.html'), ('done', 'done.html')):
        (_dir / 'test_{}.py'.format(_name)).write_text(
            textwrap.dedent(CASE).format(url=site + '/' + _page, change='0'), encoding='utf-8')
    _serial = a11y.updated_baseline({}, run(str(_dir), quiet=True, baseline='', persist=False))
    _parallel = a11y.updated_baseline({}, run(str(_dir), quiet=True, baseline='', persist=False, workers=2))
    assert sorted(_serial['pages']) == ['/checkout.html', '/done.html']
    assert _serial == _parallel

