# -*- coding: utf-8 -*-
"""
scripts/ci_changes.py and the CI workflow that reads it: a pull request runs
what its change can break, main runs everything.
"""
import os
import subprocess
import sys

import pytest
import yaml

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO, 'scripts'))

import ci_changes  # noqa: E402

NONE = {'code': False, 'android': False, 'chaos_mesh': False, 'netem': False, 'kafka': False}


class TestWhatAChangeRuns:

    @pytest.mark.parametrize('files, true', [
        (['docs/guide/ios.md', 'README.md', 'llms.txt'], set()),
        (['docs/design/reviews/29-CR29.md'], set()),
        (['src/ipandora/core/triage/rules.py'], {'code'}),
        (['src/ipandora/core/android.py'], {'code', 'android'}),
        (['src/ipandora/core/perf.py'], {'code', 'android'}),
        (['test/testandroid/test_on_emulator.py', 'docs/guide/android.md'], {'code', 'android'}),
        (['src/ipandora/core/faults.py'], {'code', 'chaos_mesh', 'netem'}),
        (['test/testfaults/kind/setup.sh'], {'code', 'chaos_mesh'}),
        (['src/ipandora/core/netem.py'], {'code', 'netem', 'kafka'}),
        (['test/testkafka/test_kafka.py'], {'code', 'kafka'}),
        # the leak scan plants credentials in Kafka messages too: the kafka job runs it on a broker
        (['src/ipandora/core/report/redact.py'], {'code', 'kafka'}),
        (['test/testsecurity/test_published_outputs.py'], {'code', 'kafka'}),
        (['src/ipandora/core/ios.py', 'test/testios/test_ios.py'], {'code'}),
    ])
    def test_by_what_it_touches(self, files, true):
        assert {_k for _k, _v in ci_changes.decide(files).items() if _v} == true

    @pytest.mark.parametrize('path', ['.github/workflows/ci.yml', 'scripts/ci_changes.py', 'requirements/ci.txt',
                                      'requirements/ci-noai.txt', 'setup.py', 'setup.cfg', 'pyproject.toml'])
    def test_what_every_job_runs_on_runs_them_all(self, path):
        assert ci_changes.decide(['docs/x.md', path]) == ci_changes.everything()

    def test_nothing_changed_is_documentation(self):
        assert ci_changes.decide([]) == NONE and ci_changes.decide(['']) == NONE


def _main(monkeypatch, capsys, **env):
    for _k in ('GITHUB_EVENT_NAME', 'BASE_SHA', 'HEAD_SHA'):
        monkeypatch.delenv(_k, raising=False)
    for _k, _v in env.items():
        monkeypatch.setenv(_k, _v)
    assert ci_changes.main() == 0
    return dict(_l.split('=', 1) for _l in capsys.readouterr().out.splitlines())


class TestInCI:

    def test_main_and_a_run_by_hand_get_everything(self, monkeypatch, capsys):
        for _event in ('push', 'workflow_dispatch', ''):
            assert _main(monkeypatch, capsys, GITHUB_EVENT_NAME=_event) == {_k: 'true' for _k in NONE}

    def test_when_git_cannot_tell_everything_runs(self, monkeypatch, capsys, tmp_path):
        monkeypatch.chdir(tmp_path)                       # not a repository
        assert _main(monkeypatch, capsys, GITHUB_EVENT_NAME='pull_request', BASE_SHA='abc',
                     HEAD_SHA='def') == {_k: 'true' for _k in NONE}
        assert _main(monkeypatch, capsys, GITHUB_EVENT_NAME='pull_request') == {_k: 'true' for _k in NONE}

    def test_a_pull_request_from_its_merge_base(self, monkeypatch, capsys, tmp_path):
        def git(*args):
            return subprocess.run(['git', *args], cwd=tmp_path, check=True, capture_output=True, text=True,
                                  env=dict(os.environ, GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1',
                                           GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
                                           GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid')
                                  ).stdout.strip()
        git('init', '-q', '-b', 'main')
        (tmp_path / 'README.md').write_text('a')
        git('add', '.')
        git('commit', '-qm', 'base')
        _base = git('rev-parse', 'HEAD')
        git('checkout', '-qb', 'pr')
        (tmp_path / 'docs').mkdir()
        (tmp_path / 'docs' / 'x.md').write_text('b')
        git('add', '.')
        git('commit', '-qm', 'docs')
        _head = git('rev-parse', 'HEAD')
        # main moves on in code after the branch: not the pull request's change
        git('checkout', '-q', 'main')
        (tmp_path / 'setup.py').write_text('c')
        git('add', '.')
        git('commit', '-qm', 'main moved')
        monkeypatch.chdir(tmp_path)
        assert _main(monkeypatch, capsys, GITHUB_EVENT_NAME='pull_request', BASE_SHA=git('rev-parse', 'HEAD'),
                     HEAD_SHA=_head) == {_k: 'false' for _k in NONE}
        assert _base

    def test_a_moved_file_counts_where_it_was(self, monkeypatch, capsys, tmp_path):
        # CR31: git diff detects renames by default and lists only the new path, so moving
        # core/android.py into a subdirectory skipped the Android acceptance job
        def git(*args):
            return subprocess.run(['git', *args], cwd=tmp_path, check=True, capture_output=True, text=True,
                                  env=dict(os.environ, GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1',
                                           GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
                                           GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid')
                                  ).stdout.strip()
        git('init', '-q', '-b', 'main')
        (tmp_path / 'src' / 'ipandora' / 'core').mkdir(parents=True)
        (tmp_path / 'src' / 'ipandora' / 'core' / 'android.py').write_text(''.join(
            'line {}\n'.format(_i) for _i in range(50)))
        git('add', '.')
        git('commit', '-qm', 'base')
        _base = git('rev-parse', 'HEAD')
        git('checkout', '-qb', 'pr')
        (tmp_path / 'src' / 'ipandora' / 'core' / 'mobile').mkdir()
        git('mv', 'src/ipandora/core/android.py', 'src/ipandora/core/mobile/android.py')
        git('commit', '-qm', 'move')
        monkeypatch.chdir(tmp_path)
        assert 'src/ipandora/core/android.py' in ci_changes.changed(_base, git('rev-parse', 'HEAD'))
        assert _main(monkeypatch, capsys, GITHUB_EVENT_NAME='pull_request', BASE_SHA=_base,
                     HEAD_SHA=git('rev-parse', 'HEAD'))['android'] == 'true'


@pytest.fixture(scope='module')
def ci():
    return yaml.safe_load(open(os.path.join(REPO, '.github', 'workflows', 'ci.yml'), encoding='utf-8'))


class TestTheWorkflow:

    def test_each_acceptance_job_waits_for_its_own_output(self, ci):
        _changes = ci['jobs']['changes']
        assert set(_changes['outputs']) == set(NONE)
        for _job, _key in (('android', 'android'), ('chaos-mesh', 'chaos_mesh'), ('netem', 'netem'),
                           ('kafka', 'kafka'), ('test-without-ai', 'code')):
            assert ci['jobs'][_job]['needs'] == 'changes'
            assert ci['jobs'][_job]['if'] == "needs.changes.outputs.{} == 'true'".format(_key)

    def test_python_3_10_on_main_only(self, ci):
        _matrix = ci['jobs']['test']['strategy']['matrix']['python-version']
        assert "github.event_name == 'pull_request' && '[\"3.12\"]'" in _matrix and '"3.11", "3.12"' in _matrix

    def test_a_run_by_hand_and_main_run_everything(self, ci):
        _on = ci.get('on', ci.get(True))
        assert 'workflow_dispatch' in _on and _on['push'] == {'branches': ['main']}
        # nothing is tagged unless every job ran and passed on main
        assert set(ci['jobs']['tag']['needs']) >= {'test', 'android', 'chaos-mesh', 'netem', 'kafka',
                                                   'test-without-ai'}

    def test_documentation_alone_still_runs_its_checks(self, ci):
        _steps = {_s.get('name'): _s for _s in ci['jobs']['test']['steps']}
        assert 'if' not in _steps['Docs are current'] and 'if' not in _steps['Import smoke test']
        assert 'pytest test/testdocs' in _steps['Tests']['run'] and 'pytest test/ -v' in _steps['Tests']['run']
