# 契约基准

把一个 MCP 服务提供的整个面（工具、参数和结果的 schema、提示词、资源），或一个命令行工具的选项和子命令，记成基准提交在仓库里；之后每次运行都和它比，**有破坏调用方的变化就判定不成立**，归因是契约变更。设计见 [决策 27](../design/decisions/27-契约基准.md)。

`mcptest.offers()`、`accepts()`、`cli.offers()` 核对的是用例写下来的那几项；契约基准核对的是全部，包括没人想到要写的。

## MCP 服务

```python
import sys

import pytest

from ipandora.core import contract, mcptest
from ipandora.core.assertion import assert_all


@pytest.fixture(scope='module')
def shop():
    with mcptest.connect([sys.executable, 'shop_server.py']) as server:
        yield server


def test_the_shop_server_keeps_its_contract(shop):
    assert_all(contract.no_breaking_change(mcptest.surface(shop)))
```

`mcptest.surface(server)` 读出服务在能力声明里列出的每一种清单的每一页。基准按服务启动时自报的名字存；要换名字或者一个服务有两种读法，给 `name=`。

## 命令行工具

```python
from ipandora.core import cli, contract
from ipandora.core.assertion import assert_all


def test_the_shop_cli_keeps_its_options():
    assert_all(contract.no_breaking_change(cli.surface(cli.run(['shop', '--help']))))
```

只读不用猜格式的东西：usage 和选项行里的长选项（`--json`；说明文字里提到的不算）、`{list,show}` 这样的子命令组、`Commands:` 标题下列出的子命令。短选项和别的写法的子命令不在里面——读错了会报出假的"选项被删除"。一条也读不到时，判定里写明。

## 第一次、以及接受变化

- **第一次**：没有基准，判定是缺口（"没有基准"），不算通过也不算失败。
- **录入或接受**：`ipandora run --update-baseline`，和判定基线、性能基准一起写进 `conf/contract_baseline.json`。把它和用例的改动一起提交，评审时看 diff 就知道契约变了什么。
- 判定文字里写着基准的摘要（`基准 3f2a91c04b7e`）。手改基准文件，判定文字就变了，`--fail-on-weakened` 会拦下。

## 什么算破坏性的

| 变化 | 结论 |
|---|---|
| 工具、提示词、资源、选项、子命令没有了 | 破坏性 |
| 参数没有了、新增必填参数、可选变必填、参数的类型或可选值收窄 | 破坏性 |
| 结果里的字段没有了、不再一定会有、结果的类型或可选值放宽、不再声明结果的 schema | 破坏性 |
| 新增工具、选项、子命令、可选参数、结果字段；参数放宽 | 兼容，判定成立，列出来 |
| 描述、标题变了 | 列出来，不算失败 |
| schema 里别的关键字变了（`pattern`、`minimum`、`default`、`oneOf`……） | 无法判断，判定不成立，由人确认后重新录基准 |

参数和结果方向相反：参数放宽是兼容的，结果放宽是破坏性的（调用方会拿到没见过的值）。

模型作为参数（schema 里的 `$defs` / `$ref`）按里面的字段逐个比；`str | None`（只含类型的 `anyOf`）按类型比；枚举不看顺序。

判定的"实际"一栏列出每一处变化，例如：

```
4 项，基准 4 项；破坏性：工具 retire 没有了；破坏性：工具 search 的参数 region 新增了必填参数；兼容：工具 price 新增；描述：工具 search 描述变了
```

## 限制

- 返回普通 `dict` 的 MCP 工具没有结果的 schema，结果里少了字段这里看不出来。让服务声明结果的类型（例如返回 `TypedDict` 或 pydantic 模型），或者照旧用 `mcptest.structured()` 判具体字段。
- 判定写在 `with mcptest.connect(...)` 里面也可以：失败原样报出来。
