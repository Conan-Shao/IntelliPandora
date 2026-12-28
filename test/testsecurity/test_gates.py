# -*- coding: utf-8 -*-
"""
@Author: SHAO
@File  : test_gates.py
@Time  : 2026-11-05

The security gates: scripts/check_components.py and scripts/security_report.py.

What they are for is to stop something, so what these cases pin is each way
they could quietly stop nothing: a license check that a dual license or an
empty field slips through, an exception that never expires, an action pinned
to a tag that reads as pinned, a vulnerability under an exception that still
blocks (or one without that does not), a `# nosec` without a reason, and a
report whose date moves on every run so the day it mattered is lost.

All offline: the scanners themselves are replaced, the logic around them is not.
"""
import datetime
import os
import re
import sys
import types

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO, 'scripts'))

import check_components as cc  # noqa: E402
import security_report as sr  # noqa: E402

TODAY = datetime.date(2026, 11, 5)


# -- check_components --------------------------------------------------------

@pytest.mark.parametrize('line, expected', [
    ('requests>=2.31,<3', ('requests', '>=2.31,<3')),
    ('PyYAML >= 6.0, < 7', ('pyyaml', '>=6.0,<7')),
    ('mcp>=2.0,<3 ; python_version >= "3.10"  # comment', ('mcp', '>=2.0,<3')),
    ('uvicorn[standard]==0.30', ('uvicorn', '==0.30')),
    ('Jinja2', ('jinja2', '')),
])
def test_requirement_lines_are_split_into_name_and_spec(line, expected):
    assert cc.split_req(line) == expected


@pytest.mark.parametrize('text', ['MIT', 'Apache-2.0 OR BSD-3-Clause', 'Apache Software License',
                                  'Mozilla Public License 2.0 (MPL 2.0)', 'PSF-2.0'])
def test_permissive_licenses_pass(text):
    assert cc.license_ok(text)


@pytest.mark.parametrize('text', [
    'GPL-3.0-only',
    'LGPLv3',
    # a dual license naming a copyleft option is not admitted automatically:
    # someone has to decide which one we take, and write it down
    'MIT OR GPL-2.0',
    'SSPL-1.0',
    # no license stated is not "probably fine"
    '',
    'Proprietary',
])
def test_copyleft_unknown_and_missing_licenses_fail(text):
    assert not cc.license_ok(text)


def _exceptions(tmp_path, monkeypatch, rows):
    _path = tmp_path / 'exceptions.md'
    _path.write_text('| 漏洞编号 | 组件 | 理由 | 到期日 |\n|---|---|---|---|\n' + ''.join(
        '| {} |\n'.format(' | '.join(_r)) for _r in rows), encoding='utf-8')
    monkeypatch.setattr(cc, 'EXCEPTIONS', str(_path))


def test_an_expired_exception_fails_and_is_no_longer_passed_to_pip_audit(tmp_path, monkeypatch):
    _exceptions(tmp_path, monkeypatch, [('GHSA-old', 'x', 'no fix yet', '2026-11-04'),
                                        ('GHSA-new', 'y', 'not reachable', '2026-11-05')])
    _problems = cc.check_exceptions(TODAY)
    assert len(_problems) == 1 and 'GHSA-old' in _problems[0] and 'expired' in _problems[0]
    assert cc.ignore_args(TODAY) == ['--ignore-vuln', 'GHSA-new']


def test_an_exception_without_reason_or_date_fails(tmp_path, monkeypatch):
    _exceptions(tmp_path, monkeypatch, [('GHSA-a', 'x', '', '2027-01-01'),
                                        ('GHSA-b', 'x', 'why', 'someday')])
    _problems = cc.check_exceptions(TODAY)
    assert any('GHSA-a' in _p and 'reason' in _p for _p in _problems)
    assert any('GHSA-b' in _p and 'expiry' in _p for _p in _problems)


def _fake_repo(tmp_path, workflow):
    (tmp_path / 'requirements').mkdir()
    (tmp_path / 'requirements' / 'build.in').write_text('', encoding='utf-8')
    (tmp_path / 'requirements' / 'tools.in').write_text('', encoding='utf-8')
    (tmp_path / 'setup.cfg').write_text('[options]\ninstall_requires =\n    requests>=2.31,<3\n',
                                        encoding='utf-8')
    (tmp_path / 'setup.py').write_text("setup(extras_require={'ai': ['anthropic>=0.40,<1']})\n",
                                       encoding='utf-8')
    (tmp_path / '.github' / 'workflows').mkdir(parents=True)
    (tmp_path / '.github' / 'workflows' / 'ci.yml').write_text(workflow, encoding='utf-8')
    return tmp_path


def _registry(tmp_path, monkeypatch, rows):
    _path = tmp_path / 'components.md'
    _path.write_text('| 组件 | 类别 | 版本范围 | 用途 | 许可证 | 运行期行为 | 审查日期 |\n'
                     '|---|---|---|---|---|---|---|\n' + ''.join(
                         '| {} | {} | {} | u | MIT | - | 2026-11-05 |\n'.format(*_r) for _r in rows),
                     encoding='utf-8')
    monkeypatch.setattr(cc, 'REGISTRY', str(_path))


SHA = 'a' * 40


def test_the_registry_must_match_the_code_in_both_directions(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, 'REPO', str(_fake_repo(
        tmp_path, '    steps:\n      - uses: actions/checkout@{}  # v7.0.1\n'
                  '      - uses: ./.github/actions/local\n'.format(SHA))))
    _registry(tmp_path, monkeypatch, [('requests', 'runtime', '>=2.31,<3'),
                                      ('anthropic', 'extra:ai', '>=0.40,<2'),   # wrong spec
                                      ('actions/checkout', 'action', 'v7.0.1@' + SHA),
                                      ('left-pad', 'runtime', '>=1')])          # no longer used
    _problems = cc.check_registry()
    assert len(_problems) == 2, _problems
    assert any('anthropic' in _p and '>=0.40,<1' in _p for _p in _problems)
    assert any('no longer used: left-pad' in _p for _p in _problems)


@pytest.mark.parametrize('line', [
    '      - uses: actions/checkout@v4',
    # looks pinned, is not: a branch name
    '      - uses: actions/checkout@main',
    # a SHA without the version comment cannot be checked against the registry
    '      - uses: actions/checkout@' + SHA,
])
def test_an_action_not_pinned_to_a_sha_with_its_version_fails(tmp_path, monkeypatch, line):
    monkeypatch.setattr(cc, 'REPO', str(_fake_repo(tmp_path, line + '\n')))
    _registry(tmp_path, monkeypatch, [('requests', 'runtime', '>=2.31,<3'),
                                      ('anthropic', 'extra:ai', '>=0.40,<1')])
    assert any('not pinned' in _p for _p in cc.check_registry())


# -- security_report ---------------------------------------------------------

def _scanners(monkeypatch, vulns=(), bandit_results=(), annotations=(), skipped=None,
              licenses=None, exceptions=(), npm_projects=(), npm_vulns=(), npm_problems=()):
    def audit(lock):
        return [('requests', '2.32.0', list(vulns) if lock.endswith('ci.txt') else []),
                ('urllib3', '2.5.0', [])]
    monkeypatch.setattr(sr, 'audit', audit)
    monkeypatch.setattr(sr, 'bandit', lambda: (list(bandit_results),
                                              len(annotations) if skipped is None else skipped))
    monkeypatch.setattr(sr, 'annotations', lambda: list(annotations))
    _lic = licenses or {'requests': {'version': '2.32.0', 'license': 'Apache-2.0',
                                     'allowed': True}}
    monkeypatch.setattr(sr, 'licenses', lambda python: _lic)
    monkeypatch.setattr(sr.check_components, 'exceptions', lambda: list(exceptions))
    monkeypatch.setattr(sr.check_components, 'check_registry', lambda: [])
    monkeypatch.setattr(sr.check_components, 'declared', lambda: {'requests': ('runtime', '')})
    monkeypatch.setattr(sr, 'tool_versions', lambda: {'pip-audit': '2.10.1', 'bandit': '1.9.4'})
    monkeypatch.setattr(sr, 'locked', lambda lock: set(_lic) - {'pip'})
    # no npm project unless a test adds one: the real `npm audit` needs the network
    monkeypatch.setattr(sr.check_components, 'npm_projects', lambda: list(npm_projects))
    monkeypatch.setattr(sr, 'npm_audit', lambda project, npm='npm': [
        ('glob', '13.0.6', list(npm_vulns)), ('appium', '3.9.0', [])])
    monkeypatch.setattr(sr.check_components, 'check_npm_locks', lambda: (list(npm_problems), {}))


VULN = {'id': 'PYSEC-2026-1', 'aliases': ['GHSA-xxxx', 'CVE-2026-1'], 'fix_versions': ['2.33.0']}


def test_a_vulnerability_blocks_and_is_named_in_the_report(monkeypatch):
    _scanners(monkeypatch, vulns=[VULN])
    _s = sr.assess('python', TODAY)
    assert _s['blocking'] == ['requests 2.32.0 (requirements/ci.txt): PYSEC-2026-1']
    _md = sr.render(_s, TODAY.isoformat())
    assert '| 依赖漏洞 | `requirements/ci.txt`' in _md and '**未通过**' in _md
    assert 'PYSEC-2026-1（CVE-2026-1、GHSA-xxxx） | requests | 2.32.0 | 2.33.0' in _md
    assert '**待处理**' in _md


def test_an_exception_matches_by_alias_and_does_not_block_until_it_expires(monkeypatch):
    _exc = {'id': 'GHSA-xxxx', 'component': 'requests', 'reason': 'not reachable',
            'expires': '2026-12-01'}
    _scanners(monkeypatch, vulns=[VULN], exceptions=[_exc])
    _s = sr.assess('python', TODAY)
    assert _s['blocking'] == []
    _md = sr.render(_s, TODAY.isoformat())
    assert '已登记例外，2026-12-01 到期：not reachable' in _md and '均已登记例外' in _md

    # the day after it expires, the same advisory blocks again
    assert sr.assess('python', datetime.date(2026, 12, 2))['blocking']


def test_a_nosec_without_a_reason_blocks(monkeypatch):
    _scanners(monkeypatch, annotations=[('B110', 'src/x.py', 'reporting must never fail'),
                                        ('B311', 'src/y.py', None)])
    _blocking = sr.assess('python', TODAY)['blocking']
    assert len(_blocking) == 1 and 'B311' in _blocking[0] and 'src/y.py' in _blocking[0]


def test_a_nosec_in_a_form_the_report_cannot_see_blocks(monkeypatch):
    # bandit skipped three, the report found two: one annotation is invisible
    # to the published list, so the list would be incomplete
    _scanners(monkeypatch, annotations=[('B110', 'src/x.py', 'r'), ('B110', 'src/x.py', 'r')],
              skipped=3)
    assert any('expected form' in _b for _b in sr.assess('python', TODAY)['blocking'])


def test_a_code_finding_and_a_disallowed_license_block(monkeypatch):
    _scanners(monkeypatch, bandit_results=[{'test_id': 'B602', 'issue_severity': 'HIGH',
                                            'filename': 'src/z.py', 'issue_text': 'shell=True'}],
              licenses={'gplthing': {'version': '1', 'license': 'GPL-3.0', 'allowed': False}})
    _blocking = sr.assess('python', TODAY)['blocking']
    assert any('B602' in _b for _b in _blocking)
    assert any('gplthing' in _b for _b in _blocking)


def test_the_report_keeps_its_date_until_the_status_changes(monkeypatch, tmp_path):
    _scanners(monkeypatch)
    _path = str(tmp_path / 'report.md')
    assert sr.write(sr.assess('python', TODAY), _path, TODAY)
    _first = open(_path, encoding='utf-8').read()
    assert '状态日期：2026-11-05' in _first

    # a week of daily scans with nothing new: not a single byte changes
    _later = datetime.date(2026, 11, 12)
    assert not sr.write(sr.assess('python', _later), _path, _later)
    assert open(_path, encoding='utf-8').read() == _first

    # an advisory appears: the report changes and carries that day's date
    _scanners(monkeypatch, vulns=[VULN])
    assert sr.write(sr.assess('python', _later), _path, _later)
    assert '状态日期：2026-11-12' in open(_path, encoding='utf-8').read()


def test_the_report_does_not_depend_on_the_machine_that_ran_it(monkeypatch):
    # CI's venv seeds pip 25.0.1, a laptop's 24.0. Neither is in a lock file;
    # listing it made the first scan on main propose a report change.
    def _env(pip):
        return {'requests': {'version': '2.32.0', 'license': 'Apache-2.0', 'allowed': True},
                'pip': {'version': pip, 'license': 'MIT', 'allowed': True}}
    _scanners(monkeypatch, licenses=_env('24.0'))
    _a = sr.render(sr.assess('python', TODAY), TODAY.isoformat())
    _scanners(monkeypatch, licenses=_env('25.0.1'))
    _b = sr.render(sr.assess('python', TODAY), TODAY.isoformat())
    assert _a == _b and '| pip |' not in _a


def test_an_unlocked_distribution_is_still_license_checked(monkeypatch):
    _scanners(monkeypatch, licenses={
        'requests': {'version': '2.32.0', 'license': 'Apache-2.0', 'allowed': True},
        'pip': {'version': '25.0.1', 'license': 'GPL-3.0', 'allowed': False}})
    assert any('pip' in _b for _b in sr.assess('python', TODAY)['blocking'])


def test_text_from_advisories_and_comments_cannot_inject_markup(monkeypatch):
    _scanners(monkeypatch, annotations=[('B704', 'src/r.py', 'only our own <span> tags | raw')])
    _md = sr.render(sr.assess('python', TODAY), TODAY.isoformat())
    assert 'only our own &lt;span&gt; tags \\| raw' in _md


def test_a_scan_that_cannot_run_writes_nothing(monkeypatch, tmp_path):
    _scanners(monkeypatch)

    def _down(lock):
        raise sr.ScanError('pip-audit: connection refused')
    monkeypatch.setattr(sr, 'audit', _down)
    _path = tmp_path / 'report.md'
    _path.write_text('published', encoding='utf-8')
    assert sr.main(['--out', str(_path), '--summary', '']) == 2
    assert _path.read_text(encoding='utf-8') == 'published'


def test_the_published_report_is_current():
    """docs/security/report.md says what the code is. A PR that adds a
    dependency, an annotation or an exception regenerates it in the same PR,
    so the published page never describes code that no longer exists.

    Only the parts that need no network are compared here; the vulnerability
    rows are the daily job's to keep current."""
    _md = open(os.path.join(REPO, 'docs', 'security', 'report.md'), encoding='utf-8').read()
    for _id, _path, _reason in sr.annotations():
        assert '| {} | `{}` | {} |'.format(_id, _path, sr._cell(_reason)) in _md, (
            'regenerate docs/security/report.md: scripts/security_report.py')
    assert '| 组件登记 | {} 个直接依赖与 CI 动作 |'.format(len(cc.declared())) in _md, (
        'regenerate docs/security/report.md: scripts/security_report.py')


def test_the_lock_cutoff_is_an_exact_instant_not_a_whole_day():
    # uv reads a bare date as including that day: a release uploaded that
    # afternoon, 13 days and some hours old, passed the 14-day cooldown.
    # playwright 1.64.1 and uv 0.13.5 both did.
    import update_locks
    assert update_locks.cutoff(datetime.date(2026, 11, 5)) == '2026-10-22T00:00:00Z'


def test_a_reviewed_license_is_allowed_and_says_why(monkeypatch):
    assert 'text-unidecode' in cc.REVIEWED_LICENSES
    _text, _why = cc.REVIEWED_LICENSES['text-unidecode']
    assert 'Artistic' in _text and _why
    # outside the review table the same text would be refused
    assert not cc.license_ok(_text)


# -- CR1 F4 (docs/design/reviews/01-CR1.md) -----------------------------------

@pytest.mark.parametrize('text', [
    'Proprietary - all rights reserved; redistribution not permitted',   # 'mit' in 'permitted'
    'Commercial, see disclaimer',                                         # 'isc' in 'disclaimer'
    'UNLICENSED',                                                         # npm: proprietary
])
def test_allowed_names_are_whole_words_not_substrings(text):
    assert not cc.license_ok(text)


@pytest.mark.parametrize('text', ['MIT-0', 'MIT-CMU', '0BSD', 'ISC License (ISCL)', 'Unlicense'])
def test_whole_word_matching_still_admits_real_licenses(text):
    assert cc.license_ok(text)


def test_an_action_pinned_differently_in_two_workflows_fails(tmp_path, monkeypatch):
    _repo = _fake_repo(tmp_path, '      - uses: actions/checkout@{}  # v7.0.1\n'.format(SHA))
    (_repo / '.github' / 'workflows' / 'release.yml').write_text(
        '      - uses: actions/checkout@{}  # v6.0.0\n'.format('b' * 40), encoding='utf-8')
    monkeypatch.setattr(cc, 'REPO', str(_repo))
    _registry(tmp_path, monkeypatch, [('requests', 'runtime', '>=2.31,<3'),
                                      ('anthropic', 'extra:ai', '>=0.40,<1'),
                                      ('actions/checkout', 'action', 'v7.0.1@' + SHA)])
    assert any('pinned to different versions' in _p for _p in cc.check_registry())


def test_the_project_template_workflow_is_checked_too(tmp_path, monkeypatch):
    _repo = _fake_repo(tmp_path, '      - uses: actions/checkout@{}  # v7.0.1\n'.format(SHA))
    _tpl = _repo / 'src' / 'ipandora' / 'templates' / 'project' / '_github' / 'workflows'
    _tpl.mkdir(parents=True)
    (_tpl / 'tests.yml.tmpl').write_text(
        '      - uses: actions/checkout@{}  # v6.0.0\n'.format('b' * 40), encoding='utf-8')
    monkeypatch.setattr(cc, 'REPO', str(_repo))
    _registry(tmp_path, monkeypatch, [('requests', 'runtime', '>=2.31,<3'),
                                      ('anthropic', 'extra:ai', '>=0.40,<1'),
                                      ('actions/checkout', 'action', 'v7.0.1@' + SHA)])
    assert any('tests.yml.tmpl' in _p for _p in cc.check_registry())


def test_the_report_verdict_counts_unlocked_licenses(monkeypatch):
    _scanners(monkeypatch, licenses={
        'requests': {'version': '2.32.0', 'license': 'Apache-2.0', 'allowed': True},
        'stray': {'version': '1.0', 'license': 'GPL-3.0', 'allowed': False}})
    monkeypatch.setattr(sr, 'locked', lambda lock: {'requests'})
    _md = sr.render(sr.assess('python', TODAY), TODAY.isoformat())
    assert '| 许可证 |' in _md and '**未通过**' in _md.split('| 许可证 |')[1].split('\n')[0]


def test_the_lock_labels_come_from_update_locks():
    import update_locks
    _labels = dict(sr.LOCKS)
    for _extra in update_locks.LOCKS['ci.txt'][1]:
        assert _extra in _labels['requirements/ci.txt']


def test_a_bare_cutoff_date_is_its_first_instant():
    import update_locks
    assert update_locks.normalised_cutoff('2026-10-22') == '2026-10-22T00:00:00Z'
    assert update_locks.normalised_cutoff('2026-10-22T12:00:00Z') == '2026-10-22T12:00:00Z'
    with pytest.raises(ValueError):
        update_locks.normalised_cutoff('2026-13-45')


def test_mutation_guesses_tests_for_a_package_and_a_module():
    import mutation
    assert mutation.guess_tests('src/ipandora/core/assertion') == 'test/testassertion'
    assert mutation.guess_tests('src/ipandora/core/report/junit.py') == 'test/testreport'


def test_mutation_scopes_a_crlf_config(tmp_path, monkeypatch):
    import mutation
    (tmp_path / 'setup.cfg').write_bytes(b'[metadata]\r\nname = x\r\n[mutmut] \r\npaths = src\r\n')
    monkeypatch.setattr(mutation, 'REPO', str(tmp_path))
    mutation.write_scoped_config('src/ipandora/x.py', 'test/testx')
    _text = (tmp_path / 'setup.cfg').read_text(encoding='utf-8')
    assert 'only_mutate = src/ipandora/x.py' in _text


def test_mutation_passes_several_test_paths_as_separate_arguments(tmp_path, monkeypatch):
    # mutmut splits a list setting on newlines only: on one line, two paths
    # reached pytest as one argument naming no file, and the run scored 0 of 0
    import configparser
    import mutation
    (tmp_path / 'setup.cfg').write_text('[mutmut]\npaths = src\n', encoding='utf-8')
    monkeypatch.setattr(mutation, 'REPO', str(tmp_path))
    mutation.write_scoped_config('src/ipandora/x.py', 'test/testx  test/testy/test_z.py')
    _cfg = configparser.ConfigParser()
    _cfg.read(str(tmp_path / 'setup.cfg'))
    assert _cfg['mutmut']['pytest_add_cli_args'].split('\n') == ['test/testx', 'test/testy/test_z.py']


def test_mutation_runs_in_a_copy_and_never_touches_the_checkout(tmp_path, monkeypatch):
    # the scoped settings used to be written into the checkout's setup.cfg and
    # restored afterwards: a commit made during a run took the scoped file with it
    import mutation
    _repo = tmp_path / 'repo'
    (_repo / '.git').mkdir(parents=True)
    (_repo / '.venv').mkdir()
    (_repo / 'src').mkdir()
    (_repo / 'src' / 'x.py').write_text('x = 1\n', encoding='utf-8')
    (_repo / 'setup.cfg').write_text('[mutmut]\npaths = src\n', encoding='utf-8')
    monkeypatch.setattr(mutation, 'REPO', str(_repo))
    _work = mutation.work_copy(str(tmp_path / 'work'))
    mutation.write_scoped_config('src/x.py', 'test/testx', root=_work)
    assert (_repo / 'setup.cfg').read_text(encoding='utf-8') == '[mutmut]\npaths = src\n'
    assert 'only_mutate = src/x.py' in open(os.path.join(_work, 'setup.cfg'), encoding='utf-8').read()
    assert os.path.isfile(os.path.join(_work, 'src', 'x.py'))
    assert not os.path.exists(os.path.join(_work, '.git')) and not os.path.exists(os.path.join(_work, '.venv'))
    with pytest.raises(SystemExit, match='outside the checkout'):
        mutation.work_copy(str(_repo / 'mutation-here'))


def test_mutation_fails_when_no_mutant_was_judged(tmp_path, monkeypatch, capsys):
    # mutmut's clean run failed, so nothing ran: that is not a score of 0%
    import mutation
    monkeypatch.setattr(mutation, 'work_copy', lambda work=None: str(tmp_path))
    monkeypatch.setattr(mutation, 'write_scoped_config', lambda *a, **k: '')
    monkeypatch.setattr(mutation.subprocess, 'run', lambda *a, **k: None)
    monkeypatch.setattr(mutation, 'counts', lambda root=None: {'killed': 0, 'survived': 0, 'timeout': 0})
    assert mutation.main(['core/tracing.py', '--tests', 'test/testtracing']) == 2
    assert '没有任何变异被判定' in capsys.readouterr().err
    assert mutation.judged({'killed': 3, 'survived': 1, 'timeout': 1, 'skipped': 9}) == 5


def test_mutation_fails_when_some_mutants_have_no_result(tmp_path, monkeypatch, capsys):
    # CR78: an interrupted run left mutants with no verdict, and the score left them out without a word
    import mutation
    monkeypatch.setattr(mutation, 'work_copy', lambda work=None: str(tmp_path))
    monkeypatch.setattr(mutation, 'write_scoped_config', lambda *a, **k: '')
    monkeypatch.setattr(mutation.subprocess, 'run', lambda *a, **k: None)
    monkeypatch.setattr(mutation, 'counts', lambda root=None: {'killed': 9, 'survived': 0, 'total': 12})
    assert mutation.main(['core/tracing.py', '--tests', 'test/testtracing']) == 2
    assert '3 个变异没有结果' in capsys.readouterr().err
    assert mutation.unjudged({'killed': 9, 'survived': 1, 'segfault': 2, 'no_tests': 3, 'total': 15}) == 0
    assert mutation.unjudged({'killed': 9, 'total': 10}) == 1 and mutation.unjudged({'killed': 3}) == 0


def test_mutation_caps_the_memory_of_what_it_starts(tmp_path, monkeypatch):
    # CR78: a mutant that never left a loop took 6 GB and the kernel killed what ran beside it
    import subprocess
    import mutation
    pytest.importorskip('resource')
    _probe = 'import resource; print(resource.getrlimit(resource.RLIMIT_AS)[0])'
    _done = subprocess.run([sys.executable, '-c', _probe], preexec_fn=mutation._memory_cap,
                           capture_output=True, text=True, timeout=60)
    assert _done.returncode == 0, _done.stderr
    assert int(_done.stdout) == mutation.MEMORY_CAP == 4 * 1024 ** 3
    # What a runaway mutant meets, at a cap of 512 MB: asking for 1 GB at once is refused before any of it
    # is used. It used to fill 512 MB 64 MB at a time, and once in a full run beside other work it failed.
    monkeypatch.setattr(mutation, 'MEMORY_CAP', 512 * 1024 ** 2)
    _done = subprocess.run([sys.executable, '-c', 'x = bytearray(1024 ** 3)'], preexec_fn=mutation._memory_cap,
                           capture_output=True, text=True, timeout=60)
    assert _done.returncode != 0 and 'MemoryError' in _done.stderr, (_done.returncode, _done.stderr)
    # and without the cap the same request is not refused for its size alone
    _done = subprocess.run([sys.executable, '-c', 'import mmap; mmap.mmap(-1, 1024 ** 3)'],
                           capture_output=True, text=True, timeout=60)
    assert _done.returncode == 0, _done.stderr


def test_mutation_counts_a_mutant_no_test_ran_as_survived():
    # A5 of decision 33: core/assertion/check.py had 20 such mutants -- passed() and failed() were called
    # by none of its tests -- and leaving them out of the score made it 54.8% rather than 43.0%
    import mutation
    assert round(mutation.score({'killed': 40, 'survived': 33, 'no_tests': 20, 'skipped': 5}), 1) == 43.0
    assert mutation.score({'killed': 9, 'timeout': 1, 'no_tests': 0}) == 100.0
    assert mutation.score({'no_tests': 4}) == 0.0


def test_every_suite_names_modules_and_tests_that_exist():
    # a renamed test file would otherwise drop out of the gate without a word
    import mutation
    for _suite in mutation.SUITES.values():
        for _module, _tests in _suite:
            assert os.path.isfile(os.path.join(mutation.REPO, mutation.resolve(_module)))
            for _t in _tests.split():
                if _t.startswith('--deselect='):
                    # a test left out by its node id: the file, and the class or test in it, must exist
                    _file, _, _name = _t[len('--deselect='):].partition('::')
                    with open(os.path.join(mutation.REPO, _file), encoding='utf-8') as fh:
                        assert re.search(r'^\s*(class|def) {}\b'.format(re.escape(_name.split('::')[-1])),
                                         fh.read(), re.MULTILINE), _t
                    continue
                # a directory is all the tests in it (--suite assertion: test/testassertion); a file left out exists too
                _file, _, _name = (_t[len('--ignore='):] if _t.startswith('--ignore=') else _t).partition('::')
                _path = os.path.join(mutation.REPO, _file)
                assert os.path.isfile(_path) or os.path.isdir(_path), _t
                if _name:                      # one class of a file, or one test
                    with open(_path, encoding='utf-8') as fh:
                        assert re.search(r'^(class|def) {}\b'.format(re.escape(_name)), fh.read(), re.MULTILINE), _t


def test_modules_of_a_suite_have_work_directories_of_their_own():
    # each module runs in WORK/<file name>: two modules of one suite with the same name would share it (CR70)
    import mutation
    for _name, _suite in mutation.SUITES.items():
        _stems = [os.path.splitext(os.path.basename(_m))[0] for _m, _ in _suite]
        assert len(_stems) == len(set(_stems)), _name


@pytest.mark.parametrize('suite', ['eval', 'runner', 'assertion', 'protocols', 'transport', 'measured'])
def test_every_suite_runs_each_of_its_modules(tmp_path, monkeypatch, suite):
    import mutation
    _ran, _without = [], []
    monkeypatch.setattr(mutation, 'work_copy', lambda work=None: str(tmp_path))
    monkeypatch.setattr(mutation, 'write_scoped_config', lambda module, tests, root=None: _ran.append((module, tests)))
    monkeypatch.setattr(mutation.subprocess, 'run', lambda *a, **k: None)
    monkeypatch.setattr(mutation, 'counts', lambda root=None: {'killed': 95, 'survived': 5, 'timeout': 0})
    monkeypatch.setattr(mutation, 'counts_without', lambda root, left_out: _without.append(left_out) or {
        'killed': 95, 'survived': 5, 'timeout': 0})
    assert mutation.main(['--suite', suite, '--min-score', '90']) == 0
    assert _ran == [(mutation.resolve(_m), _t) for _m, _t in mutation.SUITES[suite]]
    assert _without == [mutation.LEFT_OUT[_m] for _m, _ in mutation.SUITES[suite] if _m in mutation.LEFT_OUT]


def test_what_a_suite_leaves_out_is_named_by_the_function(tmp_path, monkeypatch, capsys):
    # decision 34 §A3: what only a server the test starts reaches is generated, not scored -- by --suite alone
    import mutation
    assert mutation.function_of('ipandora.core.mcptest.x_connect') == 'connect'
    assert mutation.function_of('ipandora.core.mcptest.x__plain') == '_plain'
    assert mutation.function_of('ipandora.core.mcptest.xǁSessionǁ_call') == 'Session._call'
    assert mutation.function_of('ipandora.core.cli.xǁCommandNotFoundErrorǁ__init__') == 'CommandNotFoundError.__init__'
    assert mutation.left_out_of('_Tee.send', ('_Tee',)) and mutation.left_out_of('connect', ('connect',))
    assert not mutation.left_out_of('_Teen', ('_Tee',)) and not mutation.left_out_of('Session.translated',
                                                                                    ('Session._call',))
    _listing = '\n'.join([
        '    ipandora.core.mcptest.x_connect__mutmut_1: no tests',
        '    ipandora.core.mcptest.xǁSessionǁ_call__mutmut_12: survived',
        '    ipandora.core.mcptest.x_tool_ok__mutmut_3: killed',
        '    ipandora.core.mcptest.x_tool_ok__mutmut_4: survived',
        '    ipandora.core.mcptest.xǁRecordingǁ_sent__mutmut_2: no tests',
        '    ipandora.core.mcptest.xǁRecordingǁ_sent__mutmut_3: timeout',
        '    ipandora.core.mcptest.x_text__mutmut_1: not checked',
        'some other line'])
    monkeypatch.setattr(mutation.subprocess, 'run', lambda *a, **k: types.SimpleNamespace(stdout=_listing))
    _counts = mutation.counts_without(str(tmp_path), ('connect', 'Session._call'))
    assert {_k: _v for _k, _v in _counts.items() if _v} == {
        'killed': 1, 'survived': 1, 'no_tests': 1, 'timeout': 1, 'total': 5, 'left_out': 2}
    assert mutation.unjudged(_counts) == 1                   # the one not checked: an interrupted run says so
    _ran = []
    monkeypatch.setattr(mutation, 'run', lambda module, tests, as_json, work, left_out: _ran.append(
        (module, left_out)) or (99.0, {}))
    monkeypatch.setattr(mutation, 'WORK', str(tmp_path / 'work'))
    assert mutation.main(['core/mcptest.py', '--tests', 'test/testmcptest']) == 0
    assert mutation.main(['--suite', 'protocols']) == 0
    assert _ran[0] == ('src/ipandora/core/mcptest.py', ())
    assert ('src/ipandora/core/mcptest.py', mutation.LEFT_OUT['core/mcptest.py']) in _ran[1:]
    assert ('src/ipandora/core/cli.py', ()) in _ran[1:]


def test_what_is_left_out_exists():
    # a function renamed would otherwise be scored again -- or, left out by a name that is gone, never noticed
    import mutation
    for _module, _functions in mutation.LEFT_OUT.items():
        with open(os.path.join(mutation.REPO, mutation.resolve(_module)), encoding='utf-8') as fh:
            _source = fh.read()
        for _f in _functions:
            assert re.search(r'^\s*(class|def|async def) {}\b'.format(re.escape(_f.split('.')[-1])), _source,
                             re.MULTILINE), (_module, _f)


def test_a_suite_runs_each_module_and_gates_each(tmp_path, monkeypatch, capsys):
    import mutation
    _scores = {'src/ipandora/core/eval/stats.py': (95, 5), 'src/ipandora/core/eval/standard.py': (85, 15)}
    _ran, _dirs = [], []
    monkeypatch.setattr(mutation, 'work_copy', lambda work=None: _dirs.append(work) or str(tmp_path))
    monkeypatch.setattr(mutation, 'write_scoped_config', lambda module, tests, root=None: _ran.append((module, tests)))
    monkeypatch.setattr(mutation.subprocess, 'run', lambda *a, **k: None)
    monkeypatch.setattr(mutation, 'counts', lambda root=None: dict(zip(
        ('killed', 'survived'), _scores.get(_ran[-1][0], (99, 1))), timeout=0))
    assert mutation.main(['--suite', 'eval', '--min-score', '90']) == 1
    assert [_m for _m, _ in _ran] == [mutation.resolve(_m) for _m, _ in mutation.SUITES['eval']]
    assert [_t for _, _t in _ran] == [_t for _, _t in mutation.SUITES['eval']]
    assert _dirs[:2] == [os.path.join(mutation.WORK, 'stats'), os.path.join(mutation.WORK, 'standard')]
    _err = capsys.readouterr().err
    assert 'src/ipandora/core/eval/standard.py: 变异得分 85.0% 低于要求的 90.0%' in _err and 'stats.py' not in _err
    assert mutation.main(['--suite', 'eval', '--min-score', '80']) == 0
    with pytest.raises(SystemExit):
        mutation.main(['core/eval/stats.py', '--suite', 'eval'])
    with pytest.raises(SystemExit):
        mutation.main(['--suite', 'eval', '--tests', 'test/x'])
    with pytest.raises(SystemExit):
        mutation.main([])


def test_a_single_run_may_follow_a_suite(tmp_path, monkeypatch):
    # CR63: the suite put each module in a marked directory inside an unmarked one, and the
    # next single-module run found that one full, not made here, and refused it
    import mutation
    _repo = tmp_path / 'repo'
    (_repo / 'src' / 'ipandora' / 'core' / 'eval').mkdir(parents=True)
    for _m, _ in mutation.SUITES['eval']:
        (_repo / 'src' / 'ipandora' / _m).write_text('', encoding='utf-8')
    monkeypatch.setattr(mutation, 'REPO', str(_repo))
    monkeypatch.setattr(mutation, 'WORK', str(tmp_path / 'work'))
    monkeypatch.setattr(mutation, 'run', lambda module, tests, as_json, work, left_out: mutation.work_copy(work) and (
        99.0, {}))
    assert mutation.main(['--suite', 'eval']) == 0
    assert os.path.isfile(str(tmp_path / 'work' / 'stats' / mutation.MARKER))
    assert mutation.work_copy() == str(tmp_path / 'work')
    _precious = tmp_path / 'mine'
    (_precious / 'notes.txt').parent.mkdir()
    (_precious / 'notes.txt').write_text('keep me', encoding='utf-8')
    monkeypatch.setattr(mutation, 'WORK', str(_precious))
    with pytest.raises(SystemExit, match='refusing to delete it'):
        mutation.main(['--suite', 'eval'])
    assert (_precious / 'notes.txt').read_text(encoding='utf-8') == 'keep me'


def test_mutation_never_deletes_a_directory_it_did_not_make(tmp_path, monkeypatch):
    import mutation
    _repo = tmp_path / 'repo'
    (_repo / 'src').mkdir(parents=True)
    monkeypatch.setattr(mutation, 'REPO', str(_repo))
    _precious = tmp_path / 'home'
    (_precious / 'notes.txt').parent.mkdir()
    (_precious / 'notes.txt').write_text('keep me', encoding='utf-8')
    with pytest.raises(SystemExit, match='refusing to delete it'):
        mutation.work_copy(str(_precious))
    assert (_precious / 'notes.txt').read_text(encoding='utf-8') == 'keep me'
    _work = mutation.work_copy(str(tmp_path / 'work'))                 # new: made, and marked
    assert os.path.isfile(os.path.join(_work, mutation.MARKER))
    assert mutation.work_copy(_work) == _work                           # its own: recreated
    (tmp_path / 'empty').mkdir()
    assert mutation.work_copy(str(tmp_path / 'empty'))                  # empty: nothing to lose


def test_the_cli_reference_documents_subcommands():
    import check_docs
    _md = check_docs.cli_reference()
    for _sub in ('ipandora eval run', 'ipandora eval selfcheck', 'ipandora eval samples',
                 'ipandora eval agreement'):
        assert '`{}`'.format(_sub) in _md
    assert '`--split`' in _md


def test_the_config_reference_keeps_lists_and_top_level_keys(tmp_path, monkeypatch):
    import check_docs
    _cfg = tmp_path / 'config.yaml'
    _cfg.write_text('log_level: INFO\nhttp:\n  exclude:\n    - a\n    - b\n  retries: 2\n',
                    encoding='utf-8')
    monkeypatch.setattr(check_docs, 'CONFIG', str(_cfg))
    _md = check_docs.config_reference()
    assert '| `log_level` | `INFO` |' in _md
    assert '| `http.exclude` | `[a, b]` |' in _md


def test_the_packaging_check_leaves_the_checkout_alone(tmp_path):
    # needs the build front end from requirements/tools.txt; the test jobs
    # install the runtime lock only, and the packaging job runs the real check
    pytest.importorskip('build.__main__')
    import check_packaging
    _marker = os.path.join(REPO, 'build', 'cr1-marker')
    _made = not os.path.isdir(os.path.dirname(_marker))
    os.makedirs(os.path.dirname(_marker), exist_ok=True)
    open(_marker, 'w').close()
    try:
        check_packaging.build_wheel(str(tmp_path), isolated=False)
        assert os.path.exists(_marker)
    finally:
        os.remove(_marker)
        # an empty build/ left in the checkout is importable as a namespace package `build`: the
        # next run where the build front end is not installed did not skip this test, and failed
        if _made:
            os.rmdir(os.path.dirname(_marker))


# -- npm (M5c: the Appium side of the Android comparison) -------------------------

NPM = 'https://registry.npmjs.org/'


def _npm_project(repo, deps, packages):
    """bench/x with a package.json declaring `deps` and a lock holding `packages`."""
    import json
    _dir = repo / 'bench' / 'x'
    _dir.mkdir(parents=True, exist_ok=True)
    (_dir / 'package.json').write_text(json.dumps({'dependencies': deps}), encoding='utf-8')
    (_dir / 'package-lock.json').write_text(json.dumps({'lockfileVersion': 3, 'packages': dict(
        {'': {'dependencies': deps}}, **packages)}), encoding='utf-8')
    return _dir


def _pkg(name, version='1.0.0', license='MIT', **extra):
    _e = {'version': version, 'license': license, 'resolved': '{}{}/-/x.tgz'.format(NPM, name),
          'integrity': 'sha512-abc'}
    _e.update(extra)
    return 'node_modules/' + name, _e


def test_npm_lock_checks(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, 'REPO', str(tmp_path))
    _npm_project(tmp_path, {'appium': '3.9.0'}, dict([
        _pkg('appium', '3.9.0', 'Apache-2.0'),
        _pkg('fine', license='(WTFPL OR MIT)'),
        _pkg('isaacs', license='BlueOak-1.0.0'),                   # reviewed
        _pkg('parse-listing', '1.1.2', license=None),              # override: MIT in package.json
        ('node_modules/x/node_modules/parse-listing', {             # CR19: a version nobody reviewed
            'version': '9.9.9', 'resolved': NPM + 'parse-listing/-/x.tgz', 'integrity': 'sha512-abc'}),
        _pkg('nohash', integrity='sha1-old'),
        _pkg('elsewhere', resolved='https://evil.example/elsewhere.tgz'),
        _pkg('gpl', license='GPL-3.0'),
        _pkg('unstated', license=None),
        _pkg('sharp-libvips', license='LGPL-3.0-or-later', optional=True),   # never installed
        ('node_modules/appium/node_modules/bundled', {'version': '2.0.0', 'license': 'MIT',
                                                      'inBundle': True}),
    ]))
    _problems, _seen = cc.check_npm_locks()
    assert sorted(_p.split(': ', 1)[1] for _p in _problems) == sorted([
        'nohash@1.0.0 has no sha512 integrity',
        'elsewhere@1.0.0 is not from {} (https://evil.example/elsewhere.tgz)'.format(NPM),
        'license not on the allowlist: gpl@1.0.0 (GPL-3.0)',
        'no license stated: unstated@1.0.0',
        'no license stated: parse-listing@9.9.9',
    ]), _problems
    assert 'sharp-libvips@1.0.0' not in _seen
    assert _seen['bundled@2.0.0'] == 'MIT' and _seen['parse-listing@1.1.2'] == 'MIT'


def test_an_npm_lock_out_of_date_or_missing_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, 'REPO', str(tmp_path))
    _dir = _npm_project(tmp_path, {'appium': '3.9.0'}, dict([_pkg('appium', '3.9.0')]))
    (_dir / 'package.json').write_text('{"dependencies": {"appium": "3.9.1"}}', encoding='utf-8')
    assert any('out of date with package.json' in _p for _p in cc.check_npm_locks()[0])
    (_dir / 'package-lock.json').unlink()
    assert any('has no package-lock.json' in _p for _p in cc.check_npm_locks()[0])


def test_npm_packages_are_declared_by_exact_version(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, 'REPO', str(_fake_repo(tmp_path, '')))
    (tmp_path / 'requirements' / 'bench.in').write_text('Appium-Python-Client==6.0.8\n', encoding='utf-8')
    _npm_project(tmp_path, {'appium': '3.9.0', 'appium-uiautomator2-driver': '^8.7.3'}, {})
    _declared = cc.declared()
    assert _declared['appium'] == ('npm', '3.9.0')
    assert _declared['appium-uiautomator2-driver'] == ('npm', 'NOT AN EXACT VERSION: ^8.7.3')
    assert _declared['appium-python-client'] == ('bench', '==6.0.8')
    # node_modules of a project is never read as a project
    (tmp_path / 'bench' / 'x' / 'node_modules' / 'appium').mkdir(parents=True)
    (tmp_path / 'bench' / 'x' / 'node_modules' / 'appium' / 'package.json').write_text('{}', encoding='utf-8')
    assert cc.npm_projects() == [os.path.join('bench', 'x')]


def test_the_repository_npm_lock_passes():
    assert cc.check_npm_locks()[0] == []


def test_the_npm_security_cutoff_only_ever_moves_the_cutoff_later(monkeypatch):
    import update_locks
    monkeypatch.setattr(update_locks, 'NPM_SECURITY_CUTOFF', {'bench/android': '2026-10-29T00:00:00Z'})
    assert update_locks.npm_cutoff('bench/android', '2026-10-24T00:00:00Z') == '2026-10-29T00:00:00Z'
    assert update_locks.npm_cutoff('bench/android', '2026-11-20T00:00:00Z') == '2026-11-20T00:00:00Z'
    assert update_locks.npm_cutoff('elsewhere', '2026-10-24T00:00:00Z') == '2026-10-24T00:00:00Z'
    # CR19: compared as instants -- as strings, '2026-10-29T06:00:00+08:00' sorts after 'T00:00:00Z'
    assert update_locks.npm_cutoff('bench/android', '2026-10-29T06:00:00+08:00') == '2026-10-29T00:00:00Z'
    assert update_locks.npm_cutoff('bench/android', '2026-10-29T09:00:00+08:00') == '2026-10-29T09:00:00+08:00'
    assert update_locks.npm_command('npm', 'X')[-2:] == ['--before', 'X']
    assert '--ignore-scripts' in update_locks.npm_command('npm', 'X')


AUDIT = {
    'auditReportVersion': 2,
    'vulnerabilities': {
        'glob': {'name': 'glob', 'severity': 'moderate', 'nodes': ['node_modules/glob'],
                 'via': [{'source': 1, 'name': 'glob', 'title': 'traversal', 'range': '>=9.0.0 <=14.0.1',
                          'url': 'https://github.com/advisories/GHSA-3g3m-2fjr-6pw4'}]},
        'appium': {'name': 'appium', 'severity': 'moderate', 'nodes': ['node_modules/appium'],
                   'via': ['glob']},                 # only a dependent: no advisory of its own
    },
    'metadata': {},
}


def test_npm_audit_reads_the_lock_and_names_advisories_by_ghsa(tmp_path, monkeypatch):
    import json
    import subprocess
    monkeypatch.setattr(sr, 'REPO', str(tmp_path))
    _npm_project(tmp_path, {'appium': '3.9.0'}, dict([
        _pkg('appium', '3.9.0'), _pkg('glob', '13.0.6'), _pkg('opt', optional=True)]))
    _calls = []

    def _run(cmd):
        _calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, json.dumps(AUDIT), '')
    monkeypatch.setattr(sr, '_run', _run)
    _deps = sr.npm_audit(os.path.join('bench', 'x'))
    assert _calls[0][:5] == ['npm', 'audit', '--package-lock-only', '--omit=optional', '--json']
    assert [(_n, _v) for _n, _v, _ in _deps] == [('appium', '3.9.0'), ('glob', '13.0.6')]
    assert [_x['id'] for _x in dict((_n, _l) for _n, _v, _l in _deps)['glob']] == ['GHSA-3g3m-2fjr-6pw4']
    assert dict((_n, _l) for _n, _v, _l in _deps)['appium'] == []

    monkeypatch.setattr(sr, '_run', lambda cmd: subprocess.CompletedProcess(cmd, 1, '', 'ENOLOCK'))
    with pytest.raises(sr.ScanError, match='ENOLOCK'):
        sr.npm_audit(os.path.join('bench', 'x'))


NPM_VULN = {'id': 'GHSA-3g3m-2fjr-6pw4', 'aliases': [], 'fix_versions': ['不在 >=9.0.0 <=14.0.1 内的版本']}


def test_an_npm_advisory_blocks_unless_excepted(monkeypatch):
    _scanners(monkeypatch, npm_projects=['bench/android'], npm_vulns=[NPM_VULN])
    _s = sr.assess('python', TODAY)
    assert _s['blocking'] == ['glob 13.0.6 (bench/android/package-lock.json): GHSA-3g3m-2fjr-6pw4']
    _md = sr.render(_s, TODAY.isoformat())
    assert '| 依赖漏洞 | `bench/android/package-lock.json`：Android 对比作业专用' in _md
    assert '2 个包，1 个已知漏洞' in _md

    _scanners(monkeypatch, npm_projects=['bench/android'], npm_vulns=[NPM_VULN], exceptions=[
        {'id': 'GHSA-3g3m-2fjr-6pw4', 'component': 'glob', 'reason': 'r', 'expires': '2026-12-07'}])
    assert sr.assess('python', TODAY)['blocking'] == []


def test_an_npm_lock_problem_blocks_and_is_shown(monkeypatch):
    _scanners(monkeypatch, npm_problems=['bench/x/package-lock.json: gpl@1 (GPL-3.0)'])
    _s = sr.assess('python', TODAY)
    assert 'bench/x/package-lock.json: gpl@1 (GPL-3.0)' in _s['blocking']
    assert '| npm 锁文件 |' in sr.render(_s, TODAY.isoformat()) and '1 处问题' in sr.render(_s, TODAY.isoformat())


def test_the_bench_environment_is_license_checked_when_given(monkeypatch):
    _scanners(monkeypatch, licenses={'selenium': {'version': '4.51.0', 'license': 'GPL-3.0',
                                                  'allowed': False}})
    _blocking = sr.assess('python', TODAY, bench_python='bench-python')['blocking']
    assert any('(bench): selenium' in _b for _b in _blocking)
    assert '<summary>Android 对比作业专用（Python）' in sr.render(
        sr.assess('python', TODAY, bench_python='b'), TODAY.isoformat())
    assert 'Android 对比作业专用（Python）' not in sr.render(sr.assess('python', TODAY), TODAY.isoformat())


def test_a_python_security_cutoff_moves_one_package_only_and_only_later(monkeypatch):
    import update_locks
    monkeypatch.setattr(update_locks, 'PYTHON_SECURITY_CUTOFF', {'semver': '2026-11-27T00:00:00Z'})
    _cmd = update_locks.command('uv', ['setup.py'], ['ai'], 'ci.txt', '2026-11-18T00:00:00Z')
    _at = _cmd.index('--exclude-newer-package')
    assert _cmd[_at + 1] == 'semver=2026-11-27T00:00:00Z'
    assert _cmd[_cmd.index('--exclude-newer') + 1] == '2026-11-18T00:00:00Z'       # everything else as before
    # once the default cutoff passes it, it does nothing
    assert '--exclude-newer-package' not in update_locks.command('uv', ['setup.py'], [], 'ci.txt',
                                                                  '2026-12-01T00:00:00Z')
    # compared as instants: 2026-11-27T06:00:00+08:00 is 2026-11-26T22:00Z, before the cutoff
    assert '--exclude-newer-package' in update_locks.command('uv', ['setup.py'], [], 'ci.txt',
                                                              '2026-11-27T06:00:00+08:00')
    assert update_locks.python_security_flags('2026-11-27T00:00:00Z') == []


def test_an_upgrade_that_did_not_happen_is_said(monkeypatch, tmp_path):
    """`--upgrade-package boto3` left it where it was and reported success (CR87)."""
    import update_locks
    monkeypatch.setattr(update_locks, 'REQ', str(tmp_path))
    monkeypatch.setattr(update_locks, 'LOCKS', {'ci.txt': None, 'ci-noai.txt': None})
    (tmp_path / 'ci.txt').write_text('boto3==1.43.117 \\\n    --hash=x\nsoupsieve==2.10 ; python_version < "3.12"\n'
                                     'soupsieve==4.0 ; python_version >= "3.12"\nTyping_Inspection==0.4.4 \\\n'
                                     '# via boto3-stubs==9\nboto3-stubs==9\n', encoding='utf-8')
    (tmp_path / 'ci-noai.txt').write_text('typing-inspection==0.4.4 \\\n', encoding='utf-8')
    assert update_locks.pinned('soupsieve') == {'ci.txt': ['2.10', '4.0']}
    _before = {_n: update_locks.pinned(_n) for _n in ('boto3', 'typing-inspection', 'nope')}
    assert _before['boto3'] == {'ci.txt': ['1.43.117']}
    (tmp_path / 'ci-noai.txt').write_text('typing-inspection==0.4.5 \\\n', encoding='utf-8')
    _lines = update_locks.what_moved(_before)
    assert _lines[0].startswith('boto3: NOT upgraded, still 1.43.117')
    assert _lines[1:] == ['typing-inspection: 0.4.4 -> 0.4.5 (ci-noai.txt)', 'nope: in no lock']


def test_nothing_uses_what_the_pillow_exception_says_nothing_uses():
    """docs/security/exceptions.md, CVE-2026-137940: only ImageMath. Goes with the exception (CR87)."""
    with open(os.path.join(REPO, 'docs', 'security', 'exceptions.md'), encoding='utf-8') as _f:
        if 'CVE-2026-137940' not in _f.read():
            pytest.fail('the exception is gone: remove this test')
    _uses = []
    for _dir, _, _files in os.walk(os.path.join(REPO, 'src')):
        for _name in _files:
            if _name.endswith('.py'):
                with open(os.path.join(_dir, _name), encoding='utf-8') as _f:
                    if 'ImageMath' in _f.read():
                        _uses.append(os.path.join(_dir, _name))
    assert not _uses


def test_lock_upgrades_go_through_the_cooldown_in_every_lock():
    # uv keeps what a lock already pins: without these flags nothing is ever upgraded, and
    # dependabot -- the only other way -- edits ci.txt alone, against other packages' bounds
    import update_locks
    _base = update_locks.command('uv', ['setup.py'], ['ai'], 'ci.txt', '2026-10-26T00:00:00Z')
    assert '--upgrade' not in _base and '--upgrade-package' not in _base
    _all = update_locks.command('uv', ['setup.py'], ['ai'], 'ci.txt', '2026-10-26T00:00:00Z', upgrade=True)
    assert _all[-1] == '--upgrade' and '--exclude-newer' in _all
    _some = update_locks.command('uv', ['setup.py'], [], 'ci.txt', '2026-10-26T00:00:00Z',
                                 packages=['boto3', 'botocore'])
    assert _some[-4:] == ['--upgrade-package', 'boto3', '--upgrade-package', 'botocore']
    with pytest.raises(SystemExit):
        update_locks.main(['--upgrade', '--upgrade-package', 'boto3'])


def _pins(name: str) -> dict:
    """package -> the versions a lock under requirements/ pins it at (one per marker branch)."""
    _pins = {}
    with open(os.path.join(REPO, 'requirements', name), encoding='utf-8') as _f:
        for _line in _f:
            _m = re.match(r'([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)', _line)
            if _m:
                _pins.setdefault(_m.group(1).lower().replace('_', '-'), set()).add(_m.group(2))
    return _pins


def test_the_tools_lock_keeps_the_runtime_lock_pins():
    # AGENTS.md installs both into one environment. Resolved on their own, tools.txt
    # pinned certifi older than selenium needs and python-dateutil past botocore's
    # bound, and installing it changed what the tests ran against (CR72)
    _ci, _tools = _pins('ci.txt'), _pins('tools.txt')
    assert len(_ci) > 100 and len(_tools) > 50              # the files were read
    _shared = sorted(set(_ci) & set(_tools))
    assert 'certifi' in _shared and 'python-dateutil' in _shared
    _moved = {_p: (_tools[_p], _ci[_p]) for _p in _shared if not _tools[_p] <= _ci[_p]}
    assert not _moved, 'run scripts/update_locks.py --only tools.txt: {}'.format(_moved)


def test_the_tools_lock_is_resolved_under_the_runtime_lock():
    import update_locks
    _cmd = update_locks.command('uv', ['requirements/tools.in'], [], 'tools.txt', '2026-10-26T00:00:00Z')
    assert _cmd[_cmd.index('--constraint') + 1] == 'requirements/ci.txt'
    assert '--constraint' not in update_locks.command('uv', ['setup.py'], ['ai'], 'ci.txt', '2026-10-26T00:00:00Z')
    # the runtime lock is regenerated before the lock that follows it
    _order = list(update_locks.LOCKS)
    for _output, _under in update_locks.CONSTRAINTS.items():
        for _lock in _under:
            assert _order.index(os.path.basename(_lock)) < _order.index(_output)


def _order_dependent(tmp_path):
    """Two test files: the second passes only if the first ran before it in the same process."""
    (tmp_path / 'test_a.py').write_text("import os\n\n\ndef test_sets():\n    os.environ['FLAKES_DEMO'] = '1'\n")
    (tmp_path / 'test_b.py').write_text("import os\n\n\ndef test_reads():\n    assert os.environ.get('FLAKES_DEMO')\n")


def _seed_where(first):
    import random
    for _seed in range(1, 100):
        _files = ['test_a.py', 'test_b.py']
        random.Random(_seed).shuffle(_files)          # what the plugin does first, with the same seed
        if _files[0] == first:
            return _seed


def test_flakes_finds_a_test_that_needs_another_to_run_first(tmp_path, capsys, monkeypatch):
    import flakes
    monkeypatch.delenv('FLAKES_DEMO', raising=False)
    _order_dependent(tmp_path)
    assert flakes.main([str(tmp_path), '--seed', str(_seed_where('test_b.py'))]) == 1
    _out = capsys.readouterr().out
    assert '1 个用例在 1 轮里失败过' in _out and 'test_b.py::test_reads' in _out
    assert 'shuffled, seed {}'.format(_seed_where('test_b.py')) in _out        # printed, to run that order again
    # and what failed, as pytest put it: a failure under load is not brought back by a seed (A4 of decision 33)
    assert '_ test_reads _' in _out and ">       assert os.environ.get('FLAKES_DEMO')" in _out
    assert _out.index('_ test_reads _') < _out.index('1 个用例在 1 轮里失败过')
    # the order that hides it passes, and says so
    assert flakes.main([str(tmp_path), '--seed', str(_seed_where('test_a.py'))]) == 0
    assert '1 轮都通过' in capsys.readouterr().out


def test_flakes_prints_the_details_of_ten_failures_a_round(tmp_path, capsys):
    # CR77: a round where everything failed -- no browser, a broken install -- printed every traceback
    import flakes
    (tmp_path / 'test_all.py').write_text("import pytest\n\n\n@pytest.mark.parametrize('i', range(12))\n"
                                          "def test_x(i):\n    assert i == 'MARK{}'.format(i)\n")
    assert flakes.main([str(tmp_path), '--seed', '1']) == 1
    _out = capsys.readouterr().out
    assert len(re.findall(r'^_{3,} test_x\[\d+\] _{3,}$', _out, re.MULTILINE)) == flakes.DETAILED == 10
    assert '另有 2 个失败的详细输出没有打印' in _out
    assert _out.count('12 个用例在 1 轮里失败过') == 1 and _out.count('test_all.py::test_x[') == 24


def test_flakes_checks_its_arguments(capsys):
    import flakes
    with pytest.raises(SystemExit):
        flakes.main(['--shuffled', '-1'])
    with pytest.raises(SystemExit):
        flakes.main(['--workers', '0'])


def test_flakes_names_a_parametrised_test_whole_and_reads_a_round_that_only_skipped(tmp_path, capsys):
    import flakes
    (tmp_path / 'test_sp.py').write_text("import pytest\n\n\n@pytest.mark.parametrize('t', ['5 passed, 1 failed', 'ok'])\n"
                                         "def test_x(t):\n    assert t == 'ok'\n")
    assert flakes.main([str(tmp_path / 'test_sp.py'), '--seed', '1']) == 1
    assert 'test_sp.py::test_x[5 passed, 1 failed]' in capsys.readouterr().out      # CR27: was cut at the space
    (tmp_path / 'skip').mkdir()
    (tmp_path / 'skip' / 'test_s.py').write_text("import pytest\n\n\ndef test_s():\n    pytest.skip('no env')\n")
    assert flakes.main([str(tmp_path / 'skip'), '--seed', '1']) == 0
    _out = capsys.readouterr().out
    assert '1 skipped' in _out and 'no summary' not in _out


class TestPrivateBlocklist:
    """check_secrets.py: values the repository must never hold again, listed outside it."""

    def _run(self, tmp_path, monkeypatch, text, env='', file_text=None):
        import check_secrets
        monkeypatch.setenv(check_secrets.BLOCKLIST_VAR, env)
        _list = tmp_path / 'blocklist'
        monkeypatch.delenv(check_secrets.BLOCKLIST_FILE_VAR, raising=False)
        monkeypatch.setattr(check_secrets, 'BLOCKLIST_FILE', str(tmp_path / 'none'))       # not this machine's
        if file_text is not None:
            _list.write_text(file_text)
            monkeypatch.setenv(check_secrets.BLOCKLIST_FILE_VAR, str(_list))
        _f = tmp_path / 'doc.md'
        _f.write_text(text)
        return check_secrets.main([str(_f)])

    def test_a_listed_value_anywhere_in_a_line_blocks(self, tmp_path, monkeypatch, capsys):
        assert self._run(tmp_path, monkeypatch, 'mirror: Mirrors.Acme-Corp-Demo.example # pragma: allowlist secret\n',
                         env='acme-corp-demo.example') == 1
        _err = capsys.readouterr().err
        assert 'private blocklist (entry 1)' in _err
        assert 'acme' not in _err.lower()                 # a hit never prints the value

    def test_from_the_file_too_with_comments_and_short_entries_ignored(self, tmp_path, monkeypatch, capsys):
        assert self._run(tmp_path, monkeypatch, 'the svc-ci-demo account\n',
                         file_text='# former employer\nab\nsvc-ci-demo\n') == 1
        assert 'entry 1' in capsys.readouterr().err
        assert self._run(tmp_path, monkeypatch, 'an ab test\n', file_text='ab\n') == 0

    def test_no_list_no_extra_check(self, tmp_path, monkeypatch, capsys):
        assert self._run(tmp_path, monkeypatch, 'mirrors.acme-corp-demo.example\n') == 0
        assert 'no private blocklist' in capsys.readouterr().err      # says so, rather than passing in silence

    def test_a_list_asked_for_that_is_not_there_is_an_error(self, tmp_path, monkeypatch, capsys):
        import check_secrets
        monkeypatch.setenv(check_secrets.BLOCKLIST_VAR, 'acme-corp-demo.example')
        monkeypatch.setenv(check_secrets.BLOCKLIST_FILE_VAR, str(tmp_path / 'gone'))
        _f = tmp_path / 'doc.md'
        _f.write_text('nothing\n')
        assert check_secrets.main([str(_f)]) == 2
        assert 'no such file' in capsys.readouterr().err
        monkeypatch.setenv(check_secrets.BLOCKLIST_FILE_VAR, '')      # a CI variable that is not set
        assert check_secrets.main([str(_f)]) == 0

    def test_standard_input_with_the_blocklist_alone(self, tmp_path, monkeypatch, capsys):
        # CR28: a pull request's title, description and commit messages, piped in by CI
        import io
        import check_secrets
        monkeypatch.setenv(check_secrets.BLOCKLIST_VAR, 'acme-corp-demo.example')
        monkeypatch.delenv(check_secrets.BLOCKLIST_FILE_VAR, raising=False)
        monkeypatch.setattr('sys.stdin', io.StringIO('docs: drop the mirror\n\nwas Mirrors.ACME-corp-demo.example\n'))
        assert check_secrets.main(['--blocklist-only', '-']) == 1
        _err = capsys.readouterr().err
        assert '<standard input>:3:' in _err and 'entry 1' in _err and 'acme' not in _err.lower()
        # prose about a password is not a hardcoded one: only the list applies
        monkeypatch.setattr('sys.stdin', io.StringIO('fix: password = "hunter2hunter2" no longer logged\n'))  # pragma: allowlist secret
        assert check_secrets.main(['--blocklist-only', '-']) == 0
        monkeypatch.setattr('sys.stdin', io.StringIO('password = "hunter2hunter2"\n'))  # pragma: allowlist secret
        assert check_secrets.main(['-']) == 1

    def test_ci_reads_the_pull_request_text_through_env(self):
        # a title is written by whoever opens the pull request: never spliced into a shell script
        import yaml
        _ci = yaml.safe_load(open(os.path.join(REPO, '.github', 'workflows', 'ci.yml'), encoding='utf-8'))
        _steps = [_s for _j in _ci['jobs'].values() for _s in _j.get('steps', [])
                  if 'blocklist-only' in str(_s.get('run', ''))]
        assert len(_steps) == 1
        assert 'github.event' not in _steps[0]['run']
        assert _steps[0]['env']['PR_TITLE'] == '${{ github.event.pull_request.title }}'
        assert 'secrets.SECRET_BLOCKLIST' in _steps[0]['env']['IPANDORA_SECRET_BLOCKLIST']


# -- every branch of a universal lock is audited (2026-12-06) -----------------------------------------

UNIVERSAL = '''\
filelock==4.1.0 ; python_full_version < '3.11' \\
    --hash=sha256:aaaa \\
    --hash=sha256:bbbb
    # via cachecontrol
filelock==4.2.4 ; python_full_version >= '3.11' \\
    --hash=sha256:cccc
    # via cachecontrol
idna==3.11 \\
    --hash=sha256:dddd
pycparser==3.12 ; implementation_name != 'PyPy' and os_name == 'nt' \\
    --hash=sha256:eeee
'''


def test_every_version_a_lock_pins_is_in_some_variant():
    # pip-audit skips a line whose marker does not match the interpreter it runs on: the scan, on 3.12,
    # never looked at what Python 3.10 installs -- pillow 12.3.0 with 62 advisories among it
    import security_report
    _variants = security_report.variants(UNIVERSAL)
    assert _variants == [
        'filelock==4.1.0 \\\n    --hash=sha256:aaaa \\\n    --hash=sha256:bbbb\n'
        'idna==3.11 \\\n    --hash=sha256:dddd\n'
        'pycparser==3.12 \\\n    --hash=sha256:eeee\n',
        'filelock==4.2.4 \\\n    --hash=sha256:cccc\n',
    ]


def test_a_line_the_scan_cannot_read_stops_it():
    # `name @ url` was dropped without a word, and its hashes joined the package above it (CR48)
    import security_report
    with pytest.raises(security_report.ScanError, match="line 3 of a lock is not `name==version`"):
        security_report.variants('idna==3.11 \\\n    --hash=sha256:aa\nmypkg @ https://example.invalid/m.tar.gz \\\n'
                                 '    --hash=sha256:bb\n')
    assert security_report.variants('# a comment\n\nidna==3.11\n') == ['idna==3.11\n']


def test_the_audit_reads_every_variant(monkeypatch, tmp_path):
    import security_report
    _seen = []

    def _fake(path, lock):
        _text = open(path, encoding='utf-8').read()
        _seen.append(_text)
        return [(security_report.check_components.norm(_l.split('==')[0]), _l.split('==')[1].split()[0], [])
                for _l in _text.splitlines() if '==' in _l]
    monkeypatch.setattr(security_report, '_audit_file', _fake)
    _lock = tmp_path / 'universal.txt'
    _lock.write_text(UNIVERSAL, encoding='utf-8')
    _found = security_report.audit(str(_lock))
    # both versions of filelock: the one Python 3.10 installs is not left out
    assert [(_n, _v) for _n, _v, _ in _found] == [('filelock', '4.1.0'), ('filelock', '4.2.4'), ('idna', '3.11'),
                                                  ('pycparser', '3.12')]
    assert len(_seen) == 2 and all(';' not in _l for _t in _seen for _l in _t.splitlines() if '==' in _l)


def test_no_lock_is_resolved_for_a_python_the_package_does_not_support():
    import update_locks
    _setup = open(os.path.join(REPO, 'setup.py'), encoding='utf-8').read()
    assert "python_requires='>={}'".format(update_locks.PYTHON_FLOOR) in _setup


# -- ways of writing a test that fail beside another run (scripts/check_test_patterns.py, decision 34 §A4) --

# What A4 of decision 33 took out of test/ (#269), as it was: each failed only with a second run on the machine.
BEFORE_269 = {
    'kill_by_a_fixed_name': '''
import subprocess

def test_late(shop):
    subprocess.run(['pkill', '-f', 'bytes..108, 97, 116, 101'], check=False)
''',
    'a_closed_port_as_one_nobody_listens_on': '''
import socket

def closed_port() -> str:
    with socket.socket() as _s:
        _s.bind(('127.0.0.1', 0))
        return '127.0.0.1:{}'.format(_s.getsockname()[1])
''',
    'the_same_inside_a_test': '''
import socket

def test_unreachable():
    with socket.socket() as _sock:
        _sock.bind(('127.0.0.1', 0))
        _target = '127.0.0.1:{}'.format(_sock.getsockname()[1])
    rpc.channel(_target).unary_unary('/shop.Pay/Charge')(b'', timeout=5)
''',
}


def _patterns(tmp_path, source, name='test_x.py'):
    import check_test_patterns as ctp
    _file = tmp_path / name
    _file.write_text(source, encoding='utf-8')
    return [(_l, _w, _r) for _l, _w, _r in ctp.findings_in(_file)]


@pytest.mark.parametrize('name', sorted(BEFORE_269))
def test_what_decision_33_took_out_fails_the_check(tmp_path, capsys, name):
    import check_test_patterns as ctp
    _file = tmp_path / 'test_{}.py'.format(name)
    _file.write_text(BEFORE_269[name], encoding='utf-8')
    assert ctp.main([str(_file)]) == 1
    assert 'test_{}.py:'.format(name) in capsys.readouterr().err


def test_test_is_clean_or_says_why():
    import check_test_patterns as ctp
    assert ctp.main([os.path.join(REPO, 'test')]) == 0


def test_what_is_a_fixed_name(tmp_path):
    # test-pattern ok: a test of the check itself -- the commands are text it reads, never run
    _found = _patterns(tmp_path, '''
import subprocess, uuid
HOG = 'while :; do :; done'
MINE = '-9'

def test_a():
    _mark = 'late-' + uuid.uuid4().hex
    subprocess.run(['pkill', '-f', _mark])                      # this run's own: fine
    subprocess.run(['/usr/bin/pkill', '-f', HOG])               # a module constant: every run's
    subprocess.run(('killall', 'python'))
    subprocess.run('pkill -f "sleep 60"', shell=True)
    subprocess.run(['sh', '-c', 'true; killall -9 httpd'])
    subprocess.run(['pkill', MINE, _mark])                      # an option, then this run's own
    assert 'pkill -f qemu' in calls                             # a script read, not run
    names = ('docker', 'pkill')
''')
    assert [(_l, _w) for _l, _w, _ in _found] == [
        (9, 'pkill by a fixed name'), (10, 'killall by a fixed name'),
        (11, 'a shell command that kills by a fixed name'), (12, 'a shell command that kills by a fixed name')]


def test_what_is_a_port_closed_again(tmp_path):
    _found = _patterns(tmp_path, '''
import socket
from socket import socket as sock
_HELD = []

def held():
    _s = socket.socket()
    _s.bind(('127.0.0.1', 0))
    _HELD.append(_s)                                            # stays bound: nobody else is given it
    return _s.getsockname()[1]

def listening():
    with socket.socket() as _s:
        _s.bind(('127.0.0.1', 0))
        _s.listen(1)
        return serve(_s)

def closed():
    _s = sock()
    _s.bind(('', 0))
    _port = _s.getsockname()[1]
    _s.close()
    return _port

def a_given_port():
    with socket.socket() as _s:
        _s.bind(('127.0.0.1', 8080))
''')
    assert [(_l, _w) for _l, _w, _ in _found] == [(20, 'a free port closed again with close()')]


def test_a_reason_on_the_line_or_above_and_only_with_words(tmp_path, capsys):
    import check_test_patterns as ctp
    # test-pattern ok: a test of the check itself -- the commands are text it reads, never run
    _source = '''
import socket, subprocess

def a():
    with socket.socket() as _s:
        # test-pattern ok: handed to the server the fixture starts, which binds it itself
        _s.bind(('127.0.0.1', 0))
        return _s.getsockname()[1]

def b():
    subprocess.run(['pkill', '-f', 'mine'])  # test-pattern ok: the emulator is this job's alone
'''
    assert [_r for _, _, _r in _patterns(tmp_path, _source)] == [
        'handed to the server the fixture starts, which binds it itself', "the emulator is this job's alone"]
    assert ctp.main([str(tmp_path / 'test_x.py')]) == 0
    assert '带理由：' in capsys.readouterr().out
    _patterns(tmp_path, _source.replace("the emulator is this job's alone", 'ok'))
    assert ctp.main([str(tmp_path / 'test_x.py')]) == 1
    assert '后面要写明理由' in capsys.readouterr().err


class TestWhatCR84Found:
    """docs/design/reviews/84-CR84.md: each failed on #287's check."""

    def test_a_fixed_name_however_it_is_written(self, tmp_path):
        _found = _patterns(tmp_path, '''
import subprocess, uuid

def test_a():
    _name = 'my-server'
    subprocess.run(['pkill', '-f', _name])
    subprocess.run(f'pkill -f my-server', shell=True)

def test_b():
    _name = 'my-server'
    _name = _name + uuid.uuid4().hex                            # rebound: not a constant any more
    subprocess.run(['pkill', '-f', _name])
    for _each in ('a', 'b'):
        subprocess.run(['pkill', '-f', _each])                  # a loop's: let through
    subprocess.run(f'pkill -f {_name}', shell=True)
''')
        assert [(_l, _w) for _l, _w, _ in _found] == [
            (6, 'pkill by a fixed name'), (7, 'a shell command that kills by a fixed name')]

    def test_a_port_held_while_it_is_used_is_not_one_closed_again(self, tmp_path):
        _found = _patterns(tmp_path, '''
import contextlib, socket, pytest

@pytest.fixture
def held_until_the_end():
    _s = socket.socket()
    _s.bind(('127.0.0.1', 0))
    yield _s.getsockname()[1]
    _s.close()

def test_used_inside_the_block():
    with socket.socket() as _s:
        _s.bind(('127.0.0.1', 0))
        expect_refused(_s.getsockname()[1])

def closing():
    with contextlib.closing(socket.socket()) as _s:
        _s.bind(('127.0.0.1', 0))
        return _s.getsockname()[1]

def ipv6():
    with socket.socket(socket.AF_INET6) as _s:
        _s.bind(('::1', 0, 0, 0))
        _port = _s.getsockname()[1]
    return _port
''')
        assert [(_l, _w) for _l, _w, _ in _found] == [
            (18, 'a free port closed again at the end of the with block'),
            (23, 'a free port closed again at the end of the with block')]


# -- every judgement is tested with nothing to judge (scripts/check_judgements.py, decision 36 §A3) --

def _tree(tmp_path, source, test=''):
    (tmp_path / 'src' / 'ipandora' / 'core').mkdir(parents=True, exist_ok=True)
    (tmp_path / 'test').mkdir(exist_ok=True)
    (tmp_path / 'src' / 'ipandora' / 'core' / 'x.py').write_text(source, encoding='utf-8')
    (tmp_path / 'test' / 'test_x.py').write_text(test, encoding='utf-8')
    return str(tmp_path)


def test_every_judgement_of_this_tree_has_its_test(capsys):
    import check_judgements
    assert check_judgements.main([]) == 0, capsys.readouterr().err


def test_taking_any_one_of_the_tests_away_fails_the_gate():
    import check_judgements as cj
    _found, (_covered, _marks) = cj.judgements(cj.REPO), cj.answers(cj.REPO)
    assert not _marks and len(_covered) > 60
    _ai = os.path.isdir(os.path.join(cj.REPO, 'src', 'ipandora', 'ai'))
    assert not cj.problems(_found, _covered, ai=_ai)
    for _name in set(_covered) & set(_found):
        _without = {_k: _v for _k, _v in _covered.items() if _k != _name}
        assert any(_name + ' gives a judgement' in _p for _p in cj.problems(_found, _without, ai=_ai)), _name


@pytest.mark.parametrize('source,found', [
    ('def f() -> Check: ...', ['f']), ("def f() -> 'List[Check]': ...", ['f']),
    ('def f() -> Optional[Graded]: ...', ['f']), ('def f():\n    return check.Check(name="a", ok=True)', ['f']),
    ('def f():\n    return [gap("a")]', ['f']), ('class A:\n    def f(self):\n        return failed("a")', ['A.f']),
    ('class A:\n    def __eq__(self, o) -> Check: ...', ['A.__eq__']),
    ('try:\n    x = 1\nexcept ImportError:\n    def f() -> Check: ...', []),
    ('if True:\n    def f() -> Check: ...', ['f']), ('async def f() -> Check: ...', ['f']),
    # through a private one, or through two; not through a public one, which has its own test
    ('def _g():\n    return Check()\ndef f():\n    return _g()', ['f']),
    ('def _g():\n    return Check()\ndef _h():\n    return _g()\ndef f():\n    return _h()', ['f']),
    ('class A:\n    def _g(self):\n        return Check()\n    def f(self):\n        return self._g()', ['A.f']),
    ('def g():\n    return Check()\ndef f():\n    return g()', ['g']),
    ('def f(r):\n    return r.failed()', []), ('def f():\n    return check.failed("a")', ['f']),
    ('def _f() -> Check: ...', []), ('class _A:\n    def f(self) -> Check: ...', []),
    ('def f(c: Check) -> bool: ...', []), ('def f() -> int:\n    return 1', [])])
def test_what_counts_as_a_judgement(tmp_path, source, found):
    import check_judgements as cj
    assert sorted(cj.judgements(_tree(tmp_path, source))) == ['ipandora.core.x:' + _n for _n in found]


GOOD = """
from test.nothing import nothing_to_judge

@nothing_to_judge('ipandora.core.x:f')
def test_f():
    assert not f([])
"""


@pytest.mark.parametrize('test,said', [
    (GOOD, ''), ('', 'no test says'), (GOOD.replace('x:f', 'x:g'), 'no judgement of the framework'),
    (GOOD.replace('assert not f([])', 'f([])'), 'asserts nothing'), (GOOD.replace('f([])', 'h([])'), 'never uses f'),
    (GOOD.replace('def test_f', 'def helper'), 'is not a test'), (GOOD.replace("'ipandora.core.x:f'", 'NAME'), 'string literals')])
def test_a_mark_has_to_be_on_a_test_that_asks(tmp_path, capsys, monkeypatch, test, said):
    import check_judgements as cj
    monkeypatch.setattr(cj, 'EXEMPT', {})
    monkeypatch.setattr(cj.problems, '__defaults__', ({}, True))
    assert cj.main(['--root', _tree(tmp_path, 'def f(x) -> Check: ...', test)]) == (1 if said else 0)
    assert said in capsys.readouterr().err


def test_an_exemption_that_names_nothing_is_said():
    import check_judgements as cj
    assert cj.problems({}, {}, {'ipandora.core.x:gone': 'why'}) == ['EXEMPT names ipandora.core.x:gone, which is not there any more']
    assert cj.problems({}, {'ipandora.ai.judge:x': ['a:1']}, {}, ai=False) == []
