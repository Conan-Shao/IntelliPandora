"""Several users, or one user twice, at the same moment."""
import pytest

from flows.repos import new_pull, new_repo
from ipandora.core import auth
from ipandora.core.assertion import assert_all, field, that
from ipandora.core.concurrency import concurrently


def test_issues_made_at_once_get_numbers_of_their_own(url, issues):
    """同时提 20 个工单：编号不重复、不跳号"""
    repo = new_repo(url)
    with auth.identity('alice'):
        results = concurrently(lambda: issues.create(repo, 'At once'), n=20)
        codes = [r.value.status_code for r in results]
        numbers = [r.value.json().get('number', 0) for r in results]
    assert_all(results.overlap_check(), that(codes, '状态码').each() == 201,
               that(sorted(numbers), '编号') == list(range(1, 21)))


@pytest.mark.xfail(strict=True, reason='Gitea 28.5.0 answers 500, not 405, to the merges that come second')
def test_a_pull_request_is_merged_once(url, pulls):
    """同一个合并请求同时合并 5 次：只有一次成功"""
    repo = new_repo(url)
    number = new_pull(url, repo)
    with auth.identity('alice'):
        results = concurrently(lambda: pulls.merge(repo, number), n=5)
        after = pulls.get(repo, number)
    codes = [r.value.status_code for r in results]
    assert_all(results.overlap_check(), that(codes.count(200), '成功次数') == 1,
               that(codes, '状态码').each().is_in([200, 405, 409]), field(after, 'merged') == True)      # noqa: E712
