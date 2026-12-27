# Web 性能

在 Web 用例里量页面加载和交互的性能——Core Web Vitals（LCP、CLS、INP）和它们在实验室里的伙伴（TTFB、FCP、TBT）——结果写成判定，规则和 [App 性能](performance.md) 一样：多测几次、判中位数、离散太大不下结论、按机器和浏览器存基准、基准写进判定。设计见 [决策 25](../design/decisions/25-Web性能.md)。

数字全部来自浏览器自己的性能接口，不往页面或浏览器里装任何东西。用的是用例自己的 `page`（pytest-playwright 的 fixture），所以登录态、已经走到的页面都在。先按 [Web 自动化](web.md) 配好。

## 写用例

```python
from ipandora.core import perf
from ipandora.core.assertion import assert_all


def test_home_page(page):
    home = perf.page_load(page, 'https://shop.example/')       # 加载 5 次，第一次是预热，不计
    assert_all(
        home.lcp.at_most(2500),                                # 最大内容绘制的中位数不超过 2.5 秒
        home.cls.at_most(0.1),                                 # 累积布局偏移不超过 0.1
        perf.no_regression(home.lcp),                          # 和这台机器、这个浏览器上的基准比
        perf.no_regression(home.transfer),
    )


def test_add_to_cart(page):
    page.goto('https://shop.example/item/1')
    add = perf.interaction(page, lambda: page.get_by_role('button', name='加入购物车').click())
    assert_all(add.inp.at_most(200), perf.no_regression(add.inp))
```

| 函数 | 量什么 |
|---|---|
| `perf.page_load(page, url, runs=5)` | 加载 `url`（不给就是页面当前的地址）若干次，每次等到 load、网络空闲、再等 0.5 秒后读取。页面最后停在 `url` 上 |
| `perf.interaction(page, action, runs=5)` | 把 `action`（点击、按键、填写）做若干次，每次量它的交互延迟 |

`page_load` 返回的对象上每项指标一个属性：

| 属性 | 指标 | 单位 |
|---|---|---|
| `ttfb` | 首字节 | ms |
| `fcp` | 首次内容绘制 | ms |
| `lcp` | 最大内容绘制 | ms |
| `cls` | 累积布局偏移（按会话窗口，和 Chrome 的定义一致） | 分值 |
| `tbt` | 总阻塞时间：首次内容绘制之后，每个长任务超过 50 ms 的部分之和 | ms |
| `load` | load 事件结束 | ms |
| `transfer` | 文档和资源经网络传输的量。跨域资源没有 `Timing-Allow-Origin` 响应头时浏览器报 0，算不进来 | KB |

`interaction` 返回 `inp`（从输入到下一次绘制的延迟，按 INP 的算法取最长的事件）和 `blocking`（动作开始后长任务超过 50 ms 的部分之和）。

## 缓存

默认 `cache='cold'`：每次加载都不用 HTTP 缓存，也绕过 Service Worker（它有自己的缓存，离线优先的站点、PWA 都靠它），量的是第一次来的用户看到的速度。用的仍是用例的页面，cookie 和登录态都在；量完缓存恢复。这一项通过 Chrome DevTools Protocol 实现，**只有 Chromium 能用**；Firefox、WebKit 上要写 `cache='warm'`，否则会直接报错说明。

`cache='warm'`：缓存照常，预热的那一次把它装满，量的是回头客看到的速度。指标名和判定里都写着“（暖缓存）”，基准也另存一份：把冷缓存的判定改成暖缓存是放宽，判定基线会报出来。

页面返回 4xx 或 5xx 时报错，不量：错误页画得很快，什么预算都能过。

## 限速

CI 的机器比用户的手机快得多，网络也近得多：在那里 LCP 200 ms，用户手上可能是 3 秒。`throttle=` 让这次测量跑在更慢的 CPU 和网络上：

```python
from ipandora.core import perf
from ipandora.core.assertion import assert_all


def test_home_on_a_phone(page):
    home = perf.page_load(page, 'https://shop.example/', throttle='mobile')
    assert_all(home.lcp.at_most(2500), perf.no_regression(home.lcp))


def test_home_on_a_slow_network(page):
    home = perf.page_load(page, 'https://shop.example/', throttle=perf.Throttle(latency=300, download=1600))
    assert_all(home.lcp.at_most(4000))
```

- `'mobile'` 是 Lighthouse 默认的移动端条件：CPU 慢 4 倍，慢速 4G（每个请求加 562.5 ms，下行 1474.56 kbps，上行 675 kbps）。**它只限速**，不改屏幕大小和 UA：页面仍按桌面布局加载。要手机的布局，用 Playwright 的设备描述建上下文（`browser.new_context(**playwright.devices['Pixel 7'])`），视口会进签名。
- `perf.Throttle(cpu=, latency=, download=, upload=)`：`cpu` 是慢几倍；`latency` 是每个请求加多少毫秒；`download`、`upload` 是 kbps，0 表示不限。
- `interaction()` 也接受 `throttle=`，量慢 CPU 上的交互延迟。

要知道的几点：

- **CPU 降速是相对这台机器的**：快机器上慢 4 倍，和笔记本上慢 4 倍不是同一个速度。所以签名里仍然有机器的规格。
- **限速条件进签名，也进指标名**：签名后面加上 `/ 限速 CPU 4x，网络 562.5 ms / 下行 1474.56 kbps / 上行 675 kbps`，限速和不限速的测量各有各的基准。指标名后面也加上限速条件（`最大内容绘制（LCP）（限速 …）`），所以判定文字里有它：去掉限速，`at_most(2500)` 变容易了，判定文字也变了，`--fail-on-weakened` 会拦下。
- **和 Lighthouse 的数字不一样**：Lighthouse 默认是"模拟"限速，先不限速地加载一次，再按模型算出慢速下的时间；这里是浏览器里真的变慢（和 DevTools 里的限速一样）。两者都对，只是不能直接比。
- **只有 Chromium**：通过 Chrome DevTools Protocol 实现。别的浏览器上写 `throttle=` 会直接报错。
- **页面跳到了别处**：没有登录被带到登录页时，量到的是登录页。判定的证据里会写"页面跳转到了 …"，判定本身不受影响，看到时先确认地址和登录态。
- **页面返回 4xx、5xx**：报"性能采集失败：页面出错"，写明状态码；5xx 归为产品缺陷（中置信），4xx 归为测试代码（低置信：多半是地址不对或没有登录）。
- **限速下加载不完**：一次加载超过了 Playwright 的导航时限（默认 30 秒），报"性能采集失败：浏览器加载超时"，写明限速条件；归因是低置信的产品缺陷（在这个条件下太慢）。不限速时同样的超时归为环境问题。要给慢页面更多时间，用 `page.set_default_navigation_timeout()`。

## 一条用例量几处

同一条用例里量两个页面或两种缓存，用 `prefix=` 分开它们在基准里的名字，`label=` 给判定文字加前缀。不分开会直接报错——两次测量会共用、并互相覆盖同一份基准：

```python
def test_home_and_search(page):
    home = perf.page_load(page, 'https://shop.example/', prefix='home_', label='首页 ')
    search = perf.page_load(page, 'https://shop.example/search?q=tea', prefix='search_', label='搜索 ')
    assert_all(perf.no_regression(home.lcp), perf.no_regression(search.lcp))
```

## 交互

- 很快的交互（16 ms 以内）浏览器不报告，记为 16 ms——真实值不超过它。
- 动作里没有任何输入事件（比如只执行了一段脚本），`inp` 是缺口，不是 0。
- 每次动作都在同一个页面上做。动作打开了对话框、展开了菜单，用 `reset=` 在下一次之前把页面恢复，`reset` 不计时：

```python
def test_open_cart(page):
    page.goto('https://shop.example/')
    cart = page.get_by_role('button', name='购物车')
    close = page.get_by_role('button', name='关闭')
    opened = perf.interaction(page, cart.click, reset=lambda: close.click() if close.is_visible() else None)
    assert_all(opened.inp.at_most(200))
```

- 动作让页面跳到别的地址，计时随原来的页面一起没了，会报"性能采集失败"。量跳转用 `page_load`。

## 浏览器之间的差别

| 指标 | Chromium | Firefox | WebKit |
|---|---|---|---|
| TTFB | 有 | 有，但见下 | 有 |
| FCP、LCP、load | 有 | 有 | 有 |
| 传输量 | 有 | 有，但见下 | 有 |
| CLS、TBT、交互的阻塞时间 | 有 | **没有**（不提供 layout-shift、longtask 条目） | **没有**（同上） |
| INP | 有 | 有 | 有 |
| `cache='cold'` | 有 | 没有 | 没有 |
| `throttle=` | 有 | 没有 | 没有 |

浏览器没有的指标是缺口，判定写明原因，不是 0 也不是通过。框架自己的 CI 只验证 Chromium；Firefox、WebKit 这一列是 2026-12-21 在本地用 Playwright 自带的 Firefox 159、WebKit 27.2 跑出来的（`test/testweb/test_browsers.py`）。

**Firefox 的 TTFB**：页面整个从缓存来、没有联系服务器时，Firefox 不给出响应开始的时间（`responseStart` 是 0），Chromium 和 WebKit 照样给。那几次不计入；每一次都没有时，这个指标是缺口，不会当成 0 毫秒。服务器没说缓存多久时，浏览器按文件的新旧自己估，所以同一个页面有时联系服务器、有时不联系；要每次都联系，让服务器回 `Cache-Control: no-cache`。

**Firefox 的传输量**：缓存里的文件过期、浏览器去服务器确认、服务器回 304 时，Firefox 报的传输量是整个文件，Chromium 和 WebKit 报的是几百字节的响应头。所以在 Firefox 上用 `cache='warm'`，传输量看起来和没有缓存一样，量不出缓存省了多少。这是 Firefox 自己报的数，页面上分不出是不是缓存命中。基准按浏览器分开存，不会拿 Firefox 的数和 Chromium 的比。

## 基准

和 App 性能共用 `conf/perf_baseline.json` 和 `ipandora run --update-baseline`，见 [App 性能](performance.md#基准)。Web 的基准按这样的签名存：

```
chromium 158 headless / 1280x720 / Linux x86_64, 4 CPU
```

浏览器和主版本、是否无头、视口、系统、架构、处理器数。不含主机名，所以 CI 上每次换的新机器只要规格相同就共用基准。浏览器升一个主版本就换了签名，要重新录基准。

容差是 20%（真机 15%，模拟器 30%），另有绝对下限：时间类 50 ms，INP 16 ms，CLS 0.01，传输量 10 KB。

判定清单（`conf/judgements.json`）不分机器，和 App 性能一样：在 CI 上接受过的"和基准比"判定，到本机上没有基准，变成缺口，判定清单把它看成判定没有了。所以一套 Web 性能用例只对着一种环境做门禁，通常就是 CI；要在别处也门禁，各自一套判定清单（`--baseline`）。

## 测量不稳定

和 App 一样，四分位距超过中位数的 25%、并且超过这项指标的下限（时间类 50 ms）时判"测量不稳定"，归为环境问题。本机的页面常常一两帧就画完，LCP 是 16、16、32 ms：按比例是 50%，但只差一帧，比下限小得多，照样判定。Web 上常见的不稳定原因：

- **页面本身的首屏时间就不稳定**。实测：`<body>` 末尾的脚本有一个长任务时，浏览器有时先画一帧再执行它，有时不画，FCP 在 20 ms 和 110 ms 两档之间跳。这时数字确实说明不了快慢。
- 机器忙：并行跑的其他用例、其他进程。性能用例可以单独跑，或者加上资源锁（见 [并行](parallel.md)）。
- 网络：量的是真实服务时，TTFB 跟着服务和网络走。

## 页面不应答时

性能条目是带时限读的（10 秒）。页面上开着 `alert()` / `confirm()`（用例注册了 `dialog` 监听又没处理）时页面不应答，测量报"性能采集失败"，归为环境问题，不会一直等下去。
