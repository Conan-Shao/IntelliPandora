# 接入 agent

MCP 能力面、`ipandora init` 生成的 AGENTS.md，以及装进任何项目的 agent 技能。

## MCP 能力面

![用 MCP 和不用 MCP](../dev/static/mcp_vs_cli.svg)

MCP 是**可选的**：只有让 AI agent（Claude Code、Cursor 等）来跑用例时才需要。框架本身就是 MCP server，不用另外部署。它和命令行调的是同一个 `run()`，测试能力完全一样。

**接入**（在用例项目根目录下；server 会从这里读取 `./conf`）：

```shell
pip install intellipandora[mcp]
claude mcp add intellipandora -- ipandora mcp      # Claude Code
```

其他客户端配置 `.mcp.json`：

```json
{"mcpServers": {"intellipandora": {"command": "ipandora", "args": ["mcp"]}}}
```

**4 个工具**：

| tool | 用途 |
|---|---|
| `run_tests(selector, env, workers)` | 跑用例，返回摘要：失败名、断言信息、归因。`workers` 大于 1 时并行 |
| `explain_failure(run_id)` | 按需取完整失败现场（traceback、证据）。Web 用例的失败条目里有 `pages`：失败时页面上有什么，文本形式（见 [Web](web.md)） |
| `list_runs(limit)` | 最近的运行，用来比较回归 |
| `build_report(run_id, directory)` | 为某次运行生成 HTML + JSON 报告，给人看 |

典型流程：`run_tests` → 有失败 → `explain_failure(run_id)` → 改代码 → 再 `run_tests`。摘要只给要点，细节按 `run_id` 再取，以免占满 agent 的上下文窗口。


## AGENTS.md：给写用例的 agent 的规则

`ipandora init` 会生成一份 `AGENTS.md`，Claude Code、Codex、Cursor 等 agent 进入项目时会读它。里面的每条规则都对应一个门禁或一个报告信号，不只是一句要求：

| 规则 | 谁来发现 |
|---|---|
| 每条用例都要有判定 | 没有任何判定的通过，在报告里标为 UNVERIFIED，不计入通过率 |
| 不许为了变绿改弱判定 | 和 `conf/judgements.json` 比对；`--fail-on-weakened` 拦下 |
| 期望值确实要改时写明原因，由人接受基线 | CODEOWNERS 要求负责人审基线文件 |
| 不许重新录制基准图来通过图像判定 | 基准图哈希在判定里，换图即"判定改变" |
| 文字用文字断言判，不用截图判 | 截图看不见文字变化（实测：100.50 → 100.60 只差 7 个像素） |
| UI 定位优先用 role、label、test id | 找不到元素时，报告区分"选择器过时"和"待确认：可能是产品缺陷" |
| 前置条件不满足用 `require()` | 归因为 data，不算通过 |
| 不稳定的用例标 flaky 并写原因 | `--exclude-flaky` 时报告仍点名 |
| 共用账号的用例声明 resource | 并行时不会同时执行 |

完整内容见生成的文件本身（模板在 `src/ipandora/templates/project/AGENTS.md`）。

## agent 技能：教 agent 怎么写用例

`AGENTS.md` 是规则，每次都整份进 agent 的上下文，所以只能短。**怎么写**——测 MCP 服务怎么连、Web 失败时先读什么、各个归因类别该改哪里——放在 agent 技能里：agent 判断要写用例时才读它，细节再按需读它的参考文件。格式是 Agent Skills 开放标准。设计见 [决策 26](../design/decisions/26-可安装的agent技能.md)。

装进一个已有的项目（新项目 `ipandora init` 已经装好了）：

```shell
cd my-tests
ipandora skill                    # 写入 .claude/skills/intellipandora/ 和 .agents/skills/intellipandora/
git add .claude/skills .agents/skills
```

| 位置 | 谁读 |
|---|---|
| `.claude/skills/intellipandora/` | Claude Code |
| `.agents/skills/intellipandora/` | Codex 等遵循 Agent Skills 标准的 agent |

`--agent claude` 或 `--agent agents` 只装一处。

技能里有什么：

| 文件 | 内容 |
|---|---|
| `SKILL.md` | 工作流程（先看项目、写、跑、读结果、不碰基线）和规则表——和 `AGENTS.md` 的规则表一字不差 |
| `references/writing.md` | 写判定：`assert_all`、`field`、`that`、`eventually`、`require`、`cases`、身份、并行资源、不稳定的用例 |
| `references/surfaces.md` | 各类被测对象经框架的哪个入口、必须判哪一条：HTTP、Web、Android / iOS、命令行工具、MCP 服务、gRPC、Kafka、性能 |
| `references/failures.md` | 失败了怎么办：每个归因类别的意思和该改哪里，以及不能做的事 |

**更新**：技能跟着框架版本走（`SKILL.md` 里写着版本号）。升级框架后：

```shell
ipandora skill --check            # 缺了或和这个版本带的不一样：退出 1，适合放进 CI
ipandora skill --force            # 更新；会覆盖本地改动
```

不带 `--force` 时，内容不同的文件一律保留——项目可能按自己的约定改过它。项目自己的约定更适合写在项目的 `AGENTS.md` 或另一个技能里，这样升级时不用合并。

