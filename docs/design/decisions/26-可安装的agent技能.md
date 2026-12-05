# 26 可安装的 agent 技能

> 状态：**已实现**（2026-12-05）。来源：决策 21 第 4 节第 7 项。

## 1. 要回答的问题

框架给写用例的 agent 的规则，现在只有一处：`ipandora init` 生成的 `AGENTS.md`。它有两个缺口：

- **只对新项目生效**。已经有用例的项目不会去跑 `init`（它不覆盖已有文件，但也没人为了一份规则去跑它）。决策 21 定位里的用户，大多是已有的项目。
- **它是规则，不是写法**。`AGENTS.md` 每次都整份进 agent 的上下文，所以只能短：规则表加两个例子。"测 MCP 服务时怎么连、必须判哪一条"这样的写法放不进去，放进去就挤占每一次对话。

## 2. 选型

| 方案 | 结论 |
|---|---|
| **Agent Skills 开放格式**（一个目录：`SKILL.md` 加 `references/`） | **采用**。2025-12 作为开放规范发布（agentskills.io），Claude Code、Codex 等都读。它的设计正好解决第二个缺口：启动时只读名字和描述（约 100 token），用到时才读 `SKILL.md`，细节放在 `references/` 里按需读 |
| 把写法全写进 `AGENTS.md` | 不采用：每次对话都整份加载 |
| 只放在框架仓库里，让用户自己复制 | 不采用：会和框架版本脱节，没人知道该更新 |
| 发布到技能市场 / 插件 | 暂不做：先让 `pip install` 之后一条命令就能装上；市场是分发渠道，内容是同一份 |

各 agent 读技能的位置不同（2026-12-05 查了各自的文档）：

| agent | 项目里的位置 |
|---|---|
| Claude Code | `.claude/skills/<名字>/SKILL.md`，从启动目录向上到仓库根都读 |
| Codex | `.agents/skills/<名字>/SKILL.md`，从当前目录向上到仓库根 |

两处互不读取，所以两处各装一份。

## 3. 做法

- **技能随框架一起发布**：`src/ipandora/templates/skill/intellipandora/`，`SKILL.md` 加 `references/writing.md`（写判定）、`references/surfaces.md`（各类被测对象）、`references/failures.md`（失败了怎么办）。`SKILL.md` 不到 100 行，规范建议 500 行以内。
- **`ipandora skill`** 装进任何项目：默认两处都装，`--agent claude|agents` 只装一处。已有的文件内容不同就保留，`--force` 才覆盖——项目可能按自己的约定改过它。
- **`ipandora skill --check`** 不写任何东西，缺了或和这个版本的框架带的不一样就退出 1。`SKILL.md` 的 `metadata` 里写着框架版本，所以升级框架后它会提示更新；适合放进 CI。
- **`ipandora init`** 也装：新项目同时有 `AGENTS.md` 和技能。
- **规则只有一份**：`SKILL.md` 的规则表和项目模板 `AGENTS.md` 的规则表必须逐行相同，有测试守着。改规则时两处一起改，否则 CI 失败。

## 4. 内容上的约束

- **只写有门禁或报告信号的规则**，和 `AGENTS.md` 一样。
- **例子要能对上代码**：技能文件里的 Python 代码块，和用户手册的代码块走同一个测试——能解析，`import` 的名字都存在。
- **只用规范定义的 frontmatter 字段**（`name`、`description`、`license`、`metadata`）。Claude Code 还认得更多字段，但别的 agent 和 claude.ai 的上传会拒绝它们。
- **引用只有一层**：`SKILL.md` 链到 `references/` 下的文件，那些文件不再往下链。每个参考文件都要从 `SKILL.md` 链到，否则不会被读到。以上都有测试。

## 5. 没有做的

- **不检查项目里装的技能有没有被改过**：改过的版本照样能用，只是 `--check` 会报不一致。项目要加自己的约定，更好的地方是项目自己的 `AGENTS.md` 或另一个技能。
- **不装到用户目录**（`~/.claude/skills`、`~/.agents/skills`）：技能和框架版本绑定，而一个人可能有多个项目、用不同版本。装在项目里、随用例一起提交，版本就跟着项目走。
- **`skills-ref validate`**（规范自带的校验工具）没有引入：它要准入一个新组件，而它检查的那几条（名字的写法、和目录同名、描述的长度、字段）用测试直接写出来了。


## 附：CR40 的修正（2026-12-05）

照着技能在新项目里走了一遍，改了三处它教错的地方：归因不在终端里，在 `report.json`；刚写的用例期望写错时归因同样是 defect，技能原来会让 agent 当成产品缺陷去报告，现在写明怎么分辨（`against_baseline.no_passing_record`）和怎么核对；元素真没了归为低把握的 defect，不是 unknown。模板的 `AGENTS.md` 加上了同样的例外。审查报告：`docs/design/reviews/40-CR40.md`。
