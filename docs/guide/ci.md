# 接入 CI

`ipandora init` 生成的 `.github/workflows/tests.yml` 就是下面这些内容的样例。

## 门禁

```shell
ipandora run tests --fail-on-weakened --junit-xml report.xml
```

- **退出码就是结论**：有用例失败，退出码就不是 0。三个值的含义见下面的[退出码](#退出码)。
- **`--fail-on-weakened`**：判定比基线 `conf/judgements.json` 弱，就算运行失败。弱包括：删除判定、放宽范围、改了期望值、新增跳过或排除、通过了却没有任何判定。收紧和新增判定不受影响。
- **`--fail-on-unverified`**：有用例通过了却什么都没判（没有任何判定，或者只有缺口），或者整次运行没有一条用例给出结论（比如全部跳过），就算运行失败。默认不加：这些情况报告写"需要复核"，退出码是 0，CI 上看是绿的。`ipandora merge` 也有这个选项，按合并后的用例算。
- **`--junit-xml`**：CI 能直接读的 JUnit XML。没有对应状态的结果，比如零判定、阻塞、缺口，写成 `<skipped>`，真实状态记在属性里，不会被算进通过数。
- **`ipandora check layout`**：分层规则的静态检查，用例库用了 `apis/`、`pages/`、`flows/` 分层时有用，见 [组织用例库](layout.md)。
- **`--exclude-flaky`**：排除标了 `@pytest.mark.flaky(reason=...)` 的用例，报告里仍会点名。可以和自己的 `-m` 一起用。用 `-k`、`-m` 缩小范围时，没跑到的用例不算"被排除"，也不会被当成删除。

## 退出码

`ipandora` 的所有子命令都一样，**只有做成了要做的事才返回 0**：

| 退出码 | 含义 | 例子 |
|---|---|---|
| 0 | 做成了，结论可以放行 | 用例全部通过；项目已生成 |
| 1 | 做了，结论不通过 | 有用例失败；没有跑起来（名字没匹配上，或传给 pytest 的参数不对）；没有跑完（见下）；开了 `--fail-on-weakened` 且判定变弱；开了 `--fail-on-unverified` 且有用例什么都没判；技能文件过期 |
| 2 | 没法做：用法、文件或环境不对 | 参数不认识；`--baseline` 指定的文件不存在；配置文件写坏了；输出目录写不了；没装需要的可选组 |

返回 2 时，标准错误里有一行 `ERROR` 写明原因。文件读写出错时，用 `ipandora -v <子命令> ...` 看完整的堆栈。

**没有跑完，不会返回 0。** 用例或被测代码可能在中途结束整个进程：`os._exit(0)`、C 扩展里的 `exit` 或段错误、内存不足被系统杀掉。`ipandora run` 和 `ipandora eval run` 由一个父进程看着，进程没做完就没了，照样返回 1；`run` 还会出一份报告，写明原因、当时跑到哪一条、还有哪几条没有运行。

- 用例自己调用 `os._exit()` 时，只有那一条失败，后面的照常跑。要测会退出进程的代码，放到子进程里（[命令行工具](cli.md)的 `cli.run`）。
- `-x`、`--maxfail`、`pytest.exit()`、Ctrl-C 停下来的，同样写明还有几条没有运行。没有跑完的运行不能更新判定基线。
- 并行时某个 worker 没了，pytest-xdist 会补一个，其余用例照常跑完，出事的那条判失败。
- 合并分片时，任何一片没有跑完，合并的结论就是没有跑完。
- 没有这层看护的情形：Windows；在调试器或 coverage 下运行；作为库调用 `run()`，以及 MCP 服务（进程没了，agent 那边看到的是连接断开）；设了 `IPANDORA_NO_WATCH=1`。

**少跑了用例，会说出来。** `pytest.ini` 里加一行 `addopts = -k smoke`，或者 `conftest.py` 里丢掉几条，失败的用例就不在了，剩下的全部通过。终端和报告写明共有几条、运行了几条、其余是谁筛掉的：

```
  可以放行：1 条用例全部通过；另有 2 条用例没有运行，不是命令行上选的（pytest.ini:2  addopts = -k smoke）。
  共有 3 条用例，运行了 1 条；需要看：另有 2 条用例没有运行，不是命令行上选的
    2 条用例  pytest.ini:2 addopts = -k smoke
      tests/order/test_b.py::test_order
      tests/test_a.py::test_pay
```

| 谁筛掉的 | 怎么说 | 基线里有的，算不算判定变弱 |
|---|---|---|
| 命令行：`-k`、`-m`、`--deselect`、`--ignore`，或者 `conftest.py`、插件自己的选项（比如 `--shard 1/4`） | 只写数字，结论不变 | 不算 |
| 环境变量 `PYTEST_ADDOPTS` | 写进结论，列在"需要看的用例" | 不算 |
| 配置：`addopts`、`python_files`、`python_classes`、`python_functions`、`norecursedirs` | 同上，写明哪一行 | 算 |
| 代码：`conftest.py` 的钩子、`collect_ignore` | 同上，写明哪个文件哪一行 | 算 |
| 同一个文件（或类）里有两个同名的用例函数：Python 只留后一个，前一个不会运行 | 同上，写明被盖掉的那条在第几行 | 看判定变没变：两条同名，基线里只有一份 |
| 测试文件自己在开头跳过（`pytest.importorskip`、`skip(allow_module_level=True)`） | 同上，写明原因 | 算 |

- 单凭这一点不改退出码：平台不支持的测试文件跳过是常有的事。要让 CI 拦下，用判定基线加 `--fail-on-weakened`，见[判定清单与基线](judgements.md#判定清单与基线这次通过可不可信)。
- 只指定一个目录、一个文件（`ipandora run tests/pay`）不算筛掉，别的目录不提。
- 按环境变量分片的 `conftest.py`，框架看不出是谁要的，会算成代码筛掉。分片改用命令行选项传，或者按目录分。

基线文件坏了（比如带着合并冲突的标记）算作判定变弱：开了 `--fail-on-weakened` 就返回 1，不会当作没有变化。

## 基线的评审

基线文件由人接受，不由 agent 接受：

1. 有意改动判定时，在 PR 里说明原因，由负责人运行 `ipandora run --update-baseline`，并把 `conf/judgements.json` 的改动一起提交。
2. 用 `.github/CODEOWNERS` 要求负责人审批 `conf/judgements.json` 和 `__goldens__/`。
3. 在仓库设置里开启分支保护，要求测试检查通过才能合入。

## 并行与超时

```shell
ipandora run tests --workers auto --timeout 120
```

需要 `intellipandora[parallel]`。共用账号的用例用 `@pytest.mark.resource('account:...')` 声明，并行时不会同时执行。资源锁只在同一台机器内有效，多台 runner 共用账号时需要分别分配，见 [并行与并发](parallel.md)。

## 分片到多个 job

单台机器跑不完时，把用例按目录分到多个 job，每个 job 各出一份报告，最后一个 job 合并成一份报告、一个结论：

```yaml
jobs:
  test:
    strategy:
      fail-fast: false
      matrix:
        shard: [tests/api, tests/web, tests/batch]
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4     # 示例用标签；正式使用请固定到提交 SHA
      - run: pip install intellipandora
      - run: ipandora run ${{ matrix.shard }} --fail-on-weakened -d out --no-archive
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: report-${{ strategy.job-index }}
          path: out/

  verdict:
    needs: test
    if: always()
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4     # 为了读到 conf/judgements.json
      - run: pip install intellipandora
      - uses: actions/download-artifact@v4
        with:
          pattern: report-*
          path: shards
      - run: >
          ipandora merge shards/* -o merged --baseline conf/judgements.json
          --fail-on-weakened --junit-xml merged/ci.xml
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: report-merged
          path: merged/
```

`ipandora merge` 的退出码规则和 `ipandora run` 相同，作为整条流水线的结论。合并时：

- **同一条用例出现在多个分片里只计一次**，报告写明去掉了几条重复。目录划分有重叠、某个分片被重跑后两次都上传了，都属于这种情况。
- **同一条用例在不同分片里结论不同，单独列为"分片之间结论不一致"**，合并后取更严重的结论：一个分片失败、另一个通过，合并后是失败，结论不会因为合并变绿。这通常意味着用例不稳定，或者各分片跑的代码不同。
- **各分片在命令行上筛掉的不提**：分片就是这么分的，合起来全不全由 `--baseline` 判断。配置和代码筛掉、又没有任何一个分片运行的用例，照样列出来。
- **各分片对比基线的结果会合并**；覆盖矩阵按全部分片重新计算。
- **`--baseline` 用来发现丢掉的用例**：单个分片只跑了一部分，看不出哪条用例没了。传入基线，就是声明"这些分片合起来是整个套件"：基线里通过、但没有任何分片报告的用例，记为"用例删除"，属于判定变弱。某个分片的报告没上传、整批用例消失，也会这样被发现。只有分片确实覆盖了整个套件时才传。
- **各分片运行的环境不同时拒绝合并**（例如一个跑 dev、一个跑 staging），确有需要时加 `--allow-mixed-env`。同一份报告传两次也会被拒绝。
- 想对比主分支上次的结果，给 `ipandora merge` 加 `--compare-with`，传主分支上次合并出的 `report.json`。

更新基线（`--update-baseline`）请在一次不分片的运行里做：多个分片同时写同一个基线文件会互相覆盖。

在 Python 里：

```python
from ipandora.core.report import merge_files, write

report, _ = merge_files(['shards/report-0', 'shards/report-1'])
write(report, 'merged/')
report.verdict['releasable']
report.merge_conflicts      # [{'nodeid': ..., 'status': 'FAIL', 'seen': [{'run_id': ..., 'status': ...}, ...]}]
```

## Web 用例

```shell
pip install "intellipandora[web]"
python -m playwright install --with-deps chromium
```

浏览器版本由 Playwright 版本决定，不在 Python 依赖里。可以按 Playwright 版本缓存浏览器目录（默认 `~/.cache/ms-playwright`）。

## 图像判定

基准图按平台区分，请在 CI 运行的环境里生成：在 CI 里用 `--update-baseline` 跑一次，把生成的 `__goldens__/` 下载下来提交。在本地生成的基准图，到了 CI 上会失败。

## 报告

CI 的容器每次都是新的，没有本机存档可比。想在报告里看到"比主分支新失败了哪些"，就把主分支上次运行的 `report.json` 下载下来，用 `--compare-with` 传进去；不传也没关系，"对比基线"这一栏不依赖任何历史，见[报告](reports.md#和什么比基线以及可选的一次运行)。

每次运行都会写出 HTML 报告、JSON 和 JUnit XML。在 CI 里把报告目录（`$IPANDORA_REPORTS_DIR`，默认 `~/.ipandora/reports`）作为制品上传，失败的截图、trace、基准图对比都在里面。
