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
| GHSA-3g3m-2fjr-6pw4 | glob 13.0.6（npm，`bench/android`：appium 与 UiAutomator2 驱动包内各一份；`bench/ios`：appium 与 XCUITest 驱动包内各一份） | 只在 Android 对比作业（`android-bench.yml`）和 iOS 验收作业里用到，不随框架分发。2026-11-24 起 `bench/ios` 也用同样的理由：XCUITest 驱动 12.x 打包的是同一版本，要等它出新版。漏洞是传入的 AbortSignal 超时后遍历不停；Appium 只用自己代码里写死的模式查找本机文件，不接收外部模式，也不在 CI 上以不可信输入调用。驱动包内那一份是打包进去的，覆盖不到，要等 8.x 出新版。2026-11-07 评估 | 2026-12-07 |
| GHSA-g3hv-75wg-m249 | minimatch 10.2.6（npm，`bench/android`、`bench/ios`：同上） | 同上。拒绝服务要攻击者能控制匹配模式；Appium 服务只监听 `127.0.0.1`，存活于一次 CI 作业，只接收我们自己脚本的命令。2026-11-07 评估 | 2026-12-07 |
| GHSA-qxr8-q827-836c | glob 13.0.6（npm，`bench/android`、`bench/ios`：同 GHSA-3g3m-2fjr-6pw4） | 2026-12-01 公告，影响 13.0.5 至 14.0.5，修复版 14.0.6 当天发布；驱动包内打包的那一份覆盖不到。漏洞是 `ignore` 参数里的模式没有花括号展开上限，攻击者能控制 ignore 模式时可耗尽 CPU。Appium 和驱动传给 glob 的 ignore 模式都写死在它们自己的代码里，不来自请求；服务只监听 `127.0.0.1`，存活于一次 CI 作业，只接收我们自己脚本的命令。Appium 4 一线的 `@appium/support` 8.x 不再依赖 glob，升级后这一条和 GHSA-3g3m-2fjr-6pw4 一起删除。2026-12-01 评估 | 2026-12-07 |

## 已知但不在扫描范围内的

- **soupsieve 2.10，GHSA-mmhr-3c5m-f64f**（只在 Python 3.11.0–3.11.4 上）：锁文件里 Python 3.11.5 起已是修复版 4.0（2026-11-18 升级，原例外随之删除）。4.0 要求 Python ≥ 3.11.5，更早的 3.11 补丁版本没有修复版本可装，只能停在 2.10；扫描所用的解释器看不到这一行。影响同原评估：框架不导入 beautifulsoup4 / soupsieve，它只随可选组 `[inspect]` 装进来，由 inspect-ai 自己使用，不处理框架交给它的不可信 HTML。在这些 Python 版本上装 `[inspect]` 的，建议升级到 3.11.5 以上。
