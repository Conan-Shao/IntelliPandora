# 支持矩阵

框架能测什么，每一项验证到了什么程度。三种状态：

| 状态 | 含义 |
|---|---|
| **已验证** | 框架自己的 CI 在真实对象上跑过：真实的浏览器、模拟器、消息队列、集群 |
| **未验证** | 按设计应该能用，但 CI 只用替身测过，或者根本没有跑过。用之前先自己试，结果欢迎反馈 |
| **不支持** | 没有做，或者明确不做。写明原因 |

没有在 CI 里验证过的能力，这里不写成"支持"。

"已验证"的每一项都写明是谁验证的：CI 的哪个作业（`工作流文件:作业名`，在 `.github/workflows/` 里），跑的是哪些测试。`test/testdocs/test_support_matrix.py` 核对这些作业存在、测试文件存在、而且确实是那个作业在跑；写成"已验证"却没写验证者，测试就失败。

> **CI 暂停期间（2026-12-12 起）**：PR 按本地全量测试合入，本地是 Linux、真实的 Chromium，2026-12-19 起还有 Docker。
> - `ci.yml:test` 验证的各项都在本地跑过：Python 3.11、3.12，Linux，HTTP，gRPC，命令行工具，契约基准，MCP 服务，Web 与无障碍检查、Web 性能（Chromium），跨服务链路，agent 评测。2026-12-19 起按这个作业的原样跑（`IPANDORA_REQUIRE_BROWSER`、`IPANDORA_REQUIRE_CHECKER`、`IPANDORA_REQUIRE_DOCKER` 都设上，缺了就算失败），一致性检查（Java 21、按哈希校验的 elle-cli 0.1.11）和 docker compose 也包括在内。
> - Kafka：`test_kafka_on_docker.py` 的收发消息、broker 停止应答两条在本地 Docker 上跑过（2026-12-19）；注入网络延迟那一条要 netem，见下。
> - Firefox、WebKit：Web、无障碍检查、Web 性能的测试换成这两个浏览器在本地跑过（2026-12-21，Playwright 自带的 Firefox 159、WebKit 27.2；WebKit 要先装 11 个系统库）。结果写在下面对应的行里。
> - Toxiproxy：直接连真实 Toxiproxy 的那一条在本地跑过（2026-12-19）。它原来只在设了 `TOXIPROXY_URL` 时跑，没有哪个作业设，现在要求 Docker 时自己起一个。
> - 下面这些从 2026-12-12 起没有再验证过：macOS 和 iOS 各项、Android 各项（本地没有模拟器）；tc netem（本机内核没有 netem 的队列规则：`Specified qdisc kind is unknown`）；Chaos Mesh（kind 起不了集群：本机是 cgroup v1，kind v0.33.0 用的 Kubernetes 1.37 的 kubelet 拒绝在 cgroup v1 上运行）。
> - 本地跑过的，状态列不改：本地跑一次只说明那一天可用。CI 恢复、对应的作业跑绿以后，删掉这一段。

## 运行环境

| | 状态 | 验证 | 说明 |
|---|---|---|---|
| Python 3.11、3.12 | 已验证 | `ci.yml:test` `test/` | 每次合入 main 跑全量测试 |
| Python 3.13 | 未验证 | — | 本地全量通过，CI 未跑（2026-12-17，3.13.18，Linux）：装全部可选组一遍；去掉 `ai/`、按 `requirements/ci-noai.txt` 装一遍，和 CI 的两个测试作业一样。含可复现测试和真实 Chromium。安装元数据还没有写 3.13，CI 跑过之后再加 |
| Python 3.14 | 未验证 | — | 本地全量通过，CI 未跑（2026-12-27，3.14.10，Linux）：装全部可选组一遍，含真实 Chromium、Firefox 和 WebKit。安装元数据还没有写 3.14，CI 跑过之后再加 |
| Python 3.10 | 不支持 | — | 2026-12 起：已停止维护，pillow 等依赖的安全修复版本要求 3.11 |
| Linux | 已验证 | `ci.yml:test` `test/` | CI 的全部作业 |
| macOS | 已验证（部分） | `ios.yml:simulator` `test/testios/test_on_simulator.py` | 只有 iOS 验收作业在 macOS 上跑 |
| Windows | 未验证 | — | 没有在 CI 里跑过 |

## 接口

| 被测对象 | 状态 | 验证 | 说明 |
|---|---|---|---|
| HTTP | 已验证 | `ci.yml:test` `test/testhttp/test_http_get.py` | 见 [HTTP 接口](http.md) |
| gRPC（同步调用） | 已验证 | `ci.yml:test` `test/testrpc/test_rpc.py` | 见 [gRPC 接口](grpc.md)。`grpc.aio` 不支持 |
| Kafka | 已验证 | `ci.yml:kafka` `test/testkafka/test_kafka_on_docker.py` | CI 起真实的 broker。见 [Kafka 消息](kafka.md) |
| 命令行工具（CLI） | 已验证 | `ci.yml:test` `test/testcommand/test_cli.py` | 被测对象是公开的命令（git、python）和一个测试用的脚本。见 [命令行工具](cli.md)。交互式命令（要伪终端的）不支持；Windows 未验证 |
| 契约基准（MCP 的能力面、CLI 的命令面） | 已验证 | `ci.yml:test` `test/testcontract/test_contract.py` | MCP：用官方 SDK 写的服务的两个版本，逐项核对每一类变化的归类。CLI：git、pip、json.tool 的真实帮助和构造的帮助。见 [契约基准](contract.md)。CLI 只读长选项和两种写法的子命令 |
| MCP 服务（作为被测对象） | 已验证 | `ci.yml:test` `test/testmcptest/test_mcptest.py` | stdio 和 Streamable HTTP 两种连接方式；被测对象是用官方 SDK 写的服务和框架自己的 `ipandora mcp`。见 [MCP 服务](mcp-servers.md)。官方的参考服务（npm 包）没有验收过；需要 SDK 2.x。框架自己作为 MCP 服务供 agent 调用是另一回事，见 [接入 agent](agents.md) |
| 其他消息队列、数据库协议 | 不支持 | — | 用例里可以直接用对应的客户端库，判定和报告照常工作，但请求不会自动进证据 |

## 界面

| 被测对象 | 状态 | 验证 | 说明 |
|---|---|---|---|
| Web：Chromium | 已验证 | `ci.yml:test` `test/testweb/test_web.py` | Playwright。见 [Web 自动化](web.md) |
| Web：Firefox、WebKit | 未验证 | — | CI 只装了 Chromium。本地跑过（2026-12-21，Playwright 的 Firefox 159、WebKit 27.2）：`test/testweb` 和 `test/testa11y` 换成这两个浏览器全部通过，只有 Web 性能那部分按设计不同，见下；`test/testweb/test_browsers.py`、`test_browsers_run.py` 装了哪个就在哪个上跑 |
| 无障碍检查（axe-core）：Firefox、WebKit | 未验证 | — | 本地跑过（2026-12-21）：结果和 Chromium 一致。CI 只装了 Chromium |
| 无障碍检查（axe-core）：Chromium | 已验证 | `ci.yml:test` `test/testa11y/test_a11y.py` `test/testa11y/test_a11y_run.py` | 本地起的站点，故障是构造的，页面带 CSP；同源和跨源的 iframe 都查。见 [无障碍检查](accessibility.md) |
| Android 原生界面 | 已验证 | `ci.yml:android` `test/testandroid/test_on_emulator.py` | CI 的模拟器（Android 14），被测对象是系统的设置 App。见 [Android 自动化](android.md) |
| Android 的 App 内 H5（WebView） | 已验证 | `ci.yml:android` `test/testandroid/test_webview_on_emulator.py` | CI 的模拟器，现场构建的 WebView App |
| Android 手机 Chrome 里的网站 | 未验证 | — | 只用替身测过，没有在模拟器上跑 |
| iOS 原生界面 | 已验证 | `ios.yml:simulator` `test/testios/test_on_simulator.py` | CI 的模拟器，被测对象是系统的设置 App。见 [iOS 自动化](ios.md) |
| iOS 的 App 内 H5（WKWebView）、Safari 里的网站 | 已验证 | `ios.yml:simulator` `test/testios/test_webview_on_simulator.py` | CI 的模拟器 |
| Android / iOS **真机** | 未验证 | — | CI 只有模拟器。做法和已知的差别见 [在真机上跑](devices.md)；其中"iOS 真机没开隧道时取不到崩溃报告"等结论来自驱动的源码，没有实测 |
| Flutter、React Native、Jetpack Compose | 未验证 | — | 驱动看到的是这些界面的无障碍语义树，按设计能定位到有语义标签的控件，但没有验收过。Flutter 的文字在 Android 上出现在 `content-desc` 里，不在 `text` 里。计划先验收 Flutter |
| 平台小程序（微信、支付宝等） | 不支持 | — | 要用平台自己的自动化工具和开发者工具，是另一套工具链，CI 里很难验收 |
| 游戏、自绘界面（按图像识别来定位） | 不支持 | — | 框架有截图比对的判定（[图像判定](visual.md)），没有按图像找控件的能力 |

## App 性能

见 [App 性能](performance.md)。

| 指标 | 状态 | 验证 | 说明 |
|---|---|---|---|
| Android：冷 / 温启动、CPU、内存 | 已验证 | `ci.yml:android` `test/testandroid/test_perf_on_emulator.py` | CI 的模拟器。模拟器上的冷启动离散常超过阈值，会被判成"测量不稳定" |
| Android：帧耗时、卡顿帧比例 | 已验证 | `ci.yml:android` `test/testandroid/test_perf_on_emulator.py` | 只对系统界面框架画的帧有效 |
| Android：Flutter、游戏引擎界面的帧 | 不支持 | — | 现有的取法看不到它们的帧 |
| iOS：冷 / 温启动（黑盒计时） | 已验证 | `ios.yml:simulator` `test/testios/test_perf_on_simulator.py` | CI 的模拟器 |
| iOS 模拟器：CPU、内存 | 已验证 | `ios.yml:simulator` `test/testios/test_perf_on_simulator.py` | 从 Mac 上的进程读 |
| iOS 真机：CPU、内存、卡顿（Instruments） | 未验证 | — | 录制和读取都已实现，但读取这一段只用按导出格式写的样本测过：模拟器给不出这些数据。列名对不上时会报"采集失败"并列出实际的列，不会判成通过 |
| iOS 模拟器：卡顿 | 不支持 | — | 模拟器的 trace 里没有记录每次卡顿的表，写成缺口 |
| Web 性能：Chromium | 已验证 | `ci.yml:test` `test/testweb/test_web_perf.py` `test/testweb/test_web_perf_run.py` | 本地起的站点，数字是构造出来的。见 [Web 性能](web-performance.md) |
| Web 性能：Firefox、WebKit | 未验证 | — | 本地跑过（2026-12-21）：TTFB、FCP、LCP、load、传输量、INP 都有；CLS、TBT 和交互的阻塞时间是缺口（两个浏览器都不提供这两种条目），判定写明原因；冷缓存和限速不可用，直接报错。Firefox 把重新验证过的缓存文件按整份算进传输量。CI 只装了 Chromium |
| Web 性能：限速（CPU、网络），Chromium | 已验证 | `ci.yml:test` `test/testweb/test_web_perf.py` | 本地起的站点：每个请求加的延迟出现在 TTFB 里，下行限速让加载变慢，CPU 降速让固定工作量的长任务和交互变长，量完放开。见 [Web 性能](web-performance.md#限速) |
| Web 性能：限速，Firefox、WebKit | 不支持 | — | 限速通过 Chrome DevTools Protocol 实现，别的浏览器上直接报错 |

## 分布式系统

| 能力 | 状态 | 验证 | 说明 |
|---|---|---|---|
| 一致性检查（elle-cli） | 已验证 | `ci.yml:test` `test/testconsistency/test_consistency.py` | CI 运行真实的检查器。见 [一致性检查](consistency.md) |
| 依赖服务编排（docker compose） | 已验证 | `ci.yml:test` `test/teststack/test_stack.py` | CI 用真实的 Docker。见 [依赖环境](stack.md) |
| 故障注入：Chaos Mesh | 已验证 | `ci.yml:chaos-mesh` `test/testfaults/test_chaosmesh_on_kind.py` | CI 在 kind 集群里跑。见 [故障注入](faults.md) |
| 故障注入：tc netem | 已验证 | `ci.yml:netem` `test/testfaults/test_netem_on_docker.py` | CI 在 Docker 里跑 |
| 故障注入：Toxiproxy | 已验证 | `ci.yml:test` `test/teststack/test_stack.py` `test/testfaults/test_faults.py` | 真实的 Toxiproxy（登记过的镜像）：依赖环境里经它注入延迟和断连（2026-11-07 起在 CI 跑）；直接对它建代理、注入、撤销（2026-12-19 起在要求 Docker 的作业里自己起一个，CI 恢复后才算跑过） |
| 跨服务调用链路 | 已验证（发送一侧） | `ci.yml:test` `test/testtracing/test_tracing.py` `test/testweb/test_tracing_web.py` | 请求带 `traceparent` 已验证；报告里到 Jaeger、Tempo 的链接是按地址模板拼的，没有对真实的链路系统点开验证。见 [跨服务链路](tracing.md) |

## agent 评测

见 [评测 agent](eval.md)。

| 能力 | 状态 | 验证 | 说明 |
|---|---|---|---|
| 统计、基线门禁、报告、评分器 | 已验证 | `ci.yml:test` `test/testeval/` | 不联网的测试 |
| 读取 Inspect 日志 | 已验证 | `ci.yml:test` `test/testeval/test_inspect.py` | 用 Inspect 自带的模拟模型生成日志 |
| 用真实模型跑的完整评测 | 未验证 | — | CI 不调用任何模型服务 |

## 反馈

在你的环境里验证了某个"未验证"的项，或者发现哪一项和这里写的不符，请提 Issue：写明环境、版本和现象。这张表按实际情况更新。
