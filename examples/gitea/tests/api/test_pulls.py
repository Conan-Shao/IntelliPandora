import pytest

from flows.repos import new_pull, new_repo
from ipandora.core import auth
from ipandora.core.assertion import assert_all, eventually, field, status_is


def test_merging_puts_the_change_on_main(url, repos, pulls):
    """合并以后，改动出现在主分支上，合并请求记为已合并"""
    repo = new_repo(url)
    number = new_pull(url, repo, path='NEWS.md')
    with auth.identity('alice'):
        before = repos.get_file(repo, 'NEWS.md')
        merged = pulls.merge(repo, number)
        after, pull = repos.get_file(repo, 'NEWS.md'), pulls.get(repo, number)
    assert_all(status_is(before, 404), status_is(merged, 200), status_is(after, 200),
               field(pull, 'merged') == True, field(pull, 'merged_by.login') == 'alice')      # noqa: E712


def test_what_is_merged_is_not_merged_again(url, pulls):
    """已经合并的不能再合并一次"""
    repo = new_repo(url)
    number = new_pull(url, repo)
    with auth.identity('alice'):
        first, second = pulls.merge(repo, number), pulls.merge(repo, number)
    assert_all(status_is(first, 200), status_is(second, 405))


def test_a_stranger_cannot_merge(url, pulls):
    """没有写权限的人不能合并"""
    repo = new_repo(url)
    number = new_pull(url, repo)
    with auth.identity('bob'):
        refused = pulls.merge(repo, number)
        after = pulls.get(repo, number)
    assert_all(status_is(refused, 405), field(after, 'merged') == False)      # noqa: E712


def test_two_changes_to_one_file_conflict(url, pulls):
    """两个合并请求加同一个文件：先合并的成功，后一个变成有冲突"""
    repo = new_repo(url)
    one, two = new_pull(url, repo, path='SAME.md'), new_pull(url, repo, path='SAME.md')
    with auth.identity('alice'):
        assert_all(status_is(pulls.merge(repo, one), 200),
                   eventually(lambda: field(pulls.get(repo, two), 'mergeable') == False, within=15))      # noqa: E712
