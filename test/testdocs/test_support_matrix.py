# -*- coding: utf-8 -*-
"""
@File  : test_support_matrix.py
@Time  : 2026-12-17

"已验证" in docs/guide/support.md says who verified it (docs/design/decisions/32
§A3): a CI job (`workflow.yml:job`) and the tests it runs. That job has to
exist, the tests have to exist, and the job has to be the one running them --
by name in its steps or in a script they call, or by a directory it runs
whole. A row called verified with nobody named fails, so does a job renamed
or a test moved without the matrix following.

What this cannot see: whether the job is green. While CI is off the matrix
says so itself, in a note at the top.
"""
import functools
import os
import re

import pytest
import yaml

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MATRIX = os.path.join(REPO, 'docs', 'guide', 'support.md')
WORKFLOWS = os.path.join(REPO, '.github', 'workflows')

JOB = re.compile(r'`([\w.-]+\.ya?ml):([\w-]+)`')
PATH = re.compile(r'`(test/[^`]*)`')


def rows(text=None):
    """
    (row name, status, verified-by cell) of every table row with a status -- the cell None when the
    table has no 验证 column: a table added without it would otherwise go unchecked (CR71).
    """
    _out = []
    for _line in (text if text is not None else open(MATRIX, encoding='utf-8').read()).splitlines():
        _cells = [_c.strip() for _c in _line.strip().strip('|').split('|')]
        if not _line.startswith('|') or len(_cells) < 3 or _cells[1] in ('状态', '---') \
                or set(_cells[1]) <= set('-:'):
            continue
        _out.append((_cells[0], _cells[1], _cells[2] if len(_cells) == 4 else None))
    return _out


def job_text(workflow, job):
    """What a job runs: its definition, and any script under test/ it calls. None when there is no such job."""
    _path = os.path.join(WORKFLOWS, workflow)
    if not os.path.isfile(_path):
        return None
    with open(_path, encoding='utf-8') as fh:
        _jobs = (yaml.safe_load(fh) or {}).get('jobs') or {}
    if job not in _jobs:
        return None
    _text = yaml.safe_dump(_jobs[job], allow_unicode=True)
    for _script in set(re.findall(r'test/[\w/.-]+\.sh', _text)):
        _file = os.path.join(REPO, _script)
        if os.path.isfile(_file):
            with open(_file, encoding='utf-8') as fh:
                _text += '\n' + fh.read()
    return _text


def _tokens(text):
    return [_t.rstrip(';,)\\') for _t in re.split(r'[\s"\'=]+', text) if _t.startswith('test/')]


@functools.lru_cache(maxsize=None)
def named_by_a_job():
    """Test files some job names one by one: the ones a job of their own runs, against the real thing."""
    _out = set()
    for _file in sorted(os.listdir(WORKFLOWS)):
        if not _file.endswith(('.yml', '.yaml')):
            continue
        with open(os.path.join(WORKFLOWS, _file), encoding='utf-8') as fh:
            _jobs = (yaml.safe_load(fh) or {}).get('jobs') or {}
        for _job in _jobs:
            _out.update(_t for _t in _tokens(job_text(_file, _job)) if not _t.endswith('/'))
    return _out


def runs(text, path, named=frozenset()):
    """
    Whether a job's text names `path`, or a directory that holds it, as something to run. A file
    another job names one by one is run by that job only: run with its whole directory it skips --
    no emulator, no Docker -- and `ci.yml:test` would have passed for the Kafka row (CR71).
    """
    for _token in _tokens(text):
        if path == _token or (path not in named and _token.endswith('/') and path.startswith(_token)):
            return True
    return False


def problems(text=None):
    _out, _named = [], named_by_a_job()
    for _name, _status, _by in rows(text):
        if not _status.startswith('已验证'):
            continue
        if _by is None:
            _out.append('{}: 已验证，而它所在的表没有"验证"这一列'.format(_name))
            continue
        _jobs, _paths = JOB.findall(_by), PATH.findall(_by)
        if not _jobs or not _paths:
            _out.append('{}: 已验证，却没写由哪个作业、跑哪些测试验证'.format(_name))
            continue
        for _workflow, _job in _jobs:
            _text = job_text(_workflow, _job)
            if _text is None:
                _out.append('{}: 没有作业 {}:{}'.format(_name, _workflow, _job))
                continue
            for _path in _paths:
                if not os.path.exists(os.path.join(REPO, _path)):
                    _out.append('{}: 没有 {}'.format(_name, _path))
                elif not runs(_text, _path, _named):
                    _out.append('{}: {}:{} 不跑 {}'.format(_name, _workflow, _job, _path))
    return _out


def test_every_verified_row_names_who_verified_it():
    assert problems() == []


def test_the_matrix_has_rows_to_check():
    # a reformatted table would otherwise check nothing at all
    _verified = [_r for _r in rows() if _r[1].startswith('已验证')]
    assert len(_verified) >= 20


class TestTheGate:
    """The check itself, on tables written for it."""

    HEAD = '| 被测对象 | 状态 | 验证 | 说明 |\n|---|---|---|---|\n'

    def check(self, row):
        return problems(self.HEAD + row + '\n')

    def test_a_verified_row_with_nobody_named(self):
        assert self.check('| HTTP | 已验证 | — | x |') == ['HTTP: 已验证，却没写由哪个作业、跑哪些测试验证']
        assert self.check('| HTTP | 已验证（部分） | `ci.yml:test` | x |') == \
            ['HTTP: 已验证，却没写由哪个作业、跑哪些测试验证']

    def test_a_job_that_does_not_exist(self):
        assert self.check('| HTTP | 已验证 | `ci.yml:nope` `test/testhttp/test_http_get.py` | x |') == \
            ['HTTP: 没有作业 ci.yml:nope']
        assert self.check('| HTTP | 已验证 | `nope.yml:test` `test/testhttp/test_http_get.py` | x |') == \
            ['HTTP: 没有作业 nope.yml:test']

    def test_a_test_that_does_not_exist(self):
        assert self.check('| HTTP | 已验证 | `ci.yml:test` `test/testhttp/test_gone.py` | x |') == \
            ['HTTP: 没有 test/testhttp/test_gone.py']

    def test_a_job_that_does_not_run_it(self):
        # the Kafka job runs its one file; Android's tests are run by another job's script
        assert self.check('| Kafka | 已验证 | `ci.yml:kafka` `test/testhttp/test_http_get.py` | x |') == \
            ['Kafka: ci.yml:kafka 不跑 test/testhttp/test_http_get.py']
        assert self.check('| A | 已验证 | `ci.yml:android` `test/testandroid/test_on_emulator.py` | x |') == []
        assert self.check('| A | 已验证 | `ci.yml:kafka` `test/testandroid/test_on_emulator.py` | x |') == \
            ['A: ci.yml:kafka 不跑 test/testandroid/test_on_emulator.py']

    @pytest.mark.parametrize('path', ['test/testkafka/test_kafka_on_docker.py', 'test/testandroid/test_on_emulator.py',
                                      'test/testios/test_on_simulator.py', 'test/testfaults/test_netem_on_docker.py'])
    def test_a_file_a_job_of_its_own_runs_is_not_the_general_jobs(self, path):
        # CR71: `pytest test/` collects it and it skips -- there is no broker, emulator or simulator there
        assert self.check('| X | 已验证 | `ci.yml:test` `{}` | x |'.format(path)) == ['X: ci.yml:test 不跑 {}'.format(path)]

    def test_a_table_without_the_column(self):
        _table = '| 能力 | 状态 | 说明 |\n|---|---|---|\n| 新能力 | 已验证 | x |\n| 旧能力 | 未验证 | x |\n'
        assert problems(_table) == ['新能力: 已验证，而它所在的表没有"验证"这一列']

    def test_rows_not_verified_need_nobody(self):
        assert self.check('| Windows | 未验证 | — | x |') == [] and self.check('| X | 不支持 | — | x |') == []

    @pytest.mark.parametrize('token,path,ran', [
        ('test/', 'test/testhttp/test_http_get.py', True),
        ('test/testfaults/test_netem_on_docker.py', 'test/testfaults/test_netem_on_docker.py', True),
        ('test/testfaults/', 'test/testfaults/test_netem_on_docker.py', True),
        ('test/testfaults/test_netem', 'test/testfaults/test_netem_on_docker.py', False),
        ('test/testdocs', 'test/testdocs/test_support_matrix.py', False),
    ])
    def test_what_running_a_test_means(self, token, path, ran):
        assert runs('pytest {} -v'.format(token), path) is ran

    def test_a_directory_does_not_run_a_file_named_elsewhere(self):
        _named = {'test/testfaults/test_netem_on_docker.py'}
        assert not runs('pytest test/ -v', 'test/testfaults/test_netem_on_docker.py', _named)
        assert runs('pytest test/testfaults/test_netem_on_docker.py', 'test/testfaults/test_netem_on_docker.py', _named)
        assert runs('pytest test/ -v', 'test/testfaults/test_faults.py', _named)
