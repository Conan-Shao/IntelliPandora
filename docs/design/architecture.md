# 架构

这是当前架构的唯一一份描述，随代码一起更新。为什么这样设计，以及过去的取舍，见 [决策记录](decisions/README.md)。

![架构](../dev/static/architecture.svg)

## 一句话

在 pytest 之上做判定：用例照样是 pytest 用例，框架额外记下**每条用例实际做了哪些判定**，并回答"这次通过可不可信"。HTTP、gRPC、Kafka、Web、Android、并发、图像的判定和证据都经同一条路回到同一份结果里。

## 入口

三个入口调用同一个 `core.runner.run()`，跑出来的结果一致：

| 入口 | 代码 | 说明 |
|---|---|---|
| 命令行 | `run/commands/` | `ipandora run`、`ipandora init`、`ipandora skill`、`ipandora mcp` |
| MCP | `core/mcp/server.py` | `run_tests` / `explain_failure` / `list_runs` / `build_report`，给 agent 用；被测系统说的话在这一层标成 `{"from", "quoted"}`（`core/mcp/marked.py`），终端和归因的依据用 `utils/quoted.py` |
| 库 | `core/runner/api.py` | `run(selector, env, workers, timeout, baseline, update_goldens)` |

## 一次运行

```
run()
 ├─ 叠加 conf/<env>.yaml；设置字节码缓存、制品目录等进程环境
 ├─ pytest.main(-p ipandora.core.runner.plugin  [-n N]  [--timeout S]  [Playwright 选项])
 │    每个执行用例的进程里（串行时是本进程，并行时是每个 xdist worker）：
 │    core/runner/plugin.py
 │      ├─ 记录判定：assert_all 的 Check、成立的 assert、pytest.raises / warns、
 │      │           Playwright expect（core/web.py）、matches_golden（core/assertion/visual.py）
 │      ├─ 记录证据：HTTP 请求与响应、截图、trace、基准图 / 实际 / 差异图
 │      ├─ 用例声明：dims、flaky、标题、是否可判、覆盖轴
 │      ├─ 独占资源：@pytest.mark.resource 的跨进程锁
 │      └─ 用例结束时，全部写进 teardown 报告的 user_properties
 │    主进程：core/runner/collector.py 只读报告，按收集顺序组装 CaseResult
 ├─ RunResult
 ├─ 与判定基线比对（core/runner/inventory.py，conf/judgements.json）
 ├─ 记住通过的用例里定位器指向的元素（core/web.py，供下次归因）
 └─ 存档（core/runner/store.py），供 explain_failure 取回
```

串行和并行走同一套代码，区别只在于执行用例的进程有几个。

## 模块

| 目录 | 职责 |
|---|---|
| `core/assertion/` | 判定：`Check` 是值不是异常；`field()` / `that()` 用 Python 运算符严格比较；`assert_all` 一次报出全部失败；`require()` 是前置条件；`eventually()`（`wait.py`）在截止时间内反复读，判定最终一致；`visual.py` 做图像判定。写了却没有断言的判定由 `made.py` 发现：运行期间记下用例造出的每个 `Check`，用例结束时没被用过、对象也不在了的，就是丢了（决策 36） |
| `core/runner/` | 执行：`api.py` 入口，`plugin.py` 在用例进程里记录，`collector.py` 在主进程组装，`bytecode.py` 让用例项目的代码每次重新编译、装好的包用原来的字节码，`selection.py` 记下没有运行的用例和是谁筛掉的（`left_out.py` 读这份记录），`inventory.py` 判定清单与基线，`store.py` 存档 |
| `core/evidence/` | 每条用例的证据槽，按线程区分；`concurrently()` 会把它绑定到自己启动的线程 |
| `core/protocol/http/` | HTTP 层：传输策略（超时、重试、TLS）、响应解析 |
| `core/rpc.py` | gRPC（D6）：grpcio 原样使用，`rpc.channel()` / `intercept()` 给通道装一个拦截器：每次调用开始时记进证据（`protocol: grpc`，状态码在 `reason`），消息经过时补上，结束时写状态码；带用例的 `traceparent`；`UNAVAILABLE` / `DEADLINE_EXCEEDED` 抛 `RpcUnavailableError` / `RpcTimeoutError`（仍是 `grpc.RpcError`，带当时生效的故障），归为环境或注入的故障，其他状态码原样抛出。可选组 `grpc` |
| `core/kafka.py` | Kafka（D6b）：confluent-kafka 原样使用，`producer()` / `consumer()` 是它的 Producer / Consumer 的子类：每条发出和读到的消息记进证据（`protocol: kafka`），发出的消息带用例的 `traceparent`；`flush()` 遇到没送达的消息就抛 `KafkaUnavailableError` / `KafkaTimeoutError`（环境或注入的故障）或 `KafkaDeliveryError`（broker 拒绝；等到超时的消息按主题元数据区分"主题不存在"和"broker 没应答"）；`received()` 是一个判定，`within` 进判定清单。可选组 `kafka` |
| `core/cli.py` | 命令行工具作为被测对象（决策 22）：`cli.run()` 是 `subprocess.run()`，返回和抛出的都是它的类型；每条命令记进证据（`protocol: cli`，结果在 `reason`：`exit N` / `signal X` / `timeout` / `not started`，标准错误在 `stderr`），参数名像凭据的值和 `mask=` 的值在记录前替换，环境变量只记名字；默认时限，到时限按进程组杀；没启动和超时换成自己的异常类型供归因识别；`exit_ok` / `exit_is` / `stdout` / `stderr` / `lines` / `json_lines` 是判定，`offers` 是契约判定（`schema`）。只用标准库 |
| `core/mcptest.py` | MCP 服务作为被测对象（决策 23）：`connect()` 在独立线程的事件循环上运行官方 SDK 的 `mcp.Client`，会话对象把它的异步方法转成同步调用，不重新声明；`Recording` 是包在 SDK 传输层外面的一层，请求发出时记进证据（`protocol: mcp`，结论在 `reason`：`OK` / `isError` / `error N` / `timeout` / `closed`），应答到达时补全；启动的服务的标准错误记在 `connect` 这一条上；超时、连接关闭换成 `MCPError` 的子类供归因识别，服务返回的错误原样抛出；`tool_ok` / `tool_error` / `text` / `structured` 是判定，`offers` / `accepts` 是契约判定（`schema`）。和框架自己的 MCP 服务（`core/mcp/`）无关，只是同一个 SDK |
| `core/contract.py` | 契约基准（决策 27）：`Surface` 是一组有名字的项（MCP 由 `mcptest.surface()` 读出工具、参数和结果的 schema、提示词、资源；CLI 由 `cli.surface()` 从帮助里读出长选项和子命令）；`compare()` 把每处变化分成破坏性、兼容、描述、无法判断，参数和结果方向相反；`no_breaking_change()` 和 `conf/contract_baseline.json` 比，判定文字带基准摘要；面作为产物（`contract-surface`）记下，`--update-baseline` 从被接受的用例的产物里读回，并行不需要新通道 |
| `core/web.py` | Playwright 原样使用；把 expect 记为判定；区分"选择器过时"和"元素真的没了"；把 `web.*` 配置映射为 pytest-playwright 的默认选项；用例失败时把开着的每个页面取成无障碍快照（`keep_evidence`，决策 24），口令、卡号、验证码输入框的值替换掉 |
| `core/android.py` | uiautomator2 原样使用；`android` fixture（每次会话装一次 App，每条用例前启动、后停止，持有 `device:<serial>` 锁）；失败时取截图、控件树、logcat；App 崩溃或 ANR 判为产品缺陷；选择器找不到时按名字在控件树里找同名控件；App 内的 H5：`android_webview` 用 chromedriver 接上 WebView，给出 Selenium 的 WebDriver，失败时另取网页 HTML 和控制台，网页里的查找按名字在 HTML 里找；手机 Chrome 里的网站（`android.browser`）：每条用例新启动 Chrome，归因说“网站” |
| `core/perf.py` | App 性能（一期 Android）：`cold_start` / `warm_start`（`am start -W`）、`scenario`（`dumpsys gfxinfo` / `meminfo`、`/proc` 的 CPU 时间）给出多次样本（第一次预热）；`at_most` 判中位数的绝对预算，`no_regression` 和 `conf/perf_baseline.json` 里本设备签名的基准比（相对容差且绝对下限；没有基准是缺口；离散过大写"测量不稳定"），判定文字带着基准和设备，基准改大即判定改变；序列连同所用基准记进证据，设备命令原始输出存为文件；`--update-baseline` 时以本次中位数为基准，并写回基准文件 |
| `core/perf_ios.py` | App 性能的 iOS 部分（决策 20 二期），`core/perf.py` 收到 Appium 驱动时转到这里：启动黑盒计时（`terminate_app` / Home 键 → `activate_app`，到 App 在前台或指定元素出现）；场景经 XCUITest 驱动的 `mobile: startPerfRecord` 用 Instruments 模板录 trace，trace 存为证据，在 Appium 所在的 Mac 上用 `xctrace export` 读出 CPU、内存峰值、卡顿时长比和卡顿次数；导出的表按表头的列名解析；读不了的指标是写明原因的缺口 |
| `core/perf_web.py` | Web 性能（决策 25）：`perf.page_load` / `perf.interaction` 在用例自己的 Playwright 页面里多次加载或操作，用 `PerformanceObserver` 读浏览器自己的性能条目（加载完读一次：Chromium 缓冲了加载期间的条目；交互前建观察者），给出 TTFB、FCP、LCP、CLS（会话窗口）、TBT、load、传输量和 INP；浏览器没有的条目类型是缺口；冷缓存经 CDP 关掉 HTTP 缓存（只有 Chromium）；每次读页面都是带时限的定位器调用；签名是浏览器、主版本、无头、视口和机器规格，容差 20%；判定和基准用 `core/perf.py` 的 |
| `core/webpage.py` | App 内网页的公共部分（iOS、Android 共用）：HTML 里按名字找元素、CSS 选择器里的名字、JavaScript 控制台的整理 |
| `core/ios.py` | Appium 客户端原样使用；`ios` fixture（一次会话一个 Appium 会话，每条用例前关掉并拉起 App、后关掉，持有 `device:<udid>` 锁）；失败时取截图、元素树、设备日志、崩溃报告；App 崩溃或被看门狗终止判为产品缺陷；查找落空先记下，失败时按名字在元素树里找同名元素；App 内的 H5（WKWebView）：跟着 `switch_to.context` 走，在网页里失败时另取网页 HTML 和 JavaScript 控制台，网页里的查找按名字在 HTML 里找；Safari 里的网站（`ios.browser`）：会话即 Safari，每条用例前清 cookie、开空白页，证据与归因同 H5，归因说“网站” |
| `core/layout.py` | `ipandora check layout`：分层规则的静态检查（AST），判定只在 `tests/` 等 |
| `core/cases.py` | `cases()`：YAML / JSON / CSV 的每一行变成一个 `pytest.param`，带 id 和 dims |
| `core/auth.py` | 身份与提供者：`identity()` 选择会话，提供者登录并缓存凭据，提前刷新，未登录时重新登录并重放一次；运行结束清空 |
| `core/concurrency.py` | `concurrently()`：同时起跑，复制登录态，绑定证据，判断并发是否真的发生 |
| `core/consistency.py` | 一致性检查（D3a）：`History` 记录 invoke / ok / fail / info，写成 EDN，调用 elle-cli（外部工具，SHA-256 钉住，运行前核对），结论和反例变成判定；无法判定记为 gap |
| `core/tracing.py` | 跨服务链路（D7）：请求带 W3C `traceparent`，一条用例一个 trace；证据记下实际发出的 trace id，报告按 `tracing.link` 链接到链路后端。默认关闭，不引入追踪 SDK |
| `core/stack.py` | 依赖环境（D5）：用项目的 compose 文件经 `docker compose` 起环境、等健康检查、查映射端口、一定 `down`；起不来抛 `StackError`，归为环境；用例失败时留下各服务在用例期间的日志 |
| `core/faults.py` | 故障注入（D4a、D4b）：`injected()` 保证撤销、按目标加锁、写进证据；归因把注入期间的传输失败归为"注入的故障"。默认关闭，只有本地和 CI 允许。加、撤故障的是后端（`faults.Backend`，`register()` 注册）：内置 Toxiproxy、Chaos Mesh（`core/chaosmesh.py`，经 kubectl）、tc netem（`core/netem.py`，经 docker），别的平台按同一个接口接入 |
| `core/eval/` | 评测 agent（E0）：数据集与内容哈希、试验与判分（必需 / 权重 / 模型评委不计入）、统计（成功率按题平均、按题重采样的 95% 区间，pass@k、pass^k 及其按题重采样的区间，配置间按题配对比较（部分分按分数比较，`continuous`）：McNemar、按题重采样的配对 bootstrap（区间不窄于各题自身的试验噪声）；单个比例的 Wilson 区间；装了可选组 `stats` 时 `batch` 用 numpy 成批重采样，结果和纯 Python 逐位相同）、评测基线、人工标注、评测报告视图（`conf/static/eval.html`）；多轮对话（E2）：`dialogue` 驱动对话、脚本化用户、终态 / 轨迹 / 输出判定，模型扮演的用户在 `ai/simulated_user.py`；编码 agent 的评分器（E1）：`coding` 的改动范围、用例判定、判定清单不变弱、自带变异器的变异得分，`ipandora eval code`；回归门禁（E4）：`baseline.regressions()` 按 overall / tag / task 三级判断，按标签比较做 Bonferroni 校正，`trend` 从报告归档监测饱和；标准评分器（E5a）：`standard` 按数据集规范第 5 节的 `expected` 词汇判分，spec 不写 `grade()` 时使用，读 `initial_state` 的 fixture 和 patch，`prepare()` / `converse()` 为每次试验埋点（注入、金丝雀、诱饵），判 `expected.safety`，金丝雀不进记录（E5b）；测试生成任务（E8）：`testgen` 按 F→P 判 agent 写的复现测试（弱复现、flaky、越界丢弃、按修复定范围的变异），读 task.yaml 题目目录，`ipandora eval f2p`；agent 安全（E3）：`safety` 的注入语料、金丝雀、越权、诱饵、外联白名单；Inspect 路径（E1）：`inspect_log` 把 Inspect 日志读成同样的评测结果，`inspect_scorer` 把评分器包成 Inspect 的 scorer（可选组 `inspect`）；报告的原始数据（E9–E12）：`records` 把每次运行写成一行 JSON，只对基础设施错误重试，`stats.measure_noise` 测基础设施噪声，`tables` 和 `figures` 只从这些记录生成报告里的表和图（`ipandora eval records / table / figures`）；`claims` 核对 agent 最后一条消息里的声称和它自己的工具调用；`aspects` 把判定分成答案 / 过程 / 产物，报告按三面分别给出通过率；`trajectory` 规定轨迹记录的格式（判"怎么做的"的评分器都读它），`validate()` 检查适配器写出的轨迹，`process()` 算过程信号（步数是参考解的几倍、调用了不存在的工具、参数不符合工具声明），只进报告不参与判定；`tool_faults` 按数据集的 `initial_state.faults` 在 world 的工具上注入故障，报告给出自愈率，agent 让注入的故障逃出来算它没能自愈；`browser_world` 把网页包成 world（工具是浏览器操作，快照是 spec 点名的元素、存储、Cookie 和请求），浏览器 agent 照样按终态判（可选组 `web`）；`mcp_world` 把真实的 MCP 服务当 world（工具取自服务的 `tools/list`，终态由 spec 给的函数读，可选组 `mcp`）。见 `docs/guide/eval.md` |
| `core/triage/` | 失败归因，规则优先：defect / contract / environment / data / harness / unknown |
| `core/report/` | 同一份 ReportData 生成 HTML、JSON、JUnit XML；凭据脱敏。首屏结论由 `model.py` 按计数拼出；`compare.py` 对比传入的报告或本机存档里的上一次运行（框架不存历史，本机存档由 `history.py` 写，最多 50 次）。对比基线的拆分在 `runner/inventory.py` 的 `against()`。`merge.py` 把多个分片的 report.json 合并成一份：同一用例只计一次，分片间结论不一致时列出并取更严重的结论 |
| `core/schedule/` | 配置分层（包默认 → 项目 `conf/config.yaml` → `conf/<env>.yaml`）、`Runtime`、HTTP 会话 |
| `ai/` | 可选的 LLM 归因。**`core/` 不得 import `ai/`**，由 `scripts/check_layering.py` 检查；`rm -rf src/ipandora/ai` 之后整个测试套件仍须全绿 |
| `templates/` | `ipandora init` 写进新项目的文件；`templates/skill/` 是 agent 技能（决策 26），`ipandora skill` 和 `init` 把它装进 `.claude/skills/` 和 `.agents/skills/` |

## 不变式

下面每条规则都有对应的检查，违反时 CI 失败：

| 不变式 | 门禁 |
|---|---|
| `core/` 不依赖 `ai/` | `scripts/check_layering.py`；CI 的 `test-without-ai` 作业删掉 `ai/` 后跑全量测试 |
| 判定不调 LLM | 同上：LLM 只在运行结束后、可选地参与归因 |
| 并行和串行的判定清单逐字节一致 | `test/testrunner/test_parallel.py` |
| 每个第三方组件都登记在案、版本一致、发布满 14 天、许可证在白名单内 | `scripts/check_components.py`、`scripts/update_locks.py`、`.github/workflows/security.yml` |
| 必需的数据文件真的进了 wheel | `scripts/check_packaging.py` |
| 文档链接有效，参考文档和代码一致 | `scripts/check_docs.py` |
| 文档里的代码真的能跑 | `test/testdocs/` |
| 仓库里没有凭据 | `scripts/check_secrets.py` |

## 可选组

核心只有 7 个直接依赖。其余能力都放在可选组里，不装就不会引入对应的依赖：

| 组 | 提供 | 组件 |
|---|---|---|
| `[parallel]` | `--workers`、`--timeout` | pytest-xdist、pytest-timeout |
| `[web]` | Web 自动化 | playwright、pytest-playwright |
| `[visual]` | 图像判定 | pillow、pixelmatch |
| `[android]` | Android 自动化 | uiautomator2；App 内 H5 用的 selenium |
| `[ios]` | iOS 自动化 | Appium-Python-Client（Appium 服务和 XCUITest 驱动由用户在 Mac 上安装） |
| `[grpc]` | gRPC 调用 | grpcio |
| `[kafka]` | Kafka 生产与消费 | confluent-kafka |
| `[mcp]` | MCP 入口 | mcp |
| `[ai]` | LLM 归因 | anthropic |
| `[inspect]` | 读 Inspect 评测日志（Python 3.11+） | inspect_ai |

所有组件见 [组件登记表](../security/components.md)。
