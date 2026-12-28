# MCP 服务

被测对象是一个 MCP 服务时——产品提供给 agent 的工具——用例通过官方 SDK 的客户端来调用它。`mcptest.connect()` 给出的会话就是 `mcp.Client`：方法、参数、返回的对象都是 SDK 的，只是可以在普通的同步用例里调用。框架补的是证据、归因和契约判定。

```shell
pip install intellipandora[mcp]
```

> 这一页讲的是**测一个 MCP 服务**。让 agent 通过 MCP 来运行这个框架的用例，是另一回事，见[接入 agent](agents.md)。

## 用法

```python
import sys

import pytest

from ipandora.core import mcptest
from ipandora.core.assertion import assert_all


@pytest.fixture(scope='module')
def shop():
    with mcptest.connect([sys.executable, 'shop_server.py']) as server:
        yield server


def test_order_is_paid(shop):
    result = shop.call_tool('order', {'order_id': 'A1'})
    assert_all(
        mcptest.tool_ok(result),
        mcptest.structured(result, 'status') == 'PAID',
        mcptest.structured(result, 'lines').each('qty') > 0,
    )
```

`mcptest.connect(server, *, timeout=30, env=None, cwd=None, mask=(), ...)`，`server` 可以是：

| 写法 | 含义 |
|---|---|
| `[sys.executable, 'server.py']`（列表） | 把这条命令作为子进程启动，经它的标准输入输出通信。离开 `with` 时进程被停掉 |
| `StdioServerParameters(...)` | 同上，用 SDK 自己的参数对象 |
| `'https://host/mcp'` | 已经在运行的服务，Streamable HTTP |
| SDK 的任意传输层 | 原样使用 |

- `timeout`：每个请求等应答的秒数，默认 30；`None` 不限。
- `env`、`cwd`：子进程的环境变量和工作目录。和 SDK 一样，`env` 是**加在一个很小的默认环境上**（`PATH`、`HOME` 等），不是加在当前进程的全部环境上：服务需要的变量要写出来。
- 其余参数（`sampling_callback` 等）原样交给 `mcp.Client`。
- 会话上的 `shop.list_tools()`、`shop.call_tool()`、`shop.read_resource()`、`shop.get_prompt()`、`shop.server_info`……都是 SDK 客户端的同名成员。`shop.client` 是 SDK 的客户端本身。

启动一个服务通常要一秒左右，所以示例把会话放在 module 级的 fixture 里。每次调用记在发起调用的那条用例名下。

## 判定

| 写法 | 判断什么 |
|---|---|
| `mcptest.tool_ok(result)` | 工具没有报错。**每条调用工具的用例都要有**，见下面 |
| `mcptest.tool_error(result)` | 工具报了错（用例预期如此） |
| `mcptest.text(result).contains('PAID')` | 结果里的文本 |
| `mcptest.structured(result, 'order.status') == 'PAID'` | 结构化结果里的值；路径写法和 `field()` 相同，可以接 `.len()`、`.each()` |
| `mcptest.offers(tools, 'add', 'order')` | 服务列出了这些工具 |
| `mcptest.accepts(tools, 'order', {'order_id': 'A1'})` | 这组参数按工具公布的输入 schema 是合法的 |

### 工具失败时不抛异常

这是 MCP 和 HTTP 最容易混的地方。工具抛了异常、工具名写错了、参数不符合 schema——这三种情况，`call_tool` 都**正常返回**，结果里 `is_error` 为真，原因在文本里：

```text
[FAIL] 工具调用成功（没有报错） (api) | isError = True: Error executing tool order
```

只判断结果内容的用例，会在工具失败时以一种不相干的方式失败（"结果里没有 status"），或者根本不失败。所以先判 `tool_ok`。

### 结构化结果

`structured()` 先读结果的 `structured_content`。工具声明了返回类型（`-> int`、一个数据类）时就有它，例如 `-> int` 的结果是 `{'result': 3}`。没有时——工具返回 `dict` 而没有输出 schema——如果文本是单独一段 JSON，就读那段 JSON。两者都不是，判定不成立并说明原因。

## 工具和参数是契约

agent 靠工具名和参数来调用服务。把调用方依赖的东西写成判定：

```python
import sys

from ipandora.core import mcptest
from ipandora.core.assertion import assert_all


def test_what_agents_rely_on():
    with mcptest.connect([sys.executable, 'shop_server.py']) as shop:
        tools = shop.list_tools()
    assert_all(
        mcptest.offers(tools, 'order', 'refund'),
        mcptest.accepts(tools, 'order', {'order_id': 'A1'}),
        mcptest.accepts(tools, 'refund', {'order_id': 'A1', 'amount': 100}),
    )
```

- `offers`：每个名字一条判定。工具被删掉，判定不成立，归因是**契约变更**。传 `list_prompts()`、`list_resources()`、`list_resource_templates()` 的结果，判断的就是提示词、资源（按 URI）、资源模板。
- `accepts`：把一次今天合法的调用写下来。参数改了名（schema 里不再有这个参数，传了也会被忽略）、新增了必填项、类型收窄了，这次调用就不再合法，判定不成立，归因同样是契约变更。它**不调用工具**，只用 schema 校验，所以对有副作用的工具（下单、退款）也可以写。

这些判定进[判定清单](judgements.md)：有人删掉一条 `accepts`，会作为"判定被移除"报出来。

**整个能力面**：`contract.no_breaking_change(mcptest.surface(server))` 把全部工具、参数和结果的 schema、提示词、资源记成基准，之后的每一处破坏性变化（工具没了、新增必填参数、枚举收窄、结果字段没了……）都判定不成立，包括没有哪条用例写到的。见 [契约基准](contract.md)。

## 没有应答，还是答错了

| 发生了什么 | 用例里抛出的 | 归因 |
|---|---|---|
| 命令不存在 | `cli.CommandNotFoundError`（是 `FileNotFoundError`） | 环境 |
| 连不上 URL 上的服务 | `mcptest.McpUnreachableError`（是 `McpNotStartedError`） | 环境 |
| 服务起来了，握手没有完成 | `mcptest.McpNotStartedError` | 环境，中等置信度 |
| 调用在时限内没有应答 | `mcptest.McpTimeoutError`（是 SDK 的 `MCPError`） | 环境，中等置信度 |
| 本次启动的服务在调用期间退出 | `mcptest.McpServerGoneError`（是 `MCPError`） | **缺陷**：被测服务崩溃了 |
| 服务返回了错误码 | SDK 的 `MCPError`，原样 | 缺陷，中等置信度：这是服务的应答 |
| 工具报告了错误 | 不抛异常，`tool_ok` 不成立 | 缺陷 |

服务崩溃和握手失败时，异常信息里带着服务写到标准错误的最后几行；`McpServerGoneError.stderr` 是全部。

超时和握手失败只有中等置信度，理由和[命令行工具](cli.md)的超时相同：多半是服务依赖的东西没有响应，但也可能是服务自己的问题，从外面分不出来。

## 报告里看到什么

每个发给服务的请求是报告"请求"一节里的一行：`MCP`、方法和对象（`tools/call order`）、结论（`OK`、`isError`、`error -32602`、`timeout`、`closed`）、耗时，展开是参数和结果。

- 第一行是 `connect`：启动的命令、握手耗时，展开有**服务写到标准错误的全部内容**。
- 每个请求展开还有**它等待期间服务写到标准错误的那一段**：服务处理这次调用时打的日志、崩溃时的报错，就在这次调用旁边。会话跨用例时这一点要紧——`connect` 只在打开会话的那条用例里。连到 URL 上的服务没有这些（服务不是用例启动的）。
- SDK 自己发的请求也在：握手，以及第一次 `call_tool` 之后它为了校验结果而取的一次工具列表。
- `mask=` 里的值在命令行、参数、结果、标准错误里都被替换；命令行参数按[命令行工具](cli.md)的规则脱敏；`env` 只记变量名。

## 异步的用例

已经在用 SDK 的异步接口写用例时，只取证据这一层：

```python
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

from ipandora.core import mcptest


async def call_add():
    transport = mcptest.Recording(stdio_client(StdioServerParameters(command='shop-server')), 'shop')
    async with Client(transport) as client:
        return await client.call_tool('add', {'a': 1, 'b': 2})
```

这样写时，超时和连接关闭是 SDK 原本的 `MCPError`，归因按"没有应答"处理（环境，中等置信度）。

## 限制

- **进程内直连**（把服务对象直接交给 `mcp.Client`）不经过传输层，证据记录不生效。用 stdio 起真实的进程。
- 需要 SDK 2.x（`mcp>=2.0`）。
- 拿不到服务进程的退出码（SDK 不暴露）；判断崩溃的依据是连接关闭和标准错误的内容。
- Windows 没有验证过。
