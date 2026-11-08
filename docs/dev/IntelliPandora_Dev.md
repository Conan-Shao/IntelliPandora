# 开发手册

## 1.基础
- **语言**
> **PYTHON 3.10+**（代码用了 PEP 604 的 `int | list[int]`，3.7 从来跑不起来）

- **版本管理**
> ***CHANGELOG*** 内按格式添加版本内容

- **安装开发环境**
> 与 CI 装的是同一批文件：锁定版本，逐个校验哈希。
    ```shell script
    make install          # requirements/ci.txt + 可编辑安装本项目
    make install-tools    # pip-audit、bandit、build、uv 等，requirements/tools.txt
    ```
  > 加依赖或改版本范围：先按 [`docs/design/decisions/15`](../design/decisions/15-第三方组件安全准入与漏洞扫描.md) §3 做准入审查，在 [`docs/security/components.md`](../security/components.md) 登记，再 `make locks` 重新生成锁文件。锁文件只接受发布满 14 天的版本。没登记，CI 的 `Components are registered` 会失败；没重新生成锁文件，CI 装不上新依赖。

- **编译发布**
> **只通过 CI 发布**：版本号只写在 `src/ipandora/CHANGELOG` 里（`version.py` 读第一个不是 `Unreleased` 的标题）。平时的改动都记在最上面的 `Unreleased` 下；把它改名为新版本号的 PR 合入 main 后，`.github/workflows/tag.yml` 给这个提交打上标签 `vX.Y.Z` 并启动 `.github/workflows/release.yml`；手动推送版本标签也会启动它。`release.yml` 会依次检查标签（格式、与 `CHANGELOG` 一致、提交在 main 上）、安全扫描、构建、版本与 wheel 内容检查、生成 SBOM，经维护者审批后发布到 PyPI（附来源证明），最后创建 GitHub release 并挂上 SBOM。本地没有、也不应该有 PyPI 凭据。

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

  1. 开一个发布 PR：把 `CHANGELOG` 最上面的 `Unreleased` 改名为新版本 `vX.Y.Z`。需要写给人看的发布说明时，在同一个 PR 里加上 `docs/releases/vX.Y.Z.md`；没有这个文件，就用 `CHANGELOG` 里这个版本的条目。之后的改动再记到新加的 `Unreleased` 下。
  2. 合入后 `tag.yml` 自动给这个提交打标签 `vX.Y.Z`，并在标签上启动 `release.yml`。不用手动打标签。
  3. `release.yml` 跑完 `build` 后停在 `publish` → Actions 里打开这次运行，Review deployments → 勾选 `pypi` → Approve and deploy。不批准就不会发布。
  4. `release` 创建 GitHub release、挂上 SBOM。发完用 `pip install intellipandora==X.Y.Z` 在干净的虚拟环境里装一次确认。

  `tag.yml` 只在 `CHANGELOG` 有改动时运行。第一个标题是 `Unreleased`（平时的 PR 都是这样），或者第一个版本已经有标签，什么都不做；第一个版本比已有的最新版本标签还旧，运行失败，不打标签。它用 `GITHUB_TOKEN` 打标签，GitHub 不会因为这个标签再触发工作流，所以它显式启动 `release.yml`（`workflow_dispatch`，只在标签上运行，在分支上运行会被第一步拒绝）。

  也可以手动发布：推送标签（`git fetch origin main && git tag vX.Y.Z origin/main && git push origin vX.Y.Z`），或在 GitHub 的 Releases 页面新建 release 时创建标签，都会启动 `release.yml`；手动建了 release 的，工作流发现 release 已存在，只补上 SBOM。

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

## 2.开发规范

###  **目录结构**
```shell
.
├── src
│   └── ipandora                # 包名是 ipandora，发行名才是 intellipandora
│       ├── CHANGELOG
│       ├── ai/                 # 可选 LLM 支持，可整包删除
│       ├── common/
│       ├── conf/               # 框架默认 config.yaml 与报告模板（用例项目的配置放它自己的 ./conf）
│       ├── core/
│       ├── run/                # 命令行
│       ├── utils/
│       └── version.py
├── scripts                     # 门禁：smoke_import / layering / secrets / packaging / mutation / components / security_report
├── requirements                # *.in 为声明，*.txt 为带哈希的锁文件（scripts/update_locks.py 生成）
├── docs
│   ├── design/                 # 设计与返工记录
│   ├── dev/
│   ├── security/               # 组件登记表、漏洞例外、安全报告
│   └── usr/
└── test
```

###  **说明**
代码都在 **`src/ipandora`**（注意：包名 `ipandora`，发行名 `intellipandora`）。

  * **core**: 核心能力
    * **protocol**: 协议层。目前只有 `http/`——传输策略、响应解析。UI（Web / App）规划中
    * **assertion**: 断言层。`Check` / `assert_all` / `require` / `gap`
    * **runner**: 库可调用的执行入口；CLI 与 MCP 都是它的薄壳。`inventory.py` 是判定清单与基线比对
    * **report**: ReportData → HTML / JSON / JUnit XML + 历史归档
    * **triage**: 失败归因，规则优先，LLM 可选
    * **evidence**: 请求响应证据采集
    * **mcp**: agent 入口
    * **plugin** / **schedule**: 插件注册、Runtime 配置。配置分层（包默认 → 项目 `conf/config.yaml` → `conf/<env>.yaml`）与深合并在 `schedule/config.py`；环境叠加只作用于一次 `run()`，结束即恢复
    * **engine/crypto**: 配置加密；密钥存放在 `~/.ipandora/crypto`，不在包内
  * **common** / **utils**: 工具
  * **run**: 命令行
  * **conf**: 配置与报告模板

### 框架设计

* 架构（入口 / 执行 / 资产 / 评测四层）

![架构](./static/architecture.svg)

* 日常工作流

![工作流](./static/workflow.svg)

> 旧的 `framework_architecture.jpg` 与 `business_flow.png` 已删除：它们画的是还有平台数据上报、还有 pandora runner、还有代码自动生成的时代，那三样都已归档。

### **开发手册**
  * [IntelliPandora开发手册(完善中)](./Python_Dev_Standard.md)

## 3.单元测试
> test目录下编写单元测试用例
> 参考 test/testhttp/test_http_get.py