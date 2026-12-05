# 25 Web 性能：页面加载和交互的指标，按 App 性能的规则判定

> 状态：**一期已实现**（2026-12-05）。来源：决策 21 第 4 节第 6 项。

## 1. 要回答的问题

App 性能（决策 20）已经能在端到端用例里量启动和场景，写成判定。Web 上同样的问题：

- 这个页面加载得快不快，加载过程中页面跳不跳？
- 点一下按钮，多久才看到反应？
- 和上一个版本比，变慢了没有？

业界对前两个问题的共同语言是 Core Web Vitals：LCP（最大内容绘制）、CLS（累积布局偏移）、INP（交互到下一次绘制）。第三个问题，决策 20 已经回答过一遍：多测几次、判中位数、离散太大不下结论、按设备存基准、基准写进判定。这里不再重新设计，只回答"指标从哪来"和"Web 和 App 哪里不一样"。

## 2. 指标从哪来

| 方案 | 结论 |
|---|---|
| **浏览器自己的性能接口**（Navigation / Resource Timing、Paint、Largest Contentful Paint、Layout Shift、Long Tasks、Event Timing，用 `PerformanceObserver` 读） | **采用**。Core Web Vitals 本来就是按这些接口定义的；不往页面或浏览器里装任何东西，不新增组件 |
| Lighthouse | 不采用。Node 写的，要再准入一套 npm 依赖；它自己开浏览器、自己导航，接不进用例已经登录、已经走到的那个页面；它的分数是加权的综合分，不是可判定的单个指标 |
| Google 的 `web-vitals` 库 | 不采用。它是浏览器里的 JavaScript，要注入页面；它做的事（会话窗口、取最长交互）在这里几十行就能写清楚，而且可以单独测 |
| Chrome DevTools Protocol 的 `Performance.getMetrics` | 不采用作为指标来源：只有 Chromium 有，给的是引擎内部计数，不是 Web Vitals |

实测各浏览器有哪些接口（Playwright 1.64 自带的版本，2026-12-05）：

| 条目类型 | Chromium 158 | Firefox 157 | WebKit |
|---|---|---|---|
| navigation、paint、resource | 有 | 有 | — |
| largest-contentful-paint | 有 | 有 | — |
| layout-shift（CLS） | 有 | **没有** | — |
| longtask（TBT） | 有 | **没有** | — |
| event（INP） | 有 | 有 | — |

WebKit 在本机缺系统库起不来，没有测到。没有某种条目的浏览器上，对应指标是**缺口**，写明"这个浏览器不提供 layout-shift 条目"，不是 0。

另一个实测结论决定了读法：Chromium 对 paint、largest-contentful-paint、layout-shift、longtask 都**缓冲**，加载完以后再建观察者（`buffered: true`）也能拿到加载期间的全部条目。所以页面加载的测量不用往页面里预先注入脚本，加载完读一次就行。交互不一样：event 条目只缓冲 104 ms 以上的，所以交互前先建观察者，交互后再读。

## 3. 两个函数

```python
home = perf.page_load(page, 'https://shop.test/')               # 5 次加载，第一次预热
add = perf.interaction(page, lambda: page.get_by_role('button', name='加入购物车').click())
```

返回的对象和 App 的 `scenario` 一样，每项指标一个 `Samples`，`at_most()` 和 `no_regression()` 都照旧能用。

**`page_load`**：在用例自己的页面里加载 `url` 若干次，每次等到 load 事件、网络空闲（最多 5 秒；长轮询的页面等不到也照样读）、再等 0.5 秒，然后读：

| 指标 | 定义 |
|---|---|
| `ttfb` | 导航条目的 `responseStart` |
| `fcp` | `first-contentful-paint` |
| `lcp` | 最后一个 LCP 候选的时间 |
| `cls` | 不是由输入引起的布局偏移，按会话窗口求和（间隔 1 秒断开一个窗口，一个窗口最长 5 秒），取最大的窗口——和 Chrome 的定义一致 |
| `tbt` | FCP 之后每个长任务超过 50 ms 的部分之和（Lighthouse 的 TBT 截止到可交互时间；这里截止到读取时，页面在那之前已经安静了） |
| `load` | load 事件结束的时间 |
| `transfer` | 文档和所有资源经网络传输的字节数（KB）。跨域资源没有 `Timing-Allow-Origin` 时浏览器报 0，算不进来 |

**缓存**：默认 `cache='cold'`，每次加载都不用 HTTP 缓存——但用的还是用例的那个页面，cookie、storage、登录态都在。这是靠 Chrome DevTools Protocol 的 `Network.setCacheDisabled` 做到的，只有 Chromium 有；别的浏览器上要 `cache='warm'`，否则直接报错说明。考虑过的另两种做法：每次开一个新的浏览器上下文（会丢掉上下文的配置，如地区、UA、额外的请求头），以及 `page.route()` 拦截请求（Playwright 拦截时会关缓存，但每个请求都要绕一趟 Playwright，计时里多了拦截的开销）。

**`interaction`**：在用例的页面上把 `action` 做若干次，每次之前建好 event 和 longtask 的观察者，之后等两帧再读：

| 指标 | 定义 |
|---|---|
| `inp` | 这次动作里各个交互（按 `interactionId` 归组）的最长事件时长，取最长的那个交互——单次动作上 INP 的算法 |
| `blocking` | 动作开始后每个长任务超过 50 ms 的部分之和 |

浏览器只报告 16 ms 以上的事件。一次很快的点击没有条目，不能当成"没有交互"：观察者旁边同时数输入事件（`pointerdown`、`keydown`、`click`），有输入、没有条目，记为 16 ms——真实值不超过它。连输入事件都没有（动作只是执行了一段脚本），`inp` 是缺口。动作让页面跳走了，原来页面上的计时一起没了，报"采集失败"，说明测跳转要用 `page_load`。

## 4. 和 App 不一样的地方

**基准存给谁**：App 的基准按设备存（厂商、型号、系统版本）。Web 的"设备"是跑浏览器的那台机器加上浏览器本身，签名是：

```
chromium 158 headless / 1280x720 / Linux x86_64, 4 CPU
```

浏览器和主版本号、是否无头、视口、系统、架构、处理器数。**不含主机名**：CI 每次运行都是一台新机器，但规格相同，主机名放进去就永远没有基准了。浏览器升级一个主版本会换签名，旧基准不再用——这是对的，引擎变了，数字本来就不能直接比。

**容差**：设备 15%，模拟器 30%，浏览器 **20%**。浏览器跑在 CI 的共享机器上，比真机吵；但它不像模拟器那样整台机器都是模拟出来的。本机同一个页面三轮各 6 个样本，load 的中位数是 104.5、104.9、104.2 ms，轮与轮之间差不到 1%，轮内离散 1–2%；CI 上会更吵，20% 留了余量。每项指标还有一个绝对下限（`FLOOR`）：时间类 50 ms，INP 16 ms（浏览器报告的最小粒度是 8 ms），CLS 0.01，传输量 10 KB。

**噪声规则加了绝对下限**（对 App 也一样）：原来四分位距超过中位数的 25% 就判"测量不稳定"。本机的测试页面一两帧就画完，LCP 是 16、16、32 ms——四分位距 8 ms，按比例是 50%，判成了不稳定，可它们只差一帧。现在是"四分位距超过中位数的 25%，**并且**超过这项指标的下限（`FLOOR`）"才不稳定，和退化上限 `max(基准 x 容差, 基准 + 下限)` 同一个形状：比算作退化的最小变化还小的离散，掩盖不了退化。App 上受影响的只有数值很小的序列；决策 20 末尾追加了这条修正。

**CLS 没有单位**：判定、报告、归因原来都按"数值 单位"写，CLS 0.042 会被四舍五入成 0。新增单位 `score`，写成三位小数，判定里写"（分值）"。

**每次读页面都有时限**：读性能条目用的是带时限的定位器调用，不是 `page.evaluate()`——后者没有时限，页面上开着对话框时会一直等（CR38）。页面不应答时报"采集失败"，归因为环境，说明常见原因是对话框开着。

**一条用例量两次要分开名字**：同一条用例里两次 `page_load` 用了同样的指标名，会共用（并互相覆盖）同一份基准。第二次直接报错，要求给 `prefix=`。App 那边没有这个检查。

## 5. 实测发现的一件事

本机的测试页面上，FCP 和 LCP 是**双峰**的：有时 16–28 ms，有时 108–112 ms，一轮 6 次里两种都有，离散 130% 以上，被判成"测量不稳定"。原因在页面本身：`<body>` 末尾的脚本有一个 90 ms 的长任务，浏览器有时在执行它之前先画了一帧，有时没有。这不是测量的问题，是这个页面的首屏时间确实不稳定——噪声规则正是为此而设：它不说快也不说慢，说"这个数现在判不了"。

## 6. 没有做的（二期）

- **限速**：CPU 降速、网络限速（Lighthouse 默认 4 倍降速加慢速 4G）。CDP 能做，但只有 Chromium；先看一期在 CI 上的数字够不够用。
- **整个会话的 INP**：真实用户的 INP 是页面整个生命周期里交互延迟的高百分位。这里量的是指定动作的延迟，更适合写成判定。
- **真实用户数据**（RUM、CrUX）：那是线上监控，不是测试。
- **WebKit**：本机起不来，CI 只装了 Chromium。Firefox 本机测过，CLS 和 TBT 是缺口。

## 7. 验收

`test/testweb/test_web_perf.py`：本地起一个站点，数字是构造出来的——首屏之后 150 ms 的长任务（TBT 约 100 ms）、load 之后插入的 150 px 横幅（固定的布局偏移）、处理时间 120 ms 的按钮（INP 不小于 120 ms）、已知大小的文件（冷加载的传输量）。另有冷热缓存的对比、测量后缓存恢复、对话框开着时不挂住、动作让页面跳走、没有输入的动作、两次测量同名、Firefox 上的缺口（按 Firefox 实测的条目类型构造）。`test/testweb/test_web_perf_run.py` 经 `run()` 走一遍报告和 `--update-baseline`。

## 附：CR39 的修正（2026-12-05）

- **冷缓存也绕过 Service Worker**：第 3 节的冷缓存只用 `Network.setCacheDisabled` 关掉了 HTTP 缓存。Service Worker 有自己的缓存，离线优先的站点冷加载每次只传 0.5 KB（样式表本身 68 KB）。现在冷缓存期间请求同时绕过 Service Worker（`Network.setBypassServiceWorker`）。
- **交互延迟不再按交互归组**：第 3 节"按 `interactionId` 归组……取最长的那个交互"——最长的最长就是最长，归组不改变结果，已删掉；现在直接取属于交互的事件（`interactionId` 非零）里最长的一个。
- 审查报告：`docs/design/reviews/39-CR39.md`。

## 附：二期，限速（2026-12-05）

第 6 节的第一项。`page_load()` 和 `interaction()` 加 `throttle=`：`'mobile'`（Lighthouse 默认的移动端条件），或 `perf.Throttle(cpu=, latency=, download=, upload=)`。

- **怎么做**：和冷缓存同一个 Chrome DevTools Protocol 会话，`Network.emulateNetworkConditions`（每个请求加延迟、限上下行速率）和 `Emulation.setCPUThrottlingRate`。量完放开；会话断开时浏览器也会放开。只有 Chromium。
- **`'mobile'` 的数值**：Lighthouse 的慢速 4G 是往返 150 ms、下行 1.6 Mbps、上行 750 Kbps，用在真实连接上时它乘以系数（延迟 x 3.75，速率 x 0.9），得到每个请求加 562.5 ms、下行 1474.56 kbps、上行 675 kbps；CPU 慢 4 倍。Lighthouse 默认用的是"模拟"限速（不限速加载一次，再按模型推算），这里是真的变慢，数字和 Lighthouse 报告上的不能直接比。
- **基准和判定**：限速条件写进签名（`… / 限速 CPU 4x，网络 562.5 ms / 下行 1474.56 kbps / 上行 675 kbps`），限速和不限速的测量各有各的基准；也写进每个指标的名字，所以进判定文字。只进签名不够：`at_most()` 的判定文字里没有签名，去掉限速后同一个预算变容易了，判定文字却不变，`--fail-on-weakened` 看不见。
- **CPU 降速是相对的**：慢 4 倍是相对跑浏览器的这台机器。签名里本来就有机器的规格，不另外处理。
- **测试页面的工作量要固定**：一期的测试页面用"忙到时间到"的循环造长任务，CPU 慢了它只是少做事、不会变长。测 CPU 降速的页面改成固定的循环次数，次数在测试里按这台机器的速度校准。
- 验收：`test/testweb/test_web_perf.py` 的 `TestThrottle`——延迟进 TTFB、下行速率限住加载、CPU 慢了长任务和交互变长、量完放开、签名与判定文字、基准分开、非 Chromium 报错。

