from playwright.sync_api import expect

from flows.repos import new_issue, new_pull, new_repo
from ipandora.core import auth
from ipandora.core.assertion import assert_all, field, that
from pages.issue import IssuePage, NewIssuePage
from pages.pull import PullPage


def test_an_issue_made_on_the_page_is_what_the_api_returns(url, page_as, issues):
    """页面上提的工单，接口里能查到，标题和作者一致"""
    repo = new_repo(url)
    shown = NewIssuePage(page_as('bob')).open(repo).submit('The <b>login</b> button is gone')
    expect(shown.title).to_contain_text('The <b>login</b> button is gone')
    with auth.identity('alice'):
        r = issues.list(repo)
    assert_all(that(len(r.fetch_all()), '工单数') == 1,
               field(r, '[0].title') == 'The <b>login</b> button is gone', field(r, '[0].user.login') == 'bob')


def test_closing_on_the_page_closes_it(url, page_as, issues):
    """页面上关闭工单，按钮变成重新打开，接口里也是已关闭"""
    repo = new_repo(url)
    number = new_issue(url, repo)
    shown = IssuePage(page_as('alice')).open(repo, number)
    shown.close_button.click()
    expect(shown.reopen_button).to_be_visible()
    with auth.identity('alice'):
        assert_all(field(issues.get(repo, number), 'state') == 'closed')


def test_a_stranger_sees_no_button_to_close(url, page_as):
    """不是所有者也不是作者的人，看不到关闭按钮"""
    repo = new_repo(url)
    shown = IssuePage(page_as('bob')).open(repo, new_issue(url, repo))
    expect(shown.title).to_be_visible()
    expect(shown.close_button).to_have_count(0)


def test_a_pull_request_is_merged_on_the_page(url, page_as, pulls):
    """页面上合并，页面和接口都显示已合并"""
    repo = new_repo(url)
    number = new_pull(url, repo)
    shown = PullPage(page_as('alice')).open(repo, number).merge()
    expect(shown.merged).to_be_visible()
    with auth.identity('alice'):
        assert_all(field(pulls.get(repo, number), 'merged') == True)      # noqa: E712


def test_a_private_repository_is_not_there_for_others(url, page_as):
    """别人打开私有仓库的页面，看到的是不存在，而不是没有权限"""
    repo = new_repo(url, private=True)
    page = page_as('bob')
    answer = page.goto('/' + repo)
    assert_all(that(answer.status, '状态码') == 404)
    expect(page.get_by_role('link', name=repo.split('/')[1])).to_have_count(0)
