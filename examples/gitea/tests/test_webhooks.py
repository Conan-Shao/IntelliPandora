"""What Gitea does when the system it notifies is not there. Broken with Toxiproxy, between the two."""
import pytest

from flows.repos import new_issue, new_repo
from ipandora.core import auth, faults
from ipandora.core.assertion import assert_all, eventually, field, require, status_is, that
from pages.hook import HookPage

RECEIVER = 'http://toxiproxy:8666/cgi-bin/hook'


@pytest.fixture
def receiver(env, monkeypatch):
    """The way from Gitea to the receiver, as a proxy whose faults a case can turn on."""
    monkeypatch.setenv('TOXIPROXY_URL', env.url('toxiproxy', 8474))
    faults.proxy('receiver', listen='0.0.0.0:8666', upstream='receiver:8080')
    return 'receiver'


def _hook(url, hooks, repo) -> int:
    with auth.identity('alice'):
        r = hooks.create(repo, RECEIVER)
    require(status_is(r, 201))
    return r.json()['id']


@pytest.mark.parametrize('kind', ['down', 'silent'])
def test_an_issue_is_made_all_the_same_when_the_receiver_is_not_there(kind, url, page_as, hooks, issues, receiver):
    """接收方断开或不应答时，提工单不受影响；没送到的记为失败，恢复以后照常送到"""
    fault = faults.down(receiver) if kind == 'down' else faults.timeout(receiver)
    repo = new_repo(url)
    shown = HookPage(page_as('alice')).open(repo, _hook(url, hooks, repo))

    new_issue(url, repo, title='before')
    assert_all(eventually(lambda: that(shown.answers(), '投递结果') == ['200'], within=10))      # it can arrive at all
    with faults.injected(fault):
        with auth.identity('alice'):
            r = issues.create(repo, 'during')
        assert_all(status_is(r, 201), eventually(lambda: that(shown.answers(), '投递结果') == ['0', '200'], within=15))
    new_issue(url, repo, title='after')
    assert_all(eventually(lambda: that(shown.answers(), '投递结果') == ['200', '0', '200'], within=10),
               field(r, 'state') == 'open')
