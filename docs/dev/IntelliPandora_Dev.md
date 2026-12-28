# 开发手册

## 1.基础
- **语言**
> **PYTHON 3.11+**（2026-12 起；3.10 已停止维护，依赖的安全修复版本也不再支持它）

- **版本管理**
> 改动记在 `src/ipandora/CHANGELOG` 最上面的 `Unreleased` 下，每条一行，写成 `* 类别 (编号, …): 内容`，类别和哪些条目必须带编号见 [贡献指南](../../CONTRIBUTING.md)。不要自己加版本号：把 `Unreleased` 改成 `vX.Y.Z` 就是发布，见下面的发布流程。

- **安装开发环境**
> 与 CI 装的是同一批文件：锁定版本，逐个校验哈希。
    ```shell script
    make install          # requirements/ci.txt + 可编辑安装本项目
    make install-tools    # pip-audit、bandit、build、uv 等，requirements/tools.txt
    ```
  > 加依赖或改版本范围：先按 [`docs/design/decisions/15`](../design/decisions/15-第三方组件安全准入与漏洞扫描.md) §3 做准入审查，在 [`docs/security/components.md`](../security/components.md) 登记，再 `make locks` 重新生成锁文件。锁文件只接受发布满 14 天的版本。没登记，CI 的 `Components are registered` 会失败；没重新生成锁文件，CI 装不上新依赖。

- **编译发布**
> **只通过 CI 发布**：版本号只写在 `src/ipandora/CHANGELOG` 里（`version.py` 读第一个不是 `Unreleased` 的标题）。平时的改动都记在最上面的 `Unreleased` 下；每个 PR 都跑完整的 CI，其中 `version` 作业从 `CHANGELOG` 判断这次改动是否带来新版本，并在 PR 的检查结果里写明"合入后发布 vX.Y.Z"或"不发布"。把 `Unreleased` 改名为新版本号的 PR 合入 main、main 上这个提交的 CI 全部通过后，CI 的最后一个作业 `tag` 给这个提交打上标签 `vX.Y.Z` 并启动 `.github/workflows/release.yml`；手动推送版本标签也会启动它。`release.yml` 会依次检查这个提交在 main 上的 CI 已通过、标签（格式、与 `CHANGELOG` 一致、提交在 main 上）、安全扫描、构建、版本与 wheel 内容检查、生成 SBOM，经维护者审批后发布到 PyPI（附来源证明），最后创建 GitHub release 并挂上 SBOM。本地没有、也不应该有 PyPI 凭据。

  本地只构建、不上传：

    ```shell script
    make package          # 清理 → python -m build --no-isolation → check_packaging
    ```

  > 不要用 `python setup.py bdist_wheel`，也不要跳过清理。setuptools 会把源码复制到 `build/lib`，**但从不删除那里已有的文件**。2026-11 实测：一个旧的 `build/` 目录让新构建的 wheel 带上了 21 个已经从源码删除的模块，包括整个录制回放子系统和数据上报链路。`check_packaging.py` 现在会对比 wheel 与 `src/`，发现源码里没有的文件就失败。

  **一次性设置（需要仓库管理员）：**

  1. PyPI → 项目 intellipandora → Publishing → 添加 GitHub 发布者：Owner `Conan-Shao`，Repository `IntelliPandora`，Workflow `release.yml`，Environment `pypi`。之后可以删掉 PyPI 上旧的 API token。
  2. GitHub → Settings → Environments → `pypi`（第一次发布时会自动建出来，也可以先建）：
     - 勾选 Required reviewers，加上维护者，点 **Save protection rules**（不点不生效）。只有一位维护者时**不要**勾 Prevent self-review，否则没人能批准。
     - Deployment branches and tags 选 Selected branches and tags，加一条 Tag 规则 `v*`：只有版本标签触发的运行能用这个环境。
     - Environment secrets 留空：发布走 Trusted Publishing，仓库里不放 PyPI token。
  3. GitHub → Settings → Branches → 为 `main` 添加保护规则，要求 CI 与 Security 的检查通过才能合入。

  **每次发布：**

  1. 开一个发布 PR：把 `CHANGELOG` 最上面的 `Unreleased` 改名为新版本 `vX.Y.Z`。同一个 PR 里，把发布说明的草稿 `docs/releases/unreleased.md` 改名为 `docs/releases/vX.Y.Z.md`，里面的 `vX.Y.Z` 换成版本号（漏了会报错）；没有这个文件，就用 `CHANGELOG` 里这个版本的条目，超过 GitHub 的 12.5 万字符时报错。之后的改动再记到新加的 `Unreleased` 下。
     开这个 PR 之前，在干净的环境里按 wheel 声明的最低版本装一遍（把 `Requires-Dist` 写成清单，`uv pip install --resolution lowest-direct -r 清单`），跑一次 `test/testpackaging/project-v*` 里的项目：CI 只测锁定的版本。
  2. PR 上 CI 的 `version` 作业会写出"Merging this releases vX.Y.Z"和发布说明；版本号比已有标签旧、标题不是 `vX.Y.Z` 时它就失败，合入前就能发现。合入后，main 上这个提交的 CI 全部通过（约 15 分钟），`tag` 作业自动打标签 `vX.Y.Z`，并在标签上启动 `release.yml`。不用手动打标签。CI 有作业失败就不会打标签：重跑（Re-run failed jobs）通过后，`tag` 作业随之运行。
  3. `release.yml` 跑完 `build` 后停在 `publish` → Actions 里打开这次运行，Review deployments → 勾选 `pypi` → Approve and deploy。不批准就不会发布。
  4. `release` 创建 GitHub release、挂上 SBOM。之后给下一版留下数据：`python scripts/old_data.py --root <新版本的检出> --out test/testpackaging/old-vX.Y.Z`，再用 `--project` 写 `project-vX.Y.Z`，下一次升级拿它们核对；新建 `docs/releases/unreleased.md`，下一版的说明写在里面，版本号写成 `vX.Y.Z`。发完用 `pip install intellipandora==X.Y.Z` 在干净的虚拟环境里装一次确认。
  5. 录下新版本的公开接口基准，以后的改动和它比：在新标签的检出上运行 `python scripts/api_surface.py --root <检出目录> --out test/testpackaging/surface-vX.Y.Z.json`，删掉旧的基准，把 `test/testpackaging/test_api_surface.py` 的 `RELEASE` 改成 `vX.Y.Z`，开 PR 合入（决策 33 §A1）。
  6. 在同一份检出上生成这个版本写下的文件和它得出的结论：`python scripts/old_data.py --root <检出目录> --out test/testpackaging/old-vX.Y.Z`，和第 5 步放在同一个 PR 里。旧版本的那几组保留，`test/testpackaging/test_old_data.py` 逐组读（决策 33 §A2）。

  `version` 作业在每个 PR 和每次合入时都运行，只读、不需要写权限。第一个标题是 `Unreleased`（平时的 PR 都是这样），或者第一个版本已经有标签，结论是不发布，`tag` 作业跳过；第一个版本比已有的最新版本标签还旧，`version` 失败。`tag` 作业只在 main 上运行，要等 CI 的其他作业全部通过；它是 CI 里唯一有写权限的作业，不检出代码、不运行仓库里的脚本。它用 `GITHUB_TOKEN` 打标签，GitHub 不会因为这个标签再触发工作流，所以它显式启动 `release.yml`（`workflow_dispatch`，只在标签上运行，在分支上运行会被第一步拒绝）。

  也可以手动发布：推送标签（`git fetch origin main && git tag vX.Y.Z origin/main && git push origin vX.Y.Z`），或在 GitHub 的 Releases 页面新建 release 时创建标签，都会启动 `release.yml`；手动建了 release 的，工作流发现 release 已存在，只补上 SBOM。`release.yml` 的第一个作业 `ci-passed` 确认这个提交在 main 上的 CI 已经通过：还在跑就等，失败就拒绝。手动打的标签也一样。同一个标签同时只有一次 `release.yml` 在跑。

  Actions 页面上，一次合入会出现 CI、Security 两个运行（PR 上各跑过一次，合入后在 main 的提交上再跑一次：main 上的这次才是发布的依据，Security 的这次还会更新安全报告），发布时再加一个 `Release vX.Y.Z`（由 github-actions[bot] 手动启动，即 CI 的 `tag` 作业的那次 dispatch）。同一个 PR 推送了新的提交，前一次还没跑完的 CI 会被取消。

  标签不对（不是 `vX.Y.Z`、和 `CHANGELOG` 的第一个标题不一致——包括第一个标题还是 `Unreleased`、提交不在 main 上）时，`build` 的第一步就失败，什么都不会发布。删掉标签（`git push origin :refs/tags/vX.Y.Z`）、改正后重新推送即可。

  **排错：** `publish` 报 `invalid-publisher`（valid token, but no corresponding publisher），是 PyPI 上没有第 1 步的发布者，或者四项里有一项对不上；日志里列出的 claim（`sub: repo:Conan-Shao/IntelliPandora:environment:pypi` 等）就是 GitHub 带过去的身份。补好后在 Actions 里 Re-run failed jobs 即可，不用重新打标签：`build` 产出的包会直接上传。v1.11.0 第一次发布就遇到过这一次。

- **安全扫描**
> `.github/workflows/security.yml` 在每个 PR、每次合入 main、每天定时各跑一次：依赖漏洞（pip-audit，逐个锁文件）、自身代码（bandit）、许可证、组件登记、例外到期。规则见 [`docs/design/decisions/15`](../design/decisions/15-第三方组件安全准入与漏洞扫描.md)，对外结论见 [`docs/security/report.md`](../security/report.md)。

    ```shell script
    make security         # 本地跑同样的扫描，并更新 docs/security/report.md
    ```

  * **扫描失败怎么办**：有修复版本就升级（改范围要重新登记，再 `make locks`）；没有修复、或评估后确认不影响本框架，在 [`docs/security/exceptions.md`](../security/exceptions.md) 登记例外，写明理由和到期日。到期后 CI 会再次失败，要么升级，要么重新评估后续期。
  * **bandit 报出自身代码的问题**：能改就改。确认不构成问题的，在该行标注 `# nosec Bxxx`，并在**上一行**写 `# bandit Bxxx: 理由`。没有理由的标注会让扫描失败；每一处标注连同理由都会列在安全报告里。
  * **报告由谁更新**：每天的定时任务在结论变化时自动开一个更新报告的 PR。需要在 Settings → Actions → General 打开 "Allow GitHub Actions to create and approve pull requests"，否则只会推送 `security-report/update` 分支，需手动开 PR。这类 PR 由 GitHub 自动令牌创建，不会自动触发检查，关闭再重新打开一次即可。
  * **Dependabot**：在 Settings → Code security 打开 Dependabot alerts 与 security updates。版本更新 PR 按 `.github/dependabot.yml` 每周提一次，同样有 14 天冷静期。更新 PR 改了版本范围或动作 SHA 时，`Components are registered` 会失败，这是有意的：审查者按准入规则检查后，在同一个 PR 里更新登记表。

    Python 依赖的版本更新 PR **不直接合入**：dependabot 一次只改一个锁文件（`requirements/ci.txt`），不管同一个包在其他锁文件里的版本，也不管别的包对它的版本约束（例如 `aiobotocore` 限定了 `botocore` 的范围，`s3fs` 限定了 `fsspec` 的版本），合入后几个锁文件就对不上，甚至装不上。把它们当作提醒：取 PR 里的包名，运行 `python scripts/update_locks.py --upgrade-package 包名 …`（可重复；需要连带升级约束它的包时一起列上），在所有锁文件里一致地升级、仍然只取发布满 14 天的版本；在新 PR 里合入，再关掉 dependabot 的 PR。锁文件里已有的版本不会自己变：不加 `--upgrade` / `--upgrade-package` 时，脚本只在输入变了的地方重新解析。**升级 uv 本身时**，锁文件要用新版 uv 再生成一次：先装上新的 `requirements/tools.txt`，再跑一遍 `make locks`，把差异一起提交。不同版本的 uv 写环境标记的方式不同（逻辑等价，文字不同），用旧版 uv 生成的锁文件，下一个人一跑 `make locks` 就会多出一处改动（CR45）。

## 2.代码在哪、规则是什么

- **代码结构和每个模块的职责**：[`docs/design/architecture.md`](../design/architecture.md)。这是当前架构唯一的一份描述，随代码更新；这里不再重复一份目录树。
- **开发规则**：[`AGENTS.md`](../../AGENTS.md)。每条规则都写明了由哪个检查（脚本或 CI 作业）来守，例如 `core/` 不得依赖 `ai/`、新组件先准入再登记、改了行为在 `CHANGELOG` 的 `Unreleased` 下记一条。
- **代码风格**：遵循 PEP 8；没有单独的格式化门禁。命名上，模块和函数用小写加下划线，类用驼峰。
- **为什么这样设计**：[`docs/design/decisions/`](../design/decisions/README.md)。已有的决策记录不改写，只在末尾追加修正。

![架构](./static/architecture.svg)

## 3.测试与门禁

```shell
pytest test/                                   # 全量测试，不联网
pytest test/testhttp -q                        # 只跑一个目录
python scripts/smoke_import.py                 # 每个模块都能导入
python scripts/check_layering.py               # core/ 不依赖 ai/
python scripts/check_components.py             # 依赖与登记表一致
python scripts/check_runners.py                # 每个 CI 作业只在允许的机器上跑
python scripts/check_docs.py                   # 文档链接有效，参考文档与代码一致
python scripts/check_packaging.py              # 必需的数据文件进了 wheel
python scripts/check_test_patterns.py          # 测试里没有按固定名字杀进程、没有关掉再用的空闲端口
python scripts/check_judgements.py             # 每个判定函数都有"没有东西可判"的测试
python scripts/mutation.py core/report/junit.py --tests test/testreport/test_junit.py   # 变异测试
python scripts/mutation.py --suite eval --min-score 90   # 改了 core/eval 的判分和统计：十个模块，约两小时
python scripts/mutation.py --suite runner --min-score 90 # 改了判定清单、运行结果、比较、合并、脱敏、失败归因：六个模块，约两个多小时
python scripts/mutation.py --suite assertion --min-score 90 # 改了 core/assertion 的判定原语：六个模块，约半小时
python scripts/mutation.py --suite protocols --min-score 90 # 改了契约基准、MCP、Kafka、命令行的判定：四个模块，约三小时
python scripts/mutation.py --suite transport --min-score 90 # 改了 HTTP 响应的取值、HTTP 和 gRPC 的记录、登录态：四个模块，约两分钟
python scripts/mutation.py --suite measured --min-score 90 # 改了并发、性能、Web 性能、无障碍、一致性的判定：五个模块，约十五分钟
python scripts/flakes.py                       # 找偶发失败：打乱顺序跑 2 轮、4 个进程并行跑 1 轮
```

- 测试放在 `test/` 下按模块分的目录里（`testhttp/`、`testeval/`……）。新能力要有测试，而且测试要能在实现被改坏时失败：用 `scripts/mutation.py` 检查，结果和补测记在决策 14 的进展里。
- **偶发失败**：依赖前面用例留下的状态（环境变量、模块缓存、文件）或者有竞争（订阅早于主题创建、读到外层运行的进程数）的用例，单独跑和按默认顺序跑都是绿的，换个顺序或并行才会失败。改了 fixture、共享状态、并发，或连外部服务的代码，合入前跑一次 `scripts/flakes.py`：打乱顺序的轮次先打乱文件、再打乱文件内的用例，打印种子，`--seed N` 能重现同样的顺序；并行轮次用 pytest-xdist（`parallel` 安装组）。最后列出在哪几轮失败过的用例，有失败时退出码为 1。每一轮相当于跑一次全量测试，可以只给目录：`python scripts/flakes.py test/testkafka --shuffled 5 --parallel 0`。不是 CI 门禁，CR26 用它找出了三个这样的用例。
- **负载下才出现的偶发失败**：另开一个副本，两份全量同时跑（`scripts/flakes.py --shuffled 0 --parallel 1`，各在自己的目录里）。这种失败用种子重现不了，所以 `flakes.py` 把每个失败用例的详细输出原样打印出来。决策 33 的 A4 这样找出了四条，其中三条是测试的写法问题，写测试时照着避开：
  - 不要按所有副本都一样的命令行去杀进程（`pkill -f`）：会杀掉同一台机器上另一份运行的进程。给自己启动的进程带一个这次运行独有的标记，按标记杀。
  - 要一个"没人在听"的端口时，不要找一个空闲端口再关掉：关掉以后它可能马上分给别的进程。用 `test/ports.py` 的 `closed_port()`，端口一直占着、不监听，连上去必然被拒绝。
  - 不要用一次计时来决定工作量：负载下那一次可能只分到一部分 CPU。取几次的中位数，判定两边都留出几倍的余量。

  前两条由 `scripts/check_test_patterns.py` 检查（CI 的门禁作业里也跑）：`pkill -f`、`killall` 后面跟着字面量或模块级的字符串常量，或者绑定到 0 号端口的套接字没有 `listen()` 就关掉了，都会被拦下。端口确实要交给测试启动的服务自己去绑的，在那一行或上一行写 `# test-pattern ok: 理由`，没有理由的标注不算。第三条从代码上认不出来，只能写测试时照着避开。
- **使用者装到的是什么**：`test/testinstall/` 构建 wheel，按它自己声明的依赖建全新的虚拟环境，核心依赖一个，每个可选组各一个。包从跑测试的环境里链接进去，所以不联网；同时核对版本在 `setup.py` 声明的范围里。加可选组、或者让某个模块依赖可选的包时，改 `test_install.py` 里的 `EXTRAS` 和 `NEEDS`。
- **退出码**：命令没做成就不能返回 0（约定见 [接入 CI](../guide/ci.md#退出码)）。加子命令或读写文件的参数时，在 `test/testcli/test_exit_codes.py` 的表里加上它的出错用法。
- **私有禁止名单**：`scripts/check_secrets.py` 另外会拦下一份名单里的值（前雇主的内网域名、账号名、内网地址这类），整行任何位置出现、不分大小写都算，`pragma: allowlist secret` 也豁免不了，报错只写第几条、不写值。名单不进仓库：公司域名的哈希猜一下公司名就能确认，所以连哈希也不能放。CI 从仓库密钥 `SECRET_BLOCKLIST` 读（每行一个值），本地放在 `~/.config/ipandora/secret-blocklist`，或用环境变量 `IPANDORA_SECRET_BLOCKLIST_FILE` 指定文件。没有名单时只做原有的检查，脚本会提示一行，CI 会发警告。CI 还用同一份名单检查 PR 的标题、描述和每个提交的信息（`check_secrets.py --blocklist-only -` 从标准输入读）；本地提交前可以自查：`git log --format=%B origin/main..HEAD | python scripts/check_secrets.py --blocklist-only -`。
- 需要真实服务的验收测试（Kafka、netem、Chaos Mesh、Android 模拟器）在 CI 的独立作业里跑；本地没有对应环境时会跳过，不算失败。
- **本地按 CI 的 `test` 作业跑**：有 Docker 和 Java 21 时，先按 `ci.yml` 里的哈希下载并校验 elle-cli，再把四个"缺了就算失败"的开关都打开，跳过的就只剩本来由别的作业跑的：

  ```shell
  IPANDORA_REQUIRE_BROWSER=1 IPANDORA_REQUIRE_CHECKER=1 IPANDORA_REQUIRE_DOCKER=1 IPANDORA_REQUIRE_INSTALL=1 \
    ELLE_CLI_JAR=<elle-cli-0.1.11-standalone.jar 的路径> pytest test/ -n logical
  ```

  Firefox、WebKit 上的那几条（`test/testweb/test_browsers.py`、`test_browsers_run.py`）没装就跳过：`python -m playwright install --with-deps firefox webkit` 装上，再设 `IPANDORA_REQUIRE_BROWSERS=firefox,webkit`，缺了就算失败。Kafka 用 `IPANDORA_KAFKA_DOCKER=1`，直接连 Toxiproxy 的那一条用 `TOXIPROXY_URL`。netem 要内核有 netem 的队列规则；Chaos Mesh 的 kind 集群要 cgroup v2、helm 和 kubectl。
- **CI 按改动挑作业**（`scripts/ci_changes.py`，CI 的 `changes` 作业）：PR 上，验收作业只在改到对应代码时跑（例如 Android 只看 `core/android.py`、`core/perf.py` 和 `test/testandroid/`），Python 3.11 那遍全量测试不跑，只改文档（`docs/`、`*.md`、`llms.txt`）时只跑文档检查和 `test/testdocs`。改了 CI 工作流、这个脚本、锁文件或打包文件，所有作业都跑。合入 main 后、以及在 Actions 页面手动运行 CI（Run workflow）时，全部作业都跑：发布只看 main 上的那次。私有仓库的 Actions 分钟有限，2026-11 不到半个月就用完了一个月的额度。iOS 验收是另一个工作流，只在改到 iOS 时跑，或手动触发。
- `test/integration/` 访问公开网站，默认跳过；设置 `IPANDORA_INTEGRATION=1` 才运行：`IPANDORA_INTEGRATION=1 pytest test/integration -v`。
- CI 上的全部作业都要通过，包括删掉 `src/ipandora/ai` 之后的那一遍（`test-without-ai`）。
- **自托管 runner**：仓库私有时，设仓库变量 `LINUX_RUNNER` / `PRIVILEGED_RUNNER` 就能把 CI 切到自己的机器上；仓库公开后自动回到 GitHub 的机器。有写权限的作业和发布流程不切。机器怎么准备、注册、清理见 [自托管 runner](self-hosted-runner.md)。
