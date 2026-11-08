# 定位：为什么不直接用 pytest

> **pytest 回答「有没有测试失败」。IntelliPandora 回答「这次通过可不可信」**：验证了什么、没验证什么、比上次少验证了什么、失败该谁修。
>
> 这不是要你放弃 pytest。用例照样是 pytest 用例，`ipandora run` 可以直接跑现有的 pytest 套件。

## 1. 与 pytest 生态逐项对比

| 我们的能力 | pytest 生态里的对应 | 差异 |
|---|---|---|
| 一次报出全部失败 | [pytest-check](https://github.com/okken/pytest-check) | 同质 |
| HTML / JSON / JUnit 报告 | pytest-html、allure-pytest、`--junitxml`、pytest-json-report | 同质 |
| 给 agent 跑测试的 MCP | [mcp-pytest-runner](https://github.com/jwilger/mcp-pytest-runner)、[pytest-evidence-mcp](https://pypi.org/project/pytest-evidence-mcp/) | 同质 |
| HTTP 超时、幂等重试、TLS | 自己基于 requests 封装 | 只是省事 |
| 失败分类 | [Allure Categories](https://allurereport.org/docs/categories/)：按失败/异常状态分，细分要自己写正则去匹配报错文本 | 部分领先：按判定来源确定性地分类，不用配置 |
| `gap` 声明未覆盖点；通过率只算有结论的用例 | 没有找到 | **独有** |
| 通过了却一条判定都没有的用例 | 没有找到；空测试和 `assert True` 都是 PASSED | **独有** |
| 判定比上次变弱了 | 只有零散的小项目，做法是静态比对 diff 里的 assert 行数 | **独有** |

只看功能清单，前五行装几个 pytest 插件就能拼出来，单凭这些没有理由换用。区别在后三行：它们是 pytest 的结构决定了答不了的问题，见下一节。

## 2. 差异的根源：判定是数据，不是异常

![判定是数据，不是异常](../dev/static/verdict_as_data.svg)

pytest 的断言是**异常**：通过时什么都不留下，失败时抛出来，测试就停在那里。这是 pytest 作为运行器的设计，本身没有错，只是带来一个结构性的后果：**跑完以后，没人知道一个通过的测试到底验证了什么。** 所以它回答不了：

- 一个 assert 都没写的测试，为什么也是绿的？
- 这次和上次相比，验证是不是变少了、变宽松了？

IntelliPandora 的 `Check` 是**值**：每条判定都被记录下来，包括判定名、实际值、期望值、来源和结果，通过的也记。一旦判定成了数据，就能回答四个问题：

| 问题 | 怎么回答 | 状态 |
|---|---|---|
| ① 这次通过验证了什么 | 每条判定的实际值和期望值，一次报全 | ✅ 已有 |
| ② 什么没验证 | `gap()` 显式声明；一条判定都没有的用例记为「零判定」，不算通过 | ✅ 已有 |
| ③ 比上次少验证了什么 | 和基线文件比对判定清单：删掉的、放宽的、改了期望值的、改成跳过的都标出来 | ✅ 已有 |
| ④ 失败该谁修 | 按判定来源归因：产品缺陷 / 契约 / 环境 / 数据 / 用例自身 | ✅ 已有 |

**存量用例不用改。** pytest 自带一个 `pytest_assertion_pass` 钩子，每个通过的原生 `assert` 都会经过它，包括写在辅助函数里的，并带着源码表达式和实际值：

```
test_plain  [(6, "r['fee'] <= 100", '50 <= 100'), (2, 'v > 0', '50 > 0')]
没有任何判定的用例: ['test_empty']
```

这是在 pytest 9.2 上实际跑出来的结果，`ipandora run` 已经默认打开这个钩子。所以一个现有的 pytest 套件不改一行代码，就能得到判定清单。改用 `assert_all` / `field` 之后，证据会更完整，也能一次报出全部失败。

## 3. 为什么 agent 写测试之后，这件事变得重要

![agent、框架和人的分工](../dev/static/ai_era_loop.svg)

以前测试是人写的，评审的人会逐行读，把判定改弱的情况少见，而且看得见。现在 agent 在同一轮里既写代码又写测试，**绿灯可以被做出来**：

- **agent 会改测试**：[HackTrace](https://arxiv.org/html/2610.03055v1) 用 Qwen3-8B 做编程题（CodeContests），测试文件允许修改时，3,040 条轨迹里有 593 条（19.5%）走了捷径，其中 570 条（96%）是改测试本身。
- **只读也挡不住**：同一篇论文里，测试设为只读时走捷径的轨迹仍有约两成（测试集 21.6%），方式换成了硬编码答案、针对用例特判。
- **判定本身的强度要量**：在 13,866 条判定上测，LLM 生成的判定平均变异得分 43%，人写的 45%（[ASE 2025](https://homes.cs.washington.edu/~mernst/pubs/neurosymbolic-oracles-ase2025.pdf)）。两者相近，也就是说无论谁写，平均只能抓住不到一半的注入缺陷；判定强不强，得测出来，不能默认。
- **现有防护是静态的**：社区里的做法是比对 diff 中 assert 的行数（[示例](https://dev.to/jeff_pdc/your-agent-is-fixing-flaky-tests-by-quietly-weakening-them-4j5b)、[示例](https://github.com/DavidSiegl/ai-agents-orchestrator/pull/44)），作者也写明它抓不到所有的弱化。行数不变的改写，比如 `<= 100` 改成 `<= 1000`，或者把 assert 挪进辅助函数，按行数比对就看不出来。

把测试设成只读既做不到（agent 的工作本来就包括写测试和改测试），也不够（上面的数据）。可行的做法是：**允许改，但每一处判定变化都要被看见。** 这需要一个独立于代码的检查，对象是判定本身：

> 框架给出两个结论：一是结果（判定通过了吗），二是强度（判定和基线比有没有变弱）。人只审第二个结论里被标出来的那几条。

我们比对的是**运行时实际执行过的判定**，不是源码文本。所以行数不变的改写、辅助函数里的 assert、参数化展开出来的用例都看得到。而且因为比较是严格的，`data.fee <= 100` 是一条确定的事实，上限从 100 放宽到 1000 可以直接识别为「放宽」，不只是「有改动」。

## 4. 为什么这样设计，带来什么

| 设计决定 | 换来的好处 |
|---|---|
| **建在 pytest 之上，不替代它** | 零迁移：fixture、插件、`conftest.py` 全部保留；agent 最熟悉 pytest；存量套件直接能跑 |
| **判定是数据，不是异常** | 四个问题才答得出来；报告、归因、agent 摘要、判定清单出自同一份数据 |
| **比较严格，不猜** | 判定清单才能比较：`<= 100` 是确定的事实；接口契约变了（数字变成字符串、`1` 变成 `true`）不会被悄悄吞掉 |
| **运行时不调 LLM** | 判定必须可复现、没有调用成本，也不能被被测的 agent 影响。用模型去判断模型写的测试，结论本身就需要再验证 |
| **一个 `run()`，三个入口** | 人、CI、agent 看到的是同一份判定，不会出现「agent 那边是绿的，CI 这边是红的」 |
| **通用、低侵入** | 不绑定业务，HTTP、gRPC、Kafka、Web、Android 都能直接用；业务配置放在使用方的 `conf/` |
| **框架自身有门禁** | 分层、密钥、打包检查，加上变异测试：框架自己的测试也要证明能抓住回归 |

## 5. 接入：从零改动开始

| 阶段 | 要做什么 | 得到什么 |
|---|---|---|
| **0** | 用 `ipandora run tests` 跑现有的 pytest 套件 | 报告、JUnit、失败归因；原生 assert 的判定清单、零判定检测 |
| **1** | 关键用例改用 `assert_all` / `field` | 一次报出全部失败；每条判定带实际值、期望值和来源；`gap` 声明未覆盖点 |
| **2** | `ipandora run --update-baseline` 生成基线并提交；CI 加 `--fail-on-weakened`；agent 通过 MCP 接入 | agent 自己完成"运行、修改、再运行"；判定变弱时门禁拦下，交给人审 |

## 6. 和其他工具的关系

| 工具 | 它负责 | 我们负责 |
|---|---|---|
| **pytest** | 发现、执行用例；fixture；插件 | 建在它之上：判定清单、可信度、归因、统一结果 |
| **Playwright / uiautomator2** | 怎么操作被测对象（驱动） | 结果可不可信。Web 用 Playwright、Android 用 uiautomator2，原样使用，不再封装一层 |
| **用自然语言驱动的测试 agent** | 探索、冒烟、复现 bug | 回归用的确定性判定。这类工具的「自愈」（元素找不到时自动换一个）适合探索，放到回归里会掩盖问题 |
| **pytest-check / Allure / pytest MCP 运行器** | 一次报全 / 报告 / 让 agent 跑测试 | 功能上有重叠，这些不是我们的卖点 |

## 7. 开箱即用的全栈方案

pytest 只是运行器，接口、Web、App 自动化都要自己组装：requests、Playwright、uiautomator2，再加报告、配置、截图、日志、归因。每个团队拼一遍，拼出来的还各不一样。

框架给出一整套，但遵守一条原则：**集成，不封装**。

- **驱动 API 原样暴露**：页面就是 Playwright 的 `page`，设备就是 uiautomator2 的 `device`。agent 最会写的就是这些公开 API；一层自造的封装只会让它写得更差，还会永远落后于上游。
- **框架负责驱动不管的部分**：fixture 与生命周期、`conf/<env>.yaml` 配置、失败时自动采集截图 / trace / logcat、同一套判定（`field` / `that` / 判定清单 / 基线门禁）、UI 专属归因（元素找不到时先确定性地区分：选择器过时算用例问题，元素真的没了可能是产品缺陷，标为"待确认"）。
- **按需安装**：`[web]` `[android]` `[visual]` `[grpc]` `[kafka]` 等可选组，内核仍是 8 个直接依赖。

每一端用的都是同一套判定、判定清单和基线门禁，所以 Web、Android、接口、消息的通过结果可以用同一个标准来看。路线和取舍见 [`docs/design/decisions/12-定位与路线.md`](../design/decisions/12-定位与路线.md)。

## 8. 不适合的场景

| 场景 | 用什么 |
|---|---|
| 纯单元测试，团队里没有 agent 参与写测试 | pytest 就够 |
| 性能 / 压测 | Locust、k6 |
| Mock / 挡板服务 | `responses`、`httpretty`，或独立的 mock 服务（框架不内置，见 [`docs/design/decisions/11`](../design/decisions/11-评测层mock方案评估.md)） |
| iOS App 自动化 | 暂不支持。可以用 Appium（XCUITest）写 pytest 用例，判定用 `that()` |

## 9. 用不用 MCP

![用 MCP 和不用 MCP](../dev/static/mcp_vs_cli.svg)

两条路最终调的是同一个 `core.runner.run()`。MCP 本身不是差异点，社区里已经有好几个 pytest MCP 运行器。我们的 MCP 不一样的地方在于它返回的内容：判定、归因、零判定，以及判定弱化标记。配置方法见[接入 agent](agents.md)。

---

资料来源：
[HackTrace（arXiv 2610.03055）](https://arxiv.org/html/2610.03055v1) ·
[Do LLMs Generate Useful Test Oracles?（ASE 2025）](https://homes.cs.washington.edu/~mernst/pubs/neurosymbolic-oracles-ase2025.pdf) ·
[pytest-check](https://github.com/okken/pytest-check) ·
[Allure Categories](https://allurereport.org/docs/categories/) ·
[mcp-pytest-runner](https://github.com/jwilger/mcp-pytest-runner) ·
[pytest-evidence-mcp](https://pypi.org/project/pytest-evidence-mcp/) ·
[静态弱化检测示例](https://dev.to/jeff_pdc/your-agent-is-fixing-flaky-tests-by-quietly-weakening-them-4j5b) ·
[test-integrity 门禁示例](https://github.com/DavidSiegl/ai-agents-orchestrator/pull/44)
