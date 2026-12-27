"""What cases start from: a repository, an issue, a pull request. Made through the API, as a user."""
from apis.issues import IssueApi, PullApi
from apis.repos import RepoApi
from data.factories import unique
from ipandora.core import auth
from ipandora.core.assertion import require, status_is


def new_repo(url: str, owner: str = 'alice', private: bool = False) -> str:
    """A repository of `owner`'s with a README on main: `alice/repo-1`."""
    with auth.identity(owner):
        r = RepoApi(url).create(unique('repo'), private=private)
    require(status_is(r, 201))
    return r.json()['full_name']


def new_issue(url: str, repo: str, author: str = 'alice', title: str = 'It breaks') -> int:
    with auth.identity(author):
        r = IssueApi(url).create(repo, title)
    require(status_is(r, 201))
    return r.json()['number']


def new_pull(url: str, repo: str, author: str = 'alice', path: str = 'NEWS.md') -> int:
    """A pull request that adds one file, from a branch of the same repository."""
    branch = unique('branch')
    with auth.identity(author):
        require(status_is(RepoApi(url).create_file(repo, path, 'from {}\n'.format(branch), new_branch=branch), 201))
        r = PullApi(url).create(repo, 'Add ' + path, head=branch)
    require(status_is(r, 201))
    return r.json()['number']
