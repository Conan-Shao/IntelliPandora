# 故障注入

依赖变慢、断开、连接被重置的时候，被测系统还守得住不变量吗？在一条用例里注入故障，用完一定撤销，注入了什么写进证据，失败归因能分清"用例自己注入的故障"和"环境真的出了问题"。设计依据见 [决策记录 18](../design/decisions/18-一致性检查与故障注入.md)。

内置三个后端，写法相同，按被测系统所在的位置选：

- [Toxiproxy](https://github.com/Shopify/toxiproxy)（默认，本页先讲它）：被测服务通过 Toxiproxy 的代理端口访问它的依赖，框架通过 Toxiproxy 的 HTTP 接口在代理上加、删故障。Toxiproxy 本身是环境里单独运行的服务（容器或二进制）。
- [Chaos Mesh](#在-k8s-上chaos-mesh)：对 K8s 集群里的 Pod 注入网络故障或让 Pod 失效。
- [tc netem](#在容器上tc-netem)：对 Docker 容器（比如 docker compose 起的服务）注入延迟、丢包等。

Python 侧都不需要额外安装。别的平台怎么接，见[接入别的故障注入平台](#接入别的故障注入平台)。

## 打开

只有本地和 CI 环境可以注入。在这个环境的 `conf/<env>.yaml`（或项目的 `conf/config.yaml`）里：

```yaml
faults:
  allowed: true
  toxiproxy: http://127.0.0.1:8474     # 默认值。端口不固定的，这里不写，用环境变量 TOXIPROXY_URL（这里写了就以这里为准）
```

没有这一项时注入直接报错；环境名是 `prod` 或 `production` 时，写了也不允许。

## 用

```python
from ipandora.core import faults
from ipandora.core.assertion import assert_all, field, status_is


def test_payment_degrades_cleanly_when_the_db_resets_connections():
    with faults.injected(faults.reset_peer('orders-db')):
        resp = OrderApi().pay(order_id)
    assert_all(status_is(resp, 503),                        # 明确地失败，而不是 500
               field(ledger_entries(order_id), 'length') == 0)   # 没有扣款
```

**先确认没有故障时是通的**，再注入。因为别的原因连不上依赖时，"注入故障以后出错"的判定也会成立，但什么都没测到。反过来，被测系统没有经过这个代理时，加什么故障它都"扛得住"：这一种框架会查，见[打中了才算](#打中了才算)。完整的写法见[教程](tutorial-service.md#7-故障接收方不在了)。

| 故障 | 效果 |
|---|---|
| `latency(proxy, ms, jitter=0)` | 每段数据延迟 `ms` 毫秒（±`jitter`） |
| `bandwidth(proxy, kbps)` | 限速 |
| `timeout(proxy, ms=0)` | 数据都不通过；`ms` 毫秒后关闭连接（0 表示一直挂着） |
| `reset_peer(proxy, after_ms=0)` | 连接被重置（TCP RST），模拟突然断开 |
| `slow_close(proxy, ms)` | 关闭连接时延迟 |
| `down(proxy)` | 代理停用：新连接被拒，已有连接断开 |

都可以加 `stream='upstream'`（默认作用在下行，也就是依赖的应答）；`latency` 和 `reset_peer` 还可以加 `toxicity=0.3`（只影响一部分连接）。不起作用的故障直接报错：延迟 0 毫秒、限速 0（Toxiproxy 当作不限速）、`toxicity=0`。`injected()` 可以同时注入多个故障。代理可以在环境准备时建好，也可以用 `faults.proxy('orders-db', listen='0.0.0.0:26379', upstream='db:6379')` 确保它存在。

## 打中了才算

故障撤销时，框架问后端：这段时间有没有流量经过它？答案写进证据和报告。

| 答案 | 用例的结果 |
|---|---|
| 打中了 | 照常：判定成立就是通过 |
| 没有打中 | 判定都成立也不算通过，状态是"未覆盖"：它们是在没有故障的情况下成立的。加了 `--fail-on-unverified` 时返回 1。用例失败时，归因会写明故障没有打中，失败不是它引起的 |
| 无法确认 | 不影响结果，报告里写明为什么确认不了 |

**Toxiproxy 要带 `-proxy-metrics` 启动**，它才会数每个代理经过的字节；不带时，答案总是"无法确认"：

```yaml
services:
  toxiproxy:
    image: ghcr.io/shopify/toxiproxy:2.12.0
    command: ["-host=0.0.0.0", "-proxy-metrics"]
```

各个后端答得出什么：

| 后端 | 依据 | 答不了的 |
|---|---|---|
| Toxiproxy | 故障期间结束的连接传过的字节数。**它在连接关闭时才计数** | 见下表 |
| tc netem | 容器发出的包数；`loss` 看丢掉的包数，一个没丢就是没打中 | `corrupt`、`duplicate` 不到 100% 时，不知道影响了几个包 |
| Chaos Mesh | 只报告故障已注入选中的 Pod | 全部 |

Toxiproxy 的各种故障：

| 故障 | 打中了 | 没有打中 | 无法确认 |
|---|---|---|---|
| `timeout`、`reset_peer` | 有连接被它断开 | 一条也没有 | — |
| `down` | 停用时切断了开着的连接 | 从来没有一个字节经过这个代理 | 停用期间新来的连接直接被拒，没有记录 |
| `latency`、`bandwidth`、`slow_close` | 有连接经过并结束 | 只有开了 `cut_to_confirm` 才答得出 | 没有连接结束：可能没人用，也可能是一直开着的连接池 |
| 任何故障加 `toxicity` 小于 1 | — | — | 不知道选中了哪条连接 |

延迟这类故障想得到确定的答案，在环境配置里打开 `cut_to_confirm`：撤销以后，把经过这个代理的连接切断一次，让 Toxiproxy 计数。一个字节也没有，就是没有打中。**代价是被测服务的连接池会断一次**，紧接着的第一个请求可能失败，所以默认不开：

```yaml
faults:
  allowed: true
  cut_to_confirm: true
```

- **本来就可以不经过故障的**，写明 `allow_miss=True`：比如验证"推荐服务断了，下单不受影响"，下单可能根本不去问推荐服务。
- **数的是代理，不是用例**：别的用例同时在用这个代理，它的流量也会算进来。不能被故障影响的用例本来就该声明 `@pytest.mark.resource('fault:<代理名>')`，声明了就不会同时跑。
- 会话级、模块级夹具里注入的故障，每条用到这个夹具的用例各算自己那一段；只是在这期间跑、没有用到它的，不要求打中。夹具撤销故障之前就结束的用例，Toxiproxy 多半答"无法确认"。

## 保证

- **一定撤销**：离开 `with` 块时撤销，用例失败或抛异常也一样。撤销失败会报错，下一次运行开始时会清掉残留。
- **清理残留**：框架创建的故障都以 `ipandora-` 开头。每次运行（最外层的那次，不包括用例里再调用的 `run()`）开始和结束时，删除 Toxiproxy 上所有以它开头的故障，并重新启用被它停用的代理。几个运行同时共用一个 Toxiproxy 时会互相清掉，所以每个运行用自己的 Toxiproxy。
- **同一个代理同时只有一个用例在注入**：同一条用例里嵌套多层 `injected()` 没有问题（锁在进程内可重入）；注入期间持有资源锁 `fault:<代理名>`，并行运行（`--workers`）的 worker 之间也一样。只是*用到*这个依赖、不能被故障影响的用例，声明同一个资源：`@pytest.mark.resource('fault:orders-db')`。
- **写进证据**：每个注入记录类型、代理、参数、起止时间、有没有打中，报告的用例详情里列出来。

## 归因

故障生效期间出现的传输失败（连接被重置、超时）归为**注入的故障**，不归为"环境"。判断依据是时间：故障生效期间抛出的传输错误，消息里会写明当时生效的故障，`concurrently()` 的线程里发出的请求也一样：依赖是用例自己弄坏的，要看的是被测系统（或用例的客户端）该不该扛住它——重试、超时、降级。判定不成立（比如重复扣款）仍然是产品缺陷。故障撤销之后、故障没有打中、或者没有注入故障的用例遇到连接失败，照旧归为环境问题。

## 在 K8s 上：Chaos Mesh

集群里装了 [Chaos Mesh](https://chaos-mesh.org) 时，可以对 Pod 注入故障，用法和上面一样：

```python
from ipandora.core import chaosmesh, faults

orders = chaosmesh.pods('orders', namespace='shop', labels={'app': 'orders'})
db = chaosmesh.pods('db', namespace='shop', labels={'app': 'db'})

slow = chaosmesh.delay(orders, ms=800, jitter=200)       # Pod 发出的每个包延迟
cut = chaosmesh.partition(orders, peer=db)               # 两组 Pod 之间双向不通
broken = chaosmesh.pod_failure(orders)                   # 容器换成什么都不做的 pause，撤销后恢复
# 用例里：with faults.injected(slow): ...
```

| 故障 | 效果 |
|---|---|
| `delay(pods, ms, jitter=0)` | Pod 发出的每个包延迟 `ms` 毫秒（±`jitter`） |
| `loss(pods, percent)` | 按比例丢包 |
| `partition(pods, peer)` | 两组 Pod 之间双向断网 |
| `pod_failure(pods)` | Pod 还在，但不再工作，直到撤销 |
| `pod_kill(pods)` | 杀掉一次（由它的控制器重建）；撤销只是删掉记录 |

`pods(..., mode='one')` 只选一个，`'fixed:2'`、`'fixed-percent:50'` 等同 Chaos Mesh 的写法。环境配置：

```yaml
faults:
  allowed: true
  backends: [chaos-mesh]
  chaos_mesh:
    context: kind-staging      # 必填：要注入的集群
    namespace: default         # Chaos 对象建在哪个命名空间
    timeout: 60                # 等故障生效、等撤销完成的秒数
    max_duration: 600          # 一个故障最长持续的秒数
```

- **集群要写明**：每次调用 kubectl 都带上配置里的 `context`；没写就拒绝注入。kubectl 当前指着哪个集群不起作用，免得指着生产集群的 kubectl 被误用。
- **生效了才往下走**：建好 Chaos 对象后等 Chaos Mesh 报告"所有选中的 Pod 都已注入"；超时、或者选择器一个 Pod 都没选中，就报错并删掉对象。撤销是删除对象并等 Chaos Mesh 恢复完 Pod。注意就绪探针：延迟超过 Pod 就绪探针的超时，探针失败，Pod 会被移出它的 Service，经 Service 来的连接被拒绝或重置；撤销之后，要等探针再次成功才恢复。这是集群对故障的真实反应（往往正是要测的），但如果只想测"变慢"，就让探针的超时比注入的延迟长。
- **集群可以共用**：每个 Chaos 对象记着是哪台机器、哪个进程建的。运行开始和结束时只清理本机上已经不在了的进程（或者本进程自己）留下的；别的运行正在注入的、别的机器建的，都不动。
- **故障有上限**：每个故障最多持续 `max_duration` 秒（默认 10 分钟），到时由 Chaos Mesh 自己结束；`with` 块提前结束时照常立即撤销。这样即使运行被杀、机器也没了，故障也不会一直留在集群里。一次注入要比这更久，就调大它。
- 框架只调用 `kubectl`，Python 侧不装任何东西；Chaos Mesh 由集群的维护者安装。本仓库的 CI 在一个 kind 集群上真实验收这几种故障（`test/testfaults/kind/`）。

## 在容器上：tc netem

被测服务跑在 Docker 容器里（比如 [依赖环境编排](stack.md) 起的 docker compose 服务）时，可以直接在它的网卡上注入：

```python
from ipandora.core import faults, netem

db = netem.container('shop-db-1')                 # docker ps 里的名字，或容器 id
slow = netem.delay(db, ms=800, jitter=200)        # 它发出的每个包延迟
lossy = netem.loss(db, percent=5)                 # 丢包
# 用例里：with faults.injected(slow, lossy): ...
```

| 故障 | 效果 |
|---|---|
| `delay(container, ms, jitter=0)` | 容器发出的每个包延迟 `ms` 毫秒（±`jitter`） |
| `loss(container, percent)` | 按比例丢包 |
| `corrupt(container, percent)` | 按比例翻转一个比特 |
| `duplicate(container, percent)` | 按比例重复发送 |
| `rate(container, kbit)` | 限速 |

```yaml
faults:
  allowed: true
  backends: [netem]
```

- **怎么注入的**：框架起一个临时的辅助容器，加入目标容器的网络命名空间（`docker run --network container:<目标> --cap-add NET_ADMIN`），在里面执行 `tc`。目标容器不需要装 tc，也不需要任何特权。辅助镜像默认是已准入的 Chaos Mesh daemon 镜像（带 iproute2，按摘要钉住），可以用 `faults.netem.image` 换成你们自己的。
- **作用在发出的方向**：在数据库容器上加延迟，延迟的是它的应答，不是它收到的查询。
- **同一个容器上的几个故障合在一起**：一个容器只有一个根 qdisc，同时生效的故障合成一个 netem，撤销一个就按剩下的重建，最后一个撤销时删除。netem 接管根 qdisc：容器上原来自己设的根 qdisc（比如 tbf 限速）会被替换，撤销后不会回来。同一个容器始终用同一个写法（名字或 ID），否则锁和清理把它当成两个。
- **先拉镜像**：第一次注入时本机没有辅助镜像，会先拉取，时间算在用例里。CI 里先 `docker pull` 一次。
- **清理**：qdisc 上没法做标记，所以注入的同时在本机写一个标记文件，记下机器和进程。运行开始和结束时，只清理本机上已经不在了的进程（或本进程自己）留下的；容器重启后网络命名空间是新的，故障也随之消失。

## 接入别的故障注入平台

除了内置的 Toxiproxy、Chaos Mesh、netem，公司自己的故障平台、云厂商的故障服务都可以作为另一个后端接进来：写一个 `faults.Backend` 的子类，注册一个名字，故障写明用哪个后端。

```python
from ipandora.core import faults


class ChaosPlatform(faults.Backend):
    """接一个故障平台：每个方法调一次平台的接口（这里用一个字典代替）。"""

    name = 'chaos-platform'

    def __init__(self):
        self.experiments = {}

    def where(self):
        return 'https://chaos.example.test'          # 写进证据：故障是经哪里注入的

    def apply(self, fault):                          # 返回时故障已经生效；做不到就抛 faults.BackendError
        self.experiments[fault.name] = (fault.target, fault.kind, dict(fault.attributes))

    def watch(self, fault):                          # 可以不写：故障生效之前调用，返回 hit() 要用的起点
        return self.calls_through(fault.target)

    def hit(self, fault, mark):                      # 可以不写：撤销之前调用，回答有没有打中；答不出时第一个参数写 None
        passed = self.calls_through(fault.target) - mark
        return faults.Hit(passed > 0, '{} 次调用经过'.format(passed))

    def calls_through(self, target):                 # 平台自己的计数
        return 0

    def undo(self, fault):                           # 只撤销这一个；已经不在了也不能报错
        self.experiments.pop(fault.name, None)

    def clean(self):                                 # 删掉所有以 faults.PREFIX 开头的：被杀掉的运行留下的
        ours = [n for n in self.experiments if n.startswith(faults.PREFIX)]
        for n in ours:
            del self.experiments[n]
        return ours


faults.register('chaos-platform', ChaosPlatform)
kill_orders = faults.Fault('orders', 'pod-kill', backend='chaos-platform')
```

用的时候和内置的一样：`with faults.injected(kill_orders): ...`。环境配置里写上它，运行开始和结束时才会清理它的残留：

```yaml
faults:
  allowed: true
  backends: [toxiproxy, chaos-platform]
```

后端只负责加和撤。其余的不论哪个后端都由框架做，接入方不用、也不能改：没打开就不许注入（`prod` 永远不许）；同一个目标同时只有一个注入者（资源锁 `fault:<目标>`）；每个故障写进证据，带起止时间和 `backend`、`via`；生效期间的传输错误带标记，归因为"注入的故障"；离开 `with` 块一定撤销。后端要保证的只有三条：`apply` 返回时故障已经生效，失败就抛 `BackendError`、什么都不留；`undo` 只撤这一个，重复调用不报错；它创建的东西都用 `fault.name` 命名（以 `ipandora-` 开头），`clean()` 才找得到。`watch()` 和 `hit()` 不写也可以，报告里就写"这个后端不报告有没有流量经过"；要等撤销以后才答得出的，再写一个 `hit_after(fault, mark)`。

## 和一致性检查一起用

故障下记录操作历史、交给检查器判定（Jepsen 的做法），见 [一致性检查 · 在故障下检查](consistency.md#在故障下检查)。历史里的每个操作都记下当时生效的故障。
