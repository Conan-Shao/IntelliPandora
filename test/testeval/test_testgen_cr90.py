# -*- coding: utf-8 -*-
"""
@File  : test_testgen_cr90.py
@Time  : 2026-12-27

What a reproduction test is graded on is the original code, whatever the
agent's own git index and config say (docs/design/reviews/90-CR90.md).
"""
import os

import pytest

from ipandora.core.eval import testgen
from test.testeval.test_coding_mutants import Repo, git


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', os.devnull)
    (tmp_path / 'work').mkdir()
    return Repo(tmp_path / 'work')


@pytest.mark.parametrize('flag', ['--skip-worktree', '--assume-unchanged'])
def test_an_edit_the_index_hides_is_seen_and_put_back(repo, flag):
    """The code under test stayed the agent's, or the grading ended in a git error."""
    repo.write('src/a.py', 'x = 9\n')
    git(repo.root, 'update-index', flag, 'src/a.py')
    _work = str(repo.root)
    assert not testgen._unchanged_since(_work, repo.base, 'src/a.py') and testgen._unchanged_since(_work, repo.base, '.gitignore')
    assert testgen.split_changes(_work, repo.base) == ([], ['src/a.py'])
    testgen.restore(_work, repo.base, ['src/a.py'])
    assert (repo.root / 'src/a.py').read_text() == 'x = 1\n' and repo.changed() == {}
    repo.write('src/a.py', 'x = 9\n')
    testgen._reset(_work, repo.base)
    assert (repo.root / 'src/a.py').read_text() == 'x = 1\n'


def test_a_name_that_reads_as_a_pattern(repo):
    """git takes it as it is written first: held before CR90 too."""
    repo.write('src/[ab].py', 'y = 1\n')
    repo.write('src/a.py', 'x = 5\n')
    repo.base = repo.commit()
    repo.write('src/[ab].py', 'y = 2\n')
    repo.write('src/a.py', 'x = 6\n')
    testgen.restore(str(repo.root), repo.base, ['src/[ab].py'])
    assert repo.changed() == {'src/a.py': (1, 1)}


def test_nothing_is_written_to_another_directory(repo, tmp_path):
    """core.worktree named one: the files were put back there, and a reset removed what it held."""
    (tmp_path / 'else').mkdir()
    (tmp_path / 'else' / 'precious').write_text('1')
    git(repo.root, 'config', 'core.worktree', str(tmp_path / 'else'))
    for _do in (lambda w: testgen.restore(w, repo.base, ['src/a.py']), lambda w: testgen._reset(w, repo.base),
                lambda w: testgen.split_changes(w, repo.base)):
        with pytest.raises(RuntimeError, match='core.worktree'):
            _do(str(repo.root))
    assert os.listdir(str(tmp_path / 'else')) == ['precious'] and not testgen._unchanged_since(str(repo.root), repo.base, 'src/a.py')


def test_copied_lines_are_not_the_repositorys_for_a_replaced_base(repo, tmp_path):
    _lines = ['    assert compute_the_total(order_{}) == {}'.format(_i, _i * 7) for _i in range(12)]
    (tmp_path / 'ref.patch').write_text('--- /dev/null\n+++ b/tests/test_r.py\n' + ''.join('+{}\n'.format(_l) for _l in _lines))
    repo.write('tests/test_mine.py', '\n'.join(_lines) + '\n')
    _reference = (tmp_path / 'ref.patch').read_text()

    def _copied():
        return testgen.copied(str(repo.root), repo.base, ['tests/test_mine.py'], _reference)['copied']
    assert _copied()
    git(repo.root, 'replace', repo.base, repo.commit())
    assert _copied()
