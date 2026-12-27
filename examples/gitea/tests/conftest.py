"""Gitea, started from compose.yaml, its users, and the API clients the cases share."""
import secrets

import pytest

import conftest as login
from apis.hooks import HookApi
from apis.issues import IssueApi, PullApi
from apis.repos import RepoApi
from apis.users import UserApi
from ipandora.core import auth, stack
from ipandora.core.assertion import require, status_is

USERS = ('alice', 'bob', 'carol')
"""alice owns what the cases make; bob is someone else; carol is asked to help."""


@pytest.fixture(scope='session')
def env():
    login.PASSWORDS.update({name: secrets.token_urlsafe(16) for name in ('root',) + USERS})
    with stack.compose('compose.yaml', env={'ADMIN_PASSWORD': login.PASSWORDS['root']}, wait=90) as s:
        login.GITEA['url'] = s.url('gitea', 3000)
        with auth.identity('root'):
            for name in USERS:
                require(status_is(UserApi(login.GITEA['url']).create(name, login.PASSWORDS[name]), 201))
        yield s


@pytest.fixture
def url(env):
    return login.GITEA['url']


@pytest.fixture
def users(url):
    return UserApi(url)


@pytest.fixture
def repos(url):
    return RepoApi(url)


@pytest.fixture
def issues(url):
    return IssueApi(url)


@pytest.fixture
def pulls(url):
    return PullApi(url)


@pytest.fixture
def hooks(url):
    return HookApi(url)


@pytest.fixture(scope='session')
def base_url(env):
    """Where the pages are: `page.goto('/alice/repo')`. The port is known only once Gitea runs."""
    return login.GITEA['url']
