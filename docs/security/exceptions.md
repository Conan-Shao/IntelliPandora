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
| GHSA-3g3m-2fjr-6pw4 | glob 13.0.6（npm，`bench/android`：appium 与 UiAutomator2 驱动包内各一份） | 只在 Android 对比作业（`android-bench.yml`）里用到，不随框架分发。漏洞是传入的 AbortSignal 超时后遍历不停；Appium 只用自己代码里写死的模式查找本机文件，不接收外部模式，也不在 CI 上以不可信输入调用。驱动包内那一份是打包进去的，覆盖不到，要等 8.x 出新版。2026-11-07 评估 | 2026-12-07 |
| GHSA-g3hv-75wg-m249 | minimatch 10.2.6（npm，`bench/android`：同上） | 同上。拒绝服务要攻击者能控制匹配模式；Appium 服务只监听 `127.0.0.1`，存活于一次 CI 作业，只接收我们自己脚本的命令。2026-11-07 评估 | 2026-12-07 |
| GHSA-mmhr-3c5m-f64f | soupsieve 3.0.4（Python，`requirements/ci.txt`；经 inspect-ai → beautifulsoup4 进来） | 修复版本 4.0 发布于 2026-11-03，到 2026-11-18 才满 14 天冷静期；4.0 是大版本升级，不越过冷静期提前采用。漏洞是选择器里的后代组合符（`a b`）在嵌套很深的文档上耗时按多项式增长。框架不导入 beautifulsoup4 / soupsieve；它只随可选组 `[inspect]` 装进来，由 inspect-ai 自己使用，不处理框架交给它的不可信 HTML。满冷静期后用 `scripts/update_locks.py --upgrade-package soupsieve` 升级并删掉这一行。2026-11-16 评估 | 2026-11-25 |
