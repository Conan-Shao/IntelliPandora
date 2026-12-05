# 命令行工具

被测对象是一个命令行工具时，用例用 `cli.run()` 运行它。它就是 `subprocess.run()`：参数、返回值、抛出的异常类型都一样。框架只补四件事：命令记进证据、凭据不进报告、命令不会把整次运行挂住、分清"没跑起来"和"工具答错了"。

不需要安装任何东西。

## 用法

```python
from ipandora.core import cli
from ipandora.core.assertion import assert_all, field


def test_list_orders():
    r = cli.run(['shop', 'orders', 'list', '--json'])
    assert_all(
        cli.exit_ok(r),
        field(r, 'orders').len() > 0,
        cli.stderr(r) == '',
    )
```

一个可以原样运行的例子，用的是 Python 自带的 `json.tool`：

<!-- run -->
```python
import sys

from ipandora.core import cli
from ipandora.core.assertion import assert_all, field

r = cli.run([sys.executable, '-m', 'json.tool'], input='{"orders": [{"id": "A1"}]}')
assert_all(cli.exit_ok(r), field(r, 'orders.0.id') == 'A1')
```

`cli.run(args, *, input=None, timeout=60, check=False, env=None, cwd=None, mask=(), ...)`

- `args`：参数列表。没有列出的参数（`shell=True`、`stdin=` 等）原样交给 `subprocess.Popen`。
- 返回 `subprocess.CompletedProcess`：`returncode`、`stdout`、`stderr`、`args`。另有 `ms`（耗时）和 `command`（报告里显示的命令行）。
- 标准输出和标准错误默认捕获，按 UTF-8 解码成文本，解不了的字节换成 `�`。要字节用 `text=False`，要别的编码用 `encoding=`。
- `timeout` 默认 60 秒；`timeout=None` 不限时。
- 不给 `input` 时标准输入是关闭的：工具停下来提问会读到文件结束，而不是一直等。
- `check=True`：退出码非零时抛 `CommandFailedError`。用例要判断退出码时不要开，用下面的 `exit_ok` / `exit_is`；它适合用在准备数据的步骤上。

## 判定

| 写法 | 判断什么 |
|---|---|
| `cli.exit_ok(r)` | 退出码为 0。**每条用例都要有**，除非预期的就是别的退出码：别的判定都不看退出码 |
| `cli.exit_is(r, 2)` | 退出码正好是 2 |
| `field(r, 'orders.0.id') == 'A1'` | 标准输出按 JSON 读，和 HTTP 响应体一样；不是 JSON 时判定不成立并说明原因 |
| `schema_conforms(r, schema)` | 标准输出符合 JSON Schema |
| `cli.stdout(r).contains('created')`、`cli.stderr(r) == ''` | 原样的文本，严格比较，包括结尾的换行 |
| `cli.lines(r) == ['v1.2.3']` | 标准输出按行拆成列表，不带换行符 |
| `cli.json_lines(r).each('level').is_in(['info', 'warn'])` | 每行一个 JSON。某一行不是 JSON 时判定不成立，写明第几行 |
| `cli.offers(help, '--json', 'list')` | 帮助里列出这些参数和子命令，见下面"参数是契约" |

退出码的判定不成立时，证据里带着标准错误的最后几行：

```text
[FAIL] 命令成功（退出码 0） (api) | exit code = 2 (expected 0); stderr: error: no such order
```

## 凭据

记进证据之前，这些内容被替换成 `***REDACTED***`：

- 名字像凭据的参数的值：`--token X`、`--password=X`、`--api-key X`、`-H 'Authorization: Bearer X'`。
- URL 里的口令：`https://alice:口令@host/r.git`、`postgres://app:口令@db/x`。用户名保留。
- `mask=` 里列出的值，无论出现在命令行、标准输入、标准输出、标准错误还是失败信息里。

```python
import os

from ipandora.core import cli


def test_login():
    password = os.environ['SHOP_TEST_PASSWORD']
    r = cli.run(['shop', 'login', 'alice', password], mask=[password])
    assert cli.exit_ok(r)
```

两件事要知道：

- 短选项（`-p X`）和位置参数没有名字可认，**必须**用 `mask=`。
- 只凭名字判断，所以 `--token-file /path` 的路径也会被替换，`--token -v` 的 `-v` 也会。宁可多遮。只有后一个词明显是另一个长选项（`--verbose`）时，才认为前一个参数没有值。

环境变量只记用例设置或改动了哪些变量的名字，不记值。

`mask=` 的值在判定里也是替换过的：`cli.stdout(r)`、`cli.stderr(r)`、`cli.lines(r)`、`cli.json_lines(r)`、`field(r, ...)` 读到的输出和证据里的一样。原因是判定会把比较的值写进报告。结果对象上的 `r.stdout`、`r.stderr`、`r.args` 是原样的，供用例自己的代码使用（比如取出工具打印的令牌，传给下一条命令）：

```python
import os

from ipandora.core import cli
from ipandora.core.assertion import assert_all, field


def test_token_is_issued(password):
    r = cli.run(['shop', 'login', 'alice', password, '--json'], mask=[password])
    token = r.json()['token']                       # 原样，用例自己用
    again = cli.run(['shop', 'whoami', '--json'], env=dict(os.environ, SHOP_TOKEN=token), mask=[token])
    assert_all(cli.exit_ok(again), field(again, 'user') == 'alice')
```

`env=` 和 `subprocess` 一样是**整个**环境，不是追加：要保留 `PATH` 等变量，从 `os.environ` 复制一份再改。

普通的 `assert r.ok` 失败时，pytest 引用的是脱敏后的命令行和退出码，不是原始参数。

## 超时和没跑起来

| 发生了什么 | 用例里抛出的 | 归因 |
|---|---|---|
| 可执行文件不存在 | `cli.CommandNotFoundError`（是 `FileNotFoundError`） | 环境 |
| 文件没有执行权限 | `cli.CommandNotExecutableError`（是 `PermissionError`） | 环境 |
| 到时限没有结束 | `cli.CommandTimeoutError`（是 `subprocess.TimeoutExpired`） | 环境，中等置信度 |
| `check=True` 且退出码非零 | `cli.CommandFailedError`（是 `subprocess.CalledProcessError`） | 缺陷 |

到时限时，命令和它启动的所有进程一起被杀掉（Linux、macOS 上命令在自己的会话里运行，按进程组杀；不想要独立会话就传 `start_new_session=False`，那样只杀命令本身）。异常的 `output`、`stderr` 是被杀之前已经写出的内容，证据里也有。

超时的归因只有中等置信度：通常是工具依赖的服务没有响应，但工具自己卡死是缺陷，从外面分不出来。失败原因里两种可能都写着。

用例自己[注入故障](faults.md)期间发生的超时，归为"注入的故障"。

## 参数是契约

脚本和 agent 靠参数名调用工具。删掉一个参数是破坏性变更，应该由一条专门的判定报出来，而不是等某条用例以别的方式失败：

```python
from ipandora.core import cli
from ipandora.core.assertion import assert_all


def test_orders_command_surface():
    help_ = cli.run(['shop', 'orders', '--help'])
    assert_all(cli.exit_ok(help_), cli.offers(help_, 'list', 'show', '--json', '--limit'))
```

每个名字是一条判定（"帮助里列出 `--json`"），进[判定清单](judgements.md)；不成立时归因是契约变更。标准输出和标准错误都会查，因为各家工具打印帮助的位置不同。

- 选项（以 `-` 开头）要是独立的词：`--json` 不会在 `--json-lines` 里被找到。git 的 `--[no-]all` 算作同时列出 `--all` 和 `--no-all`。
- 子命令要出现在工具列出子命令的位置：一行的第一个词（`  list    Show orders`、`  list, ls`），或一组选项之一（`{list,show}`）。说明文字里的词不算——否则 `list` 被删掉之后，一句 "list and show orders" 就能让判定继续成立。

输出的结构同理：给机器读的输出（`--json`）用 `schema_conforms` 判断，字段没了是契约变更。

**整个命令面**：`contract.no_breaking_change(cli.surface(cli.run(['shop', '--help'])))` 把帮助里的全部长选项和子命令记成基准，之后少了任何一个都判定不成立，不用逐个写下来。见 [契约基准](contract.md)。

## 报告里看到什么

每条命令是报告"请求"一节里的一行，和 HTTP 请求排在一起：`CLI`、命令行、`exit 0` / `exit 2` / `signal SIGSEGV` / `timeout`、耗时。展开是工作目录和时限、标准输入（有的话）、标准输出、标准错误。失败的命令默认展开。

开了[链路追踪](tracing.md)时，命令的环境里多一个 `TRACEPARENT` 变量，同一条用例的所有命令在一条链路里；工具要自己读这个变量才会把链路传下去。用例自己设了 `TRACEPARENT` 就用用例的。

## 用于 agent 评测

测试工具替 agent 执行命令时，`r.as_tool()` 把这条命令转成[轨迹](eval.md)里的一条工具调用记录（参数已脱敏；失败的命令 `error` 里是退出码和标准错误的结尾），可以直接用来算工具调用出错的比例。

## 不支持的

- 交互式命令：要在伪终端上一问一答的，全屏界面的。
- Windows 没有验证过。代码处理了没有进程组的情况（超时只杀命令本身），但没有在 Windows 上跑过测试。
