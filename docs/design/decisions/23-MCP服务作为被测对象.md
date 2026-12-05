# 23 MCP 服务作为被测对象

> 状态：**一期已实现**（2026-12-03），见第 9 节；二期（整份能力面的契约基准，和 CLI 共用）尚未开始。来源：决策 21 第 4 节第 2 项。

## 1. 要回答的问题

产品向 agent 提供一个 MCP 服务时，这个服务本身要测：工具还在不在、参数约束变没变、调用的结果对不对、服务崩了算谁的。它和 HTTP 接口是同一类东西——确定性的接口，可以写功能用例和契约检查——只是协议不同，调用方是 agent。

框架自己也提供 MCP 服务（`ipandora mcp`，`core/mcp/server.py`），那是"框架给 agent 用"；本文说的是反过来——"用框架测别人的（或自己的）MCP 服务"。两者无关，只是用同一个 SDK。

## 2. 调研

| 方案 | 结论 |
|---|---|
| **官方 Python SDK（`mcp`）的客户端** | **采用**。`mcp.Client` 接受一条命令（stdio）、一个 URL（Streamable HTTP）或任意传输层；SDK 已在组件登记表里（`mcp` 可选组，2.x），不新增组件 |
| MCP Inspector（官方的调试界面） | 不采用。给人手工点的，不是给用例调的 |
| 自己实现 JSON-RPC 客户端 | 不采用。协议在演进（握手、能力协商、2026 年的无握手模式），跟着 SDK 走 |

需要处理的两件事，都来自 SDK 本身：

1. **SDK 只有异步接口。** 这个框架的用例是同步的（requests、grpcio、Playwright 的同步接口）。让用例作者为了测 MCP 把整套用例改成异步，代价太大。
2. **证据不能靠包装方法。** 逐个包装 `call_tool`、`list_tools`……会漏掉 SDK 自己发的请求（握手；`call_tool` 之后它为了校验结果会自己取一次工具列表），SDK 加了新方法也跟不上。

SDK 2.3.0 的实际行为（在本地跑出来的，写用例时要知道）：

| 情况 | SDK 的表现 |
|---|---|
| 工具抛异常、工具不存在、参数不符合 schema | **不抛异常**：返回结果，`is_error` 为真，原因在文本里 |
| 在时限内没有应答 | `MCPError`，代码 -32001 |
| 服务进程退出 | `MCPError`，代码 -32000，"Connection closed" |
| 命令不存在 | `FileNotFoundError` |
| 读一个不存在的资源 | `MCPError`，服务返回的错误码 |
| 返回 `dict` 而没有输出 schema 的工具 | 没有 `structured_content`，文本是一段 JSON |

## 3. 接口

```python
import sys
from ipandora.core import mcptest
from ipandora.core.assertion import assert_all

def test_add():
    with mcptest.connect([sys.executable, 'server.py']) as server:
        tools = server.list_tools()
        result = server.call_tool('add', {'a': 1, 'b': 2})
    assert_all(
        mcptest.offers(tools, 'add'),
        mcptest.accepts(tools, 'add', {'a': 1, 'b': 2}),
        mcptest.tool_ok(result),
        mcptest.structured(result, 'result') == 3,
    )
```

- `mcptest.connect(server, timeout=30, env=None, cwd=None, mask=(), **交给 mcp.Client)`：`server` 是一条命令（列表）、SDK 的 `StdioServerParameters`、一个 URL，或 SDK 的任意传输层。离开 `with` 时会话关闭，本次启动的服务进程被停掉（SDK 负责，包括它的子进程）。
- 得到的会话就是 **`mcp.Client`，同步地调用**：方法名、参数、返回的对象都是 SDK 的，没有重新声明。做法是在一个独立线程的事件循环上运行 SDK（anyio 的 blocking portal，anyio 是 SDK 自己的依赖），会话对象把每个异步方法转成"提交并等待"。SDK 加了新方法，这里不用改。`server.client` 是 SDK 的客户端本身。
- 自己用异步写的用例：`mcp.Client(mcptest.Recording(transport, '名字'))`，只取证据这一层。

模块叫 `mcptest` 而不是 `mcp`：用例里往往同时要 `from mcp import ...`（SDK），同名会互相遮住。gRPC 那一层叫 `rpc` 是同样的考虑。

## 4. 证据

记录点在**传输层**：`Recording` 包在 SDK 的传输层外面，读写两个方向的消息流过时各看一眼。发出一个请求就在用例的证据里记一条（`protocol: mcp`），应答到了补上结果。所以握手、SDK 自己发的 `tools/list`、用例通过 `server.client.session` 直接发的请求，全都在。

每条记录：方法和对象（`tools/call add`、`resources/read shop://orders/A7`）、参数、结果、耗时、结论。结论是 `OK`、`isError`（工具报告了错误）、`error -32602`（服务返回的错误码）、`timeout`、`closed`。每条消息里的 `_meta`（客户端名称、协议版本，每个请求都带）不进证据。

另有一条 `connect`：启动的命令（按 CLI 那一层的规则脱敏）、握手耗时，以及**服务写到标准错误的全部内容**（保留结尾 2 万字符）——用例启动的服务，它的日志和崩溃信息就在这里。

会话可以跨用例（放在 module 或 session 级的 fixture 里，启动一次服务要一秒左右）：每次调用记在发起调用的那条用例名下。

脱敏：`mask=` 的值在命令行、参数、结果、标准错误里都被替换；报告生成时再过全局规则（`token` 一类的字段、JWT、URL 里的口令）。`env` 只记变量名。

## 5. 归因

| 发生了什么 | 用例里看到的 | 归因 |
|---|---|---|
| 命令不存在、不能执行 | `cli.CommandNotFoundError` / `CommandNotExecutableError`（和 CLI 那一层同一个类型） | 环境（高） |
| 服务起来了但握手没完成（进程退出，或不应答） | `mcptest.McpNotStartedError`，带着标准错误的结尾 | 环境（**中**）：理由里写明"如果是服务一启动就崩溃，那是缺陷" |
| 调用在时限内没有应答 | `mcptest.McpTimeoutError`（是 `MCPError`，代码不变） | 环境（中），理由同 CLI 的超时；注入故障期间归"注入的故障" |
| **本次启动的**服务在调用期间退出 | `mcptest.McpServerGoneError`（是 `MCPError`），带着标准错误的结尾 | **缺陷（高）**：被测服务崩溃了，和 App 崩溃同样处理 |
| 连到别处的服务，连接在调用期间关闭 | 同上，信息不同 | 环境（中）：分不清是它崩溃还是网络断开 |
| 服务返回错误码（`MCPError`，其他代码） | SDK 的 `MCPError`，不改 | 缺陷（中）：这是服务的应答。错误信息里的"timed out"之类是服务自己的说法，不按传输失败算 |
| 工具报告了错误（`is_error`） | 不抛异常；`tool_ok()` 不成立 | 缺陷 |
| 少了工具，或一组参数不再合法 | `offers()` / `accepts()` 不成立 | 契约变更 |

"服务崩溃是缺陷"只对本次启动的服务成立：进程是用例起的，它退出了，没有别的解释。

## 6. 判定

- `tool_ok(result)` / `tool_error(result)`：工具有没有报错。**每条调用工具的用例都要有 `tool_ok`**——工具失败时调用照样返回，别的判定不看这个标志。
- `text(result)`：结果里的文本块，换行连接，是一个可以 `==`、`.contains()`、`.matches()` 的值。
- `structured(result, 'order.status')`：结构化结果里的值。有 `structured_content` 就读它；没有而文本是单独一段 JSON 时读文本（没有输出 schema 的工具返回 `dict` 就是这样）；都不是则判定不成立并说明。
- `offers(listing, 'add', 'order')`：服务列出了这些工具（或提示词、资源、资源模板——取决于传进来的是哪种列表）。每个名字一条契约判定。
- `accepts(tools, 'order', {'order_id': 'A1'})`：这组参数按工具公布的输入 schema 是合法的。契约判定，**不调用工具**。

`accepts` 是这一期契约检查的主要手段，思路是"把调用方今天会发的调用写下来"：参数改名、新增必填、类型收窄，写下来的调用就不再合法，判定不成立，归因是契约变更。因为不调用工具，对有副作用的工具（下单、退款）也能做。它不依赖基准文件，判定的内容全在用例里。

## 7. 二期：能力面的基准

`accepts` 只覆盖用例写到的调用。二期做整份能力面（工具、参数 schema、输出 schema、提示词、资源模板）的基准：提交在仓库里，和当前的比较，按破坏性分类——删了工具、新增必填参数、删了参数、类型或枚举收窄是破坏性的；新增工具、新增可选参数不是；描述变了单独列出（对 agent 来说描述会影响行为，但不算契约破坏）。没有基准是缺口，不是通过；更新基准走 `--update-baseline`，和性能基准同一套流程。

JSON Schema 的"兼容"在一般情形下判定不了，二期只处理对象的属性、必填、类型、枚举；看不懂的差异按"变了，无法判断是否兼容"报出来，由人重新确认基准——宁可误报。

CLI 的命令面基准（决策 22 第 6 节）和这个共用一套"基准、破坏性分类、更新流程"，区别只在怎么得到能力面：MCP 是结构化的，CLI 要从帮助文本里提取。

## 8. 不做的

- **采样、征询（elicitation）、根目录**等服务向客户端发起的请求：SDK 的回调参数原样可用（`connect(..., sampling_callback=...)`），框架不做额外的事，证据里也只记客户端发出的请求。
- **用 LLM 驱动工具调用**（"让一个 agent 来用这个服务，看它用得对不对"）：那是 agent 评测（`docs/guide/eval.md`），不是这一层。
- **MCP 服务的性能、并发**：这一期不做。
- **进程内直连**（把服务对象直接交给 `mcp.Client`）：那条路不经过传输层，这里的证据记录不生效；用 stdio 起一个真实的进程，测到的也更接近用户拿到的东西。

## 9. 验收（一期）

`test/testmcptest/test_mcptest.py`，34 条，全部在本地通过。被测对象：

1. **一个用官方 SDK 写的服务**（`test/testmcptest/shop_server.py`），作为进程启动，经 stdio 通信。带一个会睡 30 秒的工具和一个会直接退出进程的工具。
2. **框架自己的 MCP 服务**（`ipandora mcp`），按用户测自己服务的方式来测：作为进程启动，核对它提供的 4 个工具、agent 实际会发的几组参数都合法、不存在"生成用例"和"接受基线"的工具（决策 21 的约定），再调用一次 `list_runs`。这同时是框架对自己 MCP 能力面的一条契约用例。

| 验收项 | 怎么验的 |
|---|---|
| 会话就是 SDK 的客户端 | 返回值是 SDK 的类型；工具、资源、提示词各调一次；不存在的方法是 `AttributeError` |
| 每个请求都在证据里 | 握手、列工具、调用、读资源各一条，结论分别正确；参数和结果里没有 `_meta` |
| 跨用例的会话 | 同一个会话先后在两条用例里调用，各自的证据只有自己的请求 |
| 超时 | 1.5 秒时限调一个睡 30 秒的工具：15 秒内返回，证据里是 `timeout`，归因是环境（中） |
| 服务崩溃 | 调用让进程退出的工具：异常里和证据里都有它最后写到标准错误的话，归因是缺陷（高）；之后的调用仍然报"已退出" |
| 握手前退出、握手不应答、命令不存在 | 三种各一条，归因分别是环境（中）、环境（中）、环境（高） |
| 服务返回的错误码 | 读不存在的资源：`MCPError` 原样抛出，归因是缺陷（中）；错误信息里写"timed out"也不变 |
| 契约判定 | 少了的工具、不再合法的参数，归因都是契约变更；schema 本身不合法时是一条不成立的判定而不是异常 |
| 脱敏 | 命令行里的凭据、`mask=` 的值、`env` 的值在证据里找不到；用例代码读到的结果是原样的 |
| 完整的一次运行 | 四条用例共用一个服务：通过、工具报错（缺陷）、少了工具（契约变更）、服务崩溃（缺陷） |

验收中改掉的一处：`accepts` 遇到 jsonschema 不认识的类型（`{'type': 'no-such-type'}`）会抛异常，而判定不应该抛异常。现在是一条不成立的判定。

**没有验证的**：

- **Streamable HTTP**：`connect('https://…')` 的代码路径和 stdio 共用记录、归因逻辑，但没有起一个 HTTP 的 MCP 服务来验收。支持矩阵里应写"未验证"。
- **官方的参考服务**（`@modelcontextprotocol/server-everything`）：决策 21 提到用它验收。它是 npm 包，在 CI 里用要按决策 15 做 Node 组件的准入（锁定版本、许可、`npm audit`）。这一期先用官方 SDK 写的服务和框架自己的服务；参考服务的验收单独立项。
- **1.x 版本的 SDK**：登记表要求 `mcp>=2.0`，没有在 1.x 上跑过。

## 附：CR36 的修正（2026-12-03）

审查（`docs/design/reviews/36-CR36.md`）改了本文的几处：

1. **第 9 节"没有验证的：Streamable HTTP"不再成立。** 同一个示例服务以 HTTP 方式起成进程、经 URL 连接，列工具、调用、工具报错、超时都验证过，记录和归因与 stdio 一致。
2. **第 4 节的标准错误**：除了 `connect` 那一条上的全部内容，每个请求还记下它等待期间服务写的那一段。会话跨用例时，`connect` 属于打开会话的用例，后面的用例只能从自己的请求上看到服务的日志。
3. **第 5 节的归因表补一行**：连不上一个 URL 上的服务——`mcptest.McpUnreachableError`（是 `McpNotStartedError`）——环境（高）。
4. **第 4 节的脱敏**：`mask=` 的值在参数和结果的结构里替换，不是在 JSON 文本上；含引号、换行的值原来替换不到。

## 附：二期已实现（2026-12-05）

整份能力面的契约基准见决策 27（`docs/design/decisions/27-契约基准.md`）：`contract.no_breaking_change()`，和 MCP、CLI 共用一套基准、破坏性分类和 `--update-baseline` 流程。
