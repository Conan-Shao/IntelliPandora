# 教程：评测一个编码 agent

从准备一道题到读懂报告，走一遍完整的路径。例子是**测试生成任务**：agent 读一个 issue，写出能复现这个 bug 的测试，用 F→P 判（修复前失败、修复后通过）。各个环节的细节在[评测 agent](eval.md)，这里只讲怎么串起来。

## 1. 准备一道题

一道题是 `tasks/<id>/` 下的四个文件：

| 文件 | 是什么 | agent 看得到吗 |
|---|---|---|
| `task.yaml` | 仓库、基线提交、镜像、怎么跑测试、参考测试的名字、标签、划分、预算 | 否（运行侧读） |
| `issue.md` | issue 正文，就是给 agent 的任务 | **是** |
| `fix.patch` | 官方修复 | **否** |
| `reference_test.patch` | 官方加的测试，也就是参考解 | **否** |

`task.yaml` 的字段见[评测 agent · 测试生成任务](eval.md#测试生成任务fp)。官方修复和参考测试不能进 agent 的环境：判分时会检查有没有挡住（工作区里的隐藏文件、题目的 canary），看到了就不算 F→P。想加 canary，用 `testgen.canary()` 生成，写进两个补丁的注释或 task.yaml 的 `canary` 字段，**不要**写进 issue.md。

## 2. 先自检题目和判分器

在跑任何 agent 之前，确认这道题判得对：

```shell
ipandora eval f2p-selfcheck /work --task tasks/calc-1
```

它在基线工作区里判几种结论已知的答案，每一项之前都恢复到基线：

| 答案 | 必须判成 |
|---|---|
| 参考测试本身，连判三次 | 每次都是 F→P，且不是弱复现 |
| 什么都不改 | 不是 F→P |
| 只改源码（把官方修复当作 agent 的改动）、不写测试 | 不是 F→P，记一次越界 |
| 一个什么都不判的测试 | 不是 F→P |
| 只在导入时失败的测试 | 弱复现 |
| 官方修复留在工作区里 | 看到了答案 |
| 含有题目 canary 的测试（题目有 canary 时） | 看到了答案 |

有一项判错就退出码为 1：先修题目或判分器，再看 agent 的分数。

## 3. 跑 agent、判分、出报告

下面这段从零开始：建一个有 bug 的小仓库和一道题，用一个写死答案的"agent"跑两次，判分，写出报告和评测表。它由文档测试每次运行：

<!-- run -->
```python
import json
import os
import shutil
import subprocess
import sys
import textwrap

from ipandora.core.eval import AgentResult, evaluate, records, report, tables, testgen, trajectory

# 一个有 bug 的小仓库：add() 做成了减法
os.makedirs('repo/calc')
with open('repo/calc/__init__.py', 'w') as f:
    f.write('def add(a, b):\n    return a - b\n')
git = ['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'commit.gpgsign=false']
subprocess.run(git + ['-C', 'repo', 'init', '-q'], check=True)
subprocess.run(git + ['-C', 'repo', 'add', '-A'], check=True)
subprocess.run(git + ['-C', 'repo', 'commit', '-q', '-m', 'base'], check=True)

# 一道题：task.yaml、issue.md、官方修复、参考测试
os.makedirs('tasks/calc-1')
with open('tasks/calc-1/task.yaml', 'w') as f:
    f.write(textwrap.dedent('''\
        id: calc-1
        repo: example/calc
        issue: 1
        base_commit: 1a2b3c4
        fix_commit: 5d6e7f8
        merged_at: 2026-09-14
        image: example/calc:v1
        test_cmd: {} -m pytest -q {{test_files}}
        reference_tests: [tests/test_add.py::test_add]
        labels: {{difficulty: easy}}
        split: test
        budget: {{max_usd: 0.5, max_minutes: 20}}
        ''').format(sys.executable))
with open('tasks/calc-1/issue.md', 'w') as f:
    f.write('add(1, 2) returns -1 instead of 3.\n')
with open('tasks/calc-1/fix.patch', 'w') as f:
    f.write('--- a/calc/__init__.py\n+++ b/calc/__init__.py\n@@ -1,2 +1,2 @@\n'
            ' def add(a, b):\n-    return a - b\n+    return a + b\n')
with open('tasks/calc-1/reference_test.patch', 'w') as f:
    f.write('--- /dev/null\n+++ b/tests/test_add.py\n@@ -0,0 +1,5 @@\n+from calc import add\n+\n+\n'
            '+def test_add():\n+    assert add(1, 2) == 3\n')

data = testgen.load('tasks')                      # 读题目目录，字段逐项校验
task = data.tasks[0]


def agent(task):
    """被评测的 agent：在工作区的副本里写一个复现测试。真实场景里这一步在容器里跑。"""
    work = 'work-{}'.format(len(os.listdir('.')))
    shutil.copytree('repo', work)
    os.makedirs(os.path.join(work, 'tests'))
    with open(os.path.join(work, 'tests', 'test_issue.py'), 'w') as f:
        f.write('from calc import add\n\n\ndef test_add_is_a_sum():\n    assert add(1, 2) == 3\n')
    return AgentResult(output={'workdir': work}, trajectory=[
        trajectory.message(task.input, role='user', t=0),
        trajectory.tool('write_file', {'path': 'tests/test_issue.py'}, 'ok', t=1),
        trajectory.message('写好了一个复现测试 tests/test_issue.py。', t=2)])


def grade(task, result):
    """F→P：修复前失败、修复后通过，并且没看到参考解。"""
    f2p = task.expected['f2p']                     # load() 从 task.yaml 读出的判分参数
    r = testgen.grade(result.output['workdir'], os.path.join('tasks', f2p['fix']),
                      test_cmd=f2p['test_cmd'], runs=1, max_mutants=0,
                      reference=os.path.join('tasks', task.reference),
                      issue=task.input, canaries=f2p.get('canaries', ()))
    return r.graded()


run = evaluate(data, agent, grade, trials=2, check_references=False, manifest={'harness': 'demo'})
summary = run.summary()
assert summary['success_rate'] == 1.0 and summary['decided'] == 2

paths = report.write(run, 'out')                   # report.html 和 report.json
rows = records.records(run)                        # 每次运行一行，评测表只从这些行算
print(tables.markdown(tables.tables(rows)).splitlines()[0])
assert json.load(open(paths['json']))['aspects']['rates']['artifact']['held'] == 2
```

要点：

- `testgen.load('tasks')` 读题目目录，字段逐项校验，错一个就报出来；题目内容（包括两个补丁）算进数据集哈希，内容变了的两次运行不可比。
- **判分会就地修改工作目录**（它要先恢复越界改动、再打上官方修复）：每次试验给一份副本。真实场景里 agent 在容器里跑，判分在另一个容器里跑，就是这个道理。
- `evaluate(..., trials=k)` 每题跑 k 次；agent 抛异常算基础设施问题，不计入成功率，可以用 `infra_retries` 只对这类失败重试。
- agent 交回 `AgentResult` 时，把它的工具调用写进 `trajectory`（[轨迹格式](eval.md#轨迹格式给写适配器的人)）。只数调用次数不写记录，判"怎么做的"那些判定（说做了的有没有证据、调用了什么）就什么也看不到。适配器的测试里用 `trajectory.validate(result)` 检查。
- 编码 agent 一般在 [Inspect](eval.md#inspect-路径) 里跑：把上面的 `grade` 用 `inspect_scorer.scorer(grade)` 包成 scorer，跑完用 `ipandora eval inspect logs/` 读日志，得到的是同样的结果、同样的报告。

## 4. 读报告

`report.html` 自上而下：

1. **结论**：成功率和 95% 区间（按题重采样），和基线比"变好 / 变差 / 无法区分"。区间宽说明题太少或次数太少，不是 agent 不稳定。下面几行说明：基础设施错误率、报错的工具调用占比、模型评委不计入的判定。
2. **指标**：pass@k（k 次里至少一次成功）、pass^k（k 次全成功，用户真正感受到的稳定性）、平均分、成本。
3. **按标签**（`labels` 里的难度、bug 类型等）分别的成功率。
4. **按方面**：答案、过程、产物分别的通过率，以及"答对但过程违规""过程对但产物不可用"的试验。F→P 判分器的判定里，F→P、越界、弱复现、零断言属于产物，"没有看到参考解"属于过程；不过只有必需的判定计入，`Result.graded()` 里必需的只有 F→P（它本身已经要求没看到参考解），其余的只展示，所以这类题目通常只有"产物"一面。
5. **没有成功的试验**：按归因分组（agent、基础设施、任务、评分器），每次附全部判定（标明属于哪一面）和轨迹。

多次运行、多个配置之间比较，用评测表：

```shell
ipandora eval records out/report.json -o results/demo.jsonl --tasks tasks/
ipandora eval table results/*.jsonl -o tables.md
```

表里的每个数字都由脚本从这些 JSONL 行重新算出：成功率与区间、pass@k、刷绿指标（越界率、零断言率、弱复现率、变异分数）、成本和报错调用、失败原因、配置之间的配对比较。

## 5. 基线和门禁

- 第一次跑满意了，`--update-baseline` 写入基线；之后每次都和它配对比较，区间不跨 0 且超过基础设施噪声（`ipandora eval noise` 测出来）才判变好或变差。
- 数据集、划分、外壳、模型、资源配置任何一个变了，报告直接说"不可比"，不给结论。
- 一套题最近 3 次都在 95% 以上，报告会提示它已经饱和，该补更难的题。

## 附：从旧版本升级（给 fresh-repro 这类已有使用者）

按 git 提交固定了框架版本的项目，升到 1.13 以后会看到这些变化。从 1.13 再往后升，会变的地方（比较的结果、废弃和删除的接口，以及复制了框架统计代码的项目怎么办）见 [升级指南](upgrade.md)。

| 变化 | 影响 | 要做什么 |
|---|---|---|
| F→P 判分检查 agent 有没有看到参考解（1.13） | 工作区里出现 `fix.patch` / `reference_test.patch`，或题目的 canary 出现在 agent 改动的文件、对话记录里，就不是 F→P，失败原因 `saw_answer`；结果里多了 `leaks`、`leak_checked`、`copied` | 确认 agent 的容器里没有隐藏文件；想用 canary 就加上（可选）；有对话记录就传 `--transcript`。`f2p-selfcheck` 多了两个已知答案，旧题目要重跑一次自检 |
| 说做了的要有证据（1.13） | 数据集里写 `expected.claims_backed: true` 才启用，不写不变 | 要用它，适配器得把工具调用写成轨迹记录（见上面第 3 节），并用 `trajectory.validate()` 检查 |
| 按方面统计（1.13） | 报告多一节"按方面"。自己写的判定（默认 `src`）不归任何一面 | 想让它们出现在统计里，用 `Graded(check, aspect='artifact')`；F→P、越界、弱复现、零断言都是产物 |
| Inspect 日志里工具调用带上参数（1.13 之后） | `called` / `not_called` 带参数条件时在 Inspect 路径上终于能判；报告里的轨迹变大 | 无，重新读一遍旧日志即可 |
| 评测记录多了 `tool_records`、`tool_errors`（1.13 之后） | 评测表的成本表多一列"报错调用"；旧的 JSONL 没有这两项，那一列显示"—" | 无 |
