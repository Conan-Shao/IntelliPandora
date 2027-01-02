# AGENTS.md

写给在**这个仓库里开发框架本身**的 agent。在用例项目里写测试用例的规则不在这里，在 `ipandora init` 生成的 AGENTS.md 里（模板：`src/ipandora/templates/project/AGENTS.md`）。

先读 [架构](docs/design/architecture.md)。每条规则后面写明了是谁在检查它；没有门禁的规则，这里一条也不写。

## 改完之后跑什么

```shell
make install && make install-tools            # 与 CI 相同的锁定版本，逐个校验哈希
pytest test/                                  # 全量测试，不联网
python scripts/smoke_import.py                # 每个模块都能导入
python scripts/check_layering.py              # core/ 不依赖 ai/
python scripts/check_components.py            # 依赖与登记表一致
python scripts/check_runners.py               # 每个 CI 作业只在允许的机器上跑
python scripts/check_docs.py                  # 文档链接有效，参考文档与代码一致
python scripts/check_packaging.py             # 必需的数据文件进了 wheel
python scripts/check_test_patterns.py         # 测试里没有按固定名字杀进程、没有关掉再用的空闲端口
python scripts/check_judgements.py            # 每个判定函数都有"没有东西可判"的测试
git -c core.quotepath=false ls-files -z | xargs -0 python scripts/check_secrets.py
```

CI 上的全部作业都要通过，包括删掉 `src/ipandora/ai` 后的那一遍。**合入前确认 PR 的 CI 是绿的**：本地门禁全绿而 CI 是红的，这种情况在这个仓库里出现过。

## 规则

| 规则 | 谁来检查 |
|---|---|
| `core/` 不得 import `ai/`；LLM 不参与判定（唯一的例外：agent 评测里，spec 用 `COUNT_JUDGES` 显式声明、校准记录证明达标的模型评委，见决策 29） | `check_layering.py`；CI 的 `test-without-ai` 作业；`test/testeval/test_count_judges.py` |
| 新增或升级第三方组件，先按 `docs/design/decisions/15` §3 做准入，在 `docs/security/components.md` 登记，再 `make locks` | `check_components.py` 拦下未登记或版本写法不一致的组件；锁文件只接受发布满 14 天的版本 |
| 依赖进可选组，不进内核，除非有充分理由 | 评审；`check_components.py` 按类别核对 |
| 改了 CLI 参数或 `src/ipandora/conf/config.yaml`，重新生成参考文档：`python scripts/check_docs.py --write` | `check_docs.py` |
| 用户手册（`docs/guide/`）里的 Python 代码要能运行；示例里 import 的名字必须存在 | `test/testdocs/` |
| 支持矩阵（`docs/guide/support.md`）里写成"已验证"的，写明由哪个 CI 作业（`工作流文件:作业名`）、跑哪些测试验证；作业改名、测试挪走，矩阵跟着改 | `test/testdocs/test_support_matrix.py`：作业不存在、测试不存在、作业并不跑那些测试，或者写了"已验证"却没写验证者，都会失败 |
| bandit 报出的问题能修就修；确认不构成问题的，在该行标 `# nosec Bxxx`，并在**上一行**写 `# bandit Bxxx: 理由` | `security_report.py`：没有理由的标注会让扫描失败，每一处都公开列在安全报告里 |
| 新能力要有测试，测试要能在实现被改坏时失败 | 评审；`scripts/mutation.py` 做变异测试 |
| 改了决定结论的模块，每个模块的变异得分不低于 90%：`core/eval` 里 `--suite eval` 列的那些（统计、判分、校准、轨迹、安全、故障注入、报告、编码 agent 的判分、声称的核对、一次试验的成败）；测试运行这一侧 `--suite runner` 列的那些（判定清单、运行结果、和上次比较、分片合并、脱敏、失败归因、引用别人的话）；判定原语 `--suite assertion` 列的那些（`Check`、`field`/`that`、JSONPath、`eventually`、`assert_all`/`require`、HTTP 判定）；协议层 `--suite protocols` 列的那些（契约基准、MCP、Kafka、命令行的判定和记录；只有起真实服务的测试才走得到的代码列在 `LEFT_OUT`，不计分）；收发 `--suite transport` 列的那些（HTTP 响应的取值和筛选、HTTP 和 gRPC 的证据记录、登录态）；量出来的判定 `--suite measured` 列的那些（并发、性能、Web 性能、无障碍、一致性）。没有测试执行到的变异算存活。活下来的变异，能补测试的补上，补不了的在 CR 报告里写明为什么改了也不影响结果 | `python scripts/mutation.py --suite eval --min-score 90`、`python scripts/mutation.py --suite runner --min-score 90`、`python scripts/mutation.py --suite assertion --min-score 90`、`python scripts/mutation.py --suite protocols --min-score 90`、`python scripts/mutation.py --suite transport --min-score 90`、`python scripts/mutation.py --suite measured --min-score 90`（不在 CI 里：`eval` 约两小时，`runner` 约两个多小时，`assertion` 约半小时，`protocols` 约三小时）；模块和测试文件对不上时 `test/testsecurity/test_gates.py` 失败 |
| 废弃一项公开用法：调用时发 `DeprecationWarning`，消息里写明哪个版本删除，并登记到 `test/testpackaging/test_deprecations.py` 的 `DEPRECATIONS`。到了那个版本就删，不要拖 | `test_deprecations.py`：发 `DeprecationWarning` 却没登记的文件会让测试失败；CHANGELOG 最新发布的版本到了登记的删除版本、东西还在，测试同样失败 |
| 并行时结论必须和串行一致：在用例进程里记录的东西，经报告的 `user_properties` 回传，不在主进程里直接读用例 | `test/testrunner/test_parallel.py` 逐字节比对判定清单 |
| CI 作业只有在私有仓库里才可以切到自托管 runner；能写的作业和发布流程永远用 GitHub 托管的机器；自托管机器上不用 sudo | `check_runners.py`；见 `docs/dev/self-hosted-runner.md` |
| 测试不按固定名字杀进程（`pkill -f`、`killall` 跟字面量），不把找到再关掉的空闲端口当作没人在听（用 `test/ports.py` 的 `closed_port()`）；端口确实要交给服务自己绑的，在那一行或上一行写 `# test-pattern ok: 理由` | `check_test_patterns.py`：没有理由的标注不算 |
| 新加的判定函数（返回 `Check`、`Graded`，或者里面造了一条）要有"没有东西可判时会怎样"的测试：空列表、什么都没记的结果、没有基准。用 `@nothing_to_judge('模块:函数')` 标在测试上；答案是"成立"时，在测试里写明为什么是对的 | `check_judgements.py` |
| 文档、代码注释、提交信息里不写真实的凭据、内网地址、真实邮箱 | `check_secrets.py` |
| 公开接口（手册里 import 的名字、`__all__`、命令行、配置键）不兼容的改动——删名字、删参数或改名、参数变成必填或挪了位置、删选项或配置键——在 CHANGELOG 记一条 `remove` 或 `change`，带编号，在反引号里写出那个名字（类的成员写成 `类名.成员`，参数写在调用里：`api.mark(encrypt=...)`）；新字段加在数据类的最后 | `test/testpackaging/test_api_surface.py` 和上一个版本的接口基准比；条目再经 `test/testdocs/test_upgrade_guide.py` 进升级指南 |
| 上一个版本写下的文件（报告、判定基线、存档、分片、评测报告和基线、评测记录）照样能读，得出同样的结论；结论不同的，写进升级指南，并在 `DOCUMENTED` 里登记编号 | `test/testpackaging/test_old_data.py` 用旧版本自己生成的数据（`old-vX.Y.Z/`）逐项比对 |
| 证据新增一个通道、或者运行新增一个对外的产物（文件、终端输出、交给 agent 的返回），在 `test/testsecurity/test_published_outputs.py` 里埋上假凭据、加进扫描；存档以外任何地方出现埋下的值都算泄露 | 评审；`test_published_outputs.py` 扫描现有的每个出口，去掉任何一处的脱敏都会失败 |
| 改了行为，在 `src/ipandora/CHANGELOG` 最上面的 `Unreleased` 下记一条（没有就加上这个标题）；不要自己加版本号，把 `Unreleased` 改成 `vX.Y.Z` 就是发布 | 评审；CI 的 `version` 作业在每个 PR 上写出合入后是否发布，只有第一个标题是未打标签的版本号时才发布 |
| CHANGELOG 每条一行，写成 `* 类别 (编号, …): 内容`，类别是 `add`、`fix`、`change`、`remove`、`deprecate`、`dev`、`docs`、`security` 之一。不兼容的改动用 `remove` 或 `change`，废弃用 `deprecate`；会改变判定的，括号里写 `verdicts can change`。这几种条目括号里必须有 PR 号或 CR 号（`#271`、`CR68`），升级指南按这个编号写一节 | `test/testdocs/test_upgrade_guide.py`：上一个版本以来的每一行都要是这个格式；这几种条目没有编号，或编号不在 `docs/guide/upgrade.md` 里，测试失败 |

## 文档放在哪

| 位置 | 写什么 |
|---|---|
| `docs/guide/` | 给使用者，按任务组织 |
| `docs/reference/` | 从代码生成，不要手改 |
| `docs/design/architecture.md` | 当前架构，随代码更新 |
| `docs/design/decisions/` | 决策记录。已有的不再改写，只在末尾追加修正 |
| `docs/design/reviews/` | 代码审查（CR）报告：缺陷、复现方式、修复批次 |
| `docs/security/` | 组件登记表、漏洞例外、安全报告（报告由脚本生成） |
| `docs/dev/` | 给框架开发者：开发环境、发布流程 |
