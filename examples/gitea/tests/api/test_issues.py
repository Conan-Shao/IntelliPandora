from flows.repos import new_issue, new_repo
from ipandora.core import auth
from ipandora.core.assertion import assert_all, field, header_is, status_is, that


def test_a_closed_issue_leaves_the_open_list(url, issues):
    """关闭的工单不再出现在未关闭列表里，而在已关闭列表里"""
    repo = new_repo(url)
    kept, closed = new_issue(url, repo, title='Stays'), new_issue(url, repo, title='Goes')
    with auth.identity('alice'):
        r = issues.edit(repo, closed, state='closed')
        still_open, now_closed = issues.list(repo, 'open'), issues.list(repo, 'closed')
    assert_all(
        status_is(r, 201), field(r, 'state') == 'closed', field(r, 'closed_at') != None,      # noqa: E711
        that([i['number'] for i in still_open.fetch_all()], '未关闭') == [kept],
        that([i['number'] for i in now_closed.fetch_all()], '已关闭') == [closed],
    )


def test_a_stranger_reports_but_does_not_close_the_owners(url, issues):
    """别人可以提工单，不能关闭所有者的工单"""
    repo = new_repo(url)
    owners = new_issue(url, repo)
    with auth.identity('bob'):
        reported, refused = issues.create(repo, 'Me too'), issues.edit(repo, owners, state='closed')
    with auth.identity('alice'):
        after = issues.get(repo, owners)
    assert_all(status_is(reported, 201), field(reported, 'user.login') == 'bob',
               status_is(refused, 403), field(after, 'state') == 'open')


def test_the_pages_of_a_list_leave_nothing_out(url, issues):
    """翻页：每个工单恰好出现一次，总数写在响应头里"""
    repo = new_repo(url)
    made = [new_issue(url, repo, title='Issue {}'.format(n)) for n in range(5)]
    with auth.identity('alice'):
        pages = [issues.list(repo, limit=2, page=p) for p in (1, 2, 3)]
    assert_all(
        that([len(p.json()) for p in pages], '每页条数') == [2, 2, 1],
        that(sorted(i['number'] for p in pages for i in p.json()), '全部编号') == made,
        header_is(pages[0], 'X-Total-Count', '5'),
    )


def test_comments_are_counted(url, issues):
    """评论数随评论增加"""
    repo = new_repo(url)
    number = new_issue(url, repo)
    with auth.identity('bob'):
        said = [issues.comment(repo, number, 'text {}'.format(n)) for n in range(2)]
        r = issues.get(repo, number)
    assert_all(*[status_is(s, 201) for s in said], field(r, 'comments') == 2)
