# 教程：测一个真实的服务

从空目录开始，给 [Gitea](https://about.gitea.com)（开源的代码托管服务）写一套用例：接口、权限、页面、并发、故障、页面性能。写完的样子在 [`examples/gitea`](../../examples/gitea/README.md)，30 条用例，下面的代码都摘自那里。换成你自己的服务，步骤是一样的。

## 1. 准备

需要 Python 3.11 或更新、Docker（Compose v2.20 或更新）。

```shell
pip install "intellipandora[web,parallel]"
python -m playwright install chromium
ipandora init --layout full gitea-tests
cd gitea-tests
ipandora run tests                   # 自带的示例能跑通，说明装好了
```

`--layout full` 把接口、造数、页面和用例分开放，各层做什么见[组织用例库](layout.md)。跑通以后，把演示商店的代码删掉：`apis/`、`flows/`、`pages/`、`data/` 和 `tests/` 里的示例，以及 `conftest.py` 里的演示服务。

## 2. 把服务起起来

`compose.yaml` 写被测服务和它的依赖，`stack.compose()` 起它、等它就绪、用完关掉（[依赖环境](stack.md)）。四个要点：

```yaml
services:
  gitea:
    image: docker.io/gitea/gitea@sha256:90653821…     # 按摘要引用：标签可以被改指到别的内容
    environment:
      ADMIN_PASSWORD: ${ADMIN_PASSWORD:?given by tests/conftest.py}   # 口令由夹具随机生成
    ports: ["127.0.0.1::3000"]                        # 只给本机，端口由 Docker 分配，并行时不冲突
    healthcheck:                                      # 就绪以前用例不会开始
      test: ["CMD", "wget", "-q", "-O", "/dev/null", "http://127.0.0.1:3000/api/healthz"]
      interval: 1s
      retries: 60
```

第一个管理员只能用命令建，所以完整的文件里 `command` 先建管理员再启动。其余用户由夹具调接口建：

```python
import secrets

import pytest

from ipandora.core import auth, stack
from ipandora.core.assertion import require, status_is

GITEA, PASSWORDS = {}, {}
USERS = ('alice', 'bob', 'carol')


@pytest.fixture(scope='session')
def env():
    PASSWORDS.update({name: secrets.token_urlsafe(16) for name in ('root',) + USERS})
    with stack.compose('compose.yaml', env={'ADMIN_PASSWORD': PASSWORDS['root']}, wait=90) as s:
        GITEA['url'] = s.url('gitea', 3000)
        with auth.identity('root'):
            for name in USERS:
                require(status_is(UserApi(GITEA['url']).create(name, PASSWORDS[name]), 201))
        yield s


@pytest.fixture(scope='session')
def base_url(env):                       # 页面用例用它：page.goto('/alice/repo')
    return GITEA['url']
```

建用户不成功时用 `require` 说"前置条件不满足"，而不是让几十条用例都失败。

## 3. 谁能登录，怎么登录

用例只说**以谁的身份**做事。怎么拿到凭据，在 `conftest.py` 里写一次（[登录态](auth.md)）：

```python
import secrets

from ipandora.core import auth


class GiteaLogin(auth.Provider):
    login_url = r'/user/login'

    def login(self, name, session):                 # 接口用：用口令换一个令牌
        r = TokenApi(GITEA['url']).create(name, PASSWORDS[name], 'tests-' + secrets.token_hex(4))
        if r.status_code != 201:
            raise RuntimeError('making a token returned {}: {}'.format(r.status_code, r.text))
        return auth.Bearer(r.json()['sha1'])

    def web_login(self, name, page):                # 页面用：在登录页上登录一次
        page.goto(GITEA['url'] + '/user/login')
        page.get_by_label('Username or Email Address').fill(name)
        page.get_by_label('Password').fill(PASSWORDS[name])
        page.get_by_role('button', name='Sign In').click()
        page.wait_for_url(lambda url: '/user/login' not in url)


auth.provider(GiteaLogin())
```

Gitea 的接口令牌不能用来开页面，所以两种都写。登录走接口、凭据在 cookie 里的系统，只写 `login()` 就够了。

## 4. 接口和造数

接口层一个方法对应一个接口，只写路径和参数（`apis/issues.py`）：

```python
from ipandora.core import api


class IssueApi:

    def __init__(self, base_url: str):
        self.base_url = base_url

    @api.http.post('{base}/api/v1/repos/{repo}/issues')
    def create(self, repo: str, title: str, body: str = ''):
        return dict(other_params={'base': self.base_url, 'repo': repo}, json={'title': title, 'body': body})
```

用例从什么状态开始，写成造数函数（`flows/repos.py`）。**每条用例造自己的数据**，不共用一个仓库：这样能并行，也不会因为别的用例先跑而变：

```python
from ipandora.core import auth
from ipandora.core.assertion import require, status_is


def new_repo(url: str, owner: str = 'alice', private: bool = False) -> str:
    """A repository of `owner`'s with a README on main: `alice/repo-1`."""
    with auth.identity(owner):
        r = RepoApi(url).create(unique('repo'), private=private)
    require(status_is(r, 201))
    return r.json()['full_name']
```

## 5. 写用例

一条用例一个行为，先写"谁能做什么"：这类最容易错，错了也最要紧。同一个行为、几组输入的，数据放进文件（`data/access.yaml`）：

```python
import pytest

from ipandora.core import auth
from ipandora.core.assertion import assert_all, require, status_is
from ipandora.core.cases import cases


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
```

拒绝以后，要再看一眼**状态真的没变**，只判 403 不够：

```python
from ipandora.core import auth
from ipandora.core.assertion import assert_all, field, status_is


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
```

跑一个文件，或者几个：

```shell
ipandora run tests/api/test_repos.py
ipandora run tests/api tests/web/test_login_page.py --workers 4
```

**用例失败时先想是不是期望写错了。** 我们写"两个改动冲突"那条时，两个合并请求加的是内容相同的文件，本来就不冲突。报告说"被测系统返回的值与判定不符"，这是事实，但错的是用例。

## 6. 页面和并发

页面类只放定位器和操作，优先用角色和名称（`pages/issue.py`）。页面上做的事，用接口核对结果：

```python
from playwright.sync_api import expect

from ipandora.core import auth
from ipandora.core.assertion import assert_all, field


def test_closing_on_the_page_closes_it(url, page_as, issues):
    """页面上关闭工单，按钮变成重新打开，接口里也是已关闭"""
    repo = new_repo(url)
    number = new_issue(url, repo)
    shown = IssuePage(page_as('alice')).open(repo, number)
    shown.close_button.click()
    expect(shown.reopen_button).to_be_visible()
    with auth.identity('alice'):
        assert_all(field(issues.get(repo, number), 'state') == 'closed')
```

不知道元素叫什么，先让用例失败一次：报告的"失败现场"里有整个页面的角色和名称。

几个请求同时发，用 `concurrently()`（[并行与并发](parallel.md)）。第一条判定确认它们真的重叠了：

```python
import pytest

from ipandora.core import auth
from ipandora.core.assertion import assert_all, field, that
from ipandora.core.concurrency import concurrently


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
               that(codes, '状态码').each().is_in([200, 405, 409]), field(after, 'merged') == True)
```

这条抓到了 Gitea 的一个真实缺陷：只合并了一次，这是对的，但后到的几次返回 500，本该是 405。缺陷不归我们修，所以判定不动，标上 `xfail` 写明原因。它修好以后，这条用例会失败，提醒去掉标记。

## 7. 故障：接收方不在了

Gitea 有事件时会通知别的系统（Webhook）。那个系统不在时，提工单不该受影响。中间放一个 Toxiproxy，用例就能把这段路弄断（[故障注入](faults.md)）：

```python
from ipandora.core import auth, faults
from ipandora.core.assertion import assert_all, eventually, status_is, that


def test_an_issue_is_made_all_the_same_when_the_receiver_is_down(url, page_as, hooks, issues, receiver):
    repo = new_repo(url)
    shown = HookPage(page_as('alice')).open(repo, _hook(url, hooks, repo))

    new_issue(url, repo, title='before')
    assert_all(eventually(lambda: that(shown.answers(), '投递结果') == ['200'], within=10))       # 本来是通的
    with faults.injected(faults.down(receiver)):
        with auth.identity('alice'):
            r = issues.create(repo, 'during')
        assert_all(status_is(r, 201), eventually(lambda: that(shown.answers(), '投递结果') == ['0', '200'], within=15))
    new_issue(url, repo, title='after')
    assert_all(eventually(lambda: that(shown.answers(), '投递结果') == ['200', '0', '200'], within=10))
```

**第一条判定不能省。** 我们最初没写它，"断开以后投递失败"很快就通过了，但那是因为 Gitea 默认禁止访问内网地址，通知一次都没有发出去过，和故障无关。先证明没有故障时是通的，"注入以后不通"才说明问题。

反过来的情况框架会查：Gitea 没有经过这个代理时，断开它当然没有影响，判定都会成立。Toxiproxy 带 `-proxy-metrics` 启动，报告就能写明故障有没有打中；没有打中的用例不算通过（[打中了才算](faults.md#打中了才算)）。

## 8. 页面性能

```python
from ipandora.core import perf
from ipandora.core.assertion import assert_all


def test_a_repository_page_loads_in_time(url, page_as):
    """仓库首页：最大内容绘制不超过 2.5 秒，布局不跳"""
    repo = new_repo(url)
    home = perf.page_load(page_as('alice'), url + '/' + repo)
    assert_all(home.lcp.at_most(2500), home.cls.at_most(0.1), perf.no_regression(home.transfer))
```

绝对预算可以和其他用例一起并行跑。和基准比的时间类指标（`perf.no_regression(home.lcp)`）受机器忙闲影响，单独跑（[Web 性能](web-performance.md)）。

## 9. 接受基线，接进 CI

```shell
ipandora run tests --workers 4 --update-baseline
git add conf/judgements.json
ipandora run tests --workers 4 --fail-on-weakened      # CI 里跑这一句
```

以后谁删了断言、放宽了范围、改了期望值，都会被列出来（[判定清单与基线](judgements.md#判定清单与基线这次通过可不可信)）。并行还是串行，基线都一样。

`ipandora check layout` 检查分层：判定写进了页面类、用例里写了 `time.sleep`，都会指出来。

## 从这里往下

- 换成你自己的服务：先写第 2、3 步，跑通一条"以某个身份读到自己的数据"，再加别的。
- 失败怎么看：[报告、归因](reports.md)。
- 让编码 agent 接着写：生成的项目里已经带了技能文件，见[接入 agent](agents.md)。
