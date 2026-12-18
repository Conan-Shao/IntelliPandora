# 参与贡献

Issues and pull requests in English are welcome. The documentation is in Chinese; an English overview is in [README.en.md](README.en.md).

欢迎提 Issue 和 PR。动手之前先读这一页：这里的规则大多有门禁，不符合的 PR 过不了 CI。

## 先看这三条

1. **框架不带业务逻辑。** 用例、业务流程、环境配置、某个产品特有的概念，都属于使用方自己的仓库。框架里的示例和验收只用公开的对象：系统自带的 App、公开的网站、现场构建的示例、官方的参考实现。业务专有的东西通过扩展点接入，见[下面](#业务专有的东西放在哪)。
2. **集成，不封装。** Playwright、uiautomator2、Appium、grpcio 这些库原样交给用例使用，框架只加判定、证据、归因这一层。把驱动的 API 重新包一遍的 PR 不会合入。
3. **LLM 不参与判定。** 判定必须是确定的、可复现的。`core/` 不能依赖 `ai/`，CI 有一遍是删掉 `ai/` 之后跑的。

设计原因见 [定位与路线](docs/design/decisions/12-定位与路线.md)。

## 提 Issue

- **缺陷**：写明版本、Python 版本、操作系统，最小的复现步骤，实际结果和你期望的结果。报告或日志里有凭据、内网地址的，先去掉再贴。
- **安全问题不要提公开的 Issue**，按 [SECURITY.md](SECURITY.md) 上报。
- **某个环境上能不能用**：先查 [支持矩阵](docs/guide/support.md)。你验证了其中"未验证"的一项，结果不论好坏都欢迎告诉我们。
- **新功能**：先提 Issue 说明要解决什么问题，再写代码。涉及新的被测对象或新的第三方组件的，通常要先有一份方案。

## 开发环境

需要 Python 3.11 或更高版本。

```shell
make install && make install-tools            # 从带哈希的锁文件安装，和 CI 一致
pytest test/                                  # 全量测试，不联网
python scripts/smoke_import.py                # 每个模块都能导入
python scripts/check_layering.py              # core/ 不依赖 ai/
python scripts/check_components.py            # 依赖与登记表一致
python scripts/check_docs.py                  # 文档链接有效，参考文档与代码一致
python scripts/check_packaging.py             # 必需的数据文件进了 wheel
git -c core.quotepath=false ls-files -z | xargs -0 python scripts/check_secrets.py
```

更细的说明在 [开发手册](docs/dev/IntelliPandora_Dev.md)；[AGENTS.md](AGENTS.md) 是给在这个仓库里工作的 AI agent 看的同一套规则。

## 提 PR

- **一个 PR 做一件事。** CI 全绿才合入。
- **新能力要有测试，测试要能在实现被改坏时失败。** 修缺陷的 PR 带一条修复前失败的用例。
- **改了行为，在 `src/ipandora/CHANGELOG` 最上面的 `Unreleased` 下记一条。** 不要自己加版本号。每条一行，写成 `* 类别 (编号, …): 内容`：
  - 类别是 `add`、`fix`、`change`、`remove`、`deprecate`、`dev`、`docs`、`security` 之一；
  - 不兼容的改动用 `remove` 或 `change`，废弃用 `deprecate`；
  - 会改变判定的，括号里写 `verdicts can change`；
  - 这几种条目括号里要有 PR 号或 CR 号，并在 [升级指南](docs/guide/upgrade.md) 里按这个编号写一节：改了什么、谁受影响、怎么判断、要做什么。

  `test/testdocs/test_upgrade_guide.py` 会检查这些。
- **改了命令行参数或默认配置**，运行 `python scripts/check_docs.py --write` 重新生成参考文档。
- **用户手册（`docs/guide/`）里的 Python 代码要能通过检查**：示例里 import 的名字必须存在。
- **新能力的验证程度如实写进 [支持矩阵](docs/guide/support.md)**：CI 里在真实对象上跑过的才写"已验证"。
- **不要提交凭据、内网地址、真实邮箱**，文档、注释、提交信息里都不行。`check_secrets.py` 会拦。

## 新增或升级第三方组件

测试框架运行在 CI 里，拿着测试账号和密钥，是供应链攻击的目标。所以每个组件都要准入：

1. 按 [决策 15](docs/design/decisions/15-第三方组件安全准入与漏洞扫描.md) §3 审查必要性、许可证、维护状况。
2. 在 [组件登记表](docs/security/components.md) 登记。
3. `make locks` 更新锁文件。锁文件只接受发布满 14 天的版本。
4. 依赖进可选组，不进内核，除非有充分理由。

## 业务专有的东西放在哪

放在你自己的用例仓库里，通过这些扩展点接进来：

| 需要 | 做法 |
|---|---|
| 自己的登录方式 | `auth.provider(...)` 注册登录提供者，见 [登录态](docs/guide/auth.md) |
| 自己的故障注入平台 | `faults.register(名字, 工厂)` 注册后端，见 [故障注入](docs/guide/faults.md) |
| 业务特有的判定维度（账本、链上状态等） | `Check` 的 `src` 是普通字符串，自己起名即可，报告照样按它分组，见 [判定、零判定与基线](docs/guide/judgements.md) |
| 业务流程、页面对象、造数 | 用例仓库里的普通 Python 代码，组织方式见 [组织用例库](docs/guide/layout.md) |
| 环境、账号、地址 | 用例仓库的 `conf/`，见 [配置、环境与测试数据](docs/guide/config.md) |
| 别的 pytest 插件和 fixture | 照常使用：用例就是普通的 pytest 用例 |

现有的扩展点不够用时，提 Issue 说明场景。我们更愿意加一个通用的扩展点，而不是把某个业务的逻辑收进框架。

## 许可

贡献的代码按 [Apache License 2.0](LICENSE) 授权。
