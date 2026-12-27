from flows.repos import new_repo
from ipandora.core import perf
from ipandora.core.assertion import assert_all


def test_a_repository_page_loads_in_time(url, page_as):
    """仓库首页：最大内容绘制不超过 2.5 秒，布局不跳"""
    repo = new_repo(url)
    home = perf.page_load(page_as('alice'), url + '/' + repo)
    assert_all(home.lcp.at_most(2500), home.cls.at_most(0.1), perf.no_regression(home.transfer))
