# 写判定

一条用例的结论只来自判定。判定写在 `tests/` 里，用 `assert_all` 一次交上去：它把所有失败一起报出来，并且每一条都进判定清单（`conf/judgements.json`），下次运行时有人改弱了它会被发现。

## 判 HTTP 响应

```python
from decimal import Decimal

from ipandora.core.assertion import assert_all, field, status_is, status_ok


def test_refund(orders):
    r = orders.refund(7)
    assert_all(
        status_ok(r),
        field(r, 'data.status') == 'REFUNDED',
        field(r, 'data.refund_amount').decimal() == Decimal('100.50'),     # 金额是字符串时显式转
        field(r, 'data.items').len() > 0,
        field(r, 'data.items').each('qty') > 0,
    )


def test_a_seller_cannot_refund(orders):
    assert_all(status_is(orders.refund(8), 403))
```

- 比较是严格的：`"12"` 不等于 `12`，`1` 不等于 `True`。接口把类型改了，本身就是要发现的问题。
- 两个响应的字段互相比，直接写：`field(r, 'sha') == field(written, 'content.sha')`。`field` 没有 `.value`，取值用 `r.json()`。
- 响应的根是数组时，路径从下标开始：`field(r, '[0].title')`；要判整个列表，`that(r.json(), '工单').len() == 2`、`that([i['id'] for i in r.json()], '编号') == [1, 2]`。
- `field(...)` 不能当布尔用（`if field(r, 'x'):` 会报错），免得写出永远为真的判断。
- 普通 `assert` 和 `pytest.raises` 也算判定；但一条用例里多个 `assert` 只会报出第一个失败的。

## 判任意的值

```python
from ipandora.core.assertion import assert_all, that


def test_order_summary(order):
    assert_all(
        that(order['status'], '订单状态') == 'PAID',
        that(order['fee'], '手续费') <= 100,
        that(order['items'], '明细').each('sku').matches(r'^SKU-\d+$'),
    )
```

第二个参数是标签，出现在判定清单和报告里，写成人看得懂的名字。

## 等一个异步的结果

```python
from ipandora.core.assertion import assert_all, eventually, field


def test_payment_settles(orders):
    orders.pay(7)
    assert_all(eventually(lambda: field(orders.get(7), 'data.status') == 'PAID', within=10))
```

不要 `time.sleep()`。等待时间写进判定（`within 10 s`），放宽成 60 秒是判定变弱，门禁会拦下。

## 前置条件

```python
from ipandora.core.assertion import Check, require


def test_pay_with_balance(wallet):
    require(Check(name='账号有余额', ok=wallet.balance > 0, expr='balance = {}'.format(wallet.balance)))
    ...
```

前置不满足是 **skip**，归因为 data，不算通过也不算产品缺陷。不要用 `if ...: return` 让没有数据的用例假装通过——那样它没有判定，会被标成 UNVERIFIED。

## 数据驱动

```python
import pytest

from ipandora.core.cases import cases


@pytest.mark.parametrize('case', cases('data/refunds.yaml'))
def test_a_refund_returns_exactly_what_was_paid(case, orders):
    ...
```

数据文件里每一组都有自己的 id，报告和判定清单按 id 区分。

## 身份

```python
from ipandora.core import auth
from ipandora.core.assertion import assert_all, status_ok


def test_seller_ships_buyer_confirms(shop):
    with auth.identity('seller'):
        assert_all(status_ok(shop.ship(7)))
    with auth.identity('buyer'):
        assert_all(status_ok(shop.confirm(7)))
```

用例只写身份。怎么登录写在 `conftest.py` 的提供者（`auth.Provider`）里，凭据从环境变量取（`auth.secret(...)`），不进仓库。Web 上要一个带登录态的新页面：`page_as('buyer', '/orders/7')`（fixture）。

## 并行时共用的资源

```python
import pytest


@pytest.mark.resource('account:vip')
def test_vip_discount(shop):
    ...
```

多条用例改同一个账号、同一份数据时声明出来，并行运行时它们不会同时执行。

## 不稳定的用例

标 `@pytest.mark.flaky(reason='...')`，写清楚为什么不稳定。不要删、不要 skip：`--exclude-flaky` 排除它们时报告仍会点名。
