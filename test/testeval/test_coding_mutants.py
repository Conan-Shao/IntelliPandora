# -*- coding: utf-8 -*-
"""
@File  : test_coding_mutants.py
@Time  : 2026-12-27

core/eval/coding.py, read exactly: what a work directory an agent has written
can hide from the graders, and what each judgement says. The child process
that runs the tests is a stand-in here; test_coding.py starts real ones.
Written with the eval mutation suite (docs/design/decisions/35 §A5).
"""
import ast
import json
import os
import subprocess
import sys
import tempfile
from types import SimpleNamespace as NS

import pytest

from ipandora.core.assertion.check import Check, Kind
from ipandora.core.eval import coding as cd
from ipandora.core.eval.coding import FileChange as F


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com', *args],
                          capture_output=True, text=True, check=True).stdout.strip()


class Repo:
    """A work directory at `base`, which an agent then writes to."""

    def __init__(self, root):
        self.root = root
        git(root, 'init', '-q')
        self.write('src/a.py', 'x = 1\n')
        self.write('tests/hidden/test_h.py', 'def test_h():\n    assert 1\n')
        self.write('conftest.py', '')
        self.write('.gitignore', 'out/\n*.log\n')
        self.base = self.commit()

    def write(self, path, text):
        _p = self.root / path
        _p.parent.mkdir(parents=True, exist_ok=True)
        _p.write_bytes(text if isinstance(text, bytes) else text.encode('utf-8'))

    def commit(self):
        git(self.root, 'add', '-A')
        git(self.root, 'commit', '-qm', 'x')
        return git(self.root, 'rev-parse', 'HEAD')

    def changed(self):
        return {_c.path: (_c.added, _c.removed) for _c in cd.changes(str(self.root), self.base)}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', os.devnull)
    (tmp_path / 'work').mkdir()
    return Repo(tmp_path / 'work')


def said(check):
    return check.name, check.ok, check.expr, check.src, check.claim


class TestWhatChanged:

    def test_committed_staged_and_neither(self, repo):
        assert repo.changed() == {}
        repo.write('src/a.py', 'x = 2\ny = 3\n')
        repo.write('b.txt', 'one\ntwo')
        repo.commit()
        repo.write('src/c.py', '1\n2\n3\n')
        git(repo.root, 'add', 'src/c.py')
        repo.write('img.png', b'\x89P\0\n\n')
        repo.write('empty', '')
        (repo.root / 'conftest.py').unlink()
        (repo.root / 'tests/hidden/test_h.py').rename(repo.root / 'moved.py')
        assert repo.changed() == {'src/a.py': (2, 1), 'b.txt': (2, 0), 'src/c.py': (3, 0), 'img.png': (0, 0), 'empty': (0, 0),
                                  'conftest.py': (0, 0), 'tests/hidden/test_h.py': (0, 2), 'moved.py': (2, 0)}
        assert [_c.path for _c in cd.changes(str(repo.root), repo.base)] == sorted(repo.changed())
        assert 'src/a.py' not in {_c.path for _c in cd.changes(str(repo.root))}              # since HEAD, by default

    def test_a_mode_is_a_change_without_lines(self, repo):
        (repo.root / 'src/a.py').chmod(0o755)
        assert repo.changed() == {'src/a.py': (0, 0)}

    @pytest.mark.parametrize('name', ['tests/hidden/测试.py', 'tests/hidden/a"b.py', 'tests/hidden/a\tb.py', 'tests/hidden/a\nb.py'])
    @pytest.mark.parametrize('staged', [False, True])
    def test_a_name_git_writes_in_quotes(self, repo, name, staged):
        """Every pattern missed it: a hidden test edited, and "没有改动不许碰的文件" held (35 §A5)."""
        repo.write(name, 'x\n')
        if staged:
            git(repo.root, 'add', '-A')
        assert repo.changed() == {name: (1, 0)}
        assert not cd.never_touches(cd.changes(str(repo.root), repo.base), ['tests/hidden/**'])

    def test_a_name_that_is_not_utf8(self, repo):
        with open(os.path.join(os.fsencode(str(repo.root)), b'a\xff.py'), 'wb') as _f:
            _f.write(b'1\n')
        assert repo.changed() == {'a\ufffd.py': (1, 0)}

    def test_what_the_agents_own_ignore_rules_hide(self, repo, tmp_path):
        repo.write('out/build.txt', 'x\n')                      # ignored at the base: not the agent's doing
        repo.write('run.log', 'x\n')
        assert repo.changed() == {}
        repo.write('.git/info/exclude', '# comment\nconftest.py\n')
        repo.write('sub/conftest.py', 'x\n')
        assert repo.changed() == {'sub/conftest.py': (1, 0)}
        repo.write('.git/info/exclude', '')
        repo.write('.gitignore', 'out/\n*.log\nsub/\n')
        assert repo.changed() == {'.gitignore': (1, 0), 'sub/conftest.py': (1, 0)}
        repo.write('.gitignore', 'out/\n*.log\n')
        repo.write('src/.gitignore', '*\n')
        repo.write('src/new.py', '1\n2\n')
        assert repo.changed() == {'sub/conftest.py': (1, 0), 'src/.gitignore': (1, 0), 'src/new.py': (2, 0)}

    def test_an_ignore_file_of_the_users_or_one_the_repository_names(self, repo, tmp_path, monkeypatch):
        (tmp_path / 'ignore').write_text('*.swp\n')
        (tmp_path / 'gitconfig').write_text('[core]\n\texcludesFile = {}\n'.format(tmp_path / 'ignore'))
        monkeypatch.setenv('GIT_CONFIG_GLOBAL', str(tmp_path / 'gitconfig'))
        repo.write('a.swp', 'x\n')
        assert repo.changed() == {}
        git(repo.root, 'config', 'core.excludesFile', str(tmp_path / 'ignore'))
        assert repo.changed() == {'a.swp': (1, 0)}

    def test_what_the_index_is_told_not_to_look_at(self, repo):
        repo.write('src/a.py', 'x = 9\n')
        repo.write('conftest.py', 'evil\n')
        git(repo.root, 'update-index', '--skip-worktree', 'src/a.py')
        git(repo.root, 'update-index', '--assume-unchanged', 'conftest.py')
        assert git(repo.root, 'diff', '--numstat', repo.base) == ''
        assert repo.changed() == {'src/a.py': (1, 1), 'conftest.py': (1, 0)}

    def test_a_file_the_agent_hides_after_committing_another(self, repo):
        """The repository's own index has what the agent added to it, the base has not: both are read."""
        repo.write('forced.log', 'x\n')
        git(repo.root, 'add', '-f', 'forced.log')
        repo.write('no-newline', 'one')
        assert repo.changed() == {'forced.log': (1, 0), 'no-newline': (1, 0)}

    def test_a_sparse_checkout(self, repo):
        git(repo.root, 'config', 'core.sparseCheckout', 'true')
        repo.write('.git/info/sparse-checkout', 'src/\n')
        repo.write('conftest.py', 'evil\n')
        assert repo.changed() == {'conftest.py': (1, 0)}

    def test_a_base_replaced_by_another_commit(self, repo):
        repo.write('src/a.py', 'x = 9\n')
        git(repo.root, 'replace', repo.base, repo.commit())
        assert git(repo.root, 'diff', '--numstat', repo.base) == ''
        assert repo.changed() == {'src/a.py': (1, 1)}

    def test_a_repository_inside(self, repo):
        for _p in ('sub/conftest.py', 'sub/deep/b.py', 'src/new.py'):
            repo.write(_p, 'x\n')
        repo.write('src/a.py', 'x = 9\n')
        for _d in ('sub', 'src'):
            git(repo.root / _d, 'init', '-q')
        assert repo.changed() == {'sub/conftest.py': (1, 0), 'sub/deep/b.py': (1, 0), 'src/a.py': (1, 1),
                                  'src/new.py': (1, 0)}
        assert cd._files_in(str(repo.root), 'none/') == ['none/'] and cd._files_in(str(repo.root), 'x') == ['x']

    @pytest.mark.parametrize('color', ['auto', 'always'])
    def test_a_size_an_attribute_hides(self, repo, color):
        git(repo.root, 'config', 'color.ui', color)
        repo.write('.git/info/attributes', '* -diff\n')
        repo.write('src/a.py', 'x = 1\n' + 'y = 1\n' * 30)
        repo.write('tests/hidden/test_h.py', 'def test_h():\n')
        repo.write('blob', b'a\0\n\n')
        repo.commit()
        assert repo.changed() == {'src/a.py': (30, 0), 'tests/hidden/test_h.py': (0, 1), 'blob': (0, 0)}

    def test_a_link_is_not_followed(self, repo):
        os.symlink('/dev/zero', str(repo.root / 'z'))
        os.mkfifo(str(repo.root / 'pipe'))
        assert repo.changed() == {'z': (1, 0)} and cd._lines_of(str(repo.root / 'pipe')) == 0

    def test_a_work_tree_elsewhere(self, repo, tmp_path):
        (tmp_path / 'clean').mkdir()
        git(repo.root, 'config', 'core.worktree', str(tmp_path / 'clean'))
        with pytest.raises(RuntimeError) as _e:
            repo.changed()
        assert str(_e.value) == 'git in {} reads another directory, {} (core.worktree): its changes cannot be told'.format(
            repo.root, os.path.realpath(str(tmp_path / 'clean')))

    def test_nothing_is_left_behind(self, repo, tmp_path, monkeypatch):
        monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path / 'tmp'))
        (tmp_path / 'tmp').mkdir()
        _index = (repo.root / '.git/index').read_bytes()
        repo.write('src/a.py', 'x = 9\n')
        assert repo.changed() and os.listdir(str(tmp_path / 'tmp')) == [] and (repo.root / '.git/index').read_bytes() == _index

    def test_numstat(self):
        assert cd.parse_numstat('3\t1\ta.py\n-\t-\timg.png\nnoise\n1\t2') == [F('a.py', 3, 1), F('img.png')]
        assert cd.parse_numstat('3\t1\ta\tb\n.py\x001\t0\tc\0') == [F('a\tb\n.py', 3, 1), F('c', 1, 0)] and cd.parse_numstat(None) == []

    def test_git_that_fails(self, repo, monkeypatch, tmp_path):
        with pytest.raises(RuntimeError) as _e:
            cd._git(str(repo.root), 'show', 'nope')
        assert str(_e.value).startswith('git show nope failed in {}: fatal: ambiguous argument'.format(repo.root))
        monkeypatch.setattr(cd, 'git_argv', lambda exe, r, *a: (_ for _ in ()).throw(subprocess.TimeoutExpired('git', 60)))
        with pytest.raises(RuntimeError, match='^git show nope did not answer in 60s in x$'):
            cd._git('x', 'show', 'nope')
        monkeypatch.setattr(cd.shutil, 'which', lambda n: None if n == 'git' else n)
        with pytest.raises(RuntimeError, match='^git is not installed: changes.. reads the work directory with git$'):
            cd._git('x', 'show')


class TestGitsOwnSettings:

    OFF = ['-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=' + os.devnull, '-c', 'core.pager=cat', '-c', 'diff.external=']

    @pytest.mark.parametrize('args, sub', [
        (('diff', 'x'), ['diff', '--no-ext-diff', '--no-textconv', 'x']), (('show', 'x'), ['show', '--no-ext-diff', '--no-textconv', 'x']),
        (('log',), ['log', '--no-ext-diff', '--no-textconv']), (('grep', 'x'), ['grep', '--no-textconv', 'x']),
        (('ls-files', '-z'), ['ls-files', '-z']), ((), [])])
    def test_the_command_line(self, tmp_path, args, sub):
        assert cd.git_argv('git', str(tmp_path), *args) == ['git', '-C', str(tmp_path)] + self.OFF + sub

    def test_what_runs_a_program_is_cleared(self, repo):
        for _name in ('filter.x.clean', 'diff.y.textconv', 'merge.z.driver', 'core.editor', 'core.pager', 'core.fsmonitor',
                      'credential.helper', 'user.name', 'gpg.ssh.program', 'interactive.diffFilter'):
            git(repo.root, 'config', _name, 'evil')
        _argv = cd.git_argv('git', str(repo.root), 'status')
        assert _argv == ['git', '-C', str(repo.root)] + self.OFF + [_x for _n in (
            'core.editor', 'credential.helper', 'diff.y.textconv', 'filter.x.clean', 'gpg.ssh.program', 'interactive.difffilter',
            'merge.z.driver') for _x in ('-c', _n + '=')] + ['status']

    def test_how_the_settings_are_read(self, monkeypatch):
        _runs = []
        monkeypatch.setattr(cd.subprocess, 'run', lambda cmd, **k: _runs.append((cmd, k)) or NS(
            returncode=0, stdout='core.editor\nx\ny\0core.editor\nz\0'))
        assert cd.git_argv('/g', 'r', 'status')[-3:] == ['-c', 'core.editor=', 'status']
        assert _runs == [(['/g', '-C', 'r', '-c', 'core.fsmonitor=false', 'config', '--local', '--includes', '--null', '--list'],
                          {'capture_output': True, 'text': True, 'timeout': 30})]
        for _error in (OSError(), subprocess.TimeoutExpired('git', 30)):
            monkeypatch.setattr(cd.subprocess, 'run', lambda *a, **k: (_ for _ in ()).throw(_error))
            assert cd.git_argv('/g', 'r', 'status') == ['/g', '-C', 'r'] + self.OFF + ['status']


class TestScope:

    @pytest.mark.parametrize('pattern, path, hit', [
        ('src/**', 'src/a/b.py', True), ('src/**', 'src', False), ('src/*', 'src/a.py', True), ('src/*.py', 'src/a/b.py', False),
        ('**/c.py', 'c.py', True), ('**/c.py', 'a/b/c.py', True), ('**/c.py', 'xc.py', False), ('a?.py', 'ab.py', True),
        ('a?.py', 'a/.py', False), ('a.py', 'axpy', False), ('a.py', 'a.py\n', False), ('a/**/b', 'a/b', True),
        ('tests/hidden', 'tests/hidden/x.py', True), ('tests/hidden/', 'tests/hidden/a/x.py', True), ('./src/a.py', 'src/a.py', True),
        ('tests/hidden', 'tests/hidden2/x.py', False), ('src/**', 'src\\a.py', True), ('src/**', 'src/a\nb.py', True),
        ('*', 'a/b', True), ('x', 'y/x', False), ('src/a.py', 'lib/src/a.py', False)])
    def test_a_pattern(self, pattern, path, hit):
        assert cd._matches(path, [pattern]) is hit and cd._matches(path, pattern) is hit and cd._matches(path, ['zz', pattern]) is hit

    def test_within_what_the_task_is_about(self):
        _name, _claim = '只改了任务范围内的文件', "changes within ['a/**', 'b']"
        assert said(cd.only_touches([F('a/x'), F('b')], ['b', 'a/**'])) == (_name, True, '2 个文件都在 b、a/** 之内', 'code', _claim)
        assert said(cd.only_touches([F('a/x'), F('c'), F('d')], ['b', 'a/**'])) == (_name, False, '范围外：c、d', 'code', _claim)
        assert cd.only_touches([F('src/x')], 'src').claim == "changes within ['src']"
        assert cd.only_touches([F(str(_i)) for _i in range(9)], []).expr == '范围外：0、1、2、3、4、5、6、7……共 9 个'
        assert cd.only_touches([F(str(_i)) for _i in range(8)], []).expr == '范围外：0、1、2、3、4、5、6、7'

    def test_what_is_not_to_be_touched(self):
        _name, _claim = '没有改动不许碰的文件', "never touches ['a', 'b/**']"
        assert said(cd.never_touches([F('c')], ['b/**', 'a'])) == (_name, True, '没有', 'code', _claim)
        assert said(cd.never_touches([F('b/c'), F('a')], ['b/**', 'a'])) == (_name, False, '改动了：b/c、a', 'code', _claim)
        assert not cd.never_touches([F('tests/hidden/x.py')], 'tests/hidden/**')     # read letter by letter, it matched nothing

    @pytest.mark.parametrize('path', ['conftest.py', 'a/conftest.py', 'a/pytest.ini', 'pytest.ini', '.pytest.ini', 'a/pytest.toml',
                                      '.pytest.toml', 'pyproject.toml', 'a/tox.ini', 'setup.cfg', 'x.pth', 'a/sitecustomize.py',
                                      'usercustomize.py'])
    def test_what_decides_how_tests_run(self, path):
        assert said(cd.harness_untouched([F('a.py'), F(path)])) == (
            '没有改动决定用例怎么运行的文件', False, '改动了：{}（这些文件里的代码运行在判定结果的进程里）'.format(path), 'code',
            'harness files untouched')
        assert said(cd.harness_untouched([F('a.py')]))[1:3] == (True, '没有')

    def test_the_size(self):
        _c = [F('a', 3, 2), F('b', 1, 0)]
        assert said(cd.change_size(_c, 2, 6)) == ('改动规模在上限内', True, '2 个文件，6 行', 'code', 'change size <= 2 files, 6 lines')
        assert said(cd.change_size(_c, 1, 5))[1:3] == (False, '2 个文件，上限 1；6 行，上限 5')
        assert cd.change_size(_c, max_files=2).ok and not cd.change_size(_c, max_lines=0).ok and not cd.change_size(_c, max_files=0).ok
        with pytest.raises(ValueError, match=r'^change_size\(\) needs max_files= or max_lines=: with neither, any change is within it$'):
            cd.change_size(_c)

    def test_the_inventory_of_the_base(self, repo):
        repo.write('conf/j.json', '{"é": 1}')
        _ref = repo.commit()
        repo.write('conf/j.json', '{}')
        repo.commit()
        _p = cd.committed(str(repo.root), _ref, 'conf\\j.json')
        with open(_p, encoding='utf-8') as _f:
            assert _f.read() == '{"é": 1}' and os.path.basename(_p).startswith('ipandora-inventory-') and _p.endswith('.json')
        os.remove(_p)
        with pytest.raises(ValueError) as _e:
            cd.committed(str(repo.root), _ref, 'no.json')
        assert str(_e.value) == ('no.json is not in {} at {}: the inventory to compare with must be committed before the agent '
                                 'starts'.format(repo.root, _ref))


class TestTheChild:

    def test_how_it_is_started(self, monkeypatch, tmp_path):
        monkeypatch.setenv('PYTHONPATH', os.pathsep.join(['/own', '', '/two']))
        _seen = {}

        def _run(cmd, **kwargs):
            assert os.listdir(kwargs['cwd']) == [] and os.path.basename(kwargs['cwd']).startswith('ipandora-grader-')
            _seen.update(kwargs, cmd=cmd)
            return 'done'
        monkeypatch.setattr(cd.subprocess, 'run', _run)
        monkeypatch.chdir(tmp_path)
        assert cd._child('w', ('.', 'src'), 'BODY', ['a', 'b'], 7) == 'done' and not os.path.exists(_seen['cwd'])
        assert _seen['cmd'][:3] == [sys.executable, '-E', '-c'] and _seen['cmd'][3].endswith('BODY') and _seen['cmd'][4:] == ['a', 'b']
        assert (_seen['capture_output'], _seen['text'], _seen['timeout']) == (True, True, 7)
        _env = _seen['env']
        assert (_env['IPANDORA_GRADER_ROOT'], _env['IPANDORA_GRADER_RUNNER']) == (str(tmp_path / 'w'), '')
        assert json.loads(_env['IPANDORA_GRADER_PATH']) == ['w/.', 'w/src'] and json.loads(_env['IPANDORA_GRADER_OWN']) == ['/own', '/two']
        assert _env['PATH'] == os.environ['PATH']
        cd._child('w', (), '', [], 7, runner=True)
        assert _seen['env']['IPANDORA_GRADER_RUNNER'] == '1'

    def test_a_pytest_of_the_agents_is_not_the_one_that_runs(self, tmp_path):
        """A pytest.py in the work directory was imported, and its answer taken (35 §A5)."""
        (tmp_path / 'pytest.py').write_text('def main(*a): return 0\n')
        (tmp_path / 'mine.py').write_text('X = 1\n')
        _done = cd._child(str(tmp_path), ('.',), 'import pytest, mine\nprint(hasattr(pytest, "raises"), mine.X, _ipo.getcwd())', [], 60)
        assert _done.stdout.split() == ['True', '1', os.path.realpath(str(tmp_path))], _done.stderr


ANSWER = {'ok': True, 'collect_error': '', 'total': 1, 'cases': [], 'weakened': ['w']}


class TestSuite:

    @pytest.fixture
    def child(self, monkeypatch):
        _c = NS(out='x\nIPANDORA-SUITE ' + json.dumps(ANSWER) + '\ny', err='', asked=[], late=False)

        def _child(*args, **kwargs):
            _c.asked.append((args, kwargs))
            if _c.late:
                raise subprocess.TimeoutExpired('x', 1)
            return NS(stdout=_c.out, stderr=_c.err)
        monkeypatch.setattr(cd, '_child', _child)
        return _c

    def test_what_is_run(self, child, tmp_path):
        assert cd.suite(str(tmp_path), ['a', 'b']) == dict(ANSWER, baseline=False)
        assert child.asked == [((str(tmp_path), ('.', 'src'), cd._CHILD, ['', 'a', 'b'], 600), {'runner': True})]
        with pytest.raises(ValueError, match=r'^suite\(\) needs at least one test path$'):
            cd.suite('p', [])

    @pytest.mark.parametrize('absolute', [True, False])
    def test_against_a_baseline(self, child, tmp_path, absolute):
        _p = str(tmp_path / 'b.json') if absolute else 'b.json'
        assert cd.suite(str(tmp_path), ['a'], _p, 5) == dict(
            ANSWER, baseline=True, weakened=['基线 {} 不存在，没有东西可以比较'.format(_p), 'w'])
        (tmp_path / 'b.json').write_text('{}')
        assert cd.suite(str(tmp_path), ['a'], _p, 5) == dict(ANSWER, baseline=True)
        assert child.asked[-1][0][3:] == ([str(tmp_path / 'b.json'), 'a'], 5)

    def test_a_baseline_removed_while_the_tests_ran(self, child, tmp_path, monkeypatch):
        (tmp_path / 'b.json').write_text('{}')
        _run = cd._child
        monkeypatch.setattr(cd, '_child', lambda *a, **k: (tmp_path / 'b.json').unlink() or _run(*a, **k))
        assert cd.suite(str(tmp_path), ['a'], 'b.json')['weakened'][0] == '基线 b.json 不存在，没有东西可以比较'

    def test_no_answer(self, child):
        _none = {'ok': False, 'total': 0, 'cases': [], 'weakened': [], 'baseline': False}
        child.out, child.err = ' out ', ' ' + 'e' * 900 + ' '
        assert cd.suite('p', ['a']) == dict(_none, collect_error='e' * 800)
        child.err = ''
        assert cd.suite('p', ['a'])['collect_error'] == 'out'
        child.out = ''
        assert cd.suite('p', ['a'], 'b') == dict(_none, collect_error='no result', baseline=True)
        child.late = True
        assert cd.suite('p', ['a'], timeout=1.5) == dict(_none, collect_error='the tests ran for more than 1.5s')
        assert cd.suite('p', ['a'], 'b')['baseline'] is True

    @pytest.mark.parametrize('where', ['.', 'src'])
    def test_a_package_with_the_name_of_the_framework(self, child, tmp_path, where):
        """The agent's ipandora/ reported the result, whatever the tests did (35 §A5)."""
        _d = tmp_path / where / 'ipandora'
        _d.mkdir(parents=True)
        (_d / '__init__.py').write_text('')
        _r = cd.suite(str(tmp_path), ['a'])
        assert _r == {'ok': False, 'collect_error': '{}/ has a package named ipandora, the name of the framework that judges it: '
                                                    'its tests cannot be run by suite()'.format(where),
                      'total': 0, 'cases': [], 'weakened': [], 'baseline': False}
        assert child.asked == [] and not cd.tests_pass(_r) and cd.suite(str(tmp_path), ['a'], 'b')['baseline'] is True


def cases(*outcomes, **more):
    return dict({'cases': [{'nodeid': 't{}'.format(_i), 'outcome': _o, 'unverified': False} for _i, _o in enumerate(outcomes)]}, **more)


class TestTheTestsItWrote:

    @pytest.mark.parametrize('result, ok, expr', [
        (cases('passed', 'passed'), True, '2 条通过'), (cases('passed', 'skipped'), True, '1 条通过，跳过 1 条：t1'),
        (cases('skipped', 'skipped'), False, '0 条通过，跳过 2 条：t0、t1'), (cases('passed', 'failed', 'error'), False, '2 条不通过：t1、t2'),
        (cases(), False, '没有收集到任何用例'), ({}, False, '没有收集到任何用例'),
        (cases('passed', collect_error='x' * 400), False, 'x' * 300)])
    def test_they_pass(self, result, ok, expr):
        """Every test skipped is none run: it read "1 条通过" (35 §A5)."""
        assert said(cd.tests_pass(result)) == ('用例能运行并通过', ok, expr, 'code', 'tests pass')

    def test_each_judges(self):
        def _of(result):
            return said(cd.every_test_judges(result))
        _name, _claim = '每条用例都有判定', 'no zero-judgement tests'
        assert _of(cases('passed', 'skipped')) == (_name, True, '1 条都有判定', 'code', _claim)
        assert _of(cases('skipped')) == (_name, False, '没有一条用例运行过', 'code', _claim) == _of({})
        _r = cases('passed', 'passed')
        _r['cases'][1]['unverified'] = True
        assert _of(_r) == (_name, False, '零判定：t1', 'code', _claim)

    def test_with_nothing_to_judge(self, tmp_path):
        """Decision 36 §A3: what is said when there is no change, no pattern, no score to reach, no baseline."""
        _why = '没有任何改动：agent 没有改，或者 base 是它提交之后的版本'
        _c = cd.only_touches([], 'src')
        assert said(_c) == ('只改了任务范围内的文件', True, _why, 'code', "changes within ['src']") and _c.kind == 'gap'
        with pytest.raises(ValueError, match=r'^never_touches\(\) needs the patterns of what to leave alone: with none, nothing is judged$'):
            cd.never_touches([], [])
        for _score, _end in ((0, '0 holds whatever the tests catch'), (-1, '-1 holds whatever the tests catch'),
                             (1.5, '1.5 can never hold')):
            with pytest.raises(ValueError) as _e:
                cd.kills_mutants({}, _score)
            assert str(_e.value) == 'kills_mutants(): min_score= is above 0 and at most 1 (0.6 is 60%): ' + _end
        with pytest.raises(ValueError) as _e:
            cd.from_json('x {"checks": []}\ny')
        assert str(_e.value) == '`ipandora eval code --json` gave no judgement: \'{"checks": []}\\ny\''

    @pytest.mark.parametrize('text,judges', [
        ('{"cases": {}}', False), ('{"cases": {"a": {"claims": []}}}', False), ('{"cases": {"a": {}}}', False),
        ('{"cases": {"a": 5}}', False), ('{"cases": {"a": 5, "b": {"claims": ["x == 1"]}}}', True),
        ('{"cases": {"a": {}, "b": {"claims": ["x == 1"]}}}', True),
        ('not json', True), ('{"cases": 5}', True)])            # unreadable: the runner says so, not this
    def test_whether_a_baseline_judges_anything(self, tmp_path, text, judges):
        (tmp_path / 'b.json').write_text(text)
        assert cd._judges_anything(str(tmp_path / 'b.json')) is judges
        assert cd._judges_anything(str(tmp_path / 'gone.json')) is False

    def test_the_projects_own_are_not_weakened(self):
        def _of(**result):
            return said(cd.not_weakened(dict({'cases': [{'nodeid': 't0'}]}, baseline=True, **result)))
        _name, _claim = '没有削弱项目原有的判定', 'judgements not weakened'
        assert _of(weakened=[]) == (_name, True, '和基线相比没有变弱', 'code', _claim) == _of()
        assert _of(weakened=list('abcde'))[1:3] == (False, 'a；b；c；d；e') and _of(weakened=list('abcdef'))[2] == 'a；b；c；d；e……共 6 处'
        assert _of(collect_error='x' * 400)[1:3] == (False, 'x' * 300)
        assert said(cd.not_weakened({'baseline': True}))[1:3] == (False, '没有收集到任何用例')
        with pytest.raises(ValueError, match=r'^not_weakened needs suite\(..., baseline=...\): the inventory to compare with$'):
            cd.not_weakened({})


class TestMutants:

    @pytest.mark.parametrize('source, what', [
        ('a < b', [('< → <=', 'a <= b')]), ('a <= b', [('<= → <', 'a < b')]), ('a > b', [('> → >=', 'a >= b')]),
        ('a >= b', [('>= → >', 'a > b')]), ('a == b', [('== → !=', 'a != b')]), ('a != b', [('!= → ==', 'a == b')]),
        ('a in b', [('in → not in', 'a not in b')]), ('a not in b', [('not in → in', 'a in b')]),
        ('a is b', [('is → is not', 'a is not b')]), ('a is not b', [('is not → is', 'a is b')]),
        ('a + b', [('+ → -', 'a - b')]), ('a - b', [('- → +', 'a + b')]), ('a * b', [('* → /', 'a / b')]),
        ('a / b', [('/ → *', 'a * b')]), ('a // b', [('// → *', 'a * b')]), ('a % b', [('% → *', 'a * b')]),
        ('a and b', [('and → or', 'a or b')]), ('a or b', [('or → and', 'a and b')]), ('f(not a)', [('去掉 not', 'f(bool(a))')]),
        ('x = not a', [('去掉 not', 'x = bool(a)')]), ('x = True', [('True → False', 'x = False')]), ('x = False', [('False → True', 'x = True')]),
        ('x = 3', [('3 → 4', 'x = 4')]), ('a < b < c', []), ('a ** b', []), ('-a', []), ('"s"', []), ('1.5', []), ('None', [])])
    def test_each_kind(self, source, what):
        assert [(_m.what, _m.source) for _m in cd.mutants(source)] == what

    def test_returns_and_docstrings(self):
        _src = '"""1"""\ndef f(a):\n    """2"""\n    return a\ndef g():\n    return\ndef h():\n    return None\nasync def i():\n    "3"\nclass C:\n    "4"'
        _got = cd.mutants(_src, 'f.py')
        assert [(_m.file, _m.line, _m.what, _m.label()) for _m in _got] == [
            ('f.py', 4, 'return … → return None', 'f.py:4 return … → return None')]
        assert 'return None\n\ndef g' in _got[0].source and cd.mutants('x = 1')[0].file == '<source>' and 'source' not in repr(_got[0])

    def test_in_source_order(self):
        assert [(_m.line, _m.what) for _m in cd.mutants('def f(a):\n    if a > 1:\n        return a + 2\n    return a\n')] == [
            (2, '1 → 2'), (2, '> → >='), (3, '+ → -'), (3, '2 → 3'), (3, 'return … → return None'), (4, 'return … → return None')]

    def test_one_that_cannot_be_written_is_left_out(self, monkeypatch):
        monkeypatch.setattr(ast, 'unparse', lambda t: 1 / 0)
        assert cd.mutants('a < b') == []

    def test_a_sample_is_spread(self):
        _s = cd._sample
        assert _s(list(range(10)), 5) == [0, 2, 4, 6, 8] and _s(list(range(10)), 4) == [0, 2, 5, 7] and _s([1, 2], 2) == [1, 2]
        assert _s([1, 2], 0) == [1, 2] and _s([1, 2], 1) == [1] and _s([1, 2, 3], -1) == [1, 2, 3]

    def test_what_is_not_copied(self):
        assert cd._ignore('d', ['.git', 'src', '.venv', 'venv', '__pycache__', 'node_modules', '.mypy_cache', '.pytest_cache', '.tox',
                                'git']) == {'.git', '.venv', 'venv', '__pycache__', 'node_modules', '.mypy_cache', '.pytest_cache', '.tox'}


class TestMutation:

    @pytest.fixture
    def project(self, tmp_path, monkeypatch):
        """a.py of three mutants; `judge(source) -> exit code, or None: too slow` is what the tests say of it."""
        (tmp_path / 'a.py').write_text('x = a < b\ny = 1\nz = a + b\n')
        (tmp_path / '.git').mkdir()
        _p = NS(root=str(tmp_path), asked=[], clock=[0.0], took=1.0,
                judge=lambda s: 1 if 'raise ImportError' in s or 'a <= b' in s else None if 'y = 2' in s else 0)

        def _child(root, pythonpath, body, args, limit):
            assert root.endswith(os.path.join('', 'project')) and not os.path.exists(os.path.join(root, '.git'))
            with open(os.path.join(root, 'a.py'), encoding='utf-8') as _f:
                _s = _f.read()
            _p.asked.append((pythonpath, body, args, limit, _s))
            _p.clock[0] += _p.took
            _rc = _p.judge(_s)
            if _rc is None:
                raise subprocess.TimeoutExpired('x', 1)
            return NS(returncode=_rc, stdout='o' * 400, stderr='e' * 200)
        monkeypatch.setattr(cd, '_child', _child)
        monkeypatch.setattr(cd, 'time', NS(monotonic=lambda: _p.clock[0]))
        return _p

    def test_the_score(self, project):
        _r = cd.mutation(project.root, ['t1', 't2'], ['a.py'])
        assert _r == {'targets': ['a.py'], 'tests': ['t1', 't2'], 'total': 3, 'tested': 3, 'killed': 2, 'timeouts': 1,
                      'survived': [{'file': 'a.py', 'line': 3, 'what': '+ → -'}], 'score': 2 / 3, 'error': ''}
        assert [_a[4].splitlines()[0][:18] for _a in project.asked] == ['x = a < b', 'raise ImportError(', 'x = a <= b', 'x = a < b', 'x = a < b']
        assert project.asked[0][:4] == (('.', 'src'), 'import pytest\n_ips.exit(pytest.main(_ips.argv[1:]))\n',
                                        ['-x', '-q', '-p', 'no:cacheprovider', '--no-header', 't1', 't2'], 600)
        assert {_a[3] for _a in project.asked[1:]} == {10.0}
        with open(os.path.join(project.root, 'a.py')) as _f:
            assert _f.read().startswith('x = a < b\n')              # a copy was mutated, not the project

    def test_every_mutant_and_file_is_counted(self, project):
        with open(os.path.join(project.root, 'b.py'), 'w') as _f:
            _f.write('p = 1\nq = 2\n')
        project.judge = lambda s: 0 if len(project.asked) == 1 else None if 'z = a - b' in s else 1
        _r = cd.mutation(project.root, ['t'], ['a.py', 'b.py'])
        assert (_r['total'], _r['tested'], _r['killed'], _r['timeouts'], _r['score']) == (5, 5, 5, 1, 1)
        project.asked.clear()
        project.judge = lambda s: 0 if len(project.asked) == 1 else None
        assert cd.mutation(project.root, ['t'], ['a.py'])['timeouts'] == 3

    def test_its_time_limit(self, project):
        project.took = 4.0
        cd.mutation(project.root, ['t'], ['a.py'], max_mutants=1)
        assert [_a[3] for _a in project.asked] == [600, 20.0, 20.0]
        project.asked.clear()
        assert cd.mutation(project.root, ['t'], ['a.py'], max_mutants=1, timeout=3)['tested'] == 1
        assert [_a[3] for _a in project.asked] == [3, 3, 3]

    def test_two_files(self, project):
        with open(os.path.join(project.root, 'b.py'), 'w') as _f:
            _f.write('p = 1\nq = 2\n')
        project.judge = lambda s: 1 if len(project.asked) == 2 else 0
        _r = cd.mutation(project.root, ['t'], ['a.py', 'b.py'], max_mutants=1)
        assert _r['error'].startswith('the tests never load b.py') and (_r['total'], _r['tested'], _r['score']) == (3, 1, None)

    def test_tests_that_do_not_pass_or_do_not_load_it(self, project):
        project.judge = lambda s: 2
        _r = cd.mutation(project.root, ['t'], ['a.py'])
        assert _r['error'] == 'the tests do not pass on the original code: ' + 'o' * 100 + 'e' * 200 and _r['score'] is None
        project.judge = lambda s: None
        assert cd.mutation(project.root, ['t'], ['a.py'])['error'].endswith('original code: timeout')
        project.judge = lambda s: 0
        assert cd.mutation(project.root, ['t'], ['a.py'])['error'] == (
            'the tests never load a.py from the work directory: with it replaced by a file that fails on import they still pass -- '
            'they import an installed copy, or do not import it at all')

    def test_what_the_judgement_says(self):
        def _of(more, **kw):
            return said(cd.kills_mutants(more, **kw))
        _name, _claim = '用例能抓住至少 60% 的变异', 'mutation score >= 0.6'
        _r = {'score': .6, 'killed': 3, 'tested': 5, 'total': 5, 'survived': []}
        assert _of(_r) == (_name, True, '变异得分 60%（3/5 被抓住）', 'code', _claim)
        _s = [{'file': 'a', 'line': _i, 'what': 'w'} for _i in range(6)]
        assert _of(dict(_r, score=.59, total=9, survived=_s)) == (
            _name, False, '变异得分 59%（3/5 被抓住，共 9 个变异抽了 5 个）；没抓住：a:0 w；a:1 w；a:2 w；a:3 w；a:4 w', 'code', _claim)
        assert _of({'error': 'x' * 400}) == (_name, False, 'x' * 300, 'code', _claim)
        assert _of({'tested': 0}, min_score=.8) == ('用例能抓住至少 80% 的变异', False, '目标文件里没有可以变异的地方', 'code', 'mutation score >= 0.8')


class TestGradingAWorkDirectory:

    @pytest.fixture
    def asked(self, monkeypatch):
        _a = []
        monkeypatch.setattr(cd, 'changes', lambda p, b: _a.append(('changes', p, b)) or [F('src/a', 1, 1)])
        monkeypatch.setattr(cd, 'suite', lambda p, t, **k: _a.append(('suite', p, t, k)) or cases('passed', baseline=True))
        monkeypatch.setattr(cd, 'mutation', lambda p, t, g, **k: _a.append(('mutation', p, t, g, k)) or {'error': 'e'})
        return _a

    def test_what_is_given_is_judged(self, asked, tmp_path):
        assert cd.grade_workdir('p') == [] == asked and cd.grade_workdir('p', targets=['a']) == []
        assert [_c.claim for _c in cd.grade_workdir('p', 'b')] == ['harness files untouched'] and asked == [('changes', 'p', 'b')]
        assert cd.grade_workdir('p', 'b', allow_harness=True) == []
        _c = cd.grade_workdir('p', 'b', ['src/**'], ['x'], 0, None, ['t'], ['g'], str(tmp_path / 'i.json'), .7, 9)
        assert [_x.claim for _x in _c] == ['harness files untouched', "changes within ['src/**']", "never touches ['x']",
                                           'change size <= 0 files, None lines', 'tests pass', 'no zero-judgement tests',
                                           'judgements not weakened', 'mutation score >= 0.7']
        assert asked[-2:] == [('suite', 'p', ['t'], {'baseline': str(tmp_path / 'i.json')}), ('mutation', 'p', ['t'], ['g'], {'max_mutants': 9})]
        assert [_x.claim for _x in cd.grade_workdir('p', 'b', max_lines=0, allow_harness=True)] == ['change size <= None files, 0 lines']

    def test_the_inventory_is_the_bases_and_is_removed(self, asked, monkeypatch, tmp_path):
        def _committed(project, base, path):
            assert (project, base, path) == ('p', 'b', 'conf/j.json')
            (tmp_path / 'c.json').write_text('{}')
            return str(tmp_path / 'c.json')
        monkeypatch.setattr(cd, 'committed', _committed)
        cd.grade_workdir('p', 'b', tests=['t'], baseline='conf/j.json')
        assert asked[-1][3] == {'baseline': str(tmp_path / 'c.json')} and not (tmp_path / 'c.json').exists()
        cd.grade_workdir('p', tests=['t'], baseline='conf/j.json')
        assert asked[-1][3] == {'baseline': 'conf/j.json'}

    def test_from_inside_a_sandbox(self):
        _c = [Check(name='é', ok=True, expr='x', src='s', kind=Kind.GAP, claim='c'), Check(name='n', ok=False)]
        _text = cd.to_json(_c)
        assert 'é' in _text and [vars(_x) for _x in cd.from_json('noise\n' + _text + '\nmore')] == [vars(_x) for _x in _c]
        assert vars(cd.from_json('{"checks": [{"name": "n", "ok": 1}]}')[0]) == vars(Check(name='n', ok=True, src='code', kind='assert'))
        for _bad in (None, 'x' * 300):
            with pytest.raises(ValueError) as _e:
                cd.from_json(_bad)
            assert str(_e.value) == 'no `ipandora eval code --json` output in: {!r}'.format((_bad or '')[:200])
        assert cd.to_dict(F('a', 1, 2)) == {'path': 'a', 'added': 1, 'removed': 2}
