# HTTP 接口

调用接口、读取响应、超时与重试。

## 定义接口

一个接口是一个方法：装饰器写明 HTTP 方法和路径，方法返回这次请求的参数（`json`、`params`、`data`、`files`、`headers`、`timeout` 等，含义同 requests）。`api.mark(module=...)` 写明它属于哪个模块，框架按模块名取这个模块的地址（见[配置：接口地址](config.md#接口地址端点)），没有对应模块时用 `default`。

**一般接口**

```python
from ipandora.core import api


class EventTrackService:

    @api.mark(module='eventPlatform')
    @api.http.post(path='api/event/track/queryCheckResult')
    def query_check_result(self, device_id, id_count_map, start_time, end_time):
        return dict(json={'deviceId': device_id, 'startTime': start_time, 'endTime': end_time,
                          'idCountMap': id_count_map})
```

**路径里带参数**：路径写成 `{名字}`，值放在 `other_params` 里：

```python
from ipandora.core import api


class HitService:

    @api.mark(module='hit')
    @api.http.post(path='v1/hits/{hitId}')
    def get_hit_detail(self, hit_id, body=None, params=None):
        return dict(json=body, params=params, other_params={'hitId': hit_id})
```

**上传文件**：`files` 同 requests，传打开的文件对象；用例负责在请求结束后关闭：

```python
from ipandora.core import api


class ReportService:

    @api.mark(module='eventPlatform')
    @api.http.post(path='api/event/file/upload')
    def upload_log(self, params, files):
        return dict(params=params, files=files)


def test_upload(tmp_path):
    log = tmp_path / 'point.log'
    log.write_text('...')
    with open(log, 'rb') as fh:
        resp = ReportService().upload_log({'type': 'point'}, {'file': fh})
```

**地址事先不知道**：端口由 Docker 分配、每个环境一个地址这类情况，把地址交给接口类，路径写成 `{base}/...`：

```python
from ipandora.core import api


class OrderApi:

    def __init__(self, base_url: str):
        self.base_url = base_url

    @api.http.get('{base}/api/orders/{order_id}')
    def get(self, order_id):
        return dict(other_params={'base': self.base_url, 'order_id': order_id})
```

夹具里 `OrderApi(s.url('api', 8080))` 就能用，不需要配置端点。`ipandora init --layout full` 生成的项目就是这样写的。

## 响应数据

状态码、响应头和原文，名字和 requests 一样：

```python
r = OrderApi(url).get(7)
r.status_code                      # 200
r.headers['X-Total-Count']         # 响应头，不分大小写
r.json()['data']['id']             # 整个响应体
r.text                             # 原文
r.response                         # requests 的响应对象本身：耗时、cookie、跳转等
```

用来取值造数、传给下一步。要判定的，用 `status_is`、`header_is`、`field`，失败时才有实际值和证据。

`response.data` 会自动剥掉 `data` / `result` 外层包装，返回的对象**同时支持属性和键访问**：

```python
resp.data.origin           # 属性访问
resp.data['x-req-id']      # 键访问 —— 含连字符、Python 关键字的键用这种
resp.data.user.name        # 嵌套
```

字段不存在时报错会列出有哪些字段，不用去翻响应体。和字典方法同名的字段（`items`、`keys`、`values`、`copy`、`get`、`pop`、`update` 等）用属性取到的是那个方法，要用键访问：`resp.data['items']`。

**取列表数据**：

```python
resp.fetch_all()                      # 全部条目
resp.fetch_one()                      # 第一个；没有数据时返回 None
resp.filter(status='ok').fetch_all()  # 字段等于（严格：'0' 不等于 0）
resp.filter(lambda x: x['amount'] > 1000).fetch_all()   # 任意条件，直接写 Python
resp.filter(lambda x: 0 <= x['fee'] <= 100, type='A')   # 两种可以一起用
resp.filter(status='ok').filter(type='A')               # 接着筛：在上一次剩下的里面筛，剩下零条就还是零条
resp.fetch(1)                         # 按下标取，从 0 起；超出两头时取那一头的，没有数据时返回 None

for order in resp: ...                # 遍历当前筛选出来的，每次都从头开始
```

各种响应形态的行为：

| 响应 | `fetch_all()` |
|---|---|
| `{"data":[{...},{...}]}` | 两个条目 |
| `{"data":{...}}` | **一个**条目（不会被拆成字段值） |
| `{"data":null}` | `[]` |
| `{"data":5}` | `[5]` |
| 非 JSON（HTML/二进制） | 原样返回 str / bytes |

> `fetch_all()`、`fetch_one()`、`fetch_last()`、`fetch(i)` 是**消耗性**的：取的是筛选以后的结果，同时清掉已应用的 filter，让下次查询从完整响应重新开始。`len(resp)` 和 `for` 不消耗。

> **同一个响应要筛两份时，先把第一份取出来**。`filter()` 筛的是 `resp` 自己，返回的也是它：
>
> ```python
> paid = resp.filter(status='paid').fetch_all()      # 对：取出来是普通的列表
> closed = resp.filter(status='closed').fetch_all()
> ```
>
> 写成 `paid = resp.filter(status='paid')`、`closed = resp.filter(status='closed')`，两个名字是同一个对象，里面是"既是 paid 又是 closed"的，也就是零条。

## 传输行为（超时 / 重试 / TLS）

框架给每个请求都套了默认策略，**不需要在用例里写这些**：

| 项 | 默认值 | 说明 |
|---|---|---|
| 超时 | 连接 10s / 读取 30s | 每个请求都有界，不会挂死套件 |
| TLS 校验 | **开启** | 关掉就发现不了证书过期 |
| 重试 | 2 次，指数退避 | **仅幂等方法**，仅 429/502/503/504 |
| 连接池 | 每个主机 10 个连接 | |

改默认值在 `conf/config.yaml` 的 `http:` 段。单次调用要覆盖就直接传：

```python
@api.http.get(path="v1/slow-report")
def get_report(self):
    return dict(timeout=120)          # 这个接口就是慢
```

**为什么 POST 不重试**：重放可能造成重复提交。需要的话自己在用例里控制。

**为什么 500 不重试**：500 是真实缺陷，重试只会把确定的失败伪装成偶发。

**传输失败与断言失败是两回事**：

```python
from ipandora.utils.error import HttpTimeoutError, TransportError

try:
    resp = Client().fetch()
except HttpTimeoutError as e:
    # 压根没拿到响应，没有东西可断言
    print(e.url, e.method, e.elapsed)
```

`HttpTimeoutError` / `HttpConnectionError` 都继承自 `TransportError`，同时也继承对应的 `requests` 异常 —— 既有的 `except requests.exceptions.Timeout` 照常生效。
