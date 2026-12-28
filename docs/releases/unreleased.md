这一版有两条线：能测的东西多了（App 和网页的性能、无障碍、命令行工具、MCP 服务、iOS、浏览器 agent），以及把"没有真正判到，却算通过"的地方系统地找了一遍。后者会让一些原来通过的用例变成不通过，升级前请先看[升级指南](https://github.com/Conan-Shao/IntelliPandora/blob/vX.Y.Z/docs/guide/upgrade.md)。完整记录见 [`src/ipandora/CHANGELOG`](https://github.com/Conan-Shao/IntelliPandora/blob/vX.Y.Z/src/ipandora/CHANGELOG)。

## 升级前先看

- **不再支持 Python 3.10**，需要 3.11 或更高。
- **判定可能会变的**（原来的通过多半是假的）：
  - HTTP：对同一个响应连续 `filter()`、遍历不止一次、`filter()` 之后用 `fetch(i)`，原来可能取错数据。
  - 会话级、模块级夹具里的判定不再算在第一个用到它的用例名下；自己没有判定的用例会显示为未判定。
  - 接口方法返回 `data={...}` 时按表单发送，不再标成 JSON。
  - 故障注入：被测服务没有经过代理、故障没有打中的用例不再算通过（Toxiproxy 要带 `-proxy-metrics` 启动才能确认）；延迟 0 这样不起作用的故障会报错。
  - 没有东西可判的不再算通过：只写了 `gap()` 的用例、没有任何约束的 JSON Schema、盖住整张图的 `mask`；评测里没有轨迹时的"没有调用""没有泄露"。
  - 写了却没有断言的判定：`that(x) == 2` 没有交给 `assert_all` 或 `assert`，不成立时用例现在会失败，并写明是哪一行。
  - JSONPath：路径里带引号的空键 `['']` 现在读的是空键本身。
  - 一致性：没有一个操作成功、或者没有读到任何值的历史，不再算一致。
  - 截图比较：`tolerance` 是比例，1% 写 `0.01`；写成 1 或更大会报错。
  - 命令行：没做成的命令不再返回 0（比如没装可选组就运行 `ipandora mcp`）。
  - 评测统计：每题跑多次时，和基线的比较更灵敏了，原来会漏报变化。
  - 评编码 agent：agent 用 git 设置藏起来的改动能看见了；用例全部跳过不算通过；基线不存在算判定变弱。
- **删掉或废弃的**：`api.mark()` 的 `encrypt`、`catch_response`、`proto_handle`；`stats.hierarchical_bootstrap()` 会警告，2.0.0 删除。

只用框架跑接口、Web、App 测试，而且没有上面这些情况的，升级不用改任何东西。1.13.0 生成的项目，连同它的判定基线和历史报告，用新版本跑结论一致，这一条有测试守着。

**旧报告可能含有登录令牌**：登录接口用不常见的字段名返回令牌时（比如 `sha1`），以前的报告没有遮住。请吊销这些令牌，或者删除旧报告。现在按值遮盖，不看字段名。

## 新能力

**测更多的东西**

- **App 性能**：冷启动、温启动、卡顿、CPU、内存写成判定，和同一台设备的基准比；Android 和 iOS 用同一套函数。量得不稳、样本太少不会算通过。[手册](https://github.com/Conan-Shao/IntelliPandora/blob/vX.Y.Z/docs/guide/performance.md)
- **网页性能**：LCP、CLS、TBT、INP 等写成判定，可以模拟慢 CPU 和慢网络。[手册](https://github.com/Conan-Shao/IntelliPandora/blob/vX.Y.Z/docs/guide/web-performance.md)
- **无障碍**：用 axe-core 按 WCAG 检查页面，包括 iframe；老页面可以只拦新增的问题。[手册](https://github.com/Conan-Shao/IntelliPandora/blob/vX.Y.Z/docs/guide/accessibility.md)
- **命令行工具和 MCP 服务**作为被测系统，以及它们的契约基准：删了参数、改了返回结构，判定会指出来。[命令行](https://github.com/Conan-Shao/IntelliPandora/blob/vX.Y.Z/docs/guide/cli.md)、[MCP](https://github.com/Conan-Shao/IntelliPandora/blob/vX.Y.Z/docs/guide/mcp-servers.md)、[契约](https://github.com/Conan-Shao/IntelliPandora/blob/vX.Y.Z/docs/guide/contract.md)
- **iOS**：原生 App、App 里的网页、Safari。[手册](https://github.com/Conan-Shao/IntelliPandora/blob/vX.Y.Z/docs/guide/ios.md)
- **Android 的 WebView**。

**评 AI agent**

- 浏览器 agent 和真实 MCP 服务都可以作为被测 agent 的环境；浏览器 agent 出站受限，越界的请求拦下并记录。
- 在工具上注入故障，看 agent 能不能自己恢复。
- pass@k、pass^k 带置信区间；`ipandora eval plan` 告诉你要多少题才分得清一个差别。
- 模型评委和人的一致程度可以做成门禁；声明并校准过的评委才可以计入成败。
- 报告能一步一步回放失败的试验。

**用起来更顺**

- `ipandora run` 在终端里按归因列出失败和下一步。
- Web 用例失败时，留下页面的文字快照。
- 给编码 agent 的技能文件，教它按这个框架写用例。

## 更可靠

- 决定结论的模块都做了变异测试：故意改坏代码，看测试能不能发现，每个模块不低于 90%。
- 报告、基线、日志里的凭据脱敏做了一遍系统检查：在每个渠道放进假凭据，再到所有产物里找。
- 失败取证有时限，被测的设备或页面不应答时不会卡住整次运行。

## 安装

```shell
pip install -U intellipandora
```
