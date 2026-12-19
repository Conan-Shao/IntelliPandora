# 漏洞例外登记

> 只有在**某个已知漏洞还没有修复版本**，或者经评估确认不影响本框架时，才在这里登记例外。例外必须写明理由和到期日。
>
> CI 会读取这张表（`scripts/check_components.py`）：
> - 未过期的例外，会作为 `--ignore-vuln` 传给 pip-audit；
> - **已过期的例外会让 CI 失败**。这样例外就不会悄悄变成永久豁免。
>
> 到期后需要重新评估：要么升级掉，要么续期，续期要重新写理由。

| 漏洞编号 | 组件 | 理由 | 到期日 |
|---|---|---|---|
| GHSA-g3hv-75wg-m249 | minimatch 10.2.6（npm，`bench/android`、`bench/ios`：`@appium/support` 8 → archiver 8.0.0 → readdir-glob 3.x 的链上） | 只在 Android 对比作业（`android-bench.yml`）和 iOS 验收作业里用到，不随框架分发。拒绝服务要攻击者能控制匹配模式；Appium 服务只监听 `127.0.0.1`，存活于一次 CI 作业，只接收我们自己脚本的命令，匹配模式不来自外部输入。修复版在 readdir-glob 4.0.0，但 archiver 8.0.0 声明 `readdir-glob ^3.0.0`，archiver 自 2026-05-08 后没有新版；不用 npm `overrides` 强换大版本（越过 archiver 声明的范围，而打包目录的那条路径 CI 根本走不到，换了也验证不到）。2026-11-07 评估，2026-12-01 随 Appium 4 升级续期 | 2027-01-07 |
| GHSA-c859-jr93-m5j4 | minimatch 10.2.6（npm，`bench/android`、`bench/ios`：与 GHSA-g3hv-75wg-m249 同一份、同一条依赖链） | 2026-12-01 公告（中危）：`minimatch.escape()` 对开头的 `!`、`#` 等几类输入转义不全，转义后的模式会多匹配或少匹配。只有把外部输入经 `escape()` 拼进匹配模式时才有影响；这一份在 archiver 打包目录的路径上，模式由代码写定，CI 不走这条路径，也没有外部输入。修复版 11.0.8 要 readdir-glob 4.x，archiver 没有新版，理由同上一条。2026-12-02 评估。`bench/ios` 里原来还有一份 11.0.9（XCUITest 驱动打包的），2026-12-19 驱动升到 13.8.6 以后是修复版 11.0.10，不再在这一条里 | 2027-01-07 |
| GHSA-37g9-w4hg-h9qr | ws 8.22.0（npm，只在 `bench/android`：UiAutomator2 驱动发布包里**打包**的那一份，`appium-uiautomator2-driver/node_modules/ws`） | 2026-12-01 公告（高危）：对端一直发 ping、自己又停止读取时，自动回的 pong 堆积到内存耗尽。Appium 服务端自己的 ws 已随 appium 4.0.1 升到修复版 8.23.0；这一份打包在驱动的 tarball 里（`inBundle`），npm 的解析和 `overrides` 都改不了，驱动 9.2.1 至 9.3.0 打包的都是 8.22.0。只在 Android 对比作业（`android-bench.yml`）里运行，Appium 只监听 `127.0.0.1`，存活于一次 CI 作业，对端只有我们自己的脚本和设备端服务，没有能持续发 ping 的恶意对端。驱动打包了修复版之后升级并删除本条。2026-12-02 评估 | 2027-01-07 |
| GHSA-mmhr-3c5m-f64f | soupsieve 2.10（PyPI，`requirements/ci.txt`，只在 Python 3.11.0–3.11.4） | 只在 Python 3.11.0–3.11.4 上（锁文件里 3.11.5 起是修复版 4.0；4.0 和 3.0.2 都要求 Python ≥ 3.11.5，这几个 3.11 补丁版本没有修复版可装）。只随可选组 `[inspect]` 装进来，由 inspect-ai 经 beautifulsoup4 使用；框架不导入 beautifulsoup4 / soupsieve，也不把不可信的 HTML 或 CSS 选择器交给它。公告：Soup Sieve: Polynomial-time denial of service in the descendant combinator（高危）。原来记在"已知但不在扫描范围内的"：扫描只按跑扫描的那个 Python 读锁文件，看不到这一行；2026-12-06 起锁文件的每个分支都扫描，它进了这张表。在这些 Python 版本上装 `[inspect]` 的，建议升级到 3.11.5 以上 | 2027-03-06 |
| GHSA-6655-6qjp-jx7x | soupsieve 2.10（PyPI，`requirements/ci.txt`，只在 Python 3.11.0–3.11.4） | 只在 Python 3.11.0–3.11.4 上（锁文件里 3.11.5 起是修复版 4.0；4.0 和 3.0.2 都要求 Python ≥ 3.11.5，这几个 3.11 补丁版本没有修复版可装）。只随可选组 `[inspect]` 装进来，由 inspect-ai 经 beautifulsoup4 使用；框架不导入 beautifulsoup4 / soupsieve，也不把不可信的 HTML 或 CSS 选择器交给它。公告：Soup Sieve: Exponential ReDoS in selector compilation via \9-run in CSS_ESCAPES/IDENTIFIER（高危）。原来记在"已知但不在扫描范围内的"：扫描只按跑扫描的那个 Python 读锁文件，看不到这一行；2026-12-06 起锁文件的每个分支都扫描，它进了这张表。在这些 Python 版本上装 `[inspect]` 的，建议升级到 3.11.5 以上 | 2027-03-06 |
| GHSA-7g44-g9rc-x53w | soupsieve 2.10（PyPI，`requirements/ci.txt`，只在 Python 3.11.0–3.11.4） | 只在 Python 3.11.0–3.11.4 上（锁文件里 3.11.5 起是修复版 4.0；4.0 和 3.0.2 都要求 Python ≥ 3.11.5，这几个 3.11 补丁版本没有修复版可装）。只随可选组 `[inspect]` 装进来，由 inspect-ai 经 beautifulsoup4 使用；框架不导入 beautifulsoup4 / soupsieve，也不把不可信的 HTML 或 CSS 选择器交给它。公告：Soup Sieve: Uncontrolled recursion in CSS parser lets nested pseudo-class selectors exhaust the Python call stack（中危）。原来记在"已知但不在扫描范围内的"：扫描只按跑扫描的那个 Python 读锁文件，看不到这一行；2026-12-06 起锁文件的每个分支都扫描，它进了这张表。在这些 Python 版本上装 `[inspect]` 的，建议升级到 3.11.5 以上 | 2027-03-06 |

