# 使用指南

按任务组织。第一次用，从 [快速开始](quickstart.md) 读起。

| 想做什么 | 读这一篇 |
|---|---|
| 装好，生成一个项目，跑出第一份报告 | [快速开始](quickstart.md) |
| 从空目录开始测一个真实的开源服务：起环境、登录、接口、页面、并发、故障、性能 | [教程：测一个真实的服务](tutorial-service.md) |
| 弄清它和 pytest、Playwright 是什么关系，为什么这样设计 | [定位与对比](why.md) |
| 调用接口、读取响应、超时与重试 | [HTTP 接口](http.md) |
| 调用 gRPC 接口：grpcio 原样使用，调用记进证据，分清"没有应答"和"服务答错了" | [gRPC 接口](grpc.md) |
| 测一个命令行工具：`subprocess.run` 原样使用，命令记进证据、凭据打码、超时连子进程一起杀掉，参数是契约 | [命令行工具](cli.md) |
| 测一个 MCP 服务：官方 SDK 的客户端原样使用（同步调用），请求记进证据，分清没应答、服务崩溃和工具报错，工具和参数是契约 | [MCP 服务](mcp-servers.md) |
| 契约基准：MCP 服务的整个能力面、命令行工具的选项和子命令，和基准比，破坏性变化判定不成立 | [契约基准](contract.md) |
| 发 Kafka 消息、等服务发出的那条消息：confluent-kafka 原样使用，送不出去就抛异常，"收到了没有"是一个判定 | [Kafka 消息](kafka.md) |
| 登录态：用例只写身份，token 和 cookie 由提供者获取、刷新 | [登录态](auth.md) |
| 组织用例库：接口、造数、页面、用例分层；`init --layout full` | [组织用例库](layout.md) |
| 写判定；理解零判定、判定清单和基线 | [判定、零判定与基线](judgements.md) |
| 并行执行；在一条用例里测并发 | [并行与并发](parallel.md) |
| Web 自动化（Playwright） | [Web 自动化](web.md) |
| Android App 自动化（uiautomator2） | [Android 自动化](android.md) |
| iOS App 自动化（Appium XCUITest） | [iOS 自动化](ios.md) |
| App 性能：冷 / 温启动、帧耗时与卡顿、CPU、内存，按设备存基准，退化写成判定（Android；iOS 用 Instruments） | [App 性能](performance.md) |
| Web 性能：页面加载的 LCP、CLS、TTFB、FCP、TBT、传输量，交互的 INP，规则和基准与 App 性能相同；可以限速（CPU、网络） | [Web 性能](web-performance.md) |
| 无障碍检查：按 WCAG 规则查页面（axe-core），违反规则判定不成立；老页面记成基准，只拦新增的 | [无障碍检查](accessibility.md) |
| 在真机上跑：设备上的设置、iOS 签名和隧道、真机上取不到的证据、多台设备、云真机、常见报错 | [在真机上跑](devices.md) |
| 截图和基准图比对 | [图像判定](visual.md) |
| `conf/` 目录、按环境叠加、测试数据 | [配置、环境与测试数据](config.md) |
| 看报告、失败归因、在 Python 里直接调用 | [报告、归因与以库方式调用](reports.md) |
| 接进 CI：JUnit、门禁、基线评审 | [接入 CI](ci.md) |
| 让 agent 写用例：MCP、AGENTS.md、装进任何项目的 agent 技能（`ipandora skill`） | [接入 agent](agents.md) |
| 评测 agent：每题跑 k 次、成功率与区间、和基线比较、人工标注；多轮对话的业务 agent；agent 安全；回归门禁与饱和；编码 agent 的评分器（变异得分、改动范围）；读 Inspect 日志 | [评测 agent](eval.md) |
| 从头到尾评测一个编码 agent：准备题目、自检、跑 agent、判分、读报告和评测表、基线；从旧版本升级 | [教程：评测一个编码 agent](tutorial-coding-agent.md) |
| 准备评测数据集：任务格式、什么算对、参考解、埋点、入库检查（写给人和 AI，标明已支持与计划） | [评测数据集规范](eval-dataset.md) |
| 用项目的 compose 文件起被测服务和依赖，等健康检查通过，用完一定关掉 | [依赖环境](stack.md) |
| 在用例里注入故障（延迟、断开、连接重置），归因分清注入的故障和真实的环境问题 | [故障注入](faults.md) |
| 记录并发操作的历史，判定线性一致、计数器 / 集合正确、事务隔离级别 | [一致性检查](consistency.md) |
| 从失败的请求跳到服务端的调用链路（Jaeger、Tempo） | [跨服务链路](tracing.md) |

想知道自己的环境能不能用：[支持矩阵](support.md)，每一项写明已验证、未验证还是不支持。

从 v1.13 升级：[升级指南](upgrade.md)，每一处会变的地方写明谁受影响、怎么判断、要做什么。

查参数和配置项：[命令行参考](../reference/cli.md)、[配置参考](../reference/config.md)。这两份是从代码生成的，不会和代码不一致。
