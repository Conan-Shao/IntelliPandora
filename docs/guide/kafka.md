# Kafka 消息

用例直接用 confluent-kafka：`kafka.producer()` / `kafka.consumer()` 给的就是它的 `Producer` 和 `Consumer`，配置项、`produce()`、`poll()`、`consume()`、`commit()` 都是原本的写法。框架在上面加四件事：消息记进证据、带上链路、不让消息悄悄丢掉、用一个判定等"那条消息到了没有"。

```shell
pip install intellipandora[kafka]
```

## 用法

```python
import json

from ipandora.core import kafka
from ipandora.core.assertion import assert_all

BROKERS = 'kafka.test:9092'


def test_paying_publishes_the_event():
    paid = kafka.consumer({'bootstrap.servers': BROKERS}, topics=['orders.paid'])
    orders = kafka.producer({'bootstrap.servers': BROKERS})
    orders.produce('orders', key='A1', value=json.dumps({'id': 'A1', 'action': 'pay'}))
    orders.flush(10)                                   # 没送达就抛异常
    assert_all(
        kafka.received(paid, lambda m: m.key() == b'A1' and json.loads(m.value())['status'] == 'PAID',
                       within=10, name='A1 的支付事件'),
    )
    paid.close()
```

- 先建消费者、再发消息：消费者没写 `group.id` 时，框架给它一个独占的组（`kafka.group_id()`），从最早的位移读，所以订阅之后、分区分配之前发出的消息也读得到。写了 `group.id` 的，按你的配置。
- 主题里可能有以前运行留下的消息：`where` 里按这条用例独有的东西（订单号、请求 id）过滤。

## 不让消息悄悄丢掉

confluent-kafka 的 `flush()` 只返回还没送达的条数，送不出去的消息只报给回调。用例忘了检查，就在什么都没发出去的情况下通过了。这里的 `flush()`：

| 情况 | 抛出 | 归因 |
|---|---|---|
| broker 没有应答（连不上、停了、等到 `message.timeout.ms`） | `kafka.KafkaUnavailableError` | 环境问题 |
| 同上，发生在用例注入的故障期间 | 同上，信息里写明当时生效的故障 | 注入的故障 |
| `flush(timeout)` 返回时还有消息没送达 | `kafka.KafkaTimeoutError` | 环境问题 |
| broker 应答了，但拒绝了消息（主题不存在、无权限、消息太大） | `kafka.KafkaDeliveryError` | 不是环境：broker 给了答复 |

三种都是 confluent-kafka 的 `KafkaException`，`errors` 里是每条消息的 `KafkaError`。

消息等到超时，不一定是 broker 没应答：关掉自动建主题时，发往不存在的主题也是等到超时。`flush()` 这时会问一次 broker 这个主题的元数据：broker 答复"主题不存在"，抛 `KafkaDeliveryError`（`UNKNOWN_TOPIC_OR_PART`）；连元数据都拿不到，才是 `KafkaUnavailableError`。

用例自己的 `on_delivery` 回调照常被调用。

**默认值**：生产者没写 `message.timeout.ms` 时，框架设为 30 秒（librdkafka 默认 5 分钟：broker 停了，用例要等 5 分钟才失败）。写了的，按你的。

## 等一条消息：`received()`

`kafka.received(consumer, where=None, within=10, name=None)` 在 `within` 秒内读消费者，直到有一条消息让 `where(message)` 为真。返回一个判定，放进 `assert_all`；判定的 `.message` 是匹配上的那条消息。

- 成立时，证据写明用了多久、之前有几条不符合；不成立时，写明一共收到几条、前几条是什么，或者一条也没收到。
- 读的时候 broker 没有应答（librdkafka 报给 `error_cb` 的连接错误），证据里会写 `KafkaUnavailableError`，归因为环境；在注入的故障期间，归为注入的故障。用例自己的 `error_cb` 照常被调用。
- `within` 写在判定里（`received on orders.paid where A1 的支付事件 (within 10 s)`），把 10 秒放宽到 60 秒是一个变弱的判定，`--fail-on-weakened` 会拦下，和 `eventually()` 一样。
- 起一个 `name`：没有 `name` 时判定用函数名，lambda 一律叫"条件"，改了条件，判定清单看不出来。

## 报告里看到什么

每条发出和读到的消息是报告"请求"一节里的一行：

- `PRODUCE kafka://kafka.test:9092/orders` 和结果：`DELIVERED`、错误名（`_MSG_TIMED_OUT`、`UNKNOWN_TOPIC_OR_PART`），没等到确认的写"未结束"。
- `CONSUME kafka://kafka.test:9092/orders.paid`，`RECEIVED`。
- 消息头（键写作 `:key`）、消息体、分区与位移。一个消费者在一条用例里最多记 50 条；`received()` 的证据里仍然数全部。

## 链路

打开 `tracing.enabled`（见 [跨服务链路](tracing.md)），每条发出的消息带一个 `traceparent` 头，和同一条用例的 HTTP 请求同属一个 trace；用例自己写了的不覆盖。读到的消息如果带着 `traceparent`（被测服务接着这条链路发的），报告链接到那条 trace。

## 故障

broker 是一个容器时，用 [故障注入](faults.md) 的 netem 在它上面加延迟或丢包；在 K8s 里用 Chaos Mesh。Toxiproxy 不适合放在 Kafka 前面：客户端会按 broker 公布的地址直连，绕过代理。

## 范围

- 只有 `kafka.producer()` / `kafka.consumer()` 建的客户端记录；直接用 `confluent_kafka.Producer` 的不记录。
- Schema Registry、事务、AdminClient 照常可用，框架不经手。
- 不支持 `confluent_kafka.aio`。
