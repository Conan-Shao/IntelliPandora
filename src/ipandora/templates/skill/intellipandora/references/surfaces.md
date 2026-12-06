# 各类被测对象

框架的做法是**接入，不包装**：每一类对象都照常用它自己的库（requests 的参数、Playwright、uiautomator2、Appium、grpcio、confluent-kafka、`subprocess`、官方 MCP SDK），框架只在旁边记证据、做归因。所以下面每一节只写"要经过框架的哪个入口"和"必须判的那一条"。不经过入口的调用不进证据，出了问题也归不了因。

## HTTP 接口

接口写成方法，装饰器写明 HTTP 方法和路径，方法返回请求参数（含义同 requests）：

```python
from ipandora.core import api


class OrderApi:

    @api.mark(module='orders')                     # 地址取 conf 里 orders 模块的
    @api.http.get(path='api/orders/{order_id}')
    def get(self, order_id):
        return dict(other_params={'order_id': order_id})
```

判定见 [写判定](writing.md)。连不上、超时归为环境；4xx / 5xx 是接口的回答，按判定算。

## Web（Playwright）

```python
from playwright.sync_api import Page, expect


def test_pay(page: Page):
    page.goto('/checkout')                                  # base_url 来自 conf
    page.get_by_role('button', name='付款').click()
    expect(page.locator('#amount')).to_have_text('100.50')
```

- `expect(...)` 就是判定。定位优先 `get_by_role` / `get_by_label` / `get_by_test_id`。
- 文字用文字断言判，不要用截图判（截图看不出 100.50 变成 100.60）。
- 失败时框架留下截图、trace，以及每个开着的页面的**文本快照**（`explain_failure` 的 `pages`）：先读它，看页面上当时有什么。
- 注册了 `page.on('dialog', ...)` 就要在里面 `accept()` 或 `dismiss()`。对话框一直开着时页面不再应答，Playwright 的 `expect()` 会一直等。

## Android / iOS

```python
def test_login(android):
    android(text='登录').click()
    assert android(text='欢迎').exists
```

`android` 是 uiautomator2 的设备，`ios` 是 Appium 的驱动，照常用它们的写法。App 崩溃、ANR 判为产品缺陷；按选择器找不到时，框架会按名字在控件树里再找一次，区分"选择器过时"和"控件真的没了"。

## 命令行工具

```python
from ipandora.core import cli
from ipandora.core.assertion import assert_all, field


def test_list_orders():
    r = cli.run(['shop', 'orders', 'list', '--json'])
    assert_all(
        cli.exit_ok(r),                       # 必判：工具失败时命令照样返回
        field(r, 'orders').len() > 0,         # 标准输出是 JSON 时按字段判
        cli.stderr(r) == '',
    )
```

用 `cli.run()`，不要直接 `subprocess`。整个命令面：`contract.no_breaking_change(cli.surface(cli.run(['shop', '--help'])))`。凭据参数传 `mask=[...]` 或用 `--token X` 这样的参数名，它们在证据里被遮住。默认有时限，到时限连同子进程一起杀掉。

## MCP 服务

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
        mcptest.tool_ok(result),                         # 必判：工具报错时调用照样返回
        mcptest.structured(result, 'status') == 'PAID',
    )
```

契约判定：`mcptest.offers(tools, 'order')`、`mcptest.accepts(tools, 'order', {...})`（按输入 schema 校验一次写下来的调用，不真的调用）。整个能力面：`contract.no_breaking_change(mcptest.surface(shop))`，和提交的基准比，基准由人接受。

## gRPC

```python
from ipandora.core import rpc


def test_paid_order(OrdersStub, GetOrder):                    # 项目自己从 .proto 生成的存根和消息
    stub = OrdersStub(rpc.channel('orders.test:50051'))     # 存根照常用，通道经 rpc.channel()
    order = stub.Get(GetOrder(id='A1'), timeout=5)
    assert order.status == 'PAID'
```

## Kafka

```python
import json

from ipandora.core import kafka
from ipandora.core.assertion import assert_all


def test_paying_publishes_the_event(brokers):
    paid = kafka.consumer({'bootstrap.servers': brokers}, topics=['orders.paid'])
    orders = kafka.producer({'bootstrap.servers': brokers})
    orders.produce('orders', key='A1', value=json.dumps({'id': 'A1', 'action': 'pay'}))
    orders.flush(10)                                           # 没送达会抛异常：不要吞掉
    assert_all(kafka.received(paid, lambda m: m.key() == b'A1', within=10, name='A1 的支付事件'))
    paid.close()
```

## 无障碍

```python
from ipandora.core import a11y
from ipandora.core.assertion import assert_all


def test_checkout_is_accessible(page):
    page.goto('https://shop.example/checkout')
    found = a11y.scan(page)                              # 页面现在的样子：先走到要查的状态
    assert_all(found.no_violations('serious'), a11y.no_new_violations(found))
```

- 不成立时归为产品缺陷：修页面，不改用例。规则集和关掉的规则（`disable=`）在判定文字里，不要为了让判定通过去关规则或降低程度。
- `no_new_violations` 和 `conf/a11y_baseline.json` 比，基准由人接受（`--update-baseline`）。

## App 与页面性能

```python
from ipandora.core import perf
from ipandora.core.assertion import assert_all


def test_cold_start(android):
    starts = perf.cold_start(android)                   # 多次测量，第一次预热
    assert_all(starts.at_most(800), perf.no_regression(starts))


def test_home_page(page):
    home = perf.page_load(page, 'https://shop.example/')
    assert_all(home.lcp.at_most(2500), home.cls.at_most(0.1), perf.no_regression(home.lcp))
```

- 判中位数；离散太大判"测量不稳定"，归为环境，不是产品变慢。
- `no_regression` 和本设备（本机加浏览器）的基准比；没有基准是缺口。**基准由人接受**（`--update-baseline`），不要为了让判定通过去改基准文件 `conf/perf_baseline.json`。
- 一条用例里量两处，用 `prefix=` 分开名字。
- 要量用户手机上的速度（CI 的机器比手机快得多），`page_load` / `interaction` 加 `throttle='mobile'`（CPU 慢 4 倍、慢速 4G），只有 Chromium。限速条件在判定文字里：不要为了让判定通过去掉它。
