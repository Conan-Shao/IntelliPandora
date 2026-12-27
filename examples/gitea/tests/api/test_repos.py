import base64

import pytest

from data.factories import unique
from flows.repos import new_repo
from ipandora.core import auth
from ipandora.core.assertion import assert_all, field, require, status_is
from ipandora.core.cases import cases

COVERAGE = [{'role': ['outsider', 'reader', 'writer'], 'visibility': ['public', 'private']}]


@pytest.mark.parametrize('case', cases('data/access.yaml'))
def test_access_is_what_was_given(case, url, repos):
    """能读、能写什么，由仓库的可见性和给的权限决定"""
    repo = new_repo(url, private=case.private)
    if case.permission != 'none':
        with auth.identity('alice'):
            require(status_is(repos.add_collaborator(repo, 'bob', case.permission), 204))
    with auth.identity('bob'):
        read = repos.get(repo)
        write = repos.create_file(repo, 'from-bob.txt', 'hello\n')
    assert_all(status_is(read, case.read), status_is(write, case.write))


def test_a_file_reads_back_as_it_was_written(url, repos):
    """写进仓库的文件，读出来一个字节不差"""
    repo = new_repo(url)
    text = '第一行\n\ttabs and trailing spaces  \n'
    with auth.identity('alice'):
        written = repos.create_file(repo, 'docs/notes.txt', text)
        r = repos.get_file(repo, 'docs/notes.txt')
    assert_all(
        status_is(written, 201), status_is(r, 200),
        field(r, 'size') == len(text.encode()),
        field(r, 'content') == base64.b64encode(text.encode()).decode(),
        field(r, 'sha') == field(written, 'content.sha'),
    )


def test_two_repositories_cannot_have_one_name(repos):
    """同一个用户下仓库不能重名"""
    name = unique('twice')
    with auth.identity('alice'):
        first, second = repos.create(name), repos.create(name)
    assert_all(status_is(first, 201), status_is(second, 409))


def test_only_its_owner_deletes_a_repository(url, repos):
    """仓库只有所有者能删；删掉以后就没有了"""
    repo = new_repo(url)
    with auth.identity('bob'):
        refused = repos.delete(repo)
    with auth.identity('alice'):
        there, deleted, after = repos.get(repo), repos.delete(repo), repos.get(repo)
    assert_all(status_is(refused, 403), status_is(there, 200), status_is(deleted, 204), status_is(after, 404))
