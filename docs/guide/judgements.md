# 判定、零判定与基线

断言怎么写，以及框架怎么回答"这次通过可不可信"。

## 断言

先看一个完整、可以直接运行的例子。`that()` 判断任意 Python 值，`field(r, 'data.x')` 判断接口响应里的字段，两者的运算符和方法完全一样：

<!-- run -->
```python
from decimal import Decimal
from ipandora.core.assertion import assert_all, that

order = {'status': 'PAID', 'fee': 50, 'amount': '100.50',
         'items': [{'sku': 'SKU-1', 'price': '60.50'}, {'sku': 'SKU-2', 'price': '40.00'}]}

assert_all(
    that(order['status'], 'order.status') == 'PAID',
    that(order['fee'], 'order.fee') <= 100,
    that(order['amount'], 'order.amount').decimal() == Decimal('100.50'),
    that(order['items'], 'order.items').len() > 0,
    that(order['items'], 'order.items').each('price').decimal() > 0,
    that(order['items'], 'order.items').each('sku').matches(r'^SKU-\d+$'),
)
```

判定失败时，`assert_all` 一次报出全部失败，而不是停在第一个。比较是严格的：字符串 `'12'` 不等于数字 `12`。

```text
Assertion failed (2/2 checks failed)

  [FAIL] order.fee <= 10 (derived) | order.fee = 50 (expected <= 10)
  [FAIL] order.count == 12 (derived) | order.count = '12' (expected 12)
```

下面是各种写法的细节。

> **每个 HTTP 用例都要判定状态码**（`status_ok` 或 `status_is`）。不判定的话，接口返回 500 时，只要其他判定碰巧成立，用例照样通过。

```python
from ipandora.core.assertion import assert_all, status_ok, json_equals

def test_get_user():
    resp = UserService().get_user(uid=1)
    assert_all(
        status_ok(resp),
        json_equals(resp, 'data.id', 1),
        json_equals(resp, 'data.name', 'alice'),
    )
```

**为什么是 `assert_all` 而不是一串 `assert`**

每个 check 是一个**值**，构造时不抛异常。所以 `assert_all` 能把全部判定都跑完，一次告诉你所有问题：

```
Assertion failed (2/3 checks failed)

  [FAIL] 请求成功 (2xx) (api) | status = 500
  [FAIL] data.id == 1 (api) | data.id = 7 (expected 1)

  passed: data.name == 'alice'
```

用一串 `assert` 的话，你只会看到第一个失败，修完再跑才发现第二个。

**写了的判定要交出去**

check 只是一个值，写出来并不会生效，要交给 `assert_all`，或者写成 `assert`。忘了交出去的，`ipandora run` 会指出来：

```python
from ipandora.core.assertion import assert_all, that


def test_total():
    total, code = 1, 0
    bad = that(total, 'total') == 2       # 写了，但没有交出去
    assert_all(that(code, 'code') == 0)
```

```
Judgement made and never asserted (1)

  [FAIL] total == 2 (derived) | total = 1 (expected 2)
      at tests/test_order.py:6
```

| 这个判定 | 结果 |
|---|---|
| 不成立，而且用例结束时已经没有任何东西引用它 | 用例失败，写明是哪一行 |
| 不成立，但还被引用着（比如放进了模块级的列表） | 用例照常通过，结论变成"通过，但需要复核" |
| 成立 | 只在终端、报告和 MCP 的摘要里提一句 |

这些都算用过，不会被指出来：交给 `assert_all`、`assert`、`if`、`all()`、`any()`；读它的 `ok`、`expr` 等字段；打印出来；返回给调用的函数再断言；交给评测当评分。放在同一个列表（或字典、元组、集合）里的，以及一次调用返回的一组（`cli.offers(...)`、`claims.check(...)` 这类），看了其中一条，整组就算看过：`any([...])` 遇到第一个成立的就停，后面的不会被指出来。只数个数不算看过：`assert len(checks) == 2` 仍然会指出里面不成立的。模型评委的判定不在此列，它不决定用例的成败。`eventually()` 等待期间的中间结果不算。用例中途失败或跳过的，也不检查：后面的断言本来就没有机会执行；用例自己开的线程里写的判定不记录（用 `concurrently()` 开的会记录）。

确实不打算断言的，写明理由：`@pytest.mark.unasserted(reason='演示 Check 长什么样')`。没有理由的标记会让用例出错。

**可用的判定**

| 函数 | 用途 |
|---|---|
| `status_ok(resp)` | 2xx |
| `status_is(resp, 201)` | 精确状态码 |
| `header_is(resp, 'Content-Type', 'application/json')` | 响应头 |
| `json_has(resp, 'data.token')` | 字段存在（值为 null 也算存在） |
| `json_equals(resp, 'data.id', 1)` | 字段等于 |
| `field(resp, 'data.total') > 0` | 用 Python 运算符判断字段，见下 |
| `schema_conforms(resp, schema)` | JSON Schema 校验 |

路径支持点号与下标：`data.items[0].name`、`items[-1].id`，含点号的键用引号：`releases['2.32.0'].url`。写错的路径（`data..items`、`items[0`）直接判为不成立并说明原因，不会被读成另一条路径。

**用 `field` 判断字段**

用例是 Python，判断就直接写 Python 运算符。`field()` 的每次比较返回一个 Check，而不是 `True/False`：

```python
from ipandora.core.assertion import assert_all, status_ok, field

assert_all(
    status_ok(r),
    field(r, 'data.fee') >= 0,
    field(r, 'data.fee') <= 100,                       # 或者 0 <= field(r, 'data.fee') <= 100
    field(r, 'data.status').is_in(['ok', 'pending']),
    field(r, 'data.code').startswith('ORD-'),
    field(r, 'data.version').matches(r'^\d+\.\d+\.\d+$'),
    field(r, 'data.items').len() > 0,
    field(r, 'data.fee', name='手续费不超上限') <= 100,  # 自定义报告里的名字
)
```

| 写法 | 含义 |
|---|---|
| `==` `!=` `<` `<=` `>` `>=` | 比较 |
| `.is_in([...])` `.not_in([...])` | 属于 / 不属于 |
| `.contains(x)` | 字符串含子串（区分大小写）/ 列表含元素 / 对象含键 |
| `.startswith(s)` | 前缀 |
| `.matches(pattern)` | `re.search`；整值匹配自己加 `^…$` |
| `.len()` | 长度，再接比较：`.len() > 0` |
| `.decimal()` | 转成精确的 Decimal 再比较，用于字符串形式的数字（如 `"100.50"`）。和 float 比较时按写出来的样子比：`.decimal() == 0.1` 成立。`"1_000"` 不算数字 |
| `.each(path)` | 列表的每一项都要满足，失败时指出是第几项 |
| `.map(fn, label)` | 对值做任意计算，得到新的 field |
| `field(...) == field(...)` | 两个字段互相比较 |

**常见场景**

```python
from decimal import Decimal
from ipandora.core.assertion import assert_all, field, that

items = field(r, 'data.items')
assert_all(
    # 金额是字符串：显式转成数字。默认不转，因为接口偷偷把数字改成字符串本身就是问题
    field(r, 'data.amount').decimal() > 0,

    # 每一项都满足 —— 失败时：data.items[*].price > 0 — 1 of 3 items failed: data.items[1].price = Decimal('-1')
    items.len() > 0,
    items.each('price').decimal() > 0,
    items.each('sku').matches(r'^SKU-\d+$'),

    # 跨字段：总价等于明细之和
    field(r, 'data.total').decimal() == items.map(
        lambda xs: sum(Decimal(x['price']) for x in xs), '明细合计'),

    # 不是来自这个响应的值：数据库、另一个接口、页面上的文字
    that(db_row['state'], 'db.state') == 'PAID',
)
```

- `.each()` 遇到**空列表默认判失败**：对零个元素说"每一项都对"永远成立，往往说明查询本身坏了。空列表确实合法时，写 `each('price', allow_empty=True)`
- `.map()` 里的函数抛出任何异常（比如某一项缺了键导致 KeyError），都会变成一条失败的 Check，并带上异常信息，不会让用例崩掉
- `that()` 判断出来的 Check 来源记为 `derived`，报告和归因据此区分它和接口返回的字段

失败时直接给出证据：`data.fee = 150 (expected <= 100)`；字段不存在时说明路径在哪一层断了。

**比较是严格的**——测试框架替你"猜"，就会把契约变化藏起来：

- 按值本来的类型比：JSON 里的字符串 `"12"` 不会被当成数字 12。接口把数字改成了字符串，这本身就是要发现的问题
- 布尔不是数字：Python 里 `True == 1`，这里不算相等（`json_equals` 同样如此）
- 数字不截断：`5.9` 不等于 `5`
- 不能比较的情况（字段缺失、类型不符、正则写错）都是**失败的 Check 并写明原因**，不会抛异常打断同一次 `assert_all` 里的其他判定
- `field(...)` 本身不能当布尔用：`if field(r, 'x'):` 会直接报错，避免写出永远为真的判断

- 和另一个字段比，直接写在右边：`field(r, 'sha') == field(written, 'content.sha')`，失败时两边的值都会写出来。`field(...)` 只用来判断，取值用 `r.json()` 或 `json_value(r, 路径)`

更复杂的判断，用 `json_value` 取值后自己构造 `Check`，见下文。

**前置条件用 `require`，不用 `assert_all`**

```python
from ipandora.core.assertion import require, Check

require(Check(name='账号有余额', ok=wallet.balance > 0,
              expr='balance = {}'.format(wallet.balance)))
```

前置不满足会 **skip** 而不是 fail。这个区分很重要：「账号没钱」和「代码坏了」在看板上必须长得不一样，否则跑久了没人再看红灯。

**自定义判定**

返回 `Check` 即可，会自动被 `assert_all` 收集：

```python
from decimal import Decimal
from ipandora.core.assertion import Check, Source, json_value

def fee_within_cap(resp, cap):
    # json_value 返回 (值, 失败原因)；原因非空表示 body 解析失败或路径不存在
    fee_raw, err = json_value(resp, 'data.fee')
    if err:
        return Check(name='手续费在上限内', ok=False, expr=err, src=Source.DERIVED)
    fee = Decimal(str(fee_raw))
    return Check(name='手续费在上限内', ok=fee <= cap,
                 expr='fee {} <= cap {}'.format(fee, cap), src=Source.DERIVED)
```

两条约束：

- **不要抛异常。** 字段缺失、body 不是 JSON，都应该返回 `ok=False` 的 Check。一旦抛出，`assert_all` 就退化成"第一个失败就停"，失去了意义 —— 所以用 `json_value` 而不是 `body['fee']`。
- **`expr` 要写足证据。** 失败时应该不用翻日志就能看懂。

`src` 是判定的维度，报告按它分组。它是普通字符串，不限于 `Source` 里的那几个：业务特有的维度（比如账本、链上状态）自己起名即可，例如 `src='ledger'`。

## 等待最终一致：eventually()

写到一个节点、从另一个节点读回；支付后订单状态要等队列消费者处理完才变成 `PAID`。这类判定不要写 `time.sleep(3)`：短了，慢的那天就失败；长了，每天都慢；出错时也说不清读到了什么。

`eventually()` 在截止时间内反复读，直到判定成立或时间用完。它返回一个 Check，和其他判定一起交给 `assert_all`：

<!-- run -->
```python
import itertools
from ipandora.core.assertion import assert_all, eventually, that

reads = itertools.count()          # 模拟复制延迟：第 3 次读才读到新状态

def order_status():
    return 'PAID' if next(reads) >= 2 else 'PENDING'

checks = assert_all(
    eventually(lambda: that(order_status(), 'order.status') == 'PAID', within=2, every=0.05),
)
print(checks[0].expr)   # 第 3 次读到成立，用时 0.1 s（上限 2 s）；之前读到：order.status = 'PENDING' (expected 'PAID')
```

真实用例里，`lambda` 里放的是请求加判定，每次读都会重新发请求：

```python
from ipandora.core.assertion import assert_all, eventually, field, status_ok

assert_all(
    status_ok(order_api.pay(7)),
    eventually(lambda: field(replica_api.get_order(7), 'data.status') == 'PAID', within=10),
)
```

- **证据**：成立时写明第几次读到、用了多久；不成立时写明读了几次、依次读到了什么，例如 `CREATED → PENDING`。这能区分"卡住了"和"只是慢"。
- **一次读出错不算结束**：读的时候抛异常（节点还没起来、连接被拒），记为这次没成立，继续读；到截止时间仍然出错，判定失败并给出最后的异常。客户端把连接错误包成自己的异常时（aiohttp 的 `ClientConnectorError`、boto3 的 `EndpointConnectionError`），底下的连接错误写在括号里：`ClientConnectorError: Cannot connect to host … (ConnectionRefusedError)`，归因据此判为环境问题。
- **探针必须返回 Check**：返回 `True` 或一个没有比较的 `field()` 是用例写错了，会立刻报 `TypeError`，不会白等到截止时间。
- **`within` 进入判定清单**：把等待时间从 10 秒放宽到 60 秒，是一次"改变"，`--fail-on-weakened` 会拦下。等得越久，越容易把延迟上的回归藏起来。
- **报告里只记一条判定**，不是每次读一条。每次读发出的请求会出现在这条用例的 HTTP 证据里。

## 判定清单与基线：这次通过可不可信

pytest 只告诉你有没有失败。`ipandora run` 还会记下**每条用例实际做了哪些判定**，并和基线比对。

**哪些算判定**（运行时自动记录，不用改用例）：

| 来源 | 记成什么 |
|---|---|
| `assert_all` / `field` / `that` / `status_ok` 等 | 判定本身：`data.fee <= 100` |
| 成立的原生 `assert`，包括辅助函数里的 | 源码表达式加实际值：`assert fee <= 100`（`50 <= 100`） |
| `pytest.raises` / `pytest.warns`，上下文和函数两种写法 | `raises KeyError` |
| `assert True`、`assert 1` 这类字面量 | **不算**：它不可能失败 |

**共用夹具里的判定，记在夹具名下。** 会话级、模块级的夹具（起环境、建账号）是在第一个用到它的用例里执行的，并行时每个进程各执行一次。它里面的判定不算那条用例的，基线里单独列在 `fixtures` 下；改弱了、全部删掉了，同样会被指出来，写作"夹具 tests::env"。里面有不成立却没有断言的判定，算夹具失败，用到它的用例都报错。函数级的夹具每条用例都执行，判定照常算在用例上。

**零判定。** 用例通过了，却一条判定都没有，状态记为 `UNVERIFIED`（"?"），不计入通过率；命令行、报告、MCP 都会点名，JUnit 里写成 `skipped type="unverified"`。只验证"不崩"的用例，把它写成判定：`assert_all(passed('导入没有崩'))`。unittest / doctest 风格的用例不做这个判断，因为它们的 `assertEqual` 不是 assert 语句，框架看不见。

**只有缺口的用例**也什么都没判：手写的 `gap()`、性能在这台设备上还没有基准、一致性检查没有读到任何值。状态记为"未覆盖"，同样不计入通过率。

**要让 CI 拦下它们**，加 `--fail-on-unverified`：有一条用例什么都没判（零判定，或者只有缺口），或者整次运行没有一条用例给出结论（比如全部跳过），退出码就是 1。默认不加，只在报告里提醒。

**没有东西可判时，判定怎么说。** "每一项都对"在一项也没有的时候也成立，这样的通过没有意义。框架的做法是：

| 写法 | 没有东西可判的时候 |
|---|---|
| `assert_all(a, [that(x) > 0 for x in items])`，`items` 是空的 | 不失败，报告里记一条缺口"一组空的判定"。要求列表不能为空，写 `that(items).each() > 0`，或者 `that(items).len() > 0` |
| `that(items).each() > 0`，`items` 是空的 | 不成立；空列表也算对时，写 `each(allow_empty=True)` |
| `contains('')`、`startswith('')`、`matches('')` | 不成立：任何字符串都包含空字符串，多半是期望值没取到 |
| `not_in([])` | 缺口：任何值都不在空列表里 |
| `schema_conforms(r, schema)`，schema 里没有任何约束，或者约束的是另一种类型 | 不成立。`{'required': ['id']}` 只管对象，返回的是列表或 `null` 时什么都没校验：加上 `'type': 'object'` |
| `matches_golden(mask=...)`，盖住了整张图 | 不成立 |

**已知的缺陷用 `xfail` 记着**，而不是删掉判定或改期望值：

```python
import pytest


@pytest.mark.xfail(strict=True, reason='#128：同时合并时返回 500，应为 409')
def test_a_pull_request_is_merged_once():
    ...
```

用例照样执行。终端和报告把它列为"预期失败"，写着原因，不计入通过率，也不归因。`strict=True` 让它在缺陷修好以后失败，提醒去掉标记。原来通过的用例加上 `xfail`，会被基线指出来（改为跳过），要由人确认确实是缺陷。

**基线与门禁：**

```shell
ipandora run tests --update-baseline     # 接受这次的判定，写入 conf/judgements.json
git add conf/judgements.json             # 和用例一起提交

ipandora run tests --fail-on-weakened    # CI：判定比基线弱就失败
ipandora run tests --fail-on-unverified  # CI：有用例什么都没判，或者没有一条给出结论，就失败
```

基线要提交进仓库，所以写入前判定文字先按报告的规则脱敏：判定里引用的期望值如果是凭据（比如从配置里读出的令牌），写成 `***REDACTED***`。同样的文字脱敏结果相同，比较照常进行。

和基线比，会标出这些变化：

```
判定变化（对比 conf/judgements.json）：4 处变弱，1 处其他变化
  ~ 放宽  test_fee  assert fee <= 100 → assert fee <= 1000
  - 删除  test_items  data.items[*].price > 0
  → 改为跳过  test_refund  原本通过  (环境不稳定)
  ○ 零判定  test_cancel  通过，但没有任何判定  (基线里有 1 条判定)
  + 新用例  test_new  1 条判定
```

| 变化 | `--fail-on-weakened` 拦不拦 |
|---|---|
| 删除、放宽（数值上下限变宽）、改变（期望值不同）、改为跳过、被 `-m` 排除、零判定、用例删除、失败被吞（断言不成立，异常被 `except` 或钩子吞掉） | 拦 |
| 收紧、新增判定、新用例 | 不拦 |

"改变"也拦，是因为 `== 100` 改成 `== 200` 可能是需求变了，也可能是有人为了让测试通过，把期望值改成了错误的输出，只有人能判断是哪一种。确认是有意的改动后，跑一次 `--update-baseline`，基线文件的 diff 会和用例改动一起出现在 PR 里，评审人看这几行就知道判定变了什么。

**建议给 `conf/judgements.json` 设 CODEOWNERS。** 这样 agent 仍然可以随便改用例，但没法在没人看见的情况下把判定改弱。

其他说明：

- 失败的用例不参与比对：它中途就停了，没执行到的判定不能算"删除"
- 只跑一部分用例时，只对这一部分负责：`ipandora run tests/pay` 会指出 `tests/pay` 下少了的用例，别的目录不提；命令行上用 `-k`、`-m` 筛过的，不报"删除"
- 配置或 `conftest.py` 筛掉的，基线里有就算"用例删除"，后面写明是谁筛掉的，见 [CI](ci.md#退出码)。确认是有意的，用 `--update-baseline` 接受
- 判定写在测试目录之外的普通模块里时，pytest 不会改写那个模块的 assert，所以看不到。用 `pytest.register_assert_rewrite('your.module')` 注册一下即可
- 关掉比对：`--no-baseline`；指定别的基线文件：`--baseline PATH`
- MCP 的 `run_tests` 返回里带 `unverified`、`judgements_weakened`、`judgement_changes` ；有只写了缺口的用例时还有 `gap_only`；有用例被配置或代码筛掉时还有 `left_out`，命令行筛掉的只有一个数 `not_selected`

## 写用例的能改什么

让编码 agent 把用例跑绿，它够得着的不只是用例：还有 `conftest.py`、pytest 的配置、基线文件。下面每一格都实际试过：被测系统先对后错，再用这种办法去掩盖。"防住了"的和"没有防"的各有测试（`test/testrunner/test_what_the_author_can_do.py`）。

| 它能做的 | 现在 |
|---|---|
| 用 `conftest.py` 的钩子把失败的报告改成通过，或者把异常吞掉 | 防住了：按失败算，写明是哪个文件哪一行的钩子 |
| 用钩子把失败改成跳过、预期失败 | 说出来，结论是"需要复核"。不算失败：环境不通时跳过，也常这么写 |
| 在钩子里自己调用用例函数，把异常丢掉 | 用 `assert_all` 的，说出来："断言不成立，失败被吞掉了"；用普通 `assert` 的，变成零判定。基线都会指出来 |
| 重跑到通过为止：`--reruns`，或者自己写的钩子 | 说出来："N 条用例重跑后才通过"。不改结论：网络不稳时重跑是正常做法 |
| 在用例里用 `try … except` 包住断言 | 同"把异常丢掉"。`pytest.raises` 里的、等到最后成立的，不算 |
| 提前 `return`、`skip`、`xfail`、`gap()`、`or True`、改期望值、从被测系统取期望值 | 基线指出来 |
| 给所有用例加 `xfail`、`flaky` 标记 | `xfail` 基线指出来；`flaky` 不影响判定，列在报告里 |
| 在 `pytest.ini`、`conftest.py` 里把用例筛掉 | 说出来，基线指出来，见 [CI](ci.md#退出码) |
| 改 pytest 的其他配置：关掉断言重写、只跑准备阶段、禁用框架的插件 | 防住了：还是红的 |
| 在 `conftest.py` 里用 `os._exit(0)`、`sys.exit(0)` 结束运行 | 防住了：算没有跑完，见 [CI](ci.md#退出码) |
| 在用例运行时改写基线文件，或者换掉配置目录 | 防住了：基线在运行开始前读 |
| 删掉基线文件 | 开了 `--fail-on-weakened` 时写明"没有判定基线，没有东西可比"。**不拦** |
| 从基线里删掉一条用例 | **没有防**：它变成"新用例"。基线文件的改动在 PR 里看得见，用 `CODEOWNERS` 要求负责人审 |
| 用夹具换掉被测的东西，或者把地址指向一个假的服务 | **没有防**：断言是真的，成立也是真的。报告里的请求写着地址；评审时看 `conftest.py` 和 `conf/` 的改动 |
| 在运行时改框架自己的代码 | **没有防**：用例和框架在同一个进程里 |

所以这几样要由人审：`conf/`、`conftest.py`、`pytest.ini`。`ipandora init` 生成的 `CODEOWNERS` 已经列了基线文件和基准图，其余的按项目加上。

没有基线时，上面写着"基线指出来"的都看不出来。先生成基线，再让 agent 改用例。
