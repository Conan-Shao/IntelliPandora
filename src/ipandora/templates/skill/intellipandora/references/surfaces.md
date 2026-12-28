# 各类被测对象

框架的做法是**接入，不包装**：每一类对象都照常用它自己的库（requests 的参数、Playwright、uiautomator2、Appium、grpcio、confluent-kafka、`subprocess`、官方 MCP SDK），框架只在旁边记证据、做归因。所以下面每一节只写"要经过框架的哪个入口"和"必须判的那一条"。不经过入口的调用不进证据，出了问题也归不了因。

## HTTP 接口

接口写成方法，装饰器写明 HTTP 方法和路径，方法返回请求参数（含义同 requests），路径里的 `{名字}` 取自 `other_params`：

```python
from ipandora.core import api


class OrderApi:

    def __init__(self, base_url: str):              # 地址由 fixture 给：来自 conf，或者来自刚起的环境
        self.base_url = base_url

    @api.http.get('{base}/api/orders/{order_id}')
    def get(self, order_id):
        return dict(other_params={'base': self.base_url, 'order_id': order_id})

    @api.http.post('{base}/api/orders')
    def create(self, sku):
        return dict(other_params={'base': self.base_url}, json={'sku': sku})      # 表单用 data={...}，文件用 files=
```

返回的对象上，`status_code`、`headers`、`text`、`json()` 和 requests 一样，用来取值传给下一步。要判定的用 `status_is`、`header_is`、`field`，见 [写判定](writing.md)。没有写 `Content-Type` 时：`data=` 给字典按表单发，其余按 `application/json`。连不上、超时归为环境；4xx / 5xx 是接口的回答，按判定算。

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
- 地址要等环境起来才知道的，在 `conftest.py` 里重写会话级的 `base_url` fixture，返回那个地址；`page.goto('/x')` 和 `page_as('buyer', '/x')` 都用它。
- 带登录态的页面用 `page_as('buyer', '/orders/7')`。提供者的 `login()` 只拿到接口令牌、令牌不能开页面的，再写 `web_login(name, page)`，在登录页上登录一次。
- 失败时框架留下截图、trace，以及每个开着的页面的**文本快照**（`explain_failure` 的 `pages`）：先读它，看页面上当时有什么。
- 注册了 `page.on('dialog', ...)` 就要在里面 `accept()` 或 `dismiss()`。对话框一直开着时页面不再应答，Playwright 的 `expect()` 会一直等。

## 依赖环境（docker compose）

```python
import secrets

import pytest

from ipandora.core import stack


@pytest.fixture(scope='session')
def shop():
    with stack.compose('compose.yaml', env={'ADMIN_PASSWORD': secrets.token_urlsafe(16)}, wait=120) as s:
        yield s                                     # s.url('api', 8080)：Docker 分配的地址；用完一定关掉
```

compose 文件里只写容器端口（`ports: ["127.0.0.1::8080"]`），给服务写健康检查。并行时每个进程各起一套。没有 Docker 时用例跳过，不算通过。

## 并发

```python
from ipandora.core.assertion import assert_all, that
from ipandora.core.concurrency import concurrently


def test_paid_once(orders):
    results = concurrently(lambda: orders.pay(7), n=5)          # 同时起跑；异常不抛出，在 results[i].error
    codes = [r.value.status_code for r in results]
    assert_all(results.overlap_check(),                         # 必判：确实重叠了，否则什么都没测到
               that(codes.count(200), '成功次数') == 1, that(codes, '状态码').each().is_in([200, 409]))
```

几个不同的操作互相竞争：`concurrently([lambda: ..., lambda: ...])`。

## 注入故障

被测服务经 Toxiproxy 访问它的依赖，用例在代理上加故障：

```python
import pytest

from ipandora.core import faults
from ipandora.core.assertion import assert_all, status_is


@pytest.fixture
def db(shop, monkeypatch):
    monkeypatch.setenv('TOXIPROXY_URL', shop.url('toxiproxy', 8474))            # 端口不固定时这样告诉框架
    faults.proxy('db', listen='0.0.0.0:8666', upstream='db:5432')
    return 'db'


def test_orders_say_so_when_the_db_is_gone(orders, db):
    assert_all(status_is(orders.get(7), 200))                                   # 先证明没有故障时是通的
    with faults.injected(faults.down(db)):                                      # latency / timeout / reset_peer …
        assert_all(status_is(orders.get(7), 503))
    assert_all(status_is(orders.get(7), 200))                                   # 撤销以后恢复
```

- 要在 `conf/config.yaml` 里写 `faults: {allowed: true}`，只在本地和 CI 用自己的环境。
- **注入前后的两条判定不能省**：依赖本来就不通时，"注入以后出错"也会成立，但什么都没测到。
- Toxiproxy 带 `-proxy-metrics` 启动（`command: ["-host=0.0.0.0", "-proxy-metrics"]`），报告才说得出故障有没有打中（延迟、限速遇到连接池时说不出，`timeout`、`reset_peer` 说得出）。没有打中的用例显示"未覆盖"，不算通过：先查被测服务的配置是不是指向代理的端口。`allow_miss=True` 只用在本来就可以不访问这个依赖的用例上，不要拿它消掉"没有打中"。
- `injected()` 自己会占住 `fault:<代理名>` 这个资源；只是用到这个依赖、不能被别人的故障影响的用例，才标 `@pytest.mark.resource('fault:db')`。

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

- 判中位数；离散太大判"测量不稳定"，归为环境，不是产品变慢。每一次都在预算以内的，离散再大也成立，所以宽松的 `at_most` 可以和别的用例一起并行跑；和基准比时间的（`no_regression`）单独跑。
- `no_regression` 和本设备（本机加浏览器）的基准比；没有基准是缺口。**基准由人接受**（`--update-baseline`），不要为了让判定通过去改基准文件 `conf/perf_baseline.json`。
- 一条用例里量两处，用 `prefix=` 分开名字。
- 要量用户手机上的速度（CI 的机器比手机快得多），`page_load` / `interaction` 加 `throttle='mobile'`（CPU 慢 4 倍、慢速 4G），只有 Chromium。限速条件在判定文字里：不要为了让判定通过去掉它。
