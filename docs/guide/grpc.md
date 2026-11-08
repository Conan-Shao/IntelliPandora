# gRPC 接口

用例直接用 grpcio：存根是项目自己用 `grpcio-tools` 生成的，调用、流、future、元数据、截止时间都是 grpcio 原本的写法。框架只给通道装一个拦截器，对每次调用做它对 HTTP 请求做的那几件事：记进证据、带上链路、分清"没有应答"和"服务答错了"。

```shell
pip install intellipandora[grpc]
```

## 用法

```python
from ipandora.core import rpc
from shop_pb2 import GetOrder                 # 用例项目自己生成的消息和存根
from shop_pb2_grpc import OrdersStub


def test_paid_order():
    stub = OrdersStub(rpc.channel('orders.test:50051'))
    order = stub.Get(GetOrder(id='A1'), timeout=5)
    assert order.status == 'PAID'
```

- `rpc.channel(target, credentials=None, options=None)`：到 `host:port` 的通道。给了 `credentials`（`grpc.ssl_channel_credentials(...)`）是 TLS，不给是明文。`options` 原样交给 grpcio。
- 已经有自己建的通道（自定义凭据、负载均衡、拦截器）：`rpc.intercept(channel, 'orders')` 把框架的拦截器加在外面，第二个参数是报告里显示的目标名。
- future 的 `add_done_callback(fn)`：`fn` 拿到的就是这个 future，`exception()` 是下面说的换过类型的异常。
- 截止时间照常写 `timeout=`。框架不加默认值，也不重试：重试策略属于被测系统的客户端配置，由用例决定。

## 报告里看到什么

每次调用是报告"请求"一节里的一行，和 HTTP 请求排在一起：

- `gRPC grpc://orders.test:50051/shop.Orders/Get`，状态码（`OK`、`NOT_FOUND`、`UNAVAILABLE`……），耗时。
- 请求元数据、尾部元数据，请求和响应消息。protobuf 消息按 JSON 显示（字段名保留 proto 里的写法）；流式调用列出前 20 条消息，其余的只计数。
- 元数据里的凭据（`authorization` 等）和 HTTP 请求头一样，在报告里打码。同一个键出现几次，值用 `, ` 连起来。
- 调用一开始就记下，消息来一条补一条，结束时写上状态码。用例读了几条就不再读的流、用例结束时还没完成的 future 也在报告里，状态写"未结束"。

## 没有应答，还是答错了

| 调用结束的方式 | 用例里抛出的 | 归因 |
|---|---|---|
| `UNAVAILABLE`（连不上、连接断开） | `rpc.RpcUnavailableError` | 环境问题 |
| `DEADLINE_EXCEEDED`（截止时间内没有应答） | `rpc.RpcTimeoutError` | 环境问题 |
| 同上，发生在用例自己注入的故障期间 | 同上，信息里写明当时生效的故障 | 注入的故障，不是环境问题 |
| 其他状态码（`NOT_FOUND`、`INVALID_ARGUMENT`、`INTERNAL`……） | grpcio 原本的 `grpc.RpcError`，不改动 | 服务的应答：用例没有接住（没有 `pytest.raises` 或 `except`）时归为缺陷，即使 details 里写着"超时" |

服务自己返回的 `UNAVAILABLE`（"数据库连不上，请重试"）在客户端和连接失败是同一个状态码，同样归为环境：按 gRPC 的约定，它表示暂时不可用、可以重试。要把它当成服务的应答来判，在用例里 `except rpc.RpcUnavailableError` 后自己写判定。

`RpcUnavailableError` 和 `RpcTimeoutError` 仍然是 `grpc.RpcError`，`code()`、`details()`、`trailing_metadata()` 和原来一样，已有的 `except grpc.RpcError` 和 `e.code() == grpc.StatusCode.UNAVAILABLE` 照常工作：

<!-- run -->
```python
import grpc
from ipandora.core import rpc

check = rpc.channel('127.0.0.1:9').unary_unary('/grpc.health.v1.Health/Check')   # 这里没有服务
try:
    check(b'', timeout=2)
except rpc.RpcUnavailableError as e:
    assert isinstance(e, grpc.RpcError) and e.code() == grpc.StatusCode.UNAVAILABLE
```

测"服务挂了以后客户端怎么表现"时，故障用 [故障注入](faults.md) 打上去（Toxiproxy、netem、Chaos Mesh 都可以）：期间的 `UNAVAILABLE` 归为用例注入的故障，故障撤掉之后再出现的，才算环境问题。

## 链路

打开 `tracing.enabled`（见 [跨服务链路](tracing.md)），每次调用的元数据里带一个 `traceparent`，和同一条用例的 HTTP 请求同属一个 trace。用例自己在 `metadata=` 里写了 `traceparent` 的，用它的。

## 范围

- 只管客户端：框架不起 gRPC 服务端，也不生成存根。
- 不经过 `rpc.channel()` / `rpc.intercept()` 的通道不记录。
- 不支持 grpcio 的 asyncio API（`grpc.aio`）。
